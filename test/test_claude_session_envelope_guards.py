"""The spec blocks a claude session's envelope merges are read off the loop, for that session.

``_prepare_claude_held_asks`` reads the agent spec's and the Bot's ``claudeCode`` blocks
off the event loop, and the envelope built at the call site the kiro-cli path shares
(harness-parity H13) merges what was read. These pin that through the callers that
really run the step: the launch's ``prepare_claude_session``, the fresh-conversation
reset ``new_conversation`` and the shared runtime's ``ClaudeSharedSession.prepare``
with ``ClaudeHarness.session_meta``. The blocks are kept with the agent and session key
they were read for, so an envelope built for another (a re-key with no new start)
reads its own instead of merging a block read for someone else, and an envelope that
reads them itself on a running loop says so in a WARNING.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import Any

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _adapter_transport

from kiro_crew import agent as agent_mod
from kiro_crew import crewmate_harness
from kiro_crew.acp.client import ClaudeAcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.config import paths as paths_mod

_ARGV = ["/opt/bin/claude-agent-acp"]
_KEY = "dashboard_chat-envelope-guards"
#: Two chats, each a different Bot's, so a re-key changes the Bot block.
_BOT_KEYS = {"dashboard_chat-bot-one": "bot-one", "dashboard_chat-bot-two": "bot-two"}
_GUARD_LOGGER = "kiro_crew.acp.client"


def _write_spec(agents_dir: Path, flag: str, name: str = "kirocrew") -> None:
    spec = {
        "name": name,
        "mcpServers": {"foo": {"command": "/bin/foo"}},
        "tools": ["@foo"],
        "claudeCode": {"env": {"SPEC_FLAG": flag}},
    }
    (agents_dir / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _bots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each key of ``_BOT_KEYS`` is its Bot's chat, and each Bot's file names its flag."""
    mates = tmp_path / "mates-agents"
    mates.mkdir()
    for mate in _BOT_KEYS.values():
        block = {"claudeCode": {"env": {"BOT_FLAG": mate}}}
        (mates / f"{mate}.json").write_text(json.dumps(block), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    monkeypatch.setattr(
        crewmate_harness, "crewmate_for_session", lambda _config, key: _BOT_KEYS.get(key or "", "")
    )


def _client(tmp_path: Path, session_key: str, agent: str = "kirocrew") -> ClaudeAcpClient:
    return ClaudeAcpClient(
        work_dir=tmp_path,
        agent=agent,
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key=session_key,
    )


def _spec_lookups(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The threads the spec lookup ran on, from now on."""
    threads: list[int] = []
    real = agent_mod.session_agent_spec_path

    def lookup(name: str, **kwargs: Any) -> Any:
        threads.append(threading.get_ident())
        return real(name, **kwargs)

    monkeypatch.setattr(agent_mod, "session_agent_spec_path", lookup)
    return threads


def _assert_off_the_loop(threads: list[int]) -> None:
    assert threads, "the start never looked the spec up"
    assert threading.get_ident() not in threads, "the spec scan ran on the event loop"


async def _launch(client: ClaudeAcpClient) -> None:
    """A cold start as the launch runs it: its prepare step, then the handshake."""
    await claude_mod.prepare_claude_session(client, list(_ARGV))
    await client._initialize_session()
    # The adapter it talked to is still up, which a fresh conversation needs.
    client._is_process_alive = lambda: True  # type: ignore[method-assign]


def _session_new_options(sent: list[tuple[str, dict]]) -> list[dict[str, Any]]:
    return [p["_meta"]["claudeCode"]["options"] for m, p in sent if m == "session/new"]


def _guard_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage().startswith("claude session envelope")
    ]


@pytest.mark.asyncio
async def test_the_launch_prepare_reads_the_spec_off_the_loop(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "launch")
    client = _client(tmp_path, _KEY)
    sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")
    threads = _spec_lookups(monkeypatch)

    await _launch(client)

    assert killed == []
    _assert_off_the_loop(threads)
    assert _session_new_options(sent)[-1]["env"]["SPEC_FLAG"] == "launch"
    assert _guard_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_fresh_conversation_reads_the_spec_off_the_loop(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "reset")
    client = _client(tmp_path, _KEY)
    sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)
    threads = _spec_lookups(monkeypatch)

    await client.new_conversation()

    assert killed == []
    _assert_off_the_loop(threads)
    first, second = _session_new_options(sent)
    assert second["env"]["SPEC_FLAG"] == "reset"
    assert _guard_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_shared_session_reads_the_spec_off_the_loop_for_its_envelope(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "shared")

    async def argv() -> list[str]:
        return list(_ARGV)

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    harness = harness_for(ACP_BACKEND_CLAUDE)
    threads = _spec_lookups(monkeypatch)

    state = await harness.prepare_session(
        work_dir=tmp_path,
        agent="kirocrew",
        model="",
        session_key=_KEY,
        channel_id="",
        memory_mode="persistent",
    )
    await harness.adopt_session_spec(state, None)
    meta = harness.session_meta(state, [])
    await harness.end_session(state)

    _assert_off_the_loop(threads)
    assert meta["claudeCode"]["options"]["env"]["SPEC_FLAG"] == "shared"
    assert _guard_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_spec_rewritten_between_conversations_reaches_the_next_session_new(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "spec-a")
    client = _client(tmp_path, _KEY)
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)

    _write_spec(agents_dir, "spec-b-rewritten")
    await client.new_conversation()

    first, second = _session_new_options(sent)
    assert first["env"]["SPEC_FLAG"] == "spec-a"
    assert second["env"]["SPEC_FLAG"] == "spec-b-rewritten"
    assert _guard_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_rekey_then_a_fresh_conversation_sends_the_new_keys_bot_block(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "pool")
    _bots(tmp_path, monkeypatch)
    client = _client(tmp_path, "dashboard_chat-bot-one")
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)

    client.rekey("dashboard_chat-bot-two")
    await client.new_conversation()

    first, second = _session_new_options(sent)
    assert first["env"]["BOT_FLAG"] == "bot-one"
    assert second["env"]["BOT_FLAG"] == "bot-two"
    assert second["strictMcpConfig"] is True
    assert _guard_warnings(caplog) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rekey", "agent"])
async def test_an_envelope_for_another_session_never_merges_the_blocks_read_before(
    tmp_path, agents_dir, monkeypatch, caplog, change
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "first-agent")
    _write_spec(agents_dir, "second-agent", name="other")
    _bots(tmp_path, monkeypatch)
    client = _client(tmp_path, "dashboard_chat-bot-one")
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)
    mcp_servers = dict(sent)["session/new"]["mcpServers"]
    caplog.clear()

    # The client now serves another session, and an envelope is built with no new
    # prepare step: what that step read was for the first one.
    if change == "rekey":
        client.rekey("dashboard_chat-bot-two")
    else:
        client._agent = "other"
    options = client._harness_session_meta(mcp_servers)["claudeCode"]["options"]

    if change == "rekey":
        assert options["env"]["BOT_FLAG"] == "bot-two"
        assert options["env"]["SPEC_FLAG"] == "first-agent"
    else:
        assert options["env"]["SPEC_FLAG"] == "second-agent"
        assert options["env"]["BOT_FLAG"] == "bot-one"
    warnings = _guard_warnings(caplog)
    assert len(warnings) == 1
    assert "read for another agent or session" in warnings[0]


@pytest.mark.asyncio
async def test_an_envelope_with_nothing_read_warns_on_the_loop(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "unprepared")
    client = _client(tmp_path, _KEY)
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)
    mcp_servers = dict(sent)["session/new"]["mcpServers"]
    caplog.clear()

    client._claude_spec_blocks = None
    options = client._harness_session_meta(mcp_servers)["claudeCode"]["options"]

    assert options["env"]["SPEC_FLAG"] == "unprepared"
    warnings = _guard_warnings(caplog)
    assert len(warnings) == 1
    assert "not read before the envelope" in warnings[0]
    assert "holds the loop" in warnings[0]


@pytest.mark.asyncio
async def test_an_envelope_built_off_any_loop_reads_the_blocks_quietly(
    tmp_path, agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING, logger=_GUARD_LOGGER)
    _write_spec(agents_dir, "off-loop")
    client = _client(tmp_path, _KEY)
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    await _launch(client)
    mcp_servers = dict(sent)["session/new"]["mcpServers"]
    caplog.clear()

    client._claude_spec_blocks = None
    meta = await asyncio.to_thread(client._harness_session_meta, mcp_servers)

    assert meta["claudeCode"]["options"]["env"]["SPEC_FLAG"] == "off-loop"
    assert _guard_warnings(caplog) == []
