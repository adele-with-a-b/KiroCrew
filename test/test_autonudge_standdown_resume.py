"""A loop that stood down for failing turns starts again when a turn completes.

In an outage every model call fails, so every loop reaches one of the two failure
stand-downs (``consecutive_failures``, ``session_start_failures``) and stops. The
evidence that clears the streaks, a turn that completed on the slot, restarts a loop
already stopped for them. When the loop stood down for failed cycles and the last one
was the model road, a turn that ended ok on another chat with the same harness and
model pick, answered by that pick, restarts it, on probation. Every other stop stays:
a person's pause, a finished subject, the loop's own stop file, a spent bound.

Nothing here waits on time: the timer's idle wait is collapsed, the revival's one
arm is recorded instead of run, and the detached revival is awaited by its task.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import pytest

from kiro_crew import autonudge as _an
from kiro_crew import model_registry
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.backends_models import model_registry_namespace
from kiro_crew.autonudge import (
    AUTONUDGE_STOP_REASON,
    CONSECUTIVE_FAILURE_REASON,
    MANUAL_STOP_REASON,
    MONITOR_TERMINAL_REASON,
    SESSION_START_FAILURE_REASON,
    STOP_SENTINEL_REASON,
    AutoNudgeService,
    NudgeLoop,
)
from kiro_crew.autonudge_service import subject_reads
from kiro_crew.autonudge_service.model import (
    _REPLACEABLE_LOOP_STOP_REASONS,
    CYCLE_CAP_REASON,
    FAILURE_STANDDOWN_REASONS,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import stop_recovery
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "chat-1-771"

#: The streak field each stand-down reads, so a test reaches the stop through the
#: timer's own branch instead of writing the reason itself.
_STREAK_FIELD = {
    CONSECUTIVE_FAILURE_REASON: "consecutive_failed_cycles",
    SESSION_START_FAILURE_REASON: "consecutive_start_failures",
}


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture(autouse=True)
def _no_published_service_outlives_the_test():
    """Unpublish the singleton and bound leftover work after every test.

    Sync on purpose: this suite's pytest-asyncio pin errors on async-generator
    fixtures at setup.
    """
    yield
    svc = _an.get_instance()
    if svc is None:
        return
    try:
        inflight = getattr(svc, "_inflight_adds", None)
        if inflight is not None:
            for task in list(inflight):
                task.cancel()
            inflight.clear()
        svc.stop()
    finally:
        _an._INSTANCE = None


@pytest.fixture
def store_dir(tmp_path_factory):
    """Owned by the session: a store write handed to a thread can land after the test."""
    return tmp_path_factory.mktemp("autonudge-standdown-resume")


@pytest.fixture
def svc(store_dir):
    return AutoNudgeService(base_dir=store_dir)


@pytest.fixture
def _nosleep(monkeypatch):
    """Collapse the timer's idle wait, at the seam the wait goes through."""

    async def _noop(_secs):
        return None

    monkeypatch.setattr(subject_reads, "_nap", _noop)


async def _armed(svc: AutoNudgeService, **kwargs) -> NudgeLoop:
    await svc.start()
    loop = await svc.add(slot_key=SLOT, message="go", idle_secs=600, **kwargs)
    # The tests tick the timer themselves, so the countdown ``add`` armed is retired.
    svc._cancel_timer(loop.id)
    return loop


async def _stood_down(svc: AutoNudgeService, reason: str, **kwargs) -> NudgeLoop:
    """A loop the timer itself stopped for *reason*, five failures in."""
    loop = await _armed(svc, **kwargs)
    setattr(svc._loops[loop.id], _STREAK_FIELD[reason], 5)
    await svc._timer(svc._loops[loop.id])
    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, reason)
    return stopped


def _record_arms(svc: AutoNudgeService, monkeypatch) -> list[str]:
    """Record each countdown the service arms instead of starting it."""
    armed: list[str] = []
    monkeypatch.setattr(svc, "_arm_from_deadline", lambda loop: armed.append(loop.id))
    return armed


async def _settle(svc: AutoNudgeService) -> None:
    """Await every detached write and revival the hook scheduled."""
    for _ in range(3):
        inflight = list(svc._inflight_adds)
        if not inflight:
            return
        await asyncio.gather(*inflight, return_exceptions=True)


async def _stop_and_drain(svc: AutoNudgeService) -> None:
    timers = list(svc._timers.values())
    svc.stop()
    if timers:
        await asyncio.gather(*timers, return_exceptions=True)
    await _settle(svc)


def test_the_restart_set_is_the_two_failure_stand_downs():
    """The reasons are named here, not read from the set: a set that lost or gained
    one would otherwise change which cases the tests below run."""
    assert FAILURE_STANDDOWN_REASONS == {CONSECUTIVE_FAILURE_REASON, SESSION_START_FAILURE_REASON}


@pytest.mark.parametrize("reason", sorted(_STREAK_FIELD))
@pytest.mark.asyncio
async def test_a_completed_turn_restarts_a_loop_stood_down_for_failures(
    svc, _nosleep, monkeypatch, reason
):
    """The outage case: five failures stop the loop, the model road comes back, a
    turn completes on the slot. The loop is running again, on a fresh run."""
    loop = await _stood_down(svc, reason)
    generation = loop.config_generation
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    resumed = svc._loops[loop.id]
    assert resumed.active is True
    assert resumed.stopped_reason == ""
    assert (resumed.consecutive_failed_cycles, resumed.consecutive_start_failures) == (0, 0)
    assert resumed.config_generation == generation + 1
    assert armed == [loop.id], "the revival arms exactly one countdown"
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_restart_reaches_the_store(svc, store_dir, _nosleep, monkeypatch):
    """A gateway restart right after must find the loop running, not stood down."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    _record_arms(reloaded, monkeypatch)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].active is True
        assert reloaded._loops[loop.id].stopped_reason == ""
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.asyncio
async def test_a_stand_down_read_back_after_a_gateway_restart_still_restarts(
    svc, store_dir, _nosleep, monkeypatch
):
    """The stop is read from the stored reason, so it outlives the process that
    recorded it: an outage that spans a restart ends the same way."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    armed = _record_arms(reloaded, monkeypatch)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].active is False
        reloaded.notify_cycle_landed(SLOT, succeeded=True)
        await _settle(reloaded)
        assert reloaded._loops[loop.id].active is True
        assert armed == [loop.id]
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.asyncio
async def test_a_stood_down_work_ledger_patrol_comes_back_with_its_watch(
    svc, _nosleep, monkeypatch
):
    """The loop this exists for: a conductor's gated work-ledger watch. It comes back
    as the same record, still gated on the same subject."""
    await svc.start()
    monitor = MonitorState(
        kind="work-ledger", target=SLOT, objective="review_ready", created_ts=1_000.0
    )
    patrol = NudgeLoop(
        id="patrol-1",
        slot_key=SLOT,
        message="wake the conductor from its work ledger",
        idle_secs=300,
        monitor=monitor,
        gate=True,
        default_patrol=True,
        active=False,
        stopped_reason=CONSECUTIVE_FAILURE_REASON,
        consecutive_failed_cycles=5,
    )
    svc._loops[patrol.id] = patrol
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    resumed = svc._loops[patrol.id]
    assert resumed.active is True and resumed.stopped_reason == ""
    assert resumed.gate is True and resumed.default_patrol is True
    assert resumed.monitor is monitor and monitor.outcome is None
    assert armed == [patrol.id]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_a_person_stopped_stays_stopped(svc, _nosleep, monkeypatch):
    """A pause is a decision. Turns completing on the slot do not undo it, even
    with a failure streak on the record."""
    loop = await _armed(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 4
    await svc.update(loop.id, active=False)  # the pause route records "manual"
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_whose_subject_finished_stays_stopped(svc, _nosleep, monkeypatch):
    """A merged or closed subject leaves nothing to watch, whatever lands after."""
    loop = await _armed(svc)
    await svc.update(loop.id, active=False, stopped_reason=MONITOR_TERMINAL_REASON)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, MONITOR_TERMINAL_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_stopped_by_its_kill_switch_stays_stopped(
    svc, _nosleep, monkeypatch, tmp_path
):
    """The stop file says the goal is reached. The timer stops the loop on it, and
    a completed turn does not start it again."""
    stop_file = tmp_path / "stop"
    loop = await _armed(svc, stop_sentinel_path=str(stop_file))
    stop_file.write_text("done", encoding="utf-8")
    await svc._timer(svc._loops[loop.id])
    assert svc._loops[loop.id].stopped_reason == STOP_SENTINEL_REASON
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, STOP_SENTINEL_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.parametrize(
    "reason",
    sorted(
        (_REPLACEABLE_LOOP_STOP_REASONS - set(_STREAK_FIELD))
        | {AUTONUDGE_STOP_REASON, "a_reason_a_later_version_adds"}
    ),
)
@pytest.mark.asyncio
async def test_no_other_stop_is_restarted(svc, _nosleep, monkeypatch, reason):
    """Every other system stop, an app's tombstone and an unknown reason: each says
    something a completed turn does not answer, so each fails closed to stopped."""
    loop = await _armed(svc)
    await svc.update(loop.id, active=False, stopped_reason=reason)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, reason)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.parametrize("call", [{}, {"succeeded": False}], ids=["unknown", "not-succeeded"])
@pytest.mark.asyncio
async def test_a_turn_that_did_not_succeed_restarts_nothing(svc, _nosleep, monkeypatch, call):
    """A turn the person stopped reaches the hook too, and proves nothing about the
    model answering. Unknown reads the same way: a loop restarted on no evidence
    spends five more turns failing."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, **call)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stop_that_changed_before_the_revival_runs_is_left_alone(
    svc, _nosleep, monkeypatch
):
    """The hook only schedules the revival, and the stop is read again under the
    lock. A person's pause that is ahead of it in the queue for that lock wins."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    armed = _record_arms(svc, monkeypatch)

    # Created first, so it reaches the lock first; the hook still reads a stand-down.
    pause = asyncio.ensure_future(svc.update(loop.id, active=False))
    svc.notify_cycle_landed(SLOT, succeeded=True)
    await pause
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.parametrize("reason", sorted(_STREAK_FIELD))
@pytest.mark.asyncio
async def test_a_pause_on_a_loop_that_just_stood_down_holds(svc, _nosleep, monkeypatch, reason):
    """Pause pressed off a reading that still said running, a moment after the timer
    stood the loop down. The route sends ``active=False`` and no reason. That is a
    person's decision, so it is recorded as one and a completed turn leaves the
    loop stopped."""
    loop = await _stood_down(svc, reason)
    armed = _record_arms(svc, monkeypatch)

    await svc.update(loop.id, active=False)
    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_persons_resume_beside_the_revival_is_one_revival(svc, _nosleep, monkeypatch):
    """Play pressed in the same moment: one revival, one generation, one arm."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    generation = loop.config_generation
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await svc.update(loop.id, active=True)
    await _settle(svc)

    resumed = svc._loops[loop.id]
    assert resumed.active is True
    assert resumed.config_generation == generation + 1
    assert armed == [loop.id]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_pause_after_the_restart_holds_against_the_next_turn(svc, _nosleep, monkeypatch):
    """Restarted, then paused by a person: the next completed turn leaves it paused."""
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    armed = _record_arms(svc, monkeypatch)
    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)
    assert svc._loops[loop.id].active is True

    await svc.update(loop.id, active=False)
    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == [loop.id]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_cleared_before_the_revival_runs_is_left_gone(svc, _nosleep, monkeypatch):
    loop = await _stood_down(svc, CONSECUTIVE_FAILURE_REASON)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=True)
    svc.remove_sync(loop.id)
    await _settle(svc)

    assert loop.id not in svc._loops
    assert armed == []
    assert not svc._inflight_adds
    await _stop_and_drain(svc)


# ── the model road: a turn on another chat proves it is back ─────────────────
#
# A loop's own chat may never get a turn of its own after an outage (a conductor
# whose only turns were its loop's wakes). When the loop's failures were the model
# road, a turn that ended ok on another chat with the same harness and model proves
# the road is back for it. The cause, and the harness and model, are read at the
# charge; the turn's own harness and model are read the same way at its end.

OTHER = "chat-1-772"
ROAD = "credentials_unavailable"
#: The road as configured of the failed cycle's chat and of the ok turn's chat, as
#: ``recovery.road_as_configured`` writes it (harness and model pick).
KEY = "claude|model-a"


async def _road_down(
    svc: AutoNudgeService, *, road_cause: str = ROAD, harness_model: str = KEY, **kwargs
) -> NudgeLoop:
    """A loop whose fifth failed cycle was charged with *road_cause* on *harness_model*,
    then stood down."""
    loop = await _armed(svc, **kwargs)
    svc._loops[loop.id].consecutive_failed_cycles = 4
    await svc.notify_cycle_failed(
        SLOT,
        loop_id=loop.id,
        expected_generation=loop.config_generation,
        road_cause=road_cause,
        harness_model=harness_model,
    )
    await svc._timer(svc._loops[loop.id])
    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    return stopped


@pytest.mark.parametrize("armed_by", [{}, {"self_armed": True}], ids=["person", "agent"])
@pytest.mark.asyncio
async def test_a_road_down_stand_down_restarts_when_a_turn_lands_on_another_slot(
    svc, _nosleep, monkeypatch, armed_by
):
    """The outage ends and a person writes in another chat: that turn ends ok, so the
    loop the road stopped runs again, on probation, whoever armed it."""
    loop = await _road_down(svc, **armed_by)
    assert loop.failed_cycle_road_cause == ROAD
    generation = loop.config_generation
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)

    resumed = svc._loops[loop.id]
    assert (resumed.active, resumed.stopped_reason) == (True, "")
    assert resumed.config_generation == generation + 1
    assert resumed.failed_cycle_road_cause == ""
    assert armed == [loop.id], "the revival arms exactly one countdown"
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_restart_from_another_slot_is_on_probation(svc, _nosleep, monkeypatch):
    """The road may have come back for one chat only: one failed cycle stops the
    restarted loop again instead of five."""
    loop = await _road_down(svc)
    _record_arms(svc, monkeypatch)
    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)
    resumed = svc._loops[loop.id]
    assert (resumed.consecutive_failed_cycles, resumed.consecutive_start_failures) == (4, 0)

    await svc.notify_cycle_failed(
        SLOT, loop_id=loop.id, expected_generation=resumed.config_generation, road_cause=ROAD
    )
    await svc._timer(resumed)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_chat_broken_by_itself_stays_down_when_another_slot_lands(
    svc, _nosleep, monkeypatch
):
    """Failures that were not the model road say nothing another chat can answer: only
    a turn on the loop's own chat restarts it, as before."""
    loop = await _road_down(svc, road_cause="")
    assert loop.failed_cycle_road_cause == ""
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)
    assert svc._loops[loop.id].active is False
    assert armed == []

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)
    assert svc._loops[loop.id].active is True
    assert armed == [loop.id]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_road_cause_charged_before_the_last_failure_does_not_count(
    svc, _nosleep, monkeypatch
):
    """The cause is the failed cycle's own: a road failure earlier in the streak and a
    failure of the chat's own at the stand-down reads as the chat's own."""
    loop = await _armed(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 3
    for cause in (ROAD, ""):
        await svc.notify_cycle_failed(
            SLOT,
            loop_id=loop.id,
            expected_generation=loop.config_generation,
            road_cause=cause,
            harness_model=KEY,
        )
    await svc._timer(svc._loops[loop.id])
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)

    assert svc._loops[loop.id].active is False
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stopped_turn_on_another_slot_restarts_nothing(svc, _nosleep, monkeypatch):
    """A turn the person stopped, or one whose outcome is unknown, proves nothing
    about the road."""
    loop = await _road_down(svc)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=False, harness_model=KEY)
    svc.notify_cycle_landed(OTHER, harness_model=KEY)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    assert stopped.failed_cycle_road_cause == ROAD
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.parametrize(
    "stood_down,stop",
    [
        (True, {"active": False}),
        (False, {"active": False}),
        (False, {"active": False, "stopped_reason": CYCLE_CAP_REASON}),
        (False, {"active": False, "stopped_reason": MONITOR_TERMINAL_REASON}),
    ],
    ids=["pause-over-stand-down", "person-pause", "spent-bound", "finished-subject"],
)
@pytest.mark.asyncio
async def test_a_person_paused_loop_is_not_restarted_by_another_slots_turn(
    svc, _nosleep, monkeypatch, stood_down, stop
):
    """A cycle died on the road, then a person paused the loop, a bound was spent or
    its subject finished: each is a stop the road coming back does not answer."""
    if stood_down:
        loop = await _road_down(svc)
    else:
        loop = await _armed(svc)
        await svc.notify_cycle_failed(
            SLOT,
            loop_id=loop.id,
            expected_generation=loop.config_generation,
            road_cause=ROAD,
            harness_model=KEY,
        )
    assert svc._loops[loop.id].failed_cycle_road_cause == ROAD
    await svc.update(loop.id, **stop)
    held = svc._loops[loop.id].stopped_reason
    assert held != CONSECUTIVE_FAILURE_REASON
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, held)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_road_cause_survives_a_store_reload(svc, store_dir, _nosleep, monkeypatch):
    """An outage that spans a gateway restart ends the same way: the cause is read
    back from the store, and a turn on another chat restarts the loop."""
    loop = await _road_down(svc)
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    armed = _record_arms(reloaded, monkeypatch)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].failed_cycle_road_cause == ROAD
        assert reloaded._loops[loop.id].failed_cycle_harness_model == KEY
        reloaded.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
        await _settle(reloaded)
        assert reloaded._loops[loop.id].active is True
        assert armed == [loop.id]
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.parametrize("field", ["failed_cycle_road_cause", "failed_cycle_harness_model"])
@pytest.mark.parametrize(
    "stored", [None, 7, ["signed_out"]], ids=["no-field", "a-number", "a-list"]
)
@pytest.mark.asyncio
async def test_a_store_without_a_readable_cause_loads_with_none(
    svc, store_dir, _nosleep, monkeypatch, stored, field
):
    """A store an older build wrote has no cause and no harness and model, and a
    damaged one is none: the loop loads, and only its own chat's turn restarts it."""
    loop = await _road_down(svc)
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None
    path = store_dir / "autonudge.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for row in data["loops"]:
        if stored is None:
            row.pop(field, None)
        else:
            row[field] = stored
    path.write_text(json.dumps(data), encoding="utf-8")

    reloaded = AutoNudgeService(base_dir=store_dir)
    armed = _record_arms(reloaded, monkeypatch)
    await reloaded.start()
    try:
        read_back = reloaded._loops[loop.id]
        assert read_back.stopped_reason == CONSECUTIVE_FAILURE_REASON
        assert getattr(read_back, field) == ""
        reloaded.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
        await _settle(reloaded)
        assert reloaded._loops[loop.id].active is False
        assert armed == []
    finally:
        await _stop_and_drain(reloaded)


def test_the_turn_end_passes_whether_the_turn_ended_ok():
    """The hook restarts nothing unless its caller says the turn succeeded, so the
    one caller must say it, from the turn's own outcome, with its chat's road as
    configured read the same way the charge reads it, and only for an ok turn."""
    tree = ast.parse(Path(stop_recovery.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "notify_cycle_landed"
    ]
    assert len(calls) == 1
    passed = {kw.arg: ast.unparse(kw.value) for kw in calls[0].keywords}
    assert passed == {
        "succeeded": "_landed_ok",
        "harness_model": (
            "road_as_configured(slot) if _landed_ok and answered_by_its_pick(slot, turn) else ''"
        ),
    }
    assert "_landed_ok = _turn_outcome(_stop_reason) == 'ok'" in {
        ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.Assign)
    }


class _NoSignIn:
    """The prerequisite service a turn's error arms may latch; nothing here signs out."""

    def mark_signed_out(self) -> None:
        return None


def _charge_errors():
    from kiro_crew.acp.transport_errors import AcpError

    return [AcpError("bad request", transient=False), RuntimeError("boom")]


@pytest.mark.parametrize(
    "error_at", [0, 1], ids=["charge-at-the-acp-error-card", "charge-at-the-generic-error"]
)
@pytest.mark.asyncio
async def test_the_charge_reads_the_road_with_no_answered_rule(monkeypatch, error_at):
    """Each of the two charge sites hands the failed cycle's charge the chat's road as
    configured even when another model was answering (here a slot the engine promoted
    mid-turn): the answered rule is the landing's alone, and the charge read with it
    would record no key, so no ok turn could ever restart the loop from another chat."""
    from turn_harness import Do, Raise, TurnScript, run_turn

    from kiro_crew import runtime_death

    charged: list[str] = []

    async def _charge(_key, _exc, **kwargs):
        charged.append(kwargs.get("harness_model"))

    def _setup(ctx) -> None:
        ctx.state.kiro_prerequisite_service = _NoSignIn()

    def _promoted(ctx) -> None:
        ctx.slot._engine_promoted_model = "model-x"

    monkeypatch.setattr(chat_runner, "_note_cycle_failure", _charge)
    runtime_death._reset_for_tests()
    try:
        await run_turn(
            TurnScript(events=[Do(_promoted), Raise(_charge_errors()[error_at])], setup=_setup)
        )
    finally:
        runtime_death._reset_for_tests()

    assert charged, "the turn's error arm charged no failed cycle"
    harness, _, pick = charged[-1].partition("|")
    assert harness and pick == "default"
    assert set(charged) == {charged[-1]}


# ── the key: the ok turn's chat must be on the stopped loop's harness and model pick ──


@pytest.mark.parametrize(
    "charged,landed,restarts",
    [
        (KEY, KEY, True),
        (KEY, "claude|model-b", False),
        (KEY, "kiro|model-a", False),
        (KEY, "", False),
        ("", KEY, False),
        ("", "", False),
    ],
    ids=[
        "same-harness-same-pick",
        "same-harness-other-pick",
        "other-harness-same-pick",
        "no-key-on-the-turn",
        "no-key-on-the-charge",
        "no-key-on-either",
    ],
)
@pytest.mark.asyncio
async def test_only_an_ok_turn_with_the_same_key_restarts_from_another_chat(
    svc, _nosleep, monkeypatch, charged, landed, restarts
):
    """One harness's sign-in can stay down while chats on another work, and a chat on
    another pick says nothing about this one's: neither says the stopped loop's road
    is back. Where a side has no key, only the loop's own chat or the timed probe
    restarts it."""
    loop = await _road_down(svc, harness_model=charged)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=landed)
    await _settle(svc)

    assert svc._loops[loop.id].active is restarts
    assert armed == ([loop.id] if restarts else [])
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_cause_from_an_earlier_cycle_does_not_restart_a_start_failure_stand_down(
    svc, _nosleep, monkeypatch
):
    """A cycle died on the road, then the sessions stopped starting: the loop stood down
    for start failures, which record no cause. The cause it still carries is the
    earlier cycle's, so another chat's turn restarts nothing."""
    loop = await _armed(svc)
    await svc.notify_cycle_failed(
        SLOT,
        loop_id=loop.id,
        expected_generation=loop.config_generation,
        road_cause=ROAD,
        harness_model=KEY,
    )
    svc._loops[loop.id].consecutive_start_failures = 5
    await svc._timer(svc._loops[loop.id])
    stopped = svc._loops[loop.id]
    assert (stopped.stopped_reason, stopped.failed_cycle_road_cause) == (
        SESSION_START_FAILURE_REASON,
        ROAD,
    )
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)

    assert svc._loops[loop.id].active is False
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stopped_turn_on_the_loops_own_chat_keeps_the_cause(svc, _nosleep, monkeypatch):
    """The person stops a hung turn in the stood-down chat during the outage: that
    clears the streaks but not the cause, so the ok turn elsewhere once the road is
    back still restarts the loop."""
    loop = await _road_down(svc)
    armed = _record_arms(svc, monkeypatch)

    svc.notify_cycle_landed(SLOT, succeeded=False, harness_model=KEY)
    await _settle(svc)
    kept = svc._loops[loop.id]
    assert (kept.active, kept.consecutive_failed_cycles) == (False, 0)
    assert (kept.failed_cycle_road_cause, kept.failed_cycle_harness_model) == (ROAD, KEY)

    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
    await _settle(svc)
    assert svc._loops[loop.id].active is True
    assert armed == [loop.id]
    await _stop_and_drain(svc)


@pytest.mark.parametrize("change", ["pause", "another-model"])
@pytest.mark.asyncio
async def test_the_stop_and_the_key_are_read_again_under_the_lock(
    svc, _nosleep, monkeypatch, change
):
    """The hook only schedules the revival from another chat. A pause queued ahead of
    it for the lock wins, and so does a newer charge's harness and model: the revival
    reads the stop, the cause and the key again under the lock."""
    loop = await _road_down(svc)
    armed = _record_arms(svc, monkeypatch)

    if change == "pause":
        pause = asyncio.ensure_future(svc.update(loop.id, active=False))
        svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
        await pause
        held = MANUAL_STOP_REASON
    else:
        svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=KEY)
        svc._loops[loop.id].failed_cycle_harness_model = "claude|model-b"
        held = CONSECUTIVE_FAILURE_REASON
    await _settle(svc)

    stopped = svc._loops[loop.id]
    assert (stopped.active, stopped.stopped_reason) == (False, held)
    assert armed == []
    await _stop_and_drain(svc)


class _Session:
    """The live session the turn's own fallback walk and restore move."""

    def __init__(self, model: str) -> None:
        self._model = model
        self.served_model = model

    async def set_model(self, target: str) -> None:
        self._model = target
        self.served_model = target


#: What a session on the default pick reports serving: the walk needs a primary.
_SERVED_DEFAULT = "served-default"


def _slot(tmp_path, monkeypatch, key: str, *, model: str, backend: str):
    """A real dashboard slot with the chat's own model pick and harness pick."""
    from chat_test_helpers import _make_state

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    slot = _make_state(tmp_path / key).get_or_create_slot(key)
    slot.model = model
    slot.backend = backend
    return slot


async def _walked(slot) -> _Session:
    """The failed cycle's ladder, as the turn runs it: the same-model retries are
    spent, so the turn's own swap walks the session to the default "auto" fallback."""
    session = _Session(slot.model if slot.model not in ("", "auto") else _SERVED_DEFAULT)
    assert await chat_runner._fallback_swap_for_turn(slot, session) == "auto"
    assert slot._active_fallback_model == "auto"
    return session


async def _restored(slot) -> None:
    """The next turn's start, as the turn runs it: its restore probe moves the session
    back to the primary and clears the sticky fallback."""
    session = await _walked(slot)
    await chat_runner._probe_fallback_restore_for_slot(slot, session)
    assert slot._active_fallback_model == ""


@pytest.mark.parametrize(
    "charged,landed,default_harness,restored,restarts",
    [
        (("model-p", ""), ("model-p", ""), None, True, True),
        (("", ""), ("auto", ""), None, True, True),
        (("model-p", ""), ("model-p", ""), None, False, False),
        (("model-p", ""), ("model-q", ""), None, True, False),
        (("model-p", ""), ("model-p", "kiro"), "claude", True, False),
        (("model-p", ""), ("model-p", "kiro"), "", True, True),
    ],
    ids=[
        "a-the-same-pick-after-a-walk-and-a-restore",
        "b-both-on-the-default-pick",
        "c-the-landing-still-on-its-fallback",
        "d-another-pick",
        "e-another-harness",
        "f-the-default-harness-and-the-same-harness-named",
    ],
)
@pytest.mark.asyncio
async def test_the_key_is_the_chats_road_as_configured(
    svc, _nosleep, monkeypatch, tmp_path, charged, landed, default_harness, restored, restarts
):
    """Each side read by the one reader off a real slot in the state the turn leaves
    it in: the failed cycle's charge after its walk to the "auto" fallback, the ok
    turn after its start-of-turn restore (or still on its fallback). A chat that
    follows the default harness reads the default's name."""
    from kiro_crew.config.loader import KiroCrewConfig

    if default_harness is not None:
        cfg = KiroCrewConfig.load()
        cfg.agent.acp_backend = default_harness
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ("auto",))
    charging = _slot(tmp_path, monkeypatch, SLOT, model=charged[0], backend=charged[1])
    landing = _slot(tmp_path, monkeypatch, OTHER, model=landed[0], backend=landed[1])
    await _walked(charging)
    await (_restored(landing) if restored else _walked(landing))

    loop = await _road_down(svc, harness_model=chat_runner.road_as_configured(charging))
    armed = _record_arms(svc, monkeypatch)
    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=_landing_key(landing, _Turn()))
    await _settle(svc)

    assert svc._loops[loop.id].active is restarts
    assert armed == ([loop.id] if restarts else [])
    await _stop_and_drain(svc)


def test_a_slot_that_cannot_be_read_has_no_key():
    assert chat_runner.road_as_configured(object()) == ""
    assert chat_runner.answered_by_its_pick(object(), object()) is False


class _Turn:
    """The turn the landing hands the predicate: the engine's walk of that turn."""

    def __init__(self, work_dir=None) -> None:
        from kiro_crew.acp.engine_fallback import EngineFallbackWalk

        self._engine_fallback_walk = EngineFallbackWalk()
        self.client = None
        self.work_dir = work_dir


def _landing_key(slot, turn) -> str:
    """The ok turn's side, read as the landing reads it (stop_recovery's one call)."""
    return (
        chat_runner.road_as_configured(slot) if chat_runner.answered_by_its_pick(slot, turn) else ""
    )


def _engine_notice(slot, session, turn, to: str, *, promoted: bool) -> None:
    """One notice of the ENGINE's own fallback, taken by the turn's own handler."""
    from kiro_crew.acp.engine_fallback import ModelFallbackNotice
    from kiro_crew.dashboard.engine_fallback import record_engine_fallback

    notice = ModelFallbackNotice(session.served_model, to, "unavailable", promoted=promoted)
    session.served_model = to
    record_engine_fallback(None, slot, session, turn._engine_fallback_walk, notice)


async def _engine_hop(slot, session, turn) -> None:
    _engine_notice(slot, session, turn, "model-x", promoted=False)
    assert turn._engine_fallback_walk.hops and slot.model == "model-p"


async def _engine_promoted_earlier(slot, session, turn) -> None:
    # The promotion lands on an earlier turn; this ok turn's own walk is empty.
    _engine_notice(slot, session, _Turn(), "model-x", promoted=True)
    assert slot._engine_promoted_model == "model-x" and slot.model == ""
    assert not turn._engine_fallback_walk.hops and turn._engine_fallback_walk.promoted_to is None


async def _engine_promoted_the_pin(slot, session, turn) -> None:
    # A pinned slot follows the promotion: the pin is now the charge's pick.
    _engine_notice(slot, session, turn, "model-x", promoted=True)
    assert slot.model == "model-x" and not turn._engine_fallback_walk.hops


async def _refusal_replay(slot, session, turn) -> None:
    assert await chat_runner._refusal_fallback_swap(slot, session, "model-r") == "model-p"
    assert slot._refusal_fallback_primary == "model-p" and slot.model == "model-p"


async def _pin_withheld(slot, session, turn) -> None:
    # The session advertised no such model: it runs its default under the pin.
    slot.record_model_withheld(True)
    assert slot.model_withheld is True and slot.model == "model-p"


async def _picked_during_the_turn(slot, session, turn) -> None:
    # Set by hand, as the picker's deferred branch writes it mid-turn
    # (chat_api/slot_model.py): the pin moves now, the session at the turn's end.
    slot.model = "model-p"
    slot._deferred_model_switch_key = OTHER


async def _answered_through(turn, error) -> None:
    """The turn's client answers one request, with *error* on its response frame.

    The client sits under a real provider, and the turn holds the provider, as a
    dashboard turn does: the predicate walks from ``turn.client`` down to it."""
    from unittest.mock import MagicMock

    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider(work_dir=turn.work_dir)
    client = provider.client
    msg = MagicMock()
    msg.is_response_for.return_value = True
    msg.error = error
    msg.result = {"sessionId": "s-1"}
    msg.method = None
    msg.id = 7

    async def _one_message(timeout=0.0):
        return msg

    client._read_message = _one_message
    assert await client._wait_for_response(7, timeout=FALLBACK_TIMEOUT_SECS) == {"sessionId": "s-1"}
    assert turn.client is None
    turn.client = provider


async def _backend_substituted(slot, session, turn) -> None:
    # The backend's tier policy put the session on another model than its pin.
    advisory = {
        "code": -32603,
        "message": "Internal error",
        "data": {"details": 'Model "model-p" is restricted. Using model-s instead.'},
    }
    await _answered_through(turn, advisory)
    assert turn.client.client._last_substitution_model == "model-s" and slot.model == "model-p"


async def _a_clean_answer(slot, session, turn) -> None:
    # The same client, with no advisory on its answer.
    await _answered_through(turn, None)
    assert turn.client.client._last_substitution_model is None
    assert turn.client.served_model == ""


def _claude_provider(turn, pin: str):
    """A real claude provider pinned to *pin*, its session start's wire calls stubbed."""
    from unittest.mock import MagicMock

    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider(work_dir=turn.work_dir, model=pin, acp_backend=ACP_BACKEND_CLAUDE)
    # The re-seed writes the session's model into the work dir's Claude settings.
    provider.client._write_claude_local_settings = MagicMock()
    return provider


async def _claude_start(provider, answers) -> None:
    """The claude client's session start against *answers*, one per ``session/new``.

    An answer of ``None`` is the tier advisory with no session: the client records
    the substitute it names, as ``_wait_for_response`` does. The start then records
    the model the session reports, as ``AcpClient.start`` does after it."""
    client = provider.client
    pending = list(answers)

    async def _send(method, params):
        return len(pending)

    async def _wait(req_id, timeout=0.0, *, method="", expected_mcp=None):
        answer = pending.pop(0)
        if answer is None:
            client._last_substitution_model = "model-s"
            return {}
        return {"sessionId": "s-1", "models": {"currentModelId": answer, "availableModels": []}}

    client._send_request = _send
    client._wait_for_response = _wait
    response = await client._new_session_following_substitution()
    client._capture_available_models(response)
    assert response["sessionId"] == "s-1" and not pending


async def _started_on_a_substitute(slot, session, turn) -> None:
    # The claude client's start: the backend refuses the pin and offers model-s,
    # so the client starts again on model-s. That clears the substitution mark.
    provider = _claude_provider(turn, slot.model)
    await _claude_start(provider, [None, "model-s"])
    assert provider.client._last_substitution_model is None
    assert provider.served_model == "model-s" and slot.model == "model-p"
    turn.client = provider


async def _started_on_its_pin(slot, session, turn) -> None:
    # The same start with no advisory: the session reports the pin it was asked for.
    provider = _claude_provider(turn, slot.model)
    await _claude_start(provider, [slot.model])
    assert provider.served_model == "model-p"
    turn.client = provider


def _kas_provider(turn, *, set_model: str, current: str):
    """A real KAS provider over a bare session handle, as its start leaves it: the
    spelling ``set_model`` applied (``""``: none was applied) and the model the
    session's own ``model`` select reports."""
    from session_handle_helpers import bare_session_handle

    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.acp import AcpProvider

    runtime = AcpRuntime(sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)
    handle = bare_session_handle(
        "s-kas", runtime=runtime, _model=set_model, _resolved_model_id=current
    )
    handle._available_models = []
    provider = AcpProvider(work_dir=turn.work_dir, acp_backend=ACP_BACKEND_KAS)
    provider._client = AcpSessionProvider(handle, runtime)
    return provider


async def _kas_on_its_pin(slot, session, turn) -> None:
    # Set by hand, as the start leaves it: the pin applied, and the select naming it
    # in the profile form.
    turn.client = _kas_provider(turn, set_model=slot.model, current="global.vendor.model-p")
    assert turn.client.served_model == "model-p"


def _first_row_pick(backend: str) -> str:
    """The first model row the picker lists for *backend*: a real registry key."""
    return str(model_registry.display_list(model_registry_namespace(backend))[0]["model_name"])


def _another_row_pick(backend: str, pick: str, wire_of) -> str:
    """A model row the picker lists for *backend* whose id, translated by *wire_of*,
    is not *pick*'s."""
    rows = model_registry.display_list(model_registry_namespace(backend))
    return next(
        key for key in (str(row["model_name"]) for row in rows) if wire_of(key) != wire_of(pick)
    )


def _claude_wire(key: str) -> str:
    """The provider id a claude session runs for the registry key *key*."""
    return model_registry.to_provider_id(key, model_registry_namespace(ACP_BACKEND_CLAUDE))


_CLAUDE_ROW_PICK = _first_row_pick(ACP_BACKEND_CLAUDE)
_KAS_ROW_PICK = _first_row_pick(ACP_BACKEND_KAS)


async def _claude_on_its_row_pick(slot, session, turn) -> None:
    # A pin from the picker's list: the slot holds the registry key, and the session
    # runs the key's provider id. The provider is built on that id by hand, as the
    # provider factory builds it; the client's own start records it.
    wire = _claude_wire(slot.model)
    provider = _claude_provider(turn, wire)
    await _claude_start(provider, [wire])
    assert provider.served_model == wire != slot.model
    turn.client = provider


async def _kas_on_its_row_pick(slot, session, turn) -> None:
    # The same on KAS, set by hand: ``set_model`` applied the key's kiro-cli id.
    wire = model_registry.to_acp_id(slot.model)
    turn.client = _kas_provider(turn, set_model=wire, current=wire)
    assert turn.client.served_model == wire != slot.model


async def _claude_on_another_row(slot, session, turn) -> None:
    # The provider built by hand on the pick's provider id, as for y; the session
    # the client's own start adopts runs another row's provider id.
    wire = _claude_wire(slot.model)
    other = _claude_wire(_another_row_pick(ACP_BACKEND_CLAUDE, slot.model, _claude_wire))
    assert other != wire
    provider = _claude_provider(turn, wire)
    await _claude_start(provider, [other])
    assert provider.client._last_substitution_model is None
    assert provider.served_model == other
    turn.client = provider


async def _kas_on_another_row(slot, session, turn) -> None:
    # The same on KAS, set by hand: ``set_model`` applied another row's kiro-cli id.
    wire = model_registry.to_acp_id(slot.model)
    other = model_registry.to_acp_id(
        _another_row_pick(ACP_BACKEND_KAS, slot.model, model_registry.to_acp_id)
    )
    assert other != wire
    turn.client = _kas_provider(turn, set_model=other, current=other)
    assert turn.client.served_model == other


async def _routed_by_the_preview(slot, session, turn) -> None:
    # The routing hook's own baseline read, as it runs once the preview said yes for
    # a slot on auto: it latches the pre-route model on the session.
    from kiro_crew.dashboard.chat_turn.decisions_hooks import _jev_route_baseline
    from kiro_crew.llm_helpers import pick_epoch_host, route_baseline_latch

    await _answered_through(turn, None)
    _jev_route_baseline(slot, turn.client)
    assert route_baseline_latch(pick_epoch_host(turn.client)) is not None
    assert slot.model == "auto" and not slot.jev_route


async def _on_auto_and_not_routed(slot, session, turn) -> None:
    # The same provider with no latch: the preview never routed this session.
    await _answered_through(turn, None)
    assert slot.model == "auto" and not slot.jev_route


async def _routed_while_pinned(slot, session, turn) -> None:
    # Set by hand: a pinned slot that still carries the routing flag routes every turn.
    slot.jev_route = True
    assert slot.model == "model-p"


async def _routed_by_its_auto_pick(slot, session, turn) -> None:
    # Set by hand, as the "Auto (decision model)" pick writes it (model "auto").
    slot.jev_route = True


async def _its_own_pick(slot, session, turn) -> None:
    return None


@pytest.mark.parametrize(
    "charged,landed,answered,restarts",
    [
        ("model-p", "model-p", _its_own_pick, True),
        ("model-p", "model-p", _engine_hop, False),
        ("", "", _engine_promoted_earlier, False),
        ("model-x", "model-p", _engine_promoted_the_pin, False),
        ("model-p", "model-p", _refusal_replay, False),
        ("model-p", "model-p", _pin_withheld, False),
        ("model-p", "model-q", _picked_during_the_turn, False),
        ("model-p", "model-p", _backend_substituted, False),
        ("model-p", "model-p", _routed_while_pinned, False),
        ("", "auto", _routed_by_its_auto_pick, False),
        ("model-p", "model-p", _a_clean_answer, True),
        ("", "auto", _its_own_pick, True),
        ("model-p", "model-p", _started_on_a_substitute, False),
        ("model-p", "model-p", _started_on_its_pin, True),
        ("model-p", "model-p", _kas_on_its_pin, True),
        ("", "auto", _routed_by_the_preview, False),
        ("", "auto", _on_auto_and_not_routed, True),
        (_CLAUDE_ROW_PICK, _CLAUDE_ROW_PICK, _claude_on_its_row_pick, True),
        (_KAS_ROW_PICK, _KAS_ROW_PICK, _kas_on_its_row_pick, True),
        (_CLAUDE_ROW_PICK, _CLAUDE_ROW_PICK, _claude_on_another_row, False),
        (_KAS_ROW_PICK, _KAS_ROW_PICK, _kas_on_another_row, False),
    ],
    ids=[
        "g-its-own-pick-answered",
        "h-the-engine-moved-the-turn",
        "i-the-engine-promoted-the-slot",
        "j-the-engine-promoted-the-pin-in-this-turn",
        "k-the-refusal-fallback-replayed-it",
        "l-the-session-withheld-the-pin",
        "m-a-pick-made-during-the-turn",
        "n-the-backend-substituted-another-model",
        "o-a-pinned-slot-that-routes-each-turn",
        "p-a-slot-on-the-routing-pick",
        "q-a-real-client-with-no-substitution",
        "r-a-slot-on-auto-that-does-not-route",
        "s-a-claude-start-adopted-a-substitute",
        "t-a-claude-start-on-its-pin",
        "u-a-kas-session-on-its-pin",
        "w-a-slot-on-auto-the-preview-routes",
        "x-a-slot-on-auto-under-a-provider-with-no-routing",
        "y-a-claude-session-on-a-pin-from-the-picker-list",
        "z-a-kas-session-on-a-pin-from-the-picker-list",
        "aa-a-claude-session-on-another-row-than-its-pick",
        "ab-a-kas-session-on-another-row-than-its-pick",
    ],
)
@pytest.mark.asyncio
async def test_an_ok_turn_another_model_answered_restarts_nothing(
    svc, _nosleep, monkeypatch, _floor_monkeypatch, tmp_path, charged, landed, answered, restarts
):
    """The ok turn counts only if its own pick answered it, whichever way another
    model came to answer it: the engine's hop, the engine's promotion of the slot
    (now or earlier in its session), Crew's refusal fallback, a withheld pin, a pick
    made during the turn, the backend's tier substitution, a substitute the claude
    client adopted while it started the session, a session on another row of the
    picker's list than its pin, or per-turn routing (the routing flag, or the
    preview's latch on a slot on auto). Each state sits on a real slot and turn,
    left by its writer or, where its case says so, set by hand; the key would match
    without it. A real client with a clean answer, a session on its pin under any of
    the pin's spellings (a registry key from the picker's list included, which the
    session runs under the id the picker translates it to), and a slot on auto that
    does not route still restart."""
    from claude_settings_tier_helpers import empty_claude_settings_tiers

    # The claude cases start a session, which reads the host's Claude settings tiers.
    empty_claude_settings_tiers(tmp_path, _floor_monkeypatch)
    charging = _slot(tmp_path, monkeypatch, SLOT, model=charged, backend="")
    landing = _slot(tmp_path, monkeypatch, OTHER, model=landed, backend="")
    session = _Session(landed or _SERVED_DEFAULT)
    turn = _Turn(work_dir=tmp_path)
    await answered(landing, session, turn)
    assert chat_runner.road_as_configured(landing) == chat_runner.road_as_configured(charging)

    loop = await _road_down(svc, harness_model=chat_runner.road_as_configured(charging))
    armed = _record_arms(svc, monkeypatch)
    svc.notify_cycle_landed(OTHER, succeeded=True, harness_model=_landing_key(landing, turn))
    await _settle(svc)

    assert svc._loops[loop.id].active is restarts
    assert armed == ([loop.id] if restarts else [])
    await _stop_and_drain(svc)
