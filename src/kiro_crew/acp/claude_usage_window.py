"""The window a Claude chat's ``usage_update`` is divided by.

Every other backend's ``size`` is the window its session runs with, and is taken
as sent. claude-agent-acp sends three different numbers as ``size`` inside one
session (read in 0.109.0 over Claude Code 2.1.331):

1. a placeholder of 1000000 until Claude Code answers;
2. Claude Code's own answer, the window it compacts the session against: the
   model's window, or ``autoCompactWindow`` / ``CLAUDE_CODE_AUTO_COMPACT_WINDOW``
   when that is smaller. This is the window the process runs with;
3. from the end of a turn on, the model's own window (``contextWindow`` of the
   turn's ``modelUsage`` entry whose id begins like the answering model's id),
   which ignores the compaction window. A session whose saved usage totals hold
   such an id reports this one for the rest of its life.

So a session that compacts at 300000 can report 1000000, and a meter that divides
by it shows under a third of the real fill. The window the
process runs with is never the larger of two numbers it reported, so the
smallest ``size`` the session has reported for its current model is the one
kept (``AcpPromptStats.context_window_reported_min``; dropped with the session
and at a model switch, kept across a compaction). A Conductor chat is also held
to the window Crew started it with (``acp.claude_conductor_window``), which
covers a session that never sends the second number.

shortcut: a chat that is not a Conductor, taken over from a keeper after its
adapter went to the third number, reads that number until its next session:
Crew holds no window for it. Record the smallest reported ``size`` in the
keeper's launch state if such chats need it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.backend_identity import is_claude_backend_name

if TYPE_CHECKING:
    from kiro_crew.acp.types import AcpPromptStats


def usage_window(
    stats: AcpPromptStats, backend: str | None, size: int | float, launch_window: int = 0
) -> int | float:
    """The window to divide a ``usage_update`` of *size* by, in tokens.

    *size* as sent for every backend but Claude's. There: the smallest of *size*,
    the smallest ``size`` *stats*' session reported before (which this call
    updates) and *launch_window*, the window Crew started the session with (0 when
    it gave none). A *size* under one token is returned as sent: no window is 0
    tokens, and the callers divide by what this returns.
    """
    if not is_claude_backend_name(backend) or int(size) == 0:
        return size
    held = stats.context_window_reported_min
    reported = min(held, int(size)) if held > 0 else int(size)
    stats.context_window_reported_min = reported
    return min(reported, launch_window) if launch_window > 0 else reported


__all__ = ["usage_window"]
