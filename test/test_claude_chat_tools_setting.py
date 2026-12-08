"""The owner's ``agent.claude_chat_tools`` narrows ONE claude chat's built-in tools.

The map names a chat by its key and lists the built-ins that chat keeps, in the
form a spec's ``claudeCode.tools`` takes. The session builder reads it when it
builds a chat's envelope (``_claude_session_meta``), from the live watcher's
snapshot when there is one, else the config file, and merges it through the same
intersection as the spec's and the Bot's blocks, so it only ever narrows. A chat
the map does not name, an empty map and an absent key leave the envelope as it was.
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from acp_session_mcp_helpers import _adapter_transport, _write_spec

from kiro_crew.acp.claude_agent_options import apply_chat_claude_options, apply_crewmate_block
from kiro_crew.acp.client import AcpClient, ClaudeAcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.harness_tool_names import CLAUDE_READ_ONLY_BUILTINS
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.claude_worker_tools import claude_worker_builtin_tools
from kiro_crew.config import config_path
from kiro_crew.config.loader import KiroCrewConfig

#: A made-up dashboard chat: the key its session client holds, and the key the
#: dashboard shows, which the map names.
CHAT = "dashboard:chat-101-202"
NAMED = "chat-101-202"
#: The built-ins that change files.
FILE_CHANGING = ("Write", "Edit", "MultiEdit", "NotebookEdit")
KEEP = ["Read", "Grep", "Glob", "Bash"]
_ABSENT = object()


def _set(value: Any) -> None:
    """Write ``agent.claude_chat_tools`` to this test's config file; omit it for ``_ABSENT``."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    agent = {} if value is _ABSENT else {"claude_chat_tools": value}
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")


def _client(tmp_path: Path, key: str = CHAT, agent: str = "kirocrew") -> AcpClient:
    client = AcpClient(
        work_dir=tmp_path, agent=agent, session_key=key, acp_backend=ACP_BACKEND_CLAUDE
    )
    client.memory_mode = "persistent"
    return client


def _options(client: AcpClient) -> dict:
    return copy.deepcopy(client._claude_session_meta()["claudeCode"]["options"])


def _loaded() -> object:
    return KiroCrewConfig.load().agent.claude_chat_tools


# ── nothing named, nothing changed ───────────────────────────────────────────


def test_an_absent_key_and_an_empty_map_change_nothing(tmp_path, agents_dir):
    base = _options(_client(tmp_path))
    assert "tools" not in base
    _set(_ABSENT)
    assert _loaded() == {}
    assert _options(_client(tmp_path)) == base
    _set({})
    assert _loaded() == {}
    assert _options(_client(tmp_path)) == base


def test_a_chat_the_map_does_not_name_is_unchanged(tmp_path, agents_dir):
    base = _options(_client(tmp_path))
    _set({"chat-909-808": ["Read"]})
    assert _loaded() == {"chat-909-808": ["Read"]}
    assert _options(_client(tmp_path)) == base


# ── a named chat keeps exactly its list ──────────────────────────────────────


@pytest.mark.parametrize("spelling", [NAMED, "dashboard_chat-101-202", CHAT])
def test_a_named_chat_keeps_exactly_its_list(tmp_path, agents_dir, spelling):
    """Named as the dashboard shows it, or with either dashboard prefix."""
    _set({spelling: KEEP})
    tools = _options(_client(tmp_path))["tools"]
    assert tools == KEEP
    assert not set(FILE_CHANGING) & set(tools)


def test_an_empty_list_keeps_no_builtin(tmp_path, agents_dir):
    _set({NAMED: []})
    assert _options(_client(tmp_path))["tools"] == []


def test_a_change_reaches_the_next_envelope_both_ways(tmp_path, agents_dir):
    """Set, then unset: each envelope reads the config in force, with no restart."""
    _set({NAMED: KEEP})
    assert _options(_client(tmp_path))["tools"] == KEEP
    _set({})
    assert "tools" not in _options(_client(tmp_path))


def test_the_watchers_snapshot_is_read_before_the_file(tmp_path, agents_dir, monkeypatch):
    """In a gateway the adopted config answers, so no file is read at session start."""
    from kiro_crew.config import live

    _set({NAMED: KEEP})
    adopted = KiroCrewConfig.load()
    _set({})
    monkeypatch.setattr(live, "snapshot", lambda: adopted)
    assert _options(_client(tmp_path))["tools"] == KEEP


# ── it only narrows ──────────────────────────────────────────────────────────


def test_beside_a_specs_own_tools_it_never_adds(tmp_path, agents_dir):
    spec = {"name": "reader", "mcpServers": {}, "claudeCode": {"tools": ["Read", "Bash"]}}
    (agents_dir / "reader.json").write_text(json.dumps(spec), encoding="utf-8")
    assert _options(_client(tmp_path, agent="reader"))["tools"] == ["Read", "Bash"]
    _set({NAMED: ["Read", "Write"]})
    assert _options(_client(tmp_path, agent="reader"))["tools"] == ["Read"]


def test_beside_a_bots_worker_it_never_adds(tmp_path, agents_dir):
    """A worker whose file excludes ``fs_write`` keeps no file-changing built-in."""
    worker = claude_worker_builtin_tools(["fs_write"])
    assert worker is not None and "Write" not in worker
    _set({NAMED: ["Read", "Write", "Bash"]})
    client = _client(tmp_path)
    client._note_worker_builtin_tools(worker)
    options = _options(client)
    assert options["tools"] == ["Read", "Bash"]
    assert options["disallowedTools"] == [t for t in worker if t not in ("Read", "Bash")]


def test_beside_a_side_chat_it_never_adds(tmp_path, agents_dir):
    side = [t for t in CLAUDE_READ_ONLY_BUILTINS if t in ("Read", "Write", "Bash")]
    assert side != list(CLAUDE_READ_ONLY_BUILTINS)
    _set({NAMED: ["Read", "Write", "Bash"]})
    client = _client(tmp_path)
    client._side_read_only = True
    client._claude_side_read_denies = ("Read(//secret/**)",)
    options = _options(client)
    assert options["tools"] == side
    assert options["disallowedTools"] == [t for t in CLAUDE_READ_ONLY_BUILTINS if t not in side]


def test_beside_a_zero_tool_spec_it_never_adds(tmp_path, agents_dir):
    _set({NAMED: KEEP})
    client = _client(tmp_path)
    client._spec_zero_tools = True
    assert _options(client)["tools"] == []


# ── what it leaves out of a base list is also denied ─────────────────────────
#
# On a resume Claude Code keeps the conversation's earlier tools whatever
# ``tools`` says; a ``disallowedTools`` rule is what takes them away.

#: A made-up Bot file's twelve built-ins, and the ten a chat's entry keeps.
TWELVE = [f"Tool{c}" for c in "ABCDEFGHIJKL"]
LEFT_OUT = ["ToolD", "ToolI"]
TEN = [t for t in TWELVE if t not in LEFT_OUT]


def _bot_client(tmp_path: Path) -> AcpClient:
    """A chat whose Bot block, read before the envelope, names the twelve."""
    client = _client(tmp_path)
    client._claude_spec_blocks = ("kirocrew", CHAT, {}, {"tools": list(TWELVE)})
    return client


def _bot_options(existing_denied: list[str] | None = None) -> dict:
    """The Bot block merged as the envelope merges it, then the chat's entry."""
    options: dict[str, Any] = {}
    if existing_denied is not None:
        options["disallowedTools"] = list(existing_denied)
    apply_crewmate_block(options, {"tools": list(TWELVE)})
    apply_chat_claude_options(options, CHAT)
    return options


def test_the_left_out_built_ins_follow_the_existing_denies(tmp_path, agents_dir):
    _set({NAMED: list(reversed(TEN))})
    options = _bot_options(existing_denied=["MadeUpTool"])
    assert options["tools"] == TEN
    assert options["disallowedTools"] == ["MadeUpTool", *LEFT_OUT]
    envelope = _options(_bot_client(tmp_path))
    assert envelope["tools"] == TEN
    assert envelope["disallowedTools"] == LEFT_OUT


def test_an_entry_that_keeps_the_whole_base_list_denies_nothing(tmp_path, agents_dir):
    _set({NAMED: TWELVE + ["ToolZ"]})
    assert "disallowedTools" not in _options(_bot_client(tmp_path))
    assert _bot_options(existing_denied=["MadeUpTool"])["disallowedTools"] == ["MadeUpTool"]


def test_a_left_out_name_already_denied_is_not_added_twice(tmp_path, agents_dir):
    _set({NAMED: TEN})
    options = _bot_options(existing_denied=["ToolI", "MadeUpTool"])
    assert options["disallowedTools"] == ["ToolI", "MadeUpTool", "ToolD"]


def test_a_chat_with_no_entry_keeps_its_tools_and_denies(tmp_path, agents_dir):
    _set({"chat-909-808": TEN})
    envelope = _options(_bot_client(tmp_path))
    assert envelope["tools"] == TWELVE
    assert "disallowedTools" not in envelope
    options = _bot_options(existing_denied=["MadeUpTool"])
    assert options["tools"] == TWELVE
    assert options["disallowedTools"] == ["MadeUpTool"]


def test_an_entry_with_no_base_list_denies_nothing(tmp_path, agents_dir):
    """Known gap: with no base list (the adapter's preset) there is nothing to subtract.

    The entry becomes the list and nothing is denied, so a resumed conversation
    first recorded on the preset still keeps the preset's other built-ins.
    """
    _set({NAMED: TEN})
    envelope = _options(_client(tmp_path))
    assert envelope["tools"] == TEN
    assert "disallowedTools" not in envelope


@pytest.mark.parametrize("kept, other", [("Agent", "Task"), ("Task", "Agent")])
def test_an_entry_keeping_one_spelling_of_the_subagent_tool_denies_neither(
    tmp_path, agents_dir, kept, other
):
    """``Task`` and ``Agent`` are one tool, and a deny on either takes both.

    A worker's list holds both spellings; an entry that keeps one keeps the tool.
    """
    worker = claude_worker_builtin_tools(["fs_write"])
    assert worker is not None and {"Task", "Agent"} <= set(worker)
    _set({NAMED: ["Read", "Bash", kept]})
    client = _client(tmp_path)
    client._note_worker_builtin_tools(worker)
    options = _options(client)
    assert options["tools"] == [t for t in worker if t in ("Read", "Bash", kept)]
    assert options["disallowedTools"] == [
        t for t in worker if t not in ("Read", "Bash", "Task", "Agent")
    ]
    assert other not in options["disallowedTools"]


def test_only_plain_built_in_names_are_denied(tmp_path, agents_dir):
    """A server rule or a command rule in a base list did nothing in ``tools``.

    As a deny it would turn off a whole MCP server or a command family the entry
    never named, so the left-out names of that shape are not denied.
    """
    _set({NAMED: ["Read"]})
    options: dict[str, Any] = {}
    apply_crewmate_block(options, {"tools": ["Read", "Bash", "mcp__someserver", "Bash(git *)"]})
    apply_chat_claude_options(options, CHAT)
    assert options["tools"] == ["Read"]
    assert options["disallowedTools"] == ["Bash"]


# ── a bad entry never stops a chat ───────────────────────────────────────────


def test_a_bad_entry_is_ignored_and_the_chat_starts(tmp_path, agents_dir):
    base = _options(_client(tmp_path))
    _set({NAMED: "Read", "chat-202-303": ["Read", 3], "": ["Read"], "chat-303-404": ["Read"]})
    assert _loaded() == {"chat-303-404": ["Read"]}
    assert _options(_client(tmp_path)) == base
    assert _options(_client(tmp_path, "dashboard:chat-303-404"))["tools"] == ["Read"]


def test_a_map_that_is_not_a_mapping_is_ignored(tmp_path, agents_dir):
    base = _options(_client(tmp_path))
    _set(["Read"])
    assert _loaded() == {}
    assert _options(_client(tmp_path)) == base


def test_an_unusable_value_on_a_built_config_narrows_nothing(tmp_path, agents_dir, monkeypatch):
    """The reader checks the shape too: a config built without the loader's check."""
    from kiro_crew.config import live

    base = _options(_client(tmp_path))
    adopted = KiroCrewConfig.load()
    adopted.agent.claude_chat_tools = {NAMED: "Read"}
    monkeypatch.setattr(live, "snapshot", lambda: adopted)
    assert _options(_client(tmp_path)) == base


# ── every wire path carries it, on the claude backend only ───────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["new", "load"])
async def test_session_new_and_session_load_both_carry_it(tmp_path, agents_dir, monkeypatch, path):
    _write_spec(agents_dir, servers={}, tools=None)
    _set({NAMED: KEEP})
    client = ClaudeAcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE, session_key=CHAT
    )
    client._write_claude_local_settings()
    if path == "load":
        client._resume_session_id = "s-old"
    sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")

    await client._prepare_claude_held_asks()
    await client._initialize_session()

    params = dict(sent)["session/load" if path == "load" else "session/new"]
    assert params["_meta"]["claudeCode"]["options"]["tools"] == KEEP
    assert killed == []


@pytest.fixture
def harness(monkeypatch):
    async def _argv() -> list[str]:
        return ["/opt/bin/claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


def test_the_shared_runtime_carries_it(harness, tmp_path):
    _set({NAMED: KEEP})

    async def _prepared() -> Any:
        state = await harness.prepare_session(
            work_dir=tmp_path,
            agent="kirocrew",
            model="",
            session_key=CHAT,
            channel_id="",
            memory_mode="persistent",
        )
        await harness.adopt_session_spec(state, None)
        return state

    state = asyncio.run(_prepared())
    try:
        options = harness.session_meta(state, [])["claudeCode"]["options"]
    finally:
        asyncio.run(harness.end_session(state))
    assert options["tools"] == KEEP


def test_another_backend_sends_no_claude_options(tmp_path):
    _set({NAMED: KEEP})
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", session_key=CHAT, acp_backend=ACP_BACKEND_KAS
    )
    assert client._harness_session_meta([]) is None
