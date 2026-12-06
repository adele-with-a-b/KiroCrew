"""A launch through a chat keeper that cannot use one, or whose keeper did not come up.

``KeeperSpawn.prepare`` says no before anything starts; ``KeeperSpawn.finish`` reads the
launcher's one ready line and raises ``KeeperStartError`` for every way it can be
missing or wrong, so the launch fails like any failed spawn. A keeper that did come up
but could not be attached is ended, group and files, before the error goes on. The
launcher here is a stand-in made of the stdlib's own stream readers; the one keeper that
comes up is a real child in its own group. Design: runtime-ownership.md, "Chats that
outlive the gateway: the chat keeper".
"""

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import chat_keeper
from kiro_crew.chat_keeper import records, spawn
from kiro_crew.chat_keeper.spawn import KeeperSpawn, KeeperStartError
from kiro_crew.chat_keeper.transport import KeeperAttachError
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.skipif(not chat_keeper.supported(), reason="the chat keeper is POSIX only")

SESSION_KEY = "dashboard:spawn-errors"
ADAPTER_ARGV = ["adapter", "--flag"]
#: Made up, in the one shape ``wire.session_token`` keeps (64 lowercase hex digits).
SESSION_TOKEN = "ab" * 32


class _Stdin:
    """The launcher's stdin: what the gateway wrote, and whether the pipe was gone."""

    def __init__(self, *, gone: bool) -> None:
        self.data = bytearray()
        self.closed = False
        self._gone = gone

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        if self._gone:
            raise BrokenPipeError("the launcher exited before it read its bootstrap")

    def close(self) -> None:
        self.closed = True


class _Launcher:
    """A launcher that writes *ready* (or nothing, when None) and exits (or never does)."""

    def __init__(
        self,
        ready: bytes | None,
        *,
        stderr: bytes | None = b"",
        exits: bool = True,
        stdin_gone: bool = False,
    ) -> None:
        self.stdin = _Stdin(gone=stdin_gone)
        self.stdout = asyncio.StreamReader()
        if ready is not None:
            self.stdout.feed_data(ready)
            self.stdout.feed_eof()
        self.stderr: asyncio.StreamReader | None = None
        if stderr is not None:
            self.stderr = asyncio.StreamReader()
            self.stderr.feed_data(stderr)
            self.stderr.feed_eof()
        self._exits = exits
        self._never = asyncio.Event()

    async def wait(self) -> int:
        if not self._exits:
            await self._never.wait()
        return 0

    def bootstrap(self) -> dict[str, Any]:
        return json.loads(bytes(self.stdin.data))


def _spawn(home: Path, session_token: str = "") -> KeeperSpawn:
    keeper_spawn = KeeperSpawn(
        session_key=SESSION_KEY,
        backend="claude",
        adopt_secs=60,
        stdout_limit=1024 * 1024,
        home=home,
        session_token=session_token,
    )
    keeper_spawn.wrap(list(ADAPTER_ARGV))
    return keeper_spawn


def _ready(**body: Any) -> bytes:
    return json.dumps(body).encode("utf-8") + b"\n"


def test_a_keepers_directory_that_cannot_be_made_refuses_the_keeper(tmp_path: Path) -> None:
    (tmp_path / chat_keeper.KEEPERS_DIR_NAME).write_text("not a directory", encoding="utf-8")
    assert _spawn(tmp_path).prepare() is False


def test_a_socket_path_too_long_for_af_unix_refuses_the_keeper(tmp_path: Path) -> None:
    deep = tmp_path / ("d" * 120)
    assert not records.socket_path_fits("a" * chat_keeper.INSTANCE_HEX_DIGITS, deep)
    assert _spawn(deep).prepare() is False


def test_a_short_home_is_prepared(short_sock_dir: Path) -> None:
    assert _spawn(short_sock_dir).prepare() is True
    assert records.keepers_dir(short_sock_dir).is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("launcher", "patch", "said"),
    [
        (lambda: _Launcher(None, stdin_gone=True), None, "did not report ready"),
        (lambda: _Launcher(None), "READY_TIMEOUT_SECS", "did not report ready"),
        (lambda: _Launcher(_ready(ready=True), exits=False), "LAUNCHER_EXIT_SECS", "did not exit"),
        (lambda: _Launcher(b"", stderr=None), None, "failed to start: no report"),
        (lambda: _Launcher(_ready(ready=False, error="OSError: no adapter")), None, "no adapter"),
        (
            lambda: _Launcher(b"Traceback\n", stderr=b"Traceback\nImportError: no keeper\n"),
            None,
            "ImportError: no keeper",
        ),
        (lambda: _Launcher(b"[1]\n", stderr=b""), None, "failed to start: no report"),
        (
            lambda: _Launcher(_ready(ready=True, keeper_pid=UNALLOCATABLE_PID, adapter_pid=1)),
            None,
            "start identity could not be read",
        ),
    ],
    ids=[
        "stdin-gone",
        "no-ready-line-in-time",
        "launcher-never-exits",
        "no-report",
        "keeper-reported-its-error",
        "not-json-stderr-tail",
        "not-an-object",
        "start-identity-unreadable",
    ],
)
async def test_a_keeper_that_did_not_come_up_fails_the_launch(
    short_sock_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    launcher: Any,
    patch: str | None,
    said: str,
) -> None:
    if patch is not None:
        # A zero bound has passed before the wait starts: the timeout path, with no clock.
        monkeypatch.setattr(spawn, patch, 0)
    keeper_spawn = _spawn(short_sock_dir)
    assert keeper_spawn.prepare()
    started = launcher()
    with pytest.raises(KeeperStartError) as raised:
        await keeper_spawn.finish(started)
    assert said in str(raised.value)
    assert started.stdin.data.endswith(b"\n")
    assert records.live_records(short_sock_dir) == [], "nothing is recorded for it"


@pytest.mark.asyncio
async def test_the_secret_and_the_adapter_argv_ride_the_bootstrap_not_the_command_line(
    short_sock_dir: Path,
) -> None:
    keeper_spawn = _spawn(short_sock_dir, session_token=SESSION_TOKEN)
    command_line = keeper_spawn.wrap(list(ADAPTER_ARGV))
    started = _Launcher(_ready(ready=False, error="stop here"))
    with pytest.raises(KeeperStartError):
        await keeper_spawn.finish(started)
    boot = started.bootstrap()
    assert boot == {
        "secret": keeper_spawn.secret.hex(),
        "session_key": SESSION_KEY,
        "session_token": SESSION_TOKEN,
        "argv": ADAPTER_ARGV,
    }
    assert started.stdin.closed
    assert keeper_spawn.secret.hex() not in " ".join(command_line)
    assert SESSION_TOKEN not in " ".join(command_line)
    assert "--flag" not in command_line


@pytest.fixture
def keeper_stand_in():
    """A real process leading its own group, standing in for a keeper that came up."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        assert child.stdin is not None
        child.stdin.close()
        child.wait()


@pytest.mark.asyncio
async def test_a_keeper_that_came_up_but_cannot_be_attached_is_ended_with_its_files(
    short_sock_dir: Path, keeper_stand_in: subprocess.Popen[bytes]
) -> None:
    keeper_spawn = _spawn(short_sock_dir)
    assert keeper_spawn.prepare()
    pid = keeper_stand_in.pid
    started = _Launcher(_ready(ready=True, keeper_pid=pid, adapter_pid=pid))
    # No keeper listens on the recorded socket, so the attach fails after the record is
    # written: the launch ends the keeper it started rather than leave it to its timer.
    with pytest.raises(KeeperAttachError):
        await keeper_spawn.finish(started)
    await async_wait_until(lambda: keeper_stand_in.poll() is not None)
    assert keeper_stand_in.returncode == -signal.SIGKILL
    leftovers = await await_until(
        asyncio.ensure_future(asyncio.to_thread(records.live_records, short_sock_dir)),
        what="the keepers directory",
    )
    assert leftovers == []
    names = {path.name for path in records.keepers_dir(short_sock_dir).iterdir()}
    assert not {n for n in names if n.startswith(keeper_spawn.instance)}, names
