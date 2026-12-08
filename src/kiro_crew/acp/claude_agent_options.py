"""Per-agent Claude Code options from a user-level agent spec's ``claudeCode`` block.

A spec under the user's agents directory may carry::

    "claudeCode": {
        "autoMemoryDirectory": "/abs/path/to/memory",
        "env": {"NAME": "value"},
        "strictMcpConfig": true,
        "tools": ["Read", "Bash"]
    }

``autoMemoryDirectory`` rides the flag tier (``options.settings``), the tier a
``claude --settings`` flag uses, so it wins over the user's and the project's
settings files. ``env`` is spread over the adapter's process env
(``options.env``). ``strictMcpConfig`` can only be turned on: it keeps the
user's, the project's and plugins' servers out, so the session runs the
servers its spec names and nothing else. ``tools`` names the built-in tools
the session keeps (``options.tools``); it only narrows, so a list Crew already
set (``"tools": []``, a worker's or a Side Chat's) is intersected, never widened.

Read from the USER scope only: a checked-out repository's ``.kiro/agents``
spec never reaches this, so a repo cannot redirect memory writes or set the
session's env. Nothing here loosens Crew's permission surface; Crew's own
switches applied after this (the auto-memory off switch, the read-only Side
Chat shape) still win.

A Bot (a crewmate) runs Crew's stock conductor and worker specs, so the block is
also read from the Bot's own file under ``<kiro home>/mates/agents/`` for both
its DM thread and its workers (:func:`crewmate_claude_options`). Every Bot's
session gets ``strictMcpConfig``, and one whose file names no
``autoMemoryDirectory`` gets Claude Code's auto-memory turned off, so no Bot
reads the home folder's memory index or the user's own MCP servers (fork only).

The owner's ``agent.claude_chat_tools`` map narrows ONE chat's built-ins the same
way, keyed on the chat rather than its spec (:func:`apply_chat_claude_options`):
its list is intersected with whatever the session already keeps, and the
built-ins it leaves out of a list already set are also denied
(``disallowedTools``), so a resumed conversation does not keep them. Only plain
built-in names are denied, and never one spelling of the subagent tool while the
entry keeps the other. What the earlier list never had is not denied: a chat
with no list (the adapter's preset), or a conversation first recorded on more
than that list, keeps those names on a resume.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_MAX_ENV = 16


def spec_claude_options(agent: str | None) -> dict[str, Any]:
    """The validated ``claudeCode`` block of *agent*'s user-level spec, or ``{}``."""
    if not agent:
        return {}
    from kiro_crew.agent import _read_spec_capped, session_agent_spec_path

    try:
        path = session_agent_spec_path(agent)
    except ValueError:  # an ambiguous or unpinned name: no options, as for no spec
        return {}
    if path is None or path.suffix != ".json":
        return {}
    return _validated(_read_spec_capped(path), agent)


def crewmate_claude_options(mate_id: str) -> dict[str, Any]:
    """The validated ``claudeCode`` block of Bot *mate_id*'s own file, or ``{}``."""
    if not mate_id:
        return {}
    from kiro_crew.agent import _read_spec_capped
    from kiro_crew.mate_config import mate_config_path

    try:
        path = mate_config_path(mate_id)
    except ValueError:
        return {}
    if not path.is_file():
        return {}
    return _validated(_read_spec_capped(path), "Bot " + mate_id)


def _validated(spec: Any, agent: str) -> dict[str, Any]:
    """The checked entries of *spec*'s ``claudeCode`` block; *agent* names it in a warning."""
    block = spec.get("claudeCode") if isinstance(spec, dict) else None
    if not isinstance(block, dict):
        return {}
    out: dict[str, Any] = {}
    memory = block.get("autoMemoryDirectory")
    if isinstance(memory, str) and memory:
        p = Path(memory)
        if p.is_absolute() and ".." not in p.parts:
            out["autoMemoryDirectory"] = str(p)
        else:
            logger.warning(
                "agent %r: claudeCode.autoMemoryDirectory must be an absolute path", agent
            )
    env = block.get("env")
    if isinstance(env, dict):
        kept = {
            k: v
            for k, v in env.items()
            if isinstance(k, str) and isinstance(v, str) and _ENV_NAME.fullmatch(k)
        }
        if len(kept) != len(env) or len(kept) > _MAX_ENV:
            logger.warning(
                "agent %r: claudeCode.env entries dropped (NAME must be A-Z0-9_, values strings, at most %d)",
                agent,
                _MAX_ENV,
            )
        if kept and len(kept) <= _MAX_ENV:
            out["env"] = kept
    if block.get("strictMcpConfig") is True:
        out["strictMcpConfig"] = True
    tools = block.get("tools")
    if isinstance(tools, list) and all(isinstance(t, str) and t for t in tools):
        out["tools"] = list(dict.fromkeys(tools))
    return out


def apply_spec_claude_options(options: dict[str, Any], agent: str | None) -> None:
    """Merge *agent*'s ``claudeCode`` block into a claude session's ``options``."""
    apply_spec_block(options, spec_claude_options(agent))


def apply_spec_block(options: dict[str, Any], block: dict[str, Any]) -> None:
    """Merge a block :func:`spec_claude_options` read into *options*. In memory only."""
    _merge(options, block)


def apply_crewmate_claude_options(options: dict[str, Any], session_key: str | None) -> bool:
    """Merge the Bot's own block into *options* when *session_key* is a Bot's session.

    A Bot's DM thread or worker (``crewmate_harness.crewmate_for_session``) always
    gets ``strictMcpConfig``. Returns True when the session is a Bot's and its
    file names no ``autoMemoryDirectory``: the caller then turns auto-memory off,
    as for an incognito session, so the Bot does not read the home folder's index.
    """
    return apply_crewmate_block(options, crewmate_block_for_session(session_key))


def crewmate_block_for_session(session_key: str | None) -> dict[str, Any] | None:
    """The validated block of the Bot *session_key* belongs to, or ``None`` for no Bot.

    Blocking: it reads the config and the Bot's own file.
    """
    if not session_key:
        return None
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.crewmate_harness import crewmate_for_session

        mate_id = crewmate_for_session(KiroCrewConfig.load(), session_key)
    except Exception:  # noqa: BLE001 - an unreadable config names no Bot; the session still starts
        logger.warning("could not tell whether session %r is a Bot's", session_key, exc_info=True)
        return None
    if not mate_id:
        return None
    return crewmate_claude_options(mate_id)


def apply_crewmate_block(options: dict[str, Any], block: dict[str, Any] | None) -> bool:
    """:func:`apply_crewmate_claude_options` for a block already read. In memory only."""
    if block is None:
        return False
    _merge(options, block)
    options["strictMcpConfig"] = True
    return "autoMemoryDirectory" not in block


def chat_claude_tools(session_key: str | None) -> list[str] | None:
    """The built-ins ``agent.claude_chat_tools`` keeps for *session_key*'s chat, or ``None``.

    A key matches with or without its dashboard prefix (``ledger_key``), so the map
    can name a chat as the dashboard shows it. Read from the live watcher's snapshot,
    else the config file, as ``claude_conductor_window.configured_conductor_window``
    reads its setting. An unreadable config narrows nothing: the session still starts.
    """
    if not session_key:
        return None
    try:
        from kiro_crew.config import live

        config = live.snapshot()
        if config is None:
            from kiro_crew.config.loader import KiroCrewConfig

            config = KiroCrewConfig.load()
        mapping = config.agent.claude_chat_tools
    except Exception:  # noqa: BLE001 - an unreadable config narrows nothing
        logger.warning("could not read agent.claude_chat_tools", exc_info=True)
        return None
    if not isinstance(mapping, dict) or not mapping:
        return None
    from kiro_crew.session_ledger_layout import ledger_key

    chat = ledger_key(session_key)
    kept: list[str] | None = None
    for key, keep in mapping.items():
        if not (isinstance(key, str) and ledger_key(key) == chat and isinstance(keep, list)):
            continue
        if all(isinstance(t, str) for t in keep):
            # Two spellings of one chat narrow together.
            kept = list(keep) if kept is None else [t for t in kept if t in keep]
    return kept


def apply_chat_claude_options(options: dict[str, Any], session_key: str | None) -> None:
    """Narrow *options*' built-ins to the chat's ``agent.claude_chat_tools`` entry, if any.

    The built-ins the entry leaves out of a ``tools`` list already set also go into
    ``disallowedTools``: on a resume Claude Code keeps the conversation's earlier
    tools whatever ``tools`` says, and only a deny rule takes them away.
    """
    keep = chat_claude_tools(session_key)
    if keep is None:
        return
    base = options.get("tools")
    _merge(options, {"tools": keep})
    # shortcut: only the base list is subtracted. With no base list (the
    # adapter's preset) nothing is denied, and a conversation first recorded on
    # more than the base list keeps the extra names on a resume; both need the
    # names that conversation was recorded with.
    if isinstance(base, list):
        _deny(options, _left_out(base, options["tools"]))


#: A bare built-in tool name. A deny rule means more than a ``tools`` entry:
#: ``mcp__<server>`` turns off a whole server and ``Bash(git *)`` a command
#: family, so only a name of this shape is ever denied.
_BUILTIN_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _left_out(base: list[str], kept: list[str]) -> list[str]:
    """The built-in names of *base* that *kept* drops, as deny rules may name them.

    A deny rule on one spelling of a tool Claude Code knows under two names also
    takes the other, so neither spelling is denied while *kept* has one of them.
    """
    from kiro_crew.acp.harness_tool_names import CLAUDE_TOOL_IDS_BY_KIRO_TOOL

    one_tool = CLAUDE_TOOL_IDS_BY_KIRO_TOOL["use_subagent"]
    keeps_one = any(t in kept for t in one_tool)
    return [
        t
        for t in base
        if t not in kept
        and _BUILTIN_NAME.fullmatch(t)
        and not t.startswith("mcp__")
        and not (keeps_one and t in one_tool)
    ]


def _deny(options: dict[str, Any], names: list[str]) -> None:
    """Add *names* to ``disallowedTools`` after the names already there, each once."""
    denied = list(options.get("disallowedTools") or [])
    added = [t for t in dict.fromkeys(names) if t not in denied]
    if added:
        options["disallowedTools"] = denied + added


def _merge(options: dict[str, Any], extra: dict[str, Any]) -> None:
    if not extra:
        return
    if "env" in extra:
        options["env"] = {**extra["env"], **dict(options.get("env") or {})}
    if "autoMemoryDirectory" in extra:
        flag = dict(options.get("settings") or {})
        flag["autoMemoryDirectory"] = extra["autoMemoryDirectory"]
        options["settings"] = flag
    if extra.get("strictMcpConfig"):
        options["strictMcpConfig"] = True
    if "tools" in extra:
        current = options.get("tools")
        keep = extra["tools"]
        options["tools"] = [t for t in current if t in keep] if isinstance(current, list) else keep


__all__ = [
    "apply_chat_claude_options",
    "apply_crewmate_block",
    "apply_crewmate_claude_options",
    "apply_spec_block",
    "apply_spec_claude_options",
    "chat_claude_tools",
    "crewmate_block_for_session",
    "crewmate_claude_options",
    "spec_claude_options",
]
