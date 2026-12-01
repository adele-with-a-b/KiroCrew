"""A Bot's sessions leave the person's own session list unless a switch keeps them.

The sessions a live Bot thread opens are listed on its Sessions tab and its side
panel's Sessions tab (``crew_mode.list_view``, ``test_chat_slots_crew_view``). While
``dashboard.show_bot_sessions_in_list`` is on, every Bot's are listed in the
person's list too and the per-Bot switches do not apply; while it is off, each
Bot's own ``show_sessions_in_list`` decides for that Bot. A ``false`` an older build
stored while the switch was off by default is cleared once at the first load, and a
``false`` set after that is kept.
"""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import crew_mode
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.config.paths import config_dir


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


#: The sidecar that records the one-shot clear of a pre-default ``false`` (config.md).
_CLEARED_MARKER = "bot_sessions_listed_migrated.json"


def _home_past_the_clear() -> KiroCrewConfig:
    """A home whose first load of a config file has recorded the one-shot clear, so a
    ``false`` stored from here on is the person's own."""
    KiroCrewConfig.load().save()
    cfg = KiroCrewConfig.load()
    assert (config_dir() / _CLEARED_MARKER).exists()
    return cfg


def test_the_per_bot_switch_defaults_on_when_the_bot_config_omits_it():
    assert KiroCrewAgentConfig(kiro_agent="kirocrew").show_sessions_in_list is True
    cfg = KiroCrewConfig.load()
    cfg.agents["ada"] = KiroCrewAgentConfig(kiro_agent="kirocrew", workspace="default")
    cfg.save()
    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agents"]["ada"].pop("show_sessions_in_list", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is True


@pytest.mark.parametrize(
    ("stored", "want"), [(True, True), (False, False), ("yes", True), (0, True)]
)
def test_a_stored_per_bot_switch_loads_only_a_real_bool(stored, want):
    cfg = _home_past_the_clear()
    cfg.agents["ada"] = KiroCrewAgentConfig(kiro_agent="kirocrew", workspace="default")
    cfg.save()
    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agents"]["ada"]["show_sessions_in_list"] = stored
    path.write_text(json.dumps(data), encoding="utf-8")
    assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is want


def _home_an_older_build_saved(**stored: object):
    """A home whose Bot rows an older build saved, before the switch was on by default.

    Every save writes every field (``to_dict`` -> ``asdict``), so each row carries the
    value given here, and no load has recorded the clear yet.
    """
    cfg = KiroCrewConfig.load()
    for name in stored:
        cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="kirocrew", workspace="default")
    cfg.save()
    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for name, value in stored.items():
        data["agents"][name]["show_sessions_in_list"] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    (config_dir() / _CLEARED_MARKER).unlink(missing_ok=True)
    return path


def test_a_false_an_older_build_stored_is_cleared_at_start_so_the_bot_is_listed(monkeypatch):
    path = _home_an_older_build_saved(ada=False, bea=True)

    cfg = KiroCrewConfig.load()

    assert cfg.agents["ada"].show_sessions_in_list is True
    assert cfg.agents["bea"].show_sessions_in_list is True
    monkeypatch.setattr(crew_mode, "_live_cfg", lambda: cfg)
    assert crew_mode.mate_lists_sessions("ada") is True
    rows = json.loads(path.read_text(encoding="utf-8"))["agents"]
    assert "show_sessions_in_list" not in rows["ada"]
    assert rows["ada"]["kiro_agent"] == "kirocrew"
    assert rows["bea"]["show_sessions_in_list"] is True
    assert (config_dir() / _CLEARED_MARKER).exists()


@pytest.mark.asyncio
async def test_a_false_set_after_the_clear_stays_false_across_a_restart():
    _home_an_older_build_saved(ada=False)
    assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is True

    async with TestClient(TestServer(_crud_app())) as client:
        off = await client.put("/api/agents/ada", json={"show_sessions_in_list": False})
        assert off.status == 200

    for _restart in range(2):
        assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is False


def test_the_clear_runs_once():
    path = _home_an_older_build_saved(ada=False)
    assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is True
    marker = config_dir() / _CLEARED_MARKER
    recorded = marker.read_bytes()

    # A false any writer stores after the clear is never cleared again.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agents"]["ada"]["show_sessions_in_list"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    for _restart in range(2):
        assert KiroCrewConfig.load().agents["ada"].show_sessions_in_list is False

    rows = json.loads(path.read_text(encoding="utf-8"))["agents"]
    assert rows["ada"]["show_sessions_in_list"] is False
    assert marker.read_bytes() == recorded


def _crud_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

    app = web.Application()
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    return app


@pytest.mark.asyncio
async def test_the_update_api_saves_the_per_bot_switch_and_refuses_a_non_bool():
    cfg = KiroCrewConfig.load()
    cfg.agents["existing"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", workspace="default", memory_store="default"
    )
    cfg.save()
    async with TestClient(TestServer(_crud_app())) as client:
        bad = await client.put("/api/agents/existing", json={"show_sessions_in_list": "yes"})
        assert bad.status == 400
        assert (await bad.json())["code"] == "invalid_show_sessions_in_list"
        resp = await client.put("/api/agents/existing", json={"show_sessions_in_list": True})
        assert resp.status == 200
    assert KiroCrewConfig.load().agents["existing"].show_sessions_in_list is True


def _rows(listed: object) -> list[dict]:
    mate = {"key": "dm-ada", "mode": "member", "agent": "ada"}
    if listed is not None:
        mate[crew_mode.MATE_LISTED_FIELD] = listed
    return [
        mate,
        {"key": "chat-1", crew_mode.MATE_ROOT_FIELD: "dm-ada"},
        {"key": "chat-2", crew_mode.MATE_ROOT_FIELD: "dm-gone"},
        {"key": "chat-3"},
    ]


@pytest.mark.parametrize("listed", [None, False, "yes"])
def test_a_live_mate_threads_sessions_leave_a_persons_list_unless_listed(listed) -> None:
    assert [r["key"] for r in crew_mode.list_view(_rows(listed), "", agent=False)] == [
        "dm-ada",
        "chat-2",
        "chat-3",
    ]


def test_show_bot_sessions_in_list_keeps_them_in_a_persons_list() -> None:
    assert [r["key"] for r in crew_mode.list_view(_rows(True), "", agent=False)] == [
        "dm-ada",
        "chat-1",
        "chat-2",
        "chat-3",
    ]


def test_a_stamp_under_another_name_changes_nothing() -> None:
    rows = _rows(None)
    rows[0]["show_sessions_in_list"] = True
    assert "chat-1" not in [r["key"] for r in crew_mode.list_view(rows, "", agent=False)]


@pytest.mark.parametrize(
    ("everyone", "own", "stamped"),
    [
        (True, False, True),
        (True, True, True),
        (False, True, True),
        (False, False, False),
        ("yes", "yes", False),
    ],
)
def test_stamp_rows_lists_a_bots_sessions_when_global_is_on_else_by_its_own_switch(
    _floor_monkeypatch, everyone, own, stamped
) -> None:
    cfg = KiroCrewConfig()
    cfg.dashboard.show_bot_sessions_in_list = everyone
    cfg.agents["ada"] = KiroCrewAgentConfig(kiro_agent="kirocrew", show_sessions_in_list=own)
    _floor_monkeypatch.setattr(crew_mode, "_live_cfg", lambda: cfg)
    rows = [
        {"key": "dm-ada", "mode": "member", "agent": "ada"},
        {"key": "chat-1", "created_by": "dm-ada"},
        {"key": "chat-3"},
    ]
    crew_mode.stamp_rows(rows, parents={}, saved_creators={}, tree_slots=())
    assert rows[0][crew_mode.MATE_LISTED_FIELD] is stamped
    assert rows[1][crew_mode.MATE_ROOT_FIELD] == "dm-ada"
    assert crew_mode.MATE_LISTED_FIELD not in rows[1]
    assert crew_mode.MATE_LISTED_FIELD not in rows[2]


def test_the_switch_defaults_off_and_loads_only_a_real_bool() -> None:
    assert KiroCrewConfig().dashboard.show_bot_sessions_in_list is False
    path = config_dir() / "config.json"
    for stored, want in [(True, True), ("yes", False), (1, False)]:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.setdefault("dashboard", {})["show_bot_sessions_in_list"] = stored
        path.write_text(json.dumps(data), encoding="utf-8")
        assert KiroCrewConfig.load().dashboard.show_bot_sessions_in_list is want


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("dashboard.show_bot_sessions_in_list", "dashboard.show_bot_sessions_in_list"),
        ("agents.show_sessions_in_list", "agents.ada.show_sessions_in_list"),
    ],
)
def test_a_flip_of_either_switch_re_sends_the_slot_list(name, path) -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.dashboard.server import _register_config_watch

    state = SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        push_slots_update=MagicMock(),
        push_refresh=MagicMock(),
        set_dynamic_cards_enabled=MagicMock(),
    )
    app = web.Application()
    _register_config_watch(app, state, None)
    (sub,) = [s for s in app["config_watch_subscriptions"] if s.name == name]
    cfg = KiroCrewConfig()
    apply = sub.callback()
    apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"agents.ada.workspace"})))
    state.push_slots_update.assert_not_called()
    apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({path})))
    state.push_slots_update.assert_called_once_with()
    state.push_refresh.assert_called_once_with("agents")
