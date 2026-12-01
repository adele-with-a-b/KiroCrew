"""What a dashboard turn records about itself: its consumption reports, the recovery it queues
and the completion it owes, the terminal directive, and the coding-activity cadence."""

from __future__ import annotations

import inspect
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_delivery import (
    EXPANSIONS_OFF_META_KEY,
    MIRROR_REPLY_ONLY_META_KEY,
    attachment_meta,
)
from kiro_crew.dashboard.chat_delivery_owner_steer import DELIVERED_AGAIN_KEY, owed_after_cut
from kiro_crew.dashboard.chat_utils import RecoveryPayload, payload_for_replay
from kiro_crew.dashboard.recovery_replays import replays_of
from kiro_crew.dashboard.slot_queue_repository import (
    OWNER_CUT_OPENER_KEY,
    PROMPT_HOOKS_RAN_META,
    after_owner_front,
    stamp_source_channels,
)
from kiro_crew.wakatime.heartbeats import CADENCE_MIN_INTERVAL_SECS

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        COMMANDS_OFF_META_KEY,
        START_BACKGROUND_META_KEY,
        SUBAGENT_COMPLETION_KIND,
        SYNTHETIC_RECOVERY_KIND,
        KiroCrewConfig,
        ReplayFamily,
        _redact_tool_field,
        logger,
        note_coding_cadence,
    )
    from kiro_crew.dashboard.chat_turn.file_changes import _turn_line_changes
    from kiro_crew.dashboard.chat_turn.queue_drain import (
        _RECOVERED_WAKE_KEY,
        _RECOVERY_TURN_META_KEY,
        _REPLAYS_COMPLETION_KEY,
        _RESTORED_RETRY_KEY,
        TURN_ACTOR_META_KEY,
    )
    from kiro_crew.dashboard.chat_turn.recipient import (
        MIRROR_ECHO_OWED_META_KEY,
        _mirror_echo_owed,
    )
    from kiro_crew.dashboard.chat_turn.recovery import _session_stop_generation_for
    from kiro_crew.dashboard.chat_turn.regenerate_swap import carry_regenerate_target
    from kiro_crew.dashboard.chat_turn.steer_queue import _has_user_queued_followup
    from kiro_crew.dashboard.chat_turn.turn_entry import _stop_pressed
    from kiro_crew.dashboard.session_directive_apply import DirectiveOutcome


async def _report_consumed(turn, consumed: bool = True, *, irreversible: bool = False) -> None:
    _on_consumed = turn._on_consumed
    _on_irreversibly_consumed = turn._on_irreversibly_consumed
    slot = turn.slot
    if irreversible and not turn._irreversible_consumption_reported:
        turn._irreversible_consumption_reported = True
        if _on_irreversibly_consumed is not None:
            try:
                result = _on_irreversibly_consumed()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.debug(
                    "irreversible consumption report failed for slot %s",
                    slot.key,
                    exc_info=True,
                )
    if turn._consumed_reported != consumed:
        turn._consumed_reported = consumed
        if _on_consumed is not None:
            try:
                _on_consumed(consumed)
            except Exception:
                logger.debug("consumption report failed for slot %s", slot.key, exc_info=True)


def _prompt_hooks_ran(turn) -> bool:
    """Whether the prompt hooks already ran for an attempt of this turn's prompt.

    True once this attempt's UserPromptSubmit fire ran, or when the row the drain
    handed this turn carries the stamp an earlier attempt's requeue wrote. A
    person's message whose first attempt died before its fire (a cold start or a
    session claim that failed) has neither, so its re-send is their first fire.
    """
    if turn._prompt_hooks_fired:
        return True
    row = turn._current_message
    meta = row.get("meta") if isinstance(row, dict) else None
    return isinstance(meta, dict) and meta.get(PROMPT_HOOKS_RAN_META) is True


def _queue_recovery(
    turn,
    index: int,
    content: str,
    *,
    kind: str,
    payload: str = "",
    extra_meta: dict | None = None,
    keep_merge_cards: bool = False,
) -> str:
    """Queue a retry without losing a producer's consumption settlement.

    A verbatim requeue of this turn's ``message`` goes out as
    ``_message_without_merge_cards``: a turn that does not land puts its
    merge-card contexts back on the queue in the finally, and the replay
    turn drains them, so a replay still carrying the card's frame would
    hand the model the same card twice in one prompt. The thinking-binding
    rebuild passes ``message``, so this substitution is what strips its
    frame. The other arms pass ``_message_without_merge_cards`` themselves
    (the false-tool-blocker replay passes the pre-enrichment
    ``_incoming_message``, which carries no frame either; the auth-retry
    helper must, because it compares the text it is handed with the queue
    before queueing). The one caller that keeps the frames, the refusal
    fallback's replay, says so with ``keep_merge_cards``.

    Stamps FRESH admission context: a recovery entry replays
    externally admitted content verbatim under a new queue id, so without
    its own stamp the drain would either wave it past a link that appeared
    during the retry window (exemption) or destroy every recovery in a
    channel-born session (fail-closed). The requeue is the moment its
    admission is re-affirmed, and the turn's directive provenance rides
    along so the audience exemption follows the original author.

    A requeue of the sender's own text, unchanged, also keeps the sender's
    drop-notice addresses (the channel conversation or the sending session),
    so a retry the drain drops is reported to the same sender the first
    queueing would have told. The text is compared with the row the drain
    handed this turn, never with ``message``: the runner prepends context
    and failure notes to ``message`` before streaming, and a notice quoting
    that text would show the sender words that are not theirs. The
    addresses are read only off that handed row, which this process
    admitted; a row found by scanning the transcript may have been restored
    from disk, and a write target is never taken from there.
    """
    if turn._agent_started:
        # Every recovery replays or continues the prompt a turn answered, and a
        # turn the agent started answered none: queueing one would send the
        # agent a prompt no one wrote. Returns no queue id. The arms that
        # announce a retry skip such a turn before they reach here (they take
        # their nested-turn give-up), so a caller that still asks is one that
        # announced nothing, such as a Stop hook's block.
        logger.info("No recovery queued for agent-started turn on slot %s", turn.slot.key)
        return ""
    _commands_off = turn._commands_off
    _crew_log_actor = turn._crew_log_actor
    _current_message = turn._current_message
    _current_replay_message = turn._current_replay_message
    _directive_channel_origin = turn._directive_channel_origin
    _directive_user_origin = turn._directive_user_origin
    # The owner mark is read off the SLOT, not the turn's call: it is the
    # dispatcher's `_directive_owner_origin` as the turn's entry adopted it and as
    # any non-owner steer since has narrowed it, and the turn's end clears it. A recovery is a
    # second turn of the same request, so it carries the mark exactly as it
    # stands now -- a retried owner lookup keeps its authority, and a turn a
    # peer steered into does not regain the authority that steer took away.
    # Never wider than the user mark, which is the rule everywhere the owner
    # mark is written.
    _recovery_owner_origin = getattr(turn.slot, "_turn_owner_sent", False) is True and bool(
        _directive_user_origin
    )
    _on_consumed = turn._on_consumed
    _on_irreversibly_consumed = turn._on_irreversibly_consumed
    _recovery_turn_id = turn._recovery_turn_id
    _turn_is_completion = turn._turn_is_completion
    session_key = turn.session_key
    slot = turn.slot
    state = turn.state
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        CHANNEL_RECIPIENT_META_KEY,
        SEND_DISCARD_CUT_OFF_RUN,
        SEND_ORIGIN_META_KEY,
        containment_meta,
    )

    if content == turn.message and not keep_merge_cards:
        content = turn._message_without_merge_cards
    _address_keys = (CHANNEL_RECIPIENT_META_KEY, SEND_ORIGIN_META_KEY)
    _recovery_meta = containment_meta(state, slot)
    # A caller's extra meta can be the handed row's whole meta, so its
    # addresses are dropped here: the comparison below is their one writer.
    _recovery_meta.update((k, v) for k, v in (extra_meta or {}).items() if k not in _address_keys)
    if isinstance(_current_message, dict) and content == _current_message.get("content"):
        _row_meta = _current_message.get("meta")
        if isinstance(_row_meta, dict):
            for _key in _address_keys:
                if _key in _row_meta:
                    _recovery_meta[_key] = _row_meta[_key]
    if _commands_off:
        # A recovery is a second turn of the SAME message: a channel entry that
        # arrived as turn content stays turn content when its retry drains, or
        # the retry would run the words the original turn was told not to.
        _recovery_meta[COMMANDS_OFF_META_KEY] = True
    if turn._expansions_off:
        # The same holds for a tap's mentions: the retry keeps them as text.
        _recovery_meta[EXPANSIONS_OFF_META_KEY] = True
    if turn._turn_start_background:
        # The same holds for a BACKGROUND start a bulk Resume asked for: nobody
        # waits on its retry either, so the retry starts BACKGROUND too.
        _recovery_meta[START_BACKGROUND_META_KEY] = True
    if turn._mirror_reply_only:
        # A recovery is a second turn of the same Heartbeat wake: it mirrors only its reply too.
        _recovery_meta[MIRROR_REPLY_ONLY_META_KEY] = True
    if turn._card_origin:
        # A recovery is a second turn of the SAME card reply: it stays untrusted,
        # or a retry would run the page's words with the thread's auto-approval.
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        _recovery_meta[CARD_ORIGIN_META_KEY] = True
    if payload == RecoveryPayload.ORIGINAL and isinstance(_current_replay_message, dict):
        # ORIGINAL replays must preserve the triggering row's attachment
        # lists. The provider prompt already carries the full markers, but
        # without these lists the replayed transcript row falls back to a
        # whitespace-bounded path and truncates spaced attachment names.
        _recovery_meta.update(attachment_meta(_current_replay_message.get("meta")))
    if _prompt_hooks_ran(turn):
        # The next attempt is a replay for its prompt hooks only when one of this
        # prompt's attempts ran them; the stamp rides the requeue chain until then.
        _recovery_meta[PROMPT_HOOKS_RAN_META] = True
    if payload == RecoveryPayload.ORIGINAL and _mirror_echo_owed(turn):
        # The person's own words, replayed because the turn died before its
        # mirror echo point: the replay owes that echo (``_prompt_typed_in_dashboard``).
        _recovery_meta[MIRROR_ECHO_OWED_META_KEY] = True
    # A retry of a workflow run's completion turn reports the same run: its entry
    # names it the way the first queueing did (tracing/workflows.py).
    from kiro_crew.tracing import workflows as trace_workflows

    # A verbatim retry of an agent run's turn is the run again: its own entries go
    # back, each with its own meta, rather than one entry of every text. Only while
    # the run is unread: once a hard Stop ended it, a put-back took it or the model
    # started to answer it, nothing is queued for it.
    if turn._agent_run_entries and content in (turn.message, turn._message_without_merge_cards):
        _unread = turn._agent_run_entries if turn.turn_exit.unread_run else []
        _recovery_qid = _requeue_agent_run(turn, index, _unread)
        if not _recovery_qid:
            return ""
    else:
        if turn._agent_run_entries:
            # A continuation on the session that holds the run may answer it: the run
            # ends here, and the tail neither puts it back nor tells its senders it was
            # not delivered. A reset session does not hold it
            # (``_native_session_lacks_the_prompt``), though the continuation's
            # interrupted-turn preamble can carry the run's last row, so each sender
            # is told the model may or may not have read it and it is not queued again.
            if turn.turn_exit.unread_run and (
                turn.needs_session_reset or turn.needs_conversation_discard
            ):
                _end_agent_run(
                    state, slot, turn.turn_exit.unread_run, cause=SEND_DISCARD_CUT_OFF_RUN
                )
            turn.turn_exit.unread_run = None
        _recovery_qid = slot.queue_insert(
            index,
            content,
            kind=kind,
            payload=payload,
            # The turn's actor rides along with the admission stamp, and for the
            # same reason: a recovery is a SECOND TURN OF THE SAME ACTOR, so
            # letting it fall back to the default would record an autonudge's or a
            # cron's retry as a user turn. The requeue is the only moment that
            # actor is still known -- the drain sees a fresh queue id and, for a
            # recovery, no kind that names a producer. The ORIGINAL-replay
            # attachment lists merged above ride along in _recovery_meta.
            meta={
                **_recovery_meta,
                **trace_workflows.recovery_meta(_recovery_turn_id),
                TURN_ACTOR_META_KEY: _crew_log_actor,
                _RECOVERY_TURN_META_KEY: _recovery_turn_id,
            },
            on_consumed=_on_consumed if not turn._consumed_reported else None,
            on_irreversibly_consumed=(
                _on_irreversibly_consumed if not turn._irreversible_consumption_reported else None
            ),
            directive_user_origin=_directive_user_origin,
            directive_channel_origin=_directive_channel_origin,
            directive_owner_origin=_recovery_owner_origin,
        )
    # A recovery a Regenerate turn queues before it has any reply (a replay of
    # its message or a continuation) is the same Regenerate's next attempt: it
    # settles the previous reply, not this turn.
    carry_regenerate_target(slot, _recovery_qid)
    # A retry of a completion turn still reports on the same sub-agent runs, so
    # its trace joins theirs (tracing/subagents.py).
    from kiro_crew.tracing import subagents as trace_subagents

    trace_subagents.requeue(_recovery_turn_id, _recovery_qid)
    # A recovery of a channel message is still that channel's words: it keeps
    # the channels admission judges it by. A restriction only, so it is kept
    # even on a turn whose channel-origin flag a restart removed.
    stamp_source_channels(slot, _recovery_qid, getattr(turn, "_directive_source_channels", ()))
    _replays_this_turn = content in (turn.message, turn._message_without_merge_cards)
    if _replays_this_turn and _turn_is_completion:
        # A verbatim requeue still replays the completion; runner-written
        # text queued after it (a continuation, a retry prompt) does not.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_REPLAYS_COMPLETION_KEY] = True
                break
    if turn._wake_cycle:
        # A loop's own cycle retried is still that cycle: its fault charges the loop.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_RECOVERED_WAKE_KEY] = turn._wake_cycle
                break
    if turn._turn_provenance_restored:
        # A restored turn retried is still that turn: the `user` stamped above is
        # only the fallback, so the retry keeps the restored mark too.
        for _entry in slot._queue:
            if _entry.get("id") == _recovery_qid:
                _entry[_RESTORED_RETRY_KEY] = True
                break
    if turn._is_refusal_retry_turn and index == 0 and _replays_this_turn:
        # A verbatim requeue of the refusal retry's own message REPLACES
        # the consumed replay, whichever recovery family issued it: carry
        # the retry identity and fresh stop snapshots onto the new entry.
        # The per-family guards run at REQUEUE time and cannot see a
        # correction or Stop landing in the requeue-to-dispatch window;
        # the identity puts the requeued entry under the drain's
        # refusal-specific validation (stop generations, rebind,
        # supersession) and the consume-seam re-check, and the re-run
        # stays the episode's one retry (allowance spent) instead of
        # presenting as a genuine turn. It keeps the binding the swap ran
        # under (``_refusal_fallback_session_key``).
        _refusal_key = getattr(slot, "_refusal_fallback_session_key", "")
        replays_of(slot).arm(
            ReplayFamily.CONTENT_FILTER,
            entry_id=_recovery_qid,
            session_key=_refusal_key,
            stop_gen=getattr(slot, "_stop_generation", 0),
            session_stop_gen=_session_stop_generation_for(
                getattr(state, "sessions", None), _refusal_key or session_key
            ),
        )
    # A queued continuation means the turn is NOT a terminal dead end: it will
    # run on this same slot. Retract any dead-turn bell a terminal arm set
    # earlier this turn (a refusal arm whose Stop-hook continuation is queued
    # afterward, a transient give-up that is then re-queued), so the finally
    # choke point does not ring "a chat stopped" while the chat continues.
    turn.died_notice = None
    return _recovery_qid


def _requeue_agent_run(
    turn, index: int, entries: list[dict], *, retry: bool = True, counted: bool = True
) -> str:
    """Put a failed agent run's entries back at *index*, in order; the last one's id.

    The run's turn failed before it landed (``_dequeue_agent_run``). Each entry goes
    back with its own text, meta and origin flags, so every note keeps its sender
    card and drop-notice address and every wake its nudge, and the containment sweep
    judges each one again. Each names the row it already has (``AGENT_RUN_ROW_KEY``),
    which the drain that runs it reuses. With *retry* each also names the retry it
    belongs to (``AGENT_RUN_RETRY_KEY``), so the entries re-form this run alone and
    the drain runs it as the turn's recovery. The retry is named by the returned id,
    the one a replay family arms on: so the replay's record names every entry of the
    run, not only its last (``recovery._replay_ids``). Without it they are queued
    agents' rows again (``_settle_unread_run``).

    Each entry goes back at most once (``AGENT_RUN_PUT_BACKS_META``, in the meta the
    durable queue copy keeps): one already put back ends instead, and its sender is
    told (``_end_agent_run``), so no run can go round the queue for ever. A run that
    is not unread (ended, put back, or answered) is handed in as no entries
    (``_queue_recovery``): nothing goes back, and the id is empty. A put-back the
    owner's own message caused (``_owner_cut_owed``) is not *counted*: it neither
    spends an entry's one put-back nor ends one already put back, since each such
    cut takes a message the owner typed, so the run cannot go round by itself.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        AGENT_RUN_META,
        AGENT_RUN_PUT_BACKS_META,
        AGENT_RUN_RETRY_KEY,
        AGENT_RUN_ROW_KEY,
    )

    slot = turn.slot
    # Back on the queue: the turn's tail has no unread run left to settle.
    turn.turn_exit.unread_run = None
    again = [e for e in entries if counted and (e.get("meta") or {}).get(AGENT_RUN_PUT_BACKS_META)]
    if again:
        _end_agent_run(turn.state, slot, again)
        entries = [e for e in entries if not (e.get("meta") or {}).get(AGENT_RUN_PUT_BACKS_META)]
    qid = ""
    requeued_run: list[dict] = []
    for offset, entry in enumerate(entries):
        last = offset == len(entries) - 1
        meta = {k: v for k, v in (entry.get("meta") or {}).items() if k != AGENT_RUN_META}
        if counted:
            meta[AGENT_RUN_PUT_BACKS_META] = 1
        qid = slot.queue_insert(
            index + offset,
            entry["content"],
            meta=meta,
            on_consumed=turn._on_consumed if last and not turn._consumed_reported else None,
            on_irreversibly_consumed=(
                turn._on_irreversibly_consumed
                if last and not turn._irreversible_consumption_reported
                else None
            ),
            directive_user_origin=entry.get("_directive_user_origin") is True,
            directive_channel_origin=entry.get("_directive_channel_origin") is True,
            directive_owner_origin=entry.get("_directive_owner_origin") is True,
        )
        requeued = next(item for item in slot._queue if item.get("id") == qid)
        requeued[AGENT_RUN_ROW_KEY] = entry.get(AGENT_RUN_ROW_KEY)
        if entry.get(_RECOVERED_WAKE_KEY):
            requeued[_RECOVERED_WAKE_KEY] = entry[_RECOVERED_WAKE_KEY]
        requeued_run.append(requeued)
    for requeued in requeued_run if retry else ():
        requeued[AGENT_RUN_RETRY_KEY] = qid
    if not qid:
        # Nothing went back, so no retry turn lands to reset the ladder: the next
        # turn starts at its foot.
        slot._empty_response_retries = 0
        slot._session_not_found_retry_used = False
    return qid


def _settle_unread_run(state, slot, turn_exit) -> None:
    """Settle an agent run its turn ended without the model starting to answer.

    Every exit of a run's turn comes here once (``_end_turn_tail``), and one rule
    settles it: the run goes back on the queue at most once (``_requeue_agent_run``),
    and every other ending tells each sender and consumes the notes
    (``_end_agent_run``). It goes back, behind the owner's entries
    (``after_owner_front``), when something took the turn over: it never reached its
    ``try``, a Stop was pressed, or a person's message, a pending steer or another
    session's note is waiting. It ends when the turn was never admitted (a refused
    or expired admission, or an exit while admission waited), when the model
    refused it, and when the turn failed on its own, which a retry would repeat. A
    hard Stop ends it with the queue it clears (``turn_stop``), so nothing is left.
    """
    entries, turn = turn_exit.unread_run, turn_exit.run_turn
    turn_exit.unread_run = None
    if not entries:
        return
    # The refusal is read without the turn's unbound-local guard: an exit above its
    # main ``try`` never bound it.
    if (
        turn is not None
        and vars(turn).get("_turn_refusal") is None
        and (
            turn_exit.outcome is None
            or _stop_pressed(turn)
            or _has_user_queued_followup(slot)
            or getattr(slot, "_pending_steers", None)
        )
    ):
        _requeue_agent_run(
            turn,
            after_owner_front(slot._queue),
            entries,
            retry=False,
            counted=not turn_exit.owner_cut,
        )
        return
    _end_agent_run(state, slot, entries)


def _stopped_since_entry(slot, turn) -> bool:
    """Whether a person pressed Stop on *slot* or its session since *turn* entered."""
    held = vars(turn)
    return bool(
        slot._stopping
        or slot._stop_state != "idle"
        or slot._stop_generation != held.get("_stop_gen_at_entry")
        or _session_stop_generation_for(held.get("sessions"), held.get("session_key", ""))
        != held.get("_session_stop_gen_at_entry")
    )


def _owner_cut_owed(slot, turn_exit) -> Any:
    """The turn the owner's typed message cut in a Conductor chat, when its opener is owed again.

    Read at the turn's tail, while the slot still names this turn's owner. The cut
    was armed and sent (``responsive_chat.arm_owner_cut``, ``_cancel_owned``) and the
    turn did not land: a cancel that came too late for a turn that finished owes
    nothing. A Stop a person pressed since outranks it, and an unread run goes back
    by its own rule (``_settle_unread_run``). None when nothing is owed, and then the
    reference copy the cancel took is dropped: the owner's turn is handed neither it
    nor the Bot road's guidance. A cut that did end the turn is no put-back of its
    run's one (``turn_exit.owner_cut``), and an owner's message the turn had read
    runs again (``owed_after_cut``).
    """
    turn, cut = turn_exit.run_turn, getattr(slot, "_responsive", None)
    if (
        turn is None
        or cut is None
        or cut.owner is not turn_exit.responsive_owner
        or not (cut.owner_cut and cut.interrupted)
    ):
        return None
    cut.owner_cut = False
    if vars(turn).get("_turn_landed") is not False or _stopped_since_entry(slot, turn):
        cut.recovery = []
        return None
    turn_exit.owner_cut = True
    owed_after_cut(slot)
    if turn_exit.unread_run:
        cut.recovery = []
        return None
    return turn


def _requeue_owner_cut(slot, turn) -> None:
    """Queue again, once, the opener of the turn the owner's message cut (``_owner_cut_owed``).

    Called by the hand-off after the unread steers went back, so the owner's
    message is at the front and this lands behind every entry of the owner's
    (``after_owner_front``): a recovery entry queued first would lead the queue.
    The opener goes back as the turn's own retry does (``_queue_recovery``: the same
    actor, origin flags, sender addresses and wake), never as the owner's; a read
    agent run goes back as its entries (``_requeue_agent_run``, not counted as the
    run's one put-back). The opener is marked (``OWNER_CUT_OPENER_KEY``): no retry
    that leads the queue, so an entry the owner types later still runs first, and
    kept across a restart. The next prompt, the owner's, is told that work comes
    again (``responsive_chat.prompt_context``), unless a message the cut turn had
    read comes again first (``deliver_again``).
    """
    if _stopped_since_entry(slot, turn):
        # The hand-off awaits while held steers join the queue: a Stop pressed
        # meanwhile outranks the cut as one pressed before the tail does.
        slot._responsive.recovery = []
        return
    index = after_owner_front(slot._queue)
    if turn._agent_run_entries:
        qid = _requeue_agent_run(turn, index, turn._agent_run_entries, retry=False, counted=False)
    else:
        qid = _queue_recovery(
            turn,
            index,
            turn.message,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=payload_for_replay(vars(turn).get("_is_synthetic") is True),
        )
        for entry in slot._queue:
            if qid and entry.get("id") == qid:
                # No retry that leads the queue, and kept across a restart.
                entry[OWNER_CUT_OPENER_KEY] = True
    if qid and not any(item.get(DELIVERED_AGAIN_KEY) for item in slot._queue):
        slot._responsive.requeued = slot._responsive.recovery
    else:
        # Nothing went back, or a message of the owner's the cut turn had read runs
        # first under its own note (``AGAIN_NOTE``): no turn is told to leave work
        # to the opener's turn, and none is handed the reference.
        slot._responsive.recovery = []


def _end_agent_run(state, slot, entries: list[dict], *, cause: str = "") -> None:
    """Consume an agent run's entries no turn answered, and tell each sender.

    The one owner of a run's last ending (``_settle_unread_run``): a second ending
    before the model answered, a refusal, an admission that never let the turn run,
    a failure a retry would repeat, a hard Stop (``turn_stop``, with *cause*), and a
    continuation on a reset session (``_queue_recovery``, with *cause*).
    None of them is queued again; their receipts went when the drain took them.
    """
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        SEND_DISCARD_UNREAD_RUN,
        notify_send_origin_discarded,
    )

    for entry in entries:
        notify_send_origin_discarded(
            state,
            entry_meta=entry.get("meta"),
            target_slot=slot,
            text=entry.get("content") or "",
            cause=cause or SEND_DISCARD_UNREAD_RUN,
        )


def _replay_owes_delivery(turn) -> bool:
    """Whether a verbatim requeue of this turn replays a completion still owed.

    Decided once, at the requeue. A sub-agent completion the model never
    consumed is a result the parent is still owed, so its replay is queued
    as the completion it is (``SUBAGENT_COMPLETION_KIND``, as the sign-in
    retry does) with no recovery-family record: no Stop, rebind or newer
    message cancels it, the admission sweep exempts it, and it runs like
    any queued completion. Only a turn whose message IS the completion
    (``_turn_is_completion``) qualifies: the synthesis turn, a continuation
    or a retry prompt is runner-written, and a turn after the completion
    was consumed owes nothing, so each stays an ordinary, cancellable
    recovery. A hard kill discards it like everything else queued.
    """
    _on_consumed = turn._on_consumed
    _turn_is_completion = turn._turn_is_completion
    slot = turn.slot
    return (
        _turn_is_completion
        and _on_consumed is not None
        and not turn._consumed_reported
        and slot._stop_state != "killing"
    )


def _requeue_owed_completion(turn) -> None:
    """Queue this turn's owed completion again, as a completion.

    Without its merge-card frames: the finally puts the cards' contexts back
    on the queue and the replay turn drains them.
    """
    _current_message = turn._current_message
    _queue_recovery(
        turn,
        0,
        turn._message_without_merge_cards,
        kind=SUBAGENT_COMPLETION_KIND,
        extra_meta=(
            _current_message.get("meta")
            if _current_message is not None and isinstance(_current_message.get("meta"), dict)
            else None
        ),
    )


def _record_terminal_directive(turn, kind: str, outcome: DirectiveOutcome, tcid: str) -> None:
    _terminal_directive_tcids = turn._terminal_directive_tcids
    if not outcome.ends_turn:
        return
    if tcid:
        _terminal_directive_tcids.add(_redact_tool_field(tcid))
    if not turn._terminal_directive_applied:
        turn._terminal_directive_applied = True
        turn._terminal_directive_kind = kind
        # A Bot's Heartbeat wake mirrors only a real reply: no outcome line.
        turn._terminal_directive_text = "" if turn._mirror_reply_only else outcome.text


def _wt_maybe_cadence(turn) -> None:
    """Emit a throttled cadence heartbeat for CONFIRMED coding activity.

    Fires only after a coding call is confirmed by an approved permission
    decision, never at pre-decision announcement, so a denied tool never
    produces a row. Same scope as the end-of-turn beat: interactive user
    turns only, never a restricted or app slot, and never a gateway-restart
    replay whose actor stamp was lost. Throttled per turn so a burst of
    coding calls yields one beat, giving WakaTime intra-turn timestamps to
    accrue duration without flooding its ~2-minute buckets.
    """
    _crew_log_actor = turn._crew_log_actor
    _turn_provenance_restored = turn._turn_provenance_restored
    slot = turn.slot
    if _crew_log_actor != "user" or _turn_provenance_restored or slot.is_restricted or slot._app:
        return
    _wt_now = time.monotonic()
    if turn._wt_last_cadence == 0.0 or _wt_now - turn._wt_last_cadence >= CADENCE_MIN_INTERVAL_SECS:
        turn._wt_last_cadence = _wt_now
        note_coding_cadence(turn._turn_project or None)


def _wt_note_approved(turn, event) -> None:  # noqa: ANN001 -- ACP event union
    """Count one approved coding call without retaining its id."""
    if turn._wt_deciding_coding:
        turn._wt_coded_this_turn = True
        _wt_maybe_cadence(turn)
    turn._wt_deciding_coding = False


# The opt-in gate, config load, per-file snapshot reads,
# and line-change diff touch disk or run quadratic work,
# so they run off the event loop. Destination credentials
# are deliberately resolved later, inside the send task.
def _wt_collect(turn) -> tuple[Any, int] | None:
    slot = turn.slot
    _cfg = KiroCrewConfig.load()
    if not (_cfg.wakatime.enabled and _cfg.wakatime.send_heartbeats):
        return None
    return _cfg, _turn_line_changes(getattr(slot, "_file_changes", None))
