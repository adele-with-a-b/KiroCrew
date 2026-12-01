"""A running turn silent past the slow-model-gap bar, with no tool or ask open, says so.

The client's prompt loop owns the clock (``acp.model_wait``); the dashboard and the
session tools only read it. Every clock here is injected, so nothing waits.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import client as acp_client
from kiro_crew.acp import model_wait
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_transport import _AGENT_STARTED_REQUEST_ID
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.dashboard.slot_model_wait import (
    model_wait_field,
    model_wait_secs_of,
    watch_model_wait,
)
from kiro_crew.mcp_dashboard_session_runs import _run_session_read_message, _run_session_status
from kiro_crew.mcp_session_crew import run_crew_read
from kiro_crew.testing.clock import ManualClock
from kiro_crew.tracing.turn_anomalies import MODEL_GAP_SLOW_SECS

REQ = 7


class _Clock:
    """The suite's manual clock, read and moved as ``t`` (its monotonic reading)."""

    def __init__(self, t: float) -> None:
        self.manual = ManualClock(monotonic_start=t)

    @property
    def t(self) -> float:
        return self.manual.monotonic()

    @t.setter
    def t(self, value: float) -> None:
        self.manual.advance(value - self.manual.monotonic())

    def __call__(self) -> float:
        return self.t


def _bare(**over: Any) -> SimpleNamespace:
    fields = {
        "_model_wait_from": None,
        "_model_wait_shown": False,
        "_tool_dispatched": False,
        "_last_activity": 0.0,
        "on_model_wait_change": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _update() -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "s-1",
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "hello"},
                },
            },
        }
    )


def _permission() -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "id": 91,
            "method": "session/request_permission",
            "params": {
                "sessionId": "s-1",
                "toolCall": {"toolCallId": "call-1", "title": "Run a command"},
                "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
            },
        }
    )


def _complete(req_id: int) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}}
    )


class TestTheRule:
    def test_silent_past_the_bar_with_nothing_open_is_a_model_wait(self) -> None:
        client = _bare(_model_wait_from=100.0)
        assert model_wait.model_wait_secs(client, 100.0 + MODEL_GAP_SLOW_SECS + 5) == (
            MODEL_GAP_SLOW_SECS + 5
        )

    def test_the_bar_is_the_slow_model_gap_threshold(self) -> None:
        client = _bare(_model_wait_from=100.0)
        assert model_wait.model_wait_secs(client, 100.0 + MODEL_GAP_SLOW_SECS) is None
        assert model_wait.model_wait_secs(client, 100.0 + MODEL_GAP_SLOW_SECS + 0.5) is not None

    def test_an_open_tool_call_is_the_tools_wait(self) -> None:
        client = _bare(_model_wait_from=100.0, _tool_dispatched=True)
        assert model_wait.model_wait_secs(client, 1000.0) is None

    def test_no_silence_clock_means_no_running_read(self) -> None:
        # The loop clears the clock while it handles a frame, an ask parked at its
        # yield included, and when the turn ends.
        assert model_wait.model_wait_secs(_bare(), 1000.0) is None

    def test_activity_after_the_silence_began_restarts_it(self) -> None:
        client = _bare(_model_wait_from=100.0, _last_activity=150.0)
        assert model_wait.model_wait_secs(client, 200.0) is None
        assert model_wait.model_wait_secs(client, 215.0) == 65.0

    def test_the_watcher_is_told_once_on_the_way_in_and_once_on_the_way_out(self) -> None:
        told: list[bool] = []
        client = _bare(_model_wait_from=0.0)
        client.on_model_wait_change = lambda: told.append(client._model_wait_shown)
        model_wait.note_read(client, 30.0)
        model_wait.note_read(client, 61.0)
        model_wait.note_read(client, 90.0)
        model_wait.note_frame(client)
        model_wait.note_frame(client)
        assert told == [True, False]
        assert client._model_wait_from is None

    def test_a_watcher_that_raises_never_reaches_the_turn(self) -> None:
        def boom() -> None:
            raise RuntimeError("watcher down")

        client = _bare(_model_wait_from=0.0, on_model_wait_change=boom)
        model_wait.note_read(client, 61.0)
        model_wait.note_frame(client)
        assert client._model_wait_shown is False


@pytest.fixture
def clocked(tmp_path, monkeypatch):
    """An AcpClient whose prompt loop reads a scripted stdout on an injected clock."""
    clock = _Clock(1000.0)
    # Installed through the facade, as the client's other clocked tests do: more than
    # one module of the client family binds ``time``.
    clock.manual.install(monkeypatch, acp_client)
    client = AcpClient(work_dir=tmp_path)
    proc = MagicMock()
    proc.returncode = None
    client._process = proc
    client._last_activity = 0.0
    told: list[tuple[float, float | None]] = []
    client.on_model_wait_change = lambda: told.append((clock.t, client.model_wait_secs(clock.t)))

    def script(steps: list[tuple[float, JsonRpcMessage | None]]) -> None:
        queue = list(steps)

        async def read(timeout: float) -> JsonRpcMessage | None:
            advance, msg = queue.pop(0)
            clock.t += advance
            return msg

        client._read_message = read  # type: ignore[method-assign]

    return SimpleNamespace(client=client, clock=clock, told=told, script=script)


async def _drive(c: SimpleNamespace, req_id: int = REQ, on_yield: Any = None) -> list[str]:
    actions: list[str] = []
    loop = c.client._prompt_loop(req_id, timeout=1e5)  # flake-ok: on the injected clock
    async for action, _msg in loop:
        actions.append(action)
        if on_yield is not None:
            on_yield(action)
        if action == "complete":
            break
    return actions


class TestThePromptLoop:
    @pytest.mark.asyncio
    async def test_it_is_set_past_the_bar_and_the_next_frame_clears_it(self, clocked) -> None:
        clocked.script(
            [(30.0, None), (31.0, None), (5.0, None), (1.0, _update()), (1.0, _complete(REQ))]
        )
        await _drive(clocked)
        assert clocked.told == [(1061.0, 61.0), (1067.0, None)]
        assert clocked.client.model_wait_secs(clocked.clock.t) is None

    @pytest.mark.asyncio
    async def test_a_frame_within_the_bar_keeps_it_unset(self, clocked) -> None:
        clocked.script(
            [(50.0, None), (5.0, _update()), (50.0, None), (5.0, _update()), (1.0, _complete(REQ))]
        )
        await _drive(clocked)
        assert clocked.told == []

    @pytest.mark.asyncio
    async def test_an_open_tool_call_keeps_it_unset(self, clocked) -> None:
        clocked.client._tool_dispatched = True
        clocked.script([(90.0, None), (90.0, None), (1.0, _complete(REQ))])
        await _drive(clocked)
        assert clocked.told == []

    @pytest.mark.asyncio
    async def test_an_open_ask_is_the_persons_wait_and_the_silence_restarts_after_it(
        self, clocked
    ) -> None:
        during: list[float | None] = []

        def at_yield(action: str) -> None:
            if action == "permission":
                # The person takes five minutes to answer, with the loop parked here.
                clocked.clock.t += 300.0
                during.append(clocked.client.model_wait_secs(clocked.clock.t))

        clocked.script([(1.0, _permission()), (59.0, None), (3.0, None), (1.0, _complete(REQ))])
        actions = await _drive(clocked, on_yield=at_yield)
        assert "permission" in actions
        assert during == [None]
        # Counted from the answer (t=1301), not from the ask's frame (t=1001).
        assert clocked.told[0] == (1363.0, 62.0)

    @pytest.mark.asyncio
    async def test_an_agent_started_or_adopted_turn_counts_from_its_own_start(
        self, clocked
    ) -> None:
        # The last frame this client saw is long gone (t=0); the turn starts at 1000.
        clocked.script([(59.0, None), (2.0, None), (1.0, _complete(_AGENT_STARTED_REQUEST_ID))])
        await _drive(clocked, req_id=_AGENT_STARTED_REQUEST_ID)
        assert clocked.told[0] == (1061.0, 61.0)

    @pytest.mark.asyncio
    async def test_the_end_of_the_turn_clears_it(self, clocked) -> None:
        clocked.script([(61.0, None), (1.0, _complete(REQ))])
        await _drive(clocked)
        assert [secs for _t, secs in clocked.told] == [61.0, None]
        assert clocked.client._model_wait_from is None

    @pytest.mark.asyncio
    async def test_a_loop_that_raises_mid_wait_clears_it_on_the_way_out(self, clocked) -> None:
        queue: list[float] = [30.0, 31.0]

        async def read(timeout: float) -> JsonRpcMessage | None:
            if not queue:
                raise RuntimeError("read failed")
            clocked.clock.t += queue.pop(0)
            return None

        clocked.client._read_message = read  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="read failed"):
            await _drive(clocked)
        assert clocked.told == [(1061.0, 61.0), (1061.0, None)]
        assert clocked.client._model_wait_from is None


class TestTheDashboardReadsIt:
    def test_a_running_slot_reads_its_clients_answer(self) -> None:
        client = SimpleNamespace(model_wait_secs=lambda: 125.7)
        slot = SimpleNamespace(running=True, _acp_client=client)
        assert model_wait_secs_of(slot) == 125
        assert model_wait_field(slot) == {"model_wait_s": 125}

    def test_an_idle_slot_or_a_client_without_the_clock_reads_nothing(self) -> None:
        client = SimpleNamespace(model_wait_secs=lambda: 125.7)
        assert model_wait_secs_of(SimpleNamespace(running=False, _acp_client=client)) is None
        bare = SimpleNamespace(running=True, _acp_client=SimpleNamespace())
        assert model_wait_secs_of(bare) is None
        assert model_wait_field(bare) == {}
        waiting = SimpleNamespace(model_wait_secs=lambda: None)
        assert model_wait_secs_of(SimpleNamespace(running=True, _acp_client=waiting)) is None

    def test_the_slot_list_carries_one_start_for_one_wait(self, monkeypatch) -> None:
        from kiro_crew.dashboard import slot_model_wait

        reading = {"secs": 125.4}
        client = SimpleNamespace(model_wait_secs=lambda: reading["secs"])
        slot = SimpleNamespace(running=True, _acp_client=client)
        monkeypatch.setattr(slot_model_wait, "time", SimpleNamespace(time=lambda: 1_000_000.2))
        first = slot_model_wait.model_wait_since_ms(slot)
        reading["secs"] = 126.1
        monkeypatch.setattr(slot_model_wait, "time", SimpleNamespace(time=lambda: 1_000_000.9))
        assert slot_model_wait.model_wait_since_ms(slot) == first == 999_875_000

    def test_the_watcher_is_the_slot_list_push(self) -> None:
        state = SimpleNamespace(push_slots_update=MagicMock())
        client = SimpleNamespace(on_model_wait_change=None)
        watch_model_wait(state, client)
        client.on_model_wait_change()
        state.push_slots_update.assert_called_once_with()


def _ctx(reply: dict[str, Any]) -> Any:
    client = SimpleNamespace(get=lambda *a, **k: reply, post=lambda *a, **k: reply)
    return SimpleNamespace(client=client, caller_key="dashboard:chat-1")


class TestTheSessionToolsSayIt:
    def test_session_read_message_names_the_model_wait(self) -> None:
        out = _run_session_read_message(
            {"target": "chat-9"},
            _ctx({"target": "chat-9", "running": True, "model_wait_s": 125, "messages": []}),
        )
        assert "still working, waiting on the model for 2m" in out

    def test_session_read_message_reads_as_before_without_it(self) -> None:
        out = _run_session_read_message(
            {"target": "chat-9"}, _ctx({"target": "chat-9", "running": True, "messages": []})
        )
        assert "still working" in out
        assert "waiting on the model" not in out

    def test_session_status_names_the_model_wait_on_a_working_row(self) -> None:
        row = {"target": "chat-9", "title": "Sorting", "status": "working", "model_wait_s": 61}
        out = _run_session_status({}, _ctx({"sessions": [row], "tree": "complete"}))
        assert "`chat-9` (Sorting) — working, waiting on the model for 1m" in out

    def test_a_crew_read_names_it_too(self) -> None:
        out = run_crew_read(
            {"target": "chat-9", "crew": "lab"},
            _ctx({"target": "chat-9", "running": True, "model_wait_s": 3725, "messages": []}),
        )
        assert "still working, waiting on the model for 1h 2m" in out
