"""``work_ledger.remote_dispatch_bot_leads``: a lead of a Bot may use ``crew=``.

A lead is a chat a Bot's own chat opened while that Bot's "Workers can conduct"
switch is on. The crew caller check refuses one at five of its eight arms (3: opened
by another chat, 4: not a conductor mode chat, 5: on a private memory, 7: a tracked
worker, 8: the owner arm refuses any chat with an opener). With the setting on, a
lead passes those five as a conductor does, on its own Bot's memory only, in the
same turns a conductor may, and opens a worker there only bound to an item of its
own board. With it off, a lead is refused at arm 3 as before, and a chat that is no
lead gets today's code at every arm either way. Each test drives the real
session-control routes and the real gate, with the peer stubbed at the carrier.
"""

from __future__ import annotations

import asyncio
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
    _recorded,
    _turn,
    _wake,
    world,
)
from test_remote_dispatch_close import _status, _switch_on, peer_list  # noqa: F401
from test_remote_dispatch_patrol_wake import record_home  # noqa: F401
from test_session_control_crew import (  # noqa: F401 -- ``env`` is a fixture
    _REAL_OWNER_CHECK,
    INSTANCE,
    _call,
    _conductor_mode,
    _no_item_names_it,
    env,
)

from kiro_crew import (
    autonudge_selfarm,
    conductor_patrol,
    crew_mode,
    execution_context,
    mate_worker_conducts,
    member_memory_auth,
    members,
    session_ledger,
)
from kiro_crew.config.paths import config_dir, data_home
from kiro_crew.config.section_builders import _build_work_ledger_config
from kiro_crew.dashboard import remote_dispatch_headroom as headroom
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import crew_workers_remote, remote_dispatch_lead
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.dashboard.handlers import remote_ingest, remote_puller
from kiro_crew.execution_context import MemoryStoreRef
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.member_memory_auth import private_memory_store_for_session

BOT = "fern"
OTHER_BOT = "bolt"
ITEM = "it_0000abcd"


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


def _config():
    from kiro_crew.config.loader import KiroCrewConfig

    return KiroCrewConfig.load()


def _own(bot: str):
    return execution_context.resolve_member_execution(_config(), bot)


def _seat(monkeypatch, slot, bot: str, **replace: Any) -> None:
    """*slot*'s execution record: its Bot's worker on *bot*'s store, as a create binds it."""
    record = _own(bot).with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)
    live = execution_context._live_key(_key(slot))
    monkeypatch.setitem(
        execution_context._LIVE_EXECUTIONS, live, dataclasses.replace(record, **replace)
    )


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


def _bound_create(env, monkeypatch) -> None:  # noqa: F811
    """A create with ``work_item=`` binds a fresh chat, as the crew's mailbox does."""
    env.peer_slots = getattr(env, "peer_slots", 0)

    async def bound(state, mgr, board, instance_id, item_id, create):
        env.peer_slots += 1
        key = f"chat-b{env.peer_slots}"
        return key, {"key": key}, SimpleNamespace(item_id=item_id, title="item one")

    monkeypatch.setattr(remote_ingest, "create_bound", bound)
    monkeypatch.setattr(remote_puller, "ensure_running", lambda st, board="": None)


@pytest.fixture
def leads(env, monkeypatch, peer_list):  # noqa: F811 -- the imported fixtures
    """The crew harness on the real owner check, with two Bots and the setting on."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    _switch_on(monkeypatch)
    _home(monkeypatch)
    env.mounted = {}
    env.state.sessions.get_provider = env.mounted.get
    env.read = {"enabled": True, "bot_leads": True}
    _settings(monkeypatch, env.read)
    _bound_create(env, monkeypatch)
    return env


def _refused(env, code: str, key: str | None = None) -> None:  # noqa: F811
    status, body = _call(env, "create", key=key, crew="lab", work_item=ITEM)
    assert (status, body["code"]) == (403, code), body
    assert env.peer.calls == []


def _admitted(env, key: str | None = None) -> str:  # noqa: F811
    status, body = _call(env, "create", key=key, crew="lab", work_item=ITEM)
    assert status == 200, body
    env.peer.calls.clear()
    return body["target"]


def _owner_tab(env, name: str = "chat-9"):  # noqa: F811
    """Another chat of the owner's own, no Bot's, in a turn the owner typed."""
    tab = _busy(_slot(env.state, name))
    tab._turn_owner_sent = tab._turn_user_sent = True
    return tab


def _status_reads_crews(env) -> bool:  # noqa: F811
    """Whether the caller's ``session_status`` read its crew chats' state there."""
    body = _status(env)
    assert body["crew_sessions"], "the lead opened a chat there"
    return {"read": True, "owner_turn_only": False}[body["crew_state"]]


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


# ── off: a lead is refused as today ──────────────────────────────────────────


@pytest.mark.parametrize("switch", ["bot_leads", "enabled"])
def test_with_the_setting_or_remote_dispatch_off_a_lead_is_refused_at_arm_3(
    leads, monkeypatch, switch: str
):
    """Off, a lead holding every lead fact gets the arm-3 refusal every opened chat gets."""
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    leads.read[switch] = False
    _refused(leads, "owner_only")
    assert _status_reads_crews(leads) is False
    leads.read[switch] = True
    assert _status_reads_crews(leads) is True
    _admitted(leads)


# ── on: a chat that is no lead gets today's code at arms 4, 5, 7 and 8 ───────


@pytest.mark.parametrize("arm", ["4", "5", "7", "8"])
def test_with_the_setting_on_a_chat_that_is_no_lead_gets_todays_code(leads, monkeypatch, arm: str):
    tab = _owner_tab(leads)
    if arm == "4":
        code = crew.CONDUCTOR_MODE_ONLY  # a plain owner tab
    elif arm == "5":
        _conductor_mode(tab)
        _seat(monkeypatch, tab, BOT)  # a Conductor on a Bot's memory
        code = "private_memory"
    elif arm == "7":
        _conductor_mode(tab)
        monkeypatch.setattr(crew, "caller_is_bound_worker", lambda key: True)
        code = crew.CALLER_IS_WORKER
    else:
        _conductor_mode(tab)
        tab._turn_owner_sent = False  # a Conductor turn the owner did not send
        code = crew.OWNER_UNVERIFIABLE
    _refused(leads, code, key=_key(tab))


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


def test_arm_8_asks_a_lead_only_that_the_owner_typed_its_turn(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    assert _REAL_OWNER_CHECK(lead), "the conductor's owner arm refuses any chat with an opener"
    _admitted(leads)
    assert _status_reads_crews(leads) is True
    lead._turn_owner_sent = False
    _refused(leads, crew.OWNER_UNVERIFIABLE)
    assert _status_reads_crews(leads) is False


# ── on: a lead's worker there is always bound to an item of its board ────────


def test_a_leads_create_without_an_item_of_its_board_is_refused(leads, monkeypatch):
    _make_lead(leads, monkeypatch)
    leads.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    status, body = _call(leads, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.LEAD_NEEDS_ITEM), body
    assert "work_item=" in body["error"] and "your board" in body["error"]
    assert leads.peer.calls == []
    assert _admitted(leads).startswith("chat-b")
    conductor = _conductor_mode(_owner_tab(leads))
    assert _call(leads, "create", key=_key(conductor), crew="lab")[0] == 200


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


@pytest.mark.parametrize(
    "shape",
    [
        "opened_by_a_chat",
        "opened_by_a_chat_with_a_stale_mark",
        "opened_by_a_bot_with_no_binding",
        "forked_by_a_lead",
        "minted_with_no_creator",
        "restored_with_an_unverified_creator",
        "running_as_another_bots_worker",
        "registry_names_another_bot",
        "record_names_another_bot",
        "on_another_bots_store",
        "on_a_store_no_bot_owns",
        "with_no_execution_record",
        "memory_unreadable",
        "incognito",
        "conductor_on_a_bot",
    ],
)
def test_any_other_opened_chat_or_private_memory_stays_refused(leads, monkeypatch, shape: str):
    lead = _make_lead(leads, monkeypatch)
    _admitted(leads)
    other = _owner_tab(leads, "chat-o")
    code = "owner_only"
    if shape == "opened_by_a_chat":
        _make_lead(leads, monkeypatch, other, opener="dashboard_chat-9")
    elif shape == "forked_by_a_lead":
        # A fork stamps its caller as the opener (session_tree ``_stamp``).
        _make_lead(leads, monkeypatch, other, opener=_key(lead))
        assert not members.is_thread_born_worker_session(other.key)
    elif shape == "minted_with_no_creator":
        _make_lead(leads, monkeypatch, other)
        other._created_by = ""
    elif shape == "restored_with_an_unverified_creator":
        # A restore whose creator the crew log does not confirm (session_revive).
        from kiro_crew.dashboard.session_control_parts.session_revive import UNVERIFIED_CREATOR

        _make_lead(leads, monkeypatch, other, opener=UNVERIFIED_CREATOR)
        other._lineage_minted = False
    elif shape == "opened_by_a_chat_with_a_stale_mark":
        # The thread-born mark and the kit held, the opener a plain chat: no lead, by
        # lead_bot's opener test and by its opener's Bot lookup too (a plain chat has
        # no Bot binding), so arm 3 refuses it as any chat another chat opened.
        _make_lead(leads, monkeypatch, other)
        other._created_by = "dashboard_chat-9"
    elif shape == "opened_by_a_bot_with_no_binding":
        _make_lead(leads, monkeypatch, other, opener="dashboard_member-ghost")
    elif shape == "running_as_another_bots_worker":
        # Opened by this Bot's chat, its worker record and store the other Bot's.
        _make_lead(leads, monkeypatch, other, store=OTHER_BOT)
    elif shape == "registry_names_another_bot":
        # Its record on this Bot's store, the registry naming the other Bot.
        _make_lead(leads, monkeypatch, other)
        members.note_crewmate_worker_session(other.key, OTHER_BOT)
    elif shape == "record_names_another_bot":
        # The record's member is the other Bot, its store this Bot's.
        _make_lead(leads, monkeypatch, other)
        member = _own(OTHER_BOT).member_id
        store = MemoryStoreRef(_own(BOT).store.store_id, member)
        _seat(monkeypatch, other, BOT, member_id=member, store=store)
        code = "private_memory"
    elif shape == "on_another_bots_store":
        # The record's member is this Bot, its store the other Bot's.
        _make_lead(leads, monkeypatch, other)
        member = _own(BOT).member_id
        store = MemoryStoreRef(_own(OTHER_BOT).store.store_id, member)
        _seat(monkeypatch, other, BOT, store=store)
        code = "private_memory"
    elif shape == "on_a_store_no_bot_owns":
        # Refused by the session-control surface before the gate, as a Conductor is.
        _make_lead(leads, monkeypatch, other)
        _seat(monkeypatch, other, BOT, member_id=None, store=MemoryStoreRef("shared-notes"))
        assert private_memory_store_for_session(_key(other)) == ""
        code = "member_scope_denied"
    elif shape == "with_no_execution_record":
        # Arm 5 reads no store for it, and a lead passes only on its own Bot's.
        _make_lead(leads, monkeypatch, other)
        live = execution_context._live_key(_key(other))
        monkeypatch.delitem(execution_context._LIVE_EXECUTIONS, live)
        assert private_memory_store_for_session(_key(other)) == ""
        code = "private_memory"
    elif shape == "memory_unreadable":
        _make_lead(leads, monkeypatch, other)

        def unreadable(key):
            raise OSError("unreadable")

        monkeypatch.setattr(member_memory_auth, "private_memory_store_for_session", unreadable)
        code = "private_memory"
    elif shape == "incognito":
        _make_lead(leads, monkeypatch, other)
        other.memory_mode = "incognito"
        code = "ephemeral_caller"
    else:
        _conductor_mode(other)
        _seat(monkeypatch, other, BOT)
        code = "private_memory"
    _refused(leads, code, key=_key(other))


@pytest.mark.parametrize("shape", ["forked_by_the_bots_chat", "restored_with_its_creator"])
def test_a_fork_or_restore_holding_a_leads_facts_is_a_lead(leads, monkeypatch, shape: str):
    """A fork stamps its caller, the Bot's chat here, as a create does (session_tree
    ``_stamp``), and also carries its source's link, the creator's session id and its
    Profile's posture; a restore re-marks the creator the crew log confirms, with no
    mint mark."""
    other = _make_lead(leads, monkeypatch, _owner_tab(leads, "chat-o"))
    if shape == "forked_by_the_bots_chat":
        # What a fork sets that a create does not (chat_fork ``forked_from``, ``_stamp``).
        other.forked_from = _key(leads.caller)
        other._created_by_sid = "sid-of-the-bots-chat"
        other._posture_inherited = False
    else:
        other._lineage_minted = False
    _admitted(leads, key=_key(other))


def test_a_conductor_on_a_store_no_bot_owns_gets_todays_answer(leads, monkeypatch):
    conductor = _conductor_mode(_owner_tab(leads))
    _seat(monkeypatch, conductor, BOT, member_id=None, store=MemoryStoreRef("shared-notes"))
    status, body = _call(leads, "create", key=_key(conductor), crew="lab")
    assert (status, body["code"]) == (403, "member_scope_denied"), body
    assert leads.peer.calls == []


@pytest.mark.parametrize("when", ["never_conducted", "turned_off_since_its_start"])
def test_a_worker_of_a_bot_whose_switch_is_off_stays_refused(leads, monkeypatch, when: str):
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    if when == "never_conducted":
        # No kit: the switch was off when it started, so its start took no mount.
        leads.mounted.clear()
    _home(monkeypatch, conducts=False)
    _refused(leads, "owner_only")


def test_a_worker_opened_while_its_bots_switch_was_off_stays_refused_with_it_on_now(
    leads, monkeypatch
):
    """Only its start differs from a lead's: the switch is on now, the start took no mount."""
    lead = _make_lead(leads, monkeypatch)
    _admitted(leads)
    leads.mounted.clear()
    assert members.conducting_worker_session(lead.key) is True
    assert mate_worker_conducts.holds_conducting_kit(leads.state, lead) is False
    _refused(leads, "owner_only")


@pytest.mark.parametrize("verb", ["send", "read", "stop", "close"])
def test_a_lead_reaches_only_the_crew_chats_it_opened(leads, monkeypatch, verb: str):
    _make_lead(leads, monkeypatch)
    _no_item_names_it(monkeypatch)
    conductor = _conductor_mode(_owner_tab(leads))
    leads.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    assert _call(leads, "create", key=_key(conductor), crew="lab")[0] == 200
    leads.peer.calls.clear()
    fields = {"message": "hi"} if verb == "send" else {}
    status, body = _call(leads, verb, crew="lab", target="chat-77", **fields)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched"), body
    assert leads.peer.calls == []
    own = _admitted(leads)
    assert _call(leads, "send", crew="lab", target=own, message="hi")[0] == 200


def test_a_lead_reaches_a_chat_by_an_item_only_on_its_own_board(leads, monkeypatch):
    """The fence's item path as it runs: each caller's own board is the one read."""
    lead = _make_lead(leads, monkeypatch)
    conductor = _conductor_mode(_owner_tab(leads))

    def item(slot: str):
        return SimpleNamespace(
            worker_instance_id=INSTANCE,
            worker_session_key=slot,
            is_terminal=False,
            retired_bindings=(),
        )

    boards = {
        session_ledger.ledger_key(_key(conductor)): [item("chat-c")],
        session_ledger.ledger_key(_key(lead)): [item("chat-l")],
    }
    monkeypatch.setattr(
        remote_ingest.work_ledger, "list_work_items", lambda board: boards.get(board, [])
    )
    status, body = _call(leads, "send", crew="lab", target="chat-c", message="hi")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched"), body
    assert leads.peer.calls == []
    assert _call(leads, "send", crew="lab", target="chat-l", message="hi")[0] == 200
    send = {"crew": "lab", "target": "chat-c", "message": "hi"}
    assert _call(leads, "send", key=_key(conductor), **send)[0] == 200


# ── what a lead's refusal says, and its audit ────────────────────────────────


def test_only_a_leads_owner_arm_refusal_says_to_send_again(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    lead._turn_owner_sent = False
    status, body = _call(leads, "create", crew="lab", work_item=ITEM)
    assert (status, body["code"]) == (403, crew.OWNER_UNVERIFIABLE), body
    assert body["error"].endswith(remote_dispatch_lead.LEAD_TURN_NOTICE)
    assert body["error"].startswith("crew= is open only to a turn the owner sent: ")
    # One sentence for both cases: a turn nobody typed, and a typed one another message joined.
    assert remote_dispatch_lead.LEAD_TURN_NOTICE.startswith(
        "This turn was not started by a message the owner typed, or another message has "
        "joined it since, so it may not reach another crew. "
    )

    conductor = _conductor_mode(_owner_tab(leads))
    conductor._turn_owner_sent = False
    status, body = _call(leads, "create", key=_key(conductor), crew="lab")
    assert (status, body["code"]) == (403, crew.OWNER_UNVERIFIABLE), body
    reason = _REAL_OWNER_CHECK(conductor)
    assert body["error"] == f"crew= is open only to a turn the owner sent: {reason}"
    plain = _owner_tab(leads, "chat-p")
    plain._created_by = "dashboard_chat-9"
    status, body = _call(leads, "create", key=_key(plain), crew="lab", work_item=ITEM)
    assert body["error"] == (
        "crew= is open only to the owner's own tab, not a session opened for someone else"
    )


def test_a_leads_admission_has_its_own_audit_mark(leads, monkeypatch):
    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(
        crew, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: logged.append(kw))
    )
    conductor = _conductor_mode(_owner_tab(leads))
    leads.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    assert _call(leads, "create", key=_key(conductor), crew="lab")[0] == 200
    assert [e for e in logged if e.get("resources") == "bot_lead"] == []
    _make_lead(leads, monkeypatch)
    _admitted(leads)
    marks = [e for e in logged if e.get("resources") == "bot_lead"]
    assert [(e["outcome"], e["tool_name"]) for e in marks] == [
        ("allowed", "session_control_crew_create")
    ]


# ── who is a lead: each fact ──────────────────────────────────────────────────


def test_a_chat_no_bots_chat_opened_reads_nothing(leads, monkeypatch):
    """A Conductor's own path reads no setting for the lead check."""
    reads: list[str] = []
    monkeypatch.setattr(headroom, "remote_dispatch_settings", lambda: reads.append("read"))
    conductor = _conductor_mode(_owner_tab(leads))
    assert asyncio.run(remote_dispatch_lead.lead_bot(leads.state, conductor)) is None
    assert reads == []


def test_a_bot_chat_with_no_binding_names_no_bot(leads):
    """No binding is an answer, not a failure the lead check swallows."""
    assert remote_dispatch_lead._opener_bot(f"dashboard_member-{BOT}") is None
    members.write_dm_binding(BOT, member=BOT, slot_key=f"member-{BOT}")
    assert remote_dispatch_lead._opener_bot(f"dashboard_member-{BOT}") == _own(BOT)


def test_a_lead_check_that_cannot_read_is_no_lead(leads, monkeypatch):
    _make_lead(leads, monkeypatch)

    def unreadable():
        raise OSError("unreadable")

    monkeypatch.setattr(headroom, "remote_dispatch_settings", unreadable)
    _refused(leads, "owner_only")


def test_a_lead_record_that_cannot_be_read_is_no_pass(leads, monkeypatch):
    lead = _make_lead(leads, monkeypatch)
    own = _own(BOT)
    store = own.store.store_id
    assert remote_dispatch_lead.runs_on_own_bots_memory(_key(lead), own, store) is True
    assert remote_dispatch_lead.runs_on_own_bots_memory("chat-none", own, store) is False

    def unreadable(key):
        raise OSError("unreadable")

    monkeypatch.setattr(execution_context, "read_session_execution", unreadable)
    assert remote_dispatch_lead.runs_on_own_bots_memory(_key(lead), own, store) is False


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


async def _lead_drive(env) -> list[tuple[str, int, str]]:  # noqa: F811
    """One create with an item of the lead's board, then read, send and close of it."""
    seen = []
    status, body = await owner_grant._call(env, "create", crew="lab", work_item=ITEM)
    seen.append(("create", status, body.get("code", "")))
    target = body.get("target", "chat-none")
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, {"title": "w", "messages": []})
    for verb, fields in (("read", {"limit": 5}), ("send", {"message": "go"}), ("close", {})):
        status, body = await owner_grant._call(env, verb, crew="lab", target=target, **fields)
        seen.append((verb, status, body.get("code", "")))
    return seen


async def _reads_crews(env) -> bool:  # noqa: F811
    """What ``session_status`` asks before it reads a crew, for the lead's own chat."""
    return await crew_workers_remote._may_read_crews(env.state, env.caller.key)


async def _owner_dispatch(env) -> Any:  # noqa: F811
    """A turn the owner typed in the lead's chat, in which it opens a worker there."""
    _turn(env, owner=True)
    assert await _reads_crews(env) is True
    status, body = await owner_grant._call(env, "create", crew="lab", work_item=ITEM)
    assert status == 200, body


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_leads_other_turns_count_only_after_an_owner_turn_it_dispatched_in(
    lead_world, arm: str
):
    patrol = await _default_patrol(lead_world)
    await _wake(lead_world, arm)
    assert await _lead_drive(lead_world) == UNVERIFIABLE, "its Bot's messages alone open nothing"
    assert await _reads_crews(lead_world) is False

    await _owner_dispatch(lead_world)
    assert _recorded(patrol)

    await _wake(lead_world, arm)
    assert await _lead_drive(lead_world) == ADMITTED
    assert await _reads_crews(lead_world) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_leads_record_from_before_the_setting_was_on_grants_nothing(lead_world, arm: str):
    """A turn the owner typed while the setting was off, in which the lead opened a
    worker here, writes the record a Conductor's wakes go by; a lead's need one
    written while it is on. A dispatch here alone writes one that counts."""
    patrol = await _default_patrol(lead_world)
    lead_world.settings["bot_leads"] = False
    await _local_dispatch(lead_world)
    assert _recorded(patrol)
    assert not autonudge_selfarm.is_recorded_lead_patrol(patrol.id, patrol.slot_key)

    lead_world.settings["bot_leads"] = True
    await _wake(lead_world, arm)
    assert await _lead_drive(lead_world) == UNVERIFIABLE
    assert await _reads_crews(lead_world) is False

    await _local_dispatch(lead_world)
    assert autonudge_selfarm.is_recorded_lead_patrol(patrol.id, patrol.slot_key)
    await _wake(lead_world, arm)
    assert await _lead_drive(lead_world) == ADMITTED


async def _local_dispatch(
    env, source: str = "session-create", *, typed: bool = True  # noqa: F811
) -> None:
    """A dispatch here in the lead's running turn, a turn the owner typed unless *typed*
    is false: the patrol arm a local ``session_create`` (or a ledger bind, *source*)
    runs once it committed, with the turn the route read at its entry."""
    if typed:
        _turn(env, owner=True)
    key = session_ledger.ledger_key(_key(env.caller))
    turn = conductor_patrol.dispatching_turn(env.state, key)
    assert turn is not None, "the route's own entry check admits this turn"
    outcome, _reason = await conductor_patrol.ensure_patrol(
        env.state, key, source=source, turn=turn
    )
    assert outcome == conductor_patrol.EXISTING


def _lead_marked(loop: Any) -> bool:
    return autonudge_selfarm.is_recorded_lead_patrol(loop.id, loop.slot_key)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["work-ledger-bind", "session-create"])
async def test_a_wakes_local_dispatch_never_makes_an_old_record_count(lead_world, source: str):
    """A record from before the setting gives the patrol's wake its mark; a ledger bind
    or local create in that wake writes the record but not the lead's mark."""
    patrol = await _default_patrol(lead_world)
    lead_world.settings["bot_leads"] = False
    await _local_dispatch(lead_world)
    lead_world.settings["bot_leads"] = True
    await _wake(lead_world, "patrol")
    assert lead_world.caller._turn_patrol_wake is True, "the old record marks the wake"
    await _local_dispatch(lead_world, source, typed=False)
    assert _recorded(patrol) and not _lead_marked(patrol)
    await _wake(lead_world, "patrol")
    assert await _lead_drive(lead_world) == UNVERIFIABLE


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["work-ledger-bind", "session-create"])
async def test_a_mark_a_typed_turn_gave_survives_a_wakes_local_dispatch(lead_world, source: str):
    patrol = await _default_patrol(lead_world)
    await _local_dispatch(lead_world)
    assert _lead_marked(patrol)
    await _wake(lead_world, "patrol")
    await _local_dispatch(lead_world, source, typed=False)
    assert _lead_marked(patrol)
    await _wake(lead_world, "patrol")
    assert await _lead_drive(lead_world) == ADMITTED


def test_a_write_with_no_lead_mark_keeps_the_one_the_entry_has(record_home):  # noqa: F811
    """The upsert neither raises a lead's mark nor drops it when *lead* is false."""
    selfarm = autonudge_selfarm
    selfarm.record_owner_patrol("plain", "chat-1")
    selfarm.record_owner_patrol("plain", "chat-1", lead=False)
    assert selfarm.is_recorded_owner_patrol("plain", "chat-1")
    assert not selfarm.is_recorded_lead_patrol("plain", "chat-1"), "never raised"
    selfarm.record_owner_patrol("marked", "chat-2", lead=True)
    selfarm.record_owner_patrol("marked", "chat-2", lead=False)
    assert selfarm.is_recorded_lead_patrol("marked", "chat-2"), "never dropped"


@pytest.mark.asyncio
async def test_a_turn_that_ends_during_the_lead_lookup_writes_no_record(lead_world, monkeypatch):
    """The writer looks the lead's Bot up before it checks the turn, so a turn that
    ends while the lookup awaits is seen as over and writes nothing."""
    patrol = await _default_patrol(lead_world)
    looked_up: list[str] = []
    real = remote_dispatch_lead.lead_bot

    async def ends_the_turn(state, slot):
        looked_up.append(slot.key)
        owner_grant._next_turn(lead_world, owner=True)
        return await real(state, slot)

    monkeypatch.setattr(remote_dispatch_lead, "lead_bot", ends_the_turn)
    await _local_dispatch(lead_world)
    assert looked_up == [lead_world.caller.key]
    assert not _recorded(patrol) and not _lead_marked(patrol)


def test_a_leads_mark_goes_with_its_grant_to_a_new_patrol(record_home):  # noqa: F811
    selfarm = autonudge_selfarm
    selfarm.record_owner_patrol("old", "chat-1", lead=True)
    assert selfarm.carry_owner_patrol("old", "new", "chat-1")
    assert selfarm.is_recorded_lead_patrol("new", "chat-1")
    selfarm.record_owner_patrol("plain", "chat-2")
    assert selfarm.carry_owner_patrol("plain", "plain-new", "chat-2")
    assert selfarm.is_recorded_owner_patrol("plain-new", "chat-2")
    assert not selfarm.is_recorded_lead_patrol("plain-new", "chat-2"), "a Conductor's has none"
