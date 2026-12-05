"""POST /api/chat/slots/{slot}/attach-conversation points a new chat at a Claude conversation."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard import attach_conversation as mod


class _Map:
    """The one ``SessionMap`` read the handler makes: a key's CURRENT conversation.

    ``current`` holds the ids rows carry in their ``sid`` field; ``past`` holds ids a
    row carries only in ``sid_history``, which the real ``sid_record`` keeps out of
    ``sid`` (``session_map_sid_history.past_sids``).
    """

    def __init__(
        self, current: dict[str, str] | None = None, past: dict[str, str] | None = None
    ) -> None:
        self.current = dict(current or {})
        self.past = dict(past or {})
        self.reads: list[str] = []

    def sid_record(self, key: str) -> dict:
        self.reads.append(key)
        history = [{"sid": self.past[key], "provider": "", "until": ""}] if key in self.past else []
        return {
            "sid": self.current.get(key, ""),
            "provider": "",
            "history": history,
            "cap": 32,
            "full": False,
        }


class _Sessions:
    def __init__(
        self,
        mapped: str = "",
        current: dict[str, str] | None = None,
        past: dict[str, str] | None = None,
    ) -> None:
        self.mapped = mapped
        self.seeded: list[tuple] = []
        self._session_map = _Map(current, past)

    def mapped_sid(self, key: str) -> str:
        return self.mapped or self._session_map.current.get(key, "")

    def seed_conversation(self, key, sid, *, provider="", cwd=""):
        self.seeded.append((key, sid, provider, cwd))
        self._session_map.current[key] = sid


class _Slot:
    def __init__(self, key: str) -> None:
        self.key = key
        self.linked_session_key = ""
        self._lock = asyncio.Lock()


class _State:
    owner_id = ""

    def __init__(self, sessions: _Sessions, slots: tuple[str, ...] = ("chat-1",)) -> None:
        self.sessions = sessions
        self._slots = {name: _Slot(name) for name in slots}


def _transcript(config_dir, sid: str, cwd: str, folder: str = "-proj") -> None:
    d = config_dir / "projects" / folder
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "summary"}, {"type": "user", "cwd": cwd, "sessionId": sid}]
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(mod, "_slot_starts_on", lambda key, backend: True)
    return tmp_path / "claude"


async def _post(state, body, headers=None, slot="chat-1"):
    app = web.Application()
    app["state"] = state
    as_owner(app)
    app.router.add_post(
        "/api/chat/slots/{slot}/attach-conversation", mod.api_chat_slot_attach_conversation
    )
    async with TestClient(TestServer(app)) as client:
        r = await client.post(
            f"/api/chat/slots/{slot}/attach-conversation", json=body, headers=headers or {}
        )
        return r.status, await r.json()


@pytest.mark.asyncio
async def test_a_new_chat_is_seeded_with_the_conversation_and_its_folder(env):
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/Users/someone/project")
    sessions = _Sessions()
    status, body = await _post(_State(sessions), {"session_id": sid})
    assert status == 200, body
    assert body["cwd"] == "/Users/someone/project"
    assert sessions.seeded == [("dashboard:chat-1", sid, "claude_code", "/Users/someone/project")]


@pytest.mark.asyncio
async def test_a_chat_with_its_own_conversation_is_refused(env):
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions(mapped="other")
    status, _ = await _post(_State(sessions), {"session_id": sid})
    assert status == 409 and sessions.seeded == []


@pytest.mark.asyncio
async def test_an_app_token_is_refused_even_on_its_own_slot(env):
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions()
    status, _ = await _post(_State(sessions), {"session_id": sid}, headers={"X-Test-App": "a"})
    assert status == 404 and sessions.seeded == []


@pytest.mark.asyncio
async def test_an_internal_secret_caller_is_refused_even_on_its_own_slot(env):
    """An agent that holds the internal secret (in a sandbox or not) is not the owner."""
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions()

    @web.middleware
    async def _internal(request, handler):
        # What ``token_auth`` leaves on such a call: the grant mark, no ``app`` claim.
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = _State(sessions)
    app.router.add_post(
        "/api/chat/slots/{slot}/attach-conversation", mod.api_chat_slot_attach_conversation
    )
    async with TestClient(TestServer(app)) as client:
        r = await client.post(
            "/api/chat/slots/chat-1/attach-conversation", json={"session_id": sid}
        )
        body = await r.json()
    assert r.status == 403 and body["code"] == "owner_only"
    assert sessions.seeded == []


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["../../etc/passwd", "*", "", None, "ABC"])
async def test_a_non_uuid_id_is_refused(env, raw):
    sessions = _Sessions()
    status, _ = await _post(_State(sessions), {"session_id": raw})
    assert status == 400 and sessions.seeded == []


@pytest.mark.asyncio
async def test_a_missing_or_duplicated_transcript_is_refused(env):
    sid = str(uuid.uuid4())
    sessions = _Sessions()
    status, _ = await _post(_State(sessions), {"session_id": sid})
    assert status == 404
    _transcript(env, sid, "/p", folder="-a")
    _transcript(env, sid, "/p", folder="-b")
    status, body = await _post(_State(sessions), {"session_id": sid})
    assert status == 404 and "more than one" in body["error"]
    assert sessions.seeded == []


@pytest.mark.asyncio
async def test_a_chat_on_another_backend_is_refused(env, monkeypatch):
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    monkeypatch.setattr(mod, "_slot_starts_on", lambda key, backend: False)
    sessions = _Sessions()
    status, _ = await _post(_State(sessions), {"session_id": sid})
    assert status == 409 and sessions.seeded == []


@pytest.mark.asyncio
async def test_a_conversation_open_in_another_chat_is_refused(env):
    """Two open chats on one id are two writers on one transcript."""
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions(current={"dashboard:chat-0": sid})
    status, body = await _post(_State(sessions, ("chat-0", "chat-1")), {"session_id": sid})
    assert status == 409, body
    assert body["code"] == "conversation_open_elsewhere"
    assert "open in another chat" in body["error"]
    # Plain words only: neither chat's session key is named.
    assert "dashboard:" not in body["error"] and "chat-0" not in body["error"]
    assert sessions.seeded == []


@pytest.mark.asyncio
async def test_a_closed_chat_that_still_names_the_id_does_not_refuse(env):
    """A close leaves the map row, so a closed chat's row still names the id.

    Re-opening an archived conversation in a new chat keeps working.
    """
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    # chat-0's row names the id; chat-0 is not in the open register.
    sessions = _Sessions(current={"dashboard:chat-0": sid})
    status, body = await _post(_State(sessions), {"session_id": sid})
    assert status == 200, body
    assert sessions.seeded == [("dashboard:chat-1", sid, "claude_code", "/p")]


@pytest.mark.asyncio
async def test_a_closed_holder_listed_first_does_not_hide_an_open_one(env):
    """Every open chat is asked, so a first match on a closed row cannot mask one."""
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions(current={"dashboard:closed-0": sid, "dashboard:chat-2": sid})
    state = _State(sessions, ("chat-1", "chat-2"))
    status, body = await _post(state, {"session_id": sid})
    assert status == 409 and body["code"] == "conversation_open_elsewhere", body
    assert sessions.seeded == []


@pytest.mark.asyncio
async def test_an_id_only_in_an_open_chats_past_is_still_accepted(env):
    """Pins today's behaviour: an id in another chat's past alone does not refuse.

    Only a CURRENT conversation counts; a discarded id or ``sid_history`` is not.
    """
    sid, now = str(uuid.uuid4()), str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions(current={"dashboard:chat-0": now}, past={"dashboard:chat-0": sid})
    status, body = await _post(_State(sessions, ("chat-0", "chat-1")), {"session_id": sid})
    assert status == 200, body
    assert sessions.seeded == [("dashboard:chat-1", sid, "claude_code", "/p")]


@pytest.mark.asyncio
async def test_the_check_and_the_seed_hold_the_lock_with_no_gap(env):
    """Two new chats attaching one id at once: exactly one wins.

    Each attach holds its own chat's lock, so the race is closed only because the
    open-elsewhere check and the seed run with no await between them.
    """
    sid = str(uuid.uuid4())
    _transcript(env, sid, "/p")
    sessions = _Sessions()
    state = _State(sessions, ("chat-1", "chat-2"))
    held: list[bool] = []
    reads = sessions._session_map.sid_record
    seed = sessions.seed_conversation

    def _read(key):
        held.append(any(s._lock.locked() for s in state._slots.values()))
        return reads(key)

    def _seed(key, sid_, **kw):
        held.append(state._slots[key.split(":", 1)[1]]._lock.locked())
        seed(key, sid_, **kw)

    sessions._session_map.sid_record = _read
    sessions.seed_conversation = _seed
    app = web.Application()
    app["state"] = state
    as_owner(app)
    app.router.add_post(
        "/api/chat/slots/{slot}/attach-conversation", mod.api_chat_slot_attach_conversation
    )
    async with TestClient(TestServer(app)) as client:

        async def _one(name):
            r = await client.post(
                f"/api/chat/slots/{name}/attach-conversation", json={"session_id": sid}
            )
            return r.status, (await r.json()).get("code")

        results = sorted(await asyncio.gather(_one("chat-1"), _one("chat-2")))
    assert results == [(200, None), (409, "conversation_open_elsewhere")]
    assert len(sessions.seeded) == 1
    assert held and all(held)
