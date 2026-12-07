"""``work_ledger.remote_dispatch_bot_leads``: a lead of a Bot may use ``crew=``.

A lead is a chat a Bot's own chat opened while that Bot's "Workers can conduct"
switch is on. The crew caller check refuses one at five of its eight arms (3: opened
by another chat, 4: not a conductor mode chat, 5: on a private memory, 7: a tracked
worker, 8: the owner arm refuses any chat with an opener). With the setting on, a
lead passes those five as a conductor does, on its own Bot's memory only, in the
same turns a conductor may. With it off, every arm answers as before. Each test
drives the real session-control routes and the real gate, with the peer stubbed at
the carrier.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_dispatch_owner_grant as owner_grant
from member_memory_helpers import forget_declared_stores, write_member_home
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_crew_dispatch_owner_grant import (  # noqa: F401 -- fixtures and their helpers
    ADMITTED,
    UNVERIFIABLE,
    _default_patrol,
    _drive,
    _recorded,
    _turn,
    _wake,
    world,
)
from test_remote_dispatch_patrol_wake import record_home  # noqa: F401
from test_session_control_crew import (  # noqa: F401 -- ``env`` is a fixture
    _REAL_OWNER_CHECK,
    _call,
    _conductor_mode,
    _create,
    _no_item_names_it,
    env,
)

from kiro_crew import crew_mode, execution_context, members
from kiro_crew.config.paths import config_dir, data_home
from kiro_crew.config.section_builders import _build_work_ledger_config
from kiro_crew.dashboard import remote_dispatch_headroom as headroom
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.member_memory_auth import private_memory_store_for_session

BOT = "maxi"
OTHER_BOT = "bolt"


def _home(monkeypatch, *, conducts: bool = True) -> None:
    """Two Bots on their own private stores, with *conducts* as both Bots' switch."""
    payload = write_member_home(data_home(), BOT, OTHER_BOT)
    for name in (BOT, OTHER_BOT):
        payload["agents"][name]["worker_conducts"] = conducts
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    forget_declared_stores(monkeypatch)


def _settings(monkeypatch, read: dict[str, Any]) -> None:
    """The remote-dispatch keys as one read, from *read* on every call."""
    base = {
        f.name: getattr(headroom._DISABLED, f.name) for f in dataclasses.fields(headroom._DISABLED)
    }
    monkeypatch.setattr(
        headroom, "remote_dispatch_settings", lambda: SimpleNamespace(**{**base, **read})
    )


def _seat(monkeypatch, slot, bot: str) -> None:
    """*slot*'s execution record: its Bot's worker on *bot*'s store, as a create binds it."""
    own = execution_context.resolve_member_execution(_config(), bot)
    record = own.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)
    live = execution_context._live_key(_key(slot))
    monkeypatch.setitem(execution_context._LIVE_EXECUTIONS, live, record)


def _config():
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load()


def _make_lead(
    env, monkeypatch, slot=None, *, bot: str = BOT, store: str = "", opener: str = ""  # noqa: F811
):
    """*slot* (the caller by default) as a lead *bot*'s own chat opened, in an owner turn."""
    slot = slot if slot is not None else env.caller
    slot.agent, slot.agent_kind = MATE_WORKER_AGENT, "template"
    slot._created_by = opener or f"dashboard_member-{bot}"
    slot._lineage_minted = True
    members.write_dm_binding(bot, member=bot, slot_key=f"member-{bot}")
    members.note_worker_lineage(slot.key, slot._created_by)
    members.note_crewmate_worker_session(slot.key, store or bot)
    env.mounted[effective_session_key(slot)] = SimpleNamespace(member_dispatch_mounted=True)
    _seat(monkeypatch, slot, store or bot)
    slot._turn_owner_sent = slot._turn_user_sent = True
    return slot


@pytest.fixture
def leads(env, monkeypatch):  # noqa: F811 -- the imported fixture
    """The crew harness on the real owner check, with two Bots and the setting on."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    _home(monkeypatch)
    env.mounted = {}
    env.state.sessions.get_provider = env.mounted.get
    env.read = {"enabled": True, "bot_leads": True}
    _settings(monkeypatch, env.read)
    return env


def _refused(env, code: str, key: str | None = None) -> None:  # noqa: F811
    status, body = _call(env, "create", key=key, crew="lab")
    assert (status, body["code"]) == (403, code), body
    assert env.peer.calls == []


def _admitted(env) -> None:  # noqa: F811
    assert _create(env) == "chat-77"
    env.peer.calls.clear()


# ── the setting ──────────────────────────────────────────────────────────────


def test_the_setting_defaults_off_and_reads_only_a_real_bool():
    build = _build_work_ledger_config
    assert build({}).remote_dispatch_bot_leads is False
    assert build({"remote_dispatch_bot_leads": "true"}).remote_dispatch_bot_leads is False
    assert build({"remote_dispatch_bot_leads": True}).remote_dispatch_bot_leads is True


def test_the_setting_is_read_with_its_neighbours_and_needs_the_preview_switch(monkeypatch):
    section = _build_work_ledger_config(
        {"remote_dispatch": True, "remote_dispatch_bot_leads": True}
    )
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(work_ledger=section)),
    )
    assert headroom.remote_dispatch_settings().bot_leads is True
    section.remote_dispatch = False
    assert headroom.remote_dispatch_settings().bot_leads is False


# ── off equals today, at each of the five arms ───────────────────────────────


def _shape(env, monkeypatch, arm: str) -> None:  # noqa: F811
    """The caller as a lead holding the fact *arm* refuses it on today."""
    lead = _make_lead(env, monkeypatch)
    if arm == "3":
        assert lead._created_by.startswith("dashboard_member-")
    elif arm == "4":
        assert crew_mode.slot_is_crew_mode_root(lead) is False
    elif arm == "5":
        assert private_memory_store_for_session(_key(lead))
    elif arm == "7":
        monkeypatch.setattr(crew, "caller_is_bound_worker", lambda key: True)
    else:
        assert _REAL_OWNER_CHECK(lead) and lead._turn_owner_sent is True


@pytest.mark.parametrize("arm", ["3", "4", "5", "7", "8"])
def test_with_the_setting_off_a_lead_gets_todays_refusal(leads, monkeypatch, arm: str):
    _shape(leads, monkeypatch, arm)
    leads.read["bot_leads"] = False
    _refused(leads, "owner_only")
    leads.read["bot_leads"] = True
    _admitted(leads)


@pytest.mark.parametrize("arm", ["3", "4", "5", "7", "8"])
def test_with_the_setting_on_and_remote_dispatch_off_a_lead_gets_todays_refusal(
    leads, monkeypatch, arm: str
):
    _shape(leads, monkeypatch, arm)
    leads.read["enabled"] = False
    _refused(leads, "owner_only")
    leads.read["enabled"] = True
    _admitted(leads)


# ── on: each arm lets a lead pass ────────────────────────────────────────────


def test_arm_3_passes_a_chat_a_bots_own_chat_opened(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    assert lead._created_by and lead._lineage_minted
    _admitted(leads)


def test_arm_4_counts_a_lead_as_a_conductor(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    assert crew_mode.slot_is_crew_mode_root(lead) is False
    _admitted(leads)


def test_arm_5_passes_a_lead_on_its_own_bots_private_memory(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    assert private_memory_store_for_session(_key(lead)) == f"member-{BOT}"
    _admitted(leads)


def test_arm_7_passes_a_lead_its_bot_tracks_as_a_worker(leads, monkeypatch):
    _make_lead(leads, monkeypatch)
    monkeypatch.setattr(crew, "caller_is_bound_worker", lambda key: True)
    _admitted(leads)
    conductor = _conductor_mode(_busy(_slot(leads.state, "chat-9")))
    conductor._turn_owner_sent = conductor._turn_user_sent = True
    _refused(leads, crew.CALLER_IS_WORKER, key=_key(conductor))


def test_arm_8_asks_a_lead_only_that_the_owner_typed_its_turn(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    assert _REAL_OWNER_CHECK(lead), "the conductor's owner arm refuses any chat with an opener"
    _admitted(leads)
    lead._turn_owner_sent = False
    _refused(leads, crew.OWNER_UNVERIFIABLE)


# ── what stays refused with the setting on ───────────────────────────────────


def test_the_bots_own_chat_stays_refused(leads, monkeypatch):
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    thread = _busy(_slot(leads.state, f"member-{BOT}", mode=members.DM_SLOT_MODE))
    thread._turn_owner_sent = thread._turn_user_sent = True
    _refused(leads, "owner_only", key=_key(thread))


def test_a_leads_own_worker_stays_refused(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    _admitted(leads)
    worker = _busy(_slot(leads.state, "chat-w"))
    _make_lead(leads, monkeypatch, worker, opener=_key(lead))
    assert not members.is_thread_born_worker_session(worker.key)
    _refused(leads, "owner_only", key=_key(worker))


@pytest.mark.parametrize("shape", ["opened_by_a_chat", "another_bots_memory", "conductor_on_a_bot"])
def test_any_other_opened_chat_or_private_memory_stays_refused(leads, monkeypatch, shape: str):
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    other = _busy(_slot(leads.state, "chat-o"))
    other._turn_owner_sent = other._turn_user_sent = True
    if shape == "opened_by_a_chat":
        _make_lead(leads, monkeypatch, other, opener="dashboard_chat-9")
        code = "owner_only"
    elif shape == "another_bots_memory":
        # Opened by this Bot's chat, running on the other Bot's store.
        _make_lead(leads, monkeypatch, other, store=OTHER_BOT)
        code = "private_memory"
    else:
        _conductor_mode(other)
        _seat(monkeypatch, other, BOT)
        code = "private_memory"
    _refused(leads, code, key=_key(other))


@pytest.mark.parametrize("when", ["never_conducted", "turned_off_since_its_start"])
def test_a_worker_of_a_bot_whose_switch_is_off_stays_refused(leads, monkeypatch, when: str):
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    if when == "never_conducted":
        leads.mounted.clear()
    _home(monkeypatch, conducts=False)
    _refused(leads, "owner_only")


def test_a_lead_reaches_only_the_crew_chats_it_opened(leads, monkeypatch):
    _make_lead(leads, monkeypatch)
    _no_item_names_it(monkeypatch)
    conductor = _conductor_mode(_busy(_slot(leads.state, "chat-9")))
    conductor._turn_owner_sent = conductor._turn_user_sent = True
    leads.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    assert _call(leads, "create", key=_key(conductor), crew="lab")[0] == 200
    leads.peer.calls.clear()
    status, body = _call(leads, "send", crew="lab", target="chat-77", message="hi")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert leads.peer.calls == []
    leads.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-88"})
    assert _call(leads, "create", crew="lab")[0] == 200
    assert _call(leads, "send", crew="lab", target="chat-88", message="hi")[0] == 200


# ── the turns: the conductor's own three kinds ───────────────────────────────


@pytest.fixture
def lead_world(world, monkeypatch):  # noqa: F811 -- the imported fixture
    """The owner-grant world with its caller made a lead, all four switches on."""
    _home(monkeypatch)
    world.mounted = {}
    world.state.sessions.get_provider = world.mounted.get
    world.settings["bot_leads"] = True
    _settings(monkeypatch, world.settings)
    _make_lead(world, monkeypatch)
    _turn(world)
    return world


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_leads_other_turns_count_only_after_an_owner_turn_it_dispatched_in(
    lead_world, arm: str
):
    patrol = await _default_patrol(lead_world)
    await _wake(lead_world, arm)
    assert await _drive(lead_world) == UNVERIFIABLE, "its Bot's messages alone open nothing"

    _turn(lead_world, owner=True)
    status, body = await owner_grant._call(
        lead_world, "create", crew="lab", work_item="it_0000abcd"
    )
    assert status == 200, body
    assert _recorded(patrol)

    await _wake(lead_world, arm)
    assert await _drive(lead_world) == ADMITTED
