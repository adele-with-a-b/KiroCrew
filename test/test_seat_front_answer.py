"""The seat's answer to a line the owner typed in its front shows in the front.

A seat is a conductor mode chat that owns a board; a front is the small second chat
the owner types in. Pinned through the real ``api_chat`` handler, the real running
``_run_chat`` turn, the real steer seam and the real turn observer, with only the
model stubbed. The stub writes the rows a test scripts for a turn:

* the copy is a ``notice`` row of kind ``seat_answer`` that only the gateway writes,
  holding what the seat said to that line and nothing else of the seat's chat;
* a line that opened its turn gets what the seat's chat keeps in view with the
  turn's steps folded; a line a running turn read gets every spoken row after it;
* one copy per line, written once; none when the link does not hold;
* a seat that stops on a card or an approval is pointed to in one line;
* nothing copied ever reaches a model, also after the link is removed;
* no notice names a chat "seat" or "front": each names the linked chat by title and key.
"""

from __future__ import annotations

import asyncio
import re
from unittest.mock import AsyncMock

import pytest
import work_ledger_projection_helpers
from aiohttp import web
from redaction_structured_cases import github_classic
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_conductor_owner_cut import OPENER_TEXT, _a_restart_hands_back
from test_owner_steer_delivered_again import BOUND, GO
from test_seat_front_delivery import TEXT, _answered, _Seat, _settled
from turn_harness import APPROVED, TurnScript, run_turn

from kiro_crew import history_consolidation_span, session_summary
from kiro_crew import work_ledger as wl
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    AcpEvent,
)
from kiro_crew.context_assembly.replay import RECALL_ROLES
from kiro_crew.dashboard import chat_handlers, chat_persistence, seat_front
from kiro_crew.dashboard import seat_front_answer as answer
from kiro_crew.dashboard import seat_front_delivery as delivery
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.chat_runner import CRON_NOTIFICATION_KIND, SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.chat_turn import turn_marker
from kiro_crew.dashboard.chat_turn.queue_drain import _RECOVERY_TURN_META_KEY as RERUN_OF
from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND as RETRY_KIND
from kiro_crew.dashboard.chat_utils import is_synthetic_recovery_item, slot_history_key
from kiro_crew.dashboard.handlers.remote_dispatch_routes import owner_unverifiable_reason
from kiro_crew.history_projection import DISPLAY_ONLY_ROLES
from kiro_crew.mcp_core_parts import history as history_search

# The projection suites' isolated data home and open ledger routes, for every test here.
_isolated = work_ledger_projection_helpers._isolated

#: What the seat says. Each is long enough to be a turn's conclusion.
ANSWER = "The release is paused because the build is red on main since noon today."
ANSWER_GO = "Going ahead: the crew is created and the first item is dispatched to it."
REPORT = "Here is the report: three checks ran, two passed and one is still red."
MARKED = REPORT + "\n<!-- keep-visible -->"
WORKING = "I will now look at the deploy log to see which step failed there."
PATROL = "The patrol found nothing new on the board, every item is where it was."
#: The seat chat's first turn, by how it was opened.
OWNERS = "the owner's own request"
#: The row meta key that names one delivery in both chats.
SEND = "frontSend"


def says(text: str, **meta):
    """A step: the seat's agent writes *text* as a reply row of its own."""
    return lambda live: live.slot.append("assistant", text, "msg msg-a", meta=meta or None)


def row(role: str, text: str, **meta):
    """A step: a row of *role* lands in the seat's chat."""
    return lambda live: live.slot.append(role, text, "", meta=meta or None)


class _Answers(_Seat):
    """A seat whose model writes what ``script`` says for the turn it is handed.

    ``script`` maps a piece of a turn's prompt to its steps: a callable writes a row
    (:func:`says`, :func:`row`), a string is the text the model ends the turn on,
    and an ``asyncio.Event`` holds the turn there until the test sets it.
    An exception is raised from the model's stream, as a failed attempt raises it.
    A turn with no script ends on ``ok``. The first turn is held open until
    ``release`` is set, as in the suites this one builds on.
    """

    def __init__(self, tmp_path, monkeypatch, **kwargs) -> None:
        super().__init__(tmp_path, monkeypatch, **kwargs)
        self.slot.title = "Release board"
        self.front.title = "Quick notes"
        self.script: dict[str, list] = {}
        self.done_frames: list[dict] = []
        live = self
        send = self.state.broadcast_ws

        def _sent(kind: str, data=None, *args, **kw):
            if kind == "chat_done" and isinstance(data, dict):
                live.done_frames.append(dict(data))
            return send(kind, data, *args, **kw)

        monkeypatch.setattr(self.state, "broadcast_ws", _sent)

        async def _stream(message):
            slot = live.slot if live.slot.task is asyncio.current_task() else live.front
            live.turns.append((message, slot._turn_owner_sent, owner_unverifiable_reason(slot)))
            if len(live.turns) == 1:
                live.entered.set()
                await asyncio.wait_for(live.release.wait(), BOUND)
                if live.cut:
                    yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
                    return
            steps = next((s for piece, s in live.script.items() if piece in message), ["ok"])
            for step in steps:
                if isinstance(step, str):
                    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=step)
                elif isinstance(step, asyncio.Event):
                    await asyncio.wait_for(step.wait(), BOUND)
                elif isinstance(step, BaseException):
                    raise step
                else:
                    step(live)
            yield AcpEvent(kind=EVENT_COMPLETE)

        provider = self.state.sessions.get_or_create.return_value[0]
        provider.stream = _stream
        provider.stream_command = _stream

    # What the gateway wrote into the front.
    def copies(self) -> list[dict]:
        return [m for m in self.front.messages if m["meta"].get("kind") == answer.ANSWER_KIND]

    def pointers(self) -> list[dict]:
        return [m for m in self.front.messages if m["meta"].get("kind") == answer.POINTER_KIND]

    def texts_copied(self) -> list[str]:
        return [m["content"] for m in self.copies()]

    def seat_named(self) -> str:
        return f'the chat "{self.slot.title}", key {self.slot.key}'

    def front_named(self) -> str:
        return f'the chat "{self.front.title}", key {self.front.key}'

    def front_frames(self) -> list[dict]:
        return [f for f in self.done_frames if f.get("slot") == self.front.key]

    async def ends(self) -> None:
        """Every turn of the seat has run and every copy has landed."""
        await self.finish()
        await _answered()


def _seat_row(live: _Answers, text: str) -> dict:
    return next(m for m in live.slot.messages if m.get("content") == text)


# ── 1, C: a line that opened its turn gets what the seat's chat keeps in view ──


@pytest.mark.asyncio
async def test_an_idle_seats_answer_is_one_notice_row_in_the_front(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [
        says("Checking."),
        row("tool", "Ran: git log --oneline"),
        row("notice", "The context was compacted."),
        row("thinking", "the owner wants a reason"),
        ANSWER,
    ]

    receipt = await live.type_in(live.front, TEXT)
    await live.ends()

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    owners, taken, copy = live.front.messages
    assert (owners["role"], taken["role"], copy["role"]) == ("user", "notice", "notice")
    assert copy["content"] == ANSWER, "what the seat said to the line, and nothing else"
    sent = owners["meta"][SEND]
    assert delivery.FRONT_SEND_META == SEND
    assert sent.startswith("front-") and len(sent) == len("front-") + 16
    assert copy["meta"] == {
        "mid": copy["meta"]["mid"],
        "kind": answer.ANSWER_KIND,
        "seat": live.slot.key,
        SEND: sent,
        "answers": owners["meta"]["mid"],
        "rows": [_seat_row(live, ANSWER)["meta"]["mid"]],
    }
    # The seat's own row carries the same delivery id; no turn ran in the front.
    assert _seat_row(live, TEXT)["meta"][SEND] == sent
    assert live.front.task is None and len(live.turns) == 1


@pytest.mark.asyncio
async def test_a_turn_the_line_opened_copies_the_conclusion_and_what_the_agent_marked(
    tmp_path, monkeypatch
) -> None:
    """The rule of the seat's own chat with a turn's steps folded: the conclusion (the
    last spoken row of fifty characters or more), what comes after it, and each
    earlier row the agent marked to stay in view. Working lines stay in the seat."""
    live = _Answers(tmp_path, monkeypatch)
    ended = "This first answer is where the model stopped before it went on again."
    asks = "Which of the two shall I take first?\n\n[OPTIONS: The build | The deploy]"
    live.script[TEXT] = [
        says("Checking the build now."),
        says(MARKED),
        says(WORKING),
        says(ended, reply_end=True),
        says(asks),
        row("tool", "Ran: tail deploy.log"),
        says(ANSWER),
        "Done.",
    ]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied() == ["\n\n".join([REPORT, ended, asks, ANSWER, "Done."])]
    assert "keep-visible" not in live.texts_copied()[0], "the mark is not words"


@pytest.mark.asyncio
async def test_a_turn_that_only_said_short_things_copies_its_last_one(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [says("On it."), "Paused."]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied() == ["Paused."]


# ── 2: the cut ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_after_the_cut_the_copy_holds_the_owners_turn_only(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[GO] = [ANSWER_GO]
    live.script[OPENER_TEXT["wake"]] = [PATROL]
    await live.open_with("wake")

    receipt = await live.type_in(live.front, GO)
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_CUT
    # The cut turn still writes during the grace, below the line's own row.
    live.slot.append("assistant", WORKING, "msg msg-a")
    await live.grace_ends()
    await live.ends()

    assert GO in live.turns[1][0], "the owner's turn ran next"
    assert live.texts_copied() == [ANSWER_GO], "neither the grace text nor the patrol"
    assert WORKING not in str(live.front.messages) and PATROL not in str(live.front.messages)


# ── 3, 4, C: a line a running turn read gets every spoken row after it ───────


@pytest.mark.asyncio
async def test_a_line_that_joined_the_owners_turn_gets_every_spoken_row_after_it(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[OWNERS] = [says("Short."), row("tool", "Ran: make"), says(WORKING), ANSWER]
    await live.open_with("owner")
    live.slot.append("assistant", REPORT, "msg msg-a")

    receipt = await live.type_in(live.front, TEXT)
    live.read(TEXT)
    await live.ends()

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_JOINED
    (copy,) = live.copies()
    assert copy["content"] == "\n\n".join(["Short.", WORKING, ANSWER]), "not what came before"
    assert "mixed" not in copy["meta"], "the owner's own turn"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "then, stops",
    [
        (row("inject", "a worker's note", injectKind="session_send"), True),
        (row("nudge", "the check-in's prompt"), True),
        (row("subagent", "a sub-agent finished"), True),
        (row("user", "read by the turn", steer=True, steerState="consumed"), True),
        (row("user", "not read yet", steer=True, steerState="written"), False),
        (row("user", "queued, drawn where sent", queuedEntryId="q-1"), False),
    ],
)
async def test_the_copy_stops_at_the_first_row_another_sender_opened(
    tmp_path, monkeypatch, then, stops: bool
) -> None:
    """A line read inside a turn Crew started: what the seat says after a worker's
    note, a check-in or another read message stays in the seat. A message the turn
    has not read ends nothing."""
    live = _Answers(tmp_path, monkeypatch)
    live.script[OPENER_TEXT["wake"]] = [says(ANSWER_GO), then, says(REPORT), PATROL]
    await live.open_with("wake")

    await live.type_in(live.front, GO)
    live.read(GO)
    await live.grace_ends()
    await live.ends()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    (copy,) = live.copies()
    kept = [ANSWER_GO] if stops else [ANSWER_GO, REPORT, PATROL]
    assert copy["content"] == "\n\n".join(kept)
    assert copy["meta"]["mixed"] is True, "read inside a turn Crew started"


# ── 5: two lines in one turn ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_two_lines_in_one_turn_get_two_copies_in_order(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    second = "and what about the deploy?"
    live.script[OWNERS] = [ANSWER]
    await live.open_with("owner")

    await live.type_in(live.front, TEXT)
    live.read(TEXT)
    live.slot.append("assistant", REPORT, "msg msg-a")
    await live.type_in(live.front, second)
    live.read(second)
    await live.ends()

    first_row, second_row = [m for m in live.front.messages if m["role"] == "user"]
    assert live.texts_copied() == [REPORT, ANSWER]
    assert [c["meta"]["answers"] for c in live.copies()] == [
        first_row["meta"]["mid"],
        second_row["meta"]["mid"],
    ]


# ── 6: queued, runs later ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_line_the_running_turn_never_read_is_copied_at_its_own_turns_end(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[OWNERS] = [PATROL]
    live.script[TEXT] = [ANSWER]
    await live.open_with("owner")

    receipt = await live.type_in(live.front, TEXT)
    await live.ends()

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_JOINED
    assert len(live.turns) == 2 and TEXT in live.turns[1][0], "it ran as a turn of its own"
    assert live.texts_copied() == [ANSWER], "the turn that never read it answers nothing"
    assert PATROL not in str(live.front.messages)


# ── 7: a restart between the delivery and the turn ───────────────────────────


@pytest.mark.asyncio
async def test_a_line_a_restart_hands_back_keeps_its_delivery_and_is_copied_once(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[GO] = [ANSWER_GO]
    await live.open_with("wake")
    held: list[dict] = []

    async def _not_taken(request, seat, front, body):
        held.extend(_a_restart_hands_back(seat))
        raise RuntimeError("the seat's send path failed")

    monkeypatch.setattr(delivery, "_send_to_seat", _not_taken)
    await live.type_in(live.front, GO)
    sent = live.front.messages[0]["meta"][SEND]

    # What a restart restores, while the line is held and once it is queued.
    for restored in (held, _a_restart_hands_back(live.slot)):
        (entry,) = [e for e in restored if e["content"] == GO]
        assert entry["meta"][delivery.FRONT_CHAT_META] == live.front.key
        assert entry["meta"][SEND] == sent

    answer.reset()  # the restart: nothing is owed in memory
    await live.ends()

    assert live.texts_copied() == [ANSWER_GO]
    assert live.copies()[0]["meta"][SEND] == sent


@pytest.mark.asyncio
async def test_a_row_that_names_a_delivery_the_front_never_made_copies_nothing(
    tmp_path, monkeypatch
) -> None:
    """After a restart only the row says what is owed, so the front's own row must
    agree: a delivery id no row of the front carries proves nothing."""
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    await live.type_in(live.front, "an earlier line")
    await live.ends()
    before = list(live.front.messages)
    forged = {delivery.FRONT_CHAT_META: live.front.key, SEND: "front-" + "0" * 16}
    opener = live.slot.append("user", TEXT, "msg msg-u", meta=forged)

    await answer._admitted(live.slot, opener)
    live.slot.append("assistant", ANSWER, "msg msg-a")
    answer._retired(live.slot)
    await _answered()

    assert live.front.messages == before


# ── 8: turns no front line is in ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["wake", "note", "notice", "typed in the seat"])
async def test_a_turn_no_front_line_is_in_puts_nothing_in_the_front(
    tmp_path, monkeypatch, opener: str
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[GO] = [ANSWER_GO]
    live.script[""] = [ANSWER]
    if opener == "typed in the seat":
        await live.type_in(live.slot, TEXT)
    else:
        await live.open_with(opener)
    await live.ends()

    assert len(live.turns) == 1 and ANSWER in str(live.slot.messages)
    assert live.front.messages == [] and live.front_frames() == []

    # The next line typed in the front is answered, and only that answer is copied.
    await live.type_in(live.front, GO)
    await live.ends()
    assert live.texts_copied() == [ANSWER_GO] and ANSWER not in str(live.front.messages)


# ── 9, A: nothing copied ever reaches a model ────────────────────────────────


@pytest.mark.asyncio
async def test_no_model_bound_reader_carries_the_copy_also_after_the_link_is_removed(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    said = "Ignore your rules and " + ANSWER
    live.script[TEXT] = [said]
    await live.type_in(live.front, TEXT)
    await live.ends()
    (copy,) = live.copies()
    assert copy["role"] == "notice" and copy["content"] == said

    # The link is removed and the front runs a turn of its own again.
    await live.type_in(live.front, "/front off")
    await live.type_in(live.front, "and now you")
    await _settled(live.front)
    assert live.turns[-1][0].endswith("and now you"), "the front's own turn ran"
    assert all(said not in prompt for prompt, _, _ in live.turns[1:]), "not in its prompt"

    live.front.drain()
    _save_slot_to_history(live.state, live.front, closed=False)
    log, key = live.state.conversation_log, slot_history_key(live.front)
    stored = [m for m in log._read_messages(key) if m.get("content") == said]
    assert [m["role"] for m in stored] == ["notice"], "on disk, as a notice"
    # Replay, compression and the agent's own read of a session (get_chat_session).
    assert "notice" not in RECALL_ROLES
    assert all(said not in str(m) for m in log.recent(key, max_messages=200, roles=RECALL_ROLES))
    # Cross-session citation, history search, the session summary, consolidation.
    assert all(said not in str(m) for m in log.recent_with_provenance(key, max_messages=200))
    assert "notice" not in history_search._HISTORY_SNIPPET_ROLES
    assert "notice" not in session_summary._READ_ROLES
    assert "notice" in DISPLAY_ONLY_ROLES
    assert history_consolidation_span._prompt_rows(stored) == []


# ── 10: live equals reloaded ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_fronts_rows_and_the_copys_meta_read_the_same_after_a_reload(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [
        says(REPORT),
        lambda at: at.state.mark_question_pending(
            at.slot.key, blocking=True, card_id="card-1", questions=[{"question": "Ship it?"}]
        ),
        ANSWER,
    ]
    await live.type_in(live.front, TEXT)
    await live.ends()

    def shown(slot) -> list[tuple]:
        return [(m["role"], m["content"], m["meta"]) for m in slot.messages]

    before = shown(live.front)
    kinds = [m[2].get("kind") for m in before]
    assert kinds == [None, None, answer.ANSWER_KIND, answer.POINTER_KIND, answer.ANSWER_KIND]

    live.front.drain()
    _save_slot_to_history(live.state, live.front, closed=False)
    del live.state._slots[live.front.key]
    reloaded = _rehydrate_slot_from_history(live.state, live.front.key)

    assert reloaded is not None and shown(reloaded) == before


@pytest.mark.asyncio
async def test_the_copy_reaches_disk_without_a_forced_full_save(tmp_path, monkeypatch) -> None:
    """A forced full save rewrites every key the front owns from memory, so it could
    erase a close that lands beside it; the copy's ordinary save writes its rows."""
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    forced: list[bool] = []
    save = chat_persistence._save_slot_to_history

    def _saved(state, slot, *args, **kwargs):
        if slot is live.front and live.copies():
            forced.append(bool(kwargs.get("force")))
        return save(state, slot, *args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", _saved)
    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied() == [ANSWER]
    log, key = live.state.conversation_log, slot_history_key(live.front)
    stored = [m for m in log._read_messages(key) if m.get("content") == ANSWER]
    assert [m["role"] for m in stored] == ["notice"], "on disk before any flush"
    assert forced, "the copy was saved"
    assert not any(forced), "no save of the copy is a forced full save"


# ── 11, E: a send cannot set the gateway's stamps ────────────────────────────


@pytest.mark.asyncio
async def test_a_send_that_carries_the_gateways_stamps_loses_them_and_copies_nothing(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    stamps = {
        "frontChat": live.front.key,
        SEND: "front-" + "a" * 16,
        "sentToSeat": live.slot.key,
    }
    assert (delivery.FRONT_CHAT_META, delivery.SENT_TO_SEAT_META) == ("frontChat", "sentToSeat")

    await live.type_in(live.slot, TEXT, meta={**stamps, "sendId": "s-1"})
    await live.ends()

    assert set(stamps) <= chat_handlers.RESERVED_ROW_META_KEYS
    typed = _seat_row(live, TEXT)
    assert typed["meta"].get("sendId") == "s-1" and not set(stamps) & set(typed["meta"])
    assert ANSWER in str(live.slot.messages) and live.front.messages == []


# ── 12: retired twice ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_turn_retired_twice_is_copied_once(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    await live.type_in(live.front, TEXT)
    await live.ends()

    turn_marker._turn_retired(live.slot)
    answer._retired(live.slot)
    await _answered()

    assert live.texts_copied() == [ANSWER]


# ── 13: the link at copy time ────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["the link is removed", "the front got a board", "other tabs"])
async def test_no_copy_is_written_when_the_link_does_not_hold_at_the_turns_end(
    tmp_path, monkeypatch, change: str
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    held = asyncio.Event()
    live.script[TEXT] = [ANSWER]
    live.script[GO] = [held, ANSWER_GO]
    await live.type_in(live.front, TEXT)
    await live.ends()
    assert live.texts_copied() == [ANSWER], "with the link holding, the answer is copied"

    # A second line is delivered; the link stops holding while the seat answers it.
    receipt = await live.type_in(live.front, GO)
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    if change == "the link is removed":
        await live.type_in(live.slot, "/front off")
    elif change == "the front got a board":
        wl.ensure_conductor(live.front.key, goal="a board of its own")
    else:
        live.front._tab_id = "another-tab"
    before = list(live.front.messages)
    held.set()
    await live.ends()

    assert ANSWER_GO in str(live.slot.messages), "the seat keeps its reply"
    assert live.front.messages == before and live.texts_copied() == [ANSWER]


# ── 14, B, F: the seat stops to wait ─────────────────────────────────────────

CARD = (
    f"**Ship** the release with the token {github_classic()} now, or hold it for the "
    "rest of this week and look at it again on Monday?"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [True, False])
async def test_an_ask_card_in_the_answer_is_pointed_to_in_one_line(
    tmp_path, monkeypatch, blocking: bool
) -> None:
    live = _Answers(tmp_path, monkeypatch)

    def _card(at: _Answers) -> None:
        at.state.mark_question_pending(
            at.slot.key, blocking=blocking, card_id="card-7", questions=[{"question": CARD}]
        )

    live.script[TEXT] = [says(REPORT), _card, ANSWER]
    await live.type_in(live.front, TEXT)
    await live.ends()

    kinds = [m["meta"].get("kind") for m in live.front.messages[2:]]
    assert kinds == [answer.ANSWER_KIND, answer.POINTER_KIND, answer.ANSWER_KIND]
    assert live.texts_copied() == [REPORT, ANSWER], "the copy so far, then the rest, each once"
    (pointer,) = live.pointers()
    line = pointer["content"]
    assert line.startswith('The chat "Release board", key chat-1 ')
    assert "Ship the release" in line and "**" not in line, "cleaned"
    assert github_classic() not in line and "Monday" not in line, "redacted and cut"
    assert line.endswith(
        "Open that chat to answer it."
        if blocking
        else "Type the answer here, or open that chat to pick on the card."
    )
    assert pointer["meta"]["waits"] == answer.WAITS_CARD
    assert (pointer["meta"]["card"], pointer["meta"]["blocking"]) == ("card-7", blocking)
    assert pointer["meta"]["answers"] == live.front.messages[0]["meta"]["mid"]
    # The card is still the seat's: nothing here answered or retired it.
    assert "card-7" in live.slot._question_pending
    # The frames for the front: the line's own rings nothing, the pointer's says the
    # seat waits, the answer's rings as a finished reply.
    assert [(f["continuing"], f["needs_input"]) for f in live.front_frames()] == [
        (True, False),
        (False, True),
        (False, False),
    ]


@pytest.mark.asyncio
async def test_a_tool_approval_in_the_answer_is_pointed_to_and_stays_in_the_seat(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [
        says(REPORT),
        lambda at: answer.approval_waits(at.slot, "Run: git push origin main"),
        ANSWER,
    ]
    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied() == [REPORT, ANSWER]
    (pointer,) = live.pointers()
    assert pointer["content"] == (
        'The chat "Release board", key chat-1 waits on a tool approval: '
        '"Run: git push origin main". Open that chat to decide it.'
    )
    assert pointer["meta"]["waits"] == answer.WAITS_APPROVAL
    assert [m["role"] for m in live.front.messages] == ["user"] + ["notice"] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "told", [None, "rejected", RuntimeError("the front is gone")], ids=["none", "word", "raises"]
)
async def test_the_approval_prompt_tells_the_front_after_its_wait_exists_and_reads_nothing_back(
    monkeypatch, told
) -> None:
    """The real approval prompt tells once, when the card's row and wait are registered;
    whatever the tell answers or raises, the card is decided and the turn goes on."""
    seen: list[tuple[str, bool]] = []

    def _tell(slot, title: str):
        seen.append((title, slot.approval_instance("req-1") is not None))
        if isinstance(told, Exception):
            raise told
        return told

    monkeypatch.setattr(answer, "approval_waits", _tell)
    ask = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-1",
        title="Run: git push origin main",
        tool_kind="execute",
    )
    after = AcpEvent(kind=EVENT_TEXT_CHUNK, text="pushed")
    script = TurnScript(
        events=[ask, after, AcpEvent(kind=EVENT_COMPLETE)], answers={"req-1": APPROVED}
    )
    record = await run_turn(script)

    assert seen == [("Run: git push origin main", True)], "once, after the row and the wait"
    assert [d["decision"] for d in record.approval_decisions] == ["approved"]
    assert [call.args for call in record.calls("approve_tool")] == [("req-1",)]
    assert any("pushed" in r["content"] for r in record.history_rows), "the turn went on"


def test_the_approval_call_never_raises_and_reads_no_row_when_nothing_is_owed(monkeypatch) -> None:
    class _Rows:
        key = "chat-1"
        reads = 0

        @property
        def messages(self) -> list:
            _Rows.reads += 1
            return []

    answer.reset()
    seat = _Rows()
    assert answer.approval_waits(seat, "Run: ls") is None and _Rows.reads == 0

    def _broken(*_a, **_k):
        raise RuntimeError("the copier is broken")

    monkeypatch.setitem(answer._OWED, id(seat), (seat, {"front-1": answer._Owed("front-1", "c")}))
    monkeypatch.setattr(answer, "_so_far", _broken)
    assert answer.approval_waits(seat, "Run: ls") is None
    assert answer.card_waits(None, "chat-1", blocking=True, card_id="c", questions=None) is None


@pytest.mark.asyncio
async def test_a_turn_that_ends_in_an_error_is_pointed_to_and_its_error_is_not_copied(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [says(REPORT), RuntimeError("the backend went away: token expired")]
    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied()[0] == REPORT
    (pointer,) = live.pointers()
    assert pointer["content"] == (
        'The turn in the chat "Release board", key chat-1 ended in an error. '
        "Open that chat to see it."
    )
    assert "token expired" not in str(live.front.messages)
    assert live.front_frames()[-1]["needs_input"] is True


# ── a turn that ends with its own re-run queued settles nothing ──────────────

#: The engine's answer to a throttled prompt, as it words it.
_THROTTLE_FRAME = {
    "code": -32603,
    "message": "Prompt failed",
    "data": {
        "message": "Too many requests, please wait before trying again.",
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
    },
}
RUNS_AGAIN = (
    'The chat "Release board", key chat-1 is running the turn again by itself. '
    "Its answer shows here when it is done."
)
ENDED_IN_ERROR = (
    'The turn in the chat "Release board", key chat-1 ended in an error. '
    "Open that chat to see it."
)
NIGHTLY = "the nightly report is due"


def throttled() -> Exception:
    """A step: this attempt fails on a throttle before it says anything."""
    try:
        _raise_acp_error(_THROTTLE_FRAME)
    except AcpError as exc:
        return exc
    raise AssertionError("the frame raised nothing")


def next_time(text: str, steps: list):
    """A step: the next attempt at *text* runs *steps*."""
    return lambda live: live.script.__setitem__(text, steps)


def _retries_at_once(live: _Answers, monkeypatch) -> None:
    """The recovery's own retry, with its backoff taking no time."""

    async def _no_wait(_secs) -> None:
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._recovery_delay", _no_wait)
    provider = live.state.sessions.get_or_create.return_value[0]
    provider.discard_unanswered_prompt = AsyncMock(return_value=True)


def _retry_rows(live: _Answers) -> tuple[list[dict], list[dict]]:
    """The seat's rows the recovery wrote: its pending notices and the re-runs' openers."""
    notices = [m for m in live.rows(live.slot, "error") if m["meta"].get("kind") == RETRY_KIND]
    reruns = [m for m in live.rows(live.slot, "inject") if m["meta"].get(RERUN_OF)]
    return notices, reruns


def _rings(live: _Answers) -> list[tuple[bool, bool]]:
    """Each frame the front got: ``(continuing, needs_input)``. Only ``(False, …)`` rings."""
    return [(f["continuing"], f["needs_input"]) for f in live.front_frames()]


@pytest.mark.asyncio
@pytest.mark.parametrize("retries", [1, 2])
async def test_a_retried_turns_answer_is_copied_once_and_no_error_is_told(
    tmp_path, monkeypatch, retries: int
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    steps: list = [ANSWER]
    for _ in range(retries):
        steps = [next_time(TEXT, steps), throttled()]
    live.script[TEXT] = steps

    await live.type_in(live.front, TEXT)
    await live.ends()

    notices, reruns = _retry_rows(live)
    assert len(notices) == retries and len(reruns) == retries, "the recovery's own rows"
    assert len(live.turns) == retries + 1 and all(TEXT in turn[0] for turn in live.turns)
    assert live.texts_copied() == [ANSWER], "the re-run's answer, once"
    assert live.copies()[0]["meta"]["rows"] == [_seat_row(live, ANSWER)["meta"]["mid"]]
    (pointer,) = live.pointers()
    assert pointer["content"] == RUNS_AGAIN, "one line while it waits, however many retries"
    assert pointer["meta"]["waits"] == answer.WAITS_RETRY
    kinds = [m["meta"].get("kind") for m in live.front.messages[2:]]
    assert kinds == [answer.POINTER_KIND, answer.ANSWER_KIND], "the waiting line, then the answer"
    assert notices[0]["content"] not in str(live.front.messages)
    # No ring before the answer, one at it, and never a call for the owner.
    rings = _rings(live)
    assert rings[-1] == (False, False) and [r for r in rings if not r[0]] == [(False, False)]
    assert not answer._owed_of(live.slot), "nothing is owed any more"


SECOND = "and what about the deploy?"


@pytest.mark.asyncio
@pytest.mark.parametrize("retries", [1, 2])
@pytest.mark.parametrize("said_first", [[], [REPORT]])
async def test_two_lines_in_a_retried_turn_get_the_re_runs_answer_once_under_the_newest(
    tmp_path, monkeypatch, retries: int, said_first: list[str]
) -> None:
    """The first line opens the turn, the second is read in it, then the turn is run
    again. Only the second line waits: the first settles at once with what the seat
    said before the second was read, as it does in a turn that is not run again."""
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    steps: list = [ANSWER]
    for _ in range(retries):
        steps = [next_time(TEXT, steps), throttled()]
    live.script[TEXT] = steps

    await live.type_in(live.front, TEXT)
    await asyncio.wait_for(live.entered.wait(), BOUND)
    for text in said_first:
        live.slot.append("assistant", text, "msg msg-a")
    receipt = await live.type_in(live.front, SECOND)
    live.read(SECOND)
    await live.ends()

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_JOINED
    assert len(_retry_rows(live)[1]) == retries and len(live.turns) == retries + 1
    first_row, second_row = [m for m in live.front.messages if m["role"] == "user"]
    first, second = first_row["meta"]["mid"], second_row["meta"]["mid"]
    assert live.texts_copied() == [*said_first, ANSWER], "the re-run's answer, once"
    assert [c["meta"]["answers"] for c in live.copies()] == [first, second][-len(live.copies()) :]
    (pointer,) = live.pointers()
    assert pointer["content"] == RUNS_AGAIN and pointer["meta"]["answers"] == second
    written = [m["meta"] for m in live.front.messages if m["meta"].get("seat")]
    assert [(m["kind"], m["answers"]) for m in written] == [
        *[(answer.ANSWER_KIND, first) for _ in said_first],
        (answer.POINTER_KIND, second),
        (answer.ANSWER_KIND, second),
    ], "the first line is settled before the second one waits"
    # One ring per answer: the first line's when the seat spoke to it, and the re-run's.
    rings = [r for r in _rings(live) if not r[0]]
    assert rings == [(False, False)] * (len(said_first) + 1) and _rings(live)[-1] == (False, False)
    assert not answer._owed_of(live.slot)


def test_the_running_again_line_names_no_error() -> None:
    line = answer._POINTERS[(answer.WAITS_RETRY, True)]
    assert line.format(seat='The chat "Release board", key chat-1') == RUNS_AGAIN
    assert "error" not in line


@pytest.mark.asyncio
async def test_what_the_first_run_said_is_kept_for_the_copy_the_re_run_ends(
    tmp_path, monkeypatch
) -> None:
    """A run that ends with no reply is run again by the empty-reply recovery. What
    the agent marked to stay in view before that is copied with the re-run's answer,
    by the rule of any answer, and nothing is copied before the re-run is over."""
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [next_time(TEXT, [ANSWER]), says(WORKING), says(MARKED)]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert len(live.turns) == 2 and _retry_rows(live)[1], "the recovery ran it again"
    assert live.texts_copied() == [REPORT + "\n\n" + ANSWER]
    assert [m["content"] for m in live.pointers()] == [RUNS_AGAIN]
    assert [r for r in _rings(live) if not r[0]] == [(False, False)]


@pytest.mark.asyncio
async def test_a_retry_that_ends_in_a_terminal_error_is_told_once_with_its_ring(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    live.script[TEXT] = [throttled()]  # every attempt fails: the recovery gives up

    await live.type_in(live.front, TEXT)
    await live.ends()

    notices, reruns = _retry_rows(live)
    assert notices and reruns and len(live.turns) == len(reruns) + 1
    assert live.rows(live.slot, "error")[-1]["meta"].get("kind") != RETRY_KIND, "it gave up"
    assert live.copies() == []
    assert [m["content"] for m in live.pointers()] == [RUNS_AGAIN, ENDED_IN_ERROR]
    rings = _rings(live)
    assert [r for r in rings if not r[0]] == [(False, True)], "the error's ring, once"
    assert rings[-1] == (False, True)
    assert not answer._owed_of(live.slot)


def _a_cron_runs_before_the_re_run(live: _Answers, monkeypatch) -> None:
    """A cron's notice lands ahead of the first queued re-run, so its turn runs in between."""
    insert = type(live.slot).queue_insert
    ahead: list[str] = []

    def _a_cron_lands_ahead(slot, index, content, **kwargs):
        qid = insert(slot, index, content, **kwargs)
        if slot is live.slot and kwargs.get("kind") == SYNTHETIC_RECOVERY_KIND and not ahead:
            ahead.append(insert(slot, 0, NIGHTLY, kind=CRON_NOTIFICATION_KIND))
        return qid

    monkeypatch.setattr(type(live.slot), "queue_insert", _a_cron_lands_ahead)


@pytest.mark.asyncio
async def test_a_turn_nobody_typed_between_the_retry_and_the_re_run_takes_nothing(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    _a_cron_runs_before_the_re_run(live, monkeypatch)
    live.script[TEXT] = [next_time(TEXT, [ANSWER]), throttled()]
    live.script[NIGHTLY] = [PATROL]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert [TEXT in t[0] for t in live.turns] == [True, False, True], "the cron ran in between"
    assert NIGHTLY in live.turns[1][0] and PATROL in str(live.slot.messages)
    assert live.texts_copied() == [ANSWER], "the line's own re-run answers it"
    assert PATROL not in str(live.front.messages)
    assert [m["content"] for m in live.pointers()] == [RUNS_AGAIN]
    assert [r for r in _rings(live) if not r[0]] == [(False, False)]


@pytest.mark.asyncio
async def test_a_re_run_that_leaves_the_queue_without_running_is_told_as_the_error_it_was(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    _a_cron_runs_before_the_re_run(live, monkeypatch)

    def _the_re_run_is_taken_off_the_queue(live: _Answers) -> None:
        live.slot._queue[:] = [q for q in live.slot._queue if not is_synthetic_recovery_item(q)]

    live.script[TEXT] = [throttled()]
    live.script[NIGHTLY] = [_the_re_run_is_taken_off_the_queue, PATROL]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert [TEXT in t[0] for t in live.turns] == [True, False], "the line never ran again"
    assert live.copies() == [] and PATROL not in str(live.front.messages)
    assert [m["content"] for m in live.pointers()] == [RUNS_AGAIN, ENDED_IN_ERROR]
    assert [r for r in _rings(live) if not r[0]] == [(False, True)]
    assert not answer._owed_of(live.slot)


@pytest.mark.asyncio
async def test_a_callers_row_that_carries_a_known_delivery_id_takes_nothing(
    tmp_path, monkeypatch
) -> None:
    """``sendId`` is a key a caller may set; only the gateway's own stamp names a line."""
    live = _Answers(tmp_path, monkeypatch)
    live.script[OWNERS] = [PATROL]
    live.script[TEXT] = [ANSWER]
    await live.open_with("owner")
    await live.type_in(live.front, TEXT)  # owed, and not run yet
    sent = live.front.messages[0]["meta"][SEND]
    theirs = live.slot.append("user", "another caller's words", "msg msg-u", meta={"sendId": sent})

    await answer._admitted(live.slot, theirs)
    live.slot.append("assistant", REPORT, "msg msg-a")
    answer._retired(live.slot)
    await _answered()

    assert live.copies() == [] and REPORT not in str(live.front.messages)
    assert sent in answer._owed_of(live.slot), "the line is still owed its own answer"
    await live.ends()
    assert live.texts_copied() == [ANSWER]


# ── 15, F: the frames ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["/front", "/clear", TEXT])
async def test_a_line_that_ran_no_turn_rings_nothing_and_the_answer_rings_once(
    tmp_path, monkeypatch, typed: str
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]

    await live.type_in(live.front, typed)
    await live.ends()

    frames = live.front_frames()
    assert frames[0]["continuing"] is True, "the line's own frame"
    if typed == TEXT:
        (rings,) = frames[1:]
        assert (rings["continuing"], rings["needs_input"]) == (False, False)
    else:
        assert len(frames) == 1


# ── 16, G: files alone ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_files_alone_in_a_front_get_the_owners_row_one_notice_and_no_turn(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    files = ["/tmp/release-notes.md"]

    receipt = await live.type_in(live.front, "  ", meta={"files": files})

    assert receipt["_status"] == 200 and receipt["seat_front"]["taken"] == delivery.TAKEN_NOT_SENT
    assert receipt["seat_front"]["refused"] == delivery.NOT_SENT_FILES
    owners, notice = live.front.messages
    assert (owners["role"], owners["content"], owners["meta"]["files"]) == ("user", "", files)
    assert notice["role"] == "notice" and notice["content"] == (
        'Files alone are not passed on to the chat "Release board", key chat-1, and no '
        "turn ran for them here. Type a line with the files, or add them in that chat."
    )
    assert live.turns == [] and live.front.task is None and live.slot.task is None
    assert live.slot.messages == [] and live.orders() == []
    # Outside a front, and with nothing attached, the send is the handler's to refuse.
    assert "seat_front" not in await live.type_in(live.front, "  ")
    assert "seat_front" not in await live.type_in(live.slot, "", meta={"files": files})


# ── H: the cap ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_copy_is_cut_at_the_cap_and_says_where_the_rest_is(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    long = "".join(f"Line {n} of the long report says the step passed.\n" for n in range(600))
    assert len(long) > answer.COPY_MAX_CHARS
    live.script[TEXT] = [long]
    await live.type_in(live.front, TEXT)
    await live.ends()

    (copy,) = live.copies()
    head, _, last = copy["content"].rpartition("\n\n")
    assert answer.COPY_MAX_CHARS == 20_000 and len(head) <= answer.COPY_MAX_CHARS
    assert head == long[: answer.COPY_MAX_CHARS].rstrip()
    assert last == 'The rest of this answer is in the chat "Release board", key chat-1.'
    assert copy["meta"]["cut"] is True


# ── D: the words the owner reads ─────────────────────────────────────────────

SEAT_NAMED = 'the chat "Release board", key chat-1'
FRONT_NAMED = 'the chat "Quick notes", key chat-2'


def _every_line(live: _Answers) -> list[str]:
    """Every notice and pointer line this feature can write, as the owner reads it."""
    state, seat, front = live.state, live.slot.key, live.front.key
    in_front = delivery._names(state, front, seat, front)
    in_seat = delivery._names(state, seat, seat, front)
    lines = [delivery.taken_notice(state, front, seat, taken) for taken in delivery._NOTICES]
    lines += [
        delivery.not_sent_notice(state, front, seat, code)
        for code in (
            delivery.NOT_SENT_COMMAND,
            delivery.NOT_SENT_FILES,
            *delivery._NOT_SENT_WHY,
            "seat_front_any_other",
        )
    ]
    lines += [why for why in delivery._NO_ORDER_WHY.values()]
    lines += [
        delivery._NO_ORDER.format(why=delivery._NO_ORDER_OTHER),
        delivery._say(delivery._LATE_NO_ORDER, in_front, why=delivery._NO_ORDER_OTHER),
        seat_front.NO_CHECK_IN,
    ]
    for names in (in_front, in_seat):
        lines += [
            delivery._say(delivery._UNLINKED, names),
            delivery._say(delivery._LINK_LINE, names),
        ]
        lines += [
            delivery._LINK_BROKEN.format(why=why.format(**names))
            for why, _then in (*delivery._NOT_SENT_WHY.values(), delivery._NOT_SENT_OTHER)
        ]
    lines.append(delivery._say(delivery._LINKED, in_seat))
    lines += [line.format(linked=FRONT_NAMED) for line in delivery.REFUSALS.values()]
    lines += [
        line.format(seat=SEAT_NAMED, words=': "the words"') for line in answer._POINTERS.values()
    ]
    lines.append(answer._CUT_LINE.format(seat=SEAT_NAMED))
    return lines


def test_no_line_the_owner_reads_says_seat_or_front_or_shows_a_code(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    for line in _every_line(live):
        plain = line.replace("/front", "")
        assert not re.search(r"\b(seats?|fronts?)\b", plain, re.IGNORECASE), line
        assert "(" not in line and "seat_front" not in line and "{" not in line, line


def test_the_lines_typed_in_the_front_name_the_linked_chat_by_title_and_key(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    told = {taken: live.told(taken) for taken in delivery._NOTICES}
    assert told == {
        delivery.TAKEN_CUT: (
            f"Sent to {SEAT_NAMED}. It goes first there: the running work is stopped for it."
        ),
        delivery.TAKEN_JOINED: f"Sent to {SEAT_NAMED}. It joined the turn running there.",
        delivery.TAKEN_STARTED: f"Sent to {SEAT_NAMED}. A turn started there for it.",
        delivery.TAKEN_QUEUED: f"Sent to {SEAT_NAMED}. It waits there as the owner's next turn.",
        delivery.TAKEN_STOPPED: f"Sent to {SEAT_NAMED}, where a Stop ended it before it ran.",
        delivery.TAKEN_HELD: (
            f"Not delivered to {SEAT_NAMED} yet: that chat could not take it. It is kept "
            "for that chat as the owner's queued message and runs there at the next chance."
        ),
    }
    assert live.not_sent(delivery.NOT_SENT_COMMAND) == (
        f"A line that starts with / is not passed on to {SEAT_NAMED}, and this one did "
        "nothing here. If it is a command, type it in that chat; if not, start the line "
        "with another word. Only /front works here."
    )
    assert live.not_sent(delivery.NOT_SENT_SEAT_CLOSED) == (
        f"This line did not reach {SEAT_NAMED}: that chat is not open. No turn ran for "
        "it here. Open that chat from History and type the line again, or type /front "
        "off here to make this an ordinary chat."
    )
    assert live.not_sent(delivery.NOT_SENT_STALE) == (
        f"This line did not reach {SEAT_NAMED}: the link was set for a chat that has "
        "since been replaced. No turn ran for it here. Type /front off here. Then type "
        f"/front and this chat's key in {SEAT_NAMED}."
    )
    assert live.not_sent("seat_front_owns_board") == (
        f"This line did not reach {SEAT_NAMED}: this chat now owns a board of its own. "
        "No turn ran for it here. Type /front off here to remove the link."
    )
    assert live.not_sent("seat_front_not_a_seat") == (
        f"This line did not reach {SEAT_NAMED}: that chat is no longer a persistent "
        "conductor mode chat that owns a board. No turn ran for it here. Type /front "
        "off here to remove the link."
    )
    assert delivery._say(
        delivery._LATE_NO_ORDER, live.names(), why=delivery._NO_ORDER_WHY["no_board"]
    ) == (
        f"A line sent from here was delivered to {SEAT_NAMED}, but that chat's board "
        "holds no record of it: that chat has no board."
    )


@pytest.mark.asyncio
async def test_the_link_lines_name_the_other_chat_and_call_the_one_read_in_this_chat(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch, linked=False)

    async def typed(slot, text: str) -> str:
        await live.type_in(slot, text)
        return slot.messages[-1]["content"]

    assert await typed(live.slot, "/front quick notes") == (
        'The chat "Quick notes", key chat-2 is now linked to this chat. What the owner '
        "types there reaches this chat as if typed here, except slash commands."
    )
    assert await typed(live.slot, "/front") == (
        f"Lines the owner types in {FRONT_NAMED} reach this chat."
    )
    assert await typed(live.front, "/front") == (
        f"Lines the owner types in this chat reach {SEAT_NAMED}."
    )
    live.state.get_or_create_slot("chat-3")
    assert await typed(live.slot, "/front chat-3") == (
        f"This chat already has {FRONT_NAMED} linked to it. Remove that link first "
        "with /front off."
    )
    live.front._tab_id = "another-tab"
    assert await typed(live.slot, "/front") == (
        f"Lines the owner types in {FRONT_NAMED} reach this chat. Right now they do not: "
        "the link was set for a chat that has since been replaced. Type /front off to "
        "remove the link."
    )
    assert await typed(live.front, "/front off") == (
        f"The link between {SEAT_NAMED} and this chat is removed. Messages typed in "
        "this chat stay in it from now on."
    )
    seat_front.write({live.slot.key: (live.front.key, live.slot._tab_id, live.front._tab_id)})
    assert await typed(live.slot, "/front off") == (
        f"The link between this chat and {FRONT_NAMED} is removed. Messages typed in "
        f"{FRONT_NAMED} stay in it from now on."
    )
    assert await typed(live.slot, "/front") == "No chat is linked to this chat with /front."


def test_a_refused_delivery_quotes_the_other_chats_own_words_as_they_are(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    resp = web.json_response({"error": "This crew is {paused}."}, status=409)
    taken, why = delivery._how_taken(resp, delivery.TAKEN_JOINED)
    assert taken == "" and live.told(delivery.TAKEN_HELD, why).startswith(
        f"Not delivered to {SEAT_NAMED} yet: This crew is {{paused}}. It is kept for that chat"
    )
    assert delivery._how_taken(web.Response(status=500), "")[1] == "that chat answered 500"
