"""``dashboard.show_thinking_inline``: the Show Thinking Inline switch, kept per workspace.

``""`` means never chosen on this workspace, so each browser's own stored choice
holds; ``"on"`` and ``"off"`` are the switch's two positions. This file covers the
default, the load path, the generated schema, the PUT/GET wiring on
``/api/dashboard/config`` and that the unauthenticated boot payload leaves it out.
The route fixtures are borrowed, as ``test_file_links_dashboard_config.py`` does.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_dashboard_files_coverage import config_client_app, mock_sel  # noqa: F401 -- fixtures

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import core as core_mod

FIELD = "show_thinking_inline"


@pytest.fixture()
def cfg_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=p):
        yield p


def test_default_is_never_chosen():
    assert getattr(KiroCrewConfig().dashboard, FIELD) == ""


def test_absent_key_loads_never_chosen(cfg_file):
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) == ""


@pytest.mark.parametrize("value", ["on", "off"])
def test_save_load_round_trip(cfg_file, value):
    cfg = KiroCrewConfig()
    setattr(cfg.dashboard, FIELD, value)
    cfg.save()

    raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert raw["dashboard"][FIELD] == value
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) == value


@pytest.mark.parametrize("junk", [True, False, "yes", "ON", 1, None, ["on"]])
def test_junk_loads_never_chosen(cfg_file, junk):
    cfg_file.write_text(json.dumps({"dashboard": {FIELD: junk}}), encoding="utf-8")
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) == ""


def test_in_generated_schema():
    from kiro_crew.config.schema import JSON_SCHEMA

    node = JSON_SCHEMA["properties"]["dashboard"]["properties"][FIELD]
    assert node["type"] == "string"
    assert node["default"] == ""
    assert node["enum"] == ["", "on", "off"]
    assert node["x-meta"]["label"] == "Show Thinking Inline"


@pytest.mark.asyncio
async def test_the_route_keeps_the_three_values_and_refuses_anything_else(
    config_client_app,  # noqa: F811
):
    async with TestClient(TestServer(config_client_app)) as client:
        for bad in ("yes", "ON", True, 1, None, ["on"]):
            resp = await client.put("/api/dashboard/config", json={FIELD: bad})
            assert resp.status == 400, bad
            assert (await resp.json())["code"] == f"invalid_{FIELD}", bad
        for good in ("on", "off", ""):
            resp = await client.put("/api/dashboard/config", json={FIELD: good})
            assert resp.status == 200, good
            got = await (await client.get("/api/dashboard/config")).json()
            assert got[FIELD] == good


@pytest.mark.asyncio
async def test_the_unauthenticated_boot_payload_leaves_the_key_out(cfg_file):
    cfg_file.write_text(json.dumps({"dashboard": {FIELD: "on"}}), encoding="utf-8")
    resp = await core_mod.api_theme_boot(MagicMock(spec=web.Request))
    assert resp.status == 200
    assert FIELD not in json.loads(resp.body)
