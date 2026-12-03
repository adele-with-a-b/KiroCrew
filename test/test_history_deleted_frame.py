"""A chat deleted for good sends one ``history_deleted`` frame to the apps that could see it.

Each case runs the real delete routes over a real ``ConversationLog``, the real teardown and
the real WebSocket fan-out (``_send_ws_all`` -> ``_ws_client_allowed`` -> ``ws_event_scope``)
into fake sockets, and reads the frames off the wire. The frame's one clock is frozen at its
own binding.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import ws_event_scoping_helpers
from chat_test_helpers import _make_state as _make_chat_state
from remove_slot_for_history_key_helpers import _make_slot
from remove_slot_for_history_key_helpers import _make_state as _make_teardown_state
from ws_event_scoping_helpers import _allowed

from kiro_crew.dashboard import chat_handlers, ws_event_scope
from kiro_crew.dashboard.handlers import sessions as sessions_mod
from kiro_crew.dashboard.state import DashboardState, SlotOrigin
from kiro_crew.history import ConversationLog

# The shared fixtures, bound here by name so pytest registers them for this module.
_clear_module_caches = ws_event_scoping_helpers._clear_module_caches
_clear_ws_scope_module_caches = ws_event_scoping_helpers._clear_ws_scope_module_caches

FRAME = "history_deleted"
FRAME_MODULE = "kiro_crew.dashboard.history_deleted_frame"
_AT = 1_800_000_000.0
#: A cache stamp no TTL check ever calls stale, so no refresh is scheduled mid-test.
_NEVER_STALE = float("inf")


@pytest.fixture(autouse=True)
def _frozen_clock(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the frame's one clock where it is bound (ws_event_scope loads the module)."""
    frame = sys.modules.get(FRAME_MODULE)
    if frame is not None:
        _floor_monkeypatch.setattr(frame, "_now", lambda: _AT)


def _socket(*, app: str = "", events: frozenset[str] = frozenset()) -> MagicMock:
    store = {"_is_dashboard_user": not app, "_app": app, "_allowed_events": events}
    ws = MagicMock()
    ws.closed = False
    ws.get.side_effect = lambda k, default=None: store.get(k, default)
    return ws


def _declare(app: str, *decls: str, enabled: bool = True) -> frozenset[str]:
    """Seed *app*'s live declarations, as the refresh would, and return them."""
    events = _allowed(*decls)
    ws_event_scope._declared_cache[app] = (_NEVER_STALE, enabled, events)
    return events


def _wired_state(log: ConversationLog, sockets: list[MagicMock], slots: dict | None = None):
    """The teardown's state double with the REAL fan-out wired to *sockets*."""
    state = _make_teardown_state(slots or {})
    state.conversation_log = log
    state._ws_clients = list(sockets)
    state._owner_ws_clients = set()
    state._ws_client_allowed = DashboardState._ws_client_allowed.__get__(state)
    state._serialize_for_client = DashboardState._serialize_for_client.__get__(state)
    state._send_ws_all = DashboardState._send_ws_all.__get__(state)
    wire: list[tuple[MagicMock, str]] = []
    state._spawn_ws_send = lambda ws, payload: wire.append((ws, payload))
    return state, wire


def _frames(wire: list[tuple[MagicMock, str]], sock: MagicMock) -> list[dict[str, Any]]:
    sent = [json.loads(payload) for ws, payload in wire if ws is sock]
    return [frame["data"] for frame in sent if frame.get("type") == FRAME]


def _request(state: Any, key: str = "", *, app: str = "") -> MagicMock:
    request = MagicMock()
    request.get = ({"app": app} if app else {}).get
    request.app = {"state": state}
    request.match_info = {"key": key}
    request.query = {}
    return request


def _delete(state: Any, key: str, *, app: str = "") -> tuple[int, dict]:
    resp = asyncio.run(sessions_mod.api_session_delete(_request(state, key, app=app)))
    return resp.status, json.loads(resp.body)


def _clear(state: Any) -> dict:
    resp = asyncio.run(sessions_mod.api_sessions_clear(_request(state)))
    return json.loads(resp.body)


def _chat(log: ConversationLog, key: str, **meta: Any) -> None:
    log.append(key, "user", "seed")
    if meta:
        log.update_metadata(key, meta)


@pytest.mark.parametrize(
    ("written", "deleted", "meta", "session_key"),
    [
        ("dashboard:abc", "dashboard_abc", {}, "dashboard:abc"),
        ("dashboard:abc", "dashboard:abc", {}, "dashboard:abc"),
        (
            "slack:1785370133.085469",
            "slack_1785370133.085469",
            {"linked_session_key": "slack:1785370133.085469"},
            "slack:1785370133.085469",
        ),
        (
            "cron:0a1b2c3d",
            "cron_0a1b2c3d",
            {"linked_session_key": "cron:0a1b2c3d"},
            "cron:0a1b2c3d",
        ),
    ],
    ids=["dashboard-listing-key", "dashboard-key", "channel", "cron"],
)
def test_a_single_delete_of_a_closed_chat_sends_one_frame(
    tmp_path: Path, written: str, deleted: str, meta: dict, session_key: str
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, written, origin=SlotOrigin.USER, **meta)
    dash = _socket()
    state, wire = _wired_state(log, [dash])

    assert _delete(state, deleted) == (200, {"ok": True})

    assert _frames(wire, dash) == [
        {"key": deleted, "session_key": session_key, "at": _AT, "session_live": False}
    ]


def test_a_single_delete_of_an_open_chat_names_its_live_session_key(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:live")
    slot = _make_slot("live")
    slot._app, slot._origin = "", SlotOrigin.USER
    dash = _socket()
    state, wire = _wired_state(log, [dash], {"live": slot})

    assert _delete(state, "dashboard_live") == (200, {"ok": True})

    assert "live" not in state._slots
    assert _frames(wire, dash) == [
        {"key": "dashboard_live", "session_key": "dashboard:live", "at": _AT, "session_live": False}
    ]


def test_a_closed_channel_row_with_no_saved_link_sends_none(tmp_path: Path) -> None:
    """Its session key cannot be read back from the row, so no frame guesses one."""
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "slack:1785370199.000100")
    _chat(log, "dashboard:sibling", origin=SlotOrigin.USER)
    dash = _socket()
    state, wire = _wired_state(log, [dash])

    assert _delete(state, "slack_1785370199.000100") == (200, {"ok": True})
    assert _frames(wire, dash) == []
    assert _delete(state, "dashboard_sibling") == (200, {"ok": True})
    assert [frame["key"] for frame in _frames(wire, dash)] == ["dashboard_sibling"]


def test_a_bulk_clear_sends_one_frame_per_removed_row_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    for name in ("one", "two", "open", "failed"):
        _chat(log, f"dashboard:{name}", origin=SlotOrigin.USER)
    _chat(log, "dashboard:pinned", origin=SlotOrigin.USER, pinned=True)
    _chat(log, "dashboard:unreadable")
    unreadable = log._path("dashboard:unreadable")
    unreadable.write_text('{"_type": "metadata", "title": \n{"role": "user"}\n', encoding="utf-8")
    real_delete = log.delete_session

    def delete_session(key: str, **kwargs: Any) -> bool | None:
        return False if key == "dashboard_failed" else real_delete(key, **kwargs)

    monkeypatch.setattr(log, "delete_session", delete_session)
    open_slot = _make_slot("open")
    dash = _socket()
    state, wire = _wired_state(log, [dash], {"open": open_slot})

    body = _clear(state)

    assert (body["cleared"], body["skipped"], body["failed"]) == (2, 2, 1)
    assert [row["id"] for row in body["undeletable"]] == ["dashboard_unreadable"]
    frames = _frames(wire, dash)
    assert sorted(frame["key"] for frame in frames) == ["dashboard_one", "dashboard_two"]
    assert {frame["session_key"] for frame in frames} == {"dashboard:one", "dashboard:two"}


def test_a_refused_delete_sends_none(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:broken")
    log._path("dashboard:broken").write_text('{"_type": "metadata", "ti\n', encoding="utf-8")
    _chat(log, "dashboard:fine", origin=SlotOrigin.USER)
    dash = _socket()
    state, wire = _wired_state(log, [dash])

    status, body = _delete(state, "dashboard_broken")

    assert status == 409 and body["code"] == "cron_ownership_unknown"
    assert log.has_log("dashboard:broken")
    assert _frames(wire, dash) == []
    assert _delete(state, "dashboard_fine") == (200, {"ok": True})
    assert [frame["key"] for frame in _frames(wire, dash)] == ["dashboard_fine"]


def test_an_app_refused_a_persons_chat_sends_none(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:person", origin=SlotOrigin.USER)
    dash, other = _socket(), _socket(app="other-app", events=_declare("other-app", "slots:all"))
    state, wire = _wired_state(log, [dash, other])

    status, _body = _delete(state, "dashboard_person", app="other-app")

    assert status in (403, 404)
    assert log.has_log("dashboard:person")
    assert _frames(wire, dash) == [] and _frames(wire, other) == []
    assert _delete(state, "dashboard_person") == (200, {"ok": True})
    assert len(_frames(wire, dash)) == 1 and len(_frames(wire, other)) == 1


_TS = "1785370199.000300"


@pytest.mark.parametrize(
    ("rows", "deleted", "live", "named"),
    [
        (
            (("dashboard_dashboard_chat-3-300", {}), ("dashboard:chat-3-300", {})),
            "dashboard_dashboard_chat-3-300",
            "",
            [],
        ),
        (
            (("dashboard_dashboard_chat-3-300", {}), ("dashboard:chat-3-300", {})),
            "dashboard_dashboard_chat-3-300",
            "chat-3-300",
            [],
        ),
        (
            (("dashboard_dashboard_dashboard_chat-3-300", {}), ("dashboard:chat-3-300", {})),
            "dashboard_dashboard_dashboard_chat-3-300",
            "",
            [],
        ),
        (
            (
                (f"dashboard_slack_{_TS}", {}),
                (f"slack:{_TS}", {"linked_session_key": f"slack:{_TS}"}),
            ),
            f"dashboard_slack_{_TS}",
            "",
            [f"dashboard:slack_{_TS}"],
        ),
        (
            (
                (f"dashboard_slack_{_TS}", {"linked_session_key": f"slack:{_TS}"}),
                (f"slack:{_TS}", {"linked_session_key": f"slack:{_TS}"}),
            ),
            f"dashboard_slack_{_TS}",
            "",
            [f"dashboard:slack_{_TS}"],
        ),
        ((("cron:0a1b2c3d", {}),), "cron_0a1b2c3d", "", []),
        (((_TS, {"linked_session_key": f"slack:{_TS}"}),), _TS, "", [f"slack:{_TS}"]),
        (
            (
                (_TS, {"linked_session_key": f"slack:{_TS}"}),
                (f"slack_{_TS}", {"linked_session_key": f"slack:{_TS}"}),
            ),
            _TS,
            "",
            [],
        ),
        (
            (
                ("dashboard:forger", {"linked_session_key": "dashboard:victim"}),
                ("dashboard:victim", {}),
            ),
            "dashboard_forger",
            "",
            ["dashboard:forger"],
        ),
    ],
    ids=[
        "stacked-leftover-closed-chat-kept",
        "stacked-leftover-live-chat-kept",
        "stacked-leftover-depth-3",
        "channel-leftover-tab-is-its-own-chat",
        "channel-leftover-tab-link-not-its-own",
        "cron-row-with-no-saved-link",
        "bare-thread-row-by-its-link",
        "bare-thread-row-beside-its-canonical-file",
        "dashboard-row-linking-another-chat",
    ],
)
def test_a_deleted_row_names_only_its_own_chat(
    tmp_path: Path,
    rows: tuple[tuple[str, dict], ...],
    deleted: str,
    live: str,
    named: list[str],
) -> None:
    """A frame names the chat whose transcript the deleted row IS, or none is sent.

    The first row is the one deleted (by the spelling *deleted*). Every other row
    survives, so naming one of them would make an app drop the records of a chat that
    is still there.
    """
    log = ConversationLog(base_dir=tmp_path)
    for key, meta in rows:
        _chat(log, key, origin=SlotOrigin.USER, **meta)
    _chat(log, "dashboard:control", origin=SlotOrigin.USER)
    slots = {}
    if live:
        slot = _make_slot(live)
        slot._app, slot._origin = "", SlotOrigin.USER
        slots = {slot.key: slot}
    dash = _socket()
    state, wire = _wired_state(log, [dash], slots)

    assert _delete(state, deleted) == (200, {"ok": True})

    assert not log.has_log(deleted)
    assert all(log.has_log(key) for key, _meta in rows[1:]), "the others survive"
    if live:
        assert live in state._slots, "the live chat survives"
    assert [frame["session_key"] for frame in _frames(wire, dash)] == named
    assert _delete(state, "dashboard_control") == (200, {"ok": True})
    assert [frame["session_key"] for frame in _frames(wire, dash)] == [
        *named,
        "dashboard:control",
    ]


def test_a_canonical_file_deleted_beside_a_bare_one_is_named(tmp_path: Path) -> None:
    """At the delete, ``slack:<ts>`` resolves to the canonical file, so that row is named.

    Afterwards the key falls back to the bare file that is left, a closed row Crew can
    still bring back on that key, so the frame says ``session_live``. The canonical file
    deleted with no bare file beside it says false (the ``channel`` case above).
    """
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, f"slack_{_TS}", origin=SlotOrigin.USER, linked_session_key=f"slack:{_TS}")
    _chat(log, _TS, origin=SlotOrigin.USER, linked_session_key=f"slack:{_TS}")
    dash = _socket()
    state, wire = _wired_state(log, [dash])
    assert log._path(f"slack:{_TS}").name == f"slack_{_TS}.jsonl"

    assert _delete(state, f"slack_{_TS}") == (200, {"ok": True})

    assert log._path(f"slack:{_TS}").name == f"{_TS}.jsonl"
    assert [frame["session_key"] for frame in _frames(wire, dash)] == [f"slack:{_TS}"]
    assert [frame["session_live"] for frame in _frames(wire, dash)] == [True]


@pytest.mark.parametrize(
    "sibling", [True, False], ids=["a-sibling-slot-runs-on-it", "its-only-slot"]
)
def test_a_single_delete_says_whether_a_live_slot_still_runs_its_session_key(
    tmp_path: Path, sibling: bool
) -> None:
    """``session_live`` is the teardown's own keep test, asked once the row's slot is gone.

    Two live slots can share one session key (``transcript_binding``). Deleting the row
    takes its own slot and keeps the sibling and the session, so the frame says the key
    is still in use and an app keeps that key's records.
    """
    session_key = f"slack:{_TS}"
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, session_key, origin=SlotOrigin.USER, linked_session_key=session_key)
    slots = {}
    for name in (f"slack_{_TS}", "sibling") if sibling else (f"slack_{_TS}",):
        slot = _make_slot(name)
        slot.linked_session_key = session_key
        slot._app, slot._origin = "", SlotOrigin.USER
        slots[name] = slot
    dash = _socket()
    state, wire = _wired_state(log, [dash], slots)

    assert _delete(state, f"slack_{_TS}") == (200, {"ok": True})

    assert f"slack_{_TS}" not in state._slots
    assert ("sibling" in state._slots) is sibling
    if sibling:
        state.sessions.destroy.assert_not_awaited()
    else:
        state.sessions.destroy.assert_awaited_once_with(session_key)
    assert _frames(wire, dash) == [
        {"key": f"slack_{_TS}", "session_key": session_key, "at": _AT, "session_live": sibling}
    ]


def test_a_bulk_clear_leaves_a_row_an_open_sibling_reads(tmp_path: Path) -> None:
    """The clear skips a row any open tab reads (``_open_row_test``), so no frame names it."""
    session_key = f"slack:{_TS}"
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, session_key, origin=SlotOrigin.USER, linked_session_key=session_key)
    _chat(log, "dashboard:gone", origin=SlotOrigin.USER)
    sibling = _make_slot("sibling")
    sibling.linked_session_key = session_key
    dash = _socket()
    state, wire = _wired_state(log, [dash], {"sibling": sibling})

    body = _clear(state)

    assert (body["cleared"], body["skipped"]) == (1, 1)
    assert log.has_log(session_key) and "sibling" in state._slots
    assert _frames(wire, dash) == [
        {"key": "dashboard_gone", "session_key": "dashboard:gone", "at": _AT, "session_live": False}
    ]


def test_a_transcript_read_that_fails_sends_none_and_still_deletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(_log: object, _key: str, _transcript_key: str) -> bool:
        raise OSError("disk")

    # Through the facade, the family's patch surface, which lands it in the owner.
    monkeypatch.setattr(sessions_mod, "_is_transcript_of", unreadable, raising=False)
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:gone", origin=SlotOrigin.USER)
    dash = _socket()
    state, wire = _wired_state(log, [dash])

    assert _delete(state, "dashboard_gone") == (200, {"ok": True})

    assert not log.has_log("dashboard:gone")
    assert _frames(wire, dash) == []


def test_a_close_sends_none_and_the_event_stream_never_carries_it(tmp_path: Path) -> None:
    """A close keeps the transcript, so it sends no frame; deleting it later sends one.

    The close goes through the route the page closes a chat with, on a real state. The
    frame rides the WebSocket fan-out only: a subscriber of the event stream that feeds
    SSE (``_broadcast``) never gets it.
    """
    state = _make_chat_state(tmp_path)
    state.crons = None
    log = state.conversation_log
    _chat(log, "dashboard:closed", origin=SlotOrigin.USER)
    state.get_or_create_slot("closed")
    dash = _socket()
    state._ws_clients = [dash]
    wire: list[tuple[MagicMock, str]] = []
    state._spawn_ws_send = lambda ws, payload: wire.append((ws, payload))
    stream: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    state._sse_queues.append(stream)
    close = _request(state)
    close.match_info = {"slot": "closed"}

    assert asyncio.run(chat_handlers.api_chat_slot_delete(close)).status == 200

    assert state.get_slot("closed") is None and log.has_log("dashboard:closed")
    assert _frames(wire, dash) == []
    assert _delete(state, "dashboard_closed") == (200, {"ok": True})
    assert [frame["key"] for frame in _frames(wire, dash)] == ["dashboard_closed"]
    notes = [stream.get_nowait() for _ in range(stream.qsize())]
    assert notes and FRAME not in {note.get("_type") for note in notes}


_OWNER = "owner-app"


@pytest.mark.parametrize(
    ("owner", "origin", "receiver", "decls", "enabled", "exposes", "heard"),
    [
        (_OWNER, SlotOrigin.APP, _OWNER, (), True, (), True),
        (_OWNER, SlotOrigin.APP, "other-app", (), True, (), False),
        ("", SlotOrigin.USER, "user-app", ("slots:user",), True, (), True),
        (_OWNER, SlotOrigin.APP, "user-app", ("slots:user",), True, (), False),
        ("", SlotOrigin.CRON, "user-app", ("slots:user",), True, (), False),
        ("", "", "user-app", ("slots:user",), True, (), False),
        (_OWNER, SlotOrigin.APP, "all-app", ("slots:all",), True, (), True),
        (_OWNER, SlotOrigin.APP, _OWNER, (), False, (), False),
        (_OWNER, SlotOrigin.APP, "peer-app", (f"slots:app:{_OWNER}",), True, ("peer-app",), True),
        (_OWNER, SlotOrigin.APP, "peer-app", (f"slots:app:{_OWNER}",), True, (), False),
    ],
    ids=[
        "owner-hears",
        "other-app-does-not",
        "slots-user-hears-a-persons-chat",
        "slots-user-not-an-app-chat",
        "slots-user-not-a-cron-chat",
        "slots-user-not-an-untagged-chat",
        "slots-all-hears",
        "revoked-owner-does-not",
        "slots-app-hears-when-exposed",
        "slots-app-not-when-not-exposed",
    ],
)
def test_who_hears_follows_the_slot_rule(
    tmp_path: Path,
    owner: str,
    origin: str,
    receiver: str,
    decls: tuple[str, ...],
    enabled: bool,
    exposes: tuple[str, ...],
    heard: bool,
) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:gate", **{"app": owner, "origin": origin})
    if owner:
        ws_event_scope._exposeto_cache[owner] = (_NEVER_STALE, frozenset(exposes))
    dash = _socket()
    app = _socket(app=receiver, events=_declare(receiver, *decls, enabled=enabled))
    state, wire = _wired_state(log, [dash, app])

    assert _delete(state, "dashboard_gate") == (200, {"ok": True})

    expected = {
        "key": "dashboard_gate",
        "session_key": "dashboard:gate",
        "at": _AT,
        "session_live": False,
    }
    assert _frames(wire, dash) == [expected], "a person's own socket gets every frame"
    assert _frames(wire, app) == ([expected] if heard else [])


def test_a_denied_app_is_audited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    denied: list[tuple[str, str, str]] = []
    monkeypatch.setattr(ws_event_scope, "_audit_deny", lambda *args: denied.append(args))
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:audited", app=_OWNER, origin=SlotOrigin.APP)
    other = _socket(app="other-app", events=_declare("other-app"))
    state, wire = _wired_state(log, [other])

    assert _delete(state, "dashboard_audited") == (200, {"ok": True})

    assert _frames(wire, other) == []
    assert ("other-app", FRAME, "slot_scope_denied") in denied


def test_a_send_that_raises_does_not_stop_the_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def boom(_state: object, chat: object) -> None:
        calls.append(chat)
        raise RuntimeError("socket layer down")

    frame = sys.modules.get(FRAME_MODULE)
    if frame is not None:
        monkeypatch.setattr(frame, "send_history_deleted", boom)
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:doomed")
    slot = _make_slot("doomed")
    slot._app, slot._origin = "", SlotOrigin.USER
    state, _wire = _wired_state(log, [_socket()], {"doomed": slot})

    assert _delete(state, "dashboard_doomed") == (200, {"ok": True})

    assert len(calls) == 1, "the frame was attempted"
    assert not log.has_log("dashboard:doomed")
    assert "doomed" not in state._slots
    state.sessions.destroy.assert_awaited_once_with("dashboard:doomed")
    state.push_refresh.assert_called_with("history")


def test_a_claim_without_the_deleted_chat_fact_sends_none_and_still_tears_down(
    tmp_path: Path,
) -> None:
    """A hand-built claim with no ``deleted_chat`` field sends no frame; its slot still goes."""
    log = ConversationLog(base_dir=tmp_path)
    _chat(log, "dashboard:doomed")
    slot = _make_slot("doomed")
    slot._app, slot._origin = "", SlotOrigin.USER
    sock = _socket()
    state, wire = _wired_state(log, [sock], {"doomed": slot})
    captured = sessions_mod._capture_history_delete_claim(state, "dashboard:doomed")
    assert captured.slot is slot
    claim = SimpleNamespace(
        **{
            field.name: getattr(captured, field.name)
            for field in dataclasses.fields(captured)
            if field.name != "deleted_chat"
        }
    )

    asyncio.run(
        sessions_mod._remove_slot_for_history_key(state, "dashboard:doomed", delete_claim=claim)
    )

    assert "doomed" not in state._slots
    assert _frames(wire, sock) == []
