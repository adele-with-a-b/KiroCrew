"""The ``dashboard`` keys behind Settings > Notifications > Needs you.

Eight stored choices with their defaults. A bad stored value loads the way its
neighbour of the same kind does (``show_unread_dot`` for a boolean, ``session_sort``
for a closed list). The dashboard's config route checks each one, a change reaches
open dashboards in a ``config`` refresh frame with no restart, and no change card
can carry one: only the owner's own settings write them.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from _hot_reload_helpers import write_config as _write
from aiohttp.test_utils import TestClient, TestServer
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name
from test_config_patch import _make_app_with_state, _patch, tmp_config  # noqa: F401

from kiro_crew import change_card_catalog as catalog
from kiro_crew.config import KiroCrewConfig, live
from kiro_crew.config.live import ConfigChange
from kiro_crew.config.schema import SCHEMA_REGISTRY, requires_restart
from kiro_crew.dashboard.change_cards_settings import resolve_setting
from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

DEFAULTS = {
    "needs_you_group": True,
    "tab_title_count": "needs_you",
    "unread_dot_style": "quiet",
    "needs_you_count_labelled": True,
    "needs_you_note": True,
    "needs_you_banner": True,
    "needs_you_push": True,
    "needs_you_push_hide_words": False,
}
#: A stored value that is not the default, for each key.
CHANGED = {
    "needs_you_group": False,
    "tab_title_count": "unread",
    "unread_dot_style": "bright",
    "needs_you_count_labelled": False,
    "needs_you_note": False,
    "needs_you_banner": False,
    "needs_you_push": False,
    "needs_you_push_hide_words": True,
}
CHOICES = {
    "tab_title_count": ["needs_you", "unread", "off"],
    "unread_dot_style": ["quiet", "bright"],
}
BOOLEANS = [key for key in DEFAULTS if key not in CHOICES]
NEEDS_YOU_KEYS = tuple(f"dashboard.{key}" for key in DEFAULTS)


def _store(cfg_path: Path, dashboard: dict) -> None:
    cfg_path.write_text(json.dumps({"dashboard": dashboard}), encoding="utf-8")


# -- 1. load: defaults, stored values, bad values -----------------------------


def test_the_keys_are_the_eight_of_the_design() -> None:
    from kiro_crew.config import sections

    assert getattr(sections, "NEEDS_YOU_KEYS", None) == NEEDS_YOU_KEYS


def test_an_absent_key_loads_its_default(tmp_config) -> None:  # noqa: F811
    _store(tmp_config, {})
    loaded = KiroCrewConfig.load().dashboard
    built = KiroCrewConfig().dashboard
    for key, default in DEFAULTS.items():
        assert getattr(loaded, key) == default, key
        assert getattr(built, key) == default, key


def test_a_stored_value_survives_a_load_and_a_save(tmp_config) -> None:  # noqa: F811
    _store(tmp_config, dict(CHANGED))
    KiroCrewConfig.load().save()
    saved = json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"]
    reloaded = KiroCrewConfig.load().dashboard
    for key, value in CHANGED.items():
        assert saved[key] == value, key
        assert getattr(reloaded, key) == value, key


@pytest.mark.parametrize("bad", ["false", 0, None, ["x"]])
def test_a_wrong_type_on_a_boolean_loads_as_show_unread_dot_does(
    tmp_config, bad  # noqa: F811
) -> None:
    _store(tmp_config, {"show_unread_dot": bad, **{key: bad for key in BOOLEANS}})
    loaded = KiroCrewConfig.load().dashboard
    assert loaded.show_unread_dot is True
    for key in BOOLEANS:
        assert getattr(loaded, key) is DEFAULTS[key], key


@pytest.mark.parametrize("bad", ["loud", "", "UNREAD", 1, None])
def test_a_word_off_the_list_loads_as_session_sort_does(tmp_config, bad) -> None:  # noqa: F811
    _store(tmp_config, {"session_sort": bad, **{key: bad for key in CHOICES}})
    loaded = KiroCrewConfig.load().dashboard
    assert loaded.session_sort == "date-desc"
    for key in CHOICES:
        assert getattr(loaded, key) == DEFAULTS[key], key


def test_each_list_is_the_fields_enum() -> None:
    by_path = {entry.path: entry for entry in SCHEMA_REGISTRY}
    for key, values in CHOICES.items():
        assert list(by_path[f"dashboard.{key}"].enum_values) == values, key


# -- 2. the dashboard's config route checks each key --------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("key", list(DEFAULTS))
async def test_a_good_value_is_stored_and_loaded(tmp_config, key) -> None:  # noqa: F811
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, f"dashboard.{key}", CHANGED[key])
        assert resp.status == 200, await resp.text()
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"]
    assert stored[key] == CHANGED[key]
    assert getattr(KiroCrewConfig.load().dashboard, key) == CHANGED[key]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", BOOLEANS)
async def test_a_non_boolean_is_refused_as_for_show_unread_dot(
    tmp_config, key  # noqa: F811
) -> None:
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        assert (await _patch(client, f"dashboard.{key}", CHANGED[key])).status == 200
        assert (await _patch(client, f"dashboard.{key}", "false")).status == 400
        assert (await _patch(client, "dashboard.show_unread_dot", "false")).status == 400
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"]
    assert stored[key] is CHANGED[key]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", list(CHOICES))
async def test_a_word_off_the_list_is_refused_as_for_session_sort(
    tmp_config, key  # noqa: F811
) -> None:
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        for value in CHOICES[key]:
            assert (await _patch(client, f"dashboard.{key}", value)).status == 200, value
        assert (await _patch(client, f"dashboard.{key}", "loud")).status == 400
        assert (await _patch(client, "dashboard.session_sort", "loud")).status == 400
    assert getattr(KiroCrewConfig.load().dashboard, key) == CHOICES[key][-1]


# -- 3. live: a refresh frame, no restart -------------------------------------


def _register(state: SimpleNamespace) -> dict:
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    return {s.name: s for s in app["config_watch_subscriptions"]}


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        push_refresh=MagicMock(),
        push_slots_update=MagicMock(),
        # The watcher's tear reporter clears the config-syntax bell after a clean parse.
        dismiss_notification=AsyncMock(return_value=(False, True)),
    )


def test_no_key_needs_a_restart() -> None:
    by_path = {entry.path: entry for entry in SCHEMA_REGISTRY}
    for path in NEEDS_YOU_KEYS:
        assert path in by_path, path
        assert not by_path[path].requires_restart, path
        assert not requires_restart(path), path


@pytest.mark.asyncio
@pytest.mark.parametrize("key", list(DEFAULTS))
async def test_a_change_from_outside_the_dashboard_pushes_a_config_refresh(
    cfg_file: Path, key: str
) -> None:
    state = _state()
    subs = _register(state)
    w = live.watch()
    w.prime(KiroCrewConfig.load())
    _write(
        cfg_file,
        {"agent": {"model": "model-a", "log_level": "INFO"}, "dashboard": {key: CHANGED[key]}},
    )
    change = await w.refresh_now()
    assert change is not None and change.changed == frozenset({f"dashboard.{key}"})
    assert getattr(change.new.dashboard, key) == CHANGED[key]
    assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
    # Only the labelled-question switch changes what the slot list says.
    assert state.push_slots_update.call_count == (1 if key == "needs_you_count_labelled" else 0)
    assert subs["dashboard.needs_you"].prefixes == NEEDS_YOU_KEYS


# -- 4. only the owner changes them --------------------------------------------


@pytest.mark.parametrize("path", NEEDS_YOU_KEYS)
def test_no_change_card_can_carry_one(path: str) -> None:
    assert path in {entry.path for entry in SCHEMA_REGISTRY}
    assert path not in _EDITABLE_CONFIG
    classified = (
        set(catalog._SETTING_ORDER)
        | set(catalog._CODE_EXEC_SETTINGS)
        | set(catalog._CANNOT_WIDEN_SETTINGS)
    )
    assert path not in classified
    with pytest.raises(catalog.CardCatalogError) as refused:
        resolve_setting({"path": path})
    assert refused.value.code == "setting_not_editable"


def test_an_older_writers_edit_of_one_is_not_adopted() -> None:
    from kiro_crew.config import loosening_provenance

    assert set(NEEDS_YOU_KEYS) <= {entry.path for entry in SCHEMA_REGISTRY}
    assert "dashboard.show_unread_dot" in loosening_provenance._OLDER_WRITER_KEYS
    assert not set(NEEDS_YOU_KEYS) & set(loosening_provenance._OLDER_WRITER_KEYS)


# -- 5. the one applier ---------------------------------------------------------


@pytest.mark.asyncio
async def test_the_one_applier_resends_the_slot_list_only_for_the_labelled_switch() -> None:
    state = _state()
    subs = _register(state)
    assert [name for name, sub in subs.items() if set(sub.prefixes) & set(NEEDS_YOU_KEYS)] == [
        "dashboard.needs_you"
    ]
    apply = subs["dashboard.needs_you"].callback()
    cfg = KiroCrewConfig()
    apply(ConfigChange(old=cfg, new=cfg, changed=frozenset(NEEDS_YOU_KEYS)))
    assert [c.args for c in state.push_refresh.call_args_list] == [("config",)]
    assert state.push_slots_update.call_count == 1
    others = frozenset(NEEDS_YOU_KEYS) - {"dashboard.needs_you_count_labelled"}
    apply(ConfigChange(old=cfg, new=cfg, changed=others))
    assert state.push_slots_update.call_count == 1, "only the labelled switch resends the list"
    apply(ConfigChange(old=cfg, new=cfg, changed=frozenset({"dashboard.show_unread_dot"})))
    assert state.push_refresh.call_count == 2, "an unrelated key pushes nothing"
