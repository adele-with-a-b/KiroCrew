"""The dashboard turn's stream of text and thinking chunks: each chunk's live redaction (the
live-stream and thinking-stream sinks' redactors) and the segment a text chunk extends
(``_on_text_chunk``, ``_on_thinking_chunk``, ``_release_held_text``), the hold that keeps the
backend's alternation placeholder out of the reply (``_settle_echo_hold``), the notice row
that keeps text written after a quiet end (``_keep_text_after_quiet_end``), and the mark
a segment gets when its model message ended on its text (``_on_reply_end``)."""

from __future__ import annotations

import re
import time
from dataclasses import replace as _event_with_text
from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import chunk_generation, open_construct_at_end
from kiro_crew.messaging.alternation_echo import could_be_echo, echo_prefix_len, is_echo

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        crew_log_emit,
        logger,
    )
    from kiro_crew.dashboard.chat_turn.regenerate_swap import note_regenerate_notice
    from kiro_crew.dashboard.chat_turn.segment_flush import (
        _accumulate_segment_raw,
        _redact_delta,
        _redact_segment_text,
    )
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _report_consumed
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _cut_segment, _settle_held


async def _on_text_chunk(
    turn: _ChatTurn, event, *, released: bool = False, echo_checked: bool = False
) -> None:
    """A chunk of the reply's text: its live redaction and the segment it extends.

    ``released``: a chunk ``_release_held_text`` replays, past the post-terminal drop.
    ``echo_checked``: a chunk ``_settle_echo_hold`` replays, past the placeholder hold.
    """
    _activity_after_terminal = turn._activity_after_terminal
    _compaction_notice_chunks = turn._compaction_notice_chunks
    _compaction_text_offset = turn._compaction_text_offset
    _crew_log_sid = turn._crew_log_sid
    _crew_log_step = turn._crew_log_step
    _crew_log_step_t0 = turn._crew_log_step_t0
    _crew_log_turn_no = turn._crew_log_turn_no
    _person_steered_turn = turn._person_steered_turn
    _ttft_visible = turn._ttft_visible
    _wsred = turn._wsred
    in_tool_group = turn.in_tool_group
    slot = turn.slot
    state = turn.state
    # The cut a reply end owes (``_on_reply_end``) is paid by the next message's
    # first chunk with words in it, or dropped by a tool group's own cut. A chunk of
    # only whitespace joins the ended text, so a next message that writes nothing
    # else never leaves the turn's final text blank.
    reply_end_cut_owed = turn._reply_end_cut_owed and (
        in_tool_group or bool((event.text or "").strip())
    )
    if reply_end_cut_owed:
        _reply_end_cut_owed = False
        turn._reply_end_cut_owed = _reply_end_cut_owed
    # If we just exited a tool group, finalize the streaming
    # message so post-tool text starts a fresh message. The wire
    # redactor is NOT flushed: what it still holds from before the
    # tools is joined to this text (see _cut_segment).
    if in_tool_group:
        _open_construct = open_construct_at_end(turn.assistant_text)
        if turn.assistant_text and _open_construct:
            _deferred_cut_text = turn.assistant_text
            turn._deferred_cut_text = _deferred_cut_text
            logger.debug(
                "segment cut deferred on %s — %s still open",
                slot.key,
                _open_construct,
            )
        elif turn.assistant_text:
            _cut_segment(turn)
            _turn_flushed_visible_text = True
            turn._turn_flushed_visible_text = _turn_flushed_visible_text
        else:
            # No accumulated text, but still tell frontend to
            # finalize any streaming message before tools.
            state.broadcast_ws("chat_segment", {"slot": slot.key})
        # Fallback: text after tools means all preceding tools
        # are complete — mark any that weren't already marked
        # (e.g. tools with no output).
        for m in reversed(slot.messages):
            if m.get("role") == "tool" and not m.get("meta", {}).get("done"):
                m.setdefault("meta", {})["done"] = True
                tcid = m.get("meta", {}).get("tool_call_id", "")
                if tcid:
                    state.broadcast_ws(
                        "tool_result",
                        {
                            "slot": slot.key,
                            "tool_call_id": tcid,
                            "output": "",
                            "final": True,
                        },
                    )
            # A `card` row is a change card / guide offer the
            # tool group's own call put into the conversation, so
            # the scan reads past it like the tool rows around it.
            elif m.get("role") not in ("tool", "permission", "chunk", "card"):
                break
        # The same inference for the log. A tool that produced no
        # output sent no result frame, so its call is still open here;
        # without this it stays open for the life of the file.
        #
        # `completed` is passed EXPLICITLY, and only here: the model
        # went on to produce this text, so the tools it was waiting on
        # did finish. The turn-end closers cannot say that and take the
        # emitter's `unknown` default instead.
        crew_log_emit.close_open_tool_calls(_crew_log_sid, _crew_log_turn_no, status="completed")
        # Text after a tool group means the model was called AGAIN:
        # close the call that issued those tools and open the next.
        # This transition is the only per-model-call boundary the
        # stream exposes -- its terminal event is the turn's, not a
        # call's -- so the step is derived here rather than reported.
        crew_log_emit.on_step_completed(
            _crew_log_sid,
            _crew_log_turn_no,
            _crew_log_step,
            ms=int((time.monotonic() - _crew_log_step_t0) * 1000),
        )
        _crew_log_step = crew_log_emit.on_step_started(_crew_log_sid, _crew_log_turn_no)
        turn._crew_log_step = _crew_log_step
        _crew_log_step_t0 = time.monotonic()
        turn._crew_log_step_t0 = _crew_log_step_t0
    elif (
        reply_end_cut_owed
        and turn.assistant_text
        and not open_construct_at_end(turn.assistant_text)
    ):
        # The open text is a model message that ended (``_on_reply_end``) and
        # this text is the next message's first: it starts a row of its own, so
        # the transcript shows where the first reply ended (TurnBlock's
        # ReplyContinuedNote). Decided on this chunk alone: text that ended
        # inside an open construct stays whole, and a later chunk closing it
        # must not cut the next message's text in two.
        _cut_segment(turn)
        _turn_flushed_visible_text = True
        turn._turn_flushed_visible_text = _turn_flushed_visible_text
    in_tool_group = False
    turn.in_tool_group = in_tool_group
    if turn._terminal_directive_applied and not _person_steered_turn and not released:
        # Turn-end contract: the applied terminal directive is the
        # turn's LAST act, so text after it is never the turn's
        # output. It is not accumulated or streamed: a quiet end
        # renders no assistant bubble, whatever the model goes on to
        # say, and the turn-end count reports it. The common source is
        # not the model's own words at all: a quiet end leaves the
        # backend's history on a tool result, the backend's
        # alternation repair fabricates a self-describing assistant
        # placeholder to fill that gap on the next request, and the
        # model reads it back as its own prior reply and repeats it
        # after each later quiet end. Holding on the structured
        # signal, not the placeholder's wording, covers that and every
        # other late text alike. The text is held, not dropped: with no
        # person's steer pending, or one the turn ends without reading, it is
        # kept as one folded notice row (_keep_text_after_quiet_end), so a
        # real answer is never lost.
        _activity_after_terminal += 1
        turn._activity_after_terminal = _activity_after_terminal
        steer_pending = bool(getattr(slot, "_pending_steers", None))
        if steer_pending and not turn._held_for_steer:
            # A person's steer is pending, so what follows may answer it
            # (_release_held_text streams that). The text held before it
            # answers no one, so it is kept as its notice first.
            _keep_text_after_quiet_end(turn)
            turn._held_for_steer = True
        elif turn._held_for_steer and not steer_pending:
            # The waiting list emptied before the model read the steer (an
            # Unsend, Edit or Queue take-back, a steer the backend refused, a
            # hard Stop), so the run held for it answers no one either. The run
            # carries on unflagged and is kept whole where it ends, so a value
            # cut across this point is redacted as one text.
            turn._held_for_steer = False
        # Every chunk joins the held run, which is kept or released where it ends.
        turn._held_after_terminal.append(event)
        return None
    if not echo_checked and not event.control_notice and not turn.has_assistant_text:
        # A segment that opens like the backend's alternation placeholder
        # (``alternation_echo``) is held off the wire and the window until it
        # either is that text, and is dropped, or stops matching it.
        _echo_held = turn._echo_held
        _echo_text = "".join(e.text or "" for e, _ in _echo_held) + (event.text or "")
        if could_be_echo(_echo_text):
            _echo_held.append((event, released))
            return None
        _echo_replay = [*_echo_held, (event, released)]
        _echo_held.clear()
        _echo_end = echo_prefix_len(_echo_text)
        if _echo_end:
            # The placeholder, then the model's own words in the same segment.
            await _drop_echo(turn)
            _echo_rest = _echo_text[_echo_end:].lstrip()
            _echo_replay = (
                [(_event_with_text(event, text=_echo_rest), released)] if _echo_rest else []
            )
        for _echo_ev, _echo_rel in _echo_replay:
            await _on_text_chunk(turn, _echo_ev, released=_echo_rel, echo_checked=True)
        return None
    # The streamed delta is NOT written to the ledger. Redacting each
    # delta on its own cannot see a credential split across two of
    # them, and token-by-token streaming makes that split the common
    # case -- so the pieces would land in an append-only file that a
    # reader can concatenate. The redacted whole body on
    # ``message/sent`` carries the same content, redacted once over
    # text where the credential is intact and therefore matchable.
    #
    # Pass 4 (`?token=` values) is DEFERRED to that whole-segment run
    # while a companion prefix set is installed: a delta cut inside an
    # approval link shows the pass a `token=` with no prefix before it,
    # so the value is redacted here and the exemption `_redact_segment`
    # would have granted can never apply. Every other pass still runs
    # per delta; the live wire goes through `_wsred`, which never
    # exempts; with the empty default prefix set nothing changes.
    safe_chunk, _removed = _redact_delta(event.text)
    if event.message_id:
        slot.segment_message_id = event.message_id
    _accumulate_segment_raw(slot, event.text, safe_chunk, _removed)
    if not turn.has_assistant_text:
        _compaction_text_offset = 0
        turn._compaction_text_offset = _compaction_text_offset
    if not event.control_notice and safe_chunk.strip():
        slot._turn_wrote_text = True
        # A model answered after a refusal hop: its dropped text is not put back.
        turn._refused_segment = None
    turn.append_assistant_text(safe_chunk)
    if event.control_notice:
        # A backend control notice that arrived as assistant text
        # (the claude adapter's "Compacting..."). It accumulates,
        # streams and persists exactly like any other chunk — the
        # text path is deliberately untouched, because every attempt
        # to special-case it there was swallowed by a later layer.
        # Record it instead, so the post-compaction gate can tell
        # the turn's own ANSWER from a control frame: a notice
        # counted as an answer would shadow the continuation branch
        # and leave the request unanswered.
        _compaction_notice_chunks.append(safe_chunk)
        # A Regenerate tells its reply from a control frame the same way: a
        # notice-only row must not replace the previous reply.
        note_regenerate_notice(slot, safe_chunk)
    # Set BEFORE the `_turn_emitted` flip: the consumption report
    # below must stay adjacent to that flip
    # (test_subagent_delivery_ttl_anchor pins that consumption is reported at the
    # first text or tool event), so a diagnostic flag goes
    # above it rather than between the two.
    _saw_text_chunk = True
    turn._saw_text_chunk = _saw_text_chunk
    _turn_emitted = True  # tokens delivered — transient retry now unsafe
    turn._turn_emitted = _turn_emitted
    await _report_consumed(turn, irreversible=True)
    # Stream to the wire through the rolling buffer so a credential
    # split across token boundaries can't cross a broadcast boundary
    # unredacted. Only the confirmed-safe prefix is emitted;
    # the trailing (possibly-partial-credential) run is withheld until
    # the next chunk or the segment flush. assistant_text above still
    # accumulates the full text for the authoritative final redaction.
    # The first output after a tool call or approval prompt also
    # settles the run held there (see _cut_segment).
    # A run left withheld that is one plain word ending a sentence goes out with
    # this chunk: nothing after it can make it part of a credential.
    wire = _wsred.feed(event.text) + _wsred.release_sentence_end()
    if wire:
        wire = _settle_held(turn, wire, continued=True)
    if wire:
        _ttft_visible.mark(wire)
        turn.chunk_seq += 1
        slot._chunk_seq = turn.chunk_seq
        # Same seq and generation on the window row as on the wire
        # frame (see _flush_text_stream) so a mid-stream snapshot
        # carries them.
        row = slot.append("chunk", wire, "chunk")
        row["seq"] = turn.chunk_seq
        row["gen"] = chunk_generation()
        # Push chunk to WS clients (HTTP SSE reader drains from slot._pending)
        state.broadcast_ws(
            "chat_chunk",
            {
                "slot": slot.key,
                "content": wire,
                "seq": turn.chunk_seq,
                "gen": chunk_generation(),
            },
        )


async def _release_held_text(turn: _ChatTurn, *, before_tool: bool = False) -> None:
    """Stream the text held after a quiet end once ``_on_steer_consumed`` lifted the drop.

    ``before_tool``: a tool call is about to render, so the text held so far goes out
    first and the transcript keeps the model's order. Text the model writes before a
    tool call is its work, not the backend's placeholder, so it is kept even if the
    steer is never echoed; only text with no tool call after it stays held.

    Text held with no person's steer pending is never streamed: it goes to its
    folded notice (:func:`_keep_text_after_quiet_end`) at the same two points.
    """
    _activity_after_terminal = turn._activity_after_terminal
    _held_after_terminal = turn._held_after_terminal
    _person_steered_turn = turn._person_steered_turn
    in_tool_group = turn.in_tool_group
    if not (_held_after_terminal and (_person_steered_turn or before_tool)):
        return None
    if not turn._held_for_steer:
        # No person's steer was pending for this text, so it answers no one: it is
        # kept as its notice here, where its run ends, in the model's order.
        _keep_text_after_quiet_end(turn)
        return None
    # The reply to the steer, not a late chunk: it leaves the turn-end count.
    _activity_after_terminal -= len(_held_after_terminal)
    turn._activity_after_terminal = _activity_after_terminal
    # It arrived before any tool group open now, so replaying it closes none.
    _open_tool_group = in_tool_group
    in_tool_group = False
    turn.in_tool_group = in_tool_group
    _held_events = list(_held_after_terminal)
    _held_after_terminal.clear()
    for _held_event in _held_events:
        await _on_text_chunk(turn, _held_event, released=True)
    in_tool_group = _open_tool_group
    turn.in_tool_group = in_tool_group
    return None


async def _drop_echo(turn: _ChatTurn) -> None:
    """Drop the held alternation placeholder: no chunk, no row, one log line.

    The turn is then judged as if the placeholder never came: one with no other
    text takes the usual empty-reply handling.
    """
    # The model did read the prompt and answer it, with the placeholder.
    await _report_consumed(turn, irreversible=True)
    logger.info("dropped the backend's alternation placeholder echoed on %s", turn.slot.key)


async def _settle_echo_hold(turn: _ChatTurn) -> None:
    """End the placeholder hold at a segment's end (a tool call, the turn's end).

    A held segment that is the whole placeholder is dropped; any other is replayed
    in order, so the transcript keeps the model's own words.
    """
    _echo_held = turn._echo_held
    if not _echo_held:
        return None
    _echo_replay = list(_echo_held)
    _echo_held.clear()
    if is_echo("".join(e.text or "" for e, _ in _echo_replay)):
        await _drop_echo(turn)
        return None
    for _echo_ev, _echo_rel in _echo_replay:
        await _on_text_chunk(turn, _echo_ev, released=_echo_rel, echo_checked=True)
    return None


#: ``meta["notice"]`` marker of the notice row that keeps text written after a quiet
#: end. Like the compaction cards' markers it is no gateway-notice token: the row's
#: ``content`` is the model's text, and the dashboard draws it as one line with that
#: text in a closed fold (``app-sdk/messageRenderers.tsx``) and badges no unread for
#: it (``hooks/unreadOnAttention.ts``).
TEXT_AFTER_QUIET_END_NOTICE = "text_after_quiet_end"

#: The backend's alternation placeholder, as the model repeats it after a quiet end
#: (see :func:`_on_text_chunk`): ``(No assistant response was recorded...)``, in its
#: long and short forms. No one wrote it, so it is taken out of the kept text; kept,
#: it would be one folded line per patrol wake that says nothing. It is matched only
#: where the run starts, where the model repeats it, and never past a newline, so
#: words the agent wrote that quote it, or follow a copy with no ``)``, are kept. The
#: one accepted loss: an answer that starts with its exact words, in brackets.
_ALTERNATION_PLACEHOLDER = re.compile(r"\A(?:\s*\(No assistant response was recorded[^)\n]*\))+")


def _keep_text_after_quiet_end(turn: _ChatTurn) -> None:
    """Save the text held after a quiet end as a notice row.

    Called where the held run ends: a person's steer becoming pending, the next
    tool call, the steer's echo, the turn's end. While the turn runs, text held
    for a person's steer is :func:`_release_held_text`'s, which never hands it
    here; once the waiting list empties unread, the run carries on unflagged
    and comes here whole where it ends. At the turn's end that steer was not
    read: it goes back on the queue and runs as its own turn, so the text held
    for it answers no one and is kept here too, before that turn's rows. The
    chunks are joined and go
    through the segment's redaction as ONE text, so a credential cut across two
    chunks is whole when the redactor reads it. The backend's placeholder is
    taken out first (``_ALTERNATION_PLACEHOLDER``): a run that is only that keeps
    no row, and the turn-end WARNING still counts it. The row is a ``notice``,
    never an assistant row: it is not the turn's reply, so the quiet end stays
    quiet (no Bot report, no mirror post, no reply text), and its marker badges no
    unread.
    """
    held = turn._held_after_terminal
    if not held:
        return
    text = _ALTERNATION_PLACEHOLDER.sub("", "".join(ev.text or "" for ev in held), count=1).strip()
    held.clear()
    if not text:
        return
    redacted, _records = _redact_segment_text(turn.slot, text)
    turn.slot.append(
        "notice", redacted, "msg msg-info", meta={"notice": TEXT_AFTER_QUIET_END_NOTICE}
    )


async def _on_thinking_chunk(turn: _ChatTurn, event) -> None:
    """A chunk of the model's thinking: its live redaction."""
    _thinkred = turn._thinkred
    _ttft_visible = turn._ttft_visible
    slot = turn.slot
    state = turn.state
    # Thinking content is not included in the main response text.
    # Broadcast as a separate WS event for frontend rendering.
    # Streamed through StreamRedactor so a credential split across
    # thinking chunks can't cross the wire unredacted;
    # the withheld tail is flushed by _flush_thinking_stream when the
    # thinking phase ends or the turn completes.
    wire = _thinkred.feed(event.text)
    if wire:
        _ttft_visible.mark(wire)
        state.broadcast_ws(
            "chat_thinking",
            {"slot": slot.key, "content": wire},
        )
    # Deliberately NOT a turn-emit: do not flip _turn_emitted here.
    # Thinking is ephemeral, broadcast-only (never persisted to
    # slot.messages and never an irreversible side effect), so a
    # thinking-only turn that then hits a transient backend 5xx is
    # still safe — and worth — retrying. The only cost of a retry is
    # a cosmetic re-stream of reasoning the user already saw; no
    # answer text is doubled and no tool re-runs. If thinking ever
    # starts being persisted/accumulated, this must become a
    # turn-emit (set _turn_emitted = True) to avoid a double-emit —
    # pinned by TestRunChatTransientRetry.test_transient_after_thinking_only_retries.
    # It IS model activity though: the backend demonstrably serves
    # this conversation, so it must break the poisoned-discard
    # streak (a mid-generation death is not the pre-stream
    # rejection signature).
    _turn_thought = True
    turn._turn_thought = _turn_thought


def _on_reply_end(turn: _ChatTurn) -> None:
    """The model message the open segment's text came from ended on it (``acp.reply_end``).

    The segment's row then carries ``meta.reply_end`` when it flushes
    (``segment_flush._segment_row_meta``). No open text, no mark: the segment it
    belonged to has already flushed, and the next one is not that message's.

    The segment is not cut here: the mark also comes with the turn's closing usage
    reading, when nothing follows, and a cut then would leave the turn's last
    reply out of its final text. The next text chunk cuts it instead
    (``_on_text_chunk``), once.
    """
    if turn.has_assistant_text:
        turn.slot.segment_reply_end = True
        _reply_end_cut_owed = True
        turn._reply_end_cut_owed = _reply_end_cut_owed
