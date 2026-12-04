"""A claude session's start reads the agent spec's ``claudeCode`` block off the loop.

The envelope a ``session/new``, a ``session/load`` and a model-substitution retry send
merges the agent spec's own ``claudeCode`` block (``acp.claude_agent_options``). Finding
that spec scans every spec in the agents folder, and on the event loop each file's
sensitive-path check is a blocking round trip to a resolver child, so one start could
hold the gateway's loop for seconds. The block is read off the loop with the
held-limit asks (``_prepare_claude_held_asks``), which every start path runs before
the envelope, and the envelope, built in memory at the call site the kiro-cli path
shares (harness-parity H13), merges what was read.
"""

from __future__ import annotations

import asyncio
import json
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
from kiro_crew.acp.client import ClaudeAcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.security import paths as security_paths
from kiro_crew.testing.wait import async_wait_until

_KEY = "dashboard_chat-spec-read"
_BLOCK = {"env": {"SPEC_FLAG": "1"}, "strictMcpConfig": True}
_PATHS = ["new", "load", "reissue"]


def _write_spec_with_block(agents_dir: Path) -> Path:
    spec = {
        "name": "kirocrew",
        "mcpServers": {"foo": {"command": "/bin/foo"}},
        "tools": ["@foo"],
        "claudeCode": _BLOCK,
    }
    path = agents_dir / "kirocrew.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _seeded(tmp_path: Path) -> ClaudeAcpClient:
    """A client whose settings seed has already run, as every spawn path does first."""
    client = ClaudeAcpClient(
        work_dir=tmp_path,
        agent="kirocrew",
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key=_KEY,
    )
    client._write_claude_local_settings()
    return client


async def _start(client: ClaudeAcpClient, path: str) -> None:
    """One start the way its caller runs it: the prepare step, then the request."""
    if path == "reissue":
        await client._reissue_naming_model(
            {"cwd": str(client._work_dir), "mcpServers": []}, "m-2"
        )
        return
    if path == "load":
        client._resume_session_id = "s-old"
    await client._prepare_claude_held_asks()
    await client._initialize_session()


def _sent_options(sent: list[tuple[str, dict]], path: str) -> dict[str, Any]:
    method = "session/load" if path == "load" else "session/new"
    return dict(sent)[method]["_meta"]["claudeCode"]["options"]


def _spy_spec_lookup(monkeypatch: pytest.MonkeyPatch, on_call: Any) -> None:
    real = agent_mod.session_agent_spec_path

    def lookup(name: str, **kwargs: Any) -> Any:
        on_call()
        return real(name, **kwargs)

    monkeypatch.setattr(agent_mod, "session_agent_spec_path", lookup)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_session_new_builds_its_envelope_off_the_loop(
    tmp_path, agents_dir, monkeypatch, path
):
    _write_spec_with_block(agents_dir)
    client = _seeded(tmp_path)
    sent, killed = _adapter_transport(client, monkeypatch, started_mode="default")
    loop_thread = threading.get_ident()
    threads: list[int] = []
    _spy_spec_lookup(monkeypatch, lambda: threads.append(threading.get_ident()))

    await _start(client, path)

    assert killed == []
    assert threads, "the start never looked the spec up"
    assert loop_thread not in threads, "the spec scan ran on the event loop"
    assert _sent_options(sent, path)["env"]["SPEC_FLAG"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_the_envelope_is_the_same_on_or_off_the_loop(
    tmp_path, agents_dir, monkeypatch, path
):
    _write_spec_with_block(agents_dir)
    prepared = _seeded(tmp_path)
    sent, _killed = _adapter_transport(prepared, monkeypatch, started_mode="default")
    await _start(prepared, path)

    # The same session's envelope built again in place, with nothing read beforehand:
    # the blocks are read on this thread, the loop's, as a build no start prepared does.
    method = "session/load" if path == "load" else "session/new"
    prepared._claude_spec_blocks = None
    built = prepared._harness_session_meta(dict(sent)[method]["mcpServers"])[
        "claudeCode"
    ]
    built = built["options"]

    on_wire = _sent_options(sent, path)
    assert on_wire == built
    assert on_wire["env"]["SPEC_FLAG"] == "1"
    assert on_wire["strictMcpConfig"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_a_held_path_check_does_not_hold_the_loop(
    tmp_path, agents_dir, monkeypatch, path
):
    _write_spec_with_block(agents_dir)
    client = _seeded(tmp_path)
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    entered = threading.Event()
    release = threading.Event()
    saw_release: list[bool] = []

    def held() -> None:
        # Stands for a path check that has not answered yet. Bounded, so a check
        # held on the loop thread fails this test instead of hanging it.
        entered.set()
        saw_release.append(release.wait(timeout=5))

    _spy_spec_lookup(monkeypatch, held)
    start = asyncio.create_task(_start(client, path))
    # Polled on the loop, so no pool thread is parked on the check it waits for.
    await async_wait_until(
        entered.is_set, describe=lambda: "the start never looked the spec up"
    )
    # The loop runs this while the check is held: the release is set from here.
    release.set()
    await start

    assert saw_release and all(saw_release), "the held check blocked the event loop"
    assert _sent_options(sent, path)["env"]["SPEC_FLAG"] == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
async def test_a_stalled_check_still_refuses_the_spec(
    tmp_path, agents_dir, monkeypatch, path
):
    spec = _write_spec_with_block(agents_dir)
    client = _seeded(tmp_path)
    sent, _killed = _adapter_transport(client, monkeypatch, started_mode="default")
    # A stalled resolution is answered as sensitive by the gate on either thread;
    # here the spec's own path gets that answer, and every other path its real one.
    spec_real = str(spec.resolve())
    for name in ("is_sensitive_path", "is_sensitive_resolved_path"):
        real = getattr(security_paths, name)

        def refused(
            path_text: Any, *args: Any, _real: Any = real, **kwargs: Any
        ) -> bool:
            if str(path_text) == spec_real:
                return True
            return _real(path_text, *args, **kwargs)

        monkeypatch.setattr(security_paths, name, refused)

    await _start(client, path)

    options = _sent_options(sent, path)
    assert "SPEC_FLAG" not in (options.get("env") or {})
