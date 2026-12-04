"""``GET /api/chat/session-ids``: which chats a caller is shown, open or closed, and with what.

Each test names the harm it stops. The real handler runs behind the chat test app,
with a temporary data home; closed chats are real transcripts the slot save wrote.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from slot_ownership_checkpoint_helpers import (  # noqa: F401 -- fixtures are requested by name
    _NOT_FOUND,
    APP,
    _as,
    _persist_and_close,
    state_fixture,
)

from kiro_crew.dashboard.handlers import session_ids
from kiro_crew.dashboard.handlers.slot_sids import api_chat_slot_sids
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.dashboard.token_auth_app_scope import app_token_path_allowed
from kiro_crew.session_map import SessionMap

_EVENTS = "kiro_crew.dashboard.ws_event_scope._read_declared_events_checked"
_CACHE = "kiro_crew.dashboard.ws_event_scope._declared_cache"
_ALLOWLIST = "kiro_crew.dashboard.token_auth._app_api_allowlist"
_SELECTION = "kiro_crew.session_agent_selection.session_agent_selection_name"
_STAMPS = "kiro_crew.crew_mode.live_stamps"
_PARENTS = "kiro_crew.dashboard.session_control_parts.crew_filing._frame_parents"
_OWN = ("=/api/chat/session-ids",)
#: What the consuming app holds today: its own prefix, two chat entries, one config entry.
_HELD = (f"/api/apps/{APP}", "=/api/chat", "/api/chat/slots", "=/api/config/app-store")
_USER = (True, frozenset({"slots:user"}))
_ROW_KEYS = {
    "key",
    "sid",
    "discarded_sid",
    "sid_history",
    "sid_history_full",
    "provider",
    "agent",
    "created_at",
    "closed",
    "dispatched",
}


class _AuditSpy:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)

    def outcomes(self) -> list[str]:
        return [str(r.get("outcome")) for r in self.rows if r.get("operation") == "session_ids"]


@pytest.fixture()
def audit(monkeypatch):
    spy = _AuditSpy()
    monkeypatch.setattr("kiro_crew.dashboard.handlers.sel", lambda: spy)
    return spy


@pytest.fixture()
def smap(state, tmp_path):
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        state.sessions._session_map = SessionMap()
        yield state.sessions._session_map


@pytest.fixture(params=[True, False], ids=["listed", "left-out"])
def form(request, monkeypatch):
    """Both forms of :data:`session_ids.LIST_DISPATCHED`; the shipped one is ``listed``."""
    monkeypatch.setattr(session_ids, "LIST_DISPATCHED", request.param)
    return request.param


def _client(state, caller: str | None) -> TestClient:
    app = _make_app(state)
    app.router.add_get(session_ids.ROUTE, session_ids.api_chat_session_ids)
    app.middlewares.insert(0, _as(caller))
    return TestClient(TestServer(app))


async def _get(state, caller, *, entries=_OWN, events=_USER, query=""):
    with (
        patch(_EVENTS, return_value=events),
        patch.dict(_CACHE, clear=True),
        patch(_ALLOWLIST, return_value=entries),
    ):
        async with _client(state, caller) as client:
            resp = await client.get(session_ids.ROUTE + query)
            return resp.status, await resp.json()


def _keys(body) -> list[str]:
    return sorted(row["key"] for row in body["chats"])


async def _closed(state, smap, name: str, **slot_kw) -> str:
    """A chat the slot save wrote and the person closed, with two ids in the map."""
    slot = state.get_or_create_slot(name, **slot_kw)
    slot.agent = "line-agent"
    key = f"dashboard:{name}"
    smap.set(key, f"{name}-s1", provider="claude_code")
    smap.clear_sid(key)
    smap.set(key, f"{name}-s2", provider="claude_code")
    await _persist_and_close(state, slot)
    return key


async def _rewrite_line(state, key: str, fields: dict[str, Any]) -> None:
    """Change a closed chat's saved metadata line, off the loop as the gateway writes it."""
    await asyncio.to_thread(state.conversation_log.update_metadata, key, fields)


def _open(state, smap, name: str, **slot_kw):
    slot = state.get_or_create_slot(name, **slot_kw)
    slot.agent = "live-agent"
    smap.set(f"dashboard:{name}", f"{name}-live", provider="claude_code")
    return slot


@pytest.mark.asyncio
async def test_an_app_holding_only_its_four_entries_is_refused(state, smap, audit) -> None:
    """None of the entries the app already holds may hand it closed chats unasked."""
    await _closed(state, smap, "c1", origin=SlotOrigin.USER)
    with patch(_ALLOWLIST, return_value=_HELD):
        assert app_token_path_allowed(APP, session_ids.ROUTE) is False
    assert await _get(state, APP, entries=_HELD) == (404, _NOT_FOUND)
    assert audit.outcomes() == ["denied"]


@pytest.mark.asyncio
async def test_a_wider_grant_without_the_own_entry_reads_nothing(state, smap, audit) -> None:
    """A prefix or wildcard the middleware admits is not the owner's approval of this route."""
    await _closed(state, smap, "c1", origin=SlotOrigin.USER)
    for wide in (("/api/chat",), ("*",), ("/api/*",)):
        with patch(_ALLOWLIST, return_value=wide):
            assert app_token_path_allowed(APP, session_ids.ROUTE) is True
        assert await _get(state, APP, entries=wide) == (404, _NOT_FOUND)
    assert audit.outcomes() == ["denied"] * 3


@pytest.mark.asyncio
async def test_a_held_back_entry_does_not_admit(state, smap, audit, monkeypatch) -> None:
    """An update that adds the entry is not an approval until the owner approves it."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import token_auth_app_scope as scope_mod

    await _closed(state, smap, "c1", origin=SlotOrigin.USER)
    declared = SimpleNamespace(permissions=SimpleNamespace(api=list(_HELD + _OWN)))
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _a: True)
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda _a: declared)
    for approved, expected in ((_HELD, 404), (_HELD + _OWN, 200)):
        monkeypatch.setattr(
            "kiro_crew.apps.manager.staged_app_grants", lambda _a, _f, _d, ok=approved: list(ok)
        )
        scope_mod._app_perms_cache.clear()
        scope_mod._app_grant_facts.clear()
        with patch(_EVENTS, return_value=_USER), patch.dict(_CACHE, clear=True):
            async with _client(state, APP) as client:
                resp = await client.get(session_ids.ROUTE)
                assert resp.status == expected


@pytest.mark.asyncio
async def test_a_disabled_app_reads_nothing(state, smap, audit) -> None:
    await _closed(state, smap, "c1", origin=SlotOrigin.USER)
    assert await _get(state, APP, events=(False, frozenset())) == (404, _NOT_FOUND)


@pytest.mark.asyncio
async def test_a_chat_outside_the_scope_is_left_out(state, smap, audit) -> None:
    """Another app's chat, a cron chat and an unexposed app's chat stay hidden, open or closed."""
    await _closed(state, smap, "theirs-closed", app="other-app", origin=SlotOrigin.APP)
    _open(state, smap, "theirs-open", app="other-app", origin=SlotOrigin.APP)
    await _closed(state, smap, "cron-closed", origin=SlotOrigin.CRON)
    _open(state, smap, "cron-open", origin=SlotOrigin.CRON)
    # The app's own slot linked to a person's conversation answers for that one.
    state.get_or_create_slot("mine-linked", app=APP).linked_session_key = "slack:1.2"
    smap.set("slack:1.2", "person-sid", provider="claude_code")
    mine = await _closed(state, smap, "mine", origin=SlotOrigin.USER)
    status, body = await _get(state, APP)
    assert (status, _keys(body)) == (200, [mine])
    exposed = (True, frozenset({"slots:app:other-app"}))
    status, body = await _get(state, APP, events=exposed)
    assert (status, _keys(body)) == (200, [])


@pytest.mark.asyncio
async def test_incognito_temporary_and_live_worker_chats_are_never_listed(
    state, smap, audit, form
) -> None:
    """In both forms: a privacy flag, a private line or slot mode, and a live worker."""
    flagged = await _closed(state, smap, "flagged", origin=SlotOrigin.USER)
    smap.set_flag(flagged, "incognito", True)
    temporary = await _closed(state, smap, "temporary", origin=SlotOrigin.USER)
    await _rewrite_line(state, temporary, {"memory_mode": "temporary"})
    spaced = await _closed(state, smap, "spaced-mode", origin=SlotOrigin.USER)
    await _rewrite_line(state, spaced, {"memory_mode": "Incognito "})
    # A mode no reader knows cannot be judged, open or closed.
    unknown = await _closed(state, smap, "unknown-mode", origin=SlotOrigin.USER)
    await _rewrite_line(state, unknown, {"memory_mode": "weird"})
    _open(state, smap, "open-unknown", origin=SlotOrigin.USER).memory_mode = "weird"
    _open(state, smap, "open-incognito", origin=SlotOrigin.USER).memory_mode = "incognito"
    worker = _open(state, smap, "worker", origin=SlotOrigin.USER)
    worker._created_by = "dashboard:root"
    plain = await _closed(state, smap, "plain", origin=SlotOrigin.USER)
    with patch(_STAMPS, return_value={"worker": ("root", False)}):
        for caller in (APP, ""):
            status, body = await _get(state, caller)
            assert (status, _keys(body)) == (200, [plain])


@pytest.mark.asyncio
async def test_a_chat_another_chat_opened_follows_the_one_switch(state, smap, audit, form) -> None:
    """Listed with ``dispatched: true`` in the shipped form, left out in the other."""
    child = await _closed(state, smap, "child", origin=SlotOrigin.USER)
    await _rewrite_line(state, child, {"created_by": "dashboard:parent"})
    _open(state, smap, "live-child", origin=SlotOrigin.USER)._created_by = "dashboard:parent"
    plain = await _closed(state, smap, "plain", origin=SlotOrigin.USER)
    status, body = await _get(state, APP)
    assert status == 200
    if form:
        flags = {row["key"]: row["dispatched"] for row in body["chats"]}
        assert flags == {child: True, "dashboard:live-child": True, plain: False}
        assert "dashboard:parent" not in str(body)
    else:
        assert _keys(body) == [plain]


@pytest.mark.asyncio
async def test_no_field_beyond_the_ten(state, smap, audit, form) -> None:
    """A row's links, paths, flags and engine fields never reach the answer."""
    key = await _closed(state, smap, "busy", origin=SlotOrigin.USER)
    smap.set(key, "busy-s3", provider="claude_code", cwd="/private/project", kas_memory="on")
    smap.set_slack_link(key, "1.2", "C123")
    smap.set_flag(key, "suppress_replay", True)
    smap.set_project_override(key, "/private/project")
    status, body = await _get(state, APP)
    assert status == 200
    (row,) = body["chats"]
    assert set(row) == (_ROW_KEYS if form else _ROW_KEYS - {"dispatched"})
    assert all(set(item) == {"sid", "provider", "until"} for item in row["sid_history"])
    assert "/private/project" not in str(body) and "C123" not in str(body)


@pytest.mark.asyncio
async def test_a_planted_row_cannot_widen_the_answer(state, smap, audit) -> None:
    """Alias spellings, bad ids, channel keys, linked and unreadable lines are left out."""
    real = await _closed(state, smap, "real", origin=SlotOrigin.USER)
    smap._data["dashboard:dashboard_real"] = {"sid": "alias-sid"}
    alias_line = state.conversation_log._path("dashboard:dashboard_real")
    alias_line.write_text('{"_type": "metadata", "origin": "user"}\n', encoding="utf-8")
    # A bare Slack timestamp is the legacy spelling of ``slack:1.5``; a live slot on it
    # is not how the gateway reaches that row.
    smap._data["1.5"] = {"sid": "bare-sid"}
    state.get_or_create_slot("bare", origin=SlotOrigin.USER).linked_session_key = "1.5"
    smap._data["dashboard:long"] = {"sid": "x" * 5000, "discarded_sid": "y" * 5000}
    smap._data["slack:9.9"] = {"sid": "channel-sid"}
    channel = state.conversation_log._path("slack:9.9")
    channel.write_text('{"_type": "metadata", "origin": "user"}\n', encoding="utf-8")
    linked = await _closed(state, smap, "linked", origin=SlotOrigin.USER)
    await _rewrite_line(state, linked, {"linked_session_key": "slack:9.9"})
    broken = await _closed(state, smap, "broken", origin=SlotOrigin.USER)
    path = state.conversation_log._path(broken)
    path.write_text("not json\n" + path.read_text().split("\n", 1)[1], encoding="utf-8")
    state.conversation_log._invalidate_cache(broken)
    for caller in (APP, ""):
        status, body = await _get(state, caller)
        assert (status, _keys(body)) == (200, [real])
        assert "alias-sid" not in str(body) and "bare-sid" not in str(body)
        assert "x" * 100 not in str(body)


@pytest.mark.asyncio
async def test_the_sid_filter_finds_one_chat_by_any_of_its_ids(state, smap, audit) -> None:
    key = await _closed(state, smap, "found", origin=SlotOrigin.USER)
    smap.clear_sid(key)
    smap.set(key, "found-s3", provider="claude_code")
    for sid in ("found-s1", "found-s2", "found-s3"):
        status, body = await _get(state, APP, query=f"?sid={sid}")
        assert (status, _keys(body)) == (200, [key]), sid
    nothing = {"chats": [], "private_sids": []}
    assert (await _get(state, APP, query="?sid=unknown"))[1] == nothing
    assert (await _get(state, APP, query="?sid=" + "z" * 5000))[0] == 400
    other = await _closed(state, smap, "other", app="other-app", origin=SlotOrigin.APP)
    assert (await _get(state, APP, query=f"?sid={other[10:]}-s2"))[1] == nothing
    twin = await _closed(state, smap, "twin", origin=SlotOrigin.USER)
    smap.set(twin, "found-s3", provider="claude_code")
    assert (await _get(state, APP, query="?sid=found-s3"))[1] == nothing
    assert "ambiguous" in audit.outcomes()


async def _private_chats(state, smap) -> dict[str, str]:
    """One private chat of each kind the route can tell, plus an ordinary one."""
    temporary = await _closed(state, smap, "tmp", origin=SlotOrigin.USER)
    await _rewrite_line(state, temporary, {"memory_mode": "temporary"})
    incognito = await _closed(state, smap, "inc", origin=SlotOrigin.USER)
    await _rewrite_line(state, incognito, {"memory_mode": "incognito"})
    flagged = await _closed(state, smap, "flag", origin=SlotOrigin.USER)
    smap.set_flag(flagged, "temporary", True)
    _open(state, smap, "live", origin=SlotOrigin.USER).memory_mode = "incognito"
    plain = await _closed(state, smap, "plain", origin=SlotOrigin.USER)
    return {"tmp": temporary, "inc": incognito, "flag": flagged, "plain": plain}


@pytest.mark.asyncio
async def test_a_private_chat_is_named_only_by_an_id_the_caller_sent(state, smap, audit) -> None:
    """Its sent id comes back in ``private_sids``; its key and every other fact do not."""
    keys = await _private_chats(state, smap)
    query = "?sid=tmp-s1&sid=inc-s2&sid=flag-s2&sid=live-live&sid=plain-s2&sid=tmp-s1"
    for caller in (APP, ""):
        status, body = await _get(state, caller, query=query)
        assert status == 200
        assert body["private_sids"] == ["tmp-s1", "inc-s2", "flag-s2", "live-live"]
        assert _keys(body) == [keys["plain"]]
        text = str(body)
        for name in ("tmp", "inc", "flag", "live"):
            assert f"dashboard:{name}" not in text
    _status, body = await _get(state, APP)
    assert "private_sids" not in body and _keys(body) == [keys["plain"]]


@pytest.mark.asyncio
async def test_a_private_chat_outside_the_scope_is_not_named(state, smap, audit) -> None:
    theirs = await _closed(state, smap, "theirs", app="other-app", origin=SlotOrigin.APP)
    await _rewrite_line(state, theirs, {"memory_mode": "temporary"})
    status, body = await _get(state, APP, query="?sid=theirs-s1&sid=theirs-s2")
    assert (status, body) == (200, {"chats": [], "private_sids": []})


@pytest.mark.asyncio
async def test_an_unsent_id_of_the_same_private_chat_is_not_echoed(state, smap, audit) -> None:
    await _private_chats(state, smap)
    status, body = await _get(state, APP, query="?sid=tmp-s2")
    assert (status, body) == (200, {"chats": [], "private_sids": ["tmp-s2"]})
    assert "tmp-s1" not in str(body)


@pytest.mark.asyncio
async def test_over_100_ids_answers_400(state, smap, audit) -> None:
    await _closed(state, smap, "c1", origin=SlotOrigin.USER)
    many = "?" + "&".join(f"sid=id-{n}" for n in range(session_ids.MAX_SIDS + 1))
    status, body = await _get(state, APP, query=many)
    assert (status, body["code"]) == (400, "too_many_sids")
    enough = "?" + "&".join(f"sid=id-{n}" for n in range(session_ids.MAX_SIDS))
    assert (await _get(state, APP, query=enough))[0] == 200


@pytest.mark.asyncio
async def test_no_sid_means_no_private_sids_key(state, smap, audit) -> None:
    await _private_chats(state, smap)
    for caller in (APP, ""):
        status, body = await _get(state, caller)
        assert status == 200 and set(body) == {"chats"}


@pytest.mark.asyncio
async def test_closed_chats_in_scope_are_returned(state, smap, audit) -> None:
    """The person's closed ordinary chat, its ids, creation time and committed agent."""
    key = await _closed(state, smap, "past", origin=SlotOrigin.USER)
    open_slot = _open(state, smap, "now", origin=SlotOrigin.USER)
    with patch(_SELECTION, side_effect=lambda k: "recorded-agent" if k == key else None):
        status, body = await _get(state, APP)
    rows = {row["key"]: row for row in body["chats"]}
    assert status == 200 and set(rows) == {key, "dashboard:now"}
    past = rows[key]
    assert (past["sid"], past["discarded_sid"], past["provider"]) == (
        "past-s2",
        "past-s1",
        "claude_code",
    )
    assert [h["sid"] for h in past["sid_history"]] == ["past-s1"]
    assert (past["sid_history_full"], past["closed"], past["agent"]) == (
        False,
        True,
        "recorded-agent",
    )
    assert isinstance(past["created_at"], str) and past["created_at"]
    now = rows["dashboard:now"]
    assert (now["closed"], now["agent"], now["sid"]) == (False, "live-agent", "now-live")
    assert now["created_at"] == open_slot.created_at


@pytest.mark.asyncio
async def test_a_closed_chat_without_a_record_falls_back_to_its_line(state, smap, audit) -> None:
    key = await _closed(state, smap, "plain", origin=SlotOrigin.USER)
    with patch(_SELECTION, return_value=None):
        _status, body = await _get(state, "")
    assert [(row["key"], row["agent"]) for row in body["chats"]] == [(key, "line-agent")]


def _claims(**claims: Any):
    """Middleware publishing exactly *claims*, as the token middleware would; ``app``
    left out means no app claim at all (the gateway's own internal call)."""

    @web.middleware
    async def identity(request: web.Request, handler):
        for name, value in claims.items():
            request[name] = value
        return await handler(request)

    return identity


async def _call(state, claims: dict[str, Any], method: str = "GET", entries=_OWN, events=_USER):
    """The route and its sids sibling behind the real slot checkpoint, as *claims*."""
    app = web.Application(middlewares=[_claims(**claims), slot_ownership_middleware])
    app["state"] = state
    app.router.add_get(session_ids.ROUTE, session_ids.api_chat_session_ids)
    app.router.add_get("/api/chat/slots/{slot}/sids", api_chat_slot_sids)
    with (
        patch(_EVENTS, return_value=events),
        patch.dict(_CACHE, clear=True),
        patch(_ALLOWLIST, return_value=entries),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.request(method, session_ids.ROUTE)
            sibling = await client.request(method, "/api/chat/slots/mine/sids")
            body = await resp.json() if method == "GET" else None
            return resp.status, body, sibling.status


_NON_OWNER = {"app": "", "user": "U0SOMEONEELSE", "is_dashboard_user": True}
_OWNER = {"app": "", "user": "local-app", "is_dashboard_user": True}


@pytest.mark.asyncio
async def test_a_non_owner_dashboard_session_gets_the_siblings_refusal(state, smap, audit) -> None:
    """An empty app claim that is not the owner is refused 403 ``owner_only``, as on sids."""
    mine = await _closed(state, smap, "mine", origin=SlotOrigin.USER)
    state.get_or_create_slot("mine", origin=SlotOrigin.USER)
    status, body, sibling = await _call(state, _NON_OWNER)
    assert (status, body["code"], sibling) == (403, "owner_only", 403)
    assert (await _call(state, _NON_OWNER, method="HEAD"))[::2] == (403, 403)
    status, body, _sibling = await _call(state, _OWNER)
    assert status == 200 and mine in _keys(body)


@pytest.mark.asyncio
async def test_an_apps_agent_on_the_internal_transport_is_that_app(state, smap, audit) -> None:
    """An app claim the internal transport derived needs the app's entry and scope."""
    mine = await _closed(state, smap, "mine", origin=SlotOrigin.USER)
    theirs = await _closed(state, smap, "theirs", app="other-app", origin=SlotOrigin.APP)
    agent = {"app": APP, "internal_auth": True, "is_dashboard_user": False}
    assert (await _call(state, agent, entries=()))[:2] == (404, _NOT_FOUND)
    assert (await _call(state, agent, method="HEAD", entries=()))[0] == 404
    status, body, _sibling = await _call(state, agent)
    assert (status, _keys(body)) == (200, [mine])
    status, body, _sibling = await _call(state, {"internal_auth": True}, entries=())
    assert (status, _keys(body)) == (200, sorted([mine, theirs]))


@pytest.mark.asyncio
async def test_an_adopted_live_worker_is_never_listed(state, smap, audit) -> None:
    """The worker test reads the frame's parent edges, and fails closed on a fault."""
    root = _open(state, smap, "root", origin=SlotOrigin.USER)
    root.agent = root.crew_mode_agent = "my-conductor"
    _open(state, smap, "adopted", origin=SlotOrigin.USER)
    closed = await _closed(state, smap, "closed", origin=SlotOrigin.USER)
    parents = {"adopted": {"slot": "root", "key": "root"}}
    with patch(_PARENTS, return_value=parents):
        status, body = await _get(state, "")
    assert (status, _keys(body)) == (200, sorted([closed, "dashboard:root"]))
    with patch(_STAMPS, side_effect=RuntimeError("stamps")):
        status, body = await _get(state, "")
    assert (status, _keys(body)) == (200, [closed])


@pytest.mark.asyncio
async def test_a_wrong_type_app_or_origin_fails_closed(state, smap, audit) -> None:
    """``false``, ``0`` and ``[]`` are not read as an empty owner app or origin."""
    for name, fields in (("f", {"app": False}), ("z", {"origin": 0}), ("e", {"origin": []})):
        key = await _closed(state, smap, name, origin=SlotOrigin.USER)
        await _rewrite_line(state, key, fields)
    plain = await _closed(state, smap, "plain", origin=SlotOrigin.USER)
    for caller in (APP, ""):
        status, body = await _get(state, caller)
        assert (status, _keys(body)) == (200, [plain])
