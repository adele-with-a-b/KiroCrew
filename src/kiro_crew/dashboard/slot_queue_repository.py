"""Queue storage and delivery-ledger operations for dashboard chat slots."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import peer_note_receipts, queue_age
from kiro_crew.dashboard.answers_meta import ANSWERS_META_KEY
from kiro_crew.dashboard.channel_prompt import PROMPT_ON_CHANNEL_META_KEY
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY
from kiro_crew.tracing import steps as trace_steps

if TYPE_CHECKING:
    from kiro_crew.subagent import SubagentDelivery

logger = logging.getLogger(__name__)

# This is well above the slot queue's legitimate in-flight set.  Eviction only
# bounds orphaned bookkeeping; an evicted agent remains recoverable on restart.
MAX_PENDING_SUBAGENT_DELIVERIES = 128

#: Cap on a slot's LIVE in-memory queue, shared by every producer that guards
#: an append against a full queue. One named constant because two bare
#: literals bounding the same population drift: the cron origin-injection path
#: (handlers/messaging.py) evicts the OLDEST entry at this cap, while the
#: MCP-App message path (handlers/mcp_apps.py) refuses the NEWEST — different
#: overflow semantics on purpose (a cron notification is periodic and
#: regenerates; an app message is a one-shot user action whose producer can be
#: told 429) — but the SIZE they guard is the same queue.
MAX_LIVE_QUEUE_ENTRIES = 50

#: How many queued user prompts one session's metadata line carries, and how
#: many a restore admits back. Front-first, because the front is what runs
#: first: an over-cap queue keeps the entries closest to delivery.
MAX_DURABLE_QUEUE_ENTRIES = 32

#: Byte budget for the whole serialized ``queued_prompts`` value. The metadata
#: line is ONE json line every reader of the session parses, so an unbounded
#: set of long prompts would make it expensive for every reader rather than
#: only for the queue. Entries are admitted front-first until the budget is
#: spent; a prompt is never truncated, because a shortened prompt replayed as
#: the user's own words is worse than one reported as not carried.
MAX_DURABLE_QUEUE_BYTES = 256_000

#: How many raw entries a restore INSPECTS, as distinct from how many it keeps.
#: A retention cap bounds this gateway's own writes; it does not bound a line
#: that was edited or corrupted outside the gateway into carrying a million
#: entries. The apply phase that calls :func:`sanitize_restored_queue` is
#: loop-affine (``_apply_recent_session``), so a scan proportional to the file's
#: content — even a cheap per-item scan — is startup work the event loop cannot
#: shed, and it blocks chat and heartbeat while it runs. Comfortably above the
#: retention cap so an ordinary line with a few dropped entries still restores
#: everything it should; entries past it are reported as not restored, never
#: silently ignored.
MAX_DURABLE_QUEUE_SCAN = 4 * MAX_DURABLE_QUEUE_ENTRIES

#: Queue-entry keys the durable copy carries. Everything else on an entry is
#: process-local plumbing (retry callbacks, synthetic payloads) or is
#: deliberately excluded — see :func:`durable_queue_entries`.
#:
#: ``_directive_user_origin``, ``_directive_channel_origin`` and
#: ``_directive_owner_origin`` are NOT here, and
#: their absence is a security property rather than an omission. They record that
#: an entry's words arrived from an authenticated human (the owner, for the third),
#: and the drain turns that into real authority: ``chat_runner`` reduces the consumed entries' flags into
#: ``producer_is_user_facing``, which admits user-surface and self-arming
#: directives and exempts them from the LINKED containment constraint. The
#: transcript this value is written to is an ordinary readable-writable file in
#: the crew home, not a write-protected one, so anything restored from it is
#: attacker-supplied for the purposes of that decision. Persisting provenance
#: that a later reader cannot distinguish from a hand-edited line would hand
#: human authority to whoever can write the file, so provenance is not carried
#: across a restart at all and restored entries fail closed to non-directive.
#: Marks an entry this process RESTORED rather than accepted. Process-local by
#: construction -- the writer emits only :data:`_DURABLE_QUEUE_KEYS`, so a
#: hand-edited line cannot clear it and cannot forge it either.
#:
#: It exists because dropping provenance is only half a fail-closed rule. A
#: restored entry carries no actor, and "no actor" resolves to ``user`` in the
#: drain -- which is exactly the arm ``model.route`` admits. So the absence has to
#: be readable as "unknown" rather than as "the person's", and this key is what a
#: consumer asks instead of trying to tell the two apart from the actor alone.
RESTORED_QUEUE_KEY = "_restored_from_disk"

#: The Slack channels a channel-origin entry's words were typed in. Turn
#: admission checks the entry's turn against these channels' configured agents.
#: Unlike the provenance flags above, it is a RESTRICTION, never authority: it
#: can only refuse a turn, so it is persisted (under
#: :data:`DURABLE_SOURCE_CHANNELS_KEY`) and a restored entry is still judged by
#: the channel its words came from. A hand edit that adds one only narrows.
SOURCE_CHANNELS_KEY = "_directive_source_channels"

#: The durable spelling of :data:`SOURCE_CHANNELS_KEY` on a persisted entry.
DURABLE_SOURCE_CHANNELS_KEY = "source_channels"

#: Stands in for a persisted source channel that cannot be read back. Admission
#: refuses a turn that carries it: the channel the words came from is unknown,
#: so the agent it requires cannot be established.
UNREADABLE_SOURCE_CHANNEL = "<unreadable>"


def _named_channels(channels: tuple[str, ...]) -> tuple[str, ...]:
    """The channel ids in *channels* that name a channel."""
    return tuple(ch for ch in channels if isinstance(ch, str) and ch)


def stamp_source_channels(owner: Any, queue_id: str, channels: tuple[str, ...]) -> None:
    """Record *channels* on the queued entry *queue_id*. Called right after the
    append that returned the id, with nothing suspending between the two."""
    clean = _named_channels(channels)
    if not clean:
        return
    for item in getattr(owner, "_queue", None) or ():
        if isinstance(item, dict) and item.get("id") == queue_id:
            item[SOURCE_CHANNELS_KEY] = clean
            return


def source_channels_of(item: Any) -> tuple[str, ...]:
    """The source channels stamped on a queue entry; empty when none are."""
    raw = item.get(SOURCE_CHANNELS_KEY) if isinstance(item, dict) else None
    if not isinstance(raw, tuple):
        return ()
    return tuple(ch for ch in raw if isinstance(ch, str) and ch)


#: Marks a restored entry the user picked with a card's "run this next" while a
#: turn was running. That click promotes the card and stops the turn, and the
#: turn's end drains the queue with no card named, so the drain reads this mark
#: to run the chosen card instead of holding it like every other restored entry.
#: Process-local for the same reason as :data:`RESTORED_QUEUE_KEY`: the writer
#: never emits it, so a restart forgets the choice and the card waits again.
RESTORED_SEND_CHOSEN_KEY = "_restored_send_chosen"

#: Marks a restored entry :func:`drain_restored_parked_sends` accepted to send: its
#: durable parked work row proves it was admitted, so the startup drain starts it
#: once memory is ready. Process-local like the keys above, and dropped when that
#: drain's attempt ends (:func:`_release_boot_acceptance`).
RESTORED_BOOT_ACCEPTED_KEY = "_restored_boot_accepted"

#: Marks a restored card of the owner's that a limit stopped at the drain
#: (``steer_queue._keep_restored_held``). No drain picks or judges it again, the
#: startup drain's accepted ids included, so it runs only once a person's Send all
#: or Send now clears the mark. Process-local like the keys above.
RESTORED_HELD_AGAIN_KEY = "_restored_held_again"

#: Marks a card :func:`put_owner_entries_first` kept among the owner's entries
#: while its editor was open. The hold can end while a turn still runs, and nothing
#: moves the card then, so :func:`after_owner_front` still steps over it and a
#: put-back lands behind the owner's entries. Process-local like the keys above.
OWNER_FRONT_KEPT_KEY = "_owner_front_kept"

#: Process-local queue-entry key: the opener of a turn the owner's message cut in a
#: Conductor chat, queued again (``turn_ledgers._requeue_owner_cut``). It finishes no
#: turn that ran to its end, so it does not lead the queue as a retry
#: (:func:`_front_parts`): every entry of the owner's runs before it, one typed later
#: too. A restart hands it back as a waiting card (:func:`_is_durable_queue_entry`).
OWNER_CUT_OPENER_KEY = "_owner_cut_opener"

#: Process-local queue-entry key: the owner's message queued because the running
#: turn could not take it (its prompt was over) while that turn still held
#: steers of the owner's it had not put back. Those were sent first, so they go
#: back ahead of it (:func:`owner_steers_at`). The hand-off drops the mark.
SENT_AFTER_TURN_STEERS_KEY = "_sent_after_turn_steers"


def names_non_person_actor(item: Any) -> bool:
    """Whether *item*'s ``meta.turnActor`` (``chat_delivery.TURN_ACTOR_META_KEY``)
    names an app, a cron or a crew sender; a person's own send carries none, or
    ``user``. Read off a queue entry or a transcript row, it only ever takes a
    person's or the owner's rights away, never grants one.
    """
    meta = item.get("meta") if isinstance(item, dict) else None
    return isinstance(meta, dict) and meta.get("turnActor") not in (None, "", "user")


def is_owner_queue_entry(item: Any) -> bool:
    """Whether *item* is the owner's own words: the owner typed it on the
    dashboard, not through a channel, and no app, cron or crew actor sent it.

    Read from the marks only the queue's producers set (a restored entry has
    none), so no text or code a caller names can make an entry the owner's.
    """
    if not isinstance(item, dict):
        return False
    return (
        item.get("_directive_owner_origin") is True
        and item.get("_directive_user_origin") is True
        and not item.get("_directive_channel_origin")
        and not names_non_person_actor(item)
    )


def _front_parts(queue: list[dict[str, Any]]) -> tuple[int, Callable[[Any], bool]]:
    """The runner's leading retries, and a test for a sub-agent completion.

    A retry finishes a turn that already ran, so nothing goes ahead of it: a
    recovery entry, or a failed agent run's entries put back as its retry
    (``AGENT_RUN_RETRY_KEY``). A child's result and a person's message drain in
    arrival order (the sub-agent hold, ``queue_drain.hold_users``), so a
    completion that came before the owner's first entry stays ahead of the owner's
    entries."""
    # Local: chat_utils_injected_rows imports this module at load.
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        AGENT_RUN_RETRY_KEY,
        SUBAGENT_COMPLETION_KIND,
        is_synthetic_recovery_item,
    )

    lead = 0
    while (
        lead < len(queue)
        and (is_synthetic_recovery_item(queue[lead]) or queue[lead].get(AGENT_RUN_RETRY_KEY))
        and not queue[lead].get(OWNER_CUT_OPENER_KEY)
    ):
        lead += 1
    return (
        lead,
        lambda item: isinstance(item, dict) and item.get("kind") == SUBAGENT_COMPLETION_KIND,
    )


def after_owner_front(queue: list[dict[str, Any]]) -> int:
    """The index just past the queue's front: the runner's retries that lead
    it, then the completions and owner's entries that follow them. Text no
    person sent and put back at the head goes here, so it never runs ahead of
    the owner.

    A card whose editor is open (``queue_edit_hold``) with one of his entries
    behind it in that run is inside his front (:func:`put_owner_entries_first`
    leaves it there), so it is stepped over too; one with none of his behind it
    ends the front. A card that front kept stays inside it once its hold ends
    (:data:`OWNER_FRONT_KEPT_KEY`): it has not moved, so neither does the point."""
    # Local: queue_edit_hold's imports load this module.
    from kiro_crew.dashboard.queue_edit_hold import edit_held

    index, completion = _front_parts(queue)
    end = index
    while index < len(queue) and (
        completion(queue[index])
        or is_owner_queue_entry(queue[index])
        or edit_held(queue[index])
        or queue[index].get(OWNER_FRONT_KEPT_KEY) is True
    ):
        item = queue[index]
        index += 1
        # A held card counts only once an owner entry behind it does, and a
        # completion behind a held card counts with that owner entry.
        if is_owner_queue_entry(item) or (completion(item) and end == index - 1):
            end = index
    return end


def put_owner_entries_first(queue: list[dict[str, Any]]) -> bool:
    """Move every owner entry to the front, in its order, behind only the
    runner's leading retries and the sub-agent completions queued before his
    first entry; every other entry keeps its order behind them. Return whether
    the order changed, so the caller tells open tabs.

    The one hop over another row: a completion that arrived before him moves up
    with him, past the rows he passes, so it still runs before him. A card whose
    editor is open (``queue_edit_hold``) is never passed either: one queued before
    his last entry moves up with his entries, in its place among them."""
    # Local: queue_edit_hold's imports load this module.
    from kiro_crew.dashboard.queue_edit_hold import edit_held

    lead, completion = _front_parts(queue)
    rest = queue[lead:]
    mine = [i for i, item in enumerate(rest) if is_owner_queue_entry(item)]
    if not mine:
        return False
    ahead = [item for item in rest[: mine[0]] if completion(item)]
    owners = [
        item
        for i, item in enumerate(rest)
        if is_owner_queue_entry(item)
        or (i < mine[-1] and edit_held(item) and not any(item is a for a in ahead))
    ]
    # A card kept among the owner's entries is marked so the put-back point
    # still steps over it once its hold ends; one sorted behind them loses it.
    for item in rest:
        if not is_owner_queue_entry(item) and any(item is o for o in owners):
            item[OWNER_FRONT_KEPT_KEY] = True
        else:
            item.pop(OWNER_FRONT_KEPT_KEY, None)
    others = [item for item in rest if not any(item is a for a in ahead + owners)]
    if all(a is b for a, b in zip(rest, ahead + owners + others)):
        return False
    queue[lead:] = ahead + owners + others
    return True


def owner_steers_at(queue: list[dict[str, Any]]) -> int:
    """Where a turn's own steers of the owner's go back (read and owed again, or
    unread): past the owner's front (:func:`after_owner_front`), but ahead of the
    first owner's message sent after them (:data:`SENT_AFTER_TURN_STEERS_KEY`), so
    the owner's words run in the order sent. Nothing already queued moves."""
    front = after_owner_front(queue)
    return next(
        (i for i, item in enumerate(queue[:front]) if item.get(SENT_AFTER_TURN_STEERS_KEY)),
        front,
    )


def owner_front_order(queue: list[dict[str, Any]], queue_id: str) -> list[str] | None:
    """When the entry *queue_id* is the owner's, put his entries first
    (:func:`put_owner_entries_first`). Return the queue's new order when it
    changed, for :func:`broadcast_queue_order`; else None.

    Called by every path that queues his send: whatever queued it (a refused
    steer, his Queue pick, a hold on an idle slot), it runs next."""
    entry = next((item for item in queue if item.get("id") == queue_id), None)
    if not is_owner_queue_entry(entry) or not put_owner_entries_first(queue):
        return None
    return [item["id"] for item in queue]


def broadcast_queue_order(state: Any, slot: Any, order: list[str]) -> None:
    """Re-seat the queued rows in *order* and send open tabs one
    ``queue_reorder`` frame. A tab draws a pushed card last, so a server-side
    move it is not told about leaves the tab's order wrong, and a drag from it
    could put the entry back."""
    # Local: chat_utils_injected_rows imports this module at load.
    from kiro_crew.dashboard.chat_utils_injected_rows import _reorder_queued_rows

    _reorder_queued_rows(slot.messages, order)
    slot.invalidate_source_links()
    try:
        state.broadcast_ws("queue_reorder", {"slot": slot.key, "order": order})
    except Exception:
        logger.warning("queue_reorder broadcast failed (slot %s)", slot.key, exc_info=True)


def restored_card_waits(item: Any) -> bool:
    """Whether *item* is a restored card no send has let go: nobody chose it, or a
    limit held it again after a choice (``RESTORED_HELD_AGAIN_KEY``). No drain
    runs it, so no reader counts it as work coming or as a person's follow-up."""
    return (
        isinstance(item, dict)
        and bool(item.get(RESTORED_QUEUE_KEY))
        and (not item.get(RESTORED_SEND_CHOSEN_KEY) or bool(item.get(RESTORED_HELD_AGAIN_KEY)))
    )


def queue_entry_is_user_origin(item: dict[str, Any] | None) -> bool:
    """Whether a queue entry was typed by the session's own human in the dashboard.

    ``_directive_user_origin`` alone does not say that: a message from an
    allowed user in a linked Slack channel carries it TOGETHER with
    ``_directive_channel_origin``, and that author is not the dashboard's
    reader. So the entry must carry the user stamp and not the channel one.
    It must also carry no producer ``kind``: a recovery requeue
    (``chat_turn.turn_ledgers._queue_recovery``) inherits the turn's user stamp, yet its
    text is host-built from tool titles and command input, so it is not what
    the human typed.
    An entry without the user stamp (a peer, an app's own message, or one restored from disk,
    where neither stamp is kept) is not the human's and stays redacted.
    """
    return bool(
        item
        and item.get("_directive_user_origin")
        and not item.get("_directive_channel_origin")
        and not item.get("kind")
    )


#: The wire mark (``meta.personSent``) on a queued entry this session's own person
#: sent (:func:`queue_entry_is_person_sent`). The card offers Edit, and its cancel
#: puts the text back in the composer, only when the mark is there.
PERSON_SENT_WIRE_KEY = "personSent"


def queue_entry_is_person_sent(item: dict[str, Any] | None) -> bool:
    """Whether *item* is the session's own person's send, so the person's controls
    may hand its words back to them: the queue edit and the card's cancel.

    The entry's own origin decides, never who clicks: the user stamp with no
    channel stamp and no ``kind`` (:func:`queue_entry_is_user_origin`), no
    gateway-set ``session_send`` sender (``meta.relay``), and no app, cron or crew
    actor (:func:`names_non_person_actor`): an app chat slot's own code says
    whether its text was typed (``apps.chat_slot_sdk``). An entry restored from
    disk keeps no origin stamp (``sanitize_restored_queue``), so it is not one,
    whoever sent it.
    """
    meta = (item or {}).get("meta")
    return (
        queue_entry_is_user_origin(item)
        and not (isinstance(meta, dict) and meta.get("relay"))
        and not names_non_person_actor(item)
    )


#: The wire mark (``meta.agentSent``) on a queued entry another agent sent: a crew
#: actor (``meta.turnActor``) or a ``session_send`` sender (``meta.relay``), so a
#: Bot's chat draws the waiting entry as the folded row its drained row gets. An
#: object: the relay's ``senderKey`` and ``senderTitle`` when it has them, else empty.
AGENT_SENT_WIRE_KEY = "agentSent"


def queue_entry_agent_sent(item: dict[str, Any] | None) -> dict[str, str] | None:
    """The ``agentSent`` wire value of *item*, or None for an entry no agent sent."""
    meta = (item or {}).get("meta")
    if not isinstance(meta, dict):
        return None
    relay = meta.get("relay")
    if isinstance(relay, dict) and isinstance(relay.get("senderKey"), str) and relay["senderKey"]:
        keys = ("senderKey", "senderTitle")
        return {k: relay[k] for k in keys if isinstance(relay.get(k), str) and relay[k]}
    return {} if meta.get("turnActor") == "crew" else None


def is_held_queue_entry(item: dict[str, Any]) -> bool:
    """Whether *item* waits for a person: a restored card no send has let go
    (:func:`restored_card_waits`), and not a parked send the startup drain
    accepted. The slot frame's ``queue_held_depth`` and the session status count
    these as no work coming."""
    return restored_card_waits(item) and (
        bool(item.get(RESTORED_HELD_AGAIN_KEY)) or not item.get(RESTORED_BOOT_ACCEPTED_KEY)
    )


#: Marks the entry a ``session_run_queued`` chose on a running target. The verb
#: promotes it and stops the turn, and the turn's end drain reads this mark to run
#: exactly that entry next, past the child-work hold as the idle Run now does. The
#: mark lives on the entry, so it ends when the entry runs or leaves the queue.
#: Process-local like :data:`RESTORED_SEND_CHOSEN_KEY`: the writer never emits it.
RUN_NOW_CHOSEN_KEY = "_run_now_chosen"


def clear_run_now_choice(slot: Any) -> None:
    """Drop every :data:`RUN_NOW_CHOSEN_KEY` mark on *slot*; a later choice replaces it."""
    for item in getattr(slot, "_queue", None) or ():
        if isinstance(item, dict):
            item.pop(RUN_NOW_CHOSEN_KEY, None)


def run_now_chosen_id(slot: Any) -> str | None:
    """The id of the queued entry :data:`RUN_NOW_CHOSEN_KEY` marks on *slot*, if any.

    An entry a person has since edited carries their stamp and is theirs, so its
    mark does not run it past the hold.
    """
    return next(
        (
            item.get("id")
            for item in getattr(slot, "_queue", None) or ()
            if isinstance(item, dict)
            and item.get(RUN_NOW_CHOSEN_KEY)
            and not queue_entry_is_user_origin(item)
        ),
        None,
    )


_DURABLE_QUEUE_KEYS: tuple[str, ...] = (
    "id",
    "content",
    "meta",
    # A tab can hold a card at its last revision across a restart; restoring the
    # counter keeps the next edit above it, so the tab's ordering guard accepts it.
    "edit_rev",
)


def _is_durable_queue_entry(item: Any) -> bool:
    """True when *item* is a queued prompt a restart may hand back.

    The queue holds two populations and only one of them survives its process.
    A plain user prompt is the user's own words, waiting for the running turn
    to end: nothing outside the queue holds it, so losing it loses speech.
    Everything else in the queue is a SYSTEM entry whose meaning is bound to
    live state this process is about to lose:

    - an entry carrying ``_on_consumed`` / ``_on_irreversibly_consumed``
      acknowledges the exact automatic payload that failed, and the callback
      does not survive the restart — replaying the text without it
      acknowledges nothing;
    - an entry carrying a ``payload`` is a synthetic recovery continuation
      (``is_synthetic_payload_item``), which dispatches an action a dead turn
      announced;
    - an entry carrying a ``kind`` is an injection whose producer is gone: a
      cron notification, a subagent completion, a plan approval. Its content
      names an event, and a restart is not that event happening again.

    One kind is the exception: a heartbeat prompt (``HEARTBEAT_PROMPT_KIND``)
    carries a finished task's report, which nothing else delivers into this
    chat, so it is kept as the plain prompt it would be without the kind. The
    writer emits no kind (:data:`_DURABLE_QUEUE_KEYS`) and the reader restores
    none (:func:`sanitize_restored_queue`), so the restored entry is that plain
    prompt: what a heartbeat prompt queued with no kind restores as.
    """
    # circular import: chat_utils_injected_rows imports this module.
    from kiro_crew.dashboard.chat_utils_injected_rows import HEARTBEAT_PROMPT_KIND

    if not isinstance(item, dict):
        return False
    content = item.get("content")
    if not isinstance(content, str) or not content:
        return False
    if item.get(OWNER_CUT_OPENER_KEY) is True:
        # The opener of a turn the owner's message cut: that turn ended, so no turn
        # marker holds it, and nothing else would say its work was not done. Kept as
        # the plain prompt it is without its kind, payload and callbacks.
        return True
    if item.get("_on_consumed") is not None or item.get("_on_irreversibly_consumed") is not None:
        return False
    if item.get("payload"):
        return False
    kind = item.get("kind")
    if kind and kind != HEARTBEAT_PROMPT_KIND:
        return False
    return True


def durable_queue_entries(
    queue: list[dict[str, Any]], *, restored_links: bool = False
) -> list[dict[str, Any]]:
    """The json-safe copies of *queue* a metadata writer may persist.

    Copies rather than aliases, so a later in-memory mutation cannot rewrite a
    dict a writer is holding. ``meta`` rides along VERBATIM (through one json
    round-trip that also proves the writer can serialize it): it carries the
    admission-time containment snapshot the drain re-validates against, and an
    entry without one fails closed into the full current-constraint set — so
    dropping it would make a restored prompt refusable for a boundary its
    author was never subject to.

    An entry whose ``meta`` cannot be serialized keeps its content and loses
    only the metadata, because the prompt is the part that cannot be
    reconstructed.

    Pure: an over-cap queue is reported by the SAVE that writes the value, not
    from here (see :func:`count_durable_candidates`). This runs on every flush
    tick through ``queue_persist_pending`` and inside a retried snapshot, so a
    warning here would repeat for as long as the queue stayed over the cap.

    A restored card is written without its parked-work link: the link lets the
    start that restored it resume the send (``_drain_restored_parked_work``) and
    no start after it, whether admission was on at that start or not.
    *restored_links* keeps it: the line as the restore read it, for its stamp.
    """
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY

    out: list[dict[str, Any]] = []
    budget = MAX_DURABLE_QUEUE_BYTES
    for item in queue:
        if not _is_durable_queue_entry(item):
            continue
        if len(out) >= MAX_DURABLE_QUEUE_ENTRIES:
            continue
        entry: dict[str, Any] = {}
        for key in _DURABLE_QUEUE_KEYS:
            if key not in item:
                continue
            value = item[key]
            if key == "meta":
                try:
                    value = json.loads(json.dumps(value))
                except (TypeError, ValueError):
                    continue
                if not isinstance(value, dict):
                    continue
                # Each paste block repeats a span of ``content``, so keeping
                # them would store the paste twice and could push a long send
                # past the budget. A restored send's row shows the full text
                # instead of chips; no words are lost.
                value.pop(PASTES_META_KEY, None)
            entry[key] = value
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            continue
        if item.get(RESTORED_QUEUE_KEY) and not restored_links and "meta" in entry:
            entry["meta"].pop(QUEUED_WORK_META_KEY, None)
        # The source channel rides along as a restriction (SOURCE_CHANNELS_KEY).
        channels = source_channels_of(item)
        if channels:
            entry[DURABLE_SOURCE_CHANNELS_KEY] = list(channels)
        cost = len(json.dumps(entry))
        if cost > budget:
            continue
        budget -= cost
        out.append(entry)
    return out


def count_durable_candidates(queue: list[dict[str, Any]]) -> int:
    """How many entries in *queue* are user prompts a restart could hand back.

    Paired with ``len(durable_queue_entries(queue))``, the difference is exactly
    how many accepted prompts the bounds refuse to persist. The send that
    accepted them is NOT rejected for it — refusing a queued send would take the
    user's words away at the one moment they cannot be re-typed from the
    transcript — so the count is what makes the shortfall visible instead of
    silent.

    Both halves must come from ONE read of the queue: see
    :func:`durable_queue_view`.
    """
    return sum(1 for item in queue if _is_durable_queue_entry(item))


def warn_if_not_durable(queue: list[dict[str, Any]], entry_id: str, slot_key: str) -> bool:
    """Report an accepted prompt the durable write will not keep. True when kept.

    The bounds refuse to persist an entry past the count cap or the byte budget,
    and the send is still ACCEPTED: refusing a queued send takes the user's words
    away at the one moment they cannot be re-typed from the transcript. That
    leaves the accept as the only place the difference can be told, and it has to
    be told somewhere — an accepted prompt that a restart drops is the exact
    silence this whole change exists to end, so it must not move from the prompt
    to its acknowledgment and stop there.

    So it is told at WARNING in the gateway log, naming the slot, the entry, how
    many candidates the queue holds and how many the write keeps. Both the
    verdict and the reason are read off the writer's OWN output rather than
    re-derived: an entry absent from a full set was refused by the count cap, and
    absent from a short one by the byte budget. The two ceilings interact — a
    large prompt can be refused at position 3 — so anything that re-implemented
    them here would answer differently from the writer for exactly the entries
    this exists to report.
    """
    if not entry_id:
        return False
    snapshot = list(queue)
    kept = durable_queue_entries(snapshot)
    if any(entry.get("id") == entry_id for entry in kept):
        return True
    candidates = count_durable_candidates(snapshot)
    reason = (
        "queue holds the {} durable entries it may".format(MAX_DURABLE_QUEUE_ENTRIES)
        if len(kept) >= MAX_DURABLE_QUEUE_ENTRIES
        else "entry does not fit the {}-byte durable budget".format(MAX_DURABLE_QUEUE_BYTES)
    )
    logger.warning(
        "Slot %s queued prompt %s is accepted but NOT persisted (%s); "
        "%d candidate(s) queued, %d carried, so a restart before it runs drops it",
        slot_key,
        entry_id,
        reason,
        candidates,
        len(kept),
    )
    return False


def refused_durable_ids(queue: list[dict[str, Any]]) -> set[str]:
    """The ids of the queued user prompts the durable write will not keep, read off
    :func:`durable_queue_entries`' own output as :func:`warn_if_not_durable` is."""
    kept = {entry["id"] for entry in durable_queue_entries(queue)}
    return {item["id"] for item in queue if _is_durable_queue_entry(item)} - kept


def durable_queue_view(queue: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """The durable entries of *queue* and its candidate count, from ONE read.

    The shortfall the save reports is ``count - len(entries)``, and that
    subtraction is only true of a single observation. Taking the two halves from
    separate reads of a LIVE queue makes an ordinary prompt that merely arrived
    between them look like one the bounds refused: the operator is then told a
    prompt exceeded the durable bounds when it is simply owed to the next save.
    A list copy is what makes the pair one observation.
    """
    snapshot = list(queue)
    return durable_queue_entries(snapshot), count_durable_candidates(snapshot)


def queue_persist_signature(entries: list[dict[str, Any]]) -> str:
    """A stable identity for one durable queue value.

    The periodic flush compares this against what it last wrote, which is what
    makes durability independent of the call site: a queue mutated in place —
    a reorder, a plan-approval filter, a force-stop clear — drifts from the
    persisted signature and is picked up on the next pass, without every such
    site having to remember to mark the slot dirty.
    """
    return hashlib.sha256(
        json.dumps(entries, sort_keys=True, ensure_ascii=False).encode("utf-8", "replace")
    ).hexdigest()


#: The signature of an empty queue, and the value a fresh slot starts at. A
#: slot with nothing queued owes no write: starting it here rather than at ``""``
#: is what keeps the drift check from making every newborn slot save itself once
#: — a save rewrites the transcript, and an unnecessary one invalidates every
#: cache keyed on the file's mtime (the session-intent summary among them). A
#: queue that WAS persisted and has since emptied still drifts, because its
#: stored signature is that of the non-empty value.
EMPTY_QUEUE_SIGNATURE = queue_persist_signature([])


def _restored_source_channels(item: dict[str, Any]) -> tuple[str, ...]:
    """The source-channel restriction of a persisted entry.

    Restored because it can only refuse a turn. A value present but not a list
    of channel ids fails closed to :data:`UNREADABLE_SOURCE_CHANNEL`, which
    admission refuses; an absent key restores no restriction.
    """
    if DURABLE_SOURCE_CHANNELS_KEY not in item:
        return ()
    raw = item.get(DURABLE_SOURCE_CHANNELS_KEY)
    if (
        not isinstance(raw, list)
        or not raw
        or len(raw) > 8
        or not all(isinstance(ch, str) and ch and len(ch) <= 64 for ch in raw)
    ):
        return (UNREADABLE_SOURCE_CHANNEL,)
    return tuple(raw)


def sanitize_restored_queue(raw: object) -> list[dict[str, Any]]:
    """Validate a persisted ``queued_prompts`` value back into queue entries.

    On-disk metadata is a trust boundary (the file can be edited or corrupted
    outside the gateway), so every field is re-checked instead of trusted, and
    anything the durable writer never emits is dropped rather than carried: a
    restored entry must not arrive wearing a ``kind``, a ``payload``, or a
    callback key, because each of those changes what the drain DOES with it.

    Provenance is dropped for the same reason and matters most:
    ``_directive_user_origin``, ``_directive_channel_origin``,
    ``_directive_owner_origin`` and the entry's
    ``meta`` turn actor are never restored, so a restored entry is non-directive
    and actor-less by construction. The drain
    reduces the consumed entries' flags into the authenticated-human authority a
    directive is admitted under, and this line is an ordinary writable file — a
    carried flag would be authority granted to whoever edited it. The writer does
    not emit them either (:data:`_DURABLE_QUEUE_KEYS`); dropping them here is the
    reader's half of the same rule, so a hand-added flag buys nothing.

    ``meta``'s admission-time containment snapshot goes the same way, and the
    asymmetry there is sharper still. The drain's re-check
    (``newly_held_constraints``) treats a constraint the entry recorded as
    already-held as "not a change", so an ABSENT snapshot fails closed against
    every currently-held constraint while a FORGED all-True one reports nothing
    newly held and fails OPEN — a hand-written entry would drain into a linked or
    mirrored slot and republish to an audience its admission never contemplated.
    Stripping the key restores the fail-closed baseline: the entry is re-checked
    against the constraints that hold NOW, the only set this process can vouch
    for. The rest of ``meta`` rides along, because it carries the sender's own
    plumbing (``sendId``, attachments) that decides nothing about audience.

    Capped at :data:`MAX_DURABLE_QUEUE_ENTRIES` entries and
    :data:`MAX_DURABLE_QUEUE_BYTES` of serialized content, the SAME two ceilings
    the persist path admits, costed against the SAME key projection — because the
    writer's bounds only bound what this gateway wrote, and the line it reads back
    can have been edited or corrupted to carry more. Whatever is admitted here is
    retained in the live slot, re-projected to every websocket client and
    re-serialized by every later save, so an unbounded read would let one
    hand-edited line cost the process memory and work forever, not just once at
    parse time. An entry that does not fit is dropped whole: a truncated prompt
    handed back as the user's own words is worse than one reported as not
    carried.

    A third ceiling, :data:`MAX_DURABLE_QUEUE_SCAN`, bounds how much of the raw
    value is INSPECTED at all: the caller that applies a restored session runs on
    the event loop, so walking every entry of an arbitrarily long list — even to
    reject it — is startup work that blocks chat and the heartbeat.
    """
    if not isinstance(raw, list):
        return []
    # Local import: session_control reaches this module through state, so taking
    # the key at module level would close an import cycle.
    from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
    from kiro_crew.dashboard.chat_utils_injected_rows import COMPOSER_SEND_META
    from kiro_crew.dashboard.session_control import (
        CHANNEL_RECIPIENT_META_KEY,
        QUEUED_CONTAINMENT_META_KEY,
        SEND_ORIGIN_META_KEY,
    )

    entries: list[dict[str, Any]] = []
    budget = MAX_DURABLE_QUEUE_BYTES
    skipped = 0
    # Bound the READ, not only the retention: see MAX_DURABLE_QUEUE_SCAN. The
    # unscanned tail is counted as skipped rather than dropped quietly, so the
    # warning below states the real number of prompts not handed back.
    scanned = raw[:MAX_DURABLE_QUEUE_SCAN]
    skipped += len(raw) - len(scanned)
    for index, item in enumerate(scanned):
        if len(entries) >= MAX_DURABLE_QUEUE_ENTRIES:
            # Stop, do not keep walking: the remaining items cannot be admitted,
            # and counting them is all that is left to do.
            skipped += len(scanned) - index
            break
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content:
            continue
        entry_id = item.get("id")
        entry: dict[str, Any] = {
            # A missing or invalid id gets a fresh one so the entry stays
            # addressable: every queue mutation the user can reach (promote,
            # edit, delete) is keyed by id.
            "id": entry_id if isinstance(entry_id, str) and entry_id else uuid.uuid4().hex[:12],
            "content": content,
            # Restored entries are plain user prompts by construction; the
            # empty kind is what keeps them out of the system-injection paths.
            "kind": "",
            # PROCESS-LOCAL, and never round-trips: the writer admits only
            # ``_DURABLE_QUEUE_KEYS`` (id, content, meta, edit_rev), so this key cannot be
            # set by editing the line -- which is the whole point of having it.
            # It records that this entry's provenance was established by a
            # previous process and cannot be vouched for by this one, which is
            # what :data:`RESTORED_QUEUE_KEY` is read for.
            RESTORED_QUEUE_KEY: True,
        }
        edit_rev = item.get("edit_rev")
        if isinstance(edit_rev, int) and not isinstance(edit_rev, bool) and edit_rev > 0:
            entry["edit_rev"] = edit_rev
        restriction = _restored_source_channels(item)
        if restriction:
            entry[SOURCE_CHANNELS_KEY] = restriction
        meta = item.get("meta")
        if isinstance(meta, dict):
            # The admission-time containment snapshot is stripped for the same
            # reason the provenance flags are, and the asymmetry it would
            # otherwise leave is sharper: the drain's re-check treats a
            # constraint the entry recorded as already-held at admission as "not
            # a change", so an ABSENT snapshot fails closed against every
            # currently-held constraint while a FORGED all-True one reports
            # nothing newly held and fails OPEN. A hand-written entry could then
            # drain into a linked or mirrored slot and republish to an audience
            # its admission never contemplated. Dropping the key restores the
            # fail-closed baseline: a restored entry is re-checked against the
            # constraints that hold NOW, which is the only set this process can
            # vouch for. The cost is narrow — an unlinked, unmirrored slot has no
            # boolean constraint held, so the ordinary restore is unchanged.
            # The TURN ACTOR goes with it, and for the plainer version of the
            # same argument. It names WHO authored the entry -- an app, a cron, a
            # sub-agent -- and the drain turns that into what the turn is allowed
            # to do: `model.route` admits only an actor of `user`, so an entry
            # whose stamp a file editor removed drains as the person's and gets an
            # owner-scoped model decision spent on an app's prompt. Restored, the
            # stamp is worth exactly what the file is worth, so it is dropped and
            # the drain re-derives what it can from the entry's `kind`, which the
            # writer never emits either. A restored app entry therefore carries no
            # actor at all -- the same fail-closed baseline the flags above get.
            #
            # The SENDING SLOT goes with them, and it is the sharpest of the
            # first three because the value is not merely read, it names a WRITE
            # TARGET: the drain resolves the recipient of its drop notice from
            # this key alone and appends the entry's own text there
            # (`session_control.notify_send_origin_dropped`). Carried back off
            # the line verbatim, an edited stamp turns a file write into a
            # transcript row in a session the editor does not own, with the
            # entry's content as its body. Nothing in the entry can attest to
            # who sent it, so the key is worth exactly what the file is worth
            # and is dropped. The cost is one notice: a relay that outlives a
            # restart and is then dropped reports to nobody, while the RELAY
            # itself still survives -- which is what putting the stamp in
            # ``meta`` rather than a consumption callback buys, since a
            # callback-carrying entry is not persisted at all.
            #
            # The CHANNEL RECIPIENT stamp goes for the same reason with a wider
            # blast radius: it names a conversation on a network surface and the
            # drop notice would carry the entry's text there, so an edited stamp
            # would turn a file write into an outbound channel message.
            #
            # The COMPOSER SEND mark goes too: it lets an entry drain past the
            # sub-agent hold (``releases_past_subagent_hold``), a path that never
            # runs the drain's containment sweep. Restored, a composer send is
            # an ordinary card that waits for the user like every other one.
            entry["meta"] = {
                k: v
                for k, v in meta.items()
                if k
                not in (
                    QUEUED_CONTAINMENT_META_KEY,
                    TURN_ACTOR_META_KEY,
                    SEND_ORIGIN_META_KEY,
                    CHANNEL_RECIPIENT_META_KEY,
                    COMPOSER_SEND_META,
                )
            }
        try:
            # Costed against the same key projection the WRITER admits
            # (:data:`_DURABLE_QUEUE_KEYS`, which has no ``kind``), not against
            # the entry handed back. Charging the reader for a key the writer
            # never emitted makes the reader's budget the smaller of the two, and
            # a queue persisted just under the ceiling would then drop its tail
            # on the way back in — losing a prompt that WAS durably written,
            # which is the one outcome this whole value exists to prevent.
            cost = len(json.dumps({k: v for k, v in entry.items() if k in _DURABLE_QUEUE_KEYS}))
        except (TypeError, ValueError):
            # ``meta`` came off an untrusted line: a value json cannot re-emit
            # would also break every later save of this slot.
            continue
        if cost > budget:
            skipped += 1
            continue
        budget -= cost
        entries.append(entry)
    if skipped:
        logger.warning(
            "%d persisted queued prompt(s) exceed the durable queue bounds and "
            "are not restored; %d handed back",
            skipped,
            len(entries),
        )
    return entries


async def drain_restored_parked_sends(state: Any) -> None:
    """After slot restore: resume accepted parked sends, then proven peer notes.

    The peer notes go second, after admission has reconciled and owed notes have
    landed, so a note never takes the boot turn of an accepted parked card on the
    same slot; a proven note behind a turn that card started runs at its end. It
    runs whether or not admission is on, and whatever the first pass did.
    """
    failure: Exception | None = None
    try:
        await _drain_restored_parked_work(state)
    except Exception as exc:  # a cancellation is not caught: nothing runs after it
        failure = exc
    try:
        await peer_note_receipts.deliver_restored(state)
    except Exception:
        logger.warning("restored peer notes could not be delivered", exc_info=True)
    if failure is not None:
        raise failure


async def _drain_restored_parked_work(state: Any) -> None:
    """Resume accepted parked sends after slot restore, through the ordinary drain.

    Ordinary restored cards still wait for a person. A durable parked work row
    proves this card was accepted for dispatch; it grants no authority to its
    restored metadata. The drain revalidates containment and admits it afresh.

    The row proves that for one start only: the one whose own reconciliation
    ended it as never started (``host_hooks.restart_unstarted``). The drain never
    touches the row again, so at any later start it reads the same whether its
    card was sent, held again or never started, and the queue line may still
    list a card that went. Such a card is not accepted: it waits for a person's
    press, with its words. A row a person's stop ended is still accepted, because
    the drain removes that card instead of sending it. A start that finds
    admission off resumes nothing, also when admission comes on later in it.
    """
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.shared_crew import admission_gate, host_hooks
    from kiro_crew.shared_crew.admission import OperationState, ReasonCode
    from kiro_crew.shared_crew.admission_entry import queued_work_ids

    service = admission_gate.installed_service()
    if service is None or not service.enabled:
        if service is not None:
            host_hooks.close_restart_unstarted(state)
        return
    await service.ensure_ready()
    await host_hooks.deliver_owed_notes(state)
    unstarted = host_hooks.restart_unstarted(state)
    accepted: dict[str, frozenset[str]] = {}
    marked: list[tuple[dict[str, Any], str]] = []
    for slot in list(state._slots.values()):
        queue_ids: set[str] = set()
        for entry in list(slot._queue):
            if not entry.get(RESTORED_QUEUE_KEY):
                continue
            for work_id in queued_work_ids([entry]):
                work = await service.current_work(work_id)
                if (
                    work is not None
                    and work.session_key == effective_session_key(slot)
                    and work.extra.get(admission_gate.PARKED_KEY)
                    and work.runtime is None
                    and work.state is OperationState.CANCELLED
                    and (
                        work.reason is ReasonCode.CANCELLED_BY_USER
                        or (work.reason is None and work_id in unstarted)
                    )
                ):
                    queue_ids.add(entry["id"])
                    marked.append((entry, work_id))
                    break
        if queue_ids:
            accepted[slot.key] = frozenset(queue_ids)
    # Marked once the scan is done: a store read that raises part-way leaves no mark behind.
    # The proof is spent with the mark, so no later scan of this start accepts the card again.
    for entry, work_id in marked:
        entry[RESTORED_BOOT_ACCEPTED_KEY] = True
        unstarted.discard(work_id)
    from kiro_crew.dashboard.chat_runner import _RESTORED_DRAIN_IDS
    from kiro_crew.memory_startup import memory_startup_preparing

    token = _RESTORED_DRAIN_IDS.set(accepted)
    try:
        keys = list(accepted)
        memory_task = state.memory_startup_task
        if keys and (
            (memory_task is None and memory_startup_preparing())
            or (memory_task is not None and not memory_task.done())
        ):
            task = asyncio.create_task(_drain_after_memory_task_publication(state, keys))
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
            task.add_done_callback(lambda _done: _release_boot_acceptance(state, keys))
        else:
            try:
                await _drain_parked_queues(state, keys)
            finally:
                _release_boot_acceptance(state, keys)
    finally:
        _RESTORED_DRAIN_IDS.reset(token)


def _release_boot_acceptance(state: Any, keys: list[str]) -> None:
    """End the startup drain's attempt: an accepted card it did not start waits
    for a person like any other restored card, so readers stop counting it as
    work coming. A started card's successor is picked by id, not by this mark."""
    released = False
    for key in keys:
        slot = state._slots.get(key)
        for item in slot._queue if slot is not None else ():
            released = item.pop(RESTORED_BOOT_ACCEPTED_KEY, False) or released
    if released:
        state.push_slots_update()


# Startup publishes the memory task after restoring slots; there is no event for that assignment.
_MEMORY_TASK_POLL_SECONDS = 0.1


async def _drain_after_memory_task_publication(state: Any, keys: list[str]) -> None:
    """Hand restored sends to the ordinary memory wait once startup publishes its task."""
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues
    from kiro_crew.memory_startup import memory_startup_preparing

    while state.memory_startup_task is None and memory_startup_preparing():
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=_MEMORY_TASK_POLL_SECONDS)
            return
        except asyncio.TimeoutError:
            pass
    if state.memory_startup_task is not None:
        try:
            await asyncio.shield(state.memory_startup_task)
        except Exception:
            logger.warning("Memory preparation failed; restored sends remain queued", exc_info=True)
            return
    await _drain_parked_queues(state, keys)


def _delivery_key(content: str) -> str:
    """Return a compact identity that survives queue-entry ID replacement."""
    return hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32]


#: Meta keys a queued send's attachment lists ride under, each with the marker
#: word its ``[<marker> N] path`` tokens use. ``files`` is the image-free list
#: ``[attached_file N]`` markers index into, ``dirs`` the folder list
#: ``[attached_dir N]`` markers index into. Defined here, on the queue entry's
#: own module, because every dashboard module that reads them sits downstream.
ATTACHMENT_META_KEYS: tuple[str, ...] = ("files", "dirs")
_ATTACHMENT_MARKERS: dict[str, str] = {"files": "attached_file", "dirs": "attached_dir"}

#: Queue-entry meta key: an earlier attempt of this queued prompt already ran its
#: ``UserPromptSubmit`` fire, so the next attempt's prompt hooks are told it is a
#: replay (``"replay": true``). ``_queue_recovery`` writes it, and Resume's
#: re-send (``turn_failures._unsent_resend``) carries it; the drain unions it
#: into the row's meta, where the next attempt reads it, and an edit
#: that changes the words drops it. Defined here for the same reason as the
#: lists above.
PROMPT_HOOKS_RAN_META = "promptHooksRan"


def _marker_spans(content: str, marker: str, index: int, path: str) -> list[tuple[int, int]]:
    """Every span of the exact ``[<marker> <index>] <path>`` token in *content*.

    The path must end at a whitespace or the end of the text: a bare substring
    test would keep ``/tmp/report.pdf`` alive through ``/tmp/report.pdf.bak``,
    and a bare replace would rewrite the ``[attached_file 2] /tmp/b`` prefix of
    ``[attached_file 2] /tmp/bak`` -- one is a removed attachment drawing a card
    again, the other is a caption silently altered.
    """
    token = f"[{marker} {index}] {path}"
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        at = content.find(token, start)
        if at < 0:
            return spans
        end = at + len(token)
        if end == len(content) or content[end].isspace():
            spans.append((at, end))
        start = at + 1


def _renumber_marker(content: str, marker: str, old: int, new: int, path: str) -> str:
    """Rewrite each exact ``[<marker> <old>] <path>`` token to index *new*."""
    replacement = f"[{marker} {new}] {path}"
    for at, end in reversed(_marker_spans(content, marker, old, path)):
        content = content[:at] + replacement + content[end:]
    return content


_QUOTE_ATTRIBUTION = {
    "user": "— quoting an earlier message from the user",
    "assistant": "— quoting an earlier message from the assistant",
}


def quote_block(quote: Any) -> str | None:
    """The blockquote a ``meta.quote`` record serializes to, or ``None``.

    Mirrors the dashboard's ``quoteBlock`` (``chat-core/composer/messageQuote.ts``)
    byte for byte: the card the client draws strips exactly this block from
    the head of the row, so a record whose block is absent from the text has
    nothing to point at.
    """
    if not isinstance(quote, dict):
        return None
    text, role = quote.get("text"), quote.get("role")
    # ``role`` is type-gated before the dict lookup: a restored queue file is an
    # untrusted boundary, and an unhashable role must refuse the record, not
    # raise out of the edit that reads it.
    if not isinstance(text, str) or not isinstance(role, str) or role not in _QUOTE_ATTRIBUTION:
        return None
    return "\n".join("> " + line for line in [*text.split("\n"), _QUOTE_ATTRIBUTION[role]])


def prune_quote_meta(meta: Any, content: str) -> None:
    """Drop an entry's ``meta.quote`` when an edit took its block out of *content*.

    The drained row's card is drawn from the record and the record's block is
    stripped from the text; a record whose block the edit removed or changed
    would draw a card over text that does not open with it -- a stale card
    beside raw ``>`` lines. The edit keeps whatever the user wrote; only the
    card's claim is withdrawn.
    """
    if not isinstance(meta, dict) or "quote" not in meta:
        return
    block = quote_block(meta.get("quote"))
    if block is None or not content.startswith(block):
        meta.pop("quote", None)


def prune_attachment_meta(meta: Any, content: str, previous: str) -> str:
    """Reconcile an entry's attachment lists with an edited *content*.

    An edit to a queued message can remove a ``[attached_file N] path`` marker;
    the agent then receives text without that path and never gets the file, so
    a list still naming it would make the drained row show a card for an
    attachment that was never delivered. Each list is filtered in place to the
    entries the edit did not remove (order kept; a list left empty is removed),
    and the surviving markers in the text are renumbered to the filtered list's
    positions. The renumbering is what keeps a spaced path lossless: the
    renderer reads ``files[N-1]`` for marker ``N`` and, when the two disagree,
    falls back to a whitespace-bounded capture of the marker text -- which
    would hand back ``/tmp/My`` for ``/tmp/My Report.pdf``.

    "Removed by the edit" means the exact numbered marker was in *previous*
    (the entry's text before this edit) and is not in *content*. An entry the
    previous text never named is out of the edit's reach and is kept as-is: a
    send can carry a list entry with no marker (a caller that stamps
    ``meta.files`` on markerless text; a path the list redacted while the text
    kept it verbatim, so the two spellings differ), and the edit did not take
    that attachment away from the agent -- dropping it would make the drained
    row lose an attachment the user never touched. Returns the content to
    store; it equals *content* whenever nothing was pruned.
    """
    if not isinstance(meta, dict):
        return content
    for key in ATTACHMENT_META_KEYS:
        raw = meta.get(key)
        if not isinstance(raw, list):
            continue
        marker = _ATTACHMENT_MARKERS[key]
        indexed = [(i + 1, p) for i, p in enumerate(raw) if isinstance(p, str) and p]
        kept = [
            (old, p)
            for old, p in indexed
            if _marker_spans(content, marker, old, p) or not _marker_spans(previous, marker, old, p)
        ]
        if len(kept) == len(indexed):
            continue
        for new, (old, p) in enumerate(kept, start=1):
            if new != old:
                content = _renumber_marker(content, marker, old, new, p)
        if kept:
            meta[key] = [p for _, p in kept]
        else:
            meta.pop(key, None)
    return content


class SlotQueueRepository:
    """Mutate the current facade-owned queue and delivery ledger.

    Every operation receives its owner explicitly.  Replay and cleanup paths
    replace ``_queue`` and ``_subagent_delivery_pending`` wholesale, so keeping
    either container on this repository would split the slot into two states.
    """

    def __init__(
        self,
        *,
        id_provider: Callable[[], str] | None = None,
        timestamp_provider: Callable[[], str] | None = None,
        delivery_key: Callable[[str], str] = _delivery_key,
        max_pending_deliveries: Callable[[], int] | None = None,
    ) -> None:
        self._id_provider = id_provider or (lambda: uuid.uuid4().hex[:12])
        self._timestamp_provider = timestamp_provider or (
            lambda: datetime.now(timezone.utc).isoformat()
        )
        self._delivery_key = delivery_key
        self._max_pending_deliveries = max_pending_deliveries or (
            lambda: MAX_PENDING_SUBAGENT_DELIVERIES
        )

    def queue_append(
        self,
        owner: Any,
        content: str,
        kind: str = "",
        meta: dict | None = None,
        *,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
        source_channels: tuple[str, ...] = (),
    ) -> str:
        """Append an entry and return its process-local queue ID.

        *source_channels* are on the entry before it joins the queue, so no write
        of the queue can carry the entry without them.
        """
        queue_id = self._id_provider()
        item: dict[str, Any] = {
            "id": queue_id,
            "content": content,
            "kind": kind,
        }
        # Append deliberately retains the producer's metadata object: enqueue
        # sites can finish populating structured facts after constructing it.
        if meta:
            item["meta"] = meta
        if directive_user_origin:
            item["_directive_user_origin"] = True
        if directive_channel_origin:
            item["_directive_channel_origin"] = True
        if directive_owner_origin:
            item["_directive_owner_origin"] = True
        if _named_channels(source_channels):
            item[SOURCE_CHANNELS_KEY] = _named_channels(source_channels)
        owner._queue.append(item)
        owner._note_enqueue()
        # A ``session_send`` note gets its receipt here, so a restart can prove it.
        peer_note_receipts.note_appended(owner, item)
        # Its queue wait starts now, timed beside the entry for the reason note_enqueue gives.
        trace_steps.note_queued(queue_id)
        queue_age.note_queued(owner, queue_id)
        return queue_id

    def note_enqueue(self, owner: Any) -> None:
        """Record queue activity beside, rather than inside, an entry."""
        # Queue dicts are compared wholesale on the wire and in persistence
        # tests; placing the clock there would make their shape time-dependent.
        owner._last_enqueue_ts = self._timestamp_provider()

    def queue_insert(
        self,
        owner: Any,
        index: int,
        content: str,
        kind: str = "",
        payload: str = "",
        meta: dict | None = None,
        on_consumed: Callable[[bool], None] | None = None,
        on_irreversibly_consumed: Callable[[], Awaitable[None] | None] | None = None,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
        source_channels: tuple[str, ...] = (),
    ) -> str:
        """Insert one entry while preserving retry callbacks and provenance.

        *source_channels* are on the entry before it joins the queue, as for
        :meth:`queue_append`.
        """
        queue_id = self._id_provider()
        item: dict[str, Any] = {
            "id": queue_id,
            "content": content,
            "kind": kind,
            "payload": payload,
        }
        # Insert is the recovery path: its process-local retry entry owns a
        # snapshot, so later producer mutation must not rewrite queued facts.
        if meta:
            item["meta"] = dict(meta)
        if on_consumed is not None:
            item["_on_consumed"] = on_consumed
        if on_irreversibly_consumed is not None:
            item["_on_irreversibly_consumed"] = on_irreversibly_consumed
        if directive_user_origin:
            item["_directive_user_origin"] = True
        if directive_channel_origin:
            item["_directive_channel_origin"] = True
        if directive_owner_origin:
            item["_directive_owner_origin"] = True
        if _named_channels(source_channels):
            item[SOURCE_CHANNELS_KEY] = _named_channels(source_channels)
        owner._queue.insert(index, item)
        owner._note_enqueue()
        # A peer's note put back unread gets the receipt an append gives, so a
        # restart can prove it; one marked possibly delivered gets none.
        peer_note_receipts.note_requeued(owner, item)
        queue_age.note_queued(owner, queue_id)
        return queue_id

    def queue_pop(self, owner: Any, index: int = 0) -> dict[str, Any]:
        """Remove and return the exact entry at *index*."""
        item = owner._queue.pop(index)
        # Before the caller runs it: a note that left its queue is not proven again.
        peer_note_receipts.forget_entries((item,))
        return item

    def note_pending_subagent_delivery(
        self,
        owner: Any,
        content: str,
        deliveries: list[SubagentDelivery],
    ) -> None:
        """Remember which agents a queued completion still owes delivery."""
        if not content or not deliveries:
            return
        key = self._delivery_key(content)
        owed = owner._subagent_delivery_pending.setdefault(key, [])
        known = {delivery.agent_id for delivery in owed}
        for delivery in deliveries:
            if delivery.agent_id not in known:
                owed.append(delivery)
                known.add(delivery.agent_id)
        # Only the consuming row may settle an entry.  A turn tail can dequeue
        # its successor before the current settlement callback runs, so sweeping
        # merely because content left the queue would lose the successor's debt.
        while len(owner._subagent_delivery_pending) > self._max_pending_deliveries():
            owner._subagent_delivery_pending.pop(next(iter(owner._subagent_delivery_pending)))

    def owes_subagent_delivery(self, owner: Any, contents: list[str]) -> bool:
        """Return whether any named completion has unsettled delivery debt."""
        return any(
            self._delivery_key(content) in owner._subagent_delivery_pending for content in contents
        )

    def take_pending_subagent_deliveries(
        self, owner: Any, contents: list[str]
    ) -> list[SubagentDelivery]:
        """Claim delivery marks in consumed-row order and forget only those rows."""
        claimed: list[SubagentDelivery] = []
        for content in contents:
            claimed.extend(owner._subagent_delivery_pending.pop(self._delivery_key(content), []))
        return claimed

    def queue_remove_by_id(self, owner: Any, queue_id: str) -> str | None:
        """Remove the matching entry and return its content."""
        for index, item in enumerate(owner._queue):
            if item["id"] == queue_id:
                del owner._queue[index]
                peer_note_receipts.forget_entries((item,))
                return item["content"]
        return None

    def queue_edit_by_id(
        self,
        owner: Any,
        queue_id: str,
        content: str,
        *,
        directive_user_origin: bool = False,
        directive_channel_origin: bool = False,
        directive_owner_origin: bool = False,
    ) -> bool:
        """Edit a user-owned entry without changing its identity or position."""
        for item in owner._queue:
            if item["id"] != queue_id:
                continue
            # Retry callbacks settle the exact automatic payload that failed;
            # moving them to replacement text would acknowledge the wrong work.
            if "_on_consumed" in item or "_on_irreversibly_consumed" in item:
                return False
            # Only the session's own person's send is edited: the entry's own
            # origin decides, never the editor's. The edit writes the EDITOR's
            # origin onto the entry (below), so editing another sender's words
            # -- a peer's ``session_send`` note, a cron or work-ledger card, a
            # channel person's message, an app's message, a wake -- would run
            # them under the editor's marks, the owner's included. A
            # system-injection kind is refused for its own reason too: it decides
            # how the drain writes the row, so the editor's words would drain as
            # machine-authored. A card restored from disk keeps no origin
            # (``sanitize_restored_queue``), so it is refused whoever sent it.
            # The frontend withholds the pencil by the same mark
            # (``PERSON_SENT_WIRE_KEY``), and a gateway prompt's whole card
            # (`isNonInteractiveQueued`).
            if not queue_entry_is_person_sent(item):
                return False
            from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
            from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_STEER_META

            # The lists index the OLD text's markers; drop only what this edit
            # removed (named before, unnamed now) and renumber the survivors
            # (prune_attachment_meta). An entry the old text never named is
            # not the edit's to drop.
            previous = item.get("content")
            previous = previous if isinstance(previous, str) else ""
            # The quoted block is another message's words: a marker inside it
            # is not one of this entry's attachments, so it is neither counted
            # as removed nor renumbered. The block comes off both texts for the
            # pruning and goes back unchanged -- an edit that kept it keeps the
            # card; one that changed it falls through to `prune_quote_meta`.
            block = quote_block((item.get("meta") or {}).get("quote"))
            if block and content.startswith(block) and previous.startswith(block):
                body = prune_attachment_meta(
                    item.get("meta"), content[len(block) :], previous[len(block) :]
                )
                item["content"] = block + body
            else:
                item["content"] = prune_attachment_meta(item.get("meta"), content, previous)
            prune_quote_meta(item.get("meta"), item["content"])
            # Replacement words belong to the editor, not the automation that
            # queued them, nor the peer session whose ``session_send`` did (its
            # ``relay`` would draw the editor's words as that session's message).
            meta = item.get("meta")
            if isinstance(meta, dict):
                meta.pop(AUTOMATION_STEER_META, None)
                meta.pop("relay", None)
                # The label summarized the old text; an edited row shows its own.
                # So did the "N answers sent" fold: the edited words are no
                # longer the card's answers, and the row is drawn whole.
                if previous != item["content"]:
                    meta.pop("banner", None)
                    meta.pop(ANSWERS_META_KEY, None)
            if item["content"] != previous and isinstance(item.get("meta"), dict):
                # A code channel's Slack sender names whose words these are;
                # replacement text is the editor's, so the name goes.
                item["meta"].pop("slack_sender", None)
                # Nor are the editor's words in the linked thread, so they echo.
                item["meta"].pop(PROMPT_ON_CHANNEL_META_KEY, None)
                # Nor did any prompt hook see them: the edited entry is a new prompt.
                item["meta"].pop(PROMPT_HOOKS_RAN_META, None)
                # They are typed, too, so their mentions expand.
                item["meta"].pop(EXPANSIONS_OFF_META_KEY, None)
            item["edit_rev"] = int(item.get("edit_rev") or 0) + 1
            # Nor is the peer's receipt theirs: an edited note waits after a restart.
            peer_note_receipts.forget_entries((item,))
            if directive_user_origin:
                item["_directive_user_origin"] = True
            else:
                item.pop("_directive_user_origin", None)
            if directive_channel_origin:
                item["_directive_channel_origin"] = True
            else:
                item.pop("_directive_channel_origin", None)
            # The replacement words are the EDITOR's, so the owner mark follows
            # the editor too: an owner's queued entry rewritten by another
            # dashboard user drains without it.
            if directive_owner_origin:
                item["_directive_owner_origin"] = True
            else:
                item.pop("_directive_owner_origin", None)
            return True
        return False

    def queue_promote_by_id(self, owner: Any, queue_id: str) -> bool:
        """Move the exact matching entry to the front without rebuilding it."""
        for index, item in enumerate(owner._queue):
            if item["id"] == queue_id:
                owner._queue.insert(0, owner._queue.pop(index))
                return True
        return False
