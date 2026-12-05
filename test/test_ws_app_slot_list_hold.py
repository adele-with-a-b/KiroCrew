"""An app's socket learns whether its chat list is whole, within its own scope.

After a restart the slot list is served before every chat is back
(``state_parts/slot_list_hold.py``). The dashboard's frames say so with
``slotsPartial`` and ``slotsHeldKeys``. An app's socket is told both too, on the
connect snapshot and on every ``slots`` broadcast. On an app's socket both are always
present, ``false`` and ``[]`` included, because the app's reader fails closed: a frame
without them must mean an older Crew, never "nothing is held". The held keys are only
the ones the app may already see in its list. The dashboard's own frames stay as they
were.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import ws as ws_mod
from kiro_crew.dashboard import ws_event_scope
from kiro_crew.dashboard.state import SlotOrigin

READER = "list-reader"
BOARD = "tile-board"
#: The reader sees its own chats; the board its own and the person's.
SCOPES = {READER: frozenset({"slots:own"}), BOARD: frozenset({"slots:user"})}

#: Back in the list: one chat of each app and one of the person's.
LIVE = {
    "reader-chat": (READER, SlotOrigin.APP),
    "board-chat": (BOARD, SlotOrigin.APP),
    "person-chat": ("", SlotOrigin.USER),
}
#: A chat the restore has not brought back: nothing in the list says whose it is.
NOT_BACK = "not-back-yet"
ALL_HELD = sorted([*LIVE, NOT_BACK])
#: What each app may be told is held: the held chats it may see in its list.
HELD_FOR = {READER: ["reader-chat"], BOARD: ["board-chat", "person-chat"]}


@pytest.fixture(autouse=True)
def _apps_enabled_with_their_scopes():
    """Both apps enabled with fresh declarations, so no refresh reads a manifest."""
    ws_event_scope._declared_cache.clear()
    for app, scopes in SCOPES.items():
        ws_event_scope._declared_cache[app] = (time.monotonic(), True, scopes, False)
    yield
    ws_event_scope._declared_cache.clear()


def _state(tmp_path, *, restarting: bool) -> Any:
    """A state whose list shows every live chat; restarting, all of them and one more
    are held, and channel sessions are held too."""
    state = _make_state(tmp_path)
    state._slots = {
        key: SimpleNamespace(_app=app, _origin=origin, key=key)
        for key, (app, origin) in LIVE.items()
    }
    rows = [{"key": key, "title": key} for key in LIVE]
    state.serialize_slots = lambda **_kw: [dict(row) for row in rows]
    state.serialize_slot_views = lambda **_kw: (rows, rows, rows)
    if restarting:
        state.unrestored_slot_notice = {"count": 1, "keys": [NOT_BACK], "unknowable": False}
        state.begin_slot_list_rebuild()
        state.replace_channel_slot_holds(list(LIVE), hold_channels=True)
        assert state.slot_list_held_keys() == ALL_HELD
    return state


class _Socket:
    """A registered socket as the hub reads it: its flags and whether it is closed."""

    def __init__(self, **flags: object) -> None:
        self.closed = False
        self._flags = flags

    def get(self, key: str, default: object = None) -> object:
        return self._flags.get(key, default)


def _app_socket(app: str) -> _Socket:
    return _Socket(_app=app, _is_dashboard_user=False, _allowed_events=SCOPES[app])


def _broadcast(state, sockets: list[_Socket], *, owner: _Socket | None = None, push=None) -> dict:
    """Push one slot list (with *push*, or ``push_slots_update``) and return the ``slots``
    frames each socket was handed."""
    everyone = [*sockets, *([owner] if owner is not None else [])]
    sent: dict[_Socket, list[dict]] = {ws: [] for ws in everyone}
    state._spawn_ws_send = lambda ws, msg: sent[ws].append(json.loads(msg))
    state._ws_clients.extend(everyone)
    if owner is not None:
        state._owner_ws_clients.add(owner)
    (push or state.push_slots_update)()
    return {ws: [f for f in frames if f.get("type") == "slots"] for ws, frames in sent.items()}


async def _connect(state, monkeypatch, *, app: str, then_push: bool = False) -> list[dict]:
    """The connect snapshot, and with *then_push* the next ``slots`` broadcast, as one
    socket of *app* (the dashboard's own socket when *app* is empty) receives them."""
    monkeypatch.setattr(ws_mod, "load_declared_events_for_connect", lambda a: (True, SCOPES[a]))

    @web.middleware
    async def _as_the_caller(request, handler):
        request["app"] = app
        if not app:
            request["is_dashboard_user"] = True
            # The owner's own session: /api/ws refuses any other dashboard session.
            request["user"] = state.owner_id or "local-app"
        return await handler(request)

    web_app = web.Application(middlewares=[_as_the_caller])
    web_app["state"] = state
    web_app["allowed_origins"] = set()
    web_app.router.add_get("/api/ws", ws_mod.api_ws)
    frames: list[dict] = []
    async with TestClient(TestServer(web_app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        web_app["allowed_origins"].add(origin)
        client.session.headers["Origin"] = origin
        sock = await client.ws_connect("/api/ws")
        first = await sock.receive(timeout=30)  # flake-ok: the bound only caps a hang
        frames.append(json.loads(first.data))
        if then_push:
            state.push_slots_update()
        while then_push and len(frames) < 2:
            msg = await sock.receive(timeout=30)  # flake-ok: the bound only caps a hang
            assert msg.type == WSMsgType.TEXT, f"the socket ended before a broadcast: {msg}"
            frame = json.loads(msg.data)
            if frame.get("type") == "slots":
                frames.append(frame)
        await sock.close()
    assert frames[0]["type"] == "slots"
    return frames


def _assert_scoped(frame: dict, app: str) -> None:
    listed = {row["key"] for row in frame["data"]}
    assert "slotsHeldKeys" in frame, f"no slotsHeldKeys on {app}'s frame: {sorted(frame)}"
    assert frame["slotsHeldKeys"] == HELD_FOR[app]
    assert set(frame["slotsHeldKeys"]) <= listed, "a held key the app's list does not show"
    assert NOT_BACK not in frame["slotsHeldKeys"]
    assert "slotsHoldChannels" not in frame


@pytest.mark.asyncio
async def test_an_app_socket_is_told_on_the_snapshot_and_on_the_broadcast_after_it(
    tmp_path, monkeypatch
) -> None:
    state = _state(tmp_path, restarting=True)

    snapshot, broadcast = await _connect(state, monkeypatch, app=READER, then_push=True)

    for frame in (snapshot, broadcast):
        assert frame.get("slotsPartial") is True, f"no partial label: {sorted(frame)}"
        _assert_scoped(frame, READER)


@pytest.mark.parametrize("app", [READER, BOARD])
def test_each_app_broadcast_holds_only_the_keys_its_list_shows(tmp_path, app) -> None:
    state = _state(tmp_path, restarting=True)
    ws = _app_socket(app)

    (frame,) = _broadcast(state, [ws])[ws]

    assert frame.get("slotsPartial") is True, f"no partial label: {sorted(frame)}"
    _assert_scoped(frame, app)


def test_no_app_is_told_a_held_key_outside_its_scope(tmp_path) -> None:
    """Two apps on one broadcast: neither learns the other's held chat, the person's
    chat outside its scope, or a chat the restore has not brought back."""
    state = _state(tmp_path, restarting=True)
    reader, board = _app_socket(READER), _app_socket(BOARD)

    frames = _broadcast(state, [reader, board])

    (to_reader,) = frames[reader]
    (to_board,) = frames[board]
    assert "board-chat" not in to_reader.get("slotsHeldKeys", [])
    assert "person-chat" not in to_reader.get("slotsHeldKeys", [])
    assert "reader-chat" not in to_board.get("slotsHeldKeys", [])
    for frame, app in ((to_reader, READER), (to_board, BOARD)):
        _assert_scoped(frame, app)


@pytest.mark.asyncio
@pytest.mark.parametrize("app", [READER, BOARD])
async def test_an_app_snapshot_holds_only_the_keys_its_list_shows(
    tmp_path, monkeypatch, app
) -> None:
    (frame,) = await _connect(_state(tmp_path, restarting=True), monkeypatch, app=app)

    assert frame["slotsPartial"] is True
    _assert_scoped(frame, app)


def test_partial_is_true_while_restoring_and_false_once_restored(tmp_path) -> None:
    state = _state(tmp_path, restarting=True)
    state.unrestored_slot_notice = {"count": 0, "keys": [], "unknowable": False}
    ws = _app_socket(READER)

    (during,) = _broadcast(state, [ws])[ws]
    state._ws_clients.clear()
    state.replace_channel_slot_holds([], hold_channels=False)
    state.finish_slot_list_rebuild()
    assert state.slot_list_rebuilding is False, "the restore did not finish"
    (after,) = _broadcast(state, [ws])[ws]

    assert (during.get("slotsPartial"), during.get("slotsHeldKeys")) == (True, ["reader-chat"])
    assert (after.get("slotsPartial"), after.get("slotsHeldKeys")) == (False, [])


def test_known_limit_a_dropped_chat_with_no_slot_reads_as_false_and_empty_after_the_deadline(
    tmp_path,
) -> None:
    """KNOWN LIMIT, pinned so that changing it is deliberate (``ws_app_slot_hold``).

    A tab the restore dropped has no slot, so nothing says whose it is. It stays held
    with no expiry, and no app is told its key. Once the deadline clears the label,
    an app reads ``false`` and ``[]`` while the dashboard still holds the key; the App
    Kit reference tells app authors that neither proves the list whole.
    """
    state = _state(tmp_path, restarting=True)
    state.replace_channel_slot_holds([], hold_channels=False)
    assert NOT_BACK not in state._slots
    assert state.slot_list_held_keys() == [NOT_BACK]
    reader, board = _app_socket(READER), _app_socket(BOARD)
    dashboard = _Socket(_is_dashboard_user=True)

    frames = _broadcast(state, [reader, board, dashboard], push=state._expire_slot_list_rebuild)

    assert state.slot_list_rebuilding is False, "the deadline did not clear the label"
    assert state.slot_list_held_keys() == [NOT_BACK], "the dropped chat stopped being held"
    for app_socket in (reader, board):
        (to_app,) = frames[app_socket]
        assert (to_app["slotsPartial"], to_app["slotsHeldKeys"]) == (False, [])
    (to_dashboard,) = frames[dashboard]
    assert to_dashboard["slotsHeldKeys"] == [NOT_BACK]
    assert "slotsPartial" not in to_dashboard


@pytest.mark.asyncio
async def test_an_app_told_nothing_is_held_still_gets_both_fields(tmp_path, monkeypatch) -> None:
    """Absent would mean an older Crew: false and [] are sent, not left out."""
    state = _state(tmp_path, restarting=False)

    snapshot, broadcast = await _connect(state, monkeypatch, app=READER, then_push=True)

    for frame in (snapshot, broadcast):
        assert frame.get("slotsPartial") is False, f"slotsPartial not false: {sorted(frame)}"
        assert frame.get("slotsHeldKeys") == [], f"slotsHeldKeys not []: {sorted(frame)}"


@pytest.mark.parametrize("restarting", [True, False])
def test_the_dashboard_broadcast_is_unchanged(tmp_path, restarting) -> None:
    """The dashboard keeps every held key, and leaves the fields out when unset."""
    state = _state(tmp_path, restarting=restarting)
    owner, teammate = _Socket(_is_dashboard_user=True), _Socket(_is_dashboard_user=True)

    frames = _broadcast(state, [teammate], owner=owner)

    for ws in (owner, teammate):
        (frame,) = frames[ws]
        if restarting:
            assert (frame["slotsPartial"], frame["slotsHeldKeys"]) == (True, ALL_HELD)
            assert frame["slotsHoldChannels"] is True
        else:
            assert not {"slotsPartial", "slotsHeldKeys", "slotsHoldChannels"} & set(frame)


@pytest.mark.asyncio
@pytest.mark.parametrize("restarting", [True, False])
async def test_the_dashboard_snapshot_is_unchanged(tmp_path, monkeypatch, restarting) -> None:
    (frame,) = await _connect(_state(tmp_path, restarting=restarting), monkeypatch, app="")

    assert frame["slotsPartial"] is restarting
    if restarting:
        assert frame["slotsHeldKeys"] == ALL_HELD
        assert frame["slotsHoldChannels"] is True
    else:
        assert "slotsHeldKeys" not in frame
        assert "slotsHoldChannels" not in frame
