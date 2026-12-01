"""``TurnUsage``: the usage and billing one finished agent turn reports.

Moved whole out of :mod:`kiro_crew.acp.types`, which stays the import path and
re-exports it. ``AcpEvent`` carries one and ``AcpPromptStats.to_turn_usage`` builds
one, so it sits below both.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TurnUsage:
    """Per-turn usage/billing for one completed agent turn.

    Carried on AcpEvent (EVENT_COMPLETE). Each provider fills the dimensions it
    bills in and leaves the rest at 0: claude_code/bedrock fill token counts +
    cost_usd, kiro (acp) fills credits. Consumers read whichever is non-zero.

    ``num_turns`` is the number of model calls the turn made and
    ``context_sum_tokens`` the context-window occupancy reported after each of
    them, added up: the volume of context the turn's calls carried. kiro-cli
    fills both from its per-call ``_kiro.dev/metadata`` frames (see
    ``AcpPromptStats.note_metadata_frame``); they are not billed token counts.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    credits: float = 0.0
    num_turns: int = 0
    duration_ms: int = 0
    context_sum_tokens: int = 0


# The import path callers use, and the one a test of the token-record writer reads.
TurnUsage.__module__ = "kiro_crew.acp.types"
