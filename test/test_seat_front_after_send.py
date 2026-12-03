"""After a line sent from a front the chat is ready, and a front takes no loop.

A seat is a conductor mode chat that owns a board; a front is the small second chat
the owner types in (``seat_front_delivery``). Pinned through the real ``api_chat``
handler, the real delivery and the real running turn of
``test_seat_front_delivery`` (only the model stubbed), and the real loop service:

* a line delivered from the front, a line that went nowhere, and each ``/front``
  form leave the chat it was typed in ready: its row says ``interrupted: false``,
  before the seat's answer is copied and after, after a save, drop and restore of
  the window, and in the tail a sidebar row is restored with;
* a chat whose own turn really was cut off still reads as interrupted, and no send
  can set the gateway's mark;
* every seam that arms a loop refuses a recorded front with the one check-in
  line, and arms as before on a chat that is not a front; a loop stopped before
  the link comes back stopped after a restart, stays stopped after a turn of the
  front's own and an owner's press while the link stands, and resumes on a press
  once it is removed;
* after a restart with no turn run in the seat, and a crew-log unit on disk that
  names the seat, the first line from the front is on the board and runs once.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import work_ledger_projection_helpers
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_conductor_owner_cut import _runs_of
from test_seat_front_delivery import TEXT, _Seat, _settled

from kiro_crew import crew_log as lg
from kiro_crew import work_ledger as wl
from kiro_crew.autonudge import (
    CONSECUTIVE_FAILURE_REASON,
    MANUAL_STOP_REASON,
    AutoNudgeService,
    MonitorUpdateConflict,
)
from kiro_crew.autonudge_authz import authorize_and_update_nudge
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection
from kiro_crew.crew_log.resolve import UNKNOWN, unit_for_session_key
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import seat_front
from kiro_crew.dashboard import seat_front_answer as answer
from kiro_crew.dashboard import seat_front_delivery as delivery
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.handlers import work_ledger_worker
from kiro_crew.dashboard.state import is_turn_interrupted
from kiro_crew.history_schema import GATEWAY_ANSWERED_META_KEY
from kiro_crew.monitoring.models import MonitorBudgets

# The projection suites' isolated data home and open ledger routes, for every test here.
_isolated = work_ledger_projection_helpers._isolated

#: The unit lookup the order write makes, as shipped. ``_Seat`` stubs it; the
#: restart case puts this one back so the read that decides it is the real one.
_STEER_UNIT = work_ledger_worker._steer_unit


@pytest.fixture(autouse=True)
def _loops_on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop service is switched on, as on a running copy."""
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


def _interrupted(slot: Any) -> bool:
    """What the sidebar row, the bulk Resume and the composer read for *slot*."""
    row = slot.to_dict()
    assert row["running"] is False, "read on an idle chat, as the page reads it"
    return bool(row["interrupted"])


def _restarted(live: _Seat, key: str) -> Any:
    """Save *key*'s window, drop the chat and restore it from disk, as a restart does."""
    slot = live.state._slots[key]
    slot.drain()
    _save_slot_to_history(live.state, slot, closed=False)
    del live.state._slots[key]
    restored = _rehydrate_slot_from_history(live.state, key)
    assert restored is not None
    return restored


# ── F1: the chat a line was typed in is left ready ──────────────────────────


@pytest.mark.asyncio
async def test_a_delivered_line_leaves_the_front_ready_before_and_after_the_answer(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)

    # The seat's turn is held open, so the answer is not copied yet.
    receipt = await live.type_in(live.front, TEXT)

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    assert [m["role"] for m in live.front.messages] == ["user", "notice"]
    assert _interrupted(live.front) is False, "ready while the seat works on it"
    assert live.front.messages[0]["meta"][GATEWAY_ANSWERED_META_KEY] is True

    live.release.set()
    await _settled(live.slot)

    assert [m["role"] for m in live.front.messages] == ["user", "notice", "notice"]
    assert live.front.messages[2]["meta"]["kind"] == answer.ANSWER_KIND
    assert _interrupted(live.front) is False, "ready after the answer's copy"
    assert _interrupted(live.slot) is False, "the seat answered its own turn"
    assert live.front.task is None and _runs_of(live, TEXT) == [0]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["a command", "the seat is closed"])
async def test_a_line_that_went_nowhere_leaves_the_front_ready(
    tmp_path, monkeypatch, why: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    typed = "/compact" if why == "a command" else TEXT
    if why == "the seat is closed":
        del live.state._slots[live.slot.key]

    receipt = await live.type_in(live.front, typed)

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_NOT_SENT
    assert [m["role"] for m in live.front.messages] == ["user", "notice"]
    assert _interrupted(live.front) is False
    assert live.front.task is None and live.turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_in", ["seat", "front"])
async def test_each_front_command_leaves_the_chat_it_was_typed_in_ready(
    tmp_path, monkeypatch, typed_in: str
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    slot = live.slot if typed_in == "seat" else live.front
    commands = ["/front", "/front off"]
    if typed_in == "seat":
        commands = [f"/front {live.front.key}", *commands]
    else:
        live.link()

    for command in commands:
        receipt = await live.type_in(slot, command)
        assert receipt["seat_front"]["refused"] is None, (command, receipt)
        assert slot.messages[-2]["content"] == command
        assert _interrupted(slot) is False, command

    assert seat_front.load() == {} and live.turns == []


@pytest.mark.asyncio
async def test_the_front_stays_ready_after_a_restore_and_in_a_sidebar_rows_tail(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()
    await live.type_in(live.front, TEXT)
    await _settled(live.slot)
    await live.type_in(live.front, "/compact")
    rows = [dict(m) for m in live.front.messages]

    restored = _restarted(live, live.front.key)

    assert [m["content"] for m in restored.messages] == [m["content"] for m in rows]
    assert _interrupted(restored) is False, "a window restored from disk"
    # A tab past the eager restores comes back as a row read from its tail alone.
    assert is_turn_interrupted(cp._display_tail(rows)) is False
    assert all(
        row["meta"][GATEWAY_ANSWERED_META_KEY] is True
        for row in cp._display_tail(rows)
        if row["role"] == "user"
    )


@pytest.mark.asyncio
async def test_a_turn_that_really_was_cut_off_keeps_its_mark(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch)
    # The front's own earlier turn, cut off by a restart before any reply.
    live.front.append("user", "an earlier request of the front's own", "msg msg-u")
    assert _interrupted(live.front) is True

    await live.type_in(live.front, "/compact")
    await live.type_in(live.front, "/front")

    assert _interrupted(live.front) is True, "the gateway's rows hide no interruption"

    # The seat's own turn, cut off by a restart, then /front typed in the seat.
    live.slot.append("user", "an earlier request of the seat's own", "msg msg-u")
    await live.type_in(live.slot, "/front")
    assert live.slot.messages[-1]["role"] == "notice"
    assert _interrupted(live.slot) is True
    assert live.turns == [], "no turn of either chat ran"


@pytest.mark.asyncio
async def test_no_send_can_set_the_gateways_mark(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()

    await live.type_in(live.slot, "do it", meta={GATEWAY_ANSWERED_META_KEY: True})
    await _settled(live.slot)

    assert GATEWAY_ANSWERED_META_KEY in chat_handlers.RESERVED_ROW_META_KEYS
    typed = [m for m in live.slot.messages if m.get("content") == "do it"]
    assert typed and GATEWAY_ANSWERED_META_KEY not in typed[0]["meta"]


# ── F2: no loop on a front ───────────────────────────────────────────────────


def _link(seat: str = "chat-1", front: str = "chat-2") -> None:
    seat_front.reset_cache()
    seat_front.write({seat: (front, "tab-seat", "tab-front")})


async def _arm(svc: AutoNudgeService, road: str, key: str) -> Any:
    """One seam a road arms through, for *key*."""
    if road == "add_monitor":
        # The owner's monitor route, the agent's gated monitor tools, a restart press.
        return await svc.add_monitor(
            slot_key=key,
            kind="github_pull_request",
            target="example/project#7",
            objective="review_ready",
            cadence_secs=300,
            budgets=MonitorBudgets(),
        )
    # The owner's check-in route, the agent's plain monitor_start, a goal, a
    # bind's default patrol and a close's restore all arm through ``add``.
    return await svc.add(
        slot_key=key,
        message="check the board",
        idle_secs=300,
        default_patrol=road == "default patrol",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ["add", "default patrol", "add_monitor"])
async def test_every_seam_that_arms_a_loop_refuses_a_front(tmp_path, road: str) -> None:
    _link()
    svc = AutoNudgeService(base_dir=tmp_path / "loops")
    try:
        with pytest.raises(MonitorUpdateConflict) as refused:
            await _arm(svc, road, "chat-2")
        assert str(refused.value) == seat_front.NO_CHECK_IN
        assert svc.get_by_slot("chat-2") is None

        armed = await _arm(svc, road, "chat-3")
        assert armed.active and svc.get_by_slot("chat-3") is armed, "a plain chat arms"
    finally:
        await svc.shutdown()


@pytest.mark.asyncio
async def test_a_loop_stopped_before_the_link_comes_back_stopped_after_a_restart(
    tmp_path,
) -> None:
    """The restore arms nothing new: it brings each stored loop back as it was."""
    seat_front.reset_cache()
    base = tmp_path / "loops"
    svc = AutoNudgeService(base_dir=base)
    loop = await svc.add(slot_key="chat-2", message="check the board", idle_secs=300)
    await svc.update(loop.id, active=False)
    await svc.shutdown()
    _link()

    restarted = AutoNudgeService(base_dir=base)
    try:
        await restarted.start()
        kept = restarted.get_by_slot("chat-2")
        assert kept is not None and kept.id == loop.id
        assert kept.active is False, "a restart brings it back stopped"
        with pytest.raises(MonitorUpdateConflict):
            await _arm(restarted, "add", "chat-2")
    finally:
        await restarted.shutdown()


async def _stopped(svc: AutoNudgeService, key: str, reason: str) -> Any:
    """A running service with *key*'s loop stopped for *reason*, before any link."""
    await svc.start()
    loop = await svc.add(slot_key=key, message="check the board", idle_secs=300)
    # The timer's failure stand-down makes this same update (``firing._tick_update``).
    stopped_reason = None if reason == MANUAL_STOP_REASON else reason
    await svc.update(loop.id, active=False, stopped_reason=stopped_reason)
    stopped = svc.get_by_slot(key)
    assert (stopped.active, stopped.stopped_reason) == (False, reason)
    return stopped


async def _revivals_settled(svc: AutoNudgeService) -> None:
    """Every detached revival a landed turn scheduled has run."""
    while inflight := [task for task in svc._inflight_adds if not task.done()]:
        await asyncio.gather(*inflight, return_exceptions=True)


async def _press(svc: AutoNudgeService, loop_id: str) -> Any:
    """The owner's Play on the loop: what the goal popover's route calls."""
    loop, error, status = await authorize_and_update_nudge(
        svc=svc, loop_id=loop_id, active=True, fresh_run=True, source="dashboard"
    )
    assert (error, status) == (None, 200)
    return loop


@pytest.mark.asyncio
async def test_a_loop_stood_down_before_the_link_stays_stopped_after_a_turn_of_the_fronts_own(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    svc = AutoNudgeService(base_dir=tmp_path / "loops")
    try:
        loop = await _stopped(svc, live.front.key, CONSECUTIVE_FAILURE_REASON)
        linked = await live.type_in(live.slot, f"/front {live.front.key}")
        assert linked["seat_front"]["refused"] is None and seat_front.is_front(live.front.key)

        # A turn in the front that another sender started ends ok: the turn end
        # reports a landed turn on the front's slot to the loop service.
        live.release.set()
        await live.type_in(live.front, "a loopback request", claims={"internal_auth": True})
        await _settled(live.front)
        await _revivals_settled(svc)

        kept = svc.get_by_slot(live.front.key)
        assert kept is not None and kept.id == loop.id
        assert (kept.active, kept.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)

        receipt = await live.type_in(live.front, TEXT)
        await _settled(live.slot)
        assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
        assert _runs_of(live, TEXT) == [1], "the owner's line ran in the seat"
    finally:
        await svc.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [MANUAL_STOP_REASON, CONSECUTIVE_FAILURE_REASON])
async def test_the_owners_press_is_declined_on_a_front_and_resumes_after_front_off(
    tmp_path, monkeypatch, reason: str
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    svc = AutoNudgeService(base_dir=tmp_path / "loops")
    try:
        loop = await _stopped(svc, live.front.key, reason)
        await live.type_in(live.slot, f"/front {live.front.key}")
        assert seat_front.is_front(live.front.key)

        declined = await _press(svc, loop.id)
        assert (declined.active, declined.stopped_reason) == (False, reason)

        await live.type_in(live.slot, "/front off")
        assert not seat_front.is_front(live.front.key)

        resumed = await _press(svc, loop.id)
        assert resumed.id == loop.id
        assert (resumed.active, resumed.stopped_reason) == (True, "")
    finally:
        await svc.shutdown()


# ── F3: the first line after a restart is on the board ───────────────────────


@pytest.mark.asyncio
async def test_after_a_restart_the_first_line_is_on_the_board_and_runs_once(
    tmp_path, monkeypatch
) -> None:
    """A pin of the write as it stands: a seat with a unit on disk that names it
    and no live session, after its window and its front's are restored from disk,
    gets the first line's order through the real unit lookup and listing."""
    live = _Seat(tmp_path, monkeypatch)
    monkeypatch.setattr(routes, "_steer_unit", _STEER_UNIT)
    CrewLog.create(lg.KIND_SESSION, "u-seat", owner="default", agent="kirocrew", slot="chat-1")
    landed: list[str] = []

    def _append(unit: str, data: dict, **_k: Any) -> bool:
        log = projection.open_session_log(unit)
        assert log is not None, unit
        log.append("work/recorded", data, src="gateway")
        landed.append(unit)
        return True

    monkeypatch.setattr(crew_log_emit, "on_work_recorded", _append)
    # Both chats ran turns before the restart: their windows have rows to save.
    for slot in (live.slot, live.front):
        slot.append("user", "an earlier request", "msg msg-u")
        slot.append("assistant", "Done.", "msg msg-a")

    live.slot = _restarted(live, "chat-1")
    live.front = _restarted(live, "chat-2")
    seat_front.reset_cache()
    answer.reset()
    for slot in (live.slot, live.front):
        slot._titled = True  # no title is made up mid-test
    assert seat_front.seat_of_front(live.state._slots, "chat-2") == "chat-1"
    assert unit_for_session_key(live.state.sessions, "chat-1") == UNKNOWN, "no live session"

    live.release.set()
    receipt = await live.type_in(live.front, TEXT)
    await _settled(live.slot)

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    assert receipt["seat_front"]["order"] is not None
    assert [o["text"] for o in wl.read_conductor("chat-1").orders] == [TEXT]
    assert landed == ["u-seat"], "in the unit that names the seat"
    after = [m for m in live.front.messages[2:] if m["role"] == "notice"]
    assert after[0]["content"] == live.told(delivery.TAKEN_STARTED), "the clean notice"
    assert _runs_of(live, TEXT) == [0], "delivered once"
