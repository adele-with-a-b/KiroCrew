"""A kept chat's own identity token comes back to the gateway that adopts it.

The chat's MCP servers carry the token of the client that started them. The keeper
gets that token on its bootstrap line, holds it in memory and returns it beside the
proof of an authenticated welcome; the adopting client takes it once, makes it its
own, and publishes and claims it in the turn-start shape before the kept turn
resumes. A missing or malformed token is no token: the adopt goes on with the
client's fresh one. Design: runtime-ownership.md, "What the adopting gateway rebuilds".
"""

from __future__ import annotations

import asyncio
import collections
import dataclasses
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import chat_keeper, platform_compat, session_token_sig
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_keeper, client_lifecycle
from kiro_crew.acp.client_class import AcpClient
from kiro_crew.chat_keeper import records, wire
from kiro_crew.chat_keeper.keeper import Keeper, KeeperArgs
from kiro_crew.chat_keeper.transport import AttachState, KeeperAttachError, attach
from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.skipif(not chat_keeper.supported(), reason="the chat keeper is POSIX only")

SID = "11111111-2222-3333-4444-555555555555"
KEY = "dashboard:kept-1"
TOKEN = "ab" * 32
FRESH = "cd" * 32
SECRET = b"\x07" * wire.SECRET_BYTES
KEEPER_NONCE = b"\x5a" * wire.NONCE_BYTES
INSTANCE = "abc123def456"
STDOUT_LIMIT = 1 << 20
_ABSENT = object()


def _state_body(session_key: str = KEY, keeper_pid: int = 4242) -> dict[str, Any]:
    answer = {"id": 4, "result": {"sessionId": SID, "modes": {"currentModeId": "default"}}}
    return {
        "session_key": session_key,
        "keeper_pid": keeper_pid,
        "adapter_pid": keeper_pid,
        "returncode": None,
        "max_client_id": 3,
        "last_ack": 0,
        "seq": 0,
        "gap": False,
        "open_agent_requests": 0,
        "session_answers": {SID: json.dumps(answer)},
        "session_updates": {},
    }


class _Process:
    """The members of ``KeeperProcess`` the adopt reads, holding the welcome's token."""

    def __init__(self, token: str, events: list[Any], key: str = KEY) -> None:
        self.state = AttachState.from_json(_state_body(key))
        self.record = SimpleNamespace(instance=INSTANCE)
        self.pid = UNALLOCATABLE_PID
        self.held = True
        self.resumed = 0
        self._token = token
        self._events = events

    def take_session_token(self) -> str:
        token, self._token = self._token, ""
        return token

    def resume(self) -> bool:
        self.resumed += 1
        self.held = False
        self._events.append("resume")
        return True


class _Client:
    """The ``AcpClient`` members the adopt handshake and the claim read and write."""

    backend = "claude"
    _reads_back_session_mode = False
    _pins_starting_mode = True

    def __init__(self, process: Any, events: list[Any], key: str = KEY) -> None:
        self._process = process
        self._events = events
        self._session_key = key
        self._stub_session_token = FRESH
        self._mcp_gateway_socket: str | None = "/gw.sock"
        self._channel_id: str | None = None
        self._spawn_work_dir = "/work/kept"
        self._acp_backend = "claude"
        self._sandbox_mode = "strict"
        self._keeper_adopt_spent = False
        self._keeper_adopting: Any = None
        self.memory_mode = "persistent"
        self._resume_session_id: str | None = SID
        self._session_id: str | None = None
        self._resumed = False
        self._next_id = 1
        self._buffer: collections.deque = collections.deque(maxlen=100)
        self.status = "open"
        self.pin_error: BaseException | None = None
        self.last_prompt_stats = SimpleNamespace(restore_cost_session=lambda sid: None)
        self._sent: dict[int, str] = {}

    def _initialize_params(self) -> dict:
        return {"protocolVersion": 1}

    async def _send_request(self, method: str, params: dict) -> int:
        rid = self._next_id
        self._next_id += 1
        self._sent[rid] = method
        return rid

    async def _wait_for_response(self, rid: int, timeout: float) -> dict:
        if self._sent[rid] == "initialize":
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        return {"status": self.status}

    def _note_harness_adapter_version(self) -> None:
        return None

    def _capture_available_models(self, resp: dict) -> None:
        return None

    def _store_session_config(self, resp: dict) -> None:
        return None

    def _verify_session_mode(self, resp: dict) -> None:
        return None

    async def _pin_starting_mode(self, resp: dict) -> None:
        self._events.append("pin")
        if self.pin_error is not None:
            raise self.pin_error


class _Events(list):
    """Every publish, retract, claim, forget, pin and resume, in order."""

    claim_failure: BaseException | None = None


@pytest.fixture
def events(monkeypatch) -> _Events:
    seen = _Events()

    async def _claim(socket_path: str, pid: int, session_key: str, *args: Any, **kw: Any) -> bool:
        names = ("channel_id", "stub_session_token", "work_dir")
        sent = {"socket_path": socket_path, "pid": pid, "session_key": session_key}
        sent.update(dict(zip(names, args)))
        sent.update(kw)
        seen.append(("claim", sent))
        if seen.claim_failure is not None:
            raise seen.claim_failure
        return True

    monkeypatch.setattr(client_keeper, "keeper_process", lambda client: client._process)
    monkeypatch.setattr(
        session_token_sig, "publish_session_token", lambda t, k: seen.append(("publish", t, k))
    )
    monkeypatch.setattr(
        session_token_sig, "retract_session_token", lambda t: seen.append(("retract", t))
    )
    monkeypatch.setattr(claim_mod, "send_claim", _claim)
    monkeypatch.setattr(claim_mod, "forget_agent_binding", lambda t: seen.append(("forget", t)))
    monkeypatch.setattr(client_mod, "schedule_claim", lambda *a, **kw: seen.append(("turn", a)))
    return seen


def _published(events: list[Any]) -> list[tuple[str, str]]:
    return [(e[1], e[2]) for e in events if isinstance(e, tuple) and e[0] == "publish"]


def _claims(events: list[Any]) -> list[dict[str, Any]]:
    return [e[1] for e in events if isinstance(e, tuple) and e[0] == "claim"]


# ── the adopt (rulings R1, R3, R4; conditions 3 and 9) ──────────────────────────


@pytest.mark.asyncio
async def test_the_adopt_takes_the_kept_token_and_claims_it_whole_right_before_resume(
    events,
) -> None:
    process = _Process(TOKEN, events)
    client = _Client(process, events)

    await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    assert client._stub_session_token == TOKEN
    assert AcpClient.session_identity_token.fget(client) == TOKEN  # type: ignore[attr-defined]
    # Handed once: a second take is empty.
    assert process.take_session_token() == ""
    order = [e if isinstance(e, str) else e[0] for e in events]
    assert order == ["pin", "publish", "claim", "resume"]
    assert _published(events) == [(TOKEN, KEY)]
    (sent,) = _claims(events)
    assert sent["stub_session_token"] == TOKEN and sent["pid"] == UNALLOCATABLE_PID
    # The turn-start shape (``client_lifecycle.reclaim``), not the pre-session one.
    assert sent["work_dir"] == "/work/kept"
    assert sent["acp_backend"] == "claude" and sent["sandbox_mode"] == "strict"


@pytest.mark.asyncio
async def test_the_adopts_claim_frame_carries_the_confinement_and_the_folder(
    events, monkeypatch
) -> None:
    from kiro_crew import sandbox

    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    client = _Client(_Process(TOKEN, events), events)

    await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    (sent,) = _claims(events)
    frame = claim_mod.build_claim_frame(
        sent["pid"],
        sent["session_key"],
        sent["channel_id"],
        sent["stub_session_token"],
        sent["work_dir"],
        acp_backend=sent["acp_backend"],
        sandbox_mode=sent["sandbox_mode"],
    )
    assert frame.get("confined") is True
    assert frame["work_dir"] == "/work/kept"


@pytest.mark.asyncio
async def test_every_turn_after_the_adopt_names_the_kept_token(events) -> None:
    client = _Client(_Process(TOKEN, events), events)
    await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    for _ in range(3):
        client_lifecycle.reclaim(client)  # type: ignore[arg-type]

    turns = [e[1] for e in events if isinstance(e, tuple) and e[0] == "turn"]
    assert [args[4] for args in turns] == [TOKEN, TOKEN, TOKEN]


@pytest.mark.asyncio
async def test_without_a_gateway_socket_the_kept_token_is_still_published(events) -> None:
    client = _Client(_Process(TOKEN, events), events)
    client._mcp_gateway_socket = None

    await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    assert _published(events) == [(TOKEN, KEY)]
    assert _claims(events) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [RuntimeError("the claim broke"), asyncio.CancelledError()], ids=["error", "cancel"]
)
async def test_an_adopt_that_fails_after_the_publish_retracts_the_kept_token(
    events, failure
) -> None:
    process = _Process(TOKEN, events)
    client = _Client(process, events)
    events.claim_failure = failure

    with pytest.raises(type(failure)):
        await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    assert ("retract", TOKEN) in events and ("forget", TOKEN) in events
    assert client._stub_session_token == FRESH
    assert process.resumed == 0
    # The start's retry loads the session in a fresh process, as for any refusal.
    assert client._resume_session_id == SID and client._session_id is None


@pytest.mark.asyncio
async def test_a_cancel_during_the_publish_retracts_the_kept_token_after_its_write(
    events, monkeypatch
) -> None:
    # A cancel does not stop the publish's thread: the retract must wait for its write.
    loop = asyncio.get_running_loop()
    mapping: set[str] = set()
    gate = threading.Event()
    entered, written, retracted = asyncio.Event(), asyncio.Event(), asyncio.Event()

    def _publish(token: str, key: str) -> None:
        loop.call_soon_threadsafe(entered.set)
        gate.wait()
        mapping.add(token)
        events.append(("publish", token, key))
        loop.call_soon_threadsafe(written.set)

    def _retract(token: str) -> None:
        mapping.discard(token)
        events.append(("retract", token))
        retracted.set()

    monkeypatch.setattr(session_token_sig, "publish_session_token", _publish)
    monkeypatch.setattr(session_token_sig, "retract_session_token", _retract)
    client = _Client(_Process(TOKEN, events), events)
    adopt = asyncio.ensure_future(client_keeper.adopt_session(client))  # type: ignore[arg-type]
    try:
        await await_until(entered, what="the publish's thread")
        adopt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await adopt
    finally:
        gate.set()
    await await_until(written, what="the publish's write")
    await await_until(retracted, what="the retract")

    assert TOKEN not in mapping, "the kept token's mapping outlived the cancelled adopt"
    assert client._stub_session_token == FRESH
    assert _claims(events) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["status", "pin"])
async def test_a_refused_adopt_publishes_nothing_and_leaves_the_token_nowhere(
    events, refusal
) -> None:
    process = _Process(TOKEN, events)
    client = _Client(process, events)
    if refusal == "status":
        client.status = "saved"
    else:
        client.pin_error = client_keeper.KeeperAdoptRefused("the mode would not pin")

    with pytest.raises(client_keeper.KeeperAdoptRefused):
        await client_keeper.adopt_session(client)  # type: ignore[arg-type]

    assert _published(events) == [] and _claims(events) == []
    assert client._stub_session_token == FRESH
    assert process.take_session_token() == "", "the refused adopt took and dropped it"


@pytest.mark.asyncio
async def test_two_chats_kept_through_one_restart_each_get_back_their_own_token(
    events,
) -> None:
    other_key, other_token = "dashboard:kept-2", "ef" * 32
    first = _Client(_Process(TOKEN, events), events)
    second = _Client(_Process(other_token, events, other_key), events, other_key)

    await asyncio.gather(
        client_keeper.adopt_session(first),  # type: ignore[arg-type]
        client_keeper.adopt_session(second),  # type: ignore[arg-type]
    )

    assert first._stub_session_token == TOKEN
    assert second._stub_session_token == other_token
    assert sorted(_published(events)) == sorted([(TOKEN, KEY), (other_token, other_key)])
    assert sorted((c["stub_session_token"], c["session_key"]) for c in _claims(events)) == sorted(
        [(TOKEN, KEY), (other_token, other_key)]
    )


# ── the welcome a keeper sends (ruling R2; conditions 2, 4 and 5) ───────────────


class _FakeKeeper:
    """A keeper's socket end of the handshake, sending a welcome with given extras."""

    def __init__(self, extras: dict[str, Any], session_key: str = KEY) -> None:
        self.extras = extras
        self.session_key = session_key

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        decoder = wire.FrameDecoder()
        nonce = KEEPER_NONCE
        hello = {"wire": wire.KEEPER_WIRE_VERSION, "instance": INSTANCE, "nonce": nonce.hex()}
        writer.write(wire.json_frame(wire.K_HELLO, hello))
        await writer.drain()
        frames: list[tuple[int, bytes]] = []
        while not frames:
            data = await reader.read(65536)
            if not data:
                writer.close()
                return
            frames.extend(decoder.feed(data))
        auth = wire.parse_json(frames[0][1])
        theirs = bytes.fromhex(str(auth["nonce"]))
        welcome = {
            "proof": wire.proof(SECRET, wire.ROLE_KEEPER, INSTANCE, nonce, theirs),
            "state": _state_body(self.session_key, os.getpid()),
            **self.extras,
        }
        writer.write(wire.json_frame(wire.K_WELCOME, welcome))
        await writer.drain()
        while await reader.read(65536):
            pass
        writer.close()


async def _fake_keeper(sock_dir: Path, fake: _FakeKeeper, **launch: Any) -> tuple[Any, Any]:
    path = sock_dir / "k.s"
    server = await asyncio.start_unix_server(fake.serve, path=str(path))
    record = records.KeeperRecord(
        instance=INSTANCE,
        session_key=KEY,
        backend=launch.pop("backend", "claude"),
        keeper_pid=os.getpid(),
        keeper_start=platform_compat.get_process_start_id(os.getpid()),
        adapter_pid=os.getpid(),
        socket=str(path),
        wire=wire.KEEPER_WIRE_VERSION,
        created=1.0,
        launch=launch,
    )
    return server, record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        _ABSENT,
        None,
        7,
        [TOKEN],
        {"token": TOKEN},
        "",
        TOKEN.upper(),
        "zz" * 32,
        TOKEN[:-1],
        TOKEN + "a",
        TOKEN + "\n",
        " " + TOKEN,
    ],
    ids=[
        "absent",
        "null",
        "number",
        "list",
        "object",
        "empty",
        "uppercase",
        "not-hex",
        "63",
        "65",
        "newline",
        "space",
    ],
)
async def test_a_missing_or_malformed_token_is_no_token_and_the_adopt_goes_on(
    events, short_sock_dir, value
) -> None:
    extras = {} if value is _ABSENT else {"session_token": value}
    server, record = await _fake_keeper(short_sock_dir, _FakeKeeper(extras))
    try:
        process = await attach(record, SECRET, hold=True, stdout_limit=STDOUT_LIMIT)
        assert process.state.session_key == KEY, "the welcome is not refused"
        token = process.take_session_token()
        assert token == ""
        client = _Client(_Process(token, events), events)
        await client_keeper.adopt_session(client)  # type: ignore[arg-type]
        await process.detach(0)
    finally:
        server.close()
    assert client._session_id == SID, "the chat is adopted"
    assert client._stub_session_token == FRESH
    assert _published(events) == [] and _claims(events) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("hold, kept", [(True, TOKEN), (False, "")])
async def test_only_an_adopting_attach_keeps_the_welcomes_token(short_sock_dir, hold, kept) -> None:
    server, record = await _fake_keeper(short_sock_dir, _FakeKeeper({"session_token": TOKEN}))
    try:
        process = await attach(record, SECRET, hold=hold, stdout_limit=STDOUT_LIMIT)
        token = process.take_session_token()
        await process.detach(0)
    finally:
        server.close()
    assert token == kept
    assert TOKEN not in repr(process.state)
    assert TOKEN not in json.dumps(dataclasses.asdict(process.state))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["the slot's own", "another chat", "another backend", "another sandbox"]
)
async def test_only_the_slots_own_keeper_has_its_token_published(
    events, monkeypatch, short_sock_dir, case
) -> None:
    fake = _FakeKeeper(
        {"session_token": TOKEN}, "dashboard:another" if case == "another chat" else KEY
    )
    launch: dict[str, Any] = {"sandbox": "old" if case == "another sandbox" else "now"}
    if case == "another backend":
        launch["backend"] = "codex"
    server, record = await _fake_keeper(short_sock_dir, fake, **launch)
    ended: list[str] = []

    async def _end(rec: Any, why: str, **_: Any) -> None:
        ended.append(why)

    async def _on() -> bool:
        return True

    monkeypatch.setattr(records, "live_records", lambda: [record])
    monkeypatch.setattr(records, "read_key", lambda instance: SECRET)
    monkeypatch.setattr(client_keeper, "eligible", lambda c: True)
    monkeypatch.setattr(client_keeper, "_config_async", _on)
    monkeypatch.setattr(client_keeper, "_end_unadopted", _end)
    monkeypatch.setattr(client_keeper, "_HOLDS", {})
    monkeypatch.setattr(client_keeper, "_conductor_window_now", lambda c: 0)
    client = _Client(None, events)
    try:
        process = await client_keeper.adopt_for(client, lambda: "now")  # type: ignore[arg-type]
        if process is not None:
            client._process = process
            await client_keeper.adopt_session(client)  # type: ignore[arg-type]
            await process.detach(0)
    finally:
        server.close()
    if case == "the slot's own":
        assert ended == [] and _published(events) == [(TOKEN, KEY)]
        assert client._stub_session_token == TOKEN
    else:
        assert process is None and len(ended) == 1
        assert _published(events) == [] and _claims(events) == []
        assert client._stub_session_token == FRESH


def test_the_wire_version_stays_1_and_an_old_gateway_still_reads_a_new_welcome() -> None:
    assert wire.KEEPER_WIRE_VERSION == 1
    keeper = Keeper(KeeperArgs(INSTANCE, Path("/nonexistent"), 30.0, ["x"]), SECRET, KEY, 0, TOKEN)
    # The token sits beside the proof, never in the state every gateway parses.
    assert TOKEN not in json.dumps(keeper.state())
    assert AttachState.from_json(keeper.state()).session_key == KEY
    # A keeper launched without one (an older gateway's bootstrap) sends none.
    old = Keeper(KeeperArgs(INSTANCE, Path("/nonexistent"), 30.0, ["x"]), SECRET, KEY)
    assert old.session_token == ""
    assert (
        Keeper(
            KeeperArgs(INSTANCE, Path("/x"), 30.0, ["x"]), SECRET, KEY, 0, "A" * 64
        ).session_token
        == ""
    )


# ── a real keeper (condition 1) ─────────────────────────────────────────────────


def _argv_and_env(pid: int) -> tuple[list[str], bytes]:
    if sys.platform == "darwin":
        from kiro_crew import platform_compat_proctable as proctable

        argv = proctable.darwin_process_argv(pid) or []
        env = b"\0".join(proctable.darwin_process_environ(pid) or [])
        return argv, env
    proc = Path("/proc") / str(pid)
    argv = (proc / "cmdline").read_bytes().decode("utf-8", "replace").split("\0")
    return argv, (proc / "environ").read_bytes()


@pytest.mark.asyncio
@pytest.mark.xdist_group(name="chat_keeper_process")
async def test_a_real_keeper_hands_the_token_back_beside_its_proof_and_nowhere_else(
    short_sock_dir,
) -> None:
    from spawn_test_helpers import unblocked_signals

    from kiro_crew.chat_keeper.spawn import KeeperSpawn

    fake_adapter = Path(__file__).parent / "fixtures" / "chat_keeper" / "fake_adapter.py"
    spawn = KeeperSpawn(
        session_key=KEY,
        backend="claude",
        adopt_secs=60,
        stdout_limit=STDOUT_LIMIT,
        home=short_sock_dir,
        session_token=TOKEN,
    )
    assert TOKEN not in repr(spawn)
    assert await asyncio.to_thread(spawn.prepare)
    with unblocked_signals():
        launcher = await asyncio.create_subprocess_exec(
            *spawn.wrap([sys.executable, str(fake_adapter)]),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    first = await await_until(asyncio.ensure_future(spawn.finish(launcher)), what="the keeper")
    try:
        # The launching gateway's own attach keeps none: it holds the token already.
        assert first.take_session_token() == ""
        await first.detach(first.stdout.consumed_seq)
        (record,) = records.live_records(short_sock_dir)
        key = records.read_key(record.instance, short_sock_dir)
        assert key is not None
        second = await attach(record, key, hold=True, stdout_limit=STDOUT_LIMIT)
        assert second.take_session_token() == TOKEN
        assert second.take_session_token() == ""
        assert TOKEN not in repr(second.state)
        assert TOKEN not in json.dumps(dataclasses.asdict(second.state))
        folder = records.keepers_dir(short_sock_dir)
        for name in (f"{record.instance}.json", f"{record.instance}.log"):
            assert TOKEN.encode() not in (folder / name).read_bytes(), name
        argv, env = _argv_and_env(record.keeper_pid)
        assert "--kirocrew-chat-keeper" in argv, "the keeper's argv was read"
        # This launcher's environment has no token, so one here came from the
        # bootstrap. A real keeper starts with the adapter's, which carries it.
        assert (
            TOKEN not in "\0".join(argv) and TOKEN.encode() not in env
        ), "the bootstrap put the token in the keeper's argv or added it to its environment"
        second.request_terminate()
        await await_until(asyncio.ensure_future(second.wait()), what="the keeper's exit")
    finally:
        for live in records.live_records(short_sock_dir):
            try:
                platform_compat.kill_process_group(live.keeper_pid, platform_compat.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass


@pytest.mark.asyncio
async def test_a_keeper_for_another_chat_is_refused_before_its_token_is_read(
    short_sock_dir,
) -> None:
    server, record = await _fake_keeper(
        short_sock_dir, _FakeKeeper({"session_token": TOKEN}, "dashboard:another")
    )
    try:
        with pytest.raises(KeeperAttachError):
            await attach(record, SECRET, hold=True, stdout_limit=STDOUT_LIMIT)
    finally:
        server.close()
