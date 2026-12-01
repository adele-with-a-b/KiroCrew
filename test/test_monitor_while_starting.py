"""Before the gateway publishes its loop service, the monitor tools say so, not "off".

The dashboard routes answer from the socket bind, and ``AutoNudgeService.start``
publishes the service only after it has restored the stored loops, late in the
gateway's start. In between ``get_instance()`` is None exactly as it is when the
``KIROCREW_AUTONUDGE`` setting switches auto-nudge off. A conductor that was told
"disabled" or "nothing armed" there armed a second loop over the one about to come
back. These tests set the not-yet-published state in the fixture (``get_instance``
answers None, the setting is on) and read each tool's reply through the real
session-monitor route and the transport's own error decode; the same three replies
with the setting off are pinned word for word.
"""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import autonudge, mcp_core, session_directive
from kiro_crew.autonudge_service.model import SERVICE_STARTING_MESSAGE
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard.handlers import autonudge as handlers
from kiro_crew.mcp_core_parts import gateway
from kiro_crew.mcp_tools import control

SLOT = "chat-1-123"
SESSION_KEY = f"dashboard:{SLOT}"
START_ARGS = {"message": "Read the work ledger and answer workers", "watch": "work-ledger"}


@pytest.fixture()
def bound(monkeypatch: pytest.MonkeyPatch) -> str:
    """The tools run on a dashboard session that resolves a binding."""
    monkeypatch.setattr(mcp_core, "_autonudge_binding_key", lambda sk: SLOT)
    monkeypatch.setattr(mcp_core, "_structured_monitor_binding_key", lambda sk: SLOT)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda *a, **k: SESSION_KEY)
    return SESSION_KEY


@pytest.fixture(params=["starting", "off"])
def no_service(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """No published service: switched on and not up yet, or switched off by the setting."""
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1" if request.param == "starting" else "0")
    monkeypatch.setattr(handlers, "_autonudge_get", lambda: None)
    monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    return str(request.param)


async def _reading() -> dict[str, Any]:
    """The real route's answer, as ``mcp_core._get`` hands it to the tools."""
    app = web.Application()
    app["state"] = None
    request = make_mocked_request(
        "GET", "/api/autonudge/session-monitor", app=app, headers={"X-Session-Key": SESSION_KEY}
    )
    request["internal_auth"] = True
    response = await handlers.api_session_monitor_get(request)
    assert isinstance(response, web.Response) and isinstance(response.body, bytes)
    if response.status == 200:
        return dict(json.loads(response.body.decode("utf-8")))
    error = urllib.error.HTTPError(
        "http://127.0.0.1/api/autonudge/session-monitor",
        response.status,
        "",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(response.body),
    )
    return gateway._http_error_body(error)


@pytest.mark.asyncio
async def test_monitor_inspect(bound: str, no_service: str, monkeypatch: pytest.MonkeyPatch):
    reading = await _reading()
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

    out = control.monitor_inspect("monitor_inspect", {})

    if no_service == "off":
        assert out == '{"enabled":false,"monitor":null}'
        return
    assert out == f"Error: Monitor inspection failed: {SERVICE_STARTING_MESSAGE}"
    assert "enabled" not in out


@pytest.mark.asyncio
async def test_monitor_start_tool(bound: str, no_service: str, monkeypatch: pytest.MonkeyPatch):
    reading = await _reading()
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **k: reading)

    out = control.monitor_start("monitor_start", dict(START_ARGS))

    if no_service == "off":
        # Unchanged: acked and emitted; the turn boundary refuses it as disabled.
        assert session_directive.decode(out, "monitor_start") is not None, out
        return
    # Refused in band: no directive exists that could land on a loop restored later.
    assert session_directive.decode(out, "monitor_start") is None, out
    assert out == f"monitor_start: NOT applied — {SERVICE_STARTING_MESSAGE}"


@pytest.mark.asyncio
async def test_monitor_start_at_the_turn_boundary(no_service: str):
    with pytest.raises(sda._DirectiveDenied) as denied:
        await sda._monitor_start(None, SESSION_KEY, dict(START_ARGS), producer_is_channel=False)

    if no_service == "off":
        assert str(denied.value) == "Monitor loop NOT armed: auto-nudge is disabled on this host."
        return
    assert str(denied.value) == f"Monitor loop NOT armed: {SERVICE_STARTING_MESSAGE}"


async def _watch() -> str:
    return await sda._monitor_watch(None, SESSION_KEY, {}, producer_is_channel=False)


async def _update() -> str:
    return await sda._monitor_update(None, SESSION_KEY, {"idle_secs": 900})


async def _stop() -> str:
    return await sda._monitor_stop(None, SESSION_KEY, {})


async def _autonudge_stop() -> str:
    return await sda._autonudge_stop(None, SESSION_KEY, {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("apply", "not_done"),
    [
        (_watch, "Structured monitor NOT armed"),
        (_update, "Cannot update monitor loop"),
        (_stop, "Monitor was not stopped"),
        (_autonudge_stop, "No auto-nudge loop was stopped"),
    ],
)
async def test_the_other_monitor_appliers(no_service: str, apply: Any, not_done: str):
    """Each one changes nothing, and none says "disabled" while the service starts."""
    if no_service == "off" and apply is _autonudge_stop:
        # An idempotent success: with the service off, no loop can be running.
        assert await apply() == "No auto-nudge loop to stop (auto-nudge is disabled on this host)."
        return
    with pytest.raises(sda._DirectiveDenied) as denied:
        await apply()

    if no_service == "off":
        assert str(denied.value) == f"{not_done}: auto-nudge is disabled on this host."
        return
    # A stop is refused too: the stored loop comes back running once the service is up.
    assert str(denied.value) == f"{not_done}: {SERVICE_STARTING_MESSAGE}"
