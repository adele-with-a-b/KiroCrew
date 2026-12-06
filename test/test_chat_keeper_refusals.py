"""The chat keeper's refusals, its bootstrap's bad inputs, and how it ends, in process.

A keeper runs here inside the test process, over a real unix socket and a real stand-in
adapter (``fixtures/chat_keeper/fake_adapter.py``), so what it does is measured: a keeper
started as its own process leaves through ``os._exit``, which saves no coverage. Its
``os._exit`` raises instead, and its signal to its own group reaches only the adapter,
because the keeper's group here is the test's. Every wait is on a frame, an exit or a
state the keeper sets, under the lost-run bound. Design: runtime-ownership.md, "Chats that
outlive the gateway: the chat keeper".
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import signal
import socket
import struct
import sys
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable, NoReturn

import pytest
import pytest_asyncio

from kiro_crew import chat_keeper, platform_compat
from kiro_crew.chat_keeper import KEEPER_ARGV_MARKER
from kiro_crew.chat_keeper import keeper as keeper_mod
from kiro_crew.chat_keeper import wire
from kiro_crew.chat_keeper.keeper import Keeper, KeeperArgs
from kiro_crew.mcp_gateway import socketsec
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

pytestmark = [
    pytest.mark.skipif(not chat_keeper.supported(), reason="the chat keeper is POSIX only"),
    pytest.mark.xdist_group(name="chat_keeper_process"),
]

FAKE_ADAPTER = Path(__file__).parent / "fixtures" / "chat_keeper" / "fake_adapter.py"
#: An adapter that writes each stdin line back on its stderr, so a stderr line comes
#: only after the test asked for it.
STDERR_ADAPTER = (
    "import sys\n"
    "for line in sys.stdin:\n"
    "    sys.stderr.write(line)\n"
    "    sys.stderr.flush()\n"
)
SECRET = b"r" * wire.SECRET_BYTES
OTHER_SECRET = b"o" * wire.SECRET_BYTES
INSTANCE = "refuse1"
SESSION_KEY = "dashboard:refusals"
#: The gateway's nonces come from a fixed seed, not the OS (D6).
NONCE_RNG = random.Random(0x726566)


class _Exited(BaseException):
    """The keeper's ``os._exit``, raised instead of taken."""


class _Gateway:
    """A gateway on a blocking socket, run in a thread: it sends and reads raw frames."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(FALLBACK_TIMEOUT_SECS)
        self.sock.connect(str(path))
        self.decoder = wire.FrameDecoder()
        self.frames: deque[tuple[int, bytes]] = deque()

    def recv(self) -> tuple[int, bytes] | None:
        """The next frame, or None once the keeper has closed the connection."""
        while not self.frames:
            data = self.sock.recv(65536)
            if not data:
                return None
            self.frames.extend(self.decoder.feed(data))
        return self.frames.popleft()

    def rest(self) -> list[tuple[int, bytes]]:
        """Every frame the keeper sends from here until it closes the connection."""
        out = []
        while (got := self.recv()) is not None:
            out.append(got)
        return out

    def hello(self) -> bytes:
        got = self.recv()
        assert got is not None and got[0] == wire.K_HELLO, got
        return bytes.fromhex(wire.parse_json(got[1])["nonce"])

    def auth_frame(
        self,
        keeper_nonce: bytes,
        *,
        secret: bytes = SECRET,
        nonce: bytes | None = None,
        wire_version: int = wire.KEEPER_WIRE_VERSION,
        kind: int = wire.K_AUTH,
        hold: bool = False,
    ) -> bytes:
        gateway_nonce = NONCE_RNG.randbytes(wire.NONCE_BYTES) if nonce is None else nonce
        body = {
            "wire": wire_version,
            "nonce": gateway_nonce.hex(),
            "proof": wire.proof(secret, wire.ROLE_GATEWAY, INSTANCE, keeper_nonce, gateway_nonce),
            "hold": hold,
        }
        return wire.json_frame(kind, body)

    def attach(self, *, hold: bool = False) -> None:
        self.sock.sendall(self.auth_frame(self.hello(), hold=hold))
        got = self.recv()
        assert got is not None and got[0] == wire.K_WELCOME, got
        if not hold:
            assert self.recv() == (wire.K_REPLAYED, b""), "an ordinary attach is replayed to"

    def send(self, body: dict[str, Any]) -> None:
        line = json.dumps({"jsonrpc": "2.0", **body}).encode("utf-8") + b"\n"
        self.sock.sendall(wire.frame(wire.K_STDIN, line))

    def close(self) -> None:
        self.sock.close()


class _Kept:
    """A keeper under test and what its ends recorded."""

    def __init__(self, keeper: Keeper) -> None:
        self.keeper = keeper
        self.exits: list[int] = []
        self.files_at_exit: set[str] | None = None
        self.signals: list[int] = []
        self.tasks: list[asyncio.Task[Any]] = []

    async def gateway(self, run: Callable[[_Gateway], Any], what: str) -> Any:
        """Run *run* on a fresh gateway connection in a thread; its socket is closed after."""

        def body() -> Any:
            gateway = _Gateway(self.keeper.sock_path)
            try:
                return run(gateway)
            finally:
                gateway.close()

        return await await_until(asyncio.ensure_future(asyncio.to_thread(body)), what=what)


Start = Callable[..., Awaitable[_Kept]]


@pytest_asyncio.fixture
async def start_keeper(short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch):
    started: list[_Kept] = []

    async def start(*, argv: list[str] | None = None, adopt_secs: float = 300.0) -> _Kept:
        argv = argv if argv is not None else [sys.executable, str(FAKE_ADAPTER)]
        keeper = Keeper(KeeperArgs(INSTANCE, short_sock_dir, adopt_secs, argv), SECRET, SESSION_KEY)
        kept = _Kept(keeper)

        def _exit(code: int) -> NoReturn:
            # What the process's end does to the rest of it: what its files were then
            # is recorded, its other coroutines stop, and its sockets close. A stopped
            # coroutine's ``finally`` may reach here again; a real process is gone by
            # then, so only the first end is recorded.
            if kept.exits:
                raise _Exited(code)
            kept.exits.append(code)
            kept.files_at_exit = _files(short_sock_dir)
            current = asyncio.current_task()
            for task in list(keeper._tasks):
                if task is not current:
                    task.cancel()
            if keeper.attach is not None:
                keeper.attach.writer.transport.close()
            if keeper._server is not None:
                keeper._server.close()
            raise _Exited(code)

        def _own_group(sig: int) -> None:
            # The keeper leads its group in production; here that group is the test's,
            # so the signal goes to the adapter, the one member the keeper started.
            if kept.exits:
                return
            kept.signals.append(sig)
            adapter = keeper.adapter
            if adapter is not None and adapter.returncode is None:
                adapter.send_signal(sig)

        spawn = keeper._spawn

        def _tracked(coro: Any) -> asyncio.Task[Any]:
            task = spawn(coro)
            kept.tasks.append(task)
            return task

        monkeypatch.setattr(keeper_mod.os, "_exit", _exit)
        monkeypatch.setattr(keeper_mod, "_SIGNAL_OWN_GROUP", _own_group)
        monkeypatch.setattr(keeper, "_spawn", _tracked)
        await keeper.start()
        started.append(kept)
        return kept

    try:
        yield start
    finally:
        loop = asyncio.get_running_loop()
        for kept in started:
            keeper = kept.keeper
            keeper._cancel_orphan_timer()
            for task in list(keeper._tasks):
                task.cancel()
            if keeper._server is not None:
                keeper._server.close()
            adapter = keeper.adapter
            if adapter is not None and adapter.returncode is None:
                adapter.kill()
                await adapter.wait()
            for task in kept.tasks:
                # An end the keeper reached inside a task: read, so none goes unretrieved.
                if task.done() and not task.cancelled():
                    task.exception()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.remove_signal_handler(sig)


def _files(directory: Path) -> set[str]:
    return {name for name in os.listdir(directory) if name.startswith(INSTANCE)}


def _plant_records(directory: Path) -> None:
    """The record, key and log a launch writes beside the socket (``chat_keeper.records``)."""
    for suffix in (".json", ".key", ".log"):
        (directory / f"{INSTANCE}{suffix}").write_text("", encoding="utf-8")


# -- the handshake's refusals ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("auth", "reason"),
    [
        ({"wire_version": wire.KEEPER_WIRE_VERSION + 1}, "wire"),
        ({"kind": wire.K_STDIN}, "wire"),
        ({"secret": OTHER_SECRET}, "auth"),
        ({"nonce": b"n" * (wire.NONCE_BYTES // 2)}, "auth"),
    ],
    ids=["another-wire", "not-an-auth-frame", "wrong-secret", "short-nonce"],
)
async def test_a_failed_handshake_is_refused_and_takes_no_attachment(
    start_keeper: Start, auth: dict[str, Any], reason: str
) -> None:
    kept = await start_keeper()

    def refused(gateway: _Gateway) -> list[tuple[int, bytes]]:
        gateway.sock.sendall(gateway.auth_frame(gateway.hello(), **auth))
        return gateway.rest()

    frames = await kept.gateway(refused, "the refused gateway")
    assert [(kind, wire.parse_json(payload)) for kind, payload in frames] == [
        (wire.K_REFUSED, {"reason": reason})
    ]
    assert kept.keeper.attach is None and kept.keeper.generation == 0
    assert kept.keeper._orphan_task is not None, "the first-attach timer still runs"


def _close_before_auth(gateway: _Gateway, keeper_nonce: bytes) -> None:
    gateway.sock.shutdown(socket.SHUT_WR)


def _nonce_not_hex(gateway: _Gateway, keeper_nonce: bytes) -> None:
    body = {"wire": wire.KEEPER_WIRE_VERSION, "nonce": "not-hex", "proof": ""}
    gateway.sock.sendall(wire.json_frame(wire.K_AUTH, body))


def _auth_not_json(gateway: _Gateway, keeper_nonce: bytes) -> None:
    gateway.sock.sendall(wire.frame(wire.K_AUTH, b"{"))


def _a_frame_after_auth(gateway: _Gateway, keeper_nonce: bytes) -> None:
    line = wire.frame(wire.K_STDIN, b'{"jsonrpc":"2.0","id":1,"method":"echo"}\n')
    gateway.sock.sendall(gateway.auth_frame(keeper_nonce) + line)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cut",
    [_close_before_auth, _nonce_not_hex, _auth_not_json, _a_frame_after_auth],
    ids=["closed-before-auth", "nonce-not-hex", "auth-not-json", "a-frame-after-auth"],
)
async def test_a_handshake_cut_short_is_closed_with_no_answer(
    start_keeper: Start, cut: Callable[[_Gateway, bytes], None]
) -> None:
    kept = await start_keeper()

    def cut_short(gateway: _Gateway) -> list[tuple[int, bytes]]:
        cut(gateway, gateway.hello())
        return gateway.rest()

    assert await kept.gateway(cut_short, "the cut-short gateway") == []
    assert kept.keeper.attach is None and kept.keeper.generation == 0
    assert kept.keeper.adapter is not None and kept.keeper.adapter.returncode is None


@pytest.mark.asyncio
async def test_a_peer_the_keeper_cannot_verify_is_closed_before_the_hello(
    start_keeper: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = await start_keeper()
    unverifiable = socketsec.PeerCredResult.UNVERIFIABLE
    monkeypatch.setattr(socketsec, "check_peer_is_self", lambda _sock: unverifiable)

    assert await kept.gateway(lambda gateway: gateway.rest(), "the unverified peer") == []
    assert kept.keeper.attach is None and kept.keeper.generation == 0


# -- an attachment that breaks the wire ------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [wire.frame(99, b"x"), struct.pack(">IB", 0, wire.K_STDIN)],
    ids=["unknown-kind", "length-out-of-bounds"],
)
async def test_an_attachment_that_breaks_the_wire_is_dropped_and_the_adapter_runs_on(
    start_keeper: Start, bad: bytes
) -> None:
    kept = await start_keeper()

    def breaks(gateway: _Gateway) -> list[tuple[int, bytes]]:
        gateway.attach()
        gateway.sock.sendall(bad)
        return gateway.rest()

    assert await kept.gateway(breaks, "the gateway that breaks the wire") == []
    await async_wait_until(lambda: kept.keeper.attach is None)
    assert kept.keeper.detached_at is not None and kept.keeper._orphan_task is not None
    assert kept.keeper.adapter is not None and kept.keeper.adapter.returncode is None
    assert not kept.exits


# -- what the next attach is owed ------------------------------------------------------


def _stdout_until_replayed(gateway: _Gateway) -> list[dict[str, Any]]:
    """The adapter lines a fresh attach is replayed, in the order they came."""
    gateway.sock.sendall(gateway.auth_frame(gateway.hello()))
    got = gateway.recv()
    assert got is not None and got[0] == wire.K_WELCOME, got
    lines = []
    while (got := gateway.recv()) is not None and got[0] != wire.K_REPLAYED:
        assert got[0] == wire.K_STDOUT, got
        lines.append(json.loads(wire.split_seq(got[1])[1]))
    assert got is not None, "the replay ended with its marker"
    return lines


@pytest.mark.asyncio
@pytest.mark.parametrize("acked", [2, 1], ids=["both-acked", "only-the-tool-call-acked"])
async def test_a_redelivered_permission_request_comes_after_its_tool_call(
    start_keeper: Start, acked: int
) -> None:
    kept = await start_keeper()

    def asks_then_detaches(gateway: _Gateway) -> None:
        gateway.attach()
        gateway.send({"id": 1, "method": "session/prompt", "params": {"ask": True, "tool": True}})
        seqs = []
        while len(seqs) < 2:
            got = gateway.recv()
            assert got is not None and got[0] == wire.K_STDOUT, got
            seqs.append(wire.split_seq(got[1])[0])
        assert seqs == [1, 2], "the tool call, then the permission request"
        gateway.sock.sendall(wire.seq_frame(wire.K_DETACH, acked))
        assert gateway.rest() == []

    await kept.gateway(asks_then_detaches, "the gateway that detaches mid-approval")
    await async_wait_until(lambda: kept.keeper.attach is None)
    assert kept.keeper.last_ack == acked
    lines = await kept.gateway(_stdout_until_replayed, "the adopting gateway")
    kinds = [(line.get("method"), line.get("id")) for line in lines]
    assert kinds == [("session/update", None), ("session/request_permission", 900)], kinds
    assert lines[0]["params"]["update"]["toolCallId"] == "T1"


# -- how a keeper ends -----------------------------------------------------------------


def _exit_of(frames: list[tuple[int, bytes]]) -> int:
    (body,) = [wire.parse_json(payload) for kind, payload in frames if kind == wire.K_EXIT]
    return int(body["returncode"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ends", "code"),
    [
        (lambda g: g.send({"id": 1, "method": "exit", "params": {"code": 3}}), 3),
        (lambda g: g.sock.sendall(wire.frame(wire.K_STDIN_EOF)), 0),
    ],
    ids=["adapter-exits", "stdin-closed"],
)
async def test_an_adapter_that_exits_while_attached_hands_its_status_on_and_ends_the_keeper(
    start_keeper: Start, short_sock_dir: Path, ends: Callable[[_Gateway], None], code: int
) -> None:
    kept = await start_keeper()
    _plant_records(short_sock_dir)
    assert len(_files(short_sock_dir)) == 4

    def attached(gateway: _Gateway) -> list[tuple[int, bytes]]:
        gateway.attach()
        ends(gateway)
        return gateway.rest()

    frames = await kept.gateway(attached, "the attached gateway")
    assert _exit_of(frames) == code
    await async_wait_until(lambda: kept.exits, describe=lambda: kept.keeper.returncode)
    assert kept.exits == [0]
    assert kept.keeper.exit_delivered
    assert kept.files_at_exit == set(), "the keeper removed its socket and records first"
    assert kept.signals == [signal.SIGKILL], "the keeper ended its group last"


@pytest.mark.asyncio
async def test_a_terminate_from_the_gateway_ends_the_adapter_and_reports_its_exit(
    start_keeper: Start, short_sock_dir: Path
) -> None:
    kept = await start_keeper()

    def terminates(gateway: _Gateway) -> list[tuple[int, bytes]]:
        gateway.attach()
        gateway.sock.sendall(wire.frame(wire.K_TERMINATE))
        return gateway.rest()

    frames = await kept.gateway(terminates, "the terminating gateway")
    assert _exit_of(frames) == -signal.SIGTERM
    await async_wait_until(lambda: kept.exits)
    assert kept.exits == [0]
    assert kept.signals == [signal.SIGTERM, signal.SIGKILL]
    assert kept.keeper.terminating and kept.files_at_exit == set()


@pytest.mark.asyncio
async def test_a_held_attach_gets_the_adapters_exit_only_after_it_resumes(
    start_keeper: Start,
) -> None:
    kept = await start_keeper()
    keeper = kept.keeper
    gateway_box: list[_Gateway] = []

    def held() -> None:
        gateway = _Gateway(keeper.sock_path)
        gateway_box.append(gateway)
        gateway.attach(hold=True)
        gateway.send({"id": 1, "method": "exit", "params": {"code": 4}})

    await await_until(asyncio.ensure_future(asyncio.to_thread(held)), what="the held attach")
    gateway = gateway_box[0]
    try:
        await async_wait_until(lambda: keeper.returncode == 4 and keeper.stdout_done.is_set())
        assert not keeper.exit_delivered and not kept.exits, "a held attach is owed no exit"

        def resumes() -> list[tuple[int, bytes]]:
            gateway.sock.sendall(wire.frame(wire.K_RESUME))
            return gateway.rest()

        frames = await await_until(
            asyncio.ensure_future(asyncio.to_thread(resumes)), what="the resume"
        )
    finally:
        gateway.close()
    kinds = [kind for kind, _ in frames]
    assert kinds.index(wire.K_REPLAYED) < kinds.index(wire.K_EXIT), kinds
    assert _exit_of(frames) == 4
    await async_wait_until(lambda: kept.exits)


@pytest.mark.asyncio
async def test_an_exit_while_no_gateway_is_attached_reaches_the_next_one_and_ends_the_keeper(
    start_keeper: Start,
) -> None:
    kept = await start_keeper()
    keeper = kept.keeper

    def exits_held_then_goes(gateway: _Gateway) -> None:
        gateway.attach(hold=True)
        gateway.send({"id": 1, "method": "exit", "params": {"code": 5}})

    # The gateway goes without a resume, so the exit is still owed when it is gone.
    await kept.gateway(exits_held_then_goes, "the held gateway")
    await async_wait_until(
        lambda: keeper.attach is None and keeper.returncode == 5 and keeper.stdout_done.is_set()
    )
    assert not keeper.exit_delivered and not kept.exits

    def next_attach(gateway: _Gateway) -> list[tuple[int, bytes]]:
        gateway.sock.sendall(gateway.auth_frame(gateway.hello()))
        return gateway.rest()

    frames = await kept.gateway(next_attach, "the next gateway")
    kinds = [kind for kind, _ in frames]
    assert kinds == [wire.K_WELCOME, wire.K_REPLAYED, wire.K_EXIT], kinds
    welcome = wire.parse_json(frames[0][1])
    assert welcome["state"]["returncode"] == 5 and "detached_secs" in welcome["state"]
    assert _exit_of(frames) == 5
    assert kept.exits == [0]


@pytest.mark.asyncio
async def test_a_keeper_no_gateway_attaches_to_ends_its_adapter_and_its_files(
    start_keeper: Start, short_sock_dir: Path
) -> None:
    # The first-attach window is the smaller of FIRST_ATTACH_SECS and adopt-secs.
    kept = await start_keeper(adopt_secs=0.01)
    await async_wait_until(lambda: kept.exits, describe=lambda: kept.signals)
    assert kept.exits == [0]
    assert kept.signals == [signal.SIGTERM, signal.SIGKILL]
    assert kept.keeper.adapter is not None
    assert kept.keeper.adapter.returncode == -signal.SIGTERM
    assert kept.files_at_exit == set()


@pytest.mark.asyncio
async def test_the_adapters_stderr_reaches_the_attached_gateway(start_keeper: Start) -> None:
    kept = await start_keeper(argv=[sys.executable, "-c", STDERR_ADAPTER])

    def reads_stderr(gateway: _Gateway) -> tuple[int, bytes] | None:
        gateway.attach()
        gateway.sock.sendall(wire.frame(wire.K_STDIN, b"a warning\n"))
        return gateway.recv()

    assert await kept.gateway(reads_stderr, "the stderr reader") == (wire.K_STDERR, b"a warning\n")


# -- the bootstrap and the command line ------------------------------------------------


def _bootstrap_from(data: bytes) -> dict[str, Any]:
    read, write = os.pipe()
    try:
        os.write(write, data)
        os.close(write)
        write = -1
        return keeper_mod._read_bootstrap(read)
    finally:
        os.close(read)
        if write >= 0:
            os.close(write)


def test_the_bootstrap_is_its_first_line_and_one_that_is_not_an_object_is_refused() -> None:
    assert _bootstrap_from(b'{"a": 1}\n{"b": 2}\n') == {"a": 1}
    assert _bootstrap_from(b'{"a": 1}') == {"a": 1}, "the launcher closed its stdin after it"
    for bad in (b"not json\n", b"[1, 2]\n", b""):
        with pytest.raises(SystemExit) as raised:
            _bootstrap_from(bad)
        assert raised.value.code == 2, bad


def _keeper_argv(directory: Path) -> list[str]:
    return [
        KEEPER_ARGV_MARKER,
        "--instance",
        INSTANCE,
        "--dir",
        str(directory),
        "--adopt-secs",
        "5",
    ]


@pytest.fixture
def no_fork(monkeypatch: pytest.MonkeyPatch):
    """``main`` up to its fork: a refusal must come first, so a fork here fails the test.

    ``main`` binds the teardown signal and sets the keeper's umask before it reads the
    bootstrap; both are put back.
    """

    def _fork() -> int:
        raise AssertionError("the keeper forked on a bootstrap it should have refused")

    monkeypatch.setattr(keeper_mod.os, "fork", _fork)
    monkeypatch.setattr(keeper_mod, "_SIGNAL_OWN_GROUP", None)
    umask = os.umask(0o022)
    os.umask(umask)
    try:
        yield
    finally:
        os.umask(umask)


_GOOD_SECRET = SECRET.hex()


@pytest.mark.parametrize(
    "boot",
    [
        {"session_key": SESSION_KEY, "argv": ["adapter"]},
        {"secret": "not-hex", "session_key": SESSION_KEY, "argv": ["adapter"]},
        {"secret": SECRET[:8].hex(), "session_key": SESSION_KEY, "argv": ["adapter"]},
        {"secret": _GOOD_SECRET, "session_key": 7, "argv": ["adapter"]},
        {"secret": _GOOD_SECRET, "session_key": SESSION_KEY, "argv": "adapter"},
        {"secret": _GOOD_SECRET, "session_key": SESSION_KEY, "argv": []},
        {"secret": _GOOD_SECRET, "session_key": SESSION_KEY, "argv": ["adapter", 3]},
    ],
    ids=[
        "no-secret",
        "secret-not-hex",
        "secret-too-short",
        "session-key-not-text",
        "argv-not-a-list",
        "argv-empty",
        "argv-not-all-text",
    ],
)
def test_a_bad_bootstrap_is_refused_before_the_keeper_forks(
    no_fork: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boot: dict[str, Any]
) -> None:
    monkeypatch.setattr(keeper_mod, "_read_bootstrap", lambda _fd: boot)
    with pytest.raises(SystemExit) as raised:
        keeper_mod.main(_keeper_argv(tmp_path))
    assert raised.value.code == 2
    assert keeper_mod._SIGNAL_OWN_GROUP is platform_compat.signal_own_process_group


@pytest.mark.parametrize(
    "tail",
    [["instance", INSTANCE], ["--instance"], ["--instance", INSTANCE, "--dir"]],
    ids=["a-bare-token", "an-option-with-no-value", "a-last-option-with-no-value"],
)
def test_a_malformed_command_line_is_refused_before_the_bootstrap_is_read(
    no_fork: None, monkeypatch: pytest.MonkeyPatch, tail: list[str]
) -> None:
    def _read(_fd: int) -> dict[str, Any]:
        raise AssertionError("the bootstrap was read for a command line that is refused")

    monkeypatch.setattr(keeper_mod, "_read_bootstrap", _read)
    with pytest.raises(SystemExit) as raised:
        keeper_mod.main([KEEPER_ARGV_MARKER, *tail])
    assert raised.value.code == 2


def test_a_teardown_before_main_bound_it_binds_the_group_signal_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keeper_mod, "_SIGNAL_OWN_GROUP", None)
    assert keeper_mod._signal_own_group() is platform_compat.signal_own_process_group
