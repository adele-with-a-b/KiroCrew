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
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from kiro_crew import model_registry as mr
from kiro_crew.acp.client import AcpClient, AcpTimeoutError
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
def _isolate_advertised_cache(monkeypatch):
    """Session init feeds the captured list into the process-wide model cache."""
    monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})


class _SlowRestoredAdapter:
    """claude-agent-acp restoring a session, answering config writes ``late_s`` late.

    Records each request's method, params and the bound its answer was waited for.
    """

    def __init__(self, late_s: float):
        self.late_s = late_s
        self.sent: list[tuple[str, dict]] = []
        self.bounds: dict[int, float | None] = {}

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
                    }
                ],
            }
            if sent_method == METHOD_SESSION_NEW:
                resp["sessionId"] = "sess-new"
            return resp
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
    async def test_the_first_message_start_and_its_retry_both_come_up(self, tmp_path):
        """The whole start a first message runs, its one fresh-process retry included."""
        adapter = _SlowRestoredAdapter(late_s=_LATE_S)
        client = _restored_claude_chat(tmp_path, adapter)
        client._spawn = AsyncMock()  # type: ignore[method-assign]
        client._snapshot_process_tree = AsyncMock()  # type: ignore[method-assign]
        client._cleanup_failed_live_spawn = AsyncMock()  # type: ignore[method-assign]

        await client.ensure_ready()

        # One start, no retry: the write was answered inside it.
        assert [m for m, _ in adapter.sent].count(METHOD_INITIALIZE) == 1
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
