"""Per-note surface flags: a gateway-written note can land in the bell, unread,
without the desktop banner (``no_banner``) or the phone push (``no_push``).

Only the gateway's own code sets them through ``NotificationPayload``; an app's
push, an agent's push and every ``meta`` road drop them. An urgent note (critical,
or on a protected channel such as an approval) drops them too, so it alerts as it
always has. A note with neither flag is delivered exactly as before.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard.handlers.messaging import (
    api_notification_agent_push,
    api_notifications,
)
from kiro_crew.dashboard.handlers.notifications_push import api_push_notification
from kiro_crew.dashboard.notification_coordinator import unread_count
from kiro_crew.dashboard.state import DashboardState, _load_notifications
from kiro_crew.notifications.bus import NotificationPayload, NotificationValidationError
from kiro_crew.testing.wait import await_until

_FLAGS = ("no_banner", "no_push")


def _make_state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    return DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(),
        lessons=MagicMock(),
        start_time=0.0,
    )


def _captured(monkeypatch, state: DashboardState) -> tuple[list[dict], list[dict]]:
    """(notes handed to Web Push, ``data`` of each live ``notification`` frame)."""
    pushed: list[dict] = []
    frames: list[dict] = []
    monkeypatch.setattr(state, "_fan_out_web_push", pushed.append)
    state._ws_clients = [MagicMock()]

    def send_ws_all(msg_type, ws_data, ws_msg):
        frame = json.loads(ws_msg)
        if frame["type"] == "notification":
            frames.append(frame["data"])

    monkeypatch.setattr(state, "_send_ws_all", send_ws_all)
    return pushed, frames


def _payload(title: str, **fields) -> NotificationPayload:
    # system.agent is passive by default; a note here asks for "default" unless the
    # case names a level, so the flags are what keeps it off a surface.
    fields.setdefault("priority", "default")
    return NotificationPayload(
        source="system", channel="system.agent", title=title, body="", **fields
    )


async def _push(state: DashboardState, payload: NotificationPayload) -> dict:
    note = state.notification_bus.push(payload)
    persist = state.last_notification_persist
    assert persist is not None and await persist
    return note


def _json_request(app: web.Application, path: str, body: dict) -> web.Request:
    raw = json.dumps(body).encode()
    reader = StreamReader(MagicMock(_reading_paused=False), 2**16)
    reader.feed_data(raw)
    reader.feed_eof()
    return make_mocked_request(
        "POST",
        path,
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=reader,
        app=app,
    )


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    return app


# ── 1. What each flag does on delivery ──


class TestDelivery:
    @pytest.mark.asyncio
    async def test_a_no_push_note_lands_in_the_bell_unread_and_reaches_no_web_push(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)
        await _push(state, _payload("Waiting on you", no_push=True))
        assert [note["title"] for note in state._notification_log] == ["Waiting on you"]
        assert unread_count(state._notification_log) == 1
        assert pushed == []
        assert frames[0]["no_push"] is True and "no_banner" not in frames[0]

    @pytest.mark.asyncio
    async def test_a_no_banner_note_still_pushes_counts_and_tells_every_dashboard(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)
        sse = state.register_sse()
        await _push(state, _payload("Waiting on you", no_banner=True))
        assert unread_count(state._notification_log) == 1
        assert [note["title"] for note in pushed] == ["Waiting on you"]
        assert frames[0]["no_banner"] is True and "no_push" not in frames[0]
        assert sse.get_nowait()["no_banner"] is True

    @pytest.mark.asyncio
    async def test_both_flags_leave_only_the_bell(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)
        await _push(state, _payload("Waiting on you", no_banner=True, no_push=True))
        assert unread_count(state._notification_log) == 1
        assert pushed == []
        assert {k: frames[0].get(k) for k in _FLAGS} == {"no_banner": True, "no_push": True}

    @pytest.mark.asyncio
    async def test_a_keyed_no_push_note_reaches_no_web_push_first_or_on_replacement(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)
        await _push(state, _payload("First", key="wait:a", priority="passive", no_push=True))
        # Default outranks passive, so this replacement is not quiet: only the flag
        # keeps it off the phone.
        await _push(state, _payload("Louder", key="wait:a", no_push=True))
        assert pushed == []
        assert [note["title"] for note in state._notification_log] == ["Louder"]
        assert "quiet" not in state._notification_log[0]
        assert [frame["no_push"] for frame in frames] == [True, True]
        assert unread_count(state._notification_log) == 1

    @pytest.mark.asyncio
    async def test_a_worker_thread_delivery_handed_to_the_loop_keeps_the_flags(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, _frames = _captured(monkeypatch, state)
        state.bind_serving_loop(asyncio.get_running_loop())
        sse = state.register_sse()
        await asyncio.to_thread(
            state.notification_bus.push, _payload("From a thread", no_banner=True, no_push=True)
        )
        delivered = await await_until(
            asyncio.ensure_future(sse.get()), what="the note delivered on the serving loop"
        )
        assert await state.last_notification_persist
        assert {k: delivered.get(k) for k in _FLAGS} == {"no_banner": True, "no_push": True}
        assert pushed == []

    def test_flags_must_be_booleans(self):
        for field in _FLAGS:
            with pytest.raises(NotificationValidationError):
                _payload("t", **{field: "yes"}).validate()


# ── 2. The flags survive storage, a restart and the feed ──


class TestStorage:
    @pytest.mark.asyncio
    async def test_flags_are_stored_read_back_after_a_restart_and_served_by_the_feed(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        await _push(state, _payload("Waiting on you", no_banner=True, no_push=True))
        assert {k: _load_notifications()[0].get(k) for k in _FLAGS} == {
            "no_banner": True,
            "no_push": True,
        }

        restarted = _make_state(monkeypatch, tmp_path)
        pushed, _frames = _captured(monkeypatch, restarted)
        held = restarted._notification_log
        assert {k: held[0].get(k) for k in _FLAGS} == {"no_banner": True, "no_push": True}
        assert unread_count(held) == 1
        # A restart re-reads the bell; it re-sends nothing to the phone.
        assert pushed == []

        monkeypatch.setattr(
            "kiro_crew.dashboard.messaging_api.notifications._withheld_from", lambda request: None
        )
        request = make_mocked_request("GET", "/api/notifications", app=_app(restarted))
        body = json.loads((await api_notifications(request)).body)
        assert body["unread"] == 1
        assert {k: body["notifications"][0].get(k) for k in _FLAGS} == {
            "no_banner": True,
            "no_push": True,
        }


# ── 3. Nothing from outside the gateway's own code can set them ──


class TestOnlyTheGatewaySetsThem:
    @pytest.mark.asyncio
    async def test_meta_cannot_set_either_flag(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        pushed, _frames = _captured(monkeypatch, state)
        note = await _push(state, _payload("t", meta={"no_banner": True, "no_push": True}))
        assert not set(_FLAGS) & set(note)
        assert len(pushed) == 1

    def test_the_legacy_notify_meta_cannot_set_either_flag(self, monkeypatch, tmp_path):
        """The road cron, hook, send_message and every other legacy producer use."""
        state = _make_state(monkeypatch, tmp_path)
        state.notify("cron", "t", "b", meta={"no_banner": True, "no_push": True, "job_id": "j"})
        note = state._notification_log[0]
        assert note["job_id"] == "j"
        assert not set(_FLAGS) & set(note)

    @pytest.mark.asyncio
    async def test_an_app_push_cannot_set_either_flag(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        pushed, _frames = _captured(monkeypatch, state)
        request = _json_request(
            _app(state),
            "/api/notifications/push",
            {
                "channel": "ticket-update",
                "title": "t",
                "no_banner": True,
                "no_push": True,
                "meta": {"no_banner": True, "no_push": True},
            },
        )
        request["app"] = "oncall-radar"
        with patch(
            "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
            return_value={"ticket-update": "default"},
        ):
            resp = await api_push_notification(request)
        assert resp.status == 200
        note = state._notification_log[0]
        assert note["source"] == "app:oncall-radar"
        assert not set(_FLAGS) & set(note)
        assert len(pushed) == 1

    @pytest.mark.asyncio
    async def test_an_agent_push_cannot_set_either_flag(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        pushed, _frames = _captured(monkeypatch, state)
        request = _json_request(
            _app(state),
            "/api/notifications/agent",
            {"title": "t", "priority": "default", "no_banner": True, "no_push": True},
        )
        request["internal_auth"] = True
        resp = await api_notification_agent_push(request)
        assert resp.status == 200
        assert not set(_FLAGS) & set(state._notification_log[0])
        assert len(pushed) == 1

    def test_the_send_notification_tool_forwards_neither_flag(self, monkeypatch):
        from kiro_crew.mcp_tools import messaging as tools

        posted: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            tools.mcp_core, "require_strict_session_key", lambda message: ("dashboard:s", "")
        )
        monkeypatch.setattr(tools.mcp_core, "_deny_channel_agent_messaging", lambda *a: "")
        monkeypatch.setattr(tools.mcp_core, "_vet_messaging_governance", lambda *a, **k: "")
        monkeypatch.setattr(
            tools.mcp_core, "_post", lambda path, body: posted.append((path, body)) or {"ok": True}
        )
        tools.send_notification(
            "send_notification", {"title": "t", "no_banner": True, "no_push": True}
        )
        assert posted == [("/api/notifications/agent", {"title": "t"})]


# ── 4. With neither flag set, nothing changes ──


class TestNothingElseChanges:
    @pytest.mark.asyncio
    async def test_plain_passive_quiet_and_approval_notes_deliver_as_before(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)

        await _push(state, _payload("plain"))
        await _push(state, _payload("passive", priority="passive"))
        await _push(state, _payload("keyed", key="k"))
        await _push(state, _payload("quiet", key="k"))
        state.notify("approval", "approve?", "b", meta={"approval_id": "a1"})
        await state.last_notification_persist

        seen = {
            note["title"]: (
                note.get("priority"),
                bool(note.get("quiet")),
                note["title"] in {p["title"] for p in pushed},
                note.get("acked", False) is False
                and note.get("priority") != "passive"
                and not note.get("silenced"),
            )
            for note in state._notification_log
        }
        # (priority, quiet, reached Web Push, counts as unread): the base's answers.
        assert seen == {
            "plain": ("default", False, True, True),
            "passive": ("passive", False, False, False),
            "quiet": ("default", True, False, True),
            "approve?": ("critical", False, True, True),
        }
        assert unread_count(state._notification_log) == 3
        assert [p["title"] for p in pushed] == ["plain", "keyed", "approve?"]
        assert all(not set(_FLAGS) & set(frame) for frame in frames)
        assert all(not set(_FLAGS) & set(note) for note in _load_notifications())

    @pytest.mark.asyncio
    async def test_an_urgent_note_alerts_even_when_gateway_code_sets_the_flags(
        self, monkeypatch, tmp_path
    ):
        state = _make_state(monkeypatch, tmp_path)
        pushed, frames = _captured(monkeypatch, state)
        approval = NotificationPayload(
            source="system",
            channel="system.approval",
            title="approve?",
            body="",
            no_banner=True,
            no_push=True,
        )
        await _push(state, approval)
        await _push(state, _payload("critical", priority="critical", no_banner=True, no_push=True))
        assert [p["title"] for p in pushed] == ["approve?", "critical"]
        assert all(not set(_FLAGS) & set(frame) for frame in frames)
        assert all(not set(_FLAGS) & set(note) for note in state._notification_log)
