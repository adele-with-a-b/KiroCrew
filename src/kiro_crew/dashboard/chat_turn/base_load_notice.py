"""The notice on a new conversation whose first usage reading already fills its window
past the chat's compaction point (``_notice_base_load``), naming the instruction files
of the folder its harness runs in, with their size, and the two ways out."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import append_and_surface, logger
    from kiro_crew.dashboard.chat_turn.deny_chokepoints import _redact_display_text
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


#: The instruction files a harness loads from the folder it runs in: ``AGENTS.md``
#: (KAS, kiro-cli, codex and the other ``AGENTS.md`` readers) and Claude Code's
#: ``CLAUDE.md``, ``CLAUDE.local.md`` and ``.claude/CLAUDE.md``.
_INSTRUCTION_FILE_NAMES = ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")

#: One line of a file that only imports others (``@AGENTS.md``), as Claude Code reads it.
_IMPORT_LINE = re.compile(r"@(\S+)")


def _counted_files(path: Path) -> list[Path]:
    """*path*, or the files it imports when every line of it is an ``@`` import. Blocking."""
    if not path.is_file():
        return []
    lines = [line.strip() for line in path.read_text("utf-8", "replace").splitlines()]
    lines = [line for line in lines if line]
    imports = [match.group(1) for match in map(_IMPORT_LINE.fullmatch, lines) if match]
    if not lines or len(imports) != len(lines):
        return [path]
    return [path.parent / Path(name).expanduser() for name in imports]


def _instruction_files(project: str) -> list[tuple[str, int]]:
    """The name, relative to *project* where it can be, and size in bytes of each
    instruction file *project* holds, a file counted once however many names reach it.
    Blocking; reads only those files."""
    root = Path(project)
    seen: set[Path] = set()
    found: list[tuple[str, int]] = []
    for name in _INSTRUCTION_FILE_NAMES:
        for target in _counted_files(root / name):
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


def _base_load_notice(used: int, window: int, files: list[tuple[str, int]]) -> str:
    """The notice line for a conversation that used *used* of *window* tokens on its
    first reading, with *files* the instruction files of its folder; ``""`` with none."""
    if not files:
        return ""
    named = [f"{name} ({size:,} bytes)" for name, size in files]
    listed = named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
    one = len(files) == 1
    return (
        f"ℹ This chat used {used:,} of its {window:,} tokens on its first turn. "
        f"This folder's instruction {'file' if one else 'files'} {listed} "
        f"{'is' if one else 'are'} part of every turn's context, and compacting cannot "
        "free that space, so the chat will soon run out of room. To fix it, open the "
        f"chat outside this folder, or shorten {'that file' if one else 'those files'}."
    )


async def _notice_base_load(turn: "_ChatTurn") -> None:
    """One notice row when a new conversation's first usage reading is already at or
    past the chat's compaction threshold, once per conversation.

    Reads what the context meter reads (``context_used_tokens`` and
    ``context_window_tokens``, every backend's reading) and the threshold the
    turn-end compaction check uses (``effective_autocompact_pct``): a conversation
    that starts there gets no room back from compacting, which keeps the folder's
    instructions. A resumed conversation's first reading carries its earlier turns,
    so it is not read. No window or no reading: no row. Best-effort: a failed read
    renders no row rather than failing the turn.
    """
    if not getattr(turn, "is_new", False) or getattr(turn, "resumed", False):
        return
    try:
        window = turn.client.context_window_tokens()
        used = turn.client.context_used_tokens() if window else 0
        if not (isinstance(window, int) and isinstance(used, int) and window > 0 and used > 0):
            return
        if used * 100 < turn.state.sessions.effective_autocompact_pct(turn.session_key) * window:
            return
        project = getattr(turn.client, "cwd", "")
        if not (isinstance(project, str) and project):
            return
        files = await asyncio.to_thread(_instruction_files, project)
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
    append_and_surface(turn.state, turn.slot, "notice", text, "msg msg-info")
