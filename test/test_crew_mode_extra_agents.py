"""Conductor mode on an agent beside the configured one: ``agent.crew_mode_extra_agents``.

The setting names agent templates that run conductor mode as well as
``agent.crew_mode_agent`` does. What is pinned here:

* a chat on a usable extra is stamped, runs Crew Mode and is a Conductor slot, while
  an empty list leaves the conductor set exactly the shipped templates, the configured
  agent and its aliases;
* an extra counts only while the migration's usability check stands at usable, so a
  typo and a name that is only a crewmate's are ignored, and a template installed
  later is picked up on a later pass without a config edit;
* a check answers one of three ways, and only a definite no is recorded as a no: a
  check that got no answer (a config read that raised, a resolve that raised, one that
  outran its bound) records nothing, so the name decides nothing and is asked again,
  while a half-written agent SPEC is a definite no through the real scan, not one of
  those three;
* a name whose check outran the bound is still reading, so no later pass parks a
  second read for it, and the read itself forgets that mark when it ends;
* a pass whose CONFIG read failed moves no root and records nothing at all, says so
  once, and the pass after the file reads again migrates with no restart -- while an
  emptied setting on a read that WORKED still moves the root it named;
* the verdict a stamp needs does not wait for the dashboard's slot restore, and the
  pass the gateway runs before it accepts a request reads the config it is handed, so
  a chat born in either window is stamped and a name that is no template still is not;
* the migration never moves a root whose agent or stamp is a name the SETTING carries,
  in any of the three states, and such a root holds neither the applied name nor the
  pending and failed sets back;
* the agent the conductor mode switch moves a chat to is the configured one;
* the config pipeline reads the key as trimmed names, in order, once each;
* a root on an extra arms the fixed work-ledger patrol on a dispatch and a worker's
  ``done`` report fires that loop: neither path reads the chat's agent, so this case
  is the proof of what an extra inherits unchanged.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from kiro_crew import conductor_step, crew_mode
from kiro_crew.dashboard import crew_mode_migration as _mig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The agent the operator runs conductor mode on beside the configured conductor.
LEAD = "my-lead"
#: The configured conductor every test starts on (the isolation floor's reset).
CONFIGURED = crew_mode.DEFAULT_CREW_MODE_AGENT
CONDUCTOR = "chat-x-conductor"
WORKER = "chat-x-worker"

#: The real name check, kept so the cases about an unusable extra can put it back.
_REAL_USABLE = _mig._usable


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch, tmp_path):
    """Own data home, no lineage, no remembered config, and the migration's own
    module state empty, as ``test_crew_mode_migration_edges.py`` sets it up."""
    from kiro_crew.config import paths

    home = tmp_path / "home"
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    _floor_monkeypatch.setattr(paths, "data_home", lambda: home)
    _floor_monkeypatch.setattr(crew_mode, "_known_roots", set())
    _floor_monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
    _floor_monkeypatch.setattr(_mig, "_pending", set())
    _floor_monkeypatch.setattr(_mig, "_failed", {})
    _floor_monkeypatch.setattr(_mig, "_lock", None)
    _floor_monkeypatch.setattr(_mig, "_usable", lambda name: "")
    _floor_monkeypatch.setattr(_mig, "_unreadable_logged", False, raising=False)
    # ``raising=False`` on both: prove.py runs these tests against the base's module,
    # which carries neither the in-flight set nor the hold-off's warning flag.
    _floor_monkeypatch.setattr(_mig, "_in_flight", set(), raising=False)
    _floor_monkeypatch.setattr(_mig, "_degraded_logged", False, raising=False)
    yield


def _extras(monkeypatch, *names: str) -> None:
    """What ``agent.crew_mode_extra_agents`` names, as a config read remembered it."""
    monkeypatch.setattr(crew_mode, "_configured_extras", tuple(names))


def _usable(*names: str) -> None:
    """What the migration's check answered: each of *names* can run Crew Mode."""
    crew_mode.note_extra_agents({name: True for name in names})


def _shipped_set() -> frozenset[str]:
    """The conductor set with no extra: the shipped templates, the configured agent,
    its aliases."""
    agent = crew_mode.crew_mode_agent()
    aliases = {alias for alias, to in crew_mode.CONDUCTOR_ALIASES.items() if to == agent}
    return frozenset(crew_mode.CONDUCTOR_TEMPLATES | {agent} | aliases)


def _slot(key: str, agent: str = CONFIGURED, **over: Any) -> SimpleNamespace:
    base = dict(
        key=key,
        agent=agent,
        agent_kind="template",
        crew_mode_agent="",
        mode="",
        memory_mode="persistent",
        workspace="default",
        _created_by="",
        _app="",
        instance_id="",
        running=False,
        turn_running=False,
        is_closing=False,
    )
    base.update(over)
    return SimpleNamespace(**base)


class _State:
    """The dashboard state the migration and the patrol read: a slot table whose
    start-up restore has finished."""

    def __init__(self, *slots: Any) -> None:
        self._slots = {s.key: s for s in slots}
        self.notices: list[tuple[str, str, str]] = []
        self.conversation_log = None
        self._background_tasks: set[Any] = set()
        self._slot_list_rebuild_began = 1.0
        self.slot_list_rebuilding = False
        self.channel_transports: dict[str, Any] = {}
        self.sessions = SimpleNamespace()

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)

    def push_slots_update(self) -> None:
        pass

    def notify(self, category: str, title: str, body: str) -> None:
        self.notices.append((category, title, body))


@pytest.fixture
def switch(monkeypatch):
    """The migration's switch, recording every move it is asked for."""
    from kiro_crew.dashboard import chat_handlers

    calls: list[tuple[str, str]] = []

    async def fake_switch(state, slot, name, agent, kind, caller):
        calls.append((name, agent))
        slot.agent = agent
        slot.crew_mode_agent = agent
        return web.json_response({"ok": True, "agent": agent})

    monkeypatch.setattr(chat_handlers, "switch_slot_agent", fake_switch)
    monkeypatch.setattr(_mig, "_audit", lambda *a, **k: None)
    return SimpleNamespace(calls=calls)


# ── who is a conductor ────────────────────────────────────────────────────


def test_a_chat_on_a_usable_extra_is_stamped_and_runs_crew_mode(monkeypatch):
    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert LEAD in crew_mode.conductor_agents()
    # The stamp a create and a switch onto it record (``slot_create``, ``agent_switch``).
    assert crew_mode.stamp_for_switch(LEAD, "template") == LEAD
    assert crew_mode.runs_crew_mode(LEAD, "template", "", "")
    root = _slot("r", agent=LEAD, crew_mode_agent=LEAD)
    assert crew_mode.slot_is_crew_mode_root(root)
    assert conductor_step.is_conductor_slot(root, "r")


def test_an_empty_list_is_the_shipped_conductor_set(monkeypatch):
    assert crew_mode.configured_extra_agents() == ()
    assert crew_mode.extra_crew_mode_agents() == frozenset()
    assert crew_mode.conductor_agents() == _shipped_set()
    assert not crew_mode.runs_crew_mode(LEAD, "template", "", "")
    assert crew_mode.stamp_for_switch(LEAD, "template") == ""
    assert not conductor_step.is_conductor_slot(_slot("r", agent=LEAD), "")


def test_an_agent_the_list_does_not_name_is_an_ordinary_chat(monkeypatch):
    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert crew_mode.conductor_agents() == _shipped_set() | {LEAD}
    assert not crew_mode.runs_crew_mode("plain-agent", "template", "", "")
    assert crew_mode.stamp_for_switch("plain-agent", "template") == ""
    assert not conductor_step.is_conductor_slot(_slot("r", agent="plain-agent"), "")


def test_a_crewmate_carrying_an_extras_name_is_that_crewmate(monkeypatch):
    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert not crew_mode.runs_crew_mode(LEAD, "member", "", "")
    assert crew_mode.stamp_for_switch(LEAD, "member") == ""


def test_an_extra_counts_only_while_a_check_found_it_usable(monkeypatch):
    _extras(monkeypatch, LEAD)

    # Unchecked: the readers cannot resolve an agent, so the name waits for the pass.
    assert crew_mode.extra_agents_to_check() == (LEAD,)
    assert LEAD not in crew_mode.conductor_agents()

    crew_mode.note_extra_agents({LEAD: False})
    assert LEAD not in crew_mode.conductor_agents()
    # Asked again, so a template installed later needs no config edit.
    assert crew_mode.extra_agents_to_check() == (LEAD,)

    crew_mode.note_extra_agents({LEAD: True})
    assert LEAD in crew_mode.conductor_agents()
    assert crew_mode.extra_agents_to_check() == ()

    # The memo is the size of the setting: a name dropped from the config is forgotten,
    # so putting it back asks for a fresh verdict.
    _extras(monkeypatch)
    crew_mode.note_extra_agents({})
    assert crew_mode.conductor_agents() == _shipped_set()
    _extras(monkeypatch, LEAD)
    assert crew_mode.extra_agents_to_check() == (LEAD,)
    assert LEAD not in crew_mode.conductor_agents()


def test_the_conductor_mode_switch_still_moves_a_chat_to_the_configured_agent(monkeypatch):
    """What the agent catalog hands the composer as ``crew_mode_agent``
    (``handlers/agent_catalog.py``) is the configured conductor, extras or not."""
    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert crew_mode.crew_mode_agent() == CONFIGURED
    assert crew_mode.configured_crew_mode_agent() == CONFIGURED
    assert crew_mode.stamp_for_switch(CONFIGURED, "template") == CONFIGURED


# ── the config pipeline ───────────────────────────────────────────────────


def _write_config(sections: dict[str, Any]) -> None:
    from kiro_crew.config import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sections), encoding="utf-8")


def _write_broken_config() -> None:
    """``config.json`` caught mid-write: the file is there and holds no JSON document."""
    from kiro_crew.config import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"agent": {"crew_mode_agent": "better-cond', encoding="utf-8")


def _boot_read() -> Any:
    """A real config read a reader was handed and REMEMBERED: the ladder's last rung.

    The real loader, so the flags the hold-off leans on are the ones a real load sets
    and not a stand-in's. The floor leaves ``crew_mode._live_cfg`` answering ``None``
    (the ``_clean`` fixture), so the readers below fall through to what this remembered
    -- the rung every reader handed no config uses while no watcher is armed.

    It is NOT what a torn gateway boot looks like. Nothing remembers a read there: the
    boot's pre-accept pass is skipped when the setting reads empty (``dashboard/server``
    gates it on ``_cfg.agent.crew_mode_extra_agents``), which a torn read always does,
    and by the time the 15 s pass runs the live watcher has been primed with that same
    boot config (``server_runtime/config_watch._kick_config_watch``, synchronous and
    ahead of the task), so the pass reads the snapshot instead. That path is
    ``test_a_torn_boot_holds_off_from_the_live_snapshot_with_nothing_remembered``.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    crew_mode.remember(cfg)
    return cfg


def test_the_config_reads_the_key_as_trimmed_names_in_order_once_each():
    from kiro_crew.config.loader import KiroCrewConfig

    _write_config({"agent": {"crew_mode_extra_agents": ["  my-lead ", "my-lead", "", 3, "second"]}})
    cfg = KiroCrewConfig.load()

    assert cfg.agent.crew_mode_extra_agents == ["my-lead", "second"]
    # A reader handed the config remembers both names (``crew_mode.remember``).
    assert crew_mode.configured_extra_agents(cfg) == ("my-lead", "second")
    assert crew_mode.crew_mode_agent(cfg) == CONFIGURED


def test_a_value_that_is_no_list_of_names_names_no_extra():
    from kiro_crew.config.loader import KiroCrewConfig

    _write_config({"agent": {"crew_mode_extra_agents": "my-lead"}})
    cfg = KiroCrewConfig.load()

    assert cfg.agent.crew_mode_extra_agents == []
    assert crew_mode.configured_extra_agents(cfg) == ()


def test_the_key_defaults_to_no_extra():
    from kiro_crew.config.loader import KiroCrewConfig

    _write_config({})
    cfg = KiroCrewConfig.load()

    assert cfg.agent.crew_mode_extra_agents == []
    assert crew_mode.conductor_agents(cfg) == _shipped_set()


# ── the migration ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_migration_leaves_a_root_on_an_extra_and_records_the_name(switch, monkeypatch):
    """A root on a usable extra is the one root no pass moves, and it does not hold the
    applied name back: the other roots move and the name advances."""
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    plain = _slot("r")
    state = _State(lead, plain)

    out = await _mig.reconcile(state)

    assert out == {"moved": ["r"], "pending": []}
    assert switch.calls == [("r", "better-conductor")]
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)
    assert _mig.read_applied() == "better-conductor"
    # Still a Crew Mode root on its own agent, so its workers stay its workers.
    assert crew_mode.slot_is_crew_mode_root(lead)


@pytest.mark.asyncio
async def test_a_pass_resolves_the_extras_before_it_reads_a_roots_agent(switch, monkeypatch):
    """The exemption needs a verdict, and the verdict needs a config read no reader of
    ``conductor_agents`` may do: the pass itself checks the names first."""
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    state = _State(lead)

    out = await _mig.reconcile(state)

    assert asked[0] == LEAD
    assert out == {"moved": [], "pending": []}
    assert lead.agent == LEAD
    assert switch.calls == []
    assert _mig.read_applied() == "better-conductor"


@pytest.mark.asyncio
async def test_a_chat_born_before_the_slot_restore_is_stamped_on_an_extra(monkeypatch):
    """The window a live run found: a chat created the instant the gateway accepts a
    request, before the dashboard's restore, is stamped on a usable extra.

    The verdict a stamp needs is about a NAME, not about the slot table, so the
    restore barrier -- there so a pass never records the applied conductor against a
    half-built slot set -- must not hold it back. Without this a chat born in that
    window carries no stamp and is a root only while the setting still names its
    agent, where every other Crew Mode chat has a stamp that holds it.
    """
    _mig.write_applied(CONFIGURED)
    _extras(monkeypatch, LEAD)
    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")
    state = _State()
    state._slot_list_rebuild_began = 0.0  # the restore has not begun

    deferred = await _mig.reconcile(state)

    assert deferred is None  # the migration itself still waits for the restore
    assert asked == [LEAD]  # the verdict does not
    assert crew_mode.stamp_for_switch(LEAD, "template") == LEAD
    assert crew_mode.runs_crew_mode(LEAD, "template")


@pytest.mark.asyncio
async def test_the_boot_check_reads_the_config_it_is_handed(monkeypatch):
    """The gateway's pre-accept pass takes the config it booted with.

    The live config watcher is armed later in the same boot, so a pass that read only
    the watcher's snapshot would find no name to check and leave the window open. The
    name is checked, and the stamp lands, from the handed config alone -- this test's
    floor leaves ``crew_mode._live_cfg`` answering ``None``.
    """
    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")
    cfg = SimpleNamespace(agent=SimpleNamespace(crew_mode_extra_agents=[LEAD]))

    await _mig.check_extra_agents(cfg)

    assert asked == [LEAD]
    assert crew_mode.stamp_for_switch(LEAD, "template") == LEAD


@pytest.mark.asyncio
async def test_a_name_that_is_no_template_is_never_stamped_in_that_window(monkeypatch):
    """Verification, not change detection: the window closing must not make a typo or
    a crewmate's name stamp. The check answers unusable, so nothing counts."""
    _mig.write_applied(CONFIGURED)
    _extras(monkeypatch, "not-an-agent")
    monkeypatch.setattr(_mig, "_usable", lambda name: "agent_not_found")
    state = _State()
    state._slot_list_rebuild_began = 0.0

    assert await _mig.reconcile(state) is None

    assert crew_mode.stamp_for_switch("not-an-agent", "template") == ""
    assert not crew_mode.runs_crew_mode("not-an-agent", "template")
    assert crew_mode.conductor_agents() == _shipped_set()


@pytest.mark.asyncio
async def test_an_extra_that_is_no_agent_template_is_ignored(monkeypatch):
    """The usability rule a configured name meets, applied to each extra: a name that
    resolves in no template namespace, and an invalid one, name no conductor."""
    from kiro_crew.config import KiroCrewConfig, loader_agents

    monkeypatch.setattr(_mig, "_usable", _REAL_USABLE)  # the autouse fixture stubbed it
    cfg = SimpleNamespace(agents={"buddy": object(), CONFIGURED: object()})
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(
        loader_agents,
        "resolve_agent_bindings",
        lambda c, name, p, **k: SimpleNamespace(requested_resolved=name == LEAD),
    )
    _extras(monkeypatch, LEAD, "buddy", "../x")

    await _mig.check_extra_agents()

    assert crew_mode.extra_crew_mode_agents() == frozenset({LEAD})
    assert crew_mode.conductor_agents() == _shipped_set() | {LEAD}
    assert not crew_mode.runs_crew_mode("buddy", "template", "", "")
    # An ignored name exempts no root: a chat on it is an ordinary chat.
    assert not crew_mode.runs_crew_mode("../x", "template", "", "")


@pytest.mark.asyncio
async def test_an_extra_installed_later_is_picked_up_without_a_config_edit(monkeypatch):
    _extras(monkeypatch, LEAD)
    verdict = {"why": "agent_not_found"}
    monkeypatch.setattr(_mig, "_usable", lambda name: verdict["why"])

    await _mig.check_extra_agents()
    assert LEAD not in crew_mode.conductor_agents()

    verdict["why"] = ""
    await _mig.check_extra_agents()
    assert LEAD in crew_mode.conductor_agents()


# ── the three states a check can answer in ────────────────────────────────


@pytest.mark.asyncio
async def test_a_config_read_that_raised_records_no_verdict(monkeypatch):
    """A read that raised is the FILE's failure, not the name's. Recording it as usable
    made any well-formed name a conductor for the life of the gateway, on one edit of
    config.json caught mid-write."""
    from kiro_crew.config import KiroCrewConfig

    def _raises(cls: Any) -> Any:
        raise OSError("config.json caught mid-write")

    monkeypatch.setattr(_mig, "_usable", _REAL_USABLE)  # the autouse fixture stubbed it
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_raises))
    _extras(monkeypatch, LEAD)

    await _mig.check_extra_agents()

    assert LEAD not in crew_mode._extra_usable  # no verdict at all, not a no
    assert crew_mode.extra_crew_mode_agents() == frozenset()
    assert LEAD not in crew_mode.conductor_agents()
    assert not crew_mode.runs_crew_mode(LEAD, "template", "", "")
    assert crew_mode.stamp_for_switch(LEAD, "template") == ""
    assert crew_mode.extra_agents_to_check() == (LEAD,)  # asked again next pass


@pytest.mark.asyncio
async def test_a_resolve_that_raised_is_undecided_while_a_missing_template_is_a_no(monkeypatch):
    """The two answers that look alike from outside and must not be stored alike: a
    resolve that raised learned nothing, a resolve that answered "no such template"
    learned the answer. Both leave the name out of conductor mode and both are asked
    again; only the second is recorded.

    A raise here is a failure the resolver did not foresee. A half-written agent SPEC
    is not one: the agents-folder scan skips a file it cannot parse and
    ``refresh_materialized_agents`` raises nothing, so that case takes the second
    branch -- ``agent_not_found``, recorded as a definite no
    (``test_a_half_written_agent_spec_is_recorded_as_a_no_and_moves_no_root``).
    """
    from kiro_crew.config import KiroCrewConfig, loader_agents

    def _raises(*a: Any, **k: Any) -> Any:
        raise RuntimeError("the resolver fell over")

    monkeypatch.setattr(_mig, "_usable", _REAL_USABLE)
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: SimpleNamespace(agents={})))
    monkeypatch.setattr(loader_agents, "resolve_agent_bindings", _raises)
    _extras(monkeypatch, LEAD)

    await _mig.check_extra_agents()

    assert LEAD not in crew_mode._extra_usable
    assert crew_mode.extra_agents_to_check() == (LEAD,)

    monkeypatch.setattr(
        loader_agents,
        "resolve_agent_bindings",
        lambda c, name, p, **k: SimpleNamespace(requested_resolved=False),
    )

    await _mig.check_extra_agents()

    assert crew_mode._extra_usable[LEAD] is False  # a definite no IS recorded
    assert LEAD not in crew_mode.conductor_agents()
    assert crew_mode.extra_agents_to_check() == (LEAD,)


@pytest.mark.asyncio
async def test_a_check_that_does_not_answer_in_time_records_no_verdict(monkeypatch, caplog):
    """The gateway awaits this pass before it accepts a request, so one stuck read must
    not hold the socket closed: the wait is bounded, the name keeps no verdict, and a
    check that slow is said at warning level because it is the host's fault.

    The stub's own wait is bounded too, on purpose: with the production bound removed
    this test FAILS on its assertions instead of hanging the worker.
    """
    import threading

    released = threading.Event()
    #: The stub's own ceiling, so a missing production bound ends in a FAILED
    #: assertion rather than a worker that hangs (flake class 6). It is never reached
    #: while the bound is in place: the pass stops waiting at once and this test's
    #: ``finally`` releases the stub.
    stub_ceiling_secs = 10.0
    overran = threading.Event()

    def _stuck(name: str) -> str:
        if not released.wait(timeout=stub_ceiling_secs):
            # Said, not swallowed: the pass waited out the whole ceiling, so the bound
            # it should have stopped at is gone.
            overran.set()
        return ""

    _extras(monkeypatch, LEAD)
    # The bound is patched to ZERO, not to a small duration: the check is not done when
    # the pass asks, so the wait trips on the first poll with no wall clock in it at
    # all. ``raising=False``: prove.py runs this against the base module, which has no
    # such constant to patch.
    monkeypatch.setattr(_mig, "CHECK_TIMEOUT_SECS", 0, raising=False)
    monkeypatch.setattr(_mig, "_usable", _stuck)

    try:
        with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.crew_mode_migration"):
            await _mig.check_extra_agents()
    finally:
        released.set()

    assert not overran.is_set(), "the pass waited out the stub's ceiling: no bound held"
    assert LEAD not in crew_mode._extra_usable
    assert LEAD not in crew_mode.conductor_agents()
    assert crew_mode.extra_agents_to_check() == (LEAD,)
    said = [r for r in caplog.records if r.name == _mig.logger.name]
    assert [r.levelname for r in said] == ["WARNING"]
    assert "did not answer within" in said[0].getMessage()


@pytest.mark.asyncio
async def test_a_name_whose_check_is_still_reading_is_not_asked_again(monkeypatch):
    """A read that outran the bound is still reading, and nothing can interrupt it.

    Without a guard the pass every ``RETRY_SECS`` parks one more thread for that same
    name in the shared default executor, so a read that is truly stuck -- the case the
    bound exists for -- ends with every ``asyncio.to_thread`` in the gateway queued
    behind those threads. No clock: the bound is zero, so the first pass stops waiting
    on its first poll while the stub still holds its thread.

    What a pass parks is read where it parks it: ``asyncio.to_thread`` is called in
    the pass's own frame, before the pass returns, so ``parked`` is complete the moment
    ``check_extra_agents`` returns. ``calls``, which a worker thread appends to, is
    read only after every parked read has said it ended (``ended``), so a second
    thread the guard failed to stop is counted however late it runs.
    """
    import asyncio
    import threading

    #: The stub's own ceiling, so a guard that never let a thread go ends in a FAILED
    #: assertion rather than a worker that hangs (flake class 6).
    stub_ceiling_secs = 10.0
    started = threading.Event()
    released = threading.Event()
    ended = threading.Semaphore(0)
    overran = threading.Event()
    calls: list[str] = []
    parked: list[str] = []
    real_to_thread = asyncio.to_thread

    def _stuck(name: str) -> str:
        calls.append(name)
        started.set()
        if not released.wait(timeout=stub_ceiling_secs):
            overran.set()
        ended.release()
        return ""

    def _parks(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        if func is _mig._check:
            parked.append(args[0])
        return real_to_thread(func, *args, **kwargs)

    _extras(monkeypatch, LEAD)
    monkeypatch.setattr(_mig, "CHECK_TIMEOUT_SECS", 0, raising=False)
    monkeypatch.setattr(_mig, "_usable", _stuck)
    monkeypatch.setattr(asyncio, "to_thread", _parks)

    try:
        await _mig.check_extra_agents()

        # The pass stopped waiting on its first poll (the bound is zero), so the thread
        # it parked may not have run yet: the read says so itself before it blocks.
        # Without this the two assertions below would read a list the worker thread is
        # still about to append to, and pass for the wrong reason.
        assert started.wait(stub_ceiling_secs), "the parked read never ran"
        assert parked == [LEAD]
        assert calls == [LEAD]  # one read parked
        assert LEAD in _mig._in_flight

        await _mig.check_extra_agents()  # the next pass, with that read still running

        assert parked == [LEAD]  # and no second thread for the same name
        assert LEAD not in crew_mode._extra_usable  # nothing recorded by either pass
        assert crew_mode.extra_agents_to_check() == (LEAD,)  # still owed an answer
    finally:
        released.set()

    # No thread of this test's is left running when it ends, and every read that ran
    # is in ``calls``: one ``ended`` per parked read. Waited for here and not through
    # ``asyncio.to_thread``: parking a blocking wait in the shared pool is the
    # ``K15-parked-pool-wait`` shape the Determinism contract rules out, and the wait
    # is over the moment the line above released the stub.
    for _ in parked:
        assert ended.acquire(timeout=FALLBACK_TIMEOUT_SECS), "the stub's thread is still running"
    assert calls == [LEAD]
    assert not overran.is_set(), "the pass waited out the stub's ceiling: no bound held"


def test_a_check_that_has_finished_forgets_its_in_flight_mark(monkeypatch):
    """The read itself drops the mark, whether it answered or raised.

    It cannot be the waiter's to drop: the waiter has given up by then (the case
    above), and a mark nobody clears would leave the name unchecked for the life of
    the gateway -- a name that is no template yet must be asked again on every pass.
    """
    monkeypatch.setattr(_mig, "_usable", lambda name: "")
    _mig._in_flight.add(LEAD)

    assert _mig._check(LEAD) == ""
    assert LEAD not in _mig._in_flight

    def _raises(name: str) -> str:
        raise RuntimeError("the resolver fell over")

    monkeypatch.setattr(_mig, "_usable", _raises)
    _mig._in_flight.add(LEAD)

    with pytest.raises(RuntimeError):
        _mig._check(LEAD)

    assert LEAD not in _mig._in_flight


@pytest.mark.asyncio
async def test_a_config_read_that_raised_does_not_condemn_the_configured_conductor(
    switch, monkeypatch
):
    """The behaviour the three states must leave alone. The answer an extra treats as
    "nothing learned" must not make the ONE name every conductor mode chat switches to
    unusable: the config watcher had just loaded that file, and the switch itself
    re-validates the name. ``test_E6`` in ``test_crew_mode_migration_edges.py`` pins
    the other half -- a resolve that raised still holds the configured name back.
    """
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    monkeypatch.setattr(_mig, "_usable", lambda name: "config_unreadable")
    plain = _slot("r")
    state = _State(plain)

    out = await _mig.reconcile(state)

    assert out == {"moved": ["r"], "pending": []}
    assert plain.agent == "better-conductor"
    assert crew_mode.crew_mode_agent() == "better-conductor"
    assert state.notices == []


def test_the_gateway_resolves_the_extras_before_it_accepts_a_request():
    """The boot window's pin. ``check_extra_agents`` is awaited on the start path
    BEFORE the runner is set up and the socket serves; a chat created the instant the
    gateway accepts is stamped because of that order.

    No unit test can reach the await itself -- it sits inside ``start_dashboard``,
    which reserves a port, builds the whole app and starts the runtime -- so what is
    pinned here is the ORDER of those statements in that function's source, and that
    the await still sits under the setting's guard (an install that typed no name pays
    one in-memory read). Run 4 of the live proof is what measured the window closing
    on a real gateway.
    """
    import inspect

    from kiro_crew.dashboard import server

    src = inspect.getsource(server.start_dashboard)

    at = src.index("await _crew_mode_warm.check_extra_agents(")
    assert at < src.index("await runner.setup()") < src.index("await site.start()")
    guard = src.rindex("if _cfg.agent.crew_mode_extra_agents:", 0, at)
    assert src.count("\n", guard, at) <= 3  # the await sits under that guard


@pytest.mark.asyncio
async def test_the_pass_reads_the_setting_from_the_live_config_snapshot(monkeypatch):
    """Every other case here has ``crew_mode._live_cfg`` answer ``None`` and leans on
    the names a config read remembered; the gateway's own passes read the live
    watcher's snapshot, so one case runs that path end to end."""
    live = SimpleNamespace(agent=SimpleNamespace(crew_mode_extra_agents=["  my-lead ", "my-lead"]))
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: live)
    monkeypatch.setattr(crew_mode, "_configured_extras", ())  # nothing remembered
    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")

    assert crew_mode.configured_extra_agents() == (LEAD,)

    await _mig.check_extra_agents()

    assert asked == [LEAD]
    assert crew_mode.extra_crew_mode_agents() == frozenset({LEAD})
    assert LEAD in crew_mode.conductor_agents()
    assert crew_mode.stamp_for_switch(LEAD, "template") == LEAD


# ── the root the migration never moves ────────────────────────────────────


@pytest.mark.asyncio
async def test_a_root_on_a_configured_extra_is_never_migrated(switch, monkeypatch):
    """The exemption is the SETTING's, not a verdict's. A move cannot be undone -- the
    agent switch locks the root it lands on -- so a name the person typed keeps its
    root where it is even when the check says there is no such template. The plain
    root still moves and the recorded name still advances.
    """
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    monkeypatch.setattr(_mig, "_usable", lambda name: "agent_not_found" if name == LEAD else "")
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    plain = _slot("r")
    state = _State(lead, plain)

    out = await _mig.reconcile(state)

    assert out == {"moved": ["r"], "pending": []}
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)
    assert switch.calls == [("r", "better-conductor")]
    assert _mig.read_applied() == "better-conductor"
    # No conductor, so no board and no ledger; its own stamp keeps it a root.
    assert LEAD not in crew_mode.conductor_agents()
    assert crew_mode.slot_is_crew_mode_root(lead)


@pytest.mark.asyncio
async def test_a_root_on_an_extra_whose_check_got_no_answer_is_never_migrated(switch, monkeypatch):
    """The restart that costs the chat if the exemption reads a verdict: the config read
    the check needs fails at the one moment a migration is owed, so the check gets no
    answer and the root would be switched onto the configured conductor and locked
    there. (A half-written agent SPEC answers differently -- a recorded no -- and the
    root stays put for the same reason, by the setting.)"""
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    monkeypatch.setattr(_mig, "_usable", lambda name: "config_unreadable" if name == LEAD else "")
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    state = _State(lead)

    out = await _mig.reconcile(state)

    assert out == {"moved": [], "pending": []}
    assert lead.agent == LEAD
    assert switch.calls == []
    assert LEAD not in crew_mode._extra_usable
    assert _mig.read_applied() == "better-conductor"


@pytest.mark.asyncio
async def test_a_root_stamped_on_a_configured_extra_is_never_migrated_either(switch, monkeypatch):
    """The stamp half of the exemption, on the one root that reaches it.

    A root is only a conductor mode root while its agent is a conductor or its stamp
    names its OWN agent (``runs_crew_mode``: "the stamp counts only while the chat is
    still on that agent"), so a slot stamped on one agent while sitting on another is
    no root at all and no pass ever sees it. The root that does reach the stamp half is
    this one: it sits on a conductor, so it IS a root, and its stamp names an agent the
    setting carries, so the move the changed ``agent.crew_mode_agent`` would otherwise
    owe it is refused. Reading the agent alone would move it.

    Who writes that pair: not the two live writers -- ``slot_create.py`` and
    ``chat_api/agent_switch.py`` stamp the agent the slot is being put on, so they
    leave the stamp empty or equal to it. A RESTORE does. The stamp is copied from the
    saved metadata line with no re-check (``slot_persistence/metadata_codec.py``
    ``_read_crew_mode_agent``) while the agent comes from the recorded selection, which
    can disagree with the agent on that same line and wins when it does
    (``slot_persistence/restore_inputs.py`` ``_restored_agent_name``, which logs
    "saved agent %r disagrees with its recorded selection %r"); and a fresh slot linked
    to a closed chat takes that chat's stamp beside an agent from the run's own record
    (``dashboard/workflow_inject.py`` ``_seed_line_binding``). A move is irreversible,
    so the pair is read as the person's own conductor mode chat wherever it comes from.
    """
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    lead = _slot("lead", agent=CONFIGURED, crew_mode_agent=LEAD)
    plain = _slot("r")
    state = _State(lead, plain)

    out = await _mig.reconcile(state)

    assert out == {"moved": ["r"], "pending": []}  # the plain root moves, this one does not
    assert (lead.agent, lead.crew_mode_agent) == (CONFIGURED, LEAD)
    assert switch.calls == [("r", "better-conductor")]
    assert crew_mode.slot_is_crew_mode_root(lead)  # it really is a root, not skipped


@pytest.mark.asyncio
async def test_a_slot_stamped_on_an_extra_it_does_not_run_is_no_root_at_all(monkeypatch):
    """Why the case above is the only one the stamp half can reach, pinned so a change
    to ``runs_crew_mode`` cannot quietly turn a stale stamp into a root the migration
    then refuses to move for good."""
    _extras(monkeypatch, LEAD)
    _usable(LEAD)
    stale = _slot("stale", agent="some-other-agent", crew_mode_agent=LEAD)

    assert not crew_mode.runs_crew_mode("some-other-agent", "template", "", LEAD)
    assert not crew_mode.slot_is_crew_mode_root(stale)


@pytest.mark.asyncio
async def test_an_exempt_root_leaves_the_pending_and_failed_sets(switch, monkeypatch):
    """A root owed a move BEFORE its agent was named in the setting would otherwise
    hold the recorded name back for good: ``write_applied`` never runs, so every pass
    re-enters ``migrate`` until a restart. Adding the name takes effect at the next
    pass, and the pass after it has nothing to do."""
    _mig.write_applied(CONFIGURED)
    monkeypatch.setattr(crew_mode, "_configured", "better-conductor")
    _extras(monkeypatch, LEAD)
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    state = _State(lead)
    _mig._pending.add("lead")
    _mig._failed["lead"] = "crew_mode_locked"

    out = await _mig.reconcile(state, retry_failed=False)

    assert out == {"moved": [], "pending": []}
    assert _mig._pending == set()
    assert _mig._failed == {}
    assert _mig.read_applied() == "better-conductor"
    assert await _mig.reconcile(state, retry_failed=False) is None


# ── a config read that failed decides nothing ─────────────────────────────


@pytest.mark.asyncio
async def test_a_config_read_that_failed_moves_no_root_and_records_nothing(
    switch, monkeypatch, caplog
):
    """The boot that would cost the person their lead chat, with ``config.json`` in
    place of the agent file.

    The file does not parse and there is no previous snapshot to keep, so the load is
    adopted as DEFAULTS (``config/live._keep_last_valid``): the setting reads empty,
    which is byte for byte what an emptied setting reads as, and the conductor reads
    as the shipped default while the name last applied is the person's -- so a
    migration is owed and the exemption protects nobody. Without the hold-off the lead
    root is switched onto the default conductor and LOCKED there, the one loss the
    whole exemption exists to prevent. The ordinary root is held back as well, which
    is the deliberate cost: it stays where it is instead of moving to the default
    conductor and back after the repair.
    """
    _mig.write_applied("better-conductor")  # what the last config that read applied
    _write_broken_config()
    cfg = _boot_read()

    assert cfg._base_unreadable is True  # the real loader's flag for THIS read
    assert crew_mode.configured_extra_agents() == ()  # the setting went with it
    assert crew_mode.configured_crew_mode_agent() == CONFIGURED  # and so did the name
    assert crew_mode.config_read_degraded() is True

    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    # Its own stamp is what makes this one a root: a chat that turned Crew Mode on with
    # the conductor the last good config named keeps conducting after that name leaves
    # the config (``crew_mode.runs_crew_mode``, the stamp arm), which is exactly the
    # root this pass would move were it not held off.
    plain = _slot("r", agent="better-conductor", crew_mode_agent="better-conductor")
    state = _State(lead, plain)

    with caplog.at_level(logging.WARNING, logger=_mig.logger.name):
        first = await _mig.reconcile(state)
        second = await _mig.reconcile(state)

    assert (first, second) == (None, None)
    assert switch.calls == []
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)
    assert plain.agent == "better-conductor"
    assert _mig.read_applied() == "better-conductor"  # nothing recorded over it
    assert asked == []  # no name checked, so no verdict recorded either
    assert crew_mode._extra_usable == {}
    # One warning while it holds off, not one on every pass of the retry loop.
    said = [r for r in caplog.records if r.name == _mig.logger.name]
    assert [r.levelname for r in said] == ["WARNING"]
    assert "the config could not be read" in said[0].getMessage()


@pytest.mark.asyncio
async def test_a_torn_boot_holds_off_from_the_live_snapshot_with_nothing_remembered(
    switch, monkeypatch
):
    """The same loss, on the path production actually takes, where nothing is remembered.

    A torn boot remembers no read: the pre-accept pass that would have is skipped
    because the setting reads empty (``dashboard/server``'s gate on
    ``_cfg.agent.crew_mode_extra_agents``), and the only other boot caller of
    ``crew_mode.remember`` is the config watcher's applier, which a file that does not
    parse never reaches. What the 15 s pass has instead is the live snapshot the watcher
    was primed with -- the boot's own torn config -- so the hold-off must be read off
    THAT read's flags. The last value remembered says the opposite here, as it does in
    production: a fresh module means "the shipped conductor, from a read that was fine",
    and a hold-off keyed on it hands the lead root to the switch and locks it there.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    _mig.write_applied("better-conductor")  # what the last config that read applied
    _write_broken_config()
    torn = KiroCrewConfig.load()  # the load the watcher primed with; nobody remembers it
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: torn)

    assert torn._base_unreadable is True  # the real loader's flag for THIS read
    assert crew_mode._configured_degraded is False  # nothing remembered: the boot's state
    assert crew_mode.configured_extra_agents() == ()  # empty off the snapshot
    assert crew_mode.config_read_degraded() is True  # and torn, off the same snapshot

    asked: list[str] = []
    monkeypatch.setattr(_mig, "_usable", lambda name: asked.append(name) or "")
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    state = _State(lead)
    assert crew_mode.slot_is_crew_mode_root(lead)  # the chat the person leads their crew from

    assert await _mig.reconcile(state) is None

    assert switch.calls == []  # not moved onto the default conductor and locked there
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)
    assert _mig.read_applied() == "better-conductor"  # nothing recorded over it
    assert asked == []  # no name checked, so no verdict recorded either
    assert crew_mode._extra_usable == {}


@pytest.mark.asyncio
async def test_the_pass_after_the_file_reads_again_migrates_with_no_restart(switch, monkeypatch):
    """The hold-off is decided from THIS read's own flags, so the next pass after the
    repair does what the setting says, in the same process.

    Keying on the degradation the loader keeps for the life of the process would hold
    every later pass off until a restart instead -- ``config/live._keep_last_valid``
    gives that reason on ``torn_now``.
    """
    _mig.write_applied("better-conductor")
    _write_broken_config()
    _boot_read()
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    plain = _slot("r", agent="better-conductor", crew_mode_agent="better-conductor")
    state = _State(lead, plain)

    assert await _mig.reconcile(state) is None  # held off while the file is torn

    # The person repairs the file, naming a new conductor and the extra it had named
    # all along; the watcher re-reads it in this same process.
    _write_config(
        {"agent": {"crew_mode_agent": "newest-conductor", "crew_mode_extra_agents": [LEAD]}}
    )
    cfg = _boot_read()

    assert cfg._base_unreadable is False
    assert crew_mode.config_read_degraded() is False

    out = await _mig.reconcile(state)

    assert out == {"moved": ["r"], "pending": []}
    assert switch.calls == [("r", "newest-conductor")]
    assert plain.agent == "newest-conductor"  # the ordinary root moves now
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)  # the named one still does not
    assert _mig.read_applied() == "newest-conductor"


@pytest.mark.asyncio
async def test_an_emptied_setting_on_a_config_that_reads_still_moves_the_root(switch, monkeypatch):
    """The other half of the rule: a read that WORKED is obeyed, emptied or not.

    A person who removes a name from ``agent.crew_mode_extra_agents`` gets that root
    migrated like any other, at the next pass and with no restart. The hold-off must
    not become "never move a root on a name once seen".
    """
    _mig.write_applied(CONFIGURED)
    _write_config({"agent": {"crew_mode_agent": "better-conductor", "crew_mode_extra_agents": []}})
    cfg = _boot_read()

    assert cfg._base_unreadable is False
    assert crew_mode.config_read_degraded() is False
    assert crew_mode.configured_extra_agents() == ()
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    state = _State(lead)
    assert crew_mode.slot_is_crew_mode_root(lead)  # its own stamp makes it a root

    out = await _mig.reconcile(state)

    assert out == {"moved": ["lead"], "pending": []}
    assert lead.agent == "better-conductor"
    assert switch.calls == [("lead", "better-conductor")]
    assert _mig.read_applied() == "better-conductor"


@pytest.mark.asyncio
async def test_a_half_written_agent_spec_is_recorded_as_a_no_and_moves_no_root(switch, monkeypatch):
    """What a half-written agent SPEC really does, driven through the real scan.

    The docs and two docstrings here modelled it as "no answer". It is not: the
    agents-folder scan skips a file it cannot parse (``config/loader_snapshots.py``,
    the ``(ValueError, OSError)`` skip) and ``refresh_materialized_agents`` raises
    nothing, so a fresh process answers ``agent_not_found`` -- a definite NO, recorded
    as ``False``. What that costs is nothing: a recorded no is asked again on every
    pass, and the exemption reads the SETTING, so the root on that name is not moved
    even though the migration it owes runs in the same pass. The good spec beside it
    is the control: the same scan resolves that one.

    The scan is this test's own whatever ran before it, so it needs no reset of its
    own: the isolation floor clears the process-wide materialized-agents snapshot on
    both sides of every test (``conftest_resets._reset_materialized_agents_snapshot``)
    and pins the agents folder per test (``conftest_floor_home._isolate_agent_spec_home``).
    """
    from kiro_crew.config.paths import kiro_agents_dir

    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    # Truncated mid-write: present, and no JSON document.
    (agents / f"{LEAD}.json").write_text(
        '{"name": "my-lead", "description": "half', encoding="utf-8"
    )
    (agents / "better-conductor.json").write_text(
        json.dumps({"name": "better-conductor", "description": "the new conductor"}),
        encoding="utf-8",
    )
    _write_config(
        {"agent": {"crew_mode_agent": "better-conductor", "crew_mode_extra_agents": [LEAD]}}
    )
    _boot_read()
    monkeypatch.setattr(_mig, "_usable", _REAL_USABLE)  # the autouse fixture stubbed it
    _mig.write_applied(CONFIGURED)
    lead = _slot("lead", agent=LEAD, crew_mode_agent=LEAD)
    plain = _slot("r")
    state = _State(lead, plain)

    out = await _mig.reconcile(state)

    assert crew_mode._extra_usable[LEAD] is False  # recorded, and recorded as a NO
    assert crew_mode.extra_agents_to_check() == (LEAD,)  # asked again next pass
    assert LEAD not in crew_mode.conductor_agents()
    assert out == {"moved": ["r"], "pending": []}
    assert (lead.agent, lead.crew_mode_agent) == (LEAD, LEAD)  # not moved
    assert switch.calls == [("r", "better-conductor")]
    assert _mig.read_applied() == "better-conductor"


def test_the_hold_off_asks_this_reads_own_flags_and_not_the_process_memory(monkeypatch):
    """Which signal the rule is built on, pinned against the two it must not be.

    ``degraded_sections`` carries the loader's process-wide memory, which outlives the
    tear by design, and a config object a reader built by hand carries no read
    provenance at all (``_read_degraded_sections`` ``None``) and must not read as
    torn. What counts is this read's own three flags, the same ones
    ``memory_shadow_trace`` and ``connected_computers.flag.local_switch`` ask.
    """
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    assert crew_mode.DEGRADED_WHOLE_CONFIG_MARKER == DEGRADED_WHOLE_CONFIG

    hand_built = SimpleNamespace(agent=SimpleNamespace(crew_mode_extra_agents=[LEAD]))
    assert crew_mode.config_read_degraded(hand_built) is False
    assert crew_mode.configured_extra_agents() == (LEAD,)

    remembered_only = SimpleNamespace(
        agent=SimpleNamespace(crew_mode_extra_agents=[LEAD]),
        _read_degraded_sections=frozenset(),
        _base_unreadable=False,
        _overlay_unreadable=False,
        degraded_sections=frozenset({DEGRADED_WHOLE_CONFIG, "agent"}),
    )
    assert crew_mode.config_read_degraded(remembered_only) is False

    torn_reads: tuple[dict[str, Any], ...] = (
        {"_base_unreadable": True},
        {"_overlay_unreadable": True},
        {"_read_degraded_sections": frozenset({"agent"})},
        # Defensive, not a state a load reaches today: ``config/loader_pipeline`` builds
        # a read's own set out of SECTION names, and the whole-file marker is added to
        # the loader's process-wide set alone (``config/resolution._mark_file_degraded``)
        # -- what catches a torn FILE for this read is ``_base_unreadable`` /
        # ``_overlay_unreadable``, the two cases above. Pinned so the arm keeps its
        # meaning if a loader ever does carry it (``crew_mode._degraded_of``).
        {"_read_degraded_sections": frozenset({DEGRADED_WHOLE_CONFIG})},
    )
    for flags in torn_reads:
        fields: dict[str, Any] = {
            "agent": SimpleNamespace(crew_mode_extra_agents=[LEAD]),
            "_read_degraded_sections": frozenset(),
            "_base_unreadable": False,
            "_overlay_unreadable": False,
            "degraded_sections": frozenset(),
        }
        fields.update(flags)
        assert crew_mode.config_read_degraded(SimpleNamespace(**fields)) is True, flags
    # A section this rule does not read leaves it alone.
    other = SimpleNamespace(
        agent=SimpleNamespace(crew_mode_extra_agents=[LEAD]),
        _read_degraded_sections=frozenset({"memory"}),
        _base_unreadable=False,
        _overlay_unreadable=False,
        degraded_sections=frozenset({"memory"}),
    )
    assert crew_mode.config_read_degraded(other) is False


# ── what an extra inherits unchanged ──────────────────────────────────────


class _Svc:
    """A loop store holding at most one loop per slot, with what the wake lookup reads."""

    def __init__(self) -> None:
        self.loops: dict[str, Any] = {}
        self.added: list[dict[str, Any]] = []
        self.fired: list[str] = []
        self._reconciler = None
        self._timers: dict[str, object] = {}

    def get_by_slot(self, slot_key: str) -> Any:
        return self.loops.get(slot_key)

    def get_by_id(self, loop_id: str) -> Any:
        return next((lp for lp in self.loops.values() if lp.id == loop_id), None)

    def _observes_work_ledger(self, loop: Any) -> bool:
        return getattr(loop, "watch", "") == "work-ledger"

    async def add(self, **kw: Any) -> Any:
        from kiro_crew.monitoring.models import MONITOR_STATE_VERSION

        self.added.append(kw)
        loop = SimpleNamespace(
            id=f"loop-{len(self.added)}",
            slot_key=kw["slot_key"],
            active=True,
            watch=kw.get("watch", ""),
            idle_secs=kw["idle_secs"],
            max_cycles=kw["max_cycles"],
            message=kw.get("message", ""),
            gate=kw.get("gate", False),
            default_patrol=kw.get("default_patrol", False),
            monitor=SimpleNamespace(
                kind=kw.get("watch", ""),
                target=kw["slot_key"],
                wake_instructions="",
                outcome=None,
                stopped_reason="",
                version=MONITOR_STATE_VERSION,
            ),
        )
        self.loops[kw["slot_key"]] = loop
        return loop

    async def fire_now(self, loop_id: str, *, defer_if_firing: bool = False, delay: float = 0.0):
        self.fired.append(loop_id)
        return self.get_by_id(loop_id), "", 200


@pytest.mark.asyncio
async def test_a_root_on_an_extra_arms_the_patrol_and_its_workers_report_wakes_it(monkeypatch):
    """Neither the dispatch patrol nor the report wake reads a chat's agent, so a root
    on an extra gets both: the fixed work-ledger loop on its bind, and a pull-forward
    when a worker bound to it reports ``done``."""
    from kiro_crew import autonudge, autonudge_authz, conductor_patrol, conductor_wake, work_ledger

    _extras(monkeypatch, LEAD)
    _usable(LEAD)
    svc = _Svc()
    monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    conductor = _slot(CONDUCTOR, agent=LEAD, crew_mode_agent=LEAD)
    state = _State(conductor)
    assert crew_mode.slot_is_crew_mode_root(conductor)

    outcome, reason = await conductor_patrol.ensure_patrol(state, CONDUCTOR)

    assert (outcome, reason) == (conductor_patrol.ARMED, conductor_patrol.REASON_NO_LOOP)
    armed = svc.added[0]
    assert armed["slot_key"] == CONDUCTOR
    assert armed["watch"] == conductor_patrol.PATROL_WATCH
    assert armed["message"] == conductor_patrol.PATROL_MESSAGE
    assert armed["default_patrol"] is True

    conductor_wake.reset_for_tests()
    work_ledger.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    created = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="t", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER
    )
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status="done", summary="s")
    binding = work_ledger.read_binding(WORKER)
    assert binding == (CONDUCTOR, item_id)

    assert await conductor_wake._fire(svc, binding[0], binding[1]) == "loop-1"
    assert svc.fired == ["loop-1"]


def test_an_extra_is_outside_the_wake_reset_set(monkeypatch):
    """What a root on an extra does NOT inherit. ``WAKE_RESET_AGENTS`` is its own named
    set, so a patrol wake of such a root drops no conversation of its own
    (``session_directive_apply_slot``), its self-arm writes no keystone-gated record
    (``autonudge_authz``) and the idle context cap leaves it alone
    (``chat_turn/context_cap``)."""
    from kiro_crew.autonudge_selfarm import WAKE_RESET_AGENTS

    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert LEAD in crew_mode.conductor_agents()
    assert LEAD not in WAKE_RESET_AGENTS
    assert crew_mode.DEFAULT_CREW_MODE_AGENT in WAKE_RESET_AGENTS


def test_a_config_object_carrying_no_such_key_names_no_extra(monkeypatch):
    """A reader hands its own stand-in config in (a slot frame's, an agent catalog's):
    one without the attribute names no extra rather than keeping the last read's."""
    _extras(monkeypatch, LEAD)
    _usable(LEAD)

    assert crew_mode.extra_crew_mode_agents(SimpleNamespace(agent=None)) == frozenset()
    assert crew_mode.configured_extra_agents() == ()
    assert crew_mode.conductor_agents() == _shipped_set()
