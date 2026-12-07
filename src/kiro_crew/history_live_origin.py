"""The origin a first line created under a chat still in memory names.

A chat's ``origin`` lives on its transcript's first line, and a restart restores
it from there. When the file is lost while the chat is still in memory, the
delete-won guard refuses every later full save of the chat, and the next write
that finds no file creates a fresh first line instead: a turn's binder, an agent
switch, a cron fire's binding, a result row. Those writers know a session key,
not the chat behind it, so each line creator in the history layer
(:meth:`ConversationLog.append` and the metadata upsert) asks :func:`live_origin`
for the key it is creating, and writes the answer only on the line it creates;
an existing line is never given an origin.

The dashboard installs the lookup when its state is built
(``dashboard/live_origin.py``). With none installed, or no live chat on the key,
the answer is ``""`` and the line gets no origin, so a missing origin is never
turned into ``user``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)

_lookup: Callable[[str], str] | None = None


def install_live_origin_lookup(lookup: Callable[[str], str] | None) -> None:
    """Install *lookup* (session key -> the live chat's origin), or ``None`` to clear it."""
    global _lookup
    _lookup = lookup


def live_origin(key: str) -> str:
    """The origin of the chat in memory whose transcript is *key*, or ``""``.

    Best-effort: a lookup that fails gives ``""``, so the line is written as it
    was before, without an origin, rather than not at all.
    """
    lookup = _lookup
    if lookup is None:
        return ""
    try:
        return str(lookup(key) or "")
    except Exception:
        logger.debug("history: live origin lookup failed for %s", key, exc_info=True)
        return ""
