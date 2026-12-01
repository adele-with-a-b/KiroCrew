"""A restart that catches the gateway's default patrol mid-cycle leaves it running.

The load holds every loop whose cycle claim it finds unresolved: the claim reaches disk
before the turn, so nobody can say whether the reader already got that turn
(``test_autonudge_cycle_claim.py``). The gateway's default work-ledger patrol is the
one exception: its turn is the fixed "read your board" text, and a conductor without
it gets no wake at all. These tests pin that exception and its edges:

* the fixed patrol, active when the claim was written, is active after the load with
  the claim charged, armed for its boot tick, and its next cycle goes out;
* a loop carrying any other prompt, and a patrol a person paused, are held as every
  loop is;
* a patrol whose resumed cycle is interrupted again, with no cycle landed between, is
  held too, so a cycle that takes the gateway down cannot loop for ever.

Every store is written by the test; the mid-delivery store is the bytes on disk
while the fire callback runs. No clock, no sleep: every await is bounded by name.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import conductor_patrol
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service.store import PATROL_RESUMED_KEY, LoopStore
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.testing.wait import finished

SLOT = "chat-1-881"
PATROL_ID = "patrol-881"
#: The count the store holds, and the cycle the restart caught in delivery.
SPENT = 3
CLAIMED = SPENT + 1

_HELD_LINE = (
    f"AutoNudge: loop '{PATROL_ID}' was interrupted mid-delivery on cycle {CLAIMED} — it is "
    "owed, not spent, and is held stopped until re-activated"
)


def _patrol(**over: Any) -> NudgeLoop:
    """The gateway's default patrol as ``ensure_patrol`` arms it, running."""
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
        "active": True,
        "cycle_count": SPENT,
        "created_ts": 1_000.0,
        "last_fire_ts": 1_500.0,
        "next_due_ts": 1_800.0,
    }
    fields.update(over)
    return NudgeLoop(**fields)


def _write_store(base: Path, loop: NudgeLoop, **disk_only: Any) -> None:
    """Write *loop* as the store holds it, with the disk-only claim keys given."""
    row = LoopStore.serialize_loop(loop)
    row.update(disk_only)
    (base / "autonudge.json").write_text(
        json.dumps({"version": 1, "loops": [row]}), encoding="utf-8"
    )


def _row(base: Path) -> dict[str, Any]:
    return json.loads((base / "autonudge.json").read_text(encoding="utf-8"))["loops"][0]


def _loaded(base: Path, on_fire: Any = None) -> AutoNudgeService:
    svc = AutoNudgeService(base_dir=base, on_fire=on_fire)
    svc._load()
    return svc


def _store_while_delivering(base: Path, fired: list[str], snapshots: list[str]) -> Any:
    """A fire callback that keeps the store bytes as they are during delivery."""

    async def _on_fire(loop: NudgeLoop) -> bool:
        fired.append(loop.id)
        snapshots.append((base / "autonudge.json").read_text(encoding="utf-8"))
        return True

    return _on_fire


class TestTheDefaultPatrolRunsAgainAfterARestartMidCycle:
    @pytest.mark.asyncio
    async def test_it_is_active_after_the_load_and_its_next_cycle_goes_out(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
        _write_store(tmp_path, _patrol(), inflight_cycle=CLAIMED)
        fired: list[str] = []
        svc = AutoNudgeService(
            base_dir=tmp_path, on_fire=_store_while_delivering(tmp_path, fired, [])
        )
        armed: list[tuple[str, float | None]] = []
        monkeypatch.setattr(
            svc, "_arm_timer", lambda loop, delay=None: armed.append((loop.id, delay))
        )
        try:
            await finished(svc.start(), "the service start")
            loop = svc._loops[PATROL_ID]
            assert (loop.active, loop.stopped_reason) == (True, ""), (
                "the patrol a restart caught mid-cycle was held stopped, so its "
                f"conductor gets no wake: {loop.active=} {loop.stopped_reason=}"
            )
            # Charged as a resume charges it, so nothing is owed any more.
            assert loop.cycle_count == CLAIMED
            assert PATROL_ID not in svc._store.unreconciled_claim
            # The boot replay tick every running work-ledger loop gets: at once.
            assert armed == [(PATROL_ID, 0.0)]
            row = _row(tmp_path)
            assert "inflight_cycle" not in row, row
            assert (row["active"], row["cycle_count"], row[PATROL_RESUMED_KEY]) == (
                True,
                CLAIMED,
                CLAIMED,
            )

            await finished(svc._run_fire_cycle(loop), "the patrol's next cycle")
            assert fired == [PATROL_ID]
            assert loop.cycle_count == CLAIMED + 1
        finally:
            svc.stop()
        # A landed cycle ends the bound's hold on it: the marker is gone from disk.
        assert PATROL_RESUMED_KEY not in _row(tmp_path)

    @pytest.mark.asyncio
    async def test_a_resume_is_logged_as_kept_running(self, tmp_path, caplog) -> None:
        _write_store(tmp_path, _patrol(), inflight_cycle=CLAIMED)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
            svc = _loaded(tmp_path)
        svc.stop()
        lines = [r.getMessage() for r in caplog.records]
        assert _HELD_LINE not in lines, lines
        assert any("default patrol" in m and "kept running" in m for m in lines), lines


class TestEveryOtherLoopIsHeld:
    @pytest.mark.parametrize(
        "own",
        [
            {"message": "watch my build and tell me when it is green"},
            {"default_patrol": False},
            {"banner": "build watch"},
            {"gate": False},
            {"judge": {"wake_when": "a reviewer asks for changes"}},
            {
                "monitor": MonitorState(
                    kind=conductor_patrol.PATROL_WATCH,
                    target=SLOT,
                    objective="review_ready",
                    created_ts=1_000.0,
                    wake_instructions="also run the release checklist",
                )
            },
        ],
        ids=["own-message", "untagged", "banner", "ungated", "judge", "wake-instructions"],
    )
    def test_a_loop_with_its_own_prompt_and_the_same_claim_is_held(
        self, tmp_path, caplog, own: dict[str, Any]
    ) -> None:
        _write_store(tmp_path, _patrol(**own), inflight_cycle=CLAIMED)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
            svc = _loaded(tmp_path)
        try:
            loop = svc._loops[PATROL_ID]
            assert (loop.active, loop.stopped_reason, loop.cycle_count) == (
                False,
                "interrupted_cycle",
                SPENT,
            )
            assert svc._store.unreconciled_claim.get(PATROL_ID) == CLAIMED
            assert PATROL_ID not in svc._store.patrol_resumed
        finally:
            svc.stop()
        assert _HELD_LINE in [r.getMessage() for r in caplog.records]

    @pytest.mark.parametrize("reason", ["manual", "user_stop", "autonudge_stop"])
    def test_a_patrol_a_person_paused_mid_cycle_stays_paused_with_its_reason(
        self, tmp_path, reason: str
    ) -> None:
        _write_store(
            tmp_path,
            _patrol(active=False, stopped_reason=reason, next_due_ts=0.0),
            inflight_cycle=CLAIMED,
        )
        svc = _loaded(tmp_path)
        try:
            loop = svc._loops[PATROL_ID]
            assert (loop.active, loop.stopped_reason, loop.cycle_count) == (False, reason, SPENT)
            assert svc._store.unreconciled_claim.get(PATROL_ID) == CLAIMED
            assert PATROL_ID not in svc._store.patrol_resumed
        finally:
            svc.stop()


class TestARestartLoopIsBounded:
    @staticmethod
    async def _resume_then_crash_in_delivery(base: Path) -> dict[str, Any]:
        """Load the interrupted patrol, then keep the store as it is mid-next-cycle."""
        fired: list[str] = []
        snapshots: list[str] = []
        svc = _loaded(base, on_fire=_store_while_delivering(base, fired, snapshots))
        try:
            loop = svc._loops[PATROL_ID]
            assert loop.active, "the first interrupted load must keep the patrol running"
            await finished(svc._persist_locked(), "the load's repair write")
            await finished(svc._run_fire_cycle(loop), "the resumed cycle")
        finally:
            svc.stop()
        assert fired == [PATROL_ID]
        # The gateway died inside that delivery: put the mid-delivery bytes back.
        (base / "autonudge.json").write_text(snapshots[0], encoding="utf-8")
        return _row(base)

    @pytest.mark.asyncio
    async def test_a_patrol_whose_resumed_cycle_is_interrupted_too_is_held(self, tmp_path) -> None:
        _write_store(tmp_path, _patrol(), inflight_cycle=CLAIMED)
        row = await self._resume_then_crash_in_delivery(tmp_path)
        assert (row["cycle_count"], row["inflight_cycle"], row[PATROL_RESUMED_KEY]) == (
            CLAIMED,
            CLAIMED + 1,
            CLAIMED,
        )

        svc = _loaded(tmp_path)
        try:
            loop = svc._loops[PATROL_ID]
            assert (loop.active, loop.stopped_reason, loop.cycle_count) == (
                False,
                "interrupted_cycle",
                CLAIMED,
            ), "a patrol interrupted on two loads in a row came back again"
            assert svc._store.unreconciled_claim.get(PATROL_ID) == CLAIMED + 1
            assert PATROL_ID not in svc._store.patrol_resumed
        finally:
            svc.stop()

    @pytest.mark.asyncio
    async def test_a_landed_cycle_between_two_interruptions_resumes_it_again(
        self, tmp_path
    ) -> None:
        _write_store(tmp_path, _patrol(), inflight_cycle=CLAIMED)
        fired: list[str] = []
        snapshots: list[str] = []
        svc = _loaded(tmp_path, on_fire=_store_while_delivering(tmp_path, fired, snapshots))
        try:
            loop = svc._loops[PATROL_ID]
            await finished(svc._persist_locked(), "the load's repair write")
            await finished(svc._run_fire_cycle(loop), "a cycle that lands")
            await finished(svc._run_fire_cycle(loop), "the cycle the next restart catches")
        finally:
            svc.stop()
        assert fired == [PATROL_ID, PATROL_ID]
        (tmp_path / "autonudge.json").write_text(snapshots[1], encoding="utf-8")
        assert PATROL_RESUMED_KEY not in _row(tmp_path)

        again = _loaded(tmp_path)
        try:
            loop = again._loops[PATROL_ID]
            assert (loop.active, loop.stopped_reason, loop.cycle_count) == (
                True,
                "",
                CLAIMED + 2,
            )
            assert again._store.patrol_resumed == {PATROL_ID: CLAIMED + 2}
        finally:
            again.stop()

    @pytest.mark.parametrize(
        ("marker", "held"),
        [
            (SPENT, True),
            (SPENT - 1, False),
            (str(SPENT), False),
            (float(SPENT), False),
            (None, False),
        ],
    )
    def test_only_an_int_equal_to_the_count_holds(self, tmp_path, marker: Any, held: bool) -> None:
        """A hand-edited marker reads as absent: that load resumes and writes its own."""
        _write_store(tmp_path, _patrol(), inflight_cycle=CLAIMED, **{PATROL_RESUMED_KEY: marker})
        svc = _loaded(tmp_path)
        try:
            assert svc._loops[PATROL_ID].active is not held
        finally:
            svc.stop()

    def test_a_stored_true_is_not_the_count_one(self, tmp_path) -> None:
        """``isinstance(True, int)`` is true, so a stored boolean must not read as 1."""
        _write_store(
            tmp_path, _patrol(cycle_count=1), inflight_cycle=2, **{PATROL_RESUMED_KEY: True}
        )
        svc = _loaded(tmp_path)
        try:
            assert svc._loops[PATROL_ID].active
        finally:
            svc.stop()
