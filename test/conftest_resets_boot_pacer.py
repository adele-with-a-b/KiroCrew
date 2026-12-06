"""Per-test pins of the ``kiro_crew.autonudge_service.boot_pacer`` readings and restore.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _boot_pacer_reads_an_ample_host(_floor_monkeypatch):
    """The autonudge boot pacer never waits on this runner's memory.

    ``AutoNudgeService.start()`` releases the loops due at boot through
    ``boot_pacer.BootPacer``, which reads the live host posture and holds the queue
    while it is critical. A runner short of memory would then stall every test that
    starts a service with an overdue loop. Pinned to ``ample`` here; a test about the
    pacing passes its own reader to ``BootPacer``. Every tick also asks
    ``memory_hold.read_admission`` and is held while memory is critical, so that
    reader admits here too; a test about the hold sets its own.

    The pacer also reads this runner's load, which says nothing about the test:
    pinned to "no signal". And the restore a service's start opens is over from
    its first second (``BOOT_RESTORE_BOUND_SECS`` 0): the loops due at boot drain
    two seconds apart, as they did before the restore existed, and no peer message,
    late first wake, resumed chat or consolidation pass waits on it. A test about
    the restore sets the bound back. Every test starts with no process pacer
    (``kiro_crew.boot_restore``), so none inherits another's queue.
    """
    from kiro_crew import boot_restore
    from kiro_crew.autonudge_service import boot_pacer, memory_hold

    async def _ample() -> str:
        return "ample"

    async def _no_load() -> None:
        return None

    async def _admitted() -> tuple[bool, str]:
        return True, ""

    _floor_monkeypatch.setattr(boot_pacer, "read_host_posture", _ample)
    _floor_monkeypatch.setattr(boot_pacer, "read_host_load", _no_load)
    _floor_monkeypatch.setattr(boot_pacer, "BOOT_RESTORE_BOUND_SECS", 0.0)
    _floor_monkeypatch.setattr(boot_restore, "_PACER", None)
    _floor_monkeypatch.setattr(memory_hold, "read_admission", _admitted)
