"""``dashboard.file_links_open_default_app``: where a chat file link opens.

On by default: a click opens the file in the default app for its type, and off
it opens in the side panel. This file covers the default, the load path, the
generated schema the Settings page reads, and the PUT/GET wiring (here and not
in the boolean-field tables of ``test_dashboard_files_coverage.py``, which sits
at the 2,000-line cap; its route fixtures are borrowed).
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_dashboard_files_coverage import config_client_app, mock_sel  # noqa: F401 -- fixtures

from kiro_crew.config.loader import KiroCrewConfig

FIELD = "file_links_open_default_app"


@pytest.fixture()
def cfg_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=p):
        yield p


def test_default_on():
    assert getattr(KiroCrewConfig().dashboard, FIELD) is True


def test_absent_key_loads_on(cfg_file):
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) is True


def test_save_load_round_trip_off(cfg_file):
    cfg = KiroCrewConfig()
    setattr(cfg.dashboard, FIELD, False)
    cfg.save()

    raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert raw["dashboard"][FIELD] is False
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) is False


def test_non_bool_falls_back_to_the_default(cfg_file):
    cfg_file.write_text(json.dumps({"dashboard": {FIELD: "no"}}), encoding="utf-8")
    assert getattr(KiroCrewConfig.load().dashboard, FIELD) is True


def test_in_generated_schema():
    from kiro_crew.config.schema import JSON_SCHEMA

    node = JSON_SCHEMA["properties"]["dashboard"]["properties"][FIELD]
    assert node["type"] == "boolean"
    assert node["default"] is True
    assert node["x-meta"]["label"]
    assert "do not save back" in node["x-meta"]["help"]


@pytest.mark.asyncio
async def test_the_route_refuses_a_non_boolean_and_keeps_a_boolean(config_client_app):  # noqa: F811
    async with TestClient(TestServer(config_client_app)) as client:
        resp = await client.put("/api/dashboard/config", json={FIELD: "yes"})
        assert resp.status == 400
        resp = await client.put("/api/dashboard/config", json={FIELD: 1})
        assert (await resp.json())["code"] == f"invalid_{FIELD}"
        resp = await client.put("/api/dashboard/config", json={FIELD: False})
        assert resp.status == 200
        got = await (await client.get("/api/dashboard/config")).json()
    assert got[FIELD] is False
