"""A frame a gateway wrote before it went away reaches the adapter, whatever the keeper wrote.

The keeper here is the real ``Keeper`` in this test's loop over the stand-in adapter
(``fixtures/chat_keeper/fake_adapter.py``). The gateway is a plain blocking socket in a
worker thread, so it writes and closes on its own clock while the keeper is held at a
point the test chooses and then releases. The keeper's next write then meets a closed
socket, as it does when a gateway exits or crashes mid-turn. These gateways close hard
(no half-close), as a crash does.

The last tests hold the gateway's half: ``KeeperProcess.detach`` against a stand-in peer
that reads as a keeper of an earlier build reads (a plain ``StreamReaderProtocol``, whose
reader drops its input on a failed write). Design: runtime-ownership.md, "Replay and
ordering".
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import signal
import socket
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from kiro_crew import chat_keeper
from kiro_crew.chat_keeper import keeper as keeper_mod
from kiro_crew.chat_keeper import records, wire
from kiro_crew.chat_keeper.keeper import Keeper, KeeperArgs
from kiro_crew.chat_keeper.transport import (
    DETACHED_RETURNCODE,
    AttachState,
    KeeperProcess,
    _KeeperProtocol,
    _StdinTransport,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

pytestmark = [
    pytest.mark.skipif(not chat_keeper.supported(), reason="the chat keeper is POSIX only"),
    pytest.mark.xdist_group(name="chat_keeper_process"),
]

FAKE_ADAPTER = Path(__file__).parent / "fixtures" / "chat_keeper" / "fake_adapter.py"
SECRET = b"k" * wire.SECRET_BYTES
INSTANCE = "kept1"
#: The gateway's nonces come from a fixed seed, not the OS (D6); each attach still
#: draws its own.
NONCE_RNG = random.Random(0x6B6565)


class _Exited(BaseException):
    pass


class _Gateway:
    """A gateway on a blocking socket: the handshake, stdin lines, a detach, a close."""

    def __init__(self, path: Path) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(FALLBACK_TIMEOUT_SECS)
        self.sock.connect(str(path))
        self.decoder = wire.FrameDecoder()
        self.frames: deque[tuple[int, bytes]] = deque()

    def recv(self) -> tuple[int, bytes]:
        while not self.frames:
            data = self.sock.recv(65536)
            assert data, "the keeper closed the connection"
            self.frames.extend(self.decoder.feed(data))
        return self.frames.popleft()

    def attach(self, *, hold: bool = False) -> None:
        kind, payload = self.recv()
        assert kind == wire.K_HELLO
        keeper_nonce = bytes.fromhex(wire.parse_json(payload)["nonce"])
        gateway_nonce = NONCE_RNG.randbytes(wire.NONCE_BYTES)
        proof = wire.proof(SECRET, wire.ROLE_GATEWAY, INSTANCE, keeper_nonce, gateway_nonce)
        auth = {
            "wire": wire.KEEPER_WIRE_VERSION,
            "nonce": gateway_nonce.hex(),
            "proof": proof,
            "hold": hold,
        }
        self.sock.sendall(wire.json_frame(wire.K_AUTH, auth))
        kind, _ = self.recv()
        assert kind == wire.K_WELCOME

    def send(self, body: dict[str, Any]) -> None:
        line = json.dumps({"jsonrpc": "2.0", **body}).encode("utf-8") + b"\n"
        self.sock.sendall(wire.frame(wire.K_STDIN, line))

    def detach(self, ack: int) -> None:
        self.sock.sendall(wire.seq_frame(wire.K_DETACH, ack))

    def close(self) -> None:
        self.sock.close()


@pytest_asyncio.fixture
async def kept(short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch):
    def _exit(code: int) -> None:
        raise _Exited(code)

    monkeypatch.setattr(keeper_mod.os, "_exit", _exit)
    keeper = Keeper(
        KeeperArgs(INSTANCE, short_sock_dir, 300.0, [sys.executable, str(FAKE_ADAPTER)]),
        SECRET,
        "dashboard:kept",
    )
    await keeper.start()
    try:
        yield keeper
    finally:
        keeper._cancel_orphan_timer()
        for task in list(keeper._tasks):
            task.cancel()
        if keeper._server is not None:
            keeper._server.close()
        adapter = keeper.adapter
        if adapter is not None and adapter.returncode is None:
            adapter.kill()
            await adapter.wait()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.remove_signal_handler(sig)


def _answered(keeper: Keeper, req_id: int) -> bool:
    return any(json.loads(entry.line).get("id") == req_id for entry in keeper.journal)


def _journal(keeper: Keeper) -> list[bytes]:
    return [entry.line for entry in keeper.journal]


async def _in_thread(fn: Any, what: str) -> Any:
    return await await_until(asyncio.ensure_future(asyncio.to_thread(fn)), what=what)


async def _a_first_line(keeper: Keeper) -> None:
    """An ordinary attachment leaves line 1 unacked: a later ack of 1 moves ``last_ack``."""

    def run() -> _Gateway:
        gateway = _Gateway(keeper.sock_path)
        gateway.attach()
        gateway.send({"id": 1, "method": "echo", "params": {"n": 1}})
        return gateway

    gateway = await _in_thread(run, "the first gateway")
    await async_wait_until(lambda: keeper.seq >= 1, describe=lambda: _journal(keeper))
    gateway.detach(0)
    gateway.close()
    await async_wait_until(lambda: keeper.attach is None)
    assert keeper.last_ack == 0


def _stall_the_welcome_step(keeper: Keeper, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Hold the keeper between its welcome and its replayed frame until the test says go.

    The two are one synchronous step (``Keeper._handle``); the stall stands in for the
    keeper being descheduled there while the gateway writes and closes.
    """
    gone = threading.Event()
    flush = keeper._flush_backlog

    def stalled(att: Any) -> None:
        assert gone.wait(FALLBACK_TIMEOUT_SECS), "the gateway never closed"
        flush(att)

    monkeypatch.setattr(keeper, "_flush_backlog", stalled)
    return gone


@pytest.mark.asyncio
async def test_a_line_and_its_detach_survive_the_keepers_write_to_the_closed_socket(
    kept: Keeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _a_first_line(kept)
    gone = _stall_the_welcome_step(kept, monkeypatch)

    def gateway_exits() -> None:
        gateway = _Gateway(kept.sock_path)
        gateway.attach()
        gateway.send({"id": 5, "method": "echo", "params": {"n": 5}})
        gateway.detach(1)
        gateway.close()
        gone.set()

    await _in_thread(gateway_exits, "the exiting gateway")
    await async_wait_until(lambda: _answered(kept, 5), describe=lambda: _journal(kept))
    assert kept.last_ack == 1, "the detach's ack was handed on too"
    await async_wait_until(lambda: kept.attach is None)


@pytest.mark.asyncio
async def test_a_crashed_gateways_line_is_handed_on_and_its_attachment_ends(
    kept: Keeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _a_first_line(kept)
    gone = _stall_the_welcome_step(kept, monkeypatch)

    def gateway_crashes() -> None:
        gateway = _Gateway(kept.sock_path)
        gateway.attach()
        gateway.send({"id": 8, "method": "echo", "params": {"n": 8}})
        gateway.close()  # no detach: the process died
        gone.set()

    await _in_thread(gateway_crashes, "the crashing gateway")
    await async_wait_until(lambda: _answered(kept, 8), describe=lambda: _journal(kept))
    # The write-dead attachment ends: its input is read to the end, then EOF.
    await async_wait_until(lambda: kept.attach is None)
    assert kept.detached_at is not None and kept._orphan_task is not None
    assert kept.last_ack == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [False, True], ids=["first-attach", "held-adopt"])
async def test_a_line_sent_while_the_keeper_waits_on_the_adapters_stdin_is_handed_on(
    kept: Keeper, short_sock_dir: Path, monkeypatch: pytest.MonkeyPatch, hold: bool
) -> None:
    """Both attach shapes: a held one (a restart's adopt) sends no ``replayed`` on attach,
    so there the keeper's write after the close is the adapter's answer it owns."""
    await _a_first_line(kept)
    gate = short_sock_dir / "gate"
    os.mkfifo(gate)
    assert kept.adapter is not None and kept.adapter.stdin is not None
    stdin = kept.adapter.stdin
    drain = stdin.drain
    waiting = threading.Event()
    release = asyncio.Event()

    async def held_drain() -> None:
        waiting.set()
        await release.wait()
        await drain()

    monkeypatch.setattr(stdin, "drain", held_drain)

    def gateway_exits() -> None:
        gateway = _Gateway(kept.sock_path)
        gateway.attach(hold=hold)
        gateway.send({"id": 6, "method": "echo", "params": {"gate": str(gate)}})
        assert waiting.wait(FALLBACK_TIMEOUT_SECS), "the keeper never waited on the adapter"
        gateway.send({"id": 7, "method": "echo", "params": {"n": 7}})
        gateway.detach(1)
        gateway.close()

    await _in_thread(gateway_exits, "the exiting gateway")
    att = kept.attach
    assert att is not None
    # The answer to 6 is the keeper's next write to the closed socket.
    await _in_thread(lambda: gate.write_text("go", encoding="utf-8"), "the fake opening the gate")
    await async_wait_until(lambda: att.writer.is_closing(), describe=lambda: _journal(kept))
    release.set()
    await async_wait_until(lambda: _answered(kept, 7), describe=lambda: _journal(kept))
    assert kept.last_ack == 1
    await async_wait_until(lambda: kept.attach is None)


@pytest.mark.asyncio
async def test_a_new_attach_hands_on_what_the_one_it_replaces_wrote_first(
    kept: Keeper, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _a_first_line(kept)
    assert kept.adapter is not None and kept.adapter.stdin is not None
    stdin = kept.adapter.stdin
    drain = stdin.drain
    waiting = threading.Event()
    release = asyncio.Event()

    async def held_drain() -> None:
        if not waiting.is_set():
            waiting.set()
            await release.wait()
        await drain()

    monkeypatch.setattr(stdin, "drain", held_drain)

    def old_gateway() -> _Gateway:
        gateway = _Gateway(kept.sock_path)
        gateway.attach()
        gateway.send({"id": 10, "method": "echo", "params": {"n": 10}})
        assert waiting.wait(FALLBACK_TIMEOUT_SECS), "the keeper never waited on the adapter"
        gateway.send({"id": 11, "method": "echo", "params": {"n": 11}})
        return gateway

    old = await _in_thread(old_gateway, "the old gateway")
    old_att = kept.attach
    assert old_att is not None

    def new_gateway() -> _Gateway:
        gateway = _Gateway(kept.sock_path)
        gateway.attach()
        return gateway

    new = asyncio.ensure_future(asyncio.to_thread(new_gateway))
    await async_wait_until(lambda: old_att.writer.is_closing())
    release.set()
    taken_over = await await_until(new, what="the new gateway's welcome")
    await async_wait_until(lambda: _answered(kept, 11), describe=lambda: _journal(kept))
    assert kept.attach is not None and kept.attach is not old_att
    old.close()
    taken_over.close()
    await async_wait_until(lambda: kept.attach is None)


@pytest.mark.asyncio
async def test_an_ordinary_attach_carries_lines_both_ways_and_a_clean_detach_acks(
    kept: Keeper,
) -> None:
    def gateway() -> int:
        gateway = _Gateway(kept.sock_path)
        gateway.attach()
        assert gateway.recv()[0] == wire.K_REPLAYED
        gateway.send({"id": 9, "method": "echo", "params": {"n": 9}})
        kind, payload = gateway.recv()
        assert kind == wire.K_STDOUT
        seq, line = wire.split_seq(payload)
        assert json.loads(line) == {"jsonrpc": "2.0", "id": 9, "result": {"n": 9}}
        gateway.detach(seq)
        assert gateway.sock.recv(1) == b"", "the keeper closes after a detach"
        gateway.close()
        return seq

    seq = await _in_thread(gateway, "the gateway")
    await async_wait_until(lambda: kept.attach is None)
    assert kept.last_ack == seq == 1
    assert not kept.journal


# -- the gateway's half: detach half-closes ------------------------------------------


class _EarlierKeeperPeer(asyncio.StreamReaderProtocol):
    """A keeper's socket read as an earlier build reads it; *shut* is set at the EOF."""

    def __init__(self, reader: asyncio.StreamReader, connected: Any, shut: asyncio.Event):
        super().__init__(reader, connected)
        self._shut = shut

    def eof_received(self) -> bool:
        self._shut.set()
        return bool(super().eof_received())


async def _gateway_over(sock: socket.socket) -> KeeperProcess:
    """A gateway's ``KeeperProcess`` over *sock*, built as ``transport.attach`` builds it."""
    loop = asyncio.get_running_loop()
    record = records.KeeperRecord(
        "peer", "dashboard:peer", "claude", os.getpid(), "", 0, "", 1, 0.0
    )
    state = AttachState("dashboard:peer", os.getpid(), 0, None, 0, 0, 0, False, 0)
    process = KeeperProcess(record, state, loop, held=False, stdout_limit=1 << 20)
    protocol = _KeeperProtocol(process, [], b"")
    process._protocol = protocol
    await loop.create_unix_connection(lambda: protocol, sock=sock)
    process.stdin = asyncio.StreamWriter(_StdinTransport(process), protocol, None, loop)
    return process


@pytest.mark.asyncio
async def test_a_detach_lets_an_earlier_keeper_read_every_frame_before_the_socket_goes() -> None:
    loop = asyncio.get_running_loop()
    gateway_sock, keeper_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    shut = asyncio.Event()
    busy = asyncio.Event()
    release = asyncio.Event()
    heard: asyncio.Future[Any] = loop.create_future()
    writers: list[asyncio.StreamWriter] = []

    async def earlier_keeper(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Its _serve: frames in order; on the first line it waits on the adapter's stdin.
        writers.append(writer)
        decoder = wire.FrameDecoder()
        frames: list[tuple[int, bytes]] = []
        try:
            while data := await reader.read(65536):
                for frame in decoder.feed(data):
                    frames.append(frame)
                    if len(frames) == 1:
                        busy.set()
                        await release.wait()
            heard.set_result(frames)
        except ConnectionError as exc:
            heard.set_result(exc)
        finally:
            writer.close()

    await loop.connect_accepted_socket(
        lambda: _EarlierKeeperPeer(asyncio.StreamReader(), earlier_keeper, shut), keeper_sock
    )
    gateway = await _gateway_over(gateway_sock)
    gateway.stdin.write(b'{"jsonrpc": "2.0", "id": 5, "method": "echo"}\n')
    await await_until(asyncio.ensure_future(busy.wait()), what="the keeper busy on line 1")
    gateway.stdin.write(b'{"jsonrpc": "2.0", "id": 6, "method": "echo"}\n')
    detaching = asyncio.ensure_future(gateway.detach(2))
    await await_until(asyncio.ensure_future(shut.wait()), what="the gateway's last send")
    # The keeper's adapter writes a line after the gateway's last send, as mid-turn.
    writers[0].write(wire.seq_frame(wire.K_STDOUT, 3, b'{"jsonrpc": "2.0", "id": 9}\n'))
    release.set()
    result = await await_until(heard, what="the keeper's read")
    assert not isinstance(result, BaseException), f"the keeper lost the frames: {result!r}"
    assert [kind for kind, _ in result] == [wire.K_STDIN, wire.K_STDIN, wire.K_DETACH]
    assert wire.split_seq(result[2][1])[0] == 2
    await await_until(detaching, what="the detach")
    assert await gateway.stdout.read() == b"", "a frame after the detach is not streamed"
    assert await gateway.wait() == DETACHED_RETURNCODE


@pytest.mark.asyncio
async def test_a_detach_ends_when_the_keeper_closes_before_the_half_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway_sock, keeper_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    gateway = await _gateway_over(gateway_sock)
    transport = gateway._transport
    assert transport is not None
    write = transport.write

    def keeper_closes_on_the_detach(data: bytes) -> None:
        # A keeper that has read the detach closes at once, before the gateway's next step.
        write(data)
        keeper_sock.close()

    monkeypatch.setattr(transport, "write", keeper_closes_on_the_detach)
    await await_until(asyncio.ensure_future(gateway.detach(0)), what="the detach")
    assert await gateway.wait() == DETACHED_RETURNCODE


@pytest.mark.asyncio
async def test_a_detach_from_a_keeper_that_never_closes_ends_at_its_bound() -> None:
    gateway_sock, keeper_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        gateway = await _gateway_over(gateway_sock)
        # The peer neither reads nor closes: only the bound (DETACH_DRAIN_SECS) ends it.
        await await_until(asyncio.ensure_future(gateway.detach(0)), what="the bounded detach")
        assert await gateway.wait() == DETACHED_RETURNCODE
    finally:
        keeper_sock.close()
