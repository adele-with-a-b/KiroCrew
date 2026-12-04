"""The gateway's slow-request line (``kiro_crew.metrics.slow_requests``).

The per-route latency middleware hands every request that took
``SLOW_REQUEST_MS`` or longer to its ``SlowRequestLog``, which writes one WARNING
line: method, route pattern, status, milliseconds and, when known, the size.
The clock is ``http_metrics``' own ``time`` name, frozen with ``ManualClock``; a
request is made slow by moving that clock inside the request, never by sleeping.
"""

from __future__ import annotations

import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.metrics import http_metrics, slow_requests
from kiro_crew.metrics.slow_requests import LINES_PER_MINUTE, SLOW_REQUEST_MS, SlowRequestLog
from kiro_crew.testing.clock import ManualClock

_LOGGER = "kiro_crew.metrics.slow_requests"


class _NullRecorder:
    def histogram(self, *_args, **_kwargs) -> None:
        return None


@pytest.fixture
def clock(monkeypatch):
    manual = ManualClock()
    manual.install(monkeypatch, http_metrics)
    monkeypatch.setattr(http_metrics, "get_recorder", lambda: _NullRecorder())
    return manual


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER]


async def _item(request):
    return web.json_response({"ok": True})


async def _ask_wait(_request):
    return web.json_response({"status": "pending"})


async def _sse(request):
    response = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
    await response.prepare(request)
    await response.write(b"data: one\n\n")
    await response.write_eof()
    return response


async def _websocket(request):
    response = web.WebSocketResponse()
    await response.prepare(request)
    async for _message in response:
        pass
    return response


def _app(clock: ManualClock, delay_s: float) -> web.Application:
    """An app whose every request takes *delay_s* on the frozen clock."""

    @web.middleware
    async def takes_time(request, handler):
        clock.advance(delay_s)
        return await handler(request)

    app = web.Application()
    app.router.add_get("/api/items/{item_id}", _item)
    app.router.add_post("/api/agent-ask/{ask_id}/wait", _ask_wait)
    app.router.add_get("/api/stream", _sse)
    app.router.add_get("/api/ws", _websocket)
    app.middlewares.append(http_metrics.make_route_latency_middleware())
    app.middlewares.append(takes_time)
    return app


@pytest.mark.asyncio
async def test_a_slow_request_leaves_exactly_one_line(clock, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        async with TestClient(TestServer(_app(clock, 0.8))) as client:
            response = await client.get("/api/items/abc123")
            assert response.status == 200

    # {"ok": true} is 12 bytes.
    assert _lines(caplog) == ["Slow request GET /api/items/{item_id} 200 800ms 12 bytes"]


@pytest.mark.asyncio
async def test_a_fast_request_leaves_no_line(clock, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        async with TestClient(TestServer(_app(clock, 0.1))) as client:
            response = await client.get("/api/items/abc123")
            assert response.status == 200

    assert _lines(caplog) == []


@pytest.mark.asyncio
async def test_the_line_holds_the_pattern_never_the_path_or_query(clock, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        async with TestClient(TestServer(_app(clock, 0.8))) as client:
            response = await client.get("/api/items/id-7781?token=tk-55&q=hello")
            assert response.status == 200
            missing = await client.get("/no/such/route/id-7782?q=hello")
            assert missing.status == 404

    lines = _lines(caplog)
    assert lines == [
        "Slow request GET /api/items/{item_id} 200 800ms 12 bytes",
        "Slow request GET unmatched 404 800ms",
    ]
    for text in ("id-7781", "id-7782", "tk-55", "hello", "?", "/no/such"):
        assert all(text not in line for line in lines), text


@pytest.mark.asyncio
async def test_a_stream_or_a_long_wait_is_not_reported_by_its_open_time(clock, caplog):
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        async with TestClient(TestServer(_app(clock, 30.0))) as client:
            stream = await client.get("/api/stream")
            assert await stream.text() == "data: one\n\n"
            websocket = await client.ws_connect("/api/ws")
            await websocket.close()
            waited = await client.post("/api/agent-ask/ask-1/wait")
            assert waited.status == 200

    assert _lines(caplog) == []


def test_the_flood_guard_caps_a_minute_and_counts_the_rest(caplog):
    log = SlowRequestLog()
    start = 1000.0
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        for _ in range(LINES_PER_MINUTE + 3):
            log.note(
                method="GET", route="/api/apps", status=200, took_ms=900.0, response=None, now=start
            )
        assert len(_lines(caplog)) == LINES_PER_MINUTE
        # The next slow request comes an hour later: the count names its own minute.
        log.note(
            method="GET",
            route="/api/apps",
            status=200,
            took_ms=900.0,
            response=None,
            now=start + 3600,
        )

    lines = _lines(caplog)
    assert lines[LINES_PER_MINUTE:] == [
        f"Slow requests: 3 more over {SLOW_REQUEST_MS:.0f}ms not logged, past the"
        f" {LINES_PER_MINUTE}-line cap of the minute that began 3600s ago",
        "Slow request GET /api/apps 200 900ms",
    ]


@pytest.mark.asyncio
async def test_every_long_wait_route_is_a_route_the_dashboard_registers(tmp_path, monkeypatch):
    """A renamed wait route would be timed as slow again, so its old name fails here."""
    from test_dashboard_server_startup_coverage import _dashboard

    async with _dashboard(tmp_path, monkeypatch) as (runner, _state, _spies):
        registered = {
            route.resource.canonical
            for route in runner.app.router.routes()
            if route.resource is not None
        }

    assert sorted(slow_requests.LONG_WAIT_ROUTES - registered) == []


def _raise(*_args, **_kwargs):
    raise RuntimeError("timing code broke")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "where",
    ["line writer", "route reader"],
)
async def test_a_failure_in_the_timing_code_leaves_the_answer_untouched(
    clock, caplog, monkeypatch, where
):
    if where == "line writer":
        monkeypatch.setattr(slow_requests.logger, "warning", _raise)
    else:
        monkeypatch.setattr(http_metrics, "route_template", _raise)
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        async with TestClient(TestServer(_app(clock, 0.8))) as client:
            response = await client.get("/api/items/abc123")
            assert response.status == 200
            assert await response.json() == {"ok": True}
