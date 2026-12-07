""" "Not now" for the questions an installed app's store holds: the row's control and the press.

The store is a real SQLite file under ``tmp_path`` (``waiting_asks_helpers``). The
app's backend is a recorder in the route tests and a loopback server on a port
the system picks in the wire tests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from loopback_servers import LoopbackThreadingHTTPServer
from waiting_asks_helpers import APP, QUIET_ROUTE, Store

from kiro_crew.dashboard import (
    needs_you_aside,
    slot_projection,
    waiting_asks_quiet,
    waiting_asks_store,
)
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.waiting_asks_quiet import (
    QuietNoEcho,
    QuietRefused,
    QuietUnavailable,
    post_quiet,
)
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock

NOW = 1_800_000_000.0
SLOT = "chat-1"
KEY = "dashboard:chat-1"


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    ManualClock(NOW).install(_floor_monkeypatch, slot_projection)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    made = Store(tmp_path)
    yield made
    made.close()


def _person(text: str, at: float) -> dict:
    return {"role": "user", "content": text, "ts": _stamp(at), "meta": {HUMAN_TURN_META_KEY: True}}


def _reply(text: str, at: float, mid: str) -> dict:
    return {"role": "assistant", "content": text, "ts": _stamp(at), "meta": {"mid": mid}}


def _moved_on(store: Store, *, crew_mid: str | None = "m-ask") -> _ChatSlot:
    """A chat whose newest reply names no question while the store holds ``[Q7a]``."""
    slot = _ChatSlot(SLOT)
    slot.messages.extend(
        [
            _person("Plan the release.", NOW - 500),
            _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
            _person("Later. Fix the flaky test first.", NOW - 300),
            _reply("The test is fixed.", NOW - 200, "m-last"),
        ]
    )
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, line="[Q7a] Ship tonight? I would.", crew_mid=crew_mid)
    assert store.read()
    return slot


SHOWN = {
    "row_id": "m-last",
    "first_words": "Q7a Ship tonight? I would.",
    "set_aside": False,
    "shown_through": NOW - 400,
}


# ── the row's control ──


def test_store_questions_put_not_now_under_the_newest_reply(store: Store):
    slot = _moved_on(store)
    row = slot.to_dict()
    assert row["reply_ask"] == SHOWN
    assert row["needs_you"]["row_id"] == "m-ask"  # the jump still goes to the asking reply


def test_a_store_question_with_no_asking_row_can_still_be_set_aside(store: Store):
    slot = _moved_on(store, crew_mid=None)
    row = slot.to_dict()
    assert row["reply_ask"] == SHOWN
    assert row["needs_you"]["row_id"] is None


def test_shown_through_is_the_newest_question_drawn(store: Store):
    slot = _moved_on(store)
    store.ask(KEY, "Q7b", NOW - 350)
    assert store.read()
    assert slot.to_dict()["reply_ask"]["shown_through"] == NOW - 350


def test_a_quieted_store_question_shows_bring_back(store: Store):
    slot = _moved_on(store)
    store.chat(KEY, NOW - 200, quiet_at=NOW - 100)
    assert store.read()
    row = slot.to_dict()
    assert row["needs_you"] is None
    assert row["reply_ask"] == {**SHOWN, "set_aside": True}


def test_a_chat_with_no_store_question_carries_no_shown_through(store: Store):
    slot = _ChatSlot(SLOT)
    slot.messages.extend(
        [_person("Refresh the docs.", NOW - 120), _reply("[Q1a] Drop the page?", NOW - 60, "m-1")]
    )
    store.chat(KEY, NOW - 100)  # known, one reply behind, and holding nothing
    assert store.read()
    assert slot.to_dict()["reply_ask"] == {
        "row_id": "m-1",
        "first_words": "Q1a Drop the page?",
        "set_aside": False,
    }


# ── the press ──


class _Backend:
    """The app's quiet route, as a recorder: what it was sent, and what it answers."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fault: Exception | None = None

    def __call__(self, app: str, route: str, **sent: Any) -> None:
        self.calls.append({"app": app, "route": route, **sent})
        if self.fault is not None:
            raise self.fault


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> _Backend:
    made = _Backend()
    monkeypatch.setattr(waiting_asks_quiet, "post_quiet", made)
    return made


def _app(state: MagicMock, *, internal_auth: bool = False, app_caller: str = "") -> web.Application:
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _identity(request: web.Request, handler):
        request["app"] = app_caller
        request["user"] = "local-app"
        request["internal_auth"] = internal_auth
        request["is_dashboard_user"] = app_caller == "" and not internal_auth
        return await handler(request)

    app.middlewares.append(_identity)
    app.router.add_patch(
        "/api/chat/slots/{slot}/set-aside", needs_you_aside.api_chat_slot_set_aside
    )
    return app


def _state(slot: _ChatSlot) -> MagicMock:
    state = MagicMock()
    state._slots = {slot.key: slot}
    return state


def _committing_save() -> AsyncMock:
    async def save(*args, **kwargs):
        kwargs["after_commit_under_lock"]()
        return True

    return AsyncMock(side_effect=save)


async def _press(state: MagicMock, payload: object, save: AsyncMock, **app_kwargs):
    fences = (
        patch("kiro_crew.dashboard.chat_folders.refuse_unattributable_caller", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.member_slot_write_refused", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.deny_app_slot_access", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.app_owns_transcript", return_value=True),
        patch("kiro_crew.dashboard.chat_folders._effective_request_app", return_value=""),
        patch("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", save),
    )
    with fences[0], fences[1], fences[2], fences[3], fences[4], fences[5]:
        async with TestClient(TestServer(_app(state, **app_kwargs))) as client:
            resp = await client.patch(f"/api/chat/slots/{SLOT}/set-aside", json=payload)
            return resp.status, await resp.json()


def _not_now(shown_through: float | None = NOW - 400, *, set_aside: bool = True) -> dict:
    payload: dict[str, Any] = {"row_id": "m-last", "set_aside": set_aside}
    if shown_through is not None:
        payload["shown_through"] = shown_through
    return payload


@pytest.mark.asyncio
async def test_the_press_sends_the_key_and_quiet_to_the_declared_route(
    store: Store, backend: _Backend
):
    slot = _moved_on(store)
    save = _committing_save()
    status, body = await _press(_state(slot), _not_now(), save)
    assert (status, body) == (200, {"ok": True, "set_aside": True, "changed": True})
    assert backend.calls == [
        {"app": APP, "route": QUIET_ROUTE, "key": KEY, "quiet": True, "shown_through": NOW - 400}
    ]
    # The chat's own mark names the reply the control sat under, and hides the
    # store's question at once, before the store is read again.
    assert slot._needs_you_set_aside == "m-last"
    row = slot.to_dict()
    assert row["needs_you"] is None
    assert row["reply_ask"] == {**SHOWN, "set_aside": True}


@pytest.mark.asyncio
async def test_bring_back_sends_quiet_false(store: Store, backend: _Backend):
    slot = _moved_on(store)
    # An older mark of the chat's own must not keep the questions hidden.
    slot._needs_you_set_aside = "m-ask"
    assert slot.to_dict()["reply_ask"] == {**SHOWN, "set_aside": True}
    status, body = await _press(_state(slot), _not_now(set_aside=False), _committing_save())
    assert (status, body["set_aside"]) == (200, False)
    assert backend.calls[0]["quiet"] is False
    assert slot._needs_you_set_aside == ""
    assert slot.to_dict()["needs_you"]["count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("app_kwargs", "who"), [({"internal_auth": True}, "agent"), ({"app_caller": "an-app"}, "app")]
)
async def test_a_caller_that_is_not_the_owner_is_refused_and_nothing_is_called(
    store: Store, backend: _Backend, app_kwargs: dict, who: str
):
    slot = _moved_on(store)
    save = _committing_save()
    status, body = await _press(_state(slot), _not_now(), save, **app_kwargs)
    assert status == 403, who
    assert body["code"] == "set_aside_user_only"
    assert backend.calls == []
    assert slot._needs_you_set_aside == ""
    save.assert_not_called()


@pytest.mark.asyncio
async def test_a_backend_that_is_down_says_so_and_changes_nothing(store: Store, backend: _Backend):
    slot = _moved_on(store)
    backend.fault = QuietUnavailable("the app's backend is not healthy")
    state = _state(slot)
    save = _committing_save()
    status, body = await _press(state, _not_now(), save)
    assert (status, body["code"]) == (503, "ask_store_unavailable")
    assert "not running" in body["error"]
    assert slot._needs_you_set_aside == ""
    save.assert_not_called()
    state.push_slots_update.assert_not_called()
    assert slot.to_dict()["needs_you"]["count"] == 1


@pytest.mark.asyncio
async def test_a_route_that_does_not_echo_makes_the_store_no_store(
    store: Store, backend: _Backend, caplog: pytest.LogCaptureFixture
):
    slot = _moved_on(store)
    assert slot.to_dict()["needs_you"]["count"] == 1
    backend.fault = QuietNoEcho("the app did not echo shown_through")
    state = _state(slot)
    save = _committing_save()
    with caplog.at_level(logging.WARNING, logger=waiting_asks_store.__name__):
        status, body = await _press(state, _not_now(), save)
        # This press still says nothing changed, and marks nothing here.
        assert (status, body["code"]) == (503, "ask_store_unavailable")
        assert slot._needs_you_set_aside == ""
        save.assert_not_called()
        state.push_slots_update.assert_called_once_with()
        # The row reads the newest-reply rule: the newest reply names no question.
        row = slot.to_dict()
        assert (row["needs_you"], row["reply_ask"]) == (None, None)
        # The store is not counted again while its declaration stands, whatever it holds.
        store.ask(KEY, "Q8a", NOW - 10)
        assert store.read() is False
        assert waiting_asks_store.current() is waiting_asks_store.EMPTY
        assert slot.to_dict()["needs_you"] is None
    said = [r.getMessage() for r in caplog.records if "echo" in r.getMessage()]
    assert len(said) == 1
    assert KEY not in said[0]
    # A changed declaration is read afresh.
    store.declared = [store.declaration(quiet_route="quiet-v2")]
    store.reader.forget_declaration()
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 2


@pytest.mark.asyncio
async def test_a_question_written_after_the_draw_is_not_set_aside(store: Store, backend: _Backend):
    slot = _moved_on(store)
    # The gateway already holds a newer question than the page drew.
    store.ask(KEY, "Q7b", NOW - 350)
    assert store.read()
    save = _committing_save()
    status, body = await _press(_state(slot), _not_now(NOW - 400), save)
    assert (status, body["code"]) == (409, "not_waiting")
    assert backend.calls == []
    # The app holds one the gateway has not read yet: it refuses, and nothing is marked.
    backend.fault = QuietRefused()
    status, body = await _press(_state(slot), _not_now(NOW - 350), save)
    assert (status, body["code"]) == (409, "not_waiting")
    assert len(backend.calls) == 1
    assert slot._needs_you_set_aside == ""
    save.assert_not_called()
    assert slot.to_dict()["needs_you"]["count"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("shown_through", [None, "soon", True])
async def test_a_page_that_did_not_draw_the_store_question_is_refused(
    store: Store, backend: _Backend, shown_through: Any
):
    slot = _moved_on(store)
    payload: dict[str, Any] = {"row_id": "m-last", "set_aside": True}
    if shown_through is not None:
        payload["shown_through"] = shown_through
    status, body = await _press(_state(slot), payload, _committing_save())
    assert (status, body["code"]) == (409, "not_waiting")
    assert backend.calls == []
    assert slot._needs_you_set_aside == ""


@pytest.mark.asyncio
async def test_no_store_press_while_a_turn_runs(store: Store, backend: _Backend):
    slot = _moved_on(store)
    slot.task = asyncio.get_running_loop().create_future()
    row = slot.to_dict()
    assert row["reply_ask"] is None  # no control while the turn's own question may be unwritten
    assert row["needs_you"]["count"] == 1  # and the chat stays lit
    status, body = await _press(_state(slot), _not_now(), _committing_save())
    slot.task.cancel()
    assert (status, body["code"]) == (409, "not_waiting")
    assert backend.calls == []
    assert slot._needs_you_set_aside == ""


@pytest.mark.asyncio
async def test_an_options_only_chat_never_calls_the_app(store: Store, backend: _Backend):
    slot = _ChatSlot(SLOT)
    slot.messages.extend(
        [
            _person("Refresh the docs.", NOW - 120),
            _reply("Done.\n\nDrop the old page?\n[OPTIONS: Drop it | Keep it]", NOW - 60, "m-1"),
        ]
    )
    store.chat(KEY, NOW - 60)
    assert store.read()
    status, body = await _press(
        _state(slot), {"row_id": "m-1", "set_aside": True}, _committing_save()
    )
    assert (status, body["changed"]) == (200, True)
    assert backend.calls == []
    assert slot._needs_you_set_aside == "m-1"
    assert slot.to_dict()["needs_you"] is None


# ── the wire ──


class _Quiet(BaseHTTPRequestHandler):
    answer: bytes = b""
    hang_up: bool = False
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802 - the http.server hook's name
        length = int(self.headers.get("Content-Length", "0"))
        type(self).seen.append(
            {
                "path": self.path,
                "body": json.loads(self.rfile.read(length)),
                "signed": bool(self.headers.get("X-KiroCrew-Proxy"))
                and bool(self.headers.get("X-KiroCrew-Proxy-V2")),
            }
        )
        if type(self).hang_up:
            # Close with no status line: the gateway reads no answer at all.
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(type(self).answer)))
        self.end_headers()
        self.wfile.write(type(self).answer)

    def log_message(self, *_args: Any) -> None:
        return


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_Quiet]]:
    handler = type("Handler", (_Quiet,), {"seen": [], "answer": b""})
    server = LoopbackThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(waiting_asks_quiet, "_backend_port", lambda app: server.server_address[1])
    monkeypatch.setattr(waiting_asks_quiet, "_app_secret", lambda app: "s3cret-for-tests")
    try:
        yield handler
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _send(**changes: Any) -> None:
    sent = {"key": KEY, "quiet": True, "shown_through": NOW - 400, **changes}
    post_quiet(APP, QUIET_ROUTE, **sent)


def test_the_gateway_posts_the_signed_contract_below_the_apps_api(served: type[_Quiet]):
    served.answer = json.dumps({"ok": True, "shown_through": NOW - 400}).encode()
    _send()
    assert served.seen == [
        {
            "path": "/api/quiet",
            "body": {"v": 1, "key": KEY, "quiet": True, "shown_through": NOW - 400},
            "signed": True,
        }
    ]


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "error": {"code": "busy"}},
        {"ok": "yes"},
        ["ok"],
    ],
)
def test_an_answer_that_is_not_the_contracts_changes_nothing(served: type[_Quiet], answer: Any):
    served.answer = json.dumps(answer).encode()
    with pytest.raises(QuietUnavailable) as raised:
        _send()
    assert not isinstance(raised.value, QuietNoEcho)


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": True},  # a route that takes the press and ignores shown_through
        {"ok": True, "shown_through": NOW},
        {"ok": True, "shown_through": True},
    ],
)
def test_an_ok_answer_without_the_echo_is_told_apart(served: type[_Quiet], answer: Any):
    served.answer = json.dumps(answer).encode()
    with pytest.raises(QuietNoEcho):
        _send()


def test_the_apps_not_waiting_is_a_refusal(served: type[_Quiet]):
    served.answer = json.dumps({"ok": False, "error": {"code": "not_waiting"}}).encode()
    with pytest.raises(QuietRefused):
        _send()


def test_a_backend_that_is_not_healthy_is_not_called(
    served: type[_Quiet], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(waiting_asks_quiet, "_backend_port", lambda app: None)
    with pytest.raises(QuietUnavailable):
        _send()
    assert served.seen == []


@pytest.mark.parametrize(
    "answer",
    [
        b"not json",
        b"\xff\xfe",
        json.dumps({"ok": True, "shown_through": NOW - 400}).encode()
        + b" " * waiting_asks_quiet.MAX_ANSWER_BYTES,
    ],
    ids=["not-json", "not-utf8", "the-contracts-answer-past-the-cap"],
)
def test_an_answer_that_does_not_read_as_json_changes_nothing(served: type[_Quiet], answer: bytes):
    served.answer = answer
    with pytest.raises(QuietUnavailable) as raised:
        _send()
    assert not isinstance(raised.value, QuietNoEcho)
    assert len(served.seen) == 1


def test_a_backend_that_hangs_up_without_an_answer_changes_nothing(served: type[_Quiet]):
    served.hang_up = True
    with pytest.raises(QuietUnavailable, match="no answer"):
        _send()
    assert len(served.seen) == 1


def test_the_port_and_secret_come_from_the_apps_own_records(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.apps import backend, routes

    port, secret = object(), object()
    monkeypatch.setattr(backend, "get_app_backend_port", lambda app: port if app == APP else None)
    monkeypatch.setattr(routes, "_get_app_secret", lambda app: secret if app == APP else "")
    assert waiting_asks_quiet._backend_port(APP) is port
    assert waiting_asks_quiet._app_secret(APP) is secret


# ── the whole-answer deadline's cut, called as the timer calls it ──


class _Sock:
    def __init__(self, error: OSError | None = None) -> None:
        self.error = error
        self.shutdowns: list[int] = []

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)
        if self.error is not None:
            raise self.error


@pytest.mark.parametrize("error", [None, OSError("not connected")], ids=["open", "gone"])
def test_the_deadline_cuts_the_socket_both_ways_and_never_raises(error: OSError | None):
    sock = _Sock(error)
    waiting_asks_quiet._cut(SimpleNamespace(sock=sock))  # type: ignore[arg-type]
    assert sock.shutdowns == [socket.SHUT_RDWR]


def test_the_deadline_before_the_connection_opens_has_nothing_to_cut():
    waiting_asks_quiet._cut(SimpleNamespace(sock=None))  # type: ignore[arg-type]
