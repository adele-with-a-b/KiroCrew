"""A start's config writes wait as long as the start's other steps.

A chat that lived before a gateway restart starts its harness again on its first
message and restores its conversation (``session/load``). The model write that
follows (``session/set_config_option``) was bound by a fixed 10 s while every
other step of the same start waits ``_INIT_TIMEOUT``. On a slow machine the
restored harness answered it later, so the start, and its one retry on a fresh
process, ended with ``ACP request 6 timed out after 10s`` and the person's message
never reached the model. A fresh chat has no conversation to restore and was
spared.

These drive the start through a fake adapter with no process and no clock: the
adapter answers the write ``late_s`` after it was sent, so a wait whose bound is
shorter times out at once, as the transport would, and a longer one is answered.

The longer wait also widens the window a Stop can land in. A Stop first sends
``cancel_session``; then the start's read hits the cancel grace, or the hard
Stop's shutdown ends the process under it, or the runner is cancelled inside the
wait. The adapter's ``during_write`` hook plays each of those inside the write.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import acp_tool_gate
from kiro_crew import model_registry as mr
from kiro_crew.acp.client import AcpClient, AcpError, AcpTimeoutError
from kiro_crew.acp.client_start import _STOPPED_START
from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    METHOD_INITIALIZE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_CONFIG_OPTION,
)

_ADVERTISED = ("default", "pinned-model", "other-model")
_PIN = "pinned-model"
# Later than a live write's 10 s bound, far inside the start's own bound.
_LATE_S = 12.0


@pytest.fixture(autouse=True)
def _isolate_advertised_cache(_floor_monkeypatch):
    """Session init feeds the captured list into the process-wide model cache."""
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})


class _SlowRestoredAdapter:
    """claude-agent-acp restoring a session, answering config writes ``late_s`` late.

    Records each request's method, params and the bound its answer was waited for.
    """

    def __init__(self, late_s: float, extra_options: tuple[dict, ...] = ()):
        self.late_s = late_s
        self.extra_options = list(extra_options)
        self.sent: list[tuple[str, dict]] = []
        self.bounds: dict[int, float | None] = {}
        #: Awaited once, inside the first config write's wait (a Stop landing there).
        self.during_write = None

    async def send_request(self, method: str, params: dict) -> int:
        self.sent.append((method, params))
        return len(self.sent)

    async def wait_for_response(self, req_id, timeout=None, *, method="", expected_mcp=None):
        self.bounds[req_id] = timeout
        sent_method = self.sent[req_id - 1][0]
        if sent_method == METHOD_INITIALIZE:
            return {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        if sent_method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            resp = {
                "modes": {"currentModeId": "default", "availableModes": []},
                "configOptions": [
                    {
                        "id": "model",
                        "name": "Model",
                        "category": "model",
                        "type": "select",
                        "currentValue": "default",
                        "options": [{"value": v, "name": v} for v in _ADVERTISED],
                    },
                    *self.extra_options,
                ],
            }
            if sent_method == METHOD_SESSION_NEW:
                resp["sessionId"] = "sess-new"
            return resp
        if sent_method == METHOD_SET_CONFIG_OPTION and self.during_write is not None:
            hook, self.during_write = self.during_write, None
            await hook()
        if sent_method == METHOD_SET_CONFIG_OPTION and timeout is not None:
            if self.late_s > timeout:
                # The transport's own words for an unanswered wait with no method.
                label = method or f"request {req_id}"
                raise AcpTimeoutError(message=f"ACP {label} timed out after {timeout:.0f}s")
        return {}

    def write_bounds(self) -> list[float | None]:
        return [
            self.bounds.get(i + 1)
            for i, (m, _) in enumerate(self.sent)
            if m == METHOD_SET_CONFIG_OPTION
        ]

    def model_pushes(self) -> list[str]:
        return [
            p["value"]
            for m, p in self.sent
            if m == METHOD_SET_CONFIG_OPTION and p.get("configId") == "model"
        ]


def _restored_claude_chat(tmp_path, adapter: _SlowRestoredAdapter) -> AcpClient:
    """A claude chat that lived before the restart: a pin and a session to restore."""
    client = AcpClient(work_dir=tmp_path, model=_PIN, acp_backend=ACP_BACKEND_CLAUDE)
    client._resume_session_id = "sess-before-restart"
    client._session_mcp_cache = []
    client._send_request = adapter.send_request  # type: ignore[method-assign]
    client._wait_for_response = adapter.wait_for_response  # type: ignore[method-assign]
    client._drain_notifications = AsyncMock()  # type: ignore[method-assign]
    return client


def _first_message_start(tmp_path, adapter: _SlowRestoredAdapter) -> AcpClient:
    """The whole ``ensure_ready`` a first message runs, on a stand-in live process."""
    client = _restored_claude_chat(tmp_path, adapter)

    async def _spawn() -> None:
        client._process = SimpleNamespace(returncode=None, stdin=None, stdout=None, stderr=None)

    client._spawn = _spawn  # type: ignore[method-assign]
    client._snapshot_process_tree = AsyncMock()  # type: ignore[method-assign]
    client._cleanup_failed_live_spawn = AsyncMock()  # type: ignore[method-assign]
    return client


def _initializes(adapter: _SlowRestoredAdapter) -> int:
    return [m for m, _ in adapter.sent].count(METHOD_INITIALIZE)


class TestARestoredChatsFirstStartWaitsForItsModelWrite:
    @pytest.mark.asyncio
    async def test_a_late_model_write_is_waited_for_and_the_pin_runs(self, tmp_path):
        adapter = _SlowRestoredAdapter(late_s=_LATE_S)
        client = _restored_claude_chat(tmp_path, adapter)

        await client._initialize_session()

        assert client._resumed is True
        assert client._session_id == "sess-before-restart"
        assert adapter.model_pushes() == [_PIN]
        # Confirmed, not assumed: the session runs the pin, and nothing was refused.
        assert client._model == _PIN
        assert client.model_pin_refused == ""
        assert adapter.write_bounds() == [_INIT_TIMEOUT]

    @pytest.mark.asyncio
    async def test_the_first_message_start_comes_up_without_a_retry(self, tmp_path):
        """The whole start a first message runs: the late write is answered inside it."""
        adapter = _SlowRestoredAdapter(late_s=_LATE_S)
        client = _first_message_start(tmp_path, adapter)

        await client.ensure_ready()

        # One start, no retry on a fresh process.
        assert _initializes(adapter) == 1
        assert client._model == _PIN

    @pytest.mark.asyncio
    async def test_a_write_after_the_start_keeps_its_short_bound(self, tmp_path):
        """A live write (the picker, an effort switch) is not waited for minutes."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _restored_claude_chat(tmp_path, adapter)
        await client._initialize_session()
        started_writes = len(adapter.write_bounds())

        await client.set_config_option("effort", "high")

        assert adapter.write_bounds()[started_writes:] == [10.0]

    @pytest.mark.asyncio
    async def test_a_write_the_harness_never_answers_still_ends_the_start(self, tmp_path):
        """The longer wait is the start's own bound, not an unbounded one."""
        adapter = _SlowRestoredAdapter(late_s=_INIT_TIMEOUT + 1.0)
        client = _restored_claude_chat(tmp_path, adapter)

        with pytest.raises(AcpTimeoutError):
            await client._initialize_session()

    @pytest.mark.asyncio
    async def test_a_live_write_after_a_start_that_raised_keeps_its_short_bound(self, tmp_path):
        """The start's bound ends with the start, also when the start raised."""
        adapter = _SlowRestoredAdapter(late_s=_INIT_TIMEOUT + 1.0)
        client = _restored_claude_chat(tmp_path, adapter)
        with pytest.raises(AcpTimeoutError):
            await client._initialize_session()
        started_writes = len(adapter.write_bounds())
        adapter.late_s = 0.0

        await client.set_config_option("effort", "high")

        assert adapter.write_bounds()[started_writes:] == [10.0]

    @pytest.mark.asyncio
    async def test_the_permission_write_of_a_start_waits_the_starts_bound(
        self, tmp_path, monkeypatch
    ):
        """Step 6 sits inside the start's bound like step 5's model write."""
        allow_all = {
            "id": "allow_all",
            "name": "Allow all",
            "type": "select",
            "currentValue": "off",
            "options": [{"value": "off", "name": "off"}, {"value": "on", "name": "on"}],
        }
        adapter = _SlowRestoredAdapter(late_s=_LATE_S, extra_options=(allow_all,))
        client = _restored_claude_chat(tmp_path, adapter)
        # Step 6 runs for a harness whose asking is a session config option. Its
        # write is played by the option write it sends; a real one (Copilot's
        # verified-release handshake, its read-back) needs a fake of that harness.
        monkeypatch.setattr(
            acp_tool_gate, "routing_for", lambda _backend: acp_tool_gate.Routing.SESSION_CONFIG
        )

        async def _routing_write() -> None:
            await client.set_config_option("allow_all", "off")

        client._apply_session_permission_routing = _routing_write  # type: ignore[method-assign]

        await client._initialize_session()

        permission_writes = [
            adapter.bounds[i + 1]
            for i, (m, p) in enumerate(adapter.sent)
            if m == METHOD_SET_CONFIG_OPTION and p.get("configId") == "allow_all"
        ]
        assert permission_writes == [_INIT_TIMEOUT]


class TestAStopDuringTheStartsWriteEndsTheStart:
    """A Stop pressed while a start waits on its write: no retry, no prompt, no half session.

    Every road a Stop takes first calls ``cancel_session``. The roads differ in
    what the start's read then sees, and each is played inside the write.
    """

    @pytest.mark.asyncio
    async def test_the_cancel_grace_road_ends_the_start_without_a_retry(self, tmp_path):
        """The read gives up after the cancel grace while the write is unanswered."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _first_message_start(tmp_path, adapter)

        async def _stop_then_grace_runs_out() -> None:
            await client.cancel_session()
            raise AcpError("Cancel grace window exceeded; agent unresponsive")

        adapter.during_write = _stop_then_grace_runs_out

        with pytest.raises(AcpError) as raised:
            await client.ensure_ready()

        assert str(raised.value) == _STOPPED_START
        assert raised.value.transient is False
        assert _initializes(adapter) == 1
        assert client._session_id is None and client._process is None

    @pytest.mark.asyncio
    async def test_the_hard_stop_road_ends_the_start_without_a_retry(self, tmp_path):
        """The hard Stop's shutdown resets the client under the start, then the read fails."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _first_message_start(tmp_path, adapter)

        async def _stop_then_hard_reset() -> None:
            await client.cancel_session()
            # What AcpClient.shutdown leaves once the soft-stop budget ran out.
            client._reset_state()
            raise AcpError("ACP process not running")

        adapter.during_write = _stop_then_hard_reset

        with pytest.raises(AcpError) as raised:
            await client.ensure_ready()

        assert str(raised.value) == _STOPPED_START
        assert _initializes(adapter) == 1
        assert client._session_id is None and client._process is None

    @pytest.mark.asyncio
    async def test_a_runner_cancelled_in_the_write_leaves_no_half_started_session(self, tmp_path):
        """A cancel inside steps 5-6 tears the start down as a cancel in step 4 does."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _first_message_start(tmp_path, adapter)

        async def _runner_cancelled() -> None:
            raise asyncio.CancelledError

        adapter.during_write = _runner_cancelled

        with pytest.raises(asyncio.CancelledError):
            await client.ensure_ready()

        assert client._session_id is None and client._process is None
        client._cleanup_failed_live_spawn.assert_awaited()  # type: ignore[attr-defined]
        # The next message starts again in full: no warm return into the session.
        await client.ensure_ready()
        assert _initializes(adapter) == 2

    @pytest.mark.asyncio
    async def test_a_cleanup_that_fails_after_the_cancel_still_drops_the_session(self, tmp_path):
        """The teardown's own failure is logged; the state is reset and the cancel goes on."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _first_message_start(tmp_path, adapter)
        client._cleanup_failed_live_spawn = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("the child would not die")
        )

        async def _runner_cancelled() -> None:
            raise asyncio.CancelledError

        adapter.during_write = _runner_cancelled

        with pytest.raises(asyncio.CancelledError):
            await client.ensure_ready()

        assert client._session_id is None and client._process is None
        await client.ensure_ready()
        assert _initializes(adapter) == 2

    @pytest.mark.asyncio
    async def test_a_start_stopped_while_its_write_is_answered_sends_no_prompt(self, tmp_path):
        """The write lands after the Stop; the stopped message still never goes out."""
        adapter = _SlowRestoredAdapter(late_s=0.0)
        client = _first_message_start(tmp_path, adapter)
        client._send_prompt = AsyncMock(return_value=99)  # type: ignore[method-assign]

        async def _stop() -> None:
            await client.cancel_session()

        adapter.during_write = _stop

        with pytest.raises(AcpError) as raised:
            async for _event in client.stream_events("the stopped message"):
                pass

        client._send_prompt.assert_not_awaited()
        assert str(raised.value) == _STOPPED_START
        assert _initializes(adapter) == 1
        assert client._turn_done.is_set()
