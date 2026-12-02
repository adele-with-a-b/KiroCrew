"""Which reply-style level a session's ``[RESPONSE PREFERENCES]`` frame carries.

``dashboard.verbosity`` is the Crew's level. A Bot may pick its own
(``agents.<name>.verbosity``, ``""`` = Inherited). The pick reaches the sessions
the Bot's Permissions reach -- its own chat and the chats of its own workers --
because the Bot is read off the session's attested execution record
(``crewmate_approval.crewmate_name_for``), never off a slot's agent name, which a
later write can change. Every other session, a Bot on Inherited, a record that
names no Bot and a call with no record at all read ``dashboard.verbosity``, so
their frame is the one they always had.

Only the level is per-Bot: ``dashboard.preferred_language`` stays the Crew's for
every chat, and whether a session gets the frame at all is still
``sections._response_preferences_apply``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)


def reply_level_for(cfg: KiroCrewConfig, execution: Any = None) -> object:
    """The ``dashboard.verbosity``-style level for the session *execution* records.

    The Bot's own pick when *execution* is that Bot's chat or one of its own
    workers and the Bot's record holds a level; ``cfg.dashboard.verbosity`` (as
    stored, unchecked, exactly as the frame has always read it) in every other
    case. A record that cannot be matched to one Bot, a Bot missing from *cfg*,
    or a stored value that is not a level all answer the Crew's level, never
    "no rules". Reads *cfg* only (the materialized-agents snapshot behind
    ``crewmate_name_for`` may stat two files).
    """
    crew_level = getattr(getattr(cfg, "dashboard", None), "verbosity", "default")
    if execution is None:
        return crew_level
    from kiro_crew.config.sections import coerce_member_verbosity
    from kiro_crew.dashboard.crewmate_approval import crewmate_name_for

    try:
        name = crewmate_name_for(cfg, execution)
    except Exception:  # noqa: BLE001 - a record that cannot be matched names no Bot
        logger.debug("reply style: the session's record names no Bot", exc_info=True)
        return crew_level
    if not name:
        return crew_level
    agents = getattr(cfg, "agents", None)
    record = agents.get(name) if isinstance(agents, dict) else None
    own = coerce_member_verbosity(getattr(record, "verbosity", ""))
    return own or crew_level
