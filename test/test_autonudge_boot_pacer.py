"""``BootPacer``: the starts of a restore are released one at a time.

The gap follows two readings of the host: memory (short while ample, up to the
tight gap while tight, sooner once it recovers, none at all while critical until it
reads ample again) and load per CPU (up to the loaded gap while busy). Conductors'
entries go ahead of the rest. Past the restore's bound the readings are not read
and the rest drain two seconds apart. Nothing is dropped, and an entry that leaves
the queue lets the ones behind it move up. A fake clock stands in for time: every
sleep the pacer takes advances it, so the release times below are exact and nothing
really waits.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.autonudge_service import boot_pacer
from kiro_crew.autonudge_service.boot_pacer import (
    BOOT_LOAD_PER_CPU_BUSY,
    BOOT_WAKE_DRAIN_GAP_SECS,
    BOOT_WAKE_GAP_SECS,
    BOOT_WAKE_LOADED_GAP_SECS,
    BOOT_WAKE_MAX_HOLD_SECS,
    BOOT_WAKE_TIGHT_GAP_SECS,
    BootPacer,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

#: The bound the suite's conftest sets to 0 for every other test.
RESTORE_BOUND = 900.0


@pytest.fixture(autouse=True)
def _restore_bound(_floor_monkeypatch):
    """These tests are about the restore: its bound is the real one."""
    _floor_monkeypatch.setattr(
        boot_pacer, "BOOT_RESTORE_BOUND_SECS", RESTORE_BOUND
    )  # flake-ok: the restore's bound is the subject here, set back to its real value


class _Clock:
    """The pacer's clock and its sleep: a sleep advances the clock and yields once."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, secs: float) -> None:
        self.now += secs
        await asyncio.sleep(0)


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


def _postures(clock: _Clock, schedule: "list[tuple[float, str]]"):
    """A reader that answers the last posture whose start time has passed."""

    async def _read() -> str:
        current = schedule[0][1]
        for start, posture in schedule:
            if clock.now >= start:
                current = posture
        return current

    return _read


def _loads(clock: _Clock, schedule: "list[tuple[float, float | None]]"):
    """A load reader on the same shape as :func:`_postures`."""

    async def _read() -> float | None:
        current = schedule[0][1]
        for start, load in schedule:
            if clock.now >= start:
                current = load
        return current

    return _read


def _pacer(clock: _Clock, postures, loads=None) -> BootPacer:
    return BootPacer(
        _postures(clock, postures),
        read_load=_loads(clock, loads or [(0.0, 0.2)]),
        clock=clock,
        sleep=clock.sleep,
    )


async def _release_times(pacer: BootPacer, clock: _Clock, ids: "list[str]") -> "list[float]":
    released: dict[str, float] = {}

    async def _one(loop_id: str) -> None:
        await pacer.wait_turn(loop_id)
        released[loop_id] = clock.now

    pacer.queue(ids)
    await await_until(asyncio.gather(*(_one(i) for i in ids)), what="every release")
    return [released[i] for i in ids]


def test_an_ample_calm_host_spaces_releases_by_the_gap(clock):
    """Ten seconds apart: one harness and its MCP servers settle before the next."""
    pacer = _pacer(clock, [(0.0, "ample")])
    ids = [f"loop-{n}" for n in range(12)]
    times = asyncio.run(_release_times(pacer, clock, ids))
    assert BOOT_WAKE_GAP_SECS == 10.0
    assert times == [n * BOOT_WAKE_GAP_SECS for n in range(12)], "in order, one gap apart"


def test_a_busy_host_holds_up_to_the_loaded_gap_then_goes_back_to_the_gap(clock):
    """Load at or over one per CPU holds the head; once it falls the gap is the calm one."""
    busy = BOOT_LOAD_PER_CPU_BUSY + 0.5
    calm_at = 2 * BOOT_WAKE_LOADED_GAP_SECS + 30.0
    pacer = _pacer(clock, [(0.0, "ample")], loads=[(0.0, busy), (calm_at, 0.3)])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b", "c", "d", "e"]))
    assert times[:3] == [0.0, BOOT_WAKE_LOADED_GAP_SECS, 2 * BOOT_WAKE_LOADED_GAP_SECS]
    assert times[3] == calm_at, "released the second the load fell, the calm gap long past"
    assert times[4] == calm_at + BOOT_WAKE_GAP_SECS


def test_a_host_with_no_load_reading_paces_on_memory_alone(clock):
    pacer = _pacer(clock, [(0.0, "ample")], loads=[(0.0, None)])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b", "c"]))
    assert times == [0.0, BOOT_WAKE_GAP_SECS, 2 * BOOT_WAKE_GAP_SECS]


def test_a_tight_host_spaces_releases_by_the_tight_gap(clock):
    pacer = _pacer(clock, [(0.0, "tight")])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b", "c"]))
    assert times == [0.0, BOOT_WAKE_TIGHT_GAP_SECS, 2 * BOOT_WAKE_TIGHT_GAP_SECS]


def test_a_tight_host_that_recovers_goes_back_to_the_short_gap(clock):
    pacer = _pacer(clock, [(0.0, "tight"), (15.0, "ample")])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b", "c"]))
    assert times[0] == 0.0
    assert 15.0 <= times[1] < BOOT_WAKE_TIGHT_GAP_SECS, "released when the host recovered"
    assert times[2] == times[1] + BOOT_WAKE_GAP_SECS


def test_a_critical_host_holds_until_it_reads_ample_not_merely_tight(clock):
    schedule = [(0.0, "critical"), (100.0, "tight"), (200.0, "ample")]
    pacer = _pacer(clock, schedule)
    times = asyncio.run(_release_times(pacer, clock, ["a", "b"]))
    assert times[0] >= 200.0, "even the first loop waits out a critical host"
    assert times[1] == times[0] + BOOT_WAKE_GAP_SECS


def test_an_unknown_posture_paces_like_tight(clock):
    pacer = _pacer(clock, [(0.0, "unknown")])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b"]))
    assert times == [0.0, BOOT_WAKE_TIGHT_GAP_SECS]


def test_a_loop_that_leaves_the_queue_lets_the_next_move_up(clock):
    """A cancelled waiter (a user turn, a stop) is forgotten; nothing behind it is lost."""

    async def _drive() -> "dict[str, float]":
        pacer = _pacer(clock, [(0.0, "tight")])
        pacer.queue(["a", "b", "c"])
        released: dict[str, float] = {}

        async def _one(loop_id: str) -> None:
            await pacer.wait_turn(loop_id)
            released[loop_id] = clock.now

        first = asyncio.ensure_future(_one("a"))
        second = asyncio.ensure_future(_one("b"))
        third = asyncio.ensure_future(_one("c"))
        await await_until(first, what="the first release")
        second.cancel()
        await await_until(third, what="the third release")
        assert second.cancelled()
        assert not pacer.queued("b")
        return released

    released = asyncio.run(_drive())
    assert set(released) == {"a", "c"}
    assert released["c"] == BOOT_WAKE_TIGHT_GAP_SECS


def test_a_loop_never_queued_is_not_held(clock):
    async def _never() -> str:
        raise AssertionError("an unqueued loop reads no posture")

    pacer = BootPacer(_never, clock=clock, sleep=clock.sleep)

    async def _drive() -> None:
        await await_until(asyncio.ensure_future(pacer.wait_turn("x")), what="an unqueued turn")

    asyncio.run(_drive())
    assert clock.now == 0.0


def test_a_host_that_stays_critical_still_releases_each_loop_after_the_longest_hold(clock):
    """A critical host slows the boot wakes down; it never stops them."""
    pacer = _pacer(clock, [(0.0, "critical")])
    times = asyncio.run(_release_times(pacer, clock, ["a", "b"]))
    assert times == [BOOT_WAKE_MAX_HOLD_SECS, 2 * BOOT_WAKE_MAX_HOLD_SECS]


def test_the_restore_bound_releases_the_rest_two_seconds_apart(clock):
    """Past the bound the readings are not read: entry k goes by the bound plus k gaps.

    The host stays critical and busy the whole time, so before the bound each entry
    waits the longest hold; at the bound the rest drain at the drain gap.
    """
    reads: list[float] = []

    async def _critical() -> str:
        reads.append(clock.now)
        return "critical"

    pacer = BootPacer(
        _critical, read_load=_loads(clock, [(0.0, 9.0)]), clock=clock, sleep=clock.sleep
    )
    pacer.open_restore()
    ids = [f"e{n}" for n in range(8)]
    times = asyncio.run(_release_times(pacer, clock, ids))
    held = [t for t in times if t < RESTORE_BOUND]
    assert held == [BOOT_WAKE_MAX_HOLD_SECS * (n + 1) for n in range(len(held))]
    after = [t for t in times if t >= RESTORE_BOUND]
    assert after, "precondition: some entries are still queued at the bound"
    for k, t in enumerate(after):
        assert t <= RESTORE_BOUND + (k + 1) * BOOT_WAKE_DRAIN_GAP_SECS
    assert all(r < RESTORE_BOUND for r in reads), "past the bound nothing is read"
    assert not pacer.restoring()


def test_conductors_go_first_in_the_order_they_came(clock):
    """A conductor's entry goes ahead of every other one still waiting, behind
    the conductors queued before it; never ahead of the head being released."""
    pacer = _pacer(clock, [(0.0, "ample")])
    pacer.queue(["w1", "w2"])
    pacer.queue(["c1"], first=True)
    pacer.queue(["w3"])
    pacer.queue(["c2"], first=True)
    assert pacer.waiting() == ["w1", "c1", "c2", "w2", "w3"]


def test_the_restore_is_open_for_its_bound_from_its_first_opening(clock):
    pacer = _pacer(clock, [(0.0, "ample")])
    assert not pacer.restoring(), "nothing opened it yet"
    pacer.open_restore()
    clock.now = 400.0
    pacer.open_restore()
    assert pacer.restoring()
    clock.now = RESTORE_BOUND
    assert not pacer.restoring(), "a second opening does not extend it"


def test_a_waiter_behind_a_head_that_never_moves_gives_up_on_it_past_the_bound(clock, monkeypatch):
    """Every waiter, not only the head, is bounded: a head no one waits on is dropped."""
    monkeypatch.setattr(boot_pacer, "BOOT_STUCK_HEAD_SECS", 0.0, raising=False)
    pacer = _pacer(clock, [(0.0, "ample")])
    pacer.open_restore()
    pacer.queue(["nobody"])
    clock.now = RESTORE_BOUND

    async def _drive() -> None:
        await asyncio.wait_for(pacer.take_turn("b"), FALLBACK_TIMEOUT_SECS)

    asyncio.run(_drive())
    assert pacer.waiting() == [], "the stuck head and the waiter behind it are both gone"


@pytest.mark.parametrize(
    ("reported", "probed", "expected"),
    [
        ("ample", "ample", "ample"),
        ("tight", "tight", "tight"),
        ("critical", "critical", "critical"),
        # A container limit out of view reports unknown; the pacing still reads ample.
        ("unknown", "ample", "ample"),
        (None, None, "unknown"),
    ],
)
def test_the_host_posture_is_the_memory_probe_alone(monkeypatch, reported, probed, expected):
    """The gateway's disk sample is not read, so a full temp disk holds nothing back."""
    from types import SimpleNamespace

    from kiro_crew import resource_status
    from kiro_crew.notifications import resource_pressure

    def _probe(cfg=None):
        if probed is None:
            raise OSError("probe failed")
        return SimpleNamespace(posture=reported, decision_posture=probed)

    monkeypatch.setattr(resource_status, "probe", _probe)
    monkeypatch.setattr(resource_pressure, "_current_posture", ("critical", "temp disk 1% free"))
    assert asyncio.run(boot_pacer.probe_host_posture()) == expected


def test_the_host_load_is_the_one_minute_average_per_cpu(monkeypatch):
    import os

    monkeypatch.setattr(os, "getloadavg", lambda: (12.0, 1.0, 1.0))
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert asyncio.run(boot_pacer.probe_host_load()) == 1.5

    def _none():
        raise OSError("no load average")

    monkeypatch.setattr(os, "getloadavg", _none)
    assert asyncio.run(boot_pacer.probe_host_load()) is None
