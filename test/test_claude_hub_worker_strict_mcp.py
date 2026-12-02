"""A worker a hub's Conductor dispatched to this crew starts with Crew's servers only.

A slot born bound to a ``hub:`` mailbox item (``remote_dispatch_mailbox``) runs its
claude session with ``strictMcpConfig``, as a Bot's worker and a ``spawn_run``
sub-agent do: without it each such start also brings up every server in the
user's own config, the project's ``.mcp.json`` and plugins. The binding is a file,
read off the loop before the envelope is built (``_prepare_claude_held_asks``), so
each case runs that step first, as every spawn path does
(``harness.claude.prepare_claude_session``, ``ClaudeSharedSession.prepare``).

A worker bound to a local Conductor's item and a chat bound to nothing keep the
adapter's default.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _adapter_transport, _by_name, _write_spec

from kiro_crew import members
from kiro_crew import remote_dispatch_mailbox as mailbox
from kiro_crew import work_ledger as wl
from kiro_crew.acp.client import ClaudeAcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.session_ledger import ledger_key

_KEY = "dashboard_chat-worker-1"


def _bind_to_hub(key: str) -> None:
    """Bind *key* as the peer's create does: a ``hub:`` mailbox item names it."""
    request = mailbox.parse_work_item(
        {
            "conductor_key": "chat-hub-conductor",
            "item_id": "it_0000abcd",
            "title": "port the gate",
            "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
            "decision": "",
        }
    )
    mailbox.open_mailbox(request, key)
    assert mailbox.bound_mailbox(key) is not None


def _bind_to_local(key: str) -> None:
    """Bind *key* to an item on a Conductor's own board on this crew."""
    board = "chat-local-conductor"
    wl.ensure_conductor(board)
    wl.create_bound_item(
        board,
        "it_0000beef",
        title="t",
        acceptance={"k": "v"},
        decision="",
        worker_session_key=ledger_key(key),
    )
    assert wl.read_binding(ledger_key(key)) == (board, "it_0000beef")
    assert mailbox.bound_mailbox(key) is None


def _seeded(tmp_path: Path, key: str) -> ClaudeAcpClient:
    """A client whose settings seed has already run, as the spawn path does."""
    client = ClaudeAcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=key
    )
    client._write_claude_local_settings()
    assert client._claude_settings_authored is True
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["new", "load"])
@pytest.mark.parametrize(
    ("kind", "strict"),
    [("hub", True), ("local", False), ("unbound", False), ("bot", True), ("subagent", True)],
)
async def test_a_hub_dispatched_worker_mounts_only_the_wire_array(
    tmp_path, agents_dir, monkeypatch, path, kind, strict
):
    _write_spec(agents_dir, servers={"foo": {"command": "/bin/foo"}}, tools=["@foo"])
    key = "subagent:abc123" if kind == "subagent" else _KEY
    if kind == "hub":
        _bind_to_hub(key)
    elif kind == "local":
        _bind_to_local(key)
    elif kind == "bot":
        members.note_crewmate_worker_session(key, "m-1")
    try:
        client = _seeded(tmp_path, key)
        if path == "load":
            client._resume_session_id = "s-old"
        sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")

        await client._prepare_claude_held_asks()
        await client._initialize_session()
    finally:
        members.forget_crewmate_worker_session(key)

    params = dict(sent)["session/load" if path == "load" else "session/new"]
    assert "foo" in _by_name(params["mcpServers"])
    options = params["_meta"]["claudeCode"]["options"]
    assert options.get("strictMcpConfig", False) is strict
    assert killed == []


@pytest.fixture
def harness(monkeypatch):
    async def _argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


def _shared_options(harness: Any, work_dir: Path, key: str) -> dict:
    async def _prepared() -> Any:
        state = await harness.prepare_session(
            work_dir=work_dir,
            agent="kirocrew",
            model="",
            session_key=key,
            channel_id="",
            memory_mode="persistent",
        )
        await harness.adopt_session_spec(state, None)
        return state

    state = asyncio.run(_prepared())
    try:
        servers = [{"name": "gh", "command": "x"}]
        return harness.session_meta(state, servers)["claudeCode"]["options"]
    finally:
        asyncio.run(harness.end_session(state))


@pytest.mark.parametrize(("bound", "strict"), [(True, True), (False, False)], ids=["hub", "chat"])
def test_a_hub_dispatched_worker_on_a_shared_process_mounts_only_the_wire_array(
    harness, tmp_path, bound, strict
):
    key = "dashboard:chat-shared-1"
    if bound:
        _bind_to_hub(key)
    options = _shared_options(harness, tmp_path, key)
    assert options.get("strictMcpConfig", False) is strict
