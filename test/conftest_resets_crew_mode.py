"""Per-test resets of process-global ``kiro_crew.crew_mode`` and Bot abilities read state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_crew_mode_conductor(_floor_monkeypatch):
    """Every test starts on the shipped conductor, with no configured name marked unusable.

    ``crew_mode.remember`` keeps the ``agent.crew_mode_agent``, the
    ``agent.crew_mode_extra_agents`` and whether the read behind them FAILED
    (``_configured_degraded``) of every config a reader is handed, and the migration
    records an unusable configured name in ``_unusable`` and each extra's usability in
    ``_extra_usable``. All five are module values, so a test that resolves a custom
    conductor, or an extra agent, would otherwise move the Crew Mode lock of whichever
    test runs next on the worker onto that name -- and one that remembered a torn read
    would leave the next test's migration pass holding off and moving nothing
    (``crew_mode_migration._config_unread``). Reset only when the module is already
    imported.
    """
    module = sys.modules.get("kiro_crew.crew_mode")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_configured", module.DEFAULT_CREW_MODE_AGENT)
        _floor_monkeypatch.setattr(module, "_unusable", {})
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_configured_extras", (), raising=False)
        _floor_monkeypatch.setattr(module, "_extra_usable", {}, raising=False)
        _floor_monkeypatch.setattr(module, "_configured_degraded", False, raising=False)


@per_test_guard
def _fresh_capability_reads(_floor_monkeypatch):
    """Every test starts with no Bot's capability read counted as in flight.

    ``_bounded_read`` answers a Bot with too many reads not yet done without
    reading again, so held reads a test releases at its end would refuse the next
    test's read of the same Bot until their threads have returned.
    """
    module = sys.modules.get("kiro_crew.dashboard.handlers._bounded_read")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_in_flight", {}, raising=False)
