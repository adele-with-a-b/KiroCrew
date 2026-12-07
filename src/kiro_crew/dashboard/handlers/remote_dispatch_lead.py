"""A lead of a Bot on ``crew=``: which chat it is, its memory, and its owner's record.

A *lead* is a chat a Bot's own chat opened while that Bot's **Workers can conduct**
switch is on (``members.conducting_worker_session``). The crew caller check
(``remote_dispatch_routes.authorize_remote_dispatch``) refuses one today at five of
its eight arms: it was opened by another chat (3), it is not a conductor mode chat
(4), it runs on its Bot's private memory (5), its Bot tracks it as a worker (7), and
the owner arm refuses any chat with an opener (8).

``work_ledger.remote_dispatch_bot_leads`` (off by default, read on every call, like
its two neighbours) lets a lead pass those five as a conductor does, and nothing
else: :func:`lead_bot` reads nothing for a chat no Bot's chat opened, so a
conductor's own path reads nothing more, and with the setting off it answers
``None`` before any other read, so every arm answers as before for every chat. A
Bot's own chat, a lead's own workers (their opener is a ``chat-`` key, so they are
never thread-born), any other chat a chat opened, a worker of a Bot whose switch is
off, and a worker running as another Bot's are no lead. At arm 5 a lead passes only
on the memory store config gives the Bot whose own chat opened it
(:func:`runs_on_own_bots_memory`), never on another Bot's. Its patrol wakes and
granted turns count only on an owner-dispatch record written while the setting was
on (:func:`record_counts_for_lead`).
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.execution_context import ExecutionContext

logger = logging.getLogger(__name__)

#: What a lead's refusal at the owner arm adds after its reason. Its first sentence
#: holds in every such case: the turn has no owner mark because the owner did not type
#: the message that started it, or because another message joined it since. Its
#: second is what to do: the owner's message typed while the lead's turn ran joins
#: that turn and is not run again as the owner's own (a conductor's is), and the gate
#: cannot tell whether one came.
LEAD_TURN_NOTICE = (
    "This turn was not started by a message the owner typed, or another message has "
    "joined it since, so it may not reach another crew. If the owner typed while this "
    "chat was already working, that message joined the running turn: send it again "
    "once the turn has ended."
)


def with_lead_turn_notice(refusal: str) -> str:
    """*refusal*, a lead's at the owner arm, followed by :data:`LEAD_TURN_NOTICE`."""
    return f"{refusal.rstrip().rstrip('.')}. {LEAD_TURN_NOTICE}"


async def lead_bot(state: Any, slot: Any) -> "ExecutionContext | None":
    """The Bot whose own chat opened *slot*, when *slot* is its lead and may use ``crew=``.

    ``None`` unless all hold, each read fresh: the opener (``_created_by``, which
    the gateway writes at create, fork and revive, in a cron's own routes, and at
    restore from a creator the crew log confirms, else an unverified mark) is a
    Bot's own chat; the remote-dispatch switch and ``remote_dispatch_bot_leads`` are on;
    the session started with the conducting kit
    (``mate_worker_conducts.holds_conducting_kit``: thread-born, known as the Bot's
    worker, the session-control mount taken at start); the Bot's switch is on now
    (``members.conducting_worker_session``); and the Bot on the worker's record
    (``members.crewmate_worker_member_id``) is the Bot whose chat opened it. The
    answer is that Bot's member id and store, from its chat's binding and config
    (``resolve_member_execution``). Total: any failure to read answers ``None``.
    """
    from kiro_crew import members
    from kiro_crew.dashboard.remote_dispatch_headroom import remote_dispatch_settings
    from kiro_crew.mate_worker_conducts import holds_conducting_kit

    opener = str(getattr(slot, "_created_by", "") or "")
    if not members.is_member_session_key(opener):
        return None
    key = str(getattr(slot, "key", "") or "")
    try:
        settings = await asyncio.to_thread(remote_dispatch_settings)
        if not (settings.enabled and settings.bot_leads):
            return None
        if not holds_conducting_kit(state, slot):
            return None
        if await asyncio.to_thread(members.conducting_worker_session, key) is not True:
            return None
        own = await asyncio.to_thread(_opener_bot, opener)
    except Exception:  # noqa: BLE001 - an unreadable answer is no lead
        logger.debug("lead check failed", exc_info=True)
        return None
    if own is None or members.crewmate_worker_member_id(key) != own.member_id:
        return None
    return own


def _opener_bot(opener: str) -> "ExecutionContext | None":
    """The Bot of the chat *opener*: its live binding's name, resolved by config. Blocking."""
    from kiro_crew import members
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import resolve_member_execution

    bot = members.member_identity_for_session(opener)
    if bot is None:
        return None
    return resolve_member_execution(KiroCrewConfig.load(), bot["name"])


def runs_on_own_bots_memory(caller_key: str, own: "ExecutionContext", store: str) -> bool:
    """Whether the private store arm 5 read for a lead is its own Bot's, and only that.

    *own* is the lead's Bot (:func:`lead_bot`), whose worker registry already names
    it. The lead passes only when its execution record names that member and
    *store* (what arm 5 read) is that member's store. Blocking (the record); an
    unreadable record is no pass.
    """
    from kiro_crew.execution_context import read_session_execution

    try:
        record = read_session_execution(caller_key)
    except Exception:  # noqa: BLE001 - an unreadable record is no pass
        logger.debug("lead memory check failed", exc_info=True)
        return False
    return record is not None and record.member_id == own.member_id and store == own.store.store_id


async def record_counts_for_lead(state: Any, slot_key: str) -> bool:
    """Whether a lead's owner-dispatch record was written while the setting was on.

    A lead's patrol wake and granted turn reach another crew only on the record of
    its active patrol that ``conductor_patrol._record_owner_dispatch`` wrote in a
    turn the owner typed while ``work_ledger.remote_dispatch_bot_leads`` was on
    (``autonudge_selfarm.is_recorded_lead_patrol``). A wake's write never adds the
    mark, and a record from before carries none, so the lead needs one new turn the
    owner typed. Total.
    """
    from kiro_crew import autonudge_selfarm, conductor_patrol

    try:
        _svc, loop, _nudge_slot = conductor_patrol._loop_on(state, slot_key)
        if loop is None:
            return False
        return bool(
            await asyncio.to_thread(
                autonudge_selfarm.is_recorded_lead_patrol, loop.id, loop.slot_key
            )
        )
    except Exception:  # noqa: BLE001 - an unreadable record is no grant
        logger.debug("lead record check failed for %s", slot_key, exc_info=True)
        return False
