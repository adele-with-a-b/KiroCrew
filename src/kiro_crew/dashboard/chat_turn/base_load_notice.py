"""The notice on a new conversation whose first usage reading already fills its window
past the chat's compaction threshold (``_notice_base_load``), naming the instruction
files of its folder that its harness loads, with their size, and the two ways out."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.agent_discovery import served_provider_label
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.drivers.acp import (
    crew_loads_spec_steering,
    inherits_default_resources,
    provider_label_for_backend,
    reads_project_agents_md,
)
from kiro_crew.context_blocks import REPLAY_LABELS
from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.builtin_tools_notice import _SPEC_NOTICE_TIMEOUT_SECS
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
    from kiro_crew.dashboard.chat_turn.session_events import (
        MAX_HELD_HARNESS_NOTICES,
        _release_harness_notices,
        _segment_open,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


#: The memory files Claude Code reads by itself from the folder it runs in, the
#: in-folder half of ``steering_plan._claude_memory_targets``.
_CLAUDE_MEMORY_FILES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")

#: One line of a Claude Code memory file that only imports another (``@AGENTS.md``).
_IMPORT_LINE = re.compile(r"@(\S+)")


def _is_harness(label: str | None, backends: frozenset[str]) -> bool:
    """Whether the context label *label* names a harness in *backends*."""
    return bool(label) and any(provider_label_for_backend(b) == label for b in backends)


def _crew_load_keeps_agents_md(project: str, session_key: str) -> bool:
    """Whether Crew's steering load, once it ran for this chat, keeps *project*'s
    ``AGENTS.md``: the chat has not switched it off (``steering_off_for``), the loader
    admits its target (``steering_target_admissible``) and its inclusion rule keeps
    the body (``every_session_body``). Blocking; reads that file alone."""
    from kiro_crew.context_assembly.agent_spec import steering_target_admissible
    from kiro_crew.folder_steering import every_session_body
    from kiro_crew.steering_off import steering_off_for

    root = Path(project).expanduser()
    target = (root / "AGENTS.md").resolve()
    if str(target) in steering_off_for(session_key):
        return False
    if not steering_target_admissible(target, base=root):
        return False
    return every_session_body(target.read_text(encoding="utf-8", errors="replace")) is not None


def _loaded_names(
    project: str,
    label: str | None,
    session_key: str,
    *,
    crew_load_sent: bool,
    loads_memory: bool = False,
) -> list[str]:
    """The instruction files, relative to *project*, that the harness behind *label* loads.

    ``AGENTS.md`` reaches KAS (natively) and codex (``reads_project_agents_md``);
    kiro-cli only while *project* inherits its default resources
    (``inherits_default_resources``); a harness Crew's steering load serves
    (``crew_loads_spec_steering``) only when this turn's prompt carried that load
    (*crew_load_sent*) and the load keeps the file for this chat. A session whose
    harness loads the project's own memory files (*loads_memory*, the provider's
    ``loads_project_memory``) reads those too. Any other harness gets no file. Blocking.
    """
    names: list[str] = []
    if _is_harness(label, frozenset({ACP_BACKEND_KAS})) or reads_project_agents_md(label):
        names.append("AGENTS.md")
    elif _is_harness(label, frozenset({ACP_BACKEND_KIRO})):
        if inherits_default_resources(project):
            names.append("AGENTS.md")
    elif crew_load_sent and crew_loads_spec_steering(label):
        if _crew_load_keeps_agents_md(project, session_key):
            names.append("AGENTS.md")
    if loads_memory:
        names.extend(_CLAUDE_MEMORY_FILES)
    return names


def _counted_files(path: Path, *, follows_imports: bool) -> list[Path]:
    """*path*, or the files it imports when every line of it is an ``@`` import. Blocking;
    reads no further than the first line that is not an import."""
    if not path.is_file():
        return []
    if not follows_imports:
        return [path]
    imports: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if not line.strip():
                continue
            match = _IMPORT_LINE.fullmatch(line.strip())
            if match is None:
                return [path]
            imports.append(match.group(1))
    if not imports:
        return [path]
    return [path.parent / Path(name).expanduser() for name in imports]


def _instruction_files(project: str, names: list[str]) -> list[tuple[str, int]]:
    """The name, relative to *project* where it can be, and size in bytes of each of
    *names* that *project* holds, a file counted once however many names reach it.
    Blocking; reads only those files."""
    root = Path(project)
    seen: set[Path] = set()
    found: list[tuple[str, int]] = []
    for name in names:
        for target in _counted_files(root / name, follows_imports=name in _CLAUDE_MEMORY_FILES):
            try:
                resolved = target.resolve()
                size = resolved.stat().st_size if resolved.is_file() else -1
            except (OSError, RuntimeError):
                continue
            if size < 0 or resolved in seen:
                continue
            seen.add(resolved)
            shown = os.path.normpath(target)
            try:
                shown = str(Path(shown).relative_to(root))
            except ValueError:
                pass
            found.append((shown, size))
    return found


def _files_behind(
    project: str,
    label: str | None,
    session_key: str,
    over: float,
    *,
    crew_load_sent: bool,
    loads_memory: bool = False,
) -> list[tuple[str, int]]:
    """The instruction files this chat's harness loads from *project*, when together
    they can hold the *over* tokens its first reading sits above the threshold, at the
    context breakdown's own ratio (``CHARS_PER_TOKEN``); ``[]`` when they cannot.
    Blocking.

    shortcut: a file's bytes stand in for its characters (the same for ASCII, more for
    other text); upgrade if a file's character count is ever read.
    """
    from kiro_crew.crew_log.projection import CHARS_PER_TOKEN

    names = _loaded_names(
        project, label, session_key, crew_load_sent=crew_load_sent, loads_memory=loads_memory
    )
    files = _instruction_files(project, names)
    if sum(size for _name, size in files) < over * CHARS_PER_TOKEN:
        return []
    return files


def _base_load_notice(used: int, window: int, files: list[tuple[str, int]]) -> str:
    """The notice line for a conversation whose first reading was *used* of *window*
    tokens, with *files* the instruction files its harness loads; ``""`` with none."""
    if not files:
        return ""
    named = [f"{name} ({size:,} bytes)" for name, size in files]
    listed = named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
    one = len(files) == 1
    return (
        f"ℹ This chat started with {used:,} of its {window:,} tokens already used, before "
        f"any work. This folder's instruction {'file' if one else 'files'} {listed} "
        f"{'is' if one else 'are'} loaded on every turn. If this chat runs short of room, "
        f"open it outside this folder, or shorten {'that file' if one else 'those files'}."
    )


def _carries_replay(turn: "_ChatTurn") -> bool:
    """Whether the prompt this turn sent replays earlier turns (a moved, forked or
    handed-over chat, a resume that fell back to replay), by its measured blocks."""
    blocks = getattr(turn, "slot_ctx_blocks", None) or {}
    return any(label in REPLAY_LABELS for label in blocks)


async def _notice_base_load(turn: "_ChatTurn") -> None:
    """One notice row when a new conversation's first usage reading is already at or
    past the chat's compaction threshold, once per conversation.

    Called on every event of the turn's stream and again at each of its ends, so the
    row lands as the reading arrives and a turn that fails, is stopped or is cut still
    gets it. The first measured pair the turn reads (``context_used_tokens`` and
    ``context_window_tokens``, what the live meter reads on each event) is judged once
    (``_base_load_judged``) against the threshold the turn-end compaction check uses
    (``effective_autocompact_pct``); compacting keeps the folder's instructions. A resumed
    conversation, or a first prompt that replays earlier turns, starts with more than its
    instructions, so it is not judged. The row shows only when the files the harness loads can hold
    what sits above the threshold (``_files_behind``): a large first message is freed
    by compacting. The read waits as long as the sibling spec notice's does
    (``_SPEC_NOTICE_TIMEOUT_SECS``). The row is held while a reply segment is open, like
    a harness notice (``_release_harness_notices``). No window or no reading: no row yet.
    Best-effort: a failed read renders no row rather than failing the turn.
    """
    if turn._base_load_judged:
        return
    try:
        new = turn.is_new
    except UnboundLocalError:
        # The turn ended before its session claim bound ``is_new``: nothing to judge,
        # and nothing for the log either.
        return
    try:
        if not new:
            return
        if turn.resumed or _carries_replay(turn):
            turn._base_load_judged = True
            return
        window = turn.client.context_window_tokens()
        used = turn.client.context_used_tokens() if window else 0
        if not (isinstance(window, int) and isinstance(used, int) and window > 0 and used > 0):
            return
        turn._base_load_judged = True
        pct = turn.state.sessions.effective_autocompact_pct(turn.session_key)
        if used * 100 < pct * window:
            return
        project = getattr(turn.client, "cwd", "")
        if not (isinstance(project, str) and project):
            return
        files = await asyncio.wait_for(
            asyncio.to_thread(
                _files_behind,
                project,
                served_provider_label(turn.client),
                turn.session_key,
                used - pct * window / 100,
                # The ``[Steering resources]`` block Crew's steering load writes.
                crew_load_sent="steering" in (turn.slot_ctx_blocks or {}),
                loads_memory=getattr(turn.client, "loads_project_memory", False) is True,
            ),
            _SPEC_NOTICE_TIMEOUT_SECS,
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("base load notice could not be read for %s", turn.slot.key, exc_info=True)
        return
    text = _base_load_notice(used, window, files)
    if not text:
        return
    text = _redact_display_text(text)
    conversation = str(getattr(turn.client, "session_id", "") or "")
    if conversation and not _session_notice_is_new(turn.slot, text, conversation):
        return
    if len(turn._held_harness_notices) < MAX_HELD_HARNESS_NOTICES:
        turn._held_harness_notices.append((text, None))
    if not _segment_open(turn):
        _release_harness_notices(turn)
