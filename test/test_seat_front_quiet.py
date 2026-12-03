"""The seat stays quiet for a turn whose answer went to its front.

A seat is a conductor mode chat that owns a board; a front is the small second chat
the owner types in. When the gateway wrote a seat turn's answer, or the error line
that rings, into the front, the seat's own turn-end ``chat_done`` names the front in
``answered_in_front``, so the page rings once, in the front. Pinned through the real
``api_chat`` handler, the real running ``_run_chat`` turn, the real copier and the
real end of the queue cycle, with only the model stubbed:

* the field is on the seat's frame exactly when the front was rung for that turn;
* never otherwise, and a chat with no link gets the frame it always got;
* nothing else on the seat's frame moves;
* the frame waits for the copy, so the front rings first;
* a fault in the read costs the field only.
"""

from __future__ import annotations

import asyncio

import pytest
import work_ledger_projection_helpers
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_conductor_owner_cut import OPENER_TEXT
from test_owner_steer_delivered_again import BOUND, GO
from test_seat_front_answer import (
    ANSWER,
    ANSWER_GO,
    PATROL,
    REPORT,
    _Answers,
    _retries_at_once,
    next_time,
    says,
    throttled,
)
from test_seat_front_delivery import TEXT

from kiro_crew import conductor_wake
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import run_clock
from kiro_crew.dashboard import seat_front_answer as answer
from kiro_crew.dashboard import seat_front_delivery as delivery
from kiro_crew.testing.clock import ManualClock

# The projection suites' isolated data home and open ledger routes, for every test here.
_isolated = work_ledger_projection_helpers._isolated

FIELD = "answered_in_front"
#: A line the owner types in the seat's own chat.
IN_SEAT = "Show me the board as it stands."
#: What a seat's turn-end frame holds when no front is in it.
PLAIN = {"slot", "turn", "turn_gen", "continuing", "needs_input", "run_seconds"}


@pytest.fixture(autouse=True)
def _one_clock(_floor_monkeypatch) -> ManualClock:
    """The run clock, frozen: every run here lasts 0 s."""
    frozen = ManualClock(monotonic_start=1000.0)
    frozen.install(_floor_monkeypatch, run_clock)
    return frozen


def _seat_frames(live: _Answers) -> list[dict]:
    return [f for f in live.done_frames if f.get("slot") == live.slot.key]


def _front_rang(live: _Answers) -> int:
    """How many frames the front got that ring: those that do not say ``continuing``."""
    return len([f for f in live.front_frames() if f["continuing"] is False])


def _as_before(live: _Answers, frame: dict) -> None:
    """*frame* is the plain turn-end frame of the seat's last turn: what the parent builds."""
    assert set(frame) == PLAIN
    assert frame["slot"] == live.slot.key and frame["turn"] == live.slot._turn_generation
    assert (frame["continuing"], frame["needs_input"], frame["run_seconds"]) == (False, False, 0)


# ── 1: the field is on the seat's frame when the front rang for that turn ────


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["an answer", "an error"])
async def test_the_seats_frame_names_the_front_its_turn_rang(tmp_path, monkeypatch, ends) -> None:
    live = _Answers(tmp_path, monkeypatch)
    if ends == "an answer":
        live.script[TEXT] = [ANSWER]
    else:
        live.script[TEXT] = [says(REPORT), RuntimeError("the backend went away")]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert _front_rang(live) == 1, "the front rang once"
    if ends == "an error":
        assert [p["meta"]["waits"] for p in live.pointers()] == [answer.WAITS_ERROR]
    (frame,) = _seat_frames(live)
    assert frame[FIELD] == live.front.key
    assert frame["turn"] == live.slot._turn_generation, "the frame of the turn that rang it"


# ── 2: never otherwise ───────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["wake", "note", "notice"])
async def test_a_turn_nobody_typed_names_no_front(tmp_path, monkeypatch, opener: str) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    await live.open_with(opener)
    await live.ends()

    (patrol,) = _seat_frames(live)
    assert FIELD not in patrol and live.front.messages == []
    _as_before(live, patrol)

    # The next line typed in the front is answered there, and its turn's frame says so.
    await live.type_in(live.front, TEXT)
    await live.ends()
    assert _seat_frames(live)[-1][FIELD] == live.front.key


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["after it ended", "queued behind it"])
async def test_the_turn_after_an_answered_one_names_no_front(
    tmp_path, monkeypatch, when: str
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    live.script[IN_SEAT] = [REPORT]
    await live.type_in(live.front, TEXT)
    if when == "after it ended":
        await live.ends()
        assert _seat_frames(live)[-1][FIELD] == live.front.key, "the answered turn's frame"
        await live.type_in(live.slot, IN_SEAT)
    else:
        # Queued behind the answered turn: the queue cycle runs it next, and only its
        # frame goes out.
        await live.type_in(live.slot, IN_SEAT, steer=False)
    await live.ends()

    assert live.texts_copied() == [ANSWER] and _front_rang(live) == 1
    after = _seat_frames(live)[-1]
    assert FIELD not in after, "the seat's own line rings in the seat"
    _as_before(live, after)
    assert len(live.turns) == 2

    # The next line typed in the front is answered there, and its turn's frame says so.
    live.script[GO] = [ANSWER_GO]
    await live.type_in(live.front, GO)
    await live.ends()
    assert _seat_frames(live)[-1][FIELD] == live.front.key


@pytest.mark.asyncio
async def test_a_turn_that_ends_with_its_re_run_queued_names_no_front_its_last_run_does(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    _retries_at_once(live, monkeypatch)
    live.script[TEXT] = [next_time(TEXT, [ANSWER]), throttled()]

    await live.type_in(live.front, TEXT)
    await live.ends()

    assert len(live.turns) == 2 and live.texts_copied() == [ANSWER]
    assert [p["meta"]["waits"] for p in live.pointers()] == [answer.WAITS_RETRY]
    assert _front_rang(live) == 1, "the retry line rings nothing, the answer rings once"
    frames = _seat_frames(live)
    named = [f for f in frames if FIELD in f]
    assert named == [frames[-1]], "only the frame of the run that settled the line"
    assert named[0][FIELD] == live.front.key
    assert named[0]["turn"] == live.slot._turn_generation, "the re-run's own turn"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["the link is removed", "the front got a board", "the front's tab changed"]
)
async def test_a_turn_whose_copy_could_not_be_written_names_no_front(
    tmp_path, monkeypatch, change: str
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    held = asyncio.Event()
    live.script[TEXT] = [ANSWER]
    live.script[GO] = [held, ANSWER_GO]
    await live.type_in(live.front, TEXT)
    await live.ends()
    assert _seat_frames(live)[-1][FIELD] == live.front.key, "with the link holding"

    # A second line is delivered; the link stops holding while the seat answers it.
    receipt = await live.type_in(live.front, GO)
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    if change == "the link is removed":
        await live.type_in(live.slot, "/front off")
    elif change == "the front got a board":
        wl.ensure_conductor(live.front.key, goal="a board of its own")
    else:
        live.front._tab_id = "another-tab"
    held.set()
    await live.ends()

    assert live.texts_copied() == [ANSWER] and _front_rang(live) == 1, "nothing written"
    unwritten = _seat_frames(live)[-1]
    assert FIELD not in unwritten
    _as_before(live, unwritten)


@pytest.mark.asyncio
async def test_a_front_running_a_turn_of_its_own_gets_the_copy_and_the_seat_names_no_front(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)

    def _front_busy(at: _Answers) -> None:
        # A turn of the front's own holds it when the copy lands: an agent's send, an
        # app or a cron run reaching the front. The owner's typing never does.
        at.monkeypatch.setattr(at.front, "_turn_admission_reserved", True)

    live.script[TEXT] = [_front_busy, ANSWER]
    await live.type_in(live.front, TEXT)
    await live.ends()

    assert live.texts_copied() == [ANSWER], "the copy is written"
    assert _front_rang(live) == 0, "the front rings at its own turn's end, not now"
    (frame,) = _seat_frames(live)
    assert FIELD not in frame, "the seat rings for this turn as before"
    _as_before(live, frame)


@pytest.mark.asyncio
async def test_a_chat_with_no_link_gets_the_frame_it_always_got(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch, linked=False)
    live.script[IN_SEAT] = [ANSWER]

    await live.type_in(live.slot, IN_SEAT)
    await live.ends()

    (frame,) = _seat_frames(live)
    _as_before(live, frame)
    assert live.front.messages == []


# ── 3: a line read inside a turn Crew started ────────────────────────────────


@pytest.mark.asyncio
async def test_a_line_read_inside_a_crew_started_turn_names_the_front(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[OPENER_TEXT["wake"]] = [says(ANSWER_GO), PATROL]
    await live.open_with("wake")

    await live.type_in(live.front, GO)
    live.read(GO)
    await live.grace_ends()
    await live.ends()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    (copy,) = live.copies()
    assert copy["meta"]["mixed"] is True, "read inside a turn Crew started"
    assert len(live.turns) == 1 and _front_rang(live) == 1
    (frame,) = _seat_frames(live)
    assert frame[FIELD] == live.front.key


# ── 4, 5: nothing else on the frame moves, and the frame waits for the copy ──


@pytest.mark.asyncio
async def test_nothing_else_on_the_seats_frame_moves(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    loop = asyncio.get_running_loop()
    woken: list[str] = []
    asked = asyncio.Event()

    def _wake(slot_key: str) -> None:
        woken.append(slot_key)
        loop.call_soon_threadsafe(asked.set)

    monkeypatch.setattr(conductor_wake, "wake_for_idle_worker", _wake)

    await live.type_in(live.front, TEXT)
    await live.ends()

    (frame,) = _seat_frames(live)
    assert frame.pop(FIELD) == live.front.key
    _as_before(live, frame)
    # The idle wake reads the same frame: armed for the seat as for any turn end.
    await asyncio.wait_for(asked.wait(), BOUND)
    assert woken == [live.slot.key]


@pytest.mark.asyncio
async def test_the_seats_frame_waits_for_the_copy_and_goes_out_after_the_fronts_ring(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    await live.type_in(live.front, TEXT)

    # The copy's link check is held until the seat's turn end reads its frame.
    asks = asyncio.Event()
    check, read = delivery._link_state, answer.name_front

    async def _held_check(state, front_key: str):
        await asyncio.wait_for(asks.wait(), BOUND)
        return await check(state, front_key)

    async def _reads(seat, frame: dict) -> None:
        asks.set()
        await read(seat, frame)

    monkeypatch.setattr(delivery, "_link_state", _held_check)
    monkeypatch.setattr(answer, "name_front", _reads)
    in_front_at_seat_frame: list[bool] = []
    sent = live.state.broadcast_ws

    def _sent(kind: str, data=None, *args, **kw):
        if kind == "chat_done" and isinstance(data, dict) and data.get("slot") == live.slot.key:
            in_front_at_seat_frame.append(live.texts_copied() == [ANSWER])
        return sent(kind, data, *args, **kw)

    monkeypatch.setattr(live.state, "broadcast_ws", _sent)
    await live.ends()

    assert in_front_at_seat_frame == [True], "the copy is in the front when the seat's frame goes"
    order = [(f["slot"], f["continuing"]) for f in live.done_frames]
    assert order.index((live.front.key, False)) < order.index((live.slot.key, False))
    assert _seat_frames(live)[-1][FIELD] == live.front.key


# ── 7: a fault in the read costs the field only ──────────────────────────────


class _BrokenRead(dict):
    """What a turn rang, kept as ever, whose read fails."""

    def get(self, *_a, **_k):
        raise RuntimeError("the read broke")


@pytest.mark.asyncio
async def test_a_fault_in_the_read_costs_the_field_only(tmp_path, monkeypatch) -> None:
    live = _Answers(tmp_path, monkeypatch)
    live.script[TEXT] = [ANSWER]
    live.script[GO] = [ANSWER_GO]
    await live.type_in(live.front, TEXT)
    await live.ends()
    assert _seat_frames(live)[-1][FIELD] == live.front.key, "the read as it is"

    monkeypatch.setattr(answer, "_RANG", _BrokenRead())
    await live.type_in(live.front, GO)
    await live.ends()

    frame = _seat_frames(live)[-1]
    assert FIELD not in frame
    _as_before(live, frame)
    assert live.slot.task is None and live.slot.messages[-1]["role"] == "done"
    assert live.texts_copied() == [ANSWER, ANSWER_GO] and _front_rang(live) == 2
