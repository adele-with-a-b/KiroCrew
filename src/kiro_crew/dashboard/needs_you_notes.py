"""One bell note per chat that waits on the owner, raised from the slots frame.

Every ``slots`` row says what its chat waits on the owner for (``needs_you``,
``dashboard/needs_you.py``). After each slots broadcast :func:`after_broadcast`
reads the rows that broadcast built and keeps one note per waiting chat on the
notification bus:

- source :data:`SOURCE`, channel ``system.needs_you``, key ``needs-you:<slot
  key>``. A key names a note within its source, and no route lets a caller
  publish under this source, so only this module publishes, replaces or
  dismisses these notes. The note carries no ``publisher_session``: a chat's
  mute is read from its row here, and no other session's mute applies.
- **Raise**: an ask the person was not told of appeared. The note is published
  at the channel's priority; a banner and a phone push follow. The bus delivers
  a keyed replacement that is no more urgent than the note it replaces without
  either, so a raise first takes the chat's held note out of the bell. Every
  publish and dismissal of one gateway runs in the order it was decided
  (:func:`_queue`), so a later pass never lands before an earlier one.
- **Update in place**: the chat still waits and nothing new appeared. The note
  is published again only when its words changed, with ``no_banner``,
  ``no_push`` and the bridge's quiet field, so nothing alerts.
- **Settle**: nothing waits any more. One last replacement at ``passive``
  priority, so a dimmed row stays in the bell.
- A note is dismissed when its chat closed or its key went to a new chat, when
  the chat became a Crew Mode worker's, and while ``dashboard.needs_you_note``
  is off.

The rows are the one source. This module reads no store of waiting asks and no
transcript, and touches no file on the serving loop: a changed told record
marks the slot dirty, and the periodic flush writes it off the loop.

**What the person was already told of** lives on the chat's own slot
(``needs_you.TOLD_ATTR``), saved on the metadata line so a restart keeps it::

    {"ids": {"<base id>": <person stamp>}, "note": bool, "person": float, "reply": float}

``ids`` maps each told ask id, without the ``#n`` of a store's later record of
one label, to the stamp of the person's newest message when it was told; at
most :data:`TOLD_MAX`, an id that stopped waiting dropped before one that
still waits, the oldest told first. Approval ids are never kept: an approval has its own
alert and never raises this note. ``note`` says a waiting note is up.
``person`` is the stamp of the person's newest message at the last pass the
chat waited. ``reply``, kept only once it is set, is the stamp of the newest
reply a store's ask was told for.

A settled note says "Answered" only where the rows can tell: the person's
message first shows in the pass in which the asks left, so nothing waited
after it, or the store marks each ask that last waited answered. Every other
ending reads :data:`BODY_NO_LONGER_WAITING`.

An app's store alone never shouts. Its ask raises only when the store ties it
to an agent's reply in this chat (``needs_you.person_facts``) that is later
than ``reply``; however many labels a store adds for one reply, that reply
shouts once. A store ask with no such tie is told quietly: counted, shown in
the bell, no alert.

Ask ids recur (a label is used again, ``options`` is one id per chat), so an id
in the record does not silence it for ever. An ask is new when its id is not in
the record, or when the person wrote after it was told and the ask began after
that message (``needs_you.person_facts``). An ask that only went out of sight
(a turn running, set aside, the store unreadable) moves neither fact, so it
stays told. A question card's id leaves the record with the card, which is
never out of sight. Where the rows cannot tell an ended ask from a hidden one,
the note stays quiet.

Quiet cases: the first pass after the gateway starts, the first after the
note setting is turned on, and the first after the labelled-question switch
(``needs_you.counts_labelled``) flips either way, publish every waiting chat's
note quiet and record its asks as told. A chat the owner muted from its row,
and a chat whose only waiting kind is an approval, get a ``passive`` note.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from kiro_crew.dashboard.needs_you import FIELD, PERSON_FIELD, TOLD_ATTR, counts_labelled
from kiro_crew.notifications.bridge import NEEDS_YOU_CHANNEL, NEEDS_YOU_QUIET_FIELD
from kiro_crew.notifications.bus import NotificationPayload, NotificationValidationError

logger = logging.getLogger(__name__)

#: The source every needs-you note is published under.
SOURCE = "needs-you"
#: The note field a settled note carries, for the bell's dimmed row.
SETTLED_FIELD = "needs_you_settled"
#: The most told ask ids one chat keeps.
TOLD_MAX = 64
#: The longest told ask id kept; an id is a short label, card or fixed name.
TOLD_ID_MAX = 200

BODY_ANSWERED = "Answered · note settled on its own"
BODY_NO_LONGER_WAITING = "No longer waiting · note settled on its own"

_APPROVAL_PREFIX = "approval:"
_QUESTION_PREFIX = "question:"
_TITLE_MAX = 400
#: The state attribute holding this module's process memory.
_MEMORY_ATTR = "_needs_you_notes_memory"

# Strong references to in-flight note writes and dismissals: the event loop keeps only
# weak ones, so an unreferenced task can be collected before it runs.
_pending: set[asyncio.Task[Any]] = set()


@dataclass
class _Held:
    """The note this process last published for one chat."""

    #: The chat's ``incarnation``; ``None`` for a note found in the log at start.
    incarnation: Any = None
    #: ``(title, body, priority)``; ``None`` when the content is not known.
    shown: tuple[str, str, str | None] | None = None
    #: Whether the asks it showed included one that can go out of sight.
    soft: bool = True
    #: The base ids of the asks, approvals apart, that waited at the last waiting pass.
    bases: frozenset[str] = frozenset()


@dataclass
class _Memory:
    """What one gateway process remembers between passes. Never saved."""

    #: Whether a pass with rows ran since the start or since the note setting came on.
    started: bool = False
    #: The labelled-question switch as the last pass with rows read it; ``None`` before one.
    labelled: bool | None = None
    held: dict[str, _Held] = field(default_factory=dict)
    #: The last queued publish or dismissal; the next one runs after it.
    tail: asyncio.Task[None] | None = None


def note_key(slot_key: str) -> str:
    """The key of chat *slot_key*'s note."""
    return f"needs-you:{slot_key}"


def base_id(ask_id: str) -> str:
    """*ask_id* without a store's ``#n``, cut to :data:`TOLD_ID_MAX` characters."""
    return (ask_id.split("#", 1)[0] if ask_id.startswith("label:") else ask_id)[:TOLD_ID_MAX]


def clean_told(value: Any) -> dict[str, Any] | None:
    """A told record read from the metadata line, bounded; ``None`` when it holds nothing."""
    if not isinstance(value, dict):
        return None
    ids: dict[str, float] = {}
    raw = value.get("ids")
    for ask_id, stamp in raw.items() if isinstance(raw, dict) else ():
        if isinstance(ask_id, str) and 0 < len(ask_id) <= TOLD_ID_MAX and _is_stamp(stamp):
            ids[ask_id] = float(stamp)
    while len(ids) > TOLD_MAX:
        del ids[next(iter(ids))]
    note = value.get("note") is True
    if not ids and not note:
        return None
    person = value.get("person")
    told: dict[str, Any] = {
        "ids": ids,
        "note": note,
        "person": float(person) if person is not None and _is_stamp(person) else 0.0,
    }
    reply = value.get("reply")
    if reply is not None and _is_stamp(reply) and reply > 0:
        told["reply"] = float(reply)
    return told


def _is_stamp(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value
        and 0 <= value < float("inf")
    )


def _switches() -> tuple[bool, bool, bool] | None:
    """``(note, banner, push)`` from the config snapshot in memory; ``None`` when there is none."""
    from kiro_crew.config import live

    snapshot = live.snapshot()
    if snapshot is None:
        return None
    dashboard = snapshot.dashboard
    return (
        dashboard.needs_you_note is not False,
        dashboard.needs_you_banner is not False,
        dashboard.needs_you_push is not False,
    )


def _memory(state: Any) -> _Memory:
    memory = getattr(state, _MEMORY_ATTR, None)
    if not isinstance(memory, _Memory):
        memory = _Memory()
        # Notes an earlier process left in the log: their chats are judged on the
        # first pass like any other, and a note whose chat is gone is dismissed.
        prefix = note_key("")
        for note in list(getattr(state, "_notification_log", None) or ()):
            if not isinstance(note, dict) or note.get("source") != SOURCE:
                continue
            key = note.get("key")
            if isinstance(key, str) and key.startswith(prefix):
                memory.held[key[len(prefix) :]] = _Held()
        setattr(state, _MEMORY_ATTR, memory)
    return memory


def after_broadcast(state: Any, rows: list[dict[str, Any]] | None = None) -> None:
    """Keep the needs-you notes in step with *rows*, the list a slots broadcast built.

    With no *rows* (a pass that sent a patch only, a removed slot) it only
    dismisses the notes of chats that are gone. Never raises: a note must not
    cost the broadcast.
    """
    try:
        _pass(state, rows)
    except Exception:  # noqa: BLE001 -- a note must never surface into the broadcast
        logger.warning("needs-you notes not updated", exc_info=True)


def _pass(state: Any, rows: list[dict[str, Any]] | None) -> None:
    switches = _switches()
    if switches is None:
        return
    note_on, banner_on, push_on = switches
    memory = _memory(state)
    slots = getattr(state, "_slots", None) or {}
    if not note_on:
        for key in list(memory.held):
            _dismiss(state, memory, key)
        # No note is up while the setting is off; what was told stays told.
        for slot in list(slots.values()):
            told = clean_told(getattr(slot, TOLD_ATTR, None))
            if told is not None and told["note"]:
                _remember(
                    state,
                    slot,
                    told,
                    dict(told["ids"]),
                    note=False,
                    person=told["person"],
                    reply=told.get("reply", 0.0),
                )
        memory.started = False
        return
    if rows is None:
        for key in [key for key in memory.held if key not in slots]:
            _dismiss(state, memory, key)
        return
    # circular import: crew_mode loads the dashboard state facade.
    from kiro_crew.crew_mode import WORKER_FIELD

    labelled = counts_labelled()
    if labelled is not memory.labelled:
        # A flip changes which asks count in every chat at once, asks that were
        # already waiting among them: the pass after it is quiet, as a start's is.
        memory.labelled, memory.started = labelled, False
    cold = not memory.started
    noted: set[str] = set()
    for row in rows:
        row_key = row.get("key")
        slot = slots.get(row_key) if isinstance(row_key, str) else None
        # A Crew Mode worker asks its conductor, and a chat that runs on another
        # computer is that computer's to note.
        if not isinstance(row_key, str) or slot is None:
            continue
        if row.get(WORKER_FIELD) or row.get("executor") == "remote":
            continue
        noted.add(row_key)
        held = memory.held.get(row_key)
        if held is not None and held.incarnation not in (None, row.get("incarnation")):
            _dismiss(state, memory, row_key)
        _chat(state, memory, slot, row, cold=cold, banner_on=banner_on, push_on=push_on)
    for key in [key for key in memory.held if key not in noted]:
        _dismiss(state, memory, key)
    memory.started = True


def _chat(
    state: Any,
    memory: _Memory,
    slot: Any,
    row: dict[str, Any],
    *,
    cold: bool,
    banner_on: bool,
    push_on: bool,
) -> None:
    key = row["key"]
    value = row.get(FIELD)
    if value is None and key not in memory.held and getattr(slot, TOLD_ATTR, None) is None:
        return  # the usual chat: nothing waits, nothing was told, no note is held
    ask_ids = [
        ask_id
        for ask_id in (value.get("ask_ids") or () if isinstance(value, dict) else ())
        if isinstance(ask_id, str)
    ]
    facts = row.get(PERSON_FIELD)
    facts = facts if isinstance(facts, dict) else {}
    person_ts = float(facts["person_ts"]) if _is_stamp(facts.get("person_ts")) else 0.0
    standing = set(facts.get("standing_ids") or ())
    raw_replies = facts.get("store_replies")
    # Each waiting store ask's id, and the stamp of the agent's reply it names (0.0: none).
    store_replies = {
        ask_id: float(stamp)
        for ask_id, stamp in (raw_replies.items() if isinstance(raw_replies, dict) else ())
        if _is_stamp(stamp)
    }
    before = clean_told(getattr(slot, TOLD_ATTR, None)) or {"ids": {}, "note": False, "person": 0.0}
    told: dict[str, float] = dict(before["ids"])
    reply_told: float = before.get("reply", 0.0)
    waiting = [ask_id for ask_id in ask_ids if not ask_id.startswith(_APPROVAL_PREFIX)]
    bases = {base_id(ask_id) for ask_id in waiting}
    # A card is never out of sight: one that left the value has ended.
    for told_id in [told_id for told_id in told if told_id.startswith(_QUESTION_PREFIX)]:
        if told_id not in bases:
            del told[told_id]
    title = _title(row)
    held = memory.held.get(key)

    if not ask_ids:
        if not before["note"] or held is None:
            # Nothing is up to settle: no note was raised, or the bell holds none
            # for the chat (dismissed while the note setting was off, or cleared).
            _remember(
                state, slot, before, told, note=False, person=before["person"], reply=reply_told
            )
            return
        # Answered only where the rows can tell: the person's message first shows
        # in the pass the asks left in, or the store marks each of them answered.
        answered = person_ts > before["person"] or (
            bool(held.bases) and held.bases <= set(facts.get("store_answered") or ())
        )
        if row.get("running") and held.soft and not answered:
            # A turn the person did not start hides a reply's ask and may ask it
            # again: the note stays as it is until that turn ends.
            return
        body = BODY_ANSWERED if answered else BODY_NO_LONGER_WAITING
        settled_copy: dict[str, Any] = {
            "id": "needs_you_answered" if answered else "needs_you_no_longer_waiting",
            "params": {"chat": _chat_name(row)},
        }
        _publish(
            state, memory, row, title, body, "passive", quiet=True, settled=True, i18n=settled_copy
        )
        _remember(state, slot, before, told, note=False, person=person_ts, reply=reply_told)
        return

    new = [
        ask_id
        for ask_id in waiting
        if base_id(ask_id) not in told
        or (ask_id not in standing and person_ts > told[base_id(ask_id)])
    ]
    # A store's ask shouts only for a reply of this chat later than the newest
    # one a store ask was told for; any other new one is told quietly.
    loud = [
        ask_id
        for ask_id in new
        if ask_id not in store_replies or store_replies[ask_id] > reply_told
    ]
    for ask_id in new:
        # Told again: it moves to the newest end, the last to be dropped.
        told.pop(base_id(ask_id), None)
        told[base_id(ask_id)] = person_ts
        reply_told = max(reply_told, store_replies.get(ask_id, 0.0))
    while len(told) > TOLD_MAX:
        # An id that stopped waiting goes first: one that waits would shout again.
        del told[next((told_id for told_id in told if told_id not in bases), next(iter(told)))]
    count = len(ask_ids)
    words = str(value.get("first_words") or "") if isinstance(value, dict) else ""
    more = f" · and {count - 1} more" if count > 1 else ""
    body = f"{words}{more}" if words else more.removeprefix(" · ")
    # The bell draws the title and the counted words from its catalog by this id;
    # the English above stays for every reader with no catalog (push, chat route).
    chat = _chat_name(row)
    waiting_copy: dict[str, Any]
    if count > 1 and words:
        waiting_copy = {
            "id": "needs_you_waiting_more",
            "params": {"chat": chat, "words": words, "count": count - 1},
        }
    elif count > 1:
        waiting_copy = {"id": "needs_you_more", "params": {"chat": chat, "count": count - 1}}
    else:
        waiting_copy = {"id": "needs_you_waiting", "params": {"chat": chat}}
    # A muted chat's note and an approval's (it has its own alert) are history only.
    passive = row.get("muted") is True or not waiting
    priority = "passive" if passive else None
    shout = bool(loud) and not cold and not passive
    shown = (title, body, priority)
    if shout or held is None or held.shown != shown:
        _publish(
            state,
            memory,
            row,
            title,
            body,
            priority,
            quiet=not shout,
            banner_on=banner_on,
            push_on=push_on,
            soft=any(not base.startswith(_QUESTION_PREFIX) for base in bases),
            i18n=waiting_copy,
        )
    if key in memory.held:
        memory.held[key].bases = frozenset(bases)
    _remember(state, slot, before, told, note=True, person=person_ts, reply=reply_told)


def _chat_name(row: dict[str, Any]) -> str:
    name = str(row.get("title") or row.get("key") or "").strip()
    if len(name) > _TITLE_MAX:
        name = name[: _TITLE_MAX - 1] + "…"
    return name


def _title(row: dict[str, Any]) -> str:
    return f"{_chat_name(row)} needs you"


def _link(row: dict[str, Any]) -> str:
    """The chat's link, opened at the transcript row of its oldest ask when the row names one.

    ``msg`` and ``mid`` are the chat page's message deep link, read when the page
    loads: it finds the row by ``mid`` and pages back to it when it is not loaded,
    the target the sessions list lands on for the same ask
    (``website/src/pages/chat-sidebar/needsYouLanding.ts``). The ask's start time
    stands in for the row's stamp, as it does there. An ask on no row (a question
    card, an approval with no permission row) opens the chat.
    """
    link = f"/chat?sid={quote(row['key'], safe='')}"
    value = row.get(FIELD)
    mid = value.get("row_id") if isinstance(value, dict) else None
    began = value.get("oldest_ts") if isinstance(value, dict) else None
    if not (isinstance(mid, str) and mid and began is not None and _is_stamp(began)):
        return link
    try:
        stamp = datetime.fromtimestamp(began, timezone.utc).isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        return link
    msg = stamp.replace("+00:00", "Z")
    return f"{link}&msg={quote(msg, safe='')}&mid={quote(mid, safe='')}"


def _publish(
    state: Any,
    memory: _Memory,
    row: dict[str, Any],
    title: str,
    body: str,
    priority: str | None,
    *,
    quiet: bool,
    settled: bool = False,
    banner_on: bool = True,
    push_on: bool = True,
    soft: bool = True,
    i18n: dict[str, Any] | None = None,
) -> None:
    key = row["key"]
    meta: dict[str, Any] = {"slot": key}
    if quiet:
        meta[NEEDS_YOU_QUIET_FIELD] = True
    if settled:
        meta[SETTLED_FIELD] = True
    payload = NotificationPayload(
        source=SOURCE,
        channel=NEEDS_YOU_CHANNEL,
        title=title,
        body=body,
        priority=priority,
        key=note_key(key),
        group_key=key,
        url=_link(row),
        meta=meta,
        no_banner=quiet or not banner_on,
        no_push=quiet or not push_on,
        i18n=i18n,
    )
    try:
        payload.validate()
    except NotificationValidationError:
        logger.warning("needs-you note not published: the bus would refuse it", exc_info=True)
        return
    # The bus delivers a keyed replacement that is no more urgent than the note
    # it replaces without a banner or a push. A raise must alert, so the note it
    # would replace is taken out of the bell first.
    over = not quiet and key in memory.held
    _queue(memory, lambda: _deliver(state, payload, over=over), lambda: _push(state, payload))
    memory.held[key] = _Held(row.get("incarnation"), (title, body, priority), soft)


def _push(state: Any, payload: NotificationPayload) -> None:
    try:
        state.notification_bus.push(payload)
    except NotificationValidationError:
        logger.warning("needs-you note not published: the bus refused it", exc_info=True)


async def _deliver(state: Any, payload: NotificationPayload, *, over: bool) -> None:
    """Publish *payload* and wait for its write; *over* removes the held note first."""
    if over:
        await state.dismiss_notification(source=SOURCE, key=payload.key)
    _push(state, payload)
    written = getattr(state, "last_notification_persist", None)
    if written is not None:
        await written


def _queue(memory: _Memory, step: Any, without_loop: Any = None) -> None:
    """Run *step* after every step queued before it, so the bell sees them in order.

    With no running loop there is nothing to queue on: *without_loop* runs at
    once when given (a publish), and a dismissal is left for a later pass.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        if without_loop is not None:
            without_loop()
        return
    earlier = memory.tail if memory.tail is not None and not memory.tail.done() else None

    async def run() -> None:
        if earlier is not None:
            await asyncio.wait([earlier])
        await step()

    memory.tail = loop.create_task(run())
    _track(memory.tail)


def _remember(
    state: Any,
    slot: Any,
    before: dict[str, Any],
    told: dict[str, float],
    *,
    note: bool,
    person: float,
    reply: float,
) -> None:
    """Put the told record on *slot*, owed to the periodic flush, only when it changed."""
    after = {"ids": told, "note": note, "person": person}
    if reply:
        after["reply"] = reply
    if after == before and list(told) == list(before["ids"]):
        return
    setattr(slot, TOLD_ATTR, after if told or note else None)
    # The periodic flush writes a dirty slot. It skips a closing or replaced
    # slot, so the record never rewrites a chat's close.
    slot._dirty = True


def _dismiss(state: Any, memory: _Memory, key: str) -> None:
    """Remove chat *key*'s note from the bell; kept as held when no loop can do it."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    del memory.held[key]
    _queue(memory, lambda: state.dismiss_notification(source=SOURCE, key=note_key(key)))


def _track(task: asyncio.Task[Any]) -> None:
    _pending.add(task)
    task.add_done_callback(_done)


def _done(task: asyncio.Task[Any]) -> None:
    _pending.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("needs-you note task failed", exc_info=task.exception())
