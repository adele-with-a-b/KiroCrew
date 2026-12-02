"""The quiet route of ``contributes.waitingAsks`` is the gateway's alone to call."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import routes, routes_proxy
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.manifest_waiting_asks import WaitingAsksConfig


def _manifest(block: object) -> SimpleNamespace:
    return SimpleNamespace(
        contributes=SimpleNamespace(waitingAsks=WaitingAsksConfig.from_value(block))
    )


_BLOCK = {
    "path": "~/.example-app/store.db",
    "format": "sqlite",
    "schema": 1,
    "chats": "door_chats_v1",
    "waiting": "door_waiting_v1",
    "quietRoute": "/quiet",
}


def test_the_proxy_refuses_the_quiet_route(monkeypatch: pytest.MonkeyPatch) -> None:
    # Patched through the facade: it is the one place every holder of the name follows.
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: _manifest(_BLOCK))
    # The proxy's path is the part after ``/api/``: the route as declared.
    assert routes_proxy._is_waiting_asks_route("fixture", "quiet")
    assert routes_proxy._is_waiting_asks_route("fixture", ".//quiet/extra")
    assert not routes_proxy._is_waiting_asks_route("fixture", "quiet-ui")
    assert not routes_proxy._is_waiting_asks_route("fixture", "questions")


@pytest.mark.asyncio
async def test_a_call_to_the_quiet_route_through_the_proxy_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The address a page, an app token or an agent would use: ``/apps/<app>/api/quiet``."""
    manifest = AppManifest.from_dict(
        {
            "name": "fixture",
            "version": "1.0.0",
            "displayName": "Fixture",
            "description": "d",
            "backend": {"entryPoint": "backend/server.py", "healthCheck": "/health"},
            "contributes": {"waitingAsks": _BLOCK},
        }
    )
    assert manifest.validate() == []
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: manifest)
    audits: list[dict] = []
    monkeypatch.setattr(
        routes_proxy, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: audits.append(k))
    )
    request = make_mocked_request(
        "POST", "/apps/fixture/api/quiet", match_info={"name": "fixture", "path": "quiet"}
    )
    response = await routes_proxy.handle_app_api_proxy(request)
    assert response.status == 403
    assert json.loads(response.text)["code"] == "waiting_asks_route"
    assert [(a["operation"], a["outcome"]) for a in audits] == [
        ("app_proxy_waiting_asks_route", "denied")
    ]


def test_an_app_that_declares_no_store_has_no_refused_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: _manifest(None))
    assert not routes_proxy._is_waiting_asks_route("fixture", "quiet")
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: None)
    assert not routes_proxy._is_waiting_asks_route("fixture", "quiet")


def test_a_block_with_an_error_refuses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = {**_BLOCK, "format": "json"}
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: _manifest(bad))
    assert not routes_proxy._is_waiting_asks_route("fixture", "quiet")
