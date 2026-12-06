"""A default patrol the gateway stood down for failing turns comes back by itself.

A completed turn restarts a loop that stood down for failures
(``test_autonudge_standdown_resume.py``). A conductor whose only turns were its
patrol's wakes gets no such turn, so ``patrol_standdown_retry`` restarts the patrol
on the reconciler's beat, and these tests pin what it restarts and what it leaves:

* the gateway's fixed default patrol, stopped for one of the two failure
  stand-downs, with open items on its ledger, as the SAME row;
* never a loop a person stopped, a loop a bound or the subject ended, or a loop
  whose text, watch, judge or banner is not the shipped patrol's;
* never in a spin: one restart per wait, the wait doubles to a cap, and a restarted
  patrol stands down again after ONE failed cycle.

Nothing here waits on time: the schedule's clock is passed in, the timer's idle wait
is collapsed, the revival's arm is recorded instead of run, and detached work is
awaited by its task.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import logging
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import autonudge as _an
from kiro_crew import conductor_patrol
from kiro_crew import patrol_standdown_retry as retry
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
from kiro_crew.autonudge_service import firing, subject_reads
from kiro_crew.autonudge_service.model import (
    CYCLE_CAP_REASON,
    RUNTIME_BUDGET_REASON,
    NudgeAdmissionRefused,
)
from kiro_crew.dashboard import patrol_hand_back
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.testing.wait import await_until

SLOT = "chat-1-771"
PATROL_ID = "patrol-1"

#: The schedule's clock at the first pass. Any number: only differences are read.
T0 = 50_000.0
BASE = retry.RETRY_BASE_SECS

#: The streak field each stand-down reads.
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
    return tmp_path_factory.mktemp("patrol-standdown-retry")


@pytest.fixture
def svc(store_dir):
    return AutoNudgeService(base_dir=store_dir)


@pytest.fixture
def _nosleep(monkeypatch):
    """Collapse the timer's idle wait, at the seam the wait goes through."""

    async def _noop(_secs):
        return None

    monkeypatch.setattr(subject_reads, "_nap", _noop)


@pytest.fixture(autouse=True)
def _nobody_waits_on_a_person(_floor_monkeypatch):
    """The timer's person-wait read of a work-ledger watch: nothing is held here."""
    _floor_monkeypatch.setattr(firing, "_ledger_person_wait_fp", lambda _key, *_a: None)


def _patrol(reason: str = CONSECUTIVE_FAILURE_REASON, **over: Any) -> NudgeLoop:
    """The gateway's default patrol as it reads after the timer stood it down."""
    fields: dict[str, Any] = {
        "id": PATROL_ID,
        "slot_key": SLOT,
        "message": conductor_patrol.PATROL_MESSAGE,
        "idle_secs": conductor_patrol.PATROL_INTERVAL_SECS,
        "monitor": MonitorState(
            kind=conductor_patrol.PATROL_WATCH,
            target=SLOT,
            objective="review_ready",
            created_ts=1_000.0,
        ),
        "gate": True,
        "default_patrol": True,
        "active": False,
        "stopped_reason": reason,
    }
    if reason in _STREAK_FIELD:
        fields[_STREAK_FIELD[reason]] = 5
    fields.update(over)
    return NudgeLoop(**fields)


async def _with(svc: AutoNudgeService, loop: NudgeLoop) -> NudgeLoop:
    await svc.start()
    svc._loops[loop.id] = loop
    return loop


def _open_items(monkeypatch, answer: Any = True) -> list[str]:
    """Answer the ledger read with *answer* (raised when it is an exception)."""
    calls: list[str] = []

    def _read(slot_key: str) -> bool:
        calls.append(slot_key)
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    monkeypatch.setattr(firing, "_ledger_has_open_items", _read)
    return calls


def _record_arms(svc: AutoNudgeService, monkeypatch) -> list[str]:
    """Record each countdown the service arms instead of starting it."""
    armed: list[str] = []
    monkeypatch.setattr(svc, "_arm_from_deadline", lambda loop: armed.append(loop.id))
    return armed


async def _settle(svc: AutoNudgeService) -> None:
    """Await every detached write and revival that was scheduled."""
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


async def _pass(svc: AutoNudgeService, now: float) -> list[str]:
    restarted = await retry.retry_stood_down_patrols(svc, now=now)
    await _settle(svc)
    return restarted


async def _fail_one_cycle(svc: AutoNudgeService, loop_id: str) -> NudgeLoop:
    """One more failure on a running loop's streak, then the timer's own decision."""
    loop = svc._loops[loop_id]
    field = (
        "consecutive_start_failures"
        if loop.consecutive_start_failures
        else "consecutive_failed_cycles"
    )
    setattr(loop, field, getattr(loop, field) + 1)
    await svc._timer(loop)
    return svc._loops[loop_id]


def test_the_wait_doubles_from_the_base_to_the_cap():
    assert retry.RETRY_BASE_SECS == 900
    assert retry.RETRY_MAX_SECS == 3600
    assert [retry.retry_wait_secs(n) for n in (-1, 0, 1, 2, 3, 40)] == [
        900,
        900,
        1800,
        3600,
        3600,
        3600,
    ]


@pytest.mark.parametrize("reason", sorted(_STREAK_FIELD))
@pytest.mark.asyncio
async def test_a_stood_down_default_patrol_restarts_after_the_base_wait(
    svc, _nosleep, monkeypatch, reason
):
    """The outage case with nobody at the keyboard: no turn lands, the ledger has open
    items, and after the wait the patrol runs again as the row it was."""
    patrol = await _with(svc, _patrol(reason))
    reads = _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)

    assert await _pass(svc, T0) == [], "first sight only starts the wait"
    assert await _pass(svc, T0 + BASE - 1) == []
    assert svc._loops[PATROL_ID].active is False
    assert reads == [], "the ledger is not read before the wait has run out"

    assert await _pass(svc, T0 + BASE) == [PATROL_ID]

    resumed = svc._loops[PATROL_ID]
    assert resumed is patrol, "the same row, so its id and trust record are untouched"
    assert (resumed.active, resumed.stopped_reason) == (True, "")
    assert resumed.message == conductor_patrol.PATROL_MESSAGE
    assert conductor_patrol.is_fixed_patrol_payload(resumed)
    assert reads == [SLOT]
    assert armed == [PATROL_ID], "the restart arms exactly one countdown"
    await _stop_and_drain(svc)


@pytest.mark.parametrize("reason", sorted(_STREAK_FIELD))
@pytest.mark.asyncio
async def test_a_restarted_patrol_stands_down_again_after_one_failed_cycle(
    svc, _nosleep, monkeypatch, reason
):
    """Probation: the restart leaves the streak one short of the threshold that
    stopped the patrol, so an outage that has not ended costs one turn, not five."""
    await _with(svc, _patrol(reason))
    _open_items(monkeypatch)
    _record_arms(svc, monkeypatch)
    await _pass(svc, T0)
    await _pass(svc, T0 + BASE)

    resumed = svc._loops[PATROL_ID]
    streaks = (resumed.consecutive_failed_cycles, resumed.consecutive_start_failures)
    assert streaks == ((4, 0) if reason == CONSECUTIVE_FAILURE_REASON else (0, 4))

    stopped = await _fail_one_cycle(svc, PATROL_ID)

    assert (stopped.active, stopped.stopped_reason) == (False, reason)
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_an_outage_that_lasts_costs_one_restart_per_doubling_wait(svc, _nosleep, monkeypatch):
    """No spin, and two stand-downs in a row: the reconciler beats every minute, the
    outage never ends, and the patrol is restarted once per wait, 15 minutes, then 30,
    then an hour, each counted from the moment its stand-down is seen."""
    await _with(svc, _patrol())
    _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)
    beat = 60

    await _pass(svc, T0)
    for now in range(int(T0) + beat, int(T0) + BASE, beat):
        assert await _pass(svc, now) == []
    assert await _pass(svc, T0 + BASE) == [PATROL_ID]

    clock = T0 + BASE
    for wait in (1800, 3600, 3600):
        await _fail_one_cycle(svc, PATROL_ID)
        seen = clock + beat
        assert await _pass(svc, seen) == [], "the stand-down is seen; its wait starts here"
        for now in range(int(seen) + beat, int(seen) + wait, beat):
            assert await _pass(svc, now) == []
        assert svc._loops[PATROL_ID].active is False
        assert await _pass(svc, seen + wait) == [PATROL_ID]
        clock = seen + wait

    assert armed == [PATROL_ID] * 4, "four restarts across more than two and a half hours"
    await _stop_and_drain(svc)


def _patrol_on(loop_id: str, slot_key: str) -> NudgeLoop:
    """The default patrol of another conductor's chat, stood down the same way."""
    monitor = MonitorState(
        kind=conductor_patrol.PATROL_WATCH,
        target=slot_key,
        objective="review_ready",
        created_ts=1_000.0,
    )
    return _patrol(id=loop_id, slot_key=slot_key, monitor=monitor)


@pytest.mark.asyncio
async def test_one_probe_per_wait_for_the_whole_gateway(svc, _nosleep, monkeypatch):
    """Every conductor's patrol stood down in the same outage, so one restarted patrol
    is the probe for all of them: one restart per wait for the gateway, the patrol
    stood down longest first, and the wait doubles."""
    await svc.start()
    _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)
    beat = 60
    # The order the beats see them stand down, which is not the order of their ids.
    seen = [("patrol-b", "chat-1-802"), ("patrol-a", "chat-1-801"), ("patrol-c", "chat-1-803")]
    for i, (loop_id, slot_key) in enumerate(seen):
        svc._loops[loop_id] = _patrol_on(loop_id, slot_key)
        assert await _pass(svc, T0 + i * beat) == []

    clock = T0 + 2 * beat + BASE  # all three have waited out their own base
    assert await _pass(svc, clock) == ["patrol-b"]
    # The probe fails its one cycle on probation: it stood down last, so it waits
    # behind the two that have been down longer.
    await _fail_one_cycle(svc, "patrol-b")
    assert await _pass(svc, clock + beat) == []

    for wait, expected in ((1800, "patrol-a"), (3600, "patrol-c")):
        for now in range(int(clock) + 2 * beat, int(clock) + wait, beat):
            assert await _pass(svc, now) == [], f"a second restart {now - clock}s in"
        clock += wait
        assert await _pass(svc, clock) == [expected]

    assert armed == ["patrol-b", "patrol-a", "patrol-c"]
    await _stop_and_drain(svc)


_TWO = [("patrol-a", "chat-1-801"), ("patrol-b", "chat-1-802")]


async def _two_down(svc: AutoNudgeService, monkeypatch) -> tuple[list[str], float]:
    """Two default patrols stood down a beat apart, patrol-a first; the clock at which
    both have waited out their base."""
    await svc.start()
    armed = _record_arms(svc, monkeypatch)
    for i, (loop_id, slot_key) in enumerate(_TWO):
        svc._loops[loop_id] = _patrol_on(loop_id, slot_key)
        assert await _pass(svc, T0 + i * 60) == []
    return armed, T0 + 60 + BASE


@pytest.mark.asyncio
async def test_the_probes_landed_turn_ends_the_gateways_wait(svc, _nosleep, monkeypatch):
    """The probe's own turn lands: the road is back for it, so the next patrol is
    restarted on the next beat, and the gateway's wait starts over at the base
    doubling (the probe is dropped where its entry is, not left to run out)."""
    _open_items(monkeypatch)
    armed, clock = await _two_down(svc, monkeypatch)
    assert await _pass(svc, clock) == ["patrol-a"]
    svc.notify_cycle_landed("chat-1-801", succeeded=True)
    await _settle(svc)

    assert await _pass(svc, clock + 60) == ["patrol-b"]
    probe = retry._PROBES[svc]
    assert (probe.loop_id, probe.restarts, probe.due) == ("patrol-b", 1, clock + 60 + 1800)
    assert armed == ["patrol-a", "patrol-b"]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_gateway_with_no_patrol_waiting_starts_its_probes_over(svc, _nosleep, monkeypatch):
    """The probe's patrol is removed and no other waits: the probe goes with the
    schedule, so a patrol that stands down later waits only its own base and is the
    first probe of a new outage."""
    _open_items(monkeypatch)
    await svc.start()
    armed = _record_arms(svc, monkeypatch)
    svc._loops["patrol-a"] = _patrol_on("patrol-a", "chat-1-801")
    await _pass(svc, T0)
    assert await _pass(svc, T0 + BASE) == ["patrol-a"]
    svc.remove_sync("patrol-a")
    await _settle(svc)
    assert await _pass(svc, T0 + BASE + 60) == []

    later = T0 + BASE + 120
    svc._loops["patrol-b"] = _patrol_on("patrol-b", "chat-1-802")
    assert await _pass(svc, later) == []
    assert await _pass(svc, later + BASE) == ["patrol-b"], "before the old probe's wait ran out"
    assert retry._PROBES[svc].restarts == 1
    assert armed == ["patrol-a", "patrol-b"]
    await _stop_and_drain(svc)


@pytest.mark.parametrize("outcome", ["refused", "write-failed", "declined"])
@pytest.mark.asyncio
async def test_a_restart_that_did_not_happen_still_spends_the_wait(
    svc, _nosleep, monkeypatch, outcome
):
    """The oldest patrol's restart is refused, its write fails, or the service declines
    it: that was the gateway's probe for this wait, so the next patrol is not tried in
    the same pass."""
    _open_items(monkeypatch)
    armed, clock = await _two_down(svc, monkeypatch)
    real_update = svc.update

    async def _update(loop_id: str, **kwargs: Any) -> NudgeLoop | None:
        if loop_id != "patrol-a":
            return await real_update(loop_id, **kwargs)
        if outcome == "refused":
            raise NudgeAdmissionRefused("the service is shutting down")
        if outcome == "write-failed":
            raise OSError("the store did not take the write")
        return None

    monkeypatch.setattr(svc, "update", _update)

    assert await _pass(svc, clock) == []
    assert svc._loops["patrol-b"].active is False
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_patrol_with_no_open_item_hands_the_probe_to_the_next(svc, _nosleep, monkeypatch):
    """The oldest patrol's ledger has nothing open, so it is not restarted, and the next
    due patrol is the probe in the same pass."""
    armed, clock = await _two_down(svc, monkeypatch)
    monkeypatch.setattr(firing, "_ledger_has_open_items", lambda slot_key: slot_key != "chat-1-801")

    assert await _pass(svc, clock) == ["patrol-b"]
    assert svc._loops["patrol-a"].active is False
    assert armed == ["patrol-b"]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_no_open_item_restarts_nothing_and_counts_no_restart(svc, _nosleep, monkeypatch):
    """A conductor with nothing open has nothing for a patrol to read. It is looked at
    again a base wait later, and the first real restart still waits only the base."""
    await _with(svc, _patrol())
    reads = _open_items(monkeypatch, False)
    armed = _record_arms(svc, monkeypatch)

    await _pass(svc, T0)
    assert await _pass(svc, T0 + BASE) == []
    assert await _pass(svc, T0 + BASE + 60) == [], "not read again on the next beat"
    assert reads == [SLOT]
    assert svc._loops[PATROL_ID].active is False

    _open_items(monkeypatch, True)
    assert await _pass(svc, T0 + 2 * BASE - 1) == []
    assert await _pass(svc, T0 + 2 * BASE) == [PATROL_ID]
    assert retry._SCHEDULES[svc][PATROL_ID].restarts == 1
    assert armed == [PATROL_ID]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_an_unreadable_ledger_restarts_nothing(svc, _nosleep, monkeypatch):
    await _with(svc, _patrol())
    _open_items(monkeypatch, OSError("ledger unreadable"))
    armed = _record_arms(svc, monkeypatch)

    await _pass(svc, T0)
    assert await _pass(svc, T0 + BASE) == []

    stopped = svc._loops[PATROL_ID]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_patrol_a_person_stopped_is_never_restarted(svc, _nosleep, monkeypatch):
    """A person's stop is a decision, whatever the ledger holds and however long it waits."""
    await _with(svc, _patrol(MANUAL_STOP_REASON, consecutive_failed_cycles=4))
    reads = _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)

    for now in (T0, T0 + BASE, T0 + 10 * retry.RETRY_MAX_SECS):
        assert await _pass(svc, now) == []

    stopped = svc._loops[PATROL_ID]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert reads == [] and armed == []
    assert PATROL_ID not in retry._SCHEDULES.get(svc, {})
    await _stop_and_drain(svc)


@pytest.mark.parametrize("reason", sorted(_STREAK_FIELD))
@pytest.mark.asyncio
async def test_a_pause_over_a_stand_down_holds_against_the_retry(
    svc, _nosleep, monkeypatch, reason
):
    """Pause pressed on a patrol already stood down and already waiting for its
    restart: the pause route records ``manual``, and the wait is dropped with it."""
    await _with(svc, _patrol(reason))
    reads = _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)
    await _pass(svc, T0)
    assert PATROL_ID in retry._SCHEDULES[svc]

    await svc.update(PATROL_ID, active=False)

    for now in (T0 + BASE, T0 + 10 * retry.RETRY_MAX_SECS):
        assert await _pass(svc, now) == []
    stopped = svc._loops[PATROL_ID]
    assert (stopped.active, stopped.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert reads == [] and armed == []
    assert PATROL_ID not in retry._SCHEDULES[svc]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_pause_that_lands_during_the_ledger_read_wins(svc, _nosleep, monkeypatch):
    """The ledger read leaves the event loop. A stop recorded meanwhile is seen by the
    read again before the write (the lock's own check is the next test's)."""
    patrol = await _with(svc, _patrol())
    armed = _record_arms(svc, monkeypatch)

    def _read_while_a_person_pauses(_slot_key: str) -> bool:
        patrol.stopped_reason = MANUAL_STOP_REASON
        return True

    monkeypatch.setattr(firing, "_ledger_has_open_items", _read_while_a_person_pauses)
    await _pass(svc, T0)

    assert await _pass(svc, T0 + BASE) == []

    assert (patrol.active, patrol.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_pause_that_reaches_the_lock_before_the_restart_wins(svc, _nosleep, monkeypatch):
    """Every lock-free read says the patrol is stood down; a person's pause then takes
    the lock first. Only the precondition the restart hands the service sees it, on
    the live row inside the lock hold that would resume it."""
    patrol = await _with(svc, _patrol())
    _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)
    update = svc.update

    async def _pause_lands_first(loop_id: str, **kwargs: Any) -> NudgeLoop | None:
        if kwargs.get("active") is True:
            await update(loop_id, active=False)  # the pause route records "manual"
        return await update(loop_id, **kwargs)

    monkeypatch.setattr(svc, "update", _pause_lands_first)
    await _pass(svc, T0)

    assert await _pass(svc, T0 + BASE) == []

    assert (patrol.active, patrol.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert armed == []
    await _stop_and_drain(svc)


@pytest.mark.parametrize(
    "reason",
    [
        RUNTIME_BUDGET_REASON,  # the 7-day backstop
        CYCLE_CAP_REASON,
        MONITOR_TERMINAL_REASON,
        STOP_SENTINEL_REASON,
        AUTONUDGE_STOP_REASON,
        "",
        "a_reason_a_later_version_adds",
    ],
)
@pytest.mark.asyncio
async def test_no_other_stop_is_restarted(svc, _nosleep, monkeypatch, reason):
    """A spent bound, a finished subject, the patrol's own stop and an unknown reason
    each say something a retry does not answer, so each stays stopped."""
    await _with(svc, _patrol(reason))
    reads = _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)

    for now in (T0, T0 + BASE, T0 + 10 * retry.RETRY_MAX_SECS):
        assert await _pass(svc, now) == []

    stopped = svc._loops[PATROL_ID]
    assert (stopped.active, stopped.stopped_reason) == (False, reason)
    assert reads == [] and armed == []
    await _stop_and_drain(svc)


def _other_monitor(**over: Any) -> MonitorState:
    fields: dict[str, Any] = {
        "kind": conductor_patrol.PATROL_WATCH,
        "target": SLOT,
        "objective": "review_ready",
        "created_ts": 1_000.0,
    }
    fields.update(over)
    return MonitorState(**fields)


@pytest.mark.parametrize(
    "over",
    [
        {"default_patrol": False},  # the conductor's own ledger loop
        {"message": "my own patrol text"},  # the default, revised: the tag is kept
        {"judge": {"ending": "all items are merged"}},  # a custom loop with a judge
        {"banner": "my banner"},
        {"gate": False},
        {"monitor": None},
        {"monitor": _other_monitor(kind="github_pull_request")},
        {"monitor": _other_monitor(wake_instructions="also do this")},
    ],
    ids=[
        "untagged",
        "revised-text",
        "judge",
        "banner",
        "ungated",
        "no-watch",
        "another-watch",
        "wake-instructions",
    ],
)
@pytest.mark.asyncio
async def test_a_loop_that_is_not_the_shipped_patrol_is_never_restarted(
    svc, _nosleep, monkeypatch, over
):
    """Only the gateway's own payload comes back by itself. A loop an agent wrote, or
    a default patrol an agent revised, waits for a completed turn like any other."""
    loop = await _with(svc, _patrol(**over))
    assert not conductor_patrol.is_fixed_patrol_payload(loop)
    reads = _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)

    for now in (T0, T0 + BASE, T0 + 10 * retry.RETRY_MAX_SECS):
        assert await _pass(svc, now) == []

    stopped = svc._loops[PATROL_ID]
    assert (stopped.active, stopped.stopped_reason) == (False, CONSECUTIVE_FAILURE_REASON)
    assert reads == [] and armed == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_landed_turn_restarts_at_once_and_the_wait_starts_over(svc, _nosleep, monkeypatch):
    """The model road came back and a turn completed: the existing restart runs, the
    retry's place for the patrol is dropped, and a later stand-down waits the base."""
    await _with(svc, _patrol())
    _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)
    await _pass(svc, T0)
    await _pass(svc, T0 + BASE)
    await _fail_one_cycle(svc, PATROL_ID)
    await _pass(svc, T0 + BASE + 60)
    assert retry._SCHEDULES[svc][PATROL_ID].restarts == 1

    svc.notify_cycle_landed(SLOT, succeeded=True)
    await _settle(svc)
    resumed = svc._loops[PATROL_ID]
    assert resumed.active is True
    assert (resumed.consecutive_failed_cycles, resumed.consecutive_start_failures) == (0, 0)
    assert await _pass(svc, T0 + BASE + 120) == []
    assert PATROL_ID not in retry._SCHEDULES[svc]

    resumed.consecutive_failed_cycles = 5
    await svc._timer(resumed)
    later = T0 + 7_000
    assert await _pass(svc, later) == []
    assert await _pass(svc, later + BASE - 1) == []
    assert await _pass(svc, later + BASE) == [PATROL_ID]
    assert armed == [PATROL_ID] * 3
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_restart_arms_no_loop_and_writes_no_trust_record(svc, _nosleep, monkeypatch):
    """The restart is a resume of the stored row. It never goes through the arm
    authorizer and never writes the record a wake's ``crew=`` admission reads."""
    from kiro_crew import autonudge_authz, autonudge_selfarm

    def _never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a patrol restart reached an arm or a trust-record writer")

    monkeypatch.setattr(autonudge_authz, "authorize_and_add_nudge", _never)
    monkeypatch.setattr(autonudge_authz, "record_self_arm", _never)
    monkeypatch.setattr(autonudge_selfarm, "record_self_arm", _never)
    monkeypatch.setattr(autonudge_selfarm, "record_owner_patrol", _never)
    monkeypatch.setattr(svc, "add", _never)
    await _with(svc, _patrol())
    _open_items(monkeypatch)
    _record_arms(svc, monkeypatch)

    await _pass(svc, T0)

    assert await _pass(svc, T0 + BASE) == [PATROL_ID]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_beat_starts_one_pass_and_does_not_double_it(svc, _nosleep, monkeypatch):
    """The reconciler's entry: synchronous, one detached pass while a patrol is due,
    supervised like every other detached write."""
    await _with(svc, _patrol())
    _open_items(monkeypatch)
    armed = _record_arms(svc, monkeypatch)

    retry.schedule_pass(svc, now=T0)
    assert not svc._inflight_adds, "nothing is due at first sight"

    retry.schedule_pass(svc, now=T0 + BASE)
    retry.schedule_pass(svc, now=T0 + BASE)
    assert len(svc._inflight_adds) == 1
    await _settle(svc)

    assert svc._loops[PATROL_ID].active is True
    assert armed == [PATROL_ID]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_beat_survives_a_failing_schedule_read(svc, monkeypatch, caplog):
    def _boom(_svc: Any, _now: float) -> list[NudgeLoop]:
        raise RuntimeError("schedule read failed")

    monkeypatch.setattr(retry, "due_patrols", _boom)
    caplog.set_level(logging.ERROR, logger="kiro_crew.autonudge")

    assert retry.schedule_pass(svc, now=T0) is None

    assert not svc._inflight_adds
    assert [r.getMessage() for r in caplog.records if r.name == "kiro_crew.autonudge"] == [
        "AutoNudge: stood-down patrol retry could not be scheduled"
    ]


@pytest.mark.asyncio
async def test_the_reconciler_beat_runs_the_retry_after_its_own_pass(svc, monkeypatch):
    ev_loop = asyncio.get_running_loop()
    real_call_later = ev_loop.call_later

    def _beat_now(delay, callback, *args):
        if callback is _an._resolve_beat:
            delay = 0
        return real_call_later(delay, callback, *args)

    monkeypatch.setattr(ev_loop, "call_later", _beat_now)
    order: list[str] = []
    called = asyncio.Event()
    monkeypatch.setattr(svc, "_reconcile_once", lambda: order.append("reconcile"))

    def _schedule(service: Any, **_kw: Any) -> None:
        assert service is svc
        order.append("retry")
        called.set()

    monkeypatch.setattr(retry, "schedule_pass", _schedule)
    task = asyncio.create_task(svc._reconcile_forever())
    try:
        await await_until(called, what="the stood-down patrol retry on the reconciler beat")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert order[:2] == ["reconcile", "retry"]


#: Names that write the trust record a wake's ``crew=`` admission reads, attest a
#: caller, or mark a turn as the session's own arm.
_TRUST_WRITERS = frozenset(
    {
        "record_owner_patrol",
        "record_self_arm",
        "_record_owner_dispatch",
        "ensure_patrol",
        "attested_caller",
        "attested_caller_slot",
        "attested_caller_slot_key",
        "initiator_slot_key",
    }
)


def _names_used(path: str) -> set[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            used.add(node.arg)
        elif isinstance(node, ast.alias):
            used.add(node.name.rsplit(".", 1)[-1])
    return used


@pytest.mark.parametrize("module", [retry, patrol_hand_back], ids=["retry", "hand-back"])
def test_the_new_code_names_no_trust_record_writer(module):
    """Who may use ``crew=`` does not widen: neither new module can write the owner
    record, attest a caller or pass a self-arm mark, because it names none of them."""
    # shortcut: a scan of names in source text, so a writer reached through a renamed
    # helper passes it; the runtime pins (writers patched to raise or record) hold the
    # property. Upgrade to a call-graph check if a module gains such a helper.
    used = _names_used(module.__file__)
    assert "is_fixed_patrol_payload" in used, "the scan reads the module's names"
    assert used & _TRUST_WRITERS == set()
