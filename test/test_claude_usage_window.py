"""A Claude chat's context meter divides by the window its process runs with.

claude-agent-acp sends three numbers as the ``size`` of a ``usage_update`` inside
one session: a placeholder of 1000000, then the window Claude Code compacts the
session against (300000 for a chat under a user ``autoCompactWindow`` of 300000,
600000 for a Conductor chat), then, from the end of a turn on, the model's own
1000000 for a session whose saved usage totals hold an id that begins like the
answering model's. Taken as the window, the last one makes the meter show under
half the real fill.

Invariant: on the claude backend the window is the smallest ``size`` the session
reported for its model, and never above the window Crew started the session with;
a new session and a model switch start again; every other backend's ``size`` is
taken as sent.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import claude_conductor_window, client_keeper
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, JsonRpcMessage
from kiro_crew.config.sections_session import CONDUCTOR_CONTEXT_WINDOW_DEFAULT as CONDUCTOR_WINDOW

#: The placeholder and the model's own window: the two wrong numbers, one value.
MODEL_WINDOW = 1_000_000
#: The window a chat's process runs with under a user ``autoCompactWindow`` of 300000.
RUNS_WITH = 300_000
CONDUCTOR = "kirocrew-conductor"
WORKER = "kirocrew-worker"
CHAT = "dashboard:chat-7"


def _usage(used: int, size: int | float) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "sA",
            "update": {"sessionUpdate": "usage_update", "used": used, "size": size},
        },
    )


def _client(tmp_path, agent: str = WORKER, backend: str = ACP_BACKEND_CLAUDE) -> AcpClient:
    return AcpClient(work_dir=tmp_path, agent=agent, session_key=CHAT, acp_backend=backend)


def _report(client: AcpClient, used: int, size: int) -> tuple[int, float]:
    """Hand *client* one ``usage_update``; the window and the percent its meter then reads."""
    client._track_usage_update(_usage(used, size))
    stats = client.last_prompt_stats
    assert stats.context_used_tokens == used
    return stats.context_window_tokens, stats.context_pct


def test_a_claude_chat_keeps_the_window_its_process_runs_with(tmp_path):
    client = _client(tmp_path)
    # Before Claude Code answered: the placeholder is all there is.
    assert _report(client, 40_000, MODEL_WINDOW) == (MODEL_WINDOW, 4.0)
    assert _report(client, 150_000, RUNS_WITH) == (RUNS_WITH, 50.0)
    # The turn's end: the adapter goes to the model's own window.
    assert _report(client, 240_000, MODEL_WINDOW) == (RUNS_WITH, 80.0)


def test_the_window_outlives_a_turn_and_a_compaction(tmp_path):
    client = _client(tmp_path)
    _report(client, 150_000, RUNS_WITH)
    client.last_prompt_stats = client.last_prompt_stats.carry_over()
    client.last_prompt_stats.reset_after_compaction()
    assert _report(client, 60_000, MODEL_WINDOW) == (RUNS_WITH, 20.0)


@pytest.mark.parametrize(
    "start_again",
    [
        lambda stats: stats.reset_context_state(),
        lambda stats: stats.rebase_to_window(MODEL_WINDOW),
    ],
    ids=["a new session", "a model switch"],
)
def test_a_new_session_and_a_model_switch_start_again(tmp_path, start_again):
    client = _client(tmp_path)
    _report(client, 150_000, RUNS_WITH)
    start_again(client.last_prompt_stats)
    assert _report(client, 100_000, MODEL_WINDOW) == (MODEL_WINDOW, 10.0)


@pytest.fixture
def setting_at_default(monkeypatch):
    """``session.conductor_context_window`` at its default, whatever config is in reach."""
    monkeypatch.setattr(
        claude_conductor_window,
        "configured_conductor_window",
        lambda config=None: CONDUCTOR_WINDOW,
    )


def test_a_conductor_chat_is_held_to_the_window_it_was_started_with(tmp_path, setting_at_default):
    client = _client(tmp_path, CONDUCTOR)
    client._claude_session_meta()
    # A session that never sends Claude Code's own answer: its first number is the wrong one.
    assert _report(client, 483_989, MODEL_WINDOW) == (CONDUCTOR_WINDOW, 80.7)


def test_a_window_reported_under_the_one_crew_sent_is_the_window(tmp_path, setting_at_default):
    client = _client(tmp_path, CONDUCTOR)
    client._claude_session_meta()
    assert _report(client, 175_000, 350_000) == (350_000, 50.0)


def test_a_chat_crew_gave_no_window_reads_what_its_session_reported(tmp_path):
    client = _client(tmp_path)
    client._claude_session_meta()
    assert client._claude_launch_window == 0
    assert _report(client, 100_000, MODEL_WINDOW) == (MODEL_WINDOW, 10.0)


def test_an_adopted_conductor_chat_is_held_to_the_window_its_record_names(tmp_path):
    # An adopted session is sent no envelope, and its adapter may be past the
    # right number already: the keeper record is the one place that holds it.
    client = _client(tmp_path, CONDUCTOR)
    record = SimpleNamespace(launch={client_keeper.CONDUCTOR_WINDOW_KEY: CONDUCTOR_WINDOW})
    client_keeper.restore_launch_state(client, record)
    assert _report(client, 277_730, MODEL_WINDOW) == (CONDUCTOR_WINDOW, 46.3)
    worker = _client(tmp_path)
    client_keeper.restore_launch_state(worker, SimpleNamespace(launch={}))
    assert _report(worker, 100_000, MODEL_WINDOW) == (MODEL_WINDOW, 10.0)


def test_every_other_backend_takes_the_size_as_sent(tmp_path):
    client = _client(tmp_path, backend=ACP_BACKEND_KAS)
    assert _report(client, 100_000, 200_000) == (200_000, 50.0)
    assert _report(client, 100_000, MODEL_WINDOW) == (MODEL_WINDOW, 10.0)
    assert client.last_prompt_stats.context_window_reported_min == 0


def test_a_size_under_one_token_is_taken_as_sent_and_keeps_the_window(tmp_path):
    # Above 0, so it passes the callers' ``size > 0``; as a whole count it is 0, which
    # the meter would divide by.
    client = _client(tmp_path)
    _report(client, 150_000, RUNS_WITH)
    client._track_usage_update(_usage(1, 0.5))
    assert client.last_prompt_stats.context_pct == 200.0
    assert client.last_prompt_stats.context_window_reported_min == RUNS_WITH
    assert _report(client, 240_000, MODEL_WINDOW) == (RUNS_WITH, 80.0)


@pytest.mark.parametrize(
    ("backend", "window"),
    [(ACP_BACKEND_CLAUDE, RUNS_WITH), (ACP_BACKEND_KAS, MODEL_WINDOW)],
)
def test_a_shared_runtime_session_follows_the_same_rule(backend, window):
    runtime = MagicMock()
    runtime.acp_backend = backend
    handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
    handle._handle_update_frame(_usage(150_000, RUNS_WITH))
    handle._handle_update_frame(_usage(240_000, MODEL_WINDOW))
    stats = handle.last_prompt_stats
    assert stats.context_window_tokens == window
    assert stats.context_pct == round(240_000 / window * 100, 1)


def test_a_shared_runtime_session_keeps_the_window_past_a_size_under_one_token():
    runtime = MagicMock()
    runtime.acp_backend = ACP_BACKEND_CLAUDE
    handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
    handle._handle_update_frame(_usage(150_000, RUNS_WITH))
    handle._handle_update_frame(_usage(1, 0.5))
    handle._handle_update_frame(_usage(240_000, MODEL_WINDOW))
    stats = handle.last_prompt_stats
    assert (stats.context_window_tokens, stats.context_pct) == (RUNS_WITH, 80.0)
    assert stats.context_window_reported_min == RUNS_WITH
