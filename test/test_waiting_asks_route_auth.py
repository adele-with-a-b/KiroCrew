"""The quiet route of ``contributes.waitingAsks`` is the gateway's alone to call."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.apps import routes, routes_proxy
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
