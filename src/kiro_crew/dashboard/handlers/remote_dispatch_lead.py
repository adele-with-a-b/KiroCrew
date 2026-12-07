"""A lead of a Bot on ``crew=``: which chat it is, and the memory it may carry.

A *lead* is a chat a Bot's own chat opened while that Bot's **Workers can conduct**
switch is on (``members.conducting_worker_session``). The crew caller check
(``remote_dispatch_routes.authorize_remote_dispatch``) refuses one today at five of
its eight arms: it was opened by another chat (3), it is not a conductor mode chat
(4), it runs on its Bot's private memory (5), its Bot tracks it as a worker (7), and
the owner-sent arm refuses any chat with an opener (8).

``work_ledger.remote_dispatch_bot_leads`` (off by default, read on every call, like
its two neighbours) lets a lead pass those five as a conductor does, and nothing
else: :func:`is_lead` is asked only for a slot that has an opener, so a conductor's
own path reads nothing more, and with the setting off it answers False before any
other read, so every arm answers as before for every chat. A Bot's own chat, a
lead's own workers (their opener is a ``chat-`` key, so they are never thread-born),
any other chat a chat opened, and a worker of a Bot whose switch is off are no lead.
At arm 5 a lead passes only on the memory store config gives the Bot whose own chat
opened it (:func:`runs_on_own_bots_memory`), never on another Bot's.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


async def is_lead(state: Any, slot: Any) -> bool:
    """Whether *slot* is a lead of its Bot and the owner lets leads use ``crew=``.

    All must hold, each read fresh: the remote-dispatch switch and
    ``remote_dispatch_bot_leads`` are on; the slot's opener (``_created_by``, which
    only ``session_create`` writes) is a Bot's own chat; the session started with
    the conducting kit (``mate_worker_conducts.holds_conducting_kit``: thread-born,
    known as the Bot's worker, the session-control mount taken at start); and the
    Bot's switch is on now (``members.conducting_worker_session``). Total: any
    failure to read answers False.
    """
    from kiro_crew import members
    from kiro_crew.dashboard.remote_dispatch_headroom import remote_dispatch_settings
    from kiro_crew.mate_worker_conducts import holds_conducting_kit

    try:
        settings = await asyncio.to_thread(remote_dispatch_settings)
        if not (settings.enabled and settings.bot_leads):
            return False
        if not members.is_member_session_key(str(getattr(slot, "_created_by", "") or "")):
            return False
        if not holds_conducting_kit(state, slot):
            return False
        key = str(getattr(slot, "key", "") or "")
        return await asyncio.to_thread(members.conducting_worker_session, key) is True
    except Exception:  # noqa: BLE001 - an unreadable answer is no lead
        logger.debug("lead check failed", exc_info=True)
        return False


def runs_on_own_bots_memory(caller_key: str, slot: Any, store: str) -> bool:
    """Whether the private store arm 5 read for a lead is its own Bot's, and only that.

    The Bot is the one whose own chat opened the lead: its name comes from that
    chat's live binding (``members.member_identity_for_session`` on the lead's
    ``_created_by``), never from the lead's own record. Config then gives that Bot's
    member id and store (``resolve_member_execution``), the source
    ``execution_context.revouch_at_verified_admission`` trusts too. The lead passes
    only when *store* (what arm 5 read), the lead's execution record and the Bot's
    worker registry (``members.crewmate_worker_member_id``) all name exactly that
    member and store. Blocking (a binding file and the config); total.
    """
    from kiro_crew import members
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import read_session_execution, resolve_member_execution

    try:
        bot = members.member_identity_for_session(str(getattr(slot, "_created_by", "") or ""))
        if bot is None:
            return False
        own = resolve_member_execution(KiroCrewConfig.load(), bot["name"])
        record = read_session_execution(caller_key)
    except Exception:  # noqa: BLE001 - an unreadable answer is no pass
        logger.debug("lead memory check failed", exc_info=True)
        return False
    return (
        own.member_id is not None
        and own.store is not None
        and record is not None
        and record.member_id == own.member_id
        and record.store == own.store
        and store == own.store.store_id
        and members.crewmate_worker_member_id(str(getattr(slot, "key", "") or "")) == own.member_id
    )
