"""Draining a dashboard slot's queue into its next turn: delivery settlement, the memory-
preparation parking, the stall drain and the next queued turn itself."""

from __future__ import annotations

import asyncio
import inspect
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.channel_prompt import batch_prompt_on_channel
from kiro_crew.dashboard.chat_delivery import (
    BACKGROUND_START_TASKS,
    MIRROR_REPLY_ONLY_META_KEY,
    START_BACKGROUND_META_KEY,
)
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY as _TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_delivery import (
    attachment_meta,
    queue_entry_is_user_origin,
    start_queue_persist,
)
from kiro_crew.dashboard.chat_delivery_owner_steer import DELIVERED_AGAIN_KEY
from kiro_crew.dashboard.chat_utils import (
    AUTOMATION_NOTICE_KIND,
    MCP_APP_MESSAGE_KIND,
    SUBAGENT_DELIVERY_KINDS,
    TURN_END_WIRE_CLS,
    is_synthetic_payload_item,
    is_synthetic_recovery_item,
    is_system_injection_item,
    releases_past_subagent_hold,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AGENT_RUN_RETRY_KEY,
    AGENT_RUN_ROW_KEY,
    GATEWAY_PROMPT_INJECT_KINDS,
    RESOURCE_WAKE_KIND,
)
from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
from kiro_crew.dashboard.queue_edit_hold import edit_hold_blocks_user_turn
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.session_directive_apply import (
    REFUSAL_SELF_WAKE_META_KEY,
    REFUSAL_WAKE_LOOP_ID_META_KEY,
)
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_HELD_AGAIN_KEY,
    RESTORED_QUEUE_KEY,
    restored_card_waits,
    run_now_chosen_id,
    source_channels_of,
)
from kiro_crew.dashboard.state import SUBAGENT_COMPLETION_PREFIXES

if TYPE_CHECKING:
    from collections.abc import Callable

    from kiro_crew.dashboard.chat_runner import (
        _PARKED_FOR_MEMORY,
        CRON_NOTIFY_PREFIX,
        SUBAGENT_COMPLETION_KIND,
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        _dequeue_agent_run,
        _dequeue_next_message,
        _dequeue_next_system_message,
        _run_chat,
        effective_session_key,
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        shutdown_event,
        spawn_guarded_turn,
        teardown_hold_active,
    )
    from kiro_crew.dashboard.chat_turn.drained_rows import _automation_nudge, _write_drained_row
    from kiro_crew.dashboard.chat_turn.recipient import _batch_recovery_echo_owed
    from kiro_crew.dashboard.chat_turn.recovery import (
        _drop_revoked_replays,
        _forget_swept_replays,
        _purge_superseded_continuations,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import adopt_regenerate_target
    from kiro_crew.dashboard.chat_turn.steer_queue import (
        _actor_for_queue_items,
        _drop_stale_admissions,
        _drop_stale_resource_wakes,
    )
    from kiro_crew.dashboard.chat_turn.turn_marker import _gateway_shutdown_requested


def _arm_queued_delivery_settlement(
    state: DashboardState,
    slot: _ChatSlot,
    task: "asyncio.Task",
    contents: list[str],
    consumed: list[bool],
) -> None:
    """Open the retention window on a drained completion once its turn has RUN.

    The gateway records the owed agent ids on the slot when it has to QUEUE a
    sub-agent completion (``GatewayOrchestrator._defer_queued_delivery`` in
    ``slack/gateway_runtime/subagent_injection.py``), keyed on the announce content, which is what keeps each ``result.txt`` alive for as long as
    the row waits. This is the other half — but it deliberately does not fire at
    dispatch.

    A ``delivered`` tombstone is durable and excludes the folder from restart
    orphan reconciliation, while a dispatched turn is not yet durable: the
    injected row is still being persisted and the model has not necessarily
    consumed the prompt. Writing the tombstone at dispatch would mean a crash in
    that window loses the completion for good (no queue row left, no folder to
    recover, and the result pruned one TTL later). Waiting for the task to finish
    makes the failure mode fail-safe instead: nothing is written, so the next
    start's reconciliation still sees the folder and re-delivers it.

    Nothing is settled until the model has CONSUMED the prompt, and that is the
    only condition. ``_run_chat`` handles a signed-out CLI, a dead provider,
    exhausted prompt-busy retries, a transient backend error and a stall by
    rendering a card and RETURNING NORMALLY, several of them after re-queueing the
    prompt itself for a later retry — so the task's outcome says nothing either way.
    *consumed* is the evidence that does: ``_on_complete`` (turn_stats) sets it on the provider's
    turn-complete event for a real end-of-turn, ``_run_chat`` on the first streamed token, and
    ``_on_tool_call`` (tool_rows) on a fired tool call. Those triggers are exactly the states
    in which the announce will NOT be replayed. An EMPTY response splits: the FIRST one
    re-queues this same announce verbatim and RETRACTS the report, so the clock
    waits for the replay that lands; the second re-queues a continuation instead
    and stays consumed.

    Consumption is one-way, so a turn cancelled or failed after it still settles:
    the result is in the model's context either way, and withholding the tombstone
    would have the next start re-announce a completion the parent already read.

    *consumed* is a cell owned by THIS armed turn, never slot-wide state: a turn's
    tail-drain starts its successor before the predecessor's callback runs, so a
    shared field would be reset by the successor and leave the earlier — already
    consumed — completion unsettled and re-injected after a restart.

    An unconsumed turn settles nothing, which is the fail-safe side: the folder
    survives for the replay to read and the next start's reconciliation recovers
    it, where a premature tombstone would have the reaper delete a result the
    parent never saw.
    """

    def _on_turn_done(finished: "asyncio.Task") -> None:  # type: ignore[type-arg]
        # Consumption is the whole predicate, and it is one-way: once the model has
        # the prompt, nothing later un-delivers it. A turn cancelled or failed AFTER
        # that point (session close, shutdown, the turn ceiling) does not replay the
        # announce -- ``build_recovery_requeue`` switches to a continuation once
        # anything was emitted, a stop suppresses the requeue outright, and the
        # guarded-turn error path only renders a card -- so skipping settlement
        # there would leave a consumed result to be re-announced as an orphan by
        # the next start. The task's own outcome is therefore not consulted.
        if not consumed[0]:
            return
        try:
            owed = slot.take_pending_subagent_deliveries(contents)
        except Exception:
            logger.debug("Could not claim queued sub-agent delivery marks", exc_info=True)
            return
        if not owed:
            return
        # The manager owns the write: it holds each tombstone until that run's
        # teardown has finished, so one can never hide a child that is still being
        # killed from restart reconciliation. There is no second path -- the debt
        # only ever exists because the manager's own completion callback created
        # it, so a state without a manager cannot have one to settle. If the call
        # does not hand back a coroutine (a stubbed manager), skip rather than
        # invent a write that would bypass the teardown gate; the folder stays
        # recoverable by the next start's reconciliation.
        mgr = getattr(state, "subagents", None)
        settle = getattr(mgr, "settle_queued_delivery", None) if mgr is not None else None
        work = None
        if settle is not None:
            try:
                candidate = settle(owed)
            except Exception:
                logger.debug("Manager-side delivery settlement refused", exc_info=True)
            else:
                work = candidate if asyncio.iscoroutine(candidate) else None
        if work is None:
            logger.debug(
                "No sub-agent manager to settle queued delivery for %s; "
                "leaving the folder for restart reconciliation",
                owed,
            )
            return
        writer = asyncio.create_task(work)
        bg = getattr(state, "_background_tasks", None)
        if isinstance(bg, set):
            bg.add(writer)
            writer.add_done_callback(bg.discard)

    try:
        task.add_done_callback(_on_turn_done)
    except Exception:
        logger.debug("Could not arm queued sub-agent delivery settlement", exc_info=True)


def settle_drained_subagent_notices(state: Any, slot: Any, notices: list[str]) -> None:
    """Settle the delivery debt of notices drained from ``_pending_subagent_failures``.

    A notice whose run owes a ``delivered`` tombstone is recorded on the slot's
    ledger under its own text when it is queued, and that run's folder stays
    untombstoned until this settles, so a restart before it leaves the run to
    the next start's orphan reconciliation. The parent's turn that took the list
    calls this once the model has consumed its prompt (``_turn_settle_debts``
    in ``chat_turn/prompt_assembly.py``). The manager writes the tombstones on a
    tracked task, behind the same teardown gate as a queued announce.
    """
    try:
        owed = slot.take_pending_subagent_deliveries(notices)
    except Exception:
        logger.debug("Could not claim drained sub-agent notice deliveries", exc_info=True)
        return
    if not owed:
        return
    mgr = getattr(state, "subagents", None)
    settle = getattr(mgr, "settle_queued_delivery", None) if mgr is not None else None
    work = None
    if settle is not None:
        try:
            candidate = settle(owed)
        except Exception:
            logger.debug("Manager-side notice settlement refused", exc_info=True)
        else:
            work = candidate if asyncio.iscoroutine(candidate) else None
    if work is None:
        logger.debug(
            "No sub-agent manager to settle drained notices for %s; "
            "leaving the folder for restart reconciliation",
            owed,
        )
        return
    writer = asyncio.create_task(work)
    bg = getattr(state, "_background_tasks", None)
    if isinstance(bg, set):
        bg.add(writer)
        writer.add_done_callback(bg.discard)


def read_tab_notices(
    state: Any, session_key: str
) -> tuple[list[str], Callable[[bool], None]] | None:
    """The sub-agent notices queued on the tab that shows *session_key*, for its turn.

    The builder's ``tab_notices_for_session``: a turn started in a channel
    conversation's own thread builds its prompt in ``build_message``, never in
    ``_turn_build_prompt``, so this is how it reads the queue a turn in the
    conversation's tab drains. Returns a copy of the notices and the call the turn's
    settle makes. They stay queued until that call says the turn landed, which takes
    them off the front and writes their delivery debts, so a turn that never landed,
    or never settled, leaves them for the next one. ``None`` when nothing is queued.
    """
    slot = state.get_slot(dashboard_slot_key(session_key))
    pending = getattr(slot, "_pending_subagent_failures", None)
    if not pending:
        return None
    notices = pending[:]

    def _settle(landed: bool) -> None:
        # Still at the front unless a turn in the tab drained them, which settles them.
        if landed and pending[: len(notices)] == notices:
            del pending[: len(notices)]
            settle_drained_subagent_notices(state, slot, notices)

    return notices, _settle


#: Where a requeue stamps the actor of the turn it is retrying. Re-exported from
#: ``chat_delivery``, which assembles queue-entry meta, so the producers that stamp
#: it and the drain below that reads it cannot drift onto two spellings.
TURN_ACTOR_META_KEY = _TURN_ACTOR_META_KEY


MEMORY_PREPARATION_PARKED_TEXT = (
    "ℹ️ Memory is still being prepared after the gateway restart. "
    "Queued messages will run when it is ready."
)


def _memory_preparation_pending(state: DashboardState) -> bool:
    """Whether the gateway's shared memory preparation is still running.

    A finished task (completed, failed or cancelled) is not pending: a failed
    or cancelled preparation is refused by the turn itself with its own error,
    which is a permanent answer rather than a wait.
    """
    task = getattr(state, "memory_startup_task", None)
    return task is not None and not task.done()


def _arm_parked_queue_drain(state: DashboardState, slot: _ChatSlot, *, notice: bool) -> None:
    """Record *slot* as parked on memory preparation and arm the drain.

    The first call per task adds the done-callback; later calls only record
    the slot. Only recorded slots are drained, so a queue this mechanism did
    not park (one restored from disk at boot, say) waits for its user's
    next send. With *notice*, the slot gets one notice row per
    task so the user can see why its queued cards are not running.
    """
    from kiro_crew.dashboard import gateway_notice as gn

    task = getattr(state, "memory_startup_task", None)
    if task is None or task.done():
        return
    parked = _PARKED_FOR_MEMORY.get(task)
    if parked is None:
        parked = {}
        _PARKED_FOR_MEMORY[task] = parked

        def _on_prepared(_done: Any) -> None:
            if not _parked_queue_drain_admitted():
                return
            drain = asyncio.ensure_future(_drain_parked_queues(state, list(parked)))
            state._background_tasks.add(drain)
            drain.add_done_callback(state._background_tasks.discard)

        task.add_done_callback(_on_prepared)
    noticed = parked.get(slot.key, False)
    parked[slot.key] = noticed or notice
    if notice and not noticed:
        slot.append(
            "notice",
            MEMORY_PREPARATION_PARKED_TEXT,
            "msg msg-info",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_MEMORY_PREPARING),
        )
        state.push_slots_update()


def _parked_queue_drain_admitted() -> bool:
    """Whether a parked queue may be dequeued now that preparation has ended.

    The task ending is not the same as memory being ready: a shutdown, a
    stopped startup or a recorded recovery failure all end it too, and each
    makes `_run_chat` refuse the turn after it has been popped. In those cases
    the queue stays as it is, so the history save keeps it for the next start.
    """
    if shutdown_event.is_set():
        return False
    from kiro_crew.memory_startup import MemoryStartupUnavailable, require_memory_prepared

    try:
        require_memory_prepared()
    except MemoryStartupUnavailable:
        return False
    return True


# Recovery turns and memory-ready callbacks inherit only their accepted card ids.
_RESTORED_DRAIN_IDS: ContextVar[dict[str, frozenset[str]]] = ContextVar(
    "restored_drain_ids", default={}
)

# An idle delivery collects the ids of the entries its drain started here, so it
# can tell its own entry starting from a sweep dropping it while another starts.
_STARTED_QUEUE_IDS: ContextVar[list[str] | None] = ContextVar("started_queue_ids", default=None)


async def _drain_parked_queues(
    state: DashboardState, slot_keys: list[str], *, started_ids: set[str] | None = None
) -> None:
    """Start the next queued turn on each parked slot that is still idle.

    Runs once when memory preparation finishes. Each slot is re-checked under
    its own lock, the same guard the dispatch routes take, so a send or a
    Continue that landed in the meantime is never doubled: a running slot
    drains its own queue at its turn end. A slot that started closing after
    the caller scheduled this drain keeps its queue, so teardown never races
    a turn it would have to cancel. *started_ids* is passed on to
    :func:`_start_next_queued_turn`.
    """
    for key in slot_keys:
        slot = state._slots.get(key)
        if slot is None or not slot._queue or slot.executor == "remote":
            continue
        try:
            async with slot._lock:
                if (
                    state._slots.get(slot.key) is not slot
                    or not slot._queue
                    or slot.running
                    or slot.is_closing
                    or slot._stop_state != "idle"
                ):
                    continue
                if not _memory_preparation_pending(state) and not _parked_queue_drain_admitted():
                    return
                started = await _start_next_queued_turn(state, slot, started_ids=started_ids)
            if started:
                state.push_slots_update()
        except Exception:
            logger.warning(
                "Could not drain the parked queue for slot %s after memory preparation",
                slot.key,
                exc_info=True,
            )


async def drain_idle_parent_queue_for_stall(state: DashboardState, parent_session_key: str) -> None:
    """Drain one idle parent slot's queue after its only live child stalled.

    ``subagents_hold_user_messages`` already lets a stalled child's queue drain,
    but that rule only fires when something *starts* a drain: the next user send,
    or a child's completion turn. A message queued BEFORE the reaper flagged the
    child ``stalled`` has neither — it sits until the next send or the 30-minute
    wall-clock reap. The ``subagent_stalled`` event is the missing trigger: when
    the flag is set, kick the parent slot's drain so the parked message starts.

    Resolves the parent slot and hands it to :func:`_drain_parked_queues`, which
    owns the lock-guarded, admission-checked drain: a send or Continue that
    landed meanwhile is never doubled, a running slot drains its own queue at its
    turn end, ``_start_next_queued_turn`` re-reads the hold so a live sibling
    keeps the queue parked, and a stall arriving mid-shutdown leaves the message
    queued rather than popping it into a refused turn.
    """
    from kiro_crew.dashboard.handlers.messaging import _slot_for_parent

    slot = _slot_for_parent(state, parent_session_key)
    if slot is None or not slot._queue or slot.executor == "remote":
        return
    await _drain_parked_queues(state, [slot.key])


def _mark_turn_end(slot: _ChatSlot) -> None:
    """Mark on ``slot._pending`` that the turn that just ended is over.

    Pushed at a turn's end before the queue drain or the cycle's end writes
    anything (a held note, a drop notice, a successor's first row), never before
    a recovery the ending turn queued for itself. The end of the whole queue
    cycle is ``done``; this boundary is where an app's stream on a user's
    session stops (``chat_handlers.api_chat``), and every other reader skips it,
    so a repeated boundary is harmless.
    """
    slot.push_wire_frame(TURN_END_WIRE_CLS, "")


_RECOVERY_TURN_META_KEY = "recoveryTurnId"


def _is_own_recovery(items: "list[dict]", predecessor_actor: str, predecessor_turn_id: str) -> bool:
    """Only a retry stamped by the exact ending turn continues its stream.

    Actor equality alone also admits an older, held retry of the same app.
    Missing or restored provenance cannot attest to this turn's identity.
    """
    return (
        bool(predecessor_actor)
        and bool(predecessor_turn_id)
        and len(items) == 1
        and is_synthetic_recovery_item(items[0])
        and not items[0].get(RESTORED_QUEUE_KEY)
        and isinstance(items[0].get("meta"), dict)
        and items[0]["meta"].get(_RECOVERY_TURN_META_KEY) == predecessor_turn_id
        and _actor_for_queue_items(items) == predecessor_actor
    )


#: Process-local key on a synthetic-recovery queue entry that is a verbatim
#: requeue of a sub-agent completion. Never persisted: a kinded entry is not
#: durable (``slot_queue_repository._is_durable_queue_entry``).
_REPLAYS_COMPLETION_KEY = "_replays_completion"

#: Process-local key on a synthetic-recovery queue entry that a loop's own cycle
#: queued for itself, or on a requeued automation steer (a loop's steered wake):
#: that loop's ``(id, config generation)``, so the turn's fault is charged to the
#: loop like the cycle it carries. Never persisted: it is not a durable queue key.
_RECOVERED_WAKE_KEY = "_recovered_wake"

#: Process-local key on a synthetic-recovery queue entry that a restored turn
#: queued for itself: the retry runs with ``_turn_provenance_restored`` like the
#: turn it repeats. Not :data:`RESTORED_QUEUE_KEY`, which holds an entry as an
#: unsent card. Never persisted: a kinded entry is not durable.
_RESTORED_RETRY_KEY = "_restored_retry"


def idle_slot_admits_drain(state: DashboardState, slot: _ChatSlot) -> bool:
    """Whether an injector may start the queued head of an idle *slot* now.

    Read under ``slot._lock``. The slot is still the one registered under its
    key, owns no turn (its task, when set, is done), holds no send's admission
    reservation, is not closing, is not held for sign-in and has no Stop in
    flight. Shutdown and memory preparation are refused by
    :func:`_start_next_queued_turn` itself.
    """
    task = slot.task
    return (
        state.get_slot(slot.key) is slot
        and not slot.running
        and (task is None or task.done())
        and not slot._turn_admission_reserved
        and not slot.is_closing
        and not slot._last_turn_auth_required
        and not slot._stopping
        and slot._stop_state == "idle"
    )


def subagents_hold_user_messages(state: DashboardState, session_key: str) -> bool:
    """Whether a live child of *session_key* should keep user messages queued.

    A child the reaper has flagged ``stalled`` (see
    ``_maybe_flag_stall_impl``) does not hold the queue: a child that died
    before its completion path ran never sets ``done``, so counting it parks
    every user message until the wall-clock timeout. The flag clears when the
    child streams again, and the hold with it.

    A child parked on its spawn approval does not hold either. It has no
    process, and the reaper never flags it stalled, so an unanswered card
    would otherwise park every user message indefinitely. Once approved it
    holds like any running child.
    """
    subs = state.subagents
    if subs is None:
        return False
    agents = subs.running_agents_for(session_key) or []
    return any(
        not (isinstance(a, dict) and (a.get("stalled") or a.get("awaitingSpawnApproval")))
        for a in agents
    )


def _record_queued_crew_steers(state: DashboardState, consumed: list[dict]) -> None:
    """Record the person's queued steers into a Crew Mode worker as they are delivered.

    A send the person typed into a busy worker is queued with ``(root, worker)``
    on its entry (``crew_steer.mark_crew_steer``). The ``steer`` event is written
    HERE, when the drain hands the entry to the worker, from the entry's text as it
    is now (an edit while queued is what the worker gets), so a cancelled entry
    records nothing. Off the drain's path: a tracked task, and a fault never
    blocks the turn. The marker is in memory only, so an entry a restart restores
    is delivered and never recorded.
    """
    from kiro_crew.dashboard.chat_handlers import CREW_STEER_QUEUE_KEY

    for item in consumed:
        marker = item.pop(CREW_STEER_QUEUE_KEY, None)
        if not (isinstance(marker, tuple) and len(marker) == 2):
            continue
        root, worker = marker
        text = item.get("content")
        if not isinstance(text, str) or not text:
            continue
        try:
            from kiro_crew.dashboard.chat_handlers import record_crew_steer_later

            # The one ordered path every steer record takes, so this one lands
            # after the worker's earlier steers and a failure reaches the composer.
            record_crew_steer_later(state, root, worker, text)
        except Exception:
            logger.warning("crew steer: a queued steer was not recorded", exc_info=True)


async def _start_next_queued_turn(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    allow_user_during_subagents: bool = False,
    required_queue_id: str | None = None,
    predecessor_actor: str = "",
    predecessor_turn_id: str = "",
    end_batch: bool = False,
    started_ids: set[str] | None = None,
) -> bool:
    """Dequeue and start one ready Kiro turn, preserving queue semantics.

    ``allow_user_during_subagents`` is the explicit queued-card Run-now path. It
    bypasses only the child-work hold; an active stage still owns dispatch.
    ``required_queue_id`` binds the action to the selected card after admission
    revalidation, so a stale click never starts a different queued message.
    ``predecessor_actor`` and ``predecessor_turn_id`` identify the ending turn,
    so only a recovery stamped by that exact turn avoids a new-turn boundary
    (:func:`_mark_turn_end`). ``end_batch`` says the caller read the synthesis
    fire gate as ``clear`` with the floor held, so a user message drained here
    also zeroes the batch's completion-turn count; the drain itself reads no
    store. ``started_ids``, when given, gains the id of each entry the started
    turn consumed, and only those: an entry this call dropped or left queued
    is never added, so a caller can say which of its entries a turn began.
    """

    from kiro_crew.dashboard import gateway_notice as gn

    # Nothing starts while the process is going away. The successor would write
    # its own in-flight marker before the session gate refuses it, and that marker
    # is what the next start reads in place of the ending turn's: the restart would
    # show the recovery's row, not the cut reply. The queue stays as it is, so the
    # history save keeps it for the next start, as the parked drain already does.
    if _gateway_shutdown_requested(state):
        return False

    # Nothing starts on a closing chat. A committed close leaves its popped slot
    # with the fence up, and the turn it cancelled still ends here with its steer
    # put back: a turn started now would run on a chat nobody sees. The entry stays
    # queued, so the close's archive keeps it as a card a reopen shows. The fence
    # alone, not `idle_slot_admits_drain`: this drain runs while the ending turn
    # still holds `slot.task`, and on slots that were never registered. A close that
    # does not happen starts the held queue once its fence is down (`close_slot`).
    if slot.is_closing:
        slot._close_held_queue = True
        return False

    # A conductor mode "Pause all" holds the root and every member it stopped: the
    # queue stays as it is until Resume all (or the member's own Continue) lets it go.
    # Imported here: this module's functions run on the composing module's globals.
    from kiro_crew import crew_pause

    if slot._queue and crew_pause.holds_slot(slot):
        return False

    # A drain that follows a turn's end marks that end before it writes anything:
    # the drop notices, the held-note flush and the cancellation notices below
    # belong to what comes next, not to the turn that ended. Held back only while
    # the queue head is that turn's own recovery; the dequeue re-decides then.
    turn_ended = False
    if predecessor_actor and not _is_own_recovery(
        slot._queue[:1], predecessor_actor, predecessor_turn_id
    ):
        _mark_turn_end(slot)
        turn_ended = True

    # Ahead of any dequeue: while the gateway's memory preparation is still
    # running, a dispatched turn only waits at `_run_chat`'s admission seam and,
    # past its grace period, is refused. Popping the entry and writing its row
    # first would consume input that never runs, so leave the queue as it is
    # (cards stay visible, order unchanged) and let the preparation task's
    # completion drain it (`_arm_parked_queue_drain`).
    if slot._queue and _memory_preparation_pending(state):
        _arm_parked_queue_drain(state, slot, notice=True)
        return False

    # A card whose parked Shared Crew work a person stopped never runs. This
    # is the only await in the drain that suspends, so it comes before the
    # sweep below: every decision from there to the dequeue reads the slot as
    # it is at the pop.
    from kiro_crew.shared_crew.admission_entry import queued_work_ids
    from kiro_crew.shared_crew.admission_gate import installed_service

    service = installed_service()
    if service is not None:
        for item in list(slot._queue):
            work_ids = queued_work_ids([item])
            if work_ids and await service._cancelled_parked(work_ids) is not None:
                slot.queue_remove_by_id(item["id"])
                state.broadcast_ws("queue_pop", {"slot": slot.key, "queue_id": item["id"]})

    # Then, before anything else reads the queue: re-assert each entry's
    # admission-time containment and drop every entry that has stopped
    # qualifying.
    # Everything below — the note flush peeking at queue[0], the user-intervention
    # purge, the dequeue itself — must see only entries that may still deliver.
    # A restored card the sweep holds again stays queued with RESTORED_HELD_AGAIN_KEY:
    # no pick below, nor any later drain, runs it until a person sends it again.
    _drop_stale_admissions(state, slot, selected_id=required_queue_id)
    _drop_stale_resource_wakes(state, slot)
    # The sweep may have dropped that recovery, leaving a new turn at the head.
    if (
        predecessor_actor
        and not turn_ended
        and not _is_own_recovery(slot._queue[:1], predecessor_actor, predecessor_turn_id)
    ):
        _mark_turn_end(slot)
        turn_ended = True

    # The admission sweep above (and any other queue removal) can drop a
    # replay's entry WITHOUT touching the ledger, and the empty-queue early return
    # below would skip the re-checks entirely: forget such a record here, before
    # the queue is read for dispatch, so a later entry cannot inherit it.
    _forget_swept_replays(slot)

    # Above the dequeue, so a held note's visible line lands before this turn's
    # user row: its context half drains inside _turn_build_prompt via take_turn_context.
    # Withheld when the next queued item carries a structural origin tag -- a cron
    # notification or a runner-injected recovery prompt -- for the same reason
    # _finish_queue_cycle withholds from synthesis: a note is owed to the next
    # USER turn, and that cycle's own flush delivers it afterwards.
    if not (slot._queue and slot._queue[0].get("kind")):
        try:
            slot.flush_deferred_notes()
        except Exception:
            # Everything below this point is the successor handoff -- the dequeue,
            # the row append and spawn_guarded_turn. A raise here would return
            # without dispatching, leaving the queued work stranded, so degrade to
            # "the held note waits for the next seam" and carry on.
            logger.warning(
                "flush_deferred_notes failed before the queue drain for slot %s",
                slot.key,
                exc_info=True,
            )

    if not slot._queue:
        return False

    # The promise-only recovery continuation is queue_insert(0)'d at
    # the promising turn's completion, but a Stop, a queued user follow-up, or a
    # late steer can intervene afterward. `_requeue_unconsumed_steers` degrades an
    # unconsumed steer to a queue card at the HEAD in _run_chat's finally BEFORE
    # this drain, pushing the continuation to position 1: the steer dequeues and
    # runs first, and the orphaned continuation would then dispatch the announced
    # action on a LATER drain, when the intervention signal is already gone. So
    # purge every promise-only continuation from the queue UP FRONT whenever ANY
    # user intervention is present — a stop, a pending steer, or any non-synthetic
    # (user-authored) queue item — BEFORE the dequeue, so an orphaned continuation
    # can never survive a turn to dispatch later. No await before the decision =>
    # atomic on the single event loop.
    #
    # Identity is STRUCTURAL, never content alone. Fixed runner-authored
    # continuations require a synthetic payload plus one of their fixed bodies. The
    # dynamic false-blocker replay carries ORIGINAL user text, so its unforgeable
    # dedicated kind is the purge marker. A user pasting either body or choosing
    # the same words carries neither structural marker and is never purged.
    #
    # A Stop pressed AND resolved back to idle in the post-turn awaits (between the
    # continuation's enqueue and this drain) is invisible to `_should_suppress_requeue`
    # / `_stopping` (both snap back to idle), so compare the monotonic stop counter
    # against its value AT ENQUEUE (the continuation record in `slot.replays`): any
    # increment means a Stop happened while the continuation waited, and the
    # announced action must not be dispatched.
    # Same comparison for the session-scoped count: a stop issued on a linked
    # channel surface moves only that one.
    if await _purge_superseded_continuations(state, slot):
        return False

    # The self-queued replays (the model-access swap, the lost-session reconnect,
    # the image-history recovery and the content-filter retry) carry the same
    # hazard on their own records: each was queued at index 0 BEFORE any Stop or
    # correction that landed while it waited, and the awaits that follow some of
    # their enqueues (a session reset, a conversation discard) are exactly the
    # window a soft Stop lands in, one that preserves the queue and leaves
    # `_stopping` back at idle. A mid-episode session rebind is not among the
    # stop/user-input signals the continuation guard above gates on, so this
    # runs at the top level of the drain. Each is identified by its queue id --
    # the content is the user's own words or a recovery prompt, never a fixed
    # text -- and dropped when the ledger revokes it.
    if await _drop_revoked_replays(state, slot):
        return False

    # A subscription removal or pause can commit during any await since the first
    # sweep, so this last synchronous point before the dequeue checks the wakes again.
    _drop_stale_resource_wakes(state, slot)
    if not slot._queue:
        return False

    # Asked again after the parked-work probes above: a Pause all published
    # during them holds this drain too, with the queue left as it is.
    if slot._queue and crew_pause.holds_slot(slot):
        return False

    try:
        merge = KiroCrewConfig.load().dashboard.merge_queued_messages
    except Exception:
        logger.warning(
            "Failed to load config; falling back to sequential dequeue",
            exc_info=True,
        )
        merge = False

    from kiro_crew.dashboard import responsive_chat

    priority_id = responsive_chat.first_priority_id(slot)
    if priority_id and (slot._stopping or slot._stop_state != "idle"):
        return False
    # Picked here rather than asked for by a card: the person's waiting sends
    # are one conversation, so a leading run of them drains as one turn.
    explicit_request = bool(required_queue_id)
    teardown_held = teardown_hold_active(state, slot)
    # A card whose editor is open holds the user entries, so the drain never
    # sends the words the person is still changing (``queue_edit_hold``); its
    # save or close starts the drain. Read before the promotion below sets
    # ``allow_user_during_subagents``: only the caller's Run now passes it, never
    # an id a drain picked itself (a queued arrival, a restored card).
    edit_held = edit_hold_blocks_user_turn(slot, run_now=allow_user_during_subagents)
    # Automatic promotion is skipped while a teardown or an open editor holds
    # the user entries: promoting one would set ``required_queue_id``, and that
    # plus the hold returns below before the system-only dequeue, parking a cron
    # or sub-agent injection that is allowed to pass a held queue. A card's
    # explicit Run now still selects its entry.
    auto_priority = bool(
        priority_id and not required_queue_id and not teardown_held and not edit_held
    )
    if auto_priority:
        required_queue_id = priority_id
        allow_user_during_subagents = True
    elif (
        not required_queue_id
        and not teardown_held
        and not edit_held
        and (chosen := run_now_chosen_id(slot))
    ):
        # A ``session_run_queued`` choice runs next, as its idle path would run it.
        # Held like the promotion above: the mark stays and runs once the hold lifts.
        required_queue_id, allow_user_during_subagents = chosen, True

    # A completion counts as a child until it has run: while it is still being
    # handed to this tab, or waits in the queue behind another system entry, a
    # user message held for the children must not run ahead of it. The hold still
    # drains system entries, so that completion is what runs next.
    hold_users = bool(
        (teardown_held and not explicit_request)
        or edit_held
        or (
            not allow_user_during_subagents
            and (
                slot._subagent_deliveries_inflight > 0
                or any(item.get("kind") == SUBAGENT_COMPLETION_KIND for item in slot._queue)
                or subagents_hold_user_messages(state, effective_session_key(slot))
            )
        )
    )
    restored_ids = _RESTORED_DRAIN_IDS.get().get(slot.key)
    if restored_ids is not None and not required_queue_id and not hold_users:
        # The opening sweep left every unsent restored card unjudged, and the
        # restore path stripped its containment snapshot. Judge the card picked
        # here against this slot's current constraints before it runs, with every
        # accepted card beside it so one notice covers those a limit holds again:
        # a card the sweep drops is gone, one it holds again is marked and is
        # never picked by this chain again, and the next eligible entry is picked.
        while True:
            required_queue_id = next(
                (
                    item["id"]
                    for item in slot._queue
                    if (not item.get(RESTORED_QUEUE_KEY) or item["id"] in restored_ids)
                    and not item.get(RESTORED_HELD_AGAIN_KEY)
                ),
                None,
            )
            if required_queue_id is None:
                return False
            _drop_stale_admissions(
                state, slot, selected_id=required_queue_id, selected_ids=restored_ids
            )
            _forget_swept_replays(slot)
            if any(
                item.get("id") == required_queue_id and not item.get(RESTORED_HELD_AGAIN_KEY)
                for item in slot._queue
            ):
                break

    if required_queue_id and hold_users:
        # The hold dequeues only entries it releases, so a held card could start
        # a different entry than the one asked for: that card stays queued. A
        # card the hold releases (the session's own composer send) runs, and
        # promotion below puts it first so the hold's dequeue takes exactly it.
        # An open editor's or a deferred discard's hold releases no composer
        # send: only Run now passes the editor, and ``edit_held`` is already False
        # for that; the discard's dequeue is system-only.
        _required = next((q for q in slot._queue if q.get("id") == required_queue_id), None)
        if (
            _required is None
            or edit_held
            or teardown_held
            or not releases_past_subagent_hold(_required)
        ):
            return False
    if required_queue_id and (
        any(
            item.get("id") == required_queue_id and item.get(RESTORED_HELD_AGAIN_KEY)
            for item in slot._queue
        )
        or not slot.queue_promote_by_id(required_queue_id)
    ):
        return False
    agent_run = False
    if hold_users:
        # Sub-agent completions / recovery still flow while user messages wait.
        # Under the teardown hold the selection narrows to structurally tagged
        # injections: the sub-agent hold also releases a queued steer, which is
        # a person's words and would be answered by the conversation they asked
        # to drop. An open editor's hold narrows it the same way: a composer send
        # waits behind the card being edited, whatever its mark.
        next_msg, consumed = _dequeue_next_system_message(
            slot, system_only=teardown_held or edit_held
        )
    elif auto_priority and (run := responsive_chat.dequeue_waiting_run(slot)) is not None:
        next_msg, consumed = run
    elif not required_queue_id and (run := _dequeue_agent_run(slot)) is not None:
        # Agents' notes and requeued wakes waiting together are one turn, whatever
        # the merge setting says; a restored card no person sent neither joins nor
        # stops the run, so live rows behind it still drain together.
        next_msg, consumed = run
        agent_run = True
    elif not required_queue_id and any(item.get(RESTORED_QUEUE_KEY) for item in slot._queue):
        # Restored entries are handed back as cards the user sends, edits or
        # deletes: their turn may have run un-persisted, so no drain resends
        # them on its own (a turn's end, a Resume's recovery). Only a card the
        # user sent runs one: named here (``required_queue_id``), or marked
        # chosen by a "run this next" that stopped a running turn. Entries
        # queued in this process still drain, in order, past the waiting cards.
        # Judge the entry picked here against the slot's current constraints,
        # with no await between that check and the pop; an entry the check
        # drops is gone, a restored one it holds again is marked and loses its
        # chosen mark, and the next one is picked.
        while True:
            live = next(
                (i for i, item in enumerate(slot._queue) if not restored_card_waits(item)),
                None,
            )
            if live is None:
                break
            picked_id = slot._queue[live].get("id")
            _drop_stale_admissions(state, slot, selected_id=picked_id)
            _forget_swept_replays(slot)
            live = next(
                (
                    i
                    for i, item in enumerate(slot._queue)
                    if item.get("id") == picked_id and not item.get(RESTORED_HELD_AGAIN_KEY)
                ),
                None,
            )
            if live is not None:
                break
        if live is None:
            next_msg, consumed = None, []
        else:
            popped = slot.queue_pop(live)
            next_msg, consumed = popped["content"], [popped]
    else:
        # ``required_queue_id`` is an explicit request to run exactly one card.
        # Promotion selects it; merging here would consume unrelated queued user
        # prompts in the same turn and falsely acknowledge work the user did not
        # choose.
        # Restored entries have no trustworthy actor. Drain sequentially while
        # any remain, so their title exclusion never swallows fresh user words
        # and a fresh row never launders restored text into a title prompt.
        next_msg, consumed = _dequeue_next_message(
            slot,
            merge_enabled=merge
            and not required_queue_id
            and not any(item.get(RESTORED_QUEUE_KEY) for item in slot._queue),
        )
    if next_msg is None:
        return False
    started_queue_ids = _STARTED_QUEUE_IDS.get()
    if started_queue_ids is not None:
        started_queue_ids.extend(item["id"] for item in consumed)
        # The turn spawned below copies this context, and its own drains report to nobody.
        _STARTED_QUEUE_IDS.set(None)
    # Every dequeue above ends here, the merged ones that slice the queue included:
    # the turn is about to start, so no receipt may still prove these entries.
    # Imported here: this module's functions run on the composing module's globals.
    from kiro_crew.dashboard import peer_note_receipts

    peer_note_receipts.forget_entries(consumed)
    _record_queued_crew_steers(state, consumed)

    # A successor turn is now certain to dispatch (every no-successor path above
    # already returned False), so the predecessor turn's assistant bubble must be
    # finalized on the clients NOW, before the successor's row and first chunk
    # reach them. The end-of-turn flush suppresses ``chat_segment``
    # (``broadcast=False``), deferring the finalize to the ``chat_done`` that
    # ``_finish_queue_cycle`` emits -- but on this path no ``chat_done`` follows.
    # The flush's ``slot.append`` does emit a ``chat_message{role:assistant}``
    # frame whose reducer branch also finalizes, but that frame is CONDITIONAL:
    # suppressed while an HTTP SSE reader drains the slot (``_has_reader``),
    # absent when the turn's final segment is empty (text already flushed at a
    # tool boundary), and droppable client-side by the mid-keyed redelivery
    # guard. Without an unconditional finalize the successor's chunks append
    # into the still-open ``streaming`` row: two turns render as one bubble,
    # and a line-final ``[OPTIONS: ...]`` marker in the first turn loses its
    # end-of-line anchor and degrades to prose. ``chat_segment`` is that
    # unconditional finalize, and it is idempotent on the reducer (no live
    # ``streaming`` row -> no-op), so clients that already finalized are
    # unaffected. The queue-empty and dropped-entry paths keep
    # ``_finish_queue_cycle``'s ``chat_done`` as their sole finalizer -- no
    # double finalize on any path.
    state.broadcast_ws("chat_segment", {"slot": slot.key})

    is_recovery = any(is_synthetic_recovery_item(item) for item in consumed)
    # Orthogonal to `is_recovery`, which decides how the row renders: this decides
    # whether the runner may mirror the text to a linked thread as user speech.
    # They diverge on a recovery that replays the user's own message.
    synthetic_payload = any(is_synthetic_payload_item(item) for item in consumed)
    is_system_injection = any(is_system_injection_item(item) for item in consumed)
    # Before the successor writes its first row, unless the drain's top already
    # marked it. A recovery the ending turn queued for itself is the same turn
    # retried, so its reply belongs before the boundary.
    if not turn_ended and not _is_own_recovery(consumed, predecessor_actor, predecessor_turn_id):
        _mark_turn_end(slot)
    # The batch's marks, by the one reduction a steer and a carried request read
    # (``attribution.turn_standing``). The user and owner marks need EVERY consumed
    # entry to carry them, since a batch that folds another user's words in with the
    # owner's would otherwise run them under the owner's crew-read authority. Channel
    # authority is the narrower credential boundary: if batching combines channel and
    # dashboard entries, the whole turn keeps that boundary so a directive derived
    # from either message cannot inherit dashboard-owner secrets.
    from kiro_crew.shared_crew.attribution import TurnStanding, turn_standing

    directive_user_origin, directive_channel_origin, directive_owner_origin = turn_standing(
        TurnStanding(user=bool(consumed), channel=False, owner=bool(consumed)),
        *(
            TurnStanding(
                item.get("_directive_user_origin"),
                item.get("_directive_channel_origin"),
                item.get("_directive_owner_origin"),
            )
            for item in consumed
        ),
    )
    if slot._stopping and not is_system_injection:
        slot.append(
            "error",
            "⟳ Session reset — processing next message with conversation history",
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_RESET_CONTINUING),
        )
        slot._stopping = False

    # The session's own human's queued text is delivered AS TYPED, the same rule
    # an ordinary idle send and a steer already follow: a `role == "user"` row is
    # stored and served unredacted (chat_persistence), and here the drained entry
    # becomes BOTH that row and the turn's LLM input, so redacting it would strip
    # a link the human pasted from the model that a straight send would receive.
    # `queue_entry_is_user_origin` is the exact discriminator the pending card
    # uses: user-stamped, not channel-stamped, and carrying no
    # producer `kind` -- so a cron / subagent / MCP-app / peer / disk-restored
    # entry (none of them the reader's own words) never reaches this arm and is
    # redacted as before. A merge folds only user sends together, so requiring
    # EVERY consumed entry to qualify keeps a mixed batch on the redacted path.
    deliver_as_typed = bool(consumed) and all(queue_entry_is_user_origin(item) for item in consumed)
    if not deliver_as_typed:
        next_msg, _ = redact_exfiltration_urls(next_msg)
        next_msg, _ = redact_credentials(next_msg)
    # An entry an app sent is never a cron or sub-agent event, whatever its text
    # opens with: the actor comes from the enqueue-time kind or stamp, the same
    # structural source the MCP-App case below reads. Nor is a restored entry:
    # only plain prompts persist (`slot_queue_repository._is_durable_queue_entry`),
    # and the restore drops the actor stamp, so the text is all that is left and
    # it cannot name an event.
    _not_an_event = (
        _actor_for_queue_items(consumed) in ("app", "resource")
        or any(item.get(RESTORED_QUEUE_KEY) for item in consumed)
        or any(responsive_chat.priority_entry(item) for item in consumed)
    )
    is_cron = not _not_an_event and next_msg.startswith(CRON_NOTIFY_PREFIX)
    is_subagent = not _not_an_event and next_msg.startswith(SUBAGENT_COMPLETION_PREFIXES)
    # STRUCTURAL, not prefix: an MCP-App message's text is app-authored, so
    # deriving its row from the text would let (and did let) it fall through to
    # role "user" — persisted and broadcast as human speech — while the
    # idle-slot twin writes an `inject` row with `injectKind: mcp_app`. The
    # enqueue-time kind is the unforgeable source (a user typing the banner
    # text has no kind tag and still correctly drains as user speech). An app
    # message never merges (it is a system-injection kind, so the merge stops
    # at it), so `consumed` holds it alone.
    is_app_message = any(item.get("kind") == MCP_APP_MESSAGE_KIND for item in consumed)
    # A queued MCP resource-subscription wake: the same structural rule as the app
    # message above, for the same reason (its URI is server-written).
    is_resource_wake = any(item.get("kind") == RESOURCE_WAKE_KIND for item in consumed)
    # A re-routed automation refusal (``session_directive_apply``): structural
    # kind, like the app message above, so it drains as an ``inject`` row the
    # crewmate's turn carries rather than a ``user`` row shown as the person's
    # own bubble. Never merges (a system-injection kind), so ``consumed`` holds
    # it alone.
    is_automation_notice = any(item.get("kind") == AUTOMATION_NOTICE_KIND for item in consumed)
    # A gateway prompt (the follow-up after a workflow result, a heartbeat
    # prompt): structural kind again, so it drains as the same `inject` row its
    # idle twin writes (`_ChatSlot.enqueue_or_run_prompt`). Never merges (a
    # system-injection kind), so `consumed` holds it alone.
    gateway_inject_kind = next(
        (
            GATEWAY_PROMPT_INJECT_KINDS[item["kind"]]
            for item in consumed
            if item.get("kind") in GATEWAY_PROMPT_INJECT_KINDS
        ),
        None,
    )
    is_gateway_prompt = gateway_inject_kind is not None
    # A requeued automation steer (a work-ledger wake the turn never took) drains
    # as the nudge row it was steered as (``_automation_nudge``).
    is_automation_steer = _automation_nudge(consumed) is not None
    _drains_as_user = not (
        is_cron
        or is_subagent
        or is_recovery
        or is_app_message
        or is_resource_wake
        or is_automation_notice
        or is_automation_steer
        or is_gateway_prompt
    )
    if agent_run:
        # Each note in the run is the user row its own turn would have written.
        _drains_as_user = any(_automation_nudge([item]) is None for item in consumed)
    if _drains_as_user:
        # A user message after the last completion takes over from the armed
        # synthesis and ends its batch, so its count starts over. Only the
        # caller that read the fire gate as `clear` with the floor held says so
        # (`_hand_off_queue`, `_run_pending_synthesis`); every other drain
        # keeps the count. A `held` or `unknown` verdict means a child may
        # still be out -- running, delivering, pending in memory, or queued in
        # the store -- and that batch's later results still earn the synthesis
        # they would without the message. A stale count costs at most one extra
        # synthesis; clearing a live batch's count loses its one.
        if end_batch:
            slot._synthesis_completion_turns = 0
            slot._synthesis_final_turn_ran = False
        slot._pending_synthesis = False
        slot._synthesis_rechecks = 0

    # An agent run writes each entry's own row, in order, each pop beside its row:
    # a note keeps its sender card and drop-notice address, and a wake its nudge
    # chip, which one merged row would lose. The turn opens on the last of them.
    _row_groups = [(consumed, next_msg)]
    if agent_run:
        _row_groups = []
        for item in consumed:
            _row_text, _ = redact_exfiltration_urls(item["content"])
            _row_text, _ = redact_credentials(_row_text)
            _row_groups.append(([item], _row_text))
    _possibly_delivered_steer = _commands_off = _expansions_off = False
    # Each entry of an agent run as the drain took it, beside the row it wrote: a
    # turn that fails before it lands puts them back on the queue (``_queue_recovery``).
    _run_entries: list[dict] = []
    for _row_items, _row_text in _row_groups:
        current_row, _maybe_delivered, _off, _mentions_off = _write_drained_row(
            state,
            slot,
            _row_items,
            _row_text,
            deliver_as_typed=deliver_as_typed,
            directive_user_origin=directive_user_origin,
            synthetic_payload=synthetic_payload,
            is_cron=is_cron,
            is_subagent=is_subagent,
            is_recovery=is_recovery,
            is_app_message=is_app_message,
            is_resource_wake=is_resource_wake,
            is_automation_notice=is_automation_notice,
            gateway_inject_kind=gateway_inject_kind,
        )
        _possibly_delivered_steer = _possibly_delivered_steer or _maybe_delivered
        _commands_off = _commands_off or _off
        _expansions_off = _expansions_off or _mentions_off
        if agent_run:
            (_item,) = _row_items
            _run_entries.append(
                {**_item, "meta": dict(_item.get("meta") or {}), AGENT_RUN_ROW_KEY: current_row}
            )
    if agent_run:
        # Written to disk now, as an accepted queue entry is: a restart mid-turn
        # keeps every row of the run, where the in-flight marker copies only the
        # last one it opens on.
        start_queue_persist(state, slot)

    # Per-turn consumption cell for a drained sub-agent completion (see
    # _arm_queued_delivery_settlement): owned by THIS turn, so a successor turn
    # started by this one's tail-drain cannot reset it. The hook is passed ONLY
    # for a completion row, so every other row's turn is dispatched exactly as
    # before.
    #
    # Settleable rows are selected by their STRUCTURAL kind, never by the text
    # prefix ``is_subagent`` reads: the delivery ledger is content-keyed, so a row
    # whose text merely LOOKS like an announce (a user pasting one back) would
    # otherwise claim the genuine row's debt and start its retention clock early.
    # ``chat_utils.is_system_injection_item`` documents the kind tag as the
    # unforgeable classifier for exactly this reason -- a user-typed row cannot
    # carry one. Recovery rows are included because a completion that failed before
    # the model consumed it is re-queued verbatim under that kind.
    _consumed: list[bool] = [False]
    _settleable = [
        item["content"] for item in consumed if item.get("kind") in SUBAGENT_DELIVERY_KINDS
    ]

    if _settleable and not slot.owes_subagent_delivery(_settleable):
        # Owes nothing (every ordinary recovery replay, and any completion whose
        # debt was already settled): dispatch this row unchanged.
        _settleable = []

    _delivery_callbacks = [
        callback for item in consumed if callable(callback := item.get("_on_consumed"))
    ]
    _irreversible_delivery_callbacks = [
        callback for item in consumed if callable(callback := item.get("_on_irreversibly_consumed"))
    ]

    def _note_consumed(consumed: bool = True) -> None:
        # False is a RETRACTION: the runner re-queued this exact announce verbatim
        # (first empty response), so the delivery that counts has not happened yet.
        _consumed[0] = consumed
        for callback in _delivery_callbacks:
            callback(consumed)

    async def _note_irreversibly_consumed() -> None:
        for callback in _irreversible_delivery_callbacks:
            result = callback()
            if inspect.isawaitable(result):
                await result

    _run_kwargs: dict[str, Any] = {
        "_current_message": current_row,
        "_synthetic_payload": synthetic_payload,
        "_directive_user_origin": directive_user_origin,
        "_directive_channel_origin": directive_channel_origin,
    }
    # Every channel a consumed entry was typed in, so admission checks the batch
    # against each one's configured agent. Set only when an entry carries one.
    _source_channels = tuple(sorted({ch for item in consumed for ch in source_channels_of(item)}))
    if _source_channels:
        _run_kwargs["_directive_source_channels"] = _source_channels
    if any(responsive_chat.priority_entry(item) for item in consumed):
        _run_kwargs["_responsive_human"] = True
        _run_kwargs["_responsive_protected"] = any(
            item.get("_responsive_protected") is True for item in consumed
        )
    if _commands_off:
        _run_kwargs["_commands_off"] = True
    if _expansions_off:
        _run_kwargs["_expansions_off"] = True
    # A verbatim replay of a dashboard prompt that died before its mirror echo:
    # set only when every consumed entry carries the stamp, so it is echoed once.
    if _batch_recovery_echo_owed(consumed):
        _run_kwargs["_recovery_echo_owed"] = True
    # A channel challenge link's prompt is already in the thread it came from.
    if batch_prompt_on_channel(consumed):
        _run_kwargs["_prompt_on_channel"] = True
    # A recovery of a Dashboard card's reply is still that card's words. ANY consumed
    # entry carrying the mark makes the whole drained turn untrusted (it can only
    # add prompts, never remove one), and it survives a restart because a stamp
    # added by an edited file can only tighten the turn.
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    if any((item.get("meta") or {}).get(CARD_ORIGIN_META_KEY) is True for item in consumed):
        _run_kwargs["_card_origin"] = True
    # Provenance for the session's log, from the enqueue-time ``kind`` tag — the
    # same unforgeable source ``is_system_injection_item`` classifies on, and for
    # the same reason: the banner these injections wrap their text in is something
    # a user can type. Left unset when no consumed entry carries a mapped kind,
    # which the crew log records as a user turn.
    _queue_actor = _actor_for_queue_items(consumed)
    if _queue_actor:
        _run_kwargs["_turn_actor"] = _queue_actor
    # Provenance this process did not establish. A restored entry has no actor by
    # construction (`sanitize_restored_queue` drops the stamp with the directive
    # flags), and an absent actor reads as `user` below -- so without this the one
    # arm that spends on an actor of `user` would take a turn whose author is
    # whoever could write the session file. A restored turn's own retry carries
    # the `user` fallback as its stamp, so it is marked at requeue instead.
    if any(item.get(RESTORED_QUEUE_KEY) or item.get(_RESTORED_RETRY_KEY) for item in consumed):
        _run_kwargs["_turn_provenance_restored"] = True
    # A BACKGROUND start only when EVERY consumed entry asked for one: a person's
    # typed message drained in the same batch keeps its FOREGROUND start.
    if consumed and all(
        (item.get("meta") or {}).get(START_BACKGROUND_META_KEY) is True for item in consumed
    ):
        _run_kwargs["_turn_start_background"] = True
    # Likewise a Heartbeat wake's retry mirrors only its reply, as the wake did.
    if consumed and all(
        (item.get("meta") or {}).get(MIRROR_REPLY_ONLY_META_KEY) is True for item in consumed
    ):
        _run_kwargs["_mirror_reply_only"] = True
    if _settleable or _delivery_callbacks:
        _run_kwargs["_on_consumed"] = _note_consumed
    if _irreversible_delivery_callbacks:
        _run_kwargs["_on_irreversibly_consumed"] = _note_irreversibly_consumed
    # The row this turn runs carried its attachment lists through the queue, and this
    # is the site that has the item, so the crew log's ids come from here. Collected
    # across `consumed` because a row that carries attachments drains ALONE
    # (`carries_attachments`), so there is exactly one such row to read.
    _drained_attachment_meta: dict[str, list[str]] = {}
    for item in consumed:
        for _meta_key, _meta_paths in attachment_meta(item.get("meta")).items():
            _drained_attachment_meta.setdefault(_meta_key, []).extend(_meta_paths)
    _drained_attachments = [path for paths in _drained_attachment_meta.values() for path in paths]
    if _drained_attachments:
        _run_kwargs["_attachments"] = _drained_attachments
        # The typed form rides along so the refusal replay can rebuild the
        # entry's meta without retyping ``dirs`` entries as files.
        _run_kwargs["_attachment_meta"] = _drained_attachment_meta
    # Replay identity rides as a parameter, matched by queue-entry id at the one
    # site that still has the entry. The replay must have drained ALONE: a merge
    # folding user input into the same dispatch is a correction, not the retry.
    # A failed run's entries put back together are that one retry, and each names
    # it by the id its replay records (``_requeue_agent_run``), whichever of them
    # is still queued; the run takes in nothing else.
    _run_retry = consumed[0].get(AGENT_RUN_RETRY_KEY) if agent_run or len(consumed) == 1 else None
    _claimed_replays = replays_of(slot).claim([{"id": _run_retry}] if _run_retry else consumed)
    if _claimed_replays:
        _run_kwargs["_replay"] = _claimed_replays
    if agent_run:
        _run_kwargs["_agent_run_entries"] = _run_entries
    if _run_retry:
        _run_kwargs["_synthetic_recovery_turn"] = True
    if is_recovery:
        _run_kwargs["_synthetic_recovery_turn"] = True
        if len(consumed) == 1 and consumed[0].get(_REPLAYS_COMPLETION_KEY) is True:
            _run_kwargs["_replays_completion"] = True
    # Read only while the entry is still the recovery or the wake: a person's edit
    # takes the automation origin off a requeued wake, and its words charge no loop.
    # An agent run of one loop's wakes alone (``_dequeue_agent_run`` keeps one
    # loop) is that loop's cycle, and the newest wake names it. A run that also
    # holds other sessions' notes is not the loop's own turn, so its fault is not
    # the loop's; its wakes' news rides the turn's own retry.
    _wakes_alone = not agent_run or all(_automation_nudge([item]) for item in consumed)
    if (is_recovery or is_automation_steer) and (len(consumed) == 1 or agent_run) and _wakes_alone:
        _wake = next(
            (
                item[_RECOVERED_WAKE_KEY]
                for item in reversed(consumed)
                if item.get(_RECOVERED_WAKE_KEY)
            ),
            None,
        )
        if _wake:
            _run_kwargs["_recovered_wake"] = _wake
    if _possibly_delivered_steer:
        _run_kwargs["_steer_possibly_delivered"] = True
    if any(item.get(DELIVERED_AGAIN_KEY) is True for item in consumed):
        _run_kwargs["_owner_steer_again"] = True
    # A re-routed automation refusal carries the originating wake's provenance
    # on its (non-durable, live-only) entry meta, so the successor turn it opens
    # inherits `_directive_self_wake` / `_directive_loop_id`. Without it, a
    # crewmate that retries `monitor_stop` from this turn would present an empty
    # wake id, skip the stale-wake guard, and remove a paused loop record a
    # person kept. Read from the live entry only (the entry carries a `kind`, so
    # it never persists), so forged wake authority cannot ride in from disk.
    if is_automation_notice:
        for item in consumed:
            _meta = item.get("meta")
            if isinstance(_meta, dict) and _meta.get(REFUSAL_SELF_WAKE_META_KEY) is True:
                _run_kwargs["_directive_self_wake"] = True
                _loop_id = _meta.get(REFUSAL_WAKE_LOOP_ID_META_KEY)
                if isinstance(_loop_id, str) and _loop_id:
                    _run_kwargs["_directive_loop_id"] = _loop_id
                break
    # Shared Crew: the drained turn is charged to the person who queued it, read
    # from the server-stamped author on the entries. Entries restored from disk
    # or written by different people name no one, so the turn falls to the
    # bounded Unknown or automation budget (shared_crew.turn_gate).
    from kiro_crew.shared_crew.turn_gate import (
        independent_turn,
        initiated_by,
        queued_initiator,
        queued_work,
    )

    # The owner mark is the dispatcher's fact about who queued the words; it rides
    # this turn's own call, so it ends with this dispatch (``turn_entry`` adopts
    # it only for a user-sent opener).
    _run_kwargs["_directive_owner_origin"] = directive_owner_origin
    from kiro_crew.tracing import steps as trace_steps
    from kiro_crew.tracing import subagents as trace_subagents
    from kiro_crew.tracing import workflows as trace_workflows

    # The sub-agent results, or the workflow run, these entries deliver: the
    # turn's trace joins that run's. Their queue wait and senders ride its turn span.
    with (
        independent_turn(),
        initiated_by(queued_initiator(consumed)),
        queued_work(consumed),
        trace_subagents.delivered(item.get("id") for item in consumed),
        trace_workflows.delivering(trace_workflows.run_of(consumed)),
        trace_steps.drained(consumed),
    ):
        task = spawn_guarded_turn(
            state,
            slot,
            _run_chat(state, slot, next_msg, **_run_kwargs),
        )
    # A retry the ending turn queued for itself (``_is_own_recovery``) is that
    # turn again under a new generation: it keeps the turn's first generation.
    lineage = slot._turn_lineage_generation()
    own_retry = _is_own_recovery(consumed, predecessor_actor, predecessor_turn_id)
    slot.task = task
    if started_ids is not None:
        started_ids.update(item["id"] for item in consumed if item.get("id"))
    if own_retry:
        slot._turn_lineage = (slot._turn_generation, lineage)
    if _run_kwargs.get("_turn_start_background"):
        BACKGROUND_START_TASKS.add(task)
    # A recovery replay of a Regenerate's message takes over its target now
    # that ``slot.task`` gave it the slot's generation.
    adopt_regenerate_target(slot, consumed, task)
    if _settleable:
        # Open the retention clock on the result files this row promises — but
        # only once the turn has actually run and the model has consumed the
        # prompt, since a "delivered" tombstone is durable and hides the folder
        # from restart recovery. The gateway deliberately left them un-tombstoned
        # while the row waited in the queue, because that clock would otherwise
        # expire before the row was ever consumed. Claimed by the
        # row's CONTENT, which is what a pre-consumption retry re-queues: its
        # queue-entry id is freshly minted and would match no debt.
        _arm_queued_delivery_settlement(state, slot, task, _settleable, _consumed)
    # The slot now reads running. A turn started on an IDLE slot has no other
    # push until its own end (``_finish_queue_cycle``), so the Sessions list
    # would show it idle for the whole turn. Coalesced per window, so
    # a caller that also pushes adds no extra broadcast. The suspend block logs
    # a failing flush instead of raising it: the turn has already started.
    with state.suspend_slots_push():
        state.push_slots_update()
    return True
