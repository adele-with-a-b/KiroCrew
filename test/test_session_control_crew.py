"""``crew=`` on the five session tools (rfc-conductor-remote-dispatch.md, wave 1).

Drives the real ``/api/session-control/*`` handlers with a stubbed request, a real
dashboard state and a stub peer that records every call the hub makes over the
tunnel carrier. Pinned here:

* switch off (the default): the advertised schemas are unchanged, and a call
  carrying ``crew`` is refused ``remote_dispatch_disabled`` with no peer call;
* switch on: each verb lands on the ``api/chat`` route RFC §1 names, with
  ``agent``/``model`` passed through, ``memory_mode`` always on the create, and no
  ``agent`` sent when none was given;
* a path outside the proxy allowlist is refused server-side, and a hostile peer
  slot key never becomes a path;
* a credential planted in a peer reply reaches the caller redacted;
* a non-owner caller and a peer slot this caller did not dispatch are refused;
* nearby inputs: unknown, ambiguous and disconnected crews; a version-skewed crew
  still dispatches, and a call it does not know names both versions.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

import kiro_crew
from kiro_crew import crew_mode, mcp_dashboard, platform_compat, work_ledger
from kiro_crew.config.section_builders import _build_work_ledger_config
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.peer_redaction import redact_peer_text
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError
from kiro_crew.mcp_session_crew import CREW_TOOLS, with_crew_schema
from kiro_crew.remote_dispatch import REMOTE_DISPATCH_DISABLED
from kiro_crew.testing.synthetic_credentials import github_classic

#: A GitHub personal access token with a valid checksum, built at runtime so no
#: scanner reads this file as holding one.
PLANTED = github_classic(seed=51)

INSTANCE = "inst-lab"

#: The real owner check, kept before any test stubs it.
_REAL_OWNER_CHECK = crew.owner_unverifiable_reason


class _Content:
    def __init__(self, raw: bytes, fail: bool = False) -> None:
        self._raw = raw
        self._fail = fail

    async def iter_any(self):
        if self._fail:
            raise aiohttp.ClientPayloadError("cut")
        yield self._raw


class StubPeer:
    """The two carrier methods the hub calls, recording every call."""

    def __init__(self, version: str = kiro_crew.__version__) -> None:
        self.version = version
        self.calls: list[dict[str, Any]] = []
        self.replies: dict[tuple[str, str], tuple[int, Any]] = {}
        self.not_connected = False
        self.cut_body = False
        self.content_type = "application/json"

    def reply(self, method: str, path: str, status: int, body: Any) -> None:
        self.replies[(method, path)] = (status, body)

    async def peer_capability(self, instance_id: str, path: str):
        if self.not_connected:
            # The real carrier's spelling (``ssh_tunnel_manager_peer.peer_capability``).
            return False, {"error": "down", "code": "capability_peer_not_connected"}
        return True, {"version": self.version}

    @asynccontextmanager
    async def proxy_request(
        self, instance_id, method, path, *, params=None, data=None, content_type=""
    ):
        if self.not_connected:
            raise ProxyRequestError("proxy_peer_not_connected", "down", http_status=503)
        self.calls.append(
            {
                "instance": instance_id,
                "method": method,
                "path": path,
                "params": dict(params or {}),
                "body": json.loads(data) if data else None,
            }
        )
        status, body = self.replies.get((method, path), (200, {"ok": True}))
        yield SimpleNamespace(
            status=status,
            headers={"Content-Type": self.content_type},
            content=_Content(json.dumps(body).encode(), fail=self.cut_body),
        )


class _Registry:
    def __init__(self, rows) -> None:
        self._rows = rows

    def list(self):
        return list(self._rows)


def _conductor_mode(slot):
    """Make *slot* a conductor mode chat: a root on the configured conductor template."""
    slot.agent = crew_mode.crew_mode_agent()
    slot.agent_kind = "template"
    return slot


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A real state with one connected crew, the switch on, and the caller's tab."""
    state = _make_state(tmp_path)
    peer = StubPeer()
    state.instances_manager = peer
    state.instances_registry = _Registry(
        [SimpleNamespace(id=INSTANCE, name="lab"), SimpleNamespace(id="inst-b", name="other")]
    )
    caller = _busy(_slot(state, "chat-1"))
    _conductor_mode(caller)
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: True)
    # The verb tests stand in an admitting owner check so the rest of the path
    # can be driven; the real one is pinned by the ``*_owner_*`` tests below.
    monkeypatch.setattr(crew, "owner_unverifiable_reason", lambda state: "")
    return SimpleNamespace(state=state, peer=peer, caller=caller, tmp_path=tmp_path)


def _restart(env) -> None:
    """A hub restart: a fresh gateway state over the same data home and crews.

    Nothing held in memory crosses; the caller's tab comes back under its key,
    as a resumed chat does.
    """
    key = _key(env.caller)
    state = _make_state(env.tmp_path)
    state.instances_manager = env.peer
    state.instances_registry = env.state.instances_registry
    env.caller = _conductor_mode(_busy(_slot(state, "chat-1")))
    assert _key(env.caller) == key
    env.state = state


def _no_item_names_it(monkeypatch) -> None:
    """No work item admits the slot, so only the dispatch record can."""
    from kiro_crew.dashboard.handlers import remote_ingest

    async def never(board, inst, slot):
        return False

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", never)
    monkeypatch.setattr(remote_ingest, "holds_finished_slot", never)


def _drop_the_record(env) -> None:
    """Remove the caller's stored dispatch record, as for a slot opened before it was kept."""
    work_ledger.crew_sessions_path(_key(env.caller)).unlink(missing_ok=True)


def _request(state, key: str, *, body: dict | None = None, query: dict | None = None, path=""):
    request = MagicMock()
    request.app = {"state": state}
    request.path = path
    request.method = "GET" if query is not None else "POST"
    request.headers = {"X-Session-Key": key}
    request.query = query or {}
    marks = {"internal_auth": True, "peer_verified": True, "app": ""}
    request.get = lambda k, default=None: marks.get(k, default)

    async def _json():
        return body or {}

    request.json = _json
    return request


_ROUTES = {
    "create": handlers_sc.api_session_control_create,
    "send": handlers_sc.api_session_control_send,
    "stop": handlers_sc.api_session_control_stop,
    "close": handlers_sc.api_session_control_close,
}


def _call(env, verb: str, key: str | None = None, **fields) -> tuple[int, dict]:
    key = key or _key(env.caller)
    if verb == "read":
        req = _request(env.state, key, query={k: str(v) for k, v in fields.items()})
        resp = asyncio.run(handlers_sc.api_session_control_read(req))
    else:
        req = _request(env.state, key, body=fields)
        resp = asyncio.run(_ROUTES[verb](req))
    return resp.status, json.loads(resp.body.decode())


def _create(env, **fields) -> str:
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77", "agent": "kirocrew-worker"})
    status, body = _call(env, "create", crew="lab", **fields)
    assert status == 200, body
    return body["target"]


# ── switch off: nothing changes ──────────────────────────────────────────────


def test_the_switch_defaults_off_and_reads_only_a_real_bool():
    assert _build_work_ledger_config({}).remote_dispatch is False
    assert _build_work_ledger_config({"remote_dispatch": True}).remote_dispatch is True
    assert _build_work_ledger_config({"remote_dispatch": "true"}).remote_dispatch is False
    assert _build_work_ledger_config({"remote_dispatch": True, "max_depth": 3}).max_depth == 3


def test_switch_off_advertises_exactly_todays_schemas(monkeypatch):
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: False)
    # The session_harness preview filters `backend`; held on so only `crew` varies here.
    monkeypatch.setattr("kiro_crew.session_harness_preview.session_harness_enabled", lambda: True)
    # `crew_list` is the one row the switch hides outright.
    base = [t for t in mcp_dashboard.TABLE.list() if t["name"] != "crew_list"]
    assert mcp_dashboard._list_tools() == base
    for tool in mcp_dashboard._list_tools():
        assert "crew" not in tool["inputSchema"].get("properties", {})


def test_switch_on_adds_crew_to_the_five_tools_only(monkeypatch):
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.session_harness_preview.session_harness_enabled", lambda: True)
    listed = {t["name"]: t for t in mcp_dashboard._list_tools()}
    base = {t["name"]: t for t in mcp_dashboard.TABLE.list()}
    for name, tool in listed.items():
        has = "crew" in tool["inputSchema"].get("properties", {})
        assert has is (name in CREW_TOOLS), name
        if name == "session_status":
            # Takes no ``crew``; its description gains the note on its crew rows.
            assert tool == {**base[name], "description": tool["description"]}
            assert tool["description"].startswith(base[name]["description"])
        elif name not in CREW_TOOLS:
            assert tool == base[name]
    # The table's own descriptors are not mutated by the overlay.
    assert all(
        "crew" not in t["inputSchema"].get("properties", {}) for t in mcp_dashboard.TABLE.list()
    )
    assert with_crew_schema([{"name": "x"}], False) == [{"name": "x"}]


@pytest.mark.parametrize(
    "verb, fields",
    [
        ("create", {"crew": "lab"}),
        ("create", {"crew": "lab", "agent": "kirocrew-worker", "agent_kind": "template"}),
        ("send", {"crew": "lab", "target": "chat-77", "message": "hi"}),
        ("read", {"crew": "lab", "target": "chat-77"}),
        ("stop", {"crew": "lab", "target": "chat-77"}),
        ("close", {"crew": "lab", "target": "chat-77"}),
        ("send", {"crew": None, "target": "chat-77", "message": "hi"}),
    ],
)
def test_switch_off_refuses_any_crew_call_typed_with_no_peer_call(env, monkeypatch, verb, fields):
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, REMOTE_DISPATCH_DISABLED)
    assert env.peer.calls == []


def test_a_call_without_crew_never_enters_the_crew_path(env, monkeypatch):
    async def _boom(*a, **k):
        raise AssertionError("local call routed to the crew handler")

    monkeypatch.setattr(crew, "handle_crew_call", _boom)
    target = _slot(env.state, "chat-2")
    status, body = _call(env, "stop", target=target.key)
    # The local verb answered (an idle target has nothing to stop).
    assert status == 200 and "crew" not in body, body
    assert env.peer.calls == []


def test_the_schema_accepts_crew_so_the_gateway_can_answer_it():
    cleaned = mcp_dashboard.TABLE.validate(
        "session_send", {"target": "t", "message": "m", "crew": "lab"}
    )
    assert cleaned["crew"] == "lab"
    assert "crew" not in mcp_dashboard.TABLE.validate(
        "session_send", {"target": "t", "message": "m"}
    )


# ── switch on: each verb lands on its api/chat route ─────────────────────────


def test_create_posts_slots_with_memory_mode_then_renames(env):
    target = _create(env, title="worker A", agent="kirocrew-worker", model="sonnet")
    assert target == "chat-77"
    first, second = env.peer.calls
    assert (first["instance"], first["method"], first["path"]) == (
        INSTANCE,
        "POST",
        "api/chat/slots",
    )
    assert first["body"]["agent"] == "kirocrew-worker" and first["body"]["model"] == "sonnet"
    assert "memory_mode" in first["body"]
    assert (second["method"], second["path"], second["body"]) == (
        "PATCH",
        "api/chat/slots/chat-77/title",
        {"title": "worker A"},
    )


def test_create_without_agent_sends_no_agent(env):
    _create(env)
    (only,) = env.peer.calls
    assert set(only["body"]) == {"memory_mode"}


def test_send_read_stop_close_each_land_on_their_route(env):
    target = _create(env)
    env.peer.calls.clear()
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, {"title": "w", "messages": []})
    assert _call(env, "send", crew="lab", target=target, message="go")[0] == 200
    assert _call(env, "read", crew="lab", target=target, limit=5)[0] == 200
    assert _call(env, "stop", crew="lab", target=target)[0] == 200
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    seen = [(c["method"], c["path"], c["params"]) for c in env.peer.calls]
    assert seen == [
        ("POST", "api/chat", {"ws": "1"}),
        ("GET", f"api/chat/slots/{target}", {"limit": "5"}),
        ("POST", f"api/chat/slots/{target}/stop", {}),
        ("DELETE", f"api/chat/slots/{target}", {}),
    ]
    assert env.peer.calls[0]["body"] == {"message": "go", "slot": target, "turn_origin": "agent"}


def _page(first: int, total: int, roles: list[str]) -> dict:
    """A peer slot-detail page: rows ``[first, first + len(roles))`` of *total*."""
    return {
        "title": "w",
        "next_before": first,
        "total": total,
        "messages": [{"role": r, "content": f"m{first + i}"} for i, r in enumerate(roles)],
    }


def _read_since(env, page: dict, **fields) -> tuple[int, dict]:
    target = _create(env)
    env.peer.calls.clear()
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, page)
    return _call(env, "read", crew="lab", target=target, **fields)


def test_read_since_returns_only_later_rows_and_a_cursor(env):
    page = _page(2, 7, ["user", "assistant", "user", "assistant", "user"])
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4, 5, 6]
    assert [m["content"] for m in body["messages"]] == ["m4", "m5", "m6"]
    assert (body["next_since"], body["total"]) == (7, 7)
    # since=N is the peer's older-page read for [N, N+limit), one GET.
    (only,) = env.peer.calls
    assert only["params"] == {"limit": "5", "before": "9"}


def test_read_since_stops_before_an_in_flight_row(env):
    page = _page(3, 6, ["user", "assistant", "streaming"])
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4]
    assert body["next_since"] == 5 and body["streaming"] is True


def test_read_since_at_the_end_is_empty_with_the_same_cursor(env):
    status, body = _read_since(env, _page(3, 6, ["user", "assistant", "user"]), since=6)
    assert status == 200, body
    assert body["messages"] == [] and body["next_since"] == 6


def test_read_since_past_the_end_is_refused(env):
    status, body = _read_since(env, _page(3, 6, ["user", "assistant", "user"]), since=9)
    assert (status, body["code"]) == (409, "cursor_unavailable")


def test_read_since_a_page_cut_short_by_bytes_is_refused(env):
    # The crew dropped [4, 6) from its page for size: serving 6.. would skip them.
    status, body = _read_since(env, _page(6, 9, ["user", "assistant", "user"]), since=4)
    assert (status, body["code"]) == (409, "crew_page_cut")


def test_read_since_needs_positions_in_the_crew_reply(env):
    status, body = _read_since(env, {"title": "w", "messages": []}, since=1)
    assert (status, body["code"]) == (502, "crew_reply_malformed")


@pytest.mark.parametrize("since, code", [("-1", "invalid_since"), ("x", "invalid_pagination")])
def test_a_bad_since_is_refused_before_any_peer_call(env, since, code):
    target = _create(env)
    env.peer.calls.clear()
    status, body = _call(env, "read", crew="lab", target=target, since=since)
    assert (status, body["code"]) == (400, code)
    assert env.peer.calls == []


def test_a_tail_read_carries_indexes_and_a_cursor(env):
    status, body = _read_since(env, _page(4, 6, ["user", "assistant"]), limit=2)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4, 5]
    assert body["next_since"] == 6
    assert env.peer.calls[0]["params"] == {"limit": "2"}


def test_a_tail_read_of_a_running_session_issues_no_cursor(env):
    # [user, streaming, tool]: limit=1 sees only the tool. The later segment cut
    # deletes the chunk run and appends the reply at 2, so a cursor of 3 would
    # skip it for good.
    page = {**_page(2, 3, ["tool"]), "running": True}
    status, body = _read_since(env, page, limit=1)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [2]
    assert "next_since" not in body and body["total"] == 3


def test_a_since_read_of_a_running_session_still_resumes(env):
    page = {**_page(4, 6, ["user", "assistant"]), "running": True}
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert body["next_since"] == 6


def test_close_forgets_the_slot(env):
    target = _create(env)
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    status, body = _call(env, "send", crew="lab", target=target, message="again")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")


def test_a_create_with_work_item_is_born_bound_on_the_callers_ledger(env, monkeypatch):
    """Wave 4: ``work_item`` routes the create through the bound path, on the ledger
    the caller's own key names, and the reply says which item it bound."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import remote_ingest

    seen: dict = {}

    async def _bound(state, mgr, board, instance_id, item_id, create):
        from kiro_crew.dashboard.handlers import remote_placement

        # The explicit create is counted in flight while it runs (wave 5).
        assert remote_placement._INFLIGHT[state] == {instance_id: 1}
        seen.update(board=board, instance=instance_id, item=item_id, create=create)
        return "chat-77", {"key": "chat-77"}, SimpleNamespace(item_id=item_id, title="item one")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    status, body = _call(env, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert body["work_item_id"] == "it_0000abcd" and body["title"] == "item one"
    assert seen["board"] == session_ledger.ledger_key(_key(env.caller))
    assert seen["instance"] == INSTANCE and "memory_mode" in seen["create"]


def test_a_bound_create_reply_carries_the_binds_patrol_outcome(env, monkeypatch):
    """M4: the create reply carries the patrol outcome. The hub arms the caller's
    patrol for every create on another crew, after the bind, so the reply names
    that arm's outcome, which is the state the caller is left in."""
    from kiro_crew import conductor_patrol
    from kiro_crew.dashboard.handlers import remote_ingest

    async def _bound(state, mgr, board, instance_id, item_id, create):
        payload = {"key": "chat-77", "patrol": "armed", "patrol_reason": "no-loop"}
        return "chat-77", payload, SimpleNamespace(item_id=item_id, title="item one")

    async def _arm(state, board, **_kwargs):
        return "refused", "user-stopped"

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    monkeypatch.setattr(conductor_patrol, "ensure_patrol", _arm)
    monkeypatch.setattr(conductor_patrol, "patrol_note", lambda *_a, **_k: "arm one")
    status, body = _call(env, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert (body["patrol"], body["patrol_reason"], body["patrol_note"]) == (
        "refused",
        "user-stopped",
        "arm one",
    )


def test_after_a_restart_the_item_pair_still_fences_the_slot(env, monkeypatch):
    """A slot the dispatch record does not hold after a restart (one opened before
    the record was kept on disk) is admitted by an open item bound to it on that
    crew, and by nothing else."""
    from kiro_crew.dashboard.handlers import remote_ingest

    target = _create(env)
    _restart(env)
    _drop_the_record(env)

    async def never(board, inst, slot):
        return False

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", never)
    status, body = _call(env, "send", crew="lab", target=target, message="again")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    # The dispatch record is kept on disk here, so the refusal blames no restart
    # and names the path that holds whatever happens to the record.
    assert "restarts" not in body["error"] and "work_item=" in body["error"]

    async def only_target(board, inst, slot):
        return (inst, slot) == (INSTANCE, target)

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", only_target)
    assert _call(env, "send", crew="lab", target=target, message="again")[0] == 200


def test_after_a_restart_a_finished_items_worker_can_only_be_closed(env, monkeypatch):
    """A worker is closed after its item is finished. With no dispatch record for it
    no open item names its slot, so the finished item is what admits the close, and
    it admits nothing else."""
    from kiro_crew.dashboard.handlers import remote_ingest

    target = _create(env)
    _restart(env)
    _drop_the_record(env)

    async def never(board, inst, slot):
        return False

    async def only_target(board, inst, slot):
        return (inst, slot) == (INSTANCE, target)

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", never)
    monkeypatch.setattr(remote_ingest, "holds_finished_slot", never)
    status, body = _call(env, "close", crew="lab", target=target)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")

    monkeypatch.setattr(remote_ingest, "holds_finished_slot", only_target)
    env.peer.calls.clear()
    for verb, fields in (("send", {"message": "again"}), ("read", {"limit": 5}), ("stop", {})):
        status, body = _call(env, verb, crew="lab", target=target, **fields)
        assert (status, body["code"]) == (403, "crew_target_not_dispatched"), verb
    assert env.peer.calls == []
    status, body = _call(env, "close", crew="lab", target="chat-not-mine")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    assert [(c["method"], c["path"]) for c in env.peer.calls] == [
        ("DELETE", f"api/chat/slots/{target}")
    ]


def test_a_hub_restart_keeps_the_openers_right_to_its_crew_session(env, monkeypatch):
    """The dispatch record is on disk: after a restart the chat that opened a crew
    session with plain ``crew=`` still reads, sends to, stops and closes it, and a
    close it made is not undone by the next restart."""
    target = _create(env)
    _restart(env)
    _no_item_names_it(monkeypatch)
    env.peer.calls.clear()
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, {"title": "w", "messages": []})
    assert _call(env, "read", crew="lab", target=target, limit=5)[0] == 200
    assert _call(env, "send", crew="lab", target=target, message="go on")[0] == 200
    assert _call(env, "stop", crew="lab", target=target)[0] == 200
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    assert [(c["method"], c["path"]) for c in env.peer.calls] == [
        ("GET", f"api/chat/slots/{target}"),
        ("POST", "api/chat"),
        ("POST", f"api/chat/slots/{target}/stop"),
        ("DELETE", f"api/chat/slots/{target}"),
    ]
    _restart(env)
    status, body = _call(env, "send", crew="lab", target=target, message="again")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")


def test_after_a_hub_restart_another_session_is_still_refused(env, monkeypatch):
    """The record keeps the opener's key: no other chat, and not the same slot key
    on another crew, reaches the session after a restart."""
    target = _create(env)
    _restart(env)
    _no_item_names_it(monkeypatch)
    other = _conductor_mode(_busy(_slot(env.state, "chat-2")))
    env.peer.calls.clear()
    for verb, fields in (
        ("read", {"limit": 5}),
        ("send", {"message": "x"}),
        ("stop", {}),
        ("close", {}),
    ):
        status, body = _call(env, verb, key=_key(other), crew="lab", target=target, **fields)
        assert (status, body["code"]) == (403, "crew_target_not_dispatched"), verb
        status, body = _call(env, verb, crew="other", target=target, **fields)
        assert (status, body["code"]) == (403, "crew_target_not_dispatched"), verb
    assert env.peer.calls == []


def test_after_a_hub_restart_the_cap_still_counts_the_openers_sessions(env, monkeypatch):
    monkeypatch.setattr(crew, "MAX_CREW_SLOTS_PER_CALLER", 1)
    _create(env)
    _restart(env)
    env.peer.calls.clear()
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_dispatch_limit")
    assert env.peer.calls == []


@pytest.mark.parametrize(
    "damage",
    [
        lambda caller: "{torn",
        lambda caller: json.dumps({"callers": {caller: [[INSTANCE, "../etc"]]}}),
        lambda caller: json.dumps({"callers": {caller: f"{INSTANCE}/chat-77"}}),
        lambda caller: json.dumps({"callers": {caller: [[INSTANCE, "chat-77", "x"]]}}),
        lambda caller: json.dumps({"callers": {"chat-9": [[INSTANCE, "chat-77"]]}}),
    ],
    ids=["torn", "hostile-key", "wrong-shape", "wrong-arity", "another-callers-entry"],
)
def test_a_damaged_or_foreign_record_admits_nothing(env, monkeypatch, damage):
    """What the store holds is checked again on load: a torn file, a key that is not
    one plain segment, a wrong shape and another caller's entry all admit nothing."""
    target = _create(env)
    path = work_ledger.crew_sessions_path(_key(env.caller))
    path.parent.mkdir(parents=True, exist_ok=True)
    callers = json.loads(path.read_text(encoding="utf-8"))["callers"] if path.exists() else {}
    (caller,) = callers or ["chat-1"]
    path.write_text(damage(caller), encoding="utf-8")
    _restart(env)
    _no_item_names_it(monkeypatch)
    for slot in (target, "../etc"):
        status, body = _call(env, "send", crew="lab", target=slot, message="x")
        assert (status, body["code"]) == (403, "crew_target_not_dispatched"), slot
    assert crew._record(env.state) == {}
    # Content that cannot be trusted reads as no record, so the hub goes on.
    assert env.state in crew._LOADED


@pytest.mark.parametrize("fault", ["io-error", "oversized"])
def test_an_unreadable_record_is_never_read_as_empty(env, monkeypatch, fault):
    """A record that is there but cannot be read is not "no record". The restarted
    hub refuses a create before any peer call, stores nothing over the file, answers
    the fence from memory alone, and loads every slot once the file reads again."""
    from kiro_crew.work_ledger_records import MAX_RECORD_BYTES

    first = _create(env)
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-78"})
    assert _call(env, "create", crew="lab")[0] == 200
    path = work_ledger.crew_sessions_path(_key(env.caller))
    good = path.read_text(encoding="utf-8")
    broken = {"on": True}
    if fault == "oversized":
        padded = {**json.loads(good), "pad": "x" * (MAX_RECORD_BYTES + 1)}
        path.write_text(json.dumps(padded), encoding="utf-8")
    else:
        real = work_ledger.read_bytes_with_retry

        def failing(p, **kw):
            if broken["on"] and str(p).endswith(work_ledger.CREW_SESSIONS_FILE):
                raise OSError(5, "Input/output error")
            return real(p, **kw)

        monkeypatch.setattr(work_ledger, "read_bytes_with_retry", failing)
    kept = path.read_bytes()
    _restart(env)
    _no_item_names_it(monkeypatch)
    env.peer.calls.clear()
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (503, crew.DISPATCH_RECORD_UNREADABLE)
    status, body = _call(env, "send", crew="lab", target=first, message="x")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert env.peer.calls == [] and path.read_bytes() == kept
    assert env.state not in crew._LOADED
    # The store reads again: the next call loads it, and nothing was lost.
    broken["on"] = False
    path.write_text(good, encoding="utf-8")
    assert _call(env, "send", crew="lab", target=first, message="x")[0] == 200
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-79"})
    assert _call(env, "create", crew="lab")[0] == 200
    (held,) = json.loads(path.read_text(encoding="utf-8"))["callers"].values()
    assert sorted(slot for _crew, slot in held) == ["chat-77", "chat-78", "chat-79"]


def test_the_record_is_an_owner_only_file_under_the_work_ledger(env):
    _create(env)
    path = work_ledger.crew_sessions_path(_key(env.caller))
    assert path.is_relative_to(work_ledger.remote_dir().resolve())
    if platform_compat.IS_POSIX:
        # Mode bits mean owner-only on POSIX only; Windows keeps it in the ACL.
        assert path.stat().st_mode & 0o777 == 0o600
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert list(stored["callers"].values()) == [[[INSTANCE, "chat-77"]]]


def test_a_crew_create_refuses_local_only_fields(env):
    status, body = _call(env, "create", crew="lab", folder_id="f1")
    assert (status, body["code"]) == (400, "crew_field_unsupported")
    assert env.peer.calls == []


def test_a_template_kind_reaches_the_peer_create(env):
    """D6: the peer resolves a same-named crew member first unless the create says
    ``template``, so the kind rides the create; without it nothing changes."""
    _create(env, agent="kirocrew-worker", agent_kind="template")
    first = env.peer.calls[0]
    assert first["body"]["agent"] == "kirocrew-worker"
    assert first["body"]["agent_kind"] == "template"
    env.peer.calls.clear()
    _create(env, agent="kirocrew-worker")
    assert "agent_kind" not in env.peer.calls[0]["body"]
    env.peer.calls.clear()
    _create(env, agent="kirocrew-worker", agent_kind="")
    assert "agent_kind" not in env.peer.calls[0]["body"]


def test_a_bound_create_carries_the_template_kind(env, monkeypatch):
    from kiro_crew.dashboard.handlers import remote_ingest

    seen: dict = {}

    async def _bound(state, mgr, board, instance_id, item_id, create):
        seen.update(create)
        return "chat-77", {"key": "chat-77"}, SimpleNamespace(item_id=item_id, title="t")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    status, body = _call(
        env,
        "create",
        crew="lab",
        work_item="it_0000abcd",
        agent="kirocrew-worker",
        agent_kind="template",
    )
    assert status == 200, body
    assert seen["agent_kind"] == "template" and seen["agent"] == "kirocrew-worker"


@pytest.mark.parametrize(
    "fields, code",
    [
        ({"agent": "kirocrew-worker", "agent_kind": "member"}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": "Template"}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": True}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": ["template"]}, "invalid_agent_kind"),
        ({"agent_kind": "template"}, "agent_kind_requires_agent"),
        ({"agent": "  ", "agent_kind": "template"}, "agent_kind_requires_agent"),
    ],
)
def test_a_bad_agent_kind_is_refused_before_any_peer_call(env, fields, code):
    status, body = _call(env, "create", crew="lab", **fields)
    assert (status, body["code"]) == (400, code)
    assert env.peer.calls == []


# ── the path fence ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "api/instances/x/proxy/api/chat",
        "api/chat/../instances",
        "api/%252e%252e/api/instances",
        "api/agents",
    ],
)
def test_a_path_outside_the_allowlist_is_refused_server_side(path):
    peer = StubPeer()
    with pytest.raises(crew.CrewCallError) as err:
        asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path))
    assert err.value.code == "proxy_path_denied"
    assert peer.calls == []


@pytest.mark.parametrize("key", ["../../api/instances", "a/b", "..", "", 7])
def test_a_hostile_create_key_never_becomes_a_path(env, key):
    env.peer.reply("POST", "api/chat/slots", 200, {"key": key})
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "crew_reply_malformed")
    assert len(env.peer.calls) == 1
    assert crew._record(env.state) == {}


def test_a_non_json_peer_reply_is_refused(env):
    env.peer.content_type = "text/html"
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "proxy_content_type_refused")


def test_a_plain_404_from_a_route_the_crew_does_not_serve_is_still_a_404():
    """A crew with the preview off answers its work-item route as aiohttp's plain
    404; the hub sees the status, so its 404 branches run."""
    peer = StubPeer()
    peer.content_type = "text/plain"
    path = "api/chat/slots/chat-1/work-item"
    peer.reply("GET", path, 404, "404: Not Found")
    assert asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path)) == (404, None)
    peer.reply("GET", path, 200, "ok")
    with pytest.raises(crew.CrewCallError) as err:
        asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path))
    assert err.value.code == "proxy_content_type_refused"


# ── redaction ────────────────────────────────────────────────────────────────


def test_the_planted_credential_is_one_the_peer_chain_masks():
    assert PLANTED not in redact_peer_text(f"see {PLANTED}")


def test_a_credential_in_a_peer_reply_reads_redacted(env):
    target = _create(env, title="w")
    env.peer.reply(
        "GET",
        f"api/chat/slots/{target}",
        200,
        {"title": f"t {PLANTED}", "messages": [{"role": "assistant", "content": f"key {PLANTED}"}]},
    )
    status, body = _call(env, "read", crew="lab", target=target)
    assert status == 200
    assert PLANTED not in json.dumps(body)
    assert body["messages"][0]["role"] == "assistant"


def test_a_credential_in_a_peer_refusal_reads_redacted(env):
    env.peer.reply("POST", "api/chat/slots", 400, {"error": f"bad {PLANTED}"})
    status, body = _call(env, "create", crew="lab")
    assert status == 502
    assert PLANTED not in json.dumps(body)


# ── the caller rule ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "key", ["slack:C1:1700000000.000100", "cron:job-1", "subagent:abc", "side:chat-1", "workflow:w"]
)
def test_a_non_dashboard_caller_is_refused(env, key):
    status, body = _call(env, "create", key=key, crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert env.peer.calls == []


def test_a_worker_opened_for_another_session_is_refused(env):
    worker = _busy(_slot(env.state, "chat-w"))
    worker._created_by = _key(env.caller)
    status, body = _call(env, "create", key=_key(worker), crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert env.peer.calls == []


def test_a_channel_turn_is_refused(env):
    env.caller._turn_channel_origin = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "channel_caller")


def test_a_tab_with_no_running_turn_is_refused(env):
    env.caller.task = None
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "no_dashboard_turn")


# ── the target fence ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("verb", ["send", "read", "stop", "close"])
def test_a_peer_slot_this_caller_did_not_dispatch_is_refused(env, verb):
    fields = {"crew": "lab", "target": "chat-person"}
    if verb == "send":
        fields["message"] = "hi"
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert env.peer.calls == []


def test_another_callers_dispatch_is_refused(env):
    target = _create(env)
    other = _conductor_mode(_busy(_slot(env.state, "chat-9")))
    env.peer.calls.clear()
    status, body = _call(env, "stop", key=_key(other), crew="lab", target=target)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert env.peer.calls == []


def test_the_same_slot_on_another_crew_is_refused(env):
    target = _create(env)
    env.peer.calls.clear()
    status, body = _call(env, "stop", crew="other", target=target)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")


# ── nearby inputs ────────────────────────────────────────────────────────────


def test_an_unknown_crew_is_refused(env):
    status, body = _call(env, "create", crew="nope")
    assert (status, body["code"]) == (404, "crew_unknown")


def test_an_ambiguous_name_is_refused(env):
    env.state.instances_registry = _Registry(
        [SimpleNamespace(id="a", name="lab"), SimpleNamespace(id="b", name="lab")]
    )
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_ambiguous")


def test_an_id_resolves_and_wins_over_a_name(env):
    env.state.instances_registry = _Registry(
        [SimpleNamespace(id="x", name=INSTANCE), SimpleNamespace(id=INSTANCE, name="lab")]
    )
    _call(env, "create", crew=INSTANCE)
    assert env.peer.calls[0]["instance"] == INSTANCE


@pytest.mark.parametrize("value", ["", "   ", 5, None])
def test_an_empty_or_non_string_crew_is_refused(env, value):
    status, body = _call(env, "create", crew=value)
    assert (status, body["code"]) == (400, "crew_invalid")


def test_a_disconnected_crew_is_refused_typed(env):
    env.peer.not_connected = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (503, "proxy_peer_not_connected")


#: Another patch of this hub's own major.minor: the one skew the version read lets through.
_SAME_MINOR = ".".join([*kiro_crew.__version__.split(".")[:2], "99"])


@pytest.mark.parametrize("version", ["0.0.1", "99.0.0"])
def test_a_version_skewed_crew_is_refused_before_any_create(env, version):
    env.peer.version = version
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_version_mismatch")
    assert f"runs {version}" in body["error"] and kiro_crew.__version__ in body["error"]
    assert env.peer.calls == []


def test_a_placeholder_zero_version_is_refused_as_unknown(env):
    env.peer.version = "0"
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_version_mismatch")
    assert "runs an unknown version" in body["error"]
    assert env.peer.calls == []


@pytest.mark.parametrize("version", ["0.11.9", "0.12.0", "0", "build-x"])
def test_a_send_to_a_crew_on_another_major_minor_is_refused(env, version):
    target = _create(env)
    env.peer.version = version
    env.peer.calls.clear()
    status, body = _call(env, "send", crew="lab", target=target, message="go")
    assert (status, body["code"]) == (409, "crew_version_mismatch")
    assert env.peer.calls == []  # nothing reached the crew


def test_a_send_to_a_crew_on_another_patch_goes_ahead(env):
    target = _create(env)
    env.peer.version = _SAME_MINOR
    env.peer.calls.clear()
    status, body = _call(env, "send", crew="lab", target=target, message="go")
    assert status == 200, body
    assert env.peer.calls[0]["body"]["turn_origin"] == "agent"


def test_a_version_skew_is_refused_on_every_call(env):
    target = _create(env)
    env.peer.version = "0.0.1"
    env.peer.calls.clear()
    for verb, extra in (("send", {"message": "go"}), ("stop", {}), ("send", {"message": "again"})):
        status, body = _call(env, verb, crew="lab", target=target, **extra)
        assert (status, body["code"]) == (409, "crew_version_mismatch"), verb
    assert env.peer.calls == []


def test_a_route_the_crew_lacks_names_both_versions(env):
    env.peer.version = _SAME_MINOR
    target = _create(env)
    env.peer.content_type = "text/plain"  # aiohttp's own 404: no such route
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", 404, None)
    status, body = _call(env, "stop", crew="lab", target=target)
    assert (status, body["code"]) == (502, "crew_peer_incompatible")
    assert f"runs {_SAME_MINOR}" in body["error"] and kiro_crew.__version__ in body["error"]


@pytest.mark.parametrize(
    "status, payload, code",
    [
        (404, {"error": "gone", "code": "slot_not_found"}, "crew_slot_not_found"),
        (500, {"error": "boom"}, "crew_peer_refused"),
        (400, {"error": "bad", "code": "invalid_steer"}, "crew_peer_refused"),
    ],
)
def test_other_peer_failures_keep_their_codes(env, status, payload, code):
    target = _create(env)
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", status, payload)
    _, body = _call(env, "stop", crew="lab", target=target)
    assert body["code"] == code


def test_the_dispatch_cap_refuses_one_more(env, monkeypatch):
    monkeypatch.setattr(crew, "MAX_CREW_SLOTS_PER_CALLER", 1)
    _create(env)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_dispatch_limit")


def test_the_session_control_switch_withdraws_crew_calls_too(env, monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: False)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "session_control_disabled")
    assert env.peer.calls == []


def test_a_reply_cut_off_mid_body_is_a_typed_refusal(env):
    env.peer.cut_body = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "crew_peer_interrupted")
    assert crew._record(env.state) == {}


def test_a_failed_rename_keeps_the_created_key(env):
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    env.peer.reply("PATCH", "api/chat/slots/chat-77/title", 500, {"error": "no"})
    status, body = _call(env, "create", crew="lab", title="w")
    assert status == 200 and body["target"] == "chat-77" and body["title_error"]
    assert crew.dispatched_by(env.state, env.caller.key, INSTANCE, "chat-77")


@pytest.mark.parametrize(
    "status, reply, expected",
    [
        (200, {"ok": True, "steered": True}, {"steered": True, "started": False}),
        (
            200,
            {"ok": True, "steered": True, "held": True},
            {"steered": True, "started": False, "held": True},
        ),
        (200, {"ok": True, "queued": True}, {"steered": False, "started": False}),
        # The turn a steer waited on ended and the crew's drain began the entry.
        (
            200,
            {"ok": True, "queued": True, "started": True, "steerRefusal": "between_steps"},
            {"steered": False, "started": True},
        ),
        (
            200,
            {"ok": True, "queued": True, "steerRefusal": "permission_wait"},
            {"steered": False, "started": False, "steerRefusal": "permission_wait"},
        ),
        (
            200,
            {"ok": True, "queued": True, "heldForPerson": True},
            {"steered": False, "started": False, "heldForPerson": True},
        ),
        # A code this build does not know is not passed on as a reason.
        (
            200,
            {"ok": True, "queued": True, "steerRefusal": "<b>made up</b>"},
            {"steered": False, "started": False},
        ),
        # The crew's fair-admission queue answers 202 with no ``queued`` key.
        (202, {"ok": True}, {"steered": False, "started": False}),
        # An idle session: the crew names the slot it started the turn on.
        (200, {"ok": True, "slot": "chat-77", "mid": "m-1"}, {"steered": False, "started": True}),
        (200, {"ok": True, "held": True}, {"steered": False, "started": True}),
        # A Stop that landed before the turn began.
        (
            200,
            {"ok": True, "slot": "chat-77", "stopped": True},
            {"steered": False, "started": False},
        ),
    ],
)
def test_the_send_receipt_reports_what_the_crew_did(env, status, reply, expected):
    target = _create(env)
    env.peer.reply("POST", "api/chat", status, reply)
    code, body = _call(env, "send", crew="lab", target=target, message="now", steer=True)
    assert code == 200
    keys = ("steered", "started", "held", "steerRefusal", "heldForPerson")
    told = {k: body[k] for k in keys if k in body}
    assert told == expected
    assert env.peer.calls[-1]["body"]["steer"] is True


def test_a_bound_worker_cannot_dispatch_to_a_crew(env, monkeypatch):
    from kiro_crew import session_ledger, work_ledger

    worker_key = session_ledger.ledger_key(_key(env.caller))
    real = work_ledger.read_binding
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key, **kw: (
            ("chat-conductor", "it_00000001") if key == worker_key else real(key, **kw)
        ),
    )
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.CALLER_IS_WORKER)
    assert env.peer.calls == []


def test_an_unreadable_binding_fails_closed(env, monkeypatch):
    from kiro_crew import work_ledger

    def _boom(key, **kw):
        raise OSError("busy")

    monkeypatch.setattr(work_ledger, "read_binding", _boom)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.CALLER_IS_WORKER)
    assert env.peer.calls == []


def test_an_unbound_owner_tab_is_admitted(env):
    assert crew.caller_is_bound_worker(_key(env.caller)) is False
    assert _create(env) == "chat-77"


def test_a_conductor_mode_chat_is_admitted(env):
    assert crew_mode.slot_is_crew_mode_root(env.caller)
    assert _create(env) == "chat-77"


@pytest.mark.parametrize(
    "verb, fields",
    [
        ("create", {"crew": "lab"}),
        ("create", {"work_item": {"title": "t"}}),
        ("send", {"crew": "lab", "target": "chat-77", "message": "hi"}),
        ("read", {"crew": "lab", "target": "chat-77"}),
        ("stop", {"crew": "lab", "target": "chat-77"}),
        ("close", {"crew": "lab", "target": "chat-77"}),
    ],
)
def test_a_plain_owner_chat_is_refused_conductor_mode_only(env, verb, fields):
    env.caller.agent, env.caller.agent_kind = "kirocrew", "template"
    assert not crew_mode.slot_is_crew_mode_root(env.caller)
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, crew.CONDUCTOR_MODE_ONLY)
    assert "conductor mode" in body["error"]
    assert env.peer.calls == []


def test_an_incognito_tab_cannot_use_crew(env):
    env.caller.memory_mode = "incognito"
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "ephemeral_caller")
    assert env.peer.calls == []


def test_outbound_text_is_scrubbed_before_it_leaves(env):
    target = _create(env, title=f"t {PLANTED}")
    assert PLANTED not in json.dumps(env.peer.calls)
    assert _call(env, "send", crew="lab", target=target, message=f"use {PLANTED}")[0] == 200
    assert PLANTED not in json.dumps(env.peer.calls[-1]["body"])


@pytest.mark.parametrize("field", ["agent", "model"])
def test_a_selection_carrying_a_credential_is_refused_unsent(env, field):
    status, body = _call(env, "create", crew="lab", **{field: PLANTED})
    assert (status, body["code"]) == (400, "crew_field_invalid")
    assert env.peer.calls == []


def test_a_declined_stop_is_reported_as_declined(env):
    target = _create(env)
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", 200, {"ok": True, "compacting": True})
    status, body = _call(env, "stop", crew="lab", target=target)
    assert status == 200 and body["stopped"] is False and body["compacting"] is True


def test_a_turn_the_owner_did_not_send_is_refused(env, monkeypatch):
    """The real owner check: a turn not sent by the owner (a wake, a session_send)."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    env.caller._turn_owner_sent = False
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.OWNER_UNVERIFIABLE)
    assert env.peer.calls == []


def test_a_turn_the_owner_sent_is_admitted(env, monkeypatch):
    """The real owner check admits the owner's own turn in their own tab."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    env.caller._turn_owner_sent = True
    assert _REAL_OWNER_CHECK(env.caller) == ""
    assert _create(env) == "chat-77"


def test_the_owner_check_is_the_crew_read_gate_check():
    from kiro_crew.dashboard.handlers_instances_crew_reads import _slot_refusal
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-x")
    assert _slot_refusal(slot) is not None and _REAL_OWNER_CHECK(slot)
    slot._turn_owner_sent = True
    assert _slot_refusal(slot) is None and _REAL_OWNER_CHECK(slot) == ""
    slot._created_by = "dashboard:chat-1"
    assert _REAL_OWNER_CHECK(slot)


@pytest.mark.parametrize("steer", [False, True])
def test_every_crew_send_is_marked_agent_origin(env, steer):
    """A conductor's message must reach the crew as an agent's, never a person's turn."""
    from kiro_crew.dashboard.agent_origin import send_is_agent_origin

    target = _create(env)
    fields = {"crew": "lab", "target": target, "message": "go"}
    if steer:
        fields["steer"] = True
    assert _call(env, "send", **fields)[0] == 200
    assert send_is_agent_origin(env.peer.calls[-1]["body"])


# ── wave 5: a work item with no crew ─────────────────────────────────────────


def test_switch_off_a_work_item_create_without_crew_stays_local(env, monkeypatch):
    """Off, the create route never enters the crew path for ``work_item`` alone."""
    from kiro_crew.dashboard.handlers import remote_placement

    async def _boom(*a, **k):
        raise AssertionError("placement reached with the switch off")

    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    monkeypatch.setattr(crew, "handle_crew_call", _boom)
    monkeypatch.setattr(remote_placement, "place", _boom)
    # A plain tab: the local create inherits the caller's agent.
    plain = _busy(_slot(env.state, "chat-p"))
    off = _call(env, "create", key=_key(plain), work_item="it_0000abcd", dry_run=True)
    # The local verb's own dry-run answer, as on main for the same body.
    assert off == (200, {"dry_run": True}), off
    assert env.peer.calls == []


def test_switch_on_a_work_item_create_without_crew_is_placed(env, monkeypatch):
    from kiro_crew.dashboard.handlers import remote_placement

    seen: dict = {}

    async def _place(state, mgr, caller, body, *, board):
        seen.update(caller=caller, body=body, board=board)
        return {
            "target": "chat-9",
            "crew": INSTANCE,
            "work_item_id": body["work_item"],
        }, "lab"

    monkeypatch.setattr(remote_placement, "place", _place)
    status, body = _call(env, "create", work_item="it_0000abcd")
    assert status == 200, body
    assert (body["crew"], body["crew_name"], body["placed"]) == (INSTANCE, "lab", True)
    assert seen["body"] == {"work_item": "it_0000abcd"}
