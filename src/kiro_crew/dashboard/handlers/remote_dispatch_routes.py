"""``crew=`` on the five session tools: the hub half (rfc-conductor-remote-dispatch.md, wave 1).

``session_create``, ``session_send``, ``session_read_message``, ``session_stop`` and
``session_close`` reach this module through their own ``/api/session-control/*``
routes when the body (or, for the read, the query) carries ``crew``. Each call is
mapped to the peer route RFC §1 names, all under ``api/chat``:

==========  ==========================================================
create      ``POST api/chat/slots``, then ``PATCH api/chat/slots/{s}/title``
send        ``POST api/chat?ws=1`` ``{message, slot}``
read        ``GET api/chat/slots/{s}?limit=N``
stop        ``POST api/chat/slots/{s}/stop``
close       ``DELETE api/chat/slots/{s}``
==========  ==========================================================

Four rules hold for every call, in this order:

1. **Switch.** ``work_ledger.remote_dispatch`` off refuses with
   ``remote_dispatch_disabled`` before anything else is read.
2. **Owner-only caller** (RFC §4, :func:`authorize_remote_dispatch`).
3. **Path fence.** Every peer path is built here from a fixed template and then
   passes :func:`_proxy_canonical_path`, the browser proxy's own allowlist; the
   canonical path is what is sent. ``SshTunnelManager.proxy_request`` checks no
   path, so this is the server-side fence RFC §1 asks for.
4. **Redaction.** Every peer reply runs :func:`_redact_peer_payload` before any
   field of it is read or returned. A reply that is not JSON, is too large, or
   cannot be redacted is refused, never forwarded.

**Target fence (wave 1).** ``send``/``read``/``stop``/``close`` with a crew reach
only a peer slot that THIS caller created with ``session_create(crew=)`` on THAT
crew, as recorded by :func:`_record_dispatch`. The record is held in gateway memory
and stored in the hub's data home (``work_ledger.write_crew_sessions``) on every
change, and loaded back once per gateway state (:func:`load_record`) before a fence
check, create or retire reads it, so a hub restart keeps it. The stored copy lives
under the work-ledger root, which is ``HIDDEN`` in every sandbox mode
(``sandbox_leaves._CREW_HIDDEN_LEAVES``); the fence rests on that, since a process
that could write the file could name any slot for any caller. The work item's
``worker_session_key`` + ``worker_instance_id`` pair also survives a restart (wave
4): an open item admits every verb for its slot, a finished one admits ``close`` only.

**A close.** The record forgets a slot only when its crew closed it or says it
holds no such slot. A close no crew settled (not connected, version unread or
different, a broken reply, the crew's own failure) is kept and made again
(``remote_kept_closes``); until it lands the slot stays on the record and takes
no ``send``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import aiohttp
from aiohttp import web

import kiro_crew
from kiro_crew import session_ledger
from kiro_crew.apps.version import known_version, parse_version, versions_compatible
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.handlers_instances_gate import _registry
from kiro_crew.dashboard.handlers_instances_peer import (
    ProxyReplyUnredactable,
    _proxy_canonical_path,
    _redact_peer_payload,
)
from kiro_crew.dashboard.peer_redaction import redact_peer_text
from kiro_crew.dashboard.remote_dispatch_headroom import busy_detail
from kiro_crew.instances.constants import PROXY_REDACT_BUFFER_MAX_BYTES
from kiro_crew.instances.crew_ref import clean_crew_ref
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError
from kiro_crew.remote_dispatch import (
    REMOTE_DISPATCH_DISABLED,
    REMOTE_DISPATCH_DISABLED_MESSAGE,
    remote_dispatch_enabled,
)
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The five verbs that take ``crew=``. ``read`` is ``session_read_message``.
CREW_VERBS = ("create", "send", "read", "stop", "close")

#: The create fields a crew create carries. Anything else a local create takes
#: (folder, reasoning_effort, autocompact_pct, dry_run) names a local-only
#: behaviour and is refused rather than dropped. ``agent_kind`` crosses with its
#: one local value, ``template``, so a ``kirocrew-worker`` lands on the peer's
#: shared template even where a crew member carries that name. ``requires`` is
#: read on this hub only (``remote_placement``) and never sent to the peer.
_CREATE_FIELDS = frozenset(
    {"crew", "title", "agent", "agent_kind", "model", "work_item", "requires"}
)

#: A peer slot key this hub will put in a path: one plain segment. A peer is
#: untrusted, and its create reply names the key every later path is built from,
#: so the key is held to this shape at create AND at every use.
_PEER_SLOT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")

#: Most peer slots one caller may hold through ``crew=`` at once. Bounds the
#: record and its stored copy; a conductor at the cap closes a worker before
#: opening one.
MAX_CREW_SLOTS_PER_CALLER = 64

#: Peer read page bound, the same ceiling the local ``session_read_message`` has.
_READ_LIMIT_MAX = 100

#: ``caller slot key -> {(instance_id, peer slot key)}``, per gateway state.
_DISPATCHED: "weakref.WeakKeyDictionary[Any, dict[str, set[tuple[str, str]]]]" = (
    weakref.WeakKeyDictionary()
)

#: The gateway states whose record already holds what the data home stored.
_LOADED: "weakref.WeakSet[Any]" = weakref.WeakSet()

#: The refusal for a create while the stored record is there but cannot be read.
DISPATCH_RECORD_UNREADABLE = "crew_dispatch_record_unreadable"


#: One lock per gateway state over the dispatch record: every change to it (a
#: create's cap check and record, a close's removal, a retire's evict -> write ->
#: restore) runs under it, and no peer call does (wave 8).
_CAP_LOCKS: "weakref.WeakKeyDictionary[Any, asyncio.Lock]" = weakref.WeakKeyDictionary()


def cap_lock(state: "DashboardState") -> asyncio.Lock:
    """The lock that keeps the crew-session cap and the dispatch record in step."""
    lock = _CAP_LOCKS.get(state)
    if lock is None:
        lock = _CAP_LOCKS[state] = asyncio.Lock()
    return lock


class CrewCallError(Exception):
    """A refused crew call: an HTTP status, a stable ``code`` and advisory prose."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class CrewNoAnswerError(CrewCallError):
    """``crew_version_unknown`` because nothing answered behind a connected tunnel.

    The one unreadable version that means the crew is down (stopped, or being
    installed, on a machine that is still reachable). A crew that answered with a
    refusal, an old build or a bad reply raises :class:`CrewAnsweredError`.
    """


class CrewAnsweredError(CrewCallError):
    """The version read failed on a reply the crew itself sent: the crew is up."""


#: ``peer_capability`` failures that are an HTTP reply from the crew. The rest
#: (no credential to send, a read that raised) say nothing either way.
_ANSWERED_CAPABILITY_CODES = frozenset(
    {
        "capability_unauthorized",
        "capability_peer_too_old",
        "capability_peer_revalidating",
        "capability_peer_refused",
        "capability_malformed_reply",
    }
)


#: A peer's typed refusal of a work-item create that it has no room for (wave 3).
CREW_BUSY = "crew_busy"


class CrewBusyError(CrewCallError):
    """The peer answered ``crew_busy``: nothing was created there (RFC §2b)."""

    def __init__(self, payload: dict[str, Any]) -> None:
        short = payload.get("short")
        short = short if short in ("memory", "cpu", "disk") else "a resource"
        detail = busy_detail(short, payload.get("headroom"))
        #: The short resource and what the peer measured, for this message and
        #: the placement refusal that names every busy crew.
        self.reason = f"short on {short}" + (f" ({detail})" if detail else "")
        super().__init__(503, CREW_BUSY, f"that crew has no room: it is {self.reason}")


def _response(exc: CrewCallError) -> web.Response:
    """The JSON refusal for *exc*, its status from a closed set (else 400)."""
    if exc.status == 403:
        return web.json_response({"error": exc.message, "code": exc.code}, status=403)
    if exc.status == 404:
        return web.json_response({"error": exc.message, "code": exc.code}, status=404)
    if exc.status == 409:
        return web.json_response({"error": exc.message, "code": exc.code}, status=409)
    if exc.status == 502:
        return web.json_response({"error": exc.message, "code": exc.code}, status=502)
    if exc.status == 503:
        return web.json_response({"error": exc.message, "code": exc.code}, status=503)
    return web.json_response({"error": exc.message, "code": exc.code}, status=400)


def _audit(caller: str, verb: str, outcome: str, *, crew: str = "", error: str = "") -> None:
    """One SEL event per crew call, on every outcome, naming the caller."""
    try:
        sel().log_tool_invocation(
            session_key=caller or "unknown",
            tool_name=f"session_control_crew_{verb}",
            outcome=outcome,
            request_id=crew,
            source="dashboard",
            error=error,
        )
    except Exception:  # audit must never break the request path
        logger.debug("SEL audit failed for session_control_crew_%s", verb, exc_info=True)


def has_crew(body: dict[str, Any]) -> bool:
    """Whether a request named a crew at all: the key's presence, whatever its value.

    An empty, ``null`` or non-string ``crew`` is still a crew call and is refused
    as one, never read as "no crew" and run locally.
    """
    return "crew" in body


async def placement_enabled() -> bool:
    """Whether a create with ``work_item`` and no ``crew`` goes to hub placement.

    Read per call. Off, such a create stays on the local path exactly as before.
    """
    return await asyncio.to_thread(remote_dispatch_enabled)


async def refuse_if_disabled(caller: str, verb: str) -> web.Response | None:
    """The ``remote_dispatch_disabled`` refusal while the switch is off, else ``None``."""
    if await asyncio.to_thread(remote_dispatch_enabled):
        return None
    _audit(caller, verb, "denied", error=REMOTE_DISPATCH_DISABLED)
    return web.json_response(
        {"error": REMOTE_DISPATCH_DISABLED_MESSAGE, "code": REMOTE_DISPATCH_DISABLED},
        status=403,
    )


async def authorize_remote_dispatch(
    request: web.Request, verb: str, *, untied_create: bool = False
) -> str:
    """The verified caller's slot key, or raise :class:`CrewCallError` (403/409).

    RFC §4: only an owner-minted dashboard session may use ``crew=``. The arms:

    1. The declared session key is owner-minted (``is_owner_minted_session_key``:
       the ``dashboard`` namespace). A channel,
       ``cron:``, workflow, ``subagent:`` or ``side:`` key, and any namespace added
       later, is refused before anything is resolved for it (``owner_only``).
    2. The shared agent-caller resolver (``handlers/guide.py``
       ``_resolve_agent_caller``): internal secret, no app claim, a key the
       transport attests, a live slot, not app-scoped, not an unattended
       (cron/workflow) slot, a turn running in it, and not a channel turn. Its own
       refusal codes pass through.
    3. The slot was not opened on another caller's behalf (``_created_by`` or
       ``_lineage_minted``): a worker cannot reach a crew, so dispatch stays one
       level deep, and is not a crew member's own thread (``owner_only``).
    4. The session is persistent (``ephemeral_caller``) and is a conductor mode chat
       (``crew_mode.slot_is_crew_mode_root``, the conductor mode agent lock's own
       predicate; ``conductor_mode_only``).
    5. The session is not bound to a private member memory store
       (``private_memory``).
    6. A ``user`` claim, when present, is the owner.
    7. The session is not the bound worker of any work-ledger item
       (:func:`caller_is_bound_worker`, ``crew_caller_is_worker``); an unreadable
       binding refuses too.
    8. :func:`owner_arm_reason`: the running turn is one the owner sent
       (:func:`owner_unverifiable_reason`, ``crew_owner_unverifiable``), or, with
       ``work_ledger.remote_dispatch_patrol_wake`` on, a wake of the shipped
       work-ledger patrol (:func:`_patrol_wake_admitted`), or, with
       ``work_ledger.remote_dispatch_granted_turns`` on, any turn of a conductor
       whose active patrol the owner dispatched under
       (:func:`_granted_turn_admitted`).

    With ``work_ledger.remote_dispatch_bot_leads`` on, a lead of a Bot
    (``remote_dispatch_lead.lead_bot``) passes arms 3, 4 and 7, passes arm 5 on its
    own Bot's store alone, and at arm 8 is asked :func:`owner_arm_reason`'s lead
    road. A lead's create without an item of its own board (*untied_create*) is then
    refused (``crew_lead_needs_item``), so its worker there always shows on its
    board. Off, no arm asks.

    Arms 1-7 refuse first, with their own codes, so a refusal still says which
    rule a caller fails.
    """
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard.guide_runs import GuideError
    from kiro_crew.dashboard.handlers import remote_dispatch_lead
    from kiro_crew.dashboard.handlers._shared import _read_session_key
    from kiro_crew.dashboard.handlers.guide import _resolve_agent_caller
    from kiro_crew.member_memory_auth import private_memory_store_for_session

    declared = _read_session_key(request)
    from kiro_crew.constants import is_owner_minted_session_key

    if not is_owner_minted_session_key(declared):
        _audit(declared, verb, "denied", error="not an owner-minted dashboard session")
        raise CrewCallError(
            403, "owner_only", "crew= is open only to the owner's own dashboard sessions"
        )
    try:
        slot_key, caller_key = await _resolve_agent_caller(request, f"session_control.crew_{verb}")
    except GuideError as exc:
        _audit(declared, verb, "denied", error=exc.code)
        raise CrewCallError(exc.status, exc.code, exc.message) from None
    state: DashboardState = request.app["state"]
    slot = state.get_slot(slot_key)
    thread = slot is not None and getattr(slot, "mode", "") == members_mod.DM_SLOT_MODE
    opened = slot is not None and bool(
        getattr(slot, "_lineage_minted", False) or str(getattr(slot, "_created_by", "") or "")
    )
    # Asked only for a slot another chat opened, so a conductor's path reads nothing more.
    own_bot = await remote_dispatch_lead.lead_bot(state, slot) if opened and not thread else None
    lead = own_bot is not None
    if slot is None or (opened and not lead) or thread:
        _audit(caller_key, verb, "denied", error="slot opened on another caller's behalf")
        raise CrewCallError(
            403,
            "owner_only",
            "crew= is open only to the owner's own tab, not a session opened for someone else",
        )
    if getattr(slot, "memory_mode", "persistent") != "persistent":
        # The local create's rule (``ephemeral_caller``): an incognito or temporary
        # chat opens no session, so its content never reaches a persistent one.
        _audit(caller_key, verb, "denied", error="ephemeral_caller")
        raise CrewCallError(
            403, "ephemeral_caller", "incognito and temporary sessions cannot use crew="
        )
    from kiro_crew import crew_mode

    if not lead and not crew_mode.slot_is_crew_mode_root(slot):
        # The predicate the conductor mode agent lock uses (``crew_mode_locked``).
        _audit(caller_key, verb, "denied", error=CONDUCTOR_MODE_ONLY)
        raise CrewCallError(
            403, CONDUCTOR_MODE_ONLY, "remote dispatch runs only from a conductor mode chat"
        )
    try:
        fenced = await asyncio.to_thread(private_memory_store_for_session, caller_key)
    except (OSError, ValueError):
        fenced = "unreadable"
    if own_bot is not None:
        # A lead runs on its own Bot's memory and nothing else, a store no Bot owns included.
        private = not (
            fenced not in ("", "unreadable")
            and await asyncio.to_thread(
                remote_dispatch_lead.runs_on_own_bots_memory, caller_key, own_bot, fenced
            )
        )
    else:
        private = bool(fenced)
    if private:
        _audit(caller_key, verb, "denied", error="private-memory session")
        raise CrewCallError(
            403, "private_memory", "a private-memory session cannot drive another crew"
        )
    if str(request.get("user") or "") and not is_owner_dashboard_request(request):
        _audit(caller_key, verb, "denied", error="non-owner identity rejected")
        raise CrewCallError(403, "owner_only", "crew= is owner-only")
    try:
        # A lead is its Bot's tracked worker by design; its own workers are no lead.
        bound = not lead and await asyncio.to_thread(caller_is_bound_worker, caller_key)
    except Exception:
        logger.info("crew caller binding unreadable for %s", caller_key, exc_info=True)
        bound = True
    if bound:
        _audit(caller_key, verb, "denied", error=CALLER_IS_WORKER)
        raise CrewCallError(
            403,
            CALLER_IS_WORKER,
            "a session bound to a work item is a worker, and a worker cannot dispatch "
            "to a crew; only the conductor that owns the ledger can",
        )
    reason = await owner_arm_reason(state, slot, slot_key, caller_key, verb, lead=lead)
    if reason:
        _audit(caller_key, verb, "denied", error=OWNER_UNVERIFIABLE)
        from kiro_crew.dashboard.chat_delivery_owner_steer import refused_for_owner_rights

        refusal = f"crew= is open only to a turn the owner sent: {reason}"
        if lead:
            refusal = remote_dispatch_lead.with_lead_turn_notice(refusal)
        raise CrewCallError(403, OWNER_UNVERIFIABLE, refused_for_owner_rights(state, slot, refusal))
    if lead and untied_create:
        _audit(caller_key, verb, "denied", error=LEAD_NEEDS_ITEM)
        raise CrewCallError(
            403,
            LEAD_NEEDS_ITEM,
            "a lead's worker on another crew is always bound to an item of the lead's own "
            "board, so it always shows there: create it with work_item= naming an item of "
            "your board",
        )
    if lead:
        _audit_bot_lead(caller_key, verb)
    return slot_key


#: The refusal for a caller tab that is not a conductor mode chat.
CONDUCTOR_MODE_ONLY = "conductor_mode_only"

#: The refusal while a non-owner dashboard user is possible on this gateway.
OWNER_UNVERIFIABLE = "crew_owner_unverifiable"

#: The refusal for a Bot's lead creating on another crew with no item of its board.
LEAD_NEEDS_ITEM = "crew_lead_needs_item"

#: The refusal for a caller that is the bound worker of a work-ledger item.
CALLER_IS_WORKER = "crew_caller_is_worker"


def caller_is_bound_worker(session_key: str) -> bool:
    """Whether *session_key* is the bound worker of any work-ledger item here.

    The binding ``work_brief`` resolves, read through the work-ledger routes' own
    seam (``session_is_bound_worker``) so identity stays server-resolved, and
    strictly: an unreadable binding raises and the caller fails closed. This is
    what keeps dispatch one level deep across machines: a session another
    gateway's conductor opened on this one is bound to its mailbox item once the
    peer binds at create (RFC wave 2), so it cannot dispatch onward, and a nested
    conductor (itself a bound worker) is refused too. Blocking: it reads a file.
    """
    from kiro_crew.dashboard.handlers import work_ledger as work_ledger_routes

    return bool(work_ledger_routes.session_is_bound_worker(session_key))


def owner_unverifiable_reason(slot: object) -> str:
    """Why *slot*'s running turn is not provably the owner's, or ``""`` when it is.

    The one place the owner question is answered for ``crew=``. A dashboard login
    can belong to someone other than the owner (a messaging channel mints one for
    an allow-listed user), so the tab alone proves nothing; what does is the
    gateway's own per-turn record of who dispatched the turn. This reuses the
    crew-read gate's slot check (``handlers_instances_crew_reads._slot_refusal``):
    the running turn was sent by the OWNER (``_turn_owner_sent``) and the slot was
    not opened on another caller's behalf. A turn the person did not send -- a
    loop wake, a ``session_send``, a sub-agent completion -- is refused, the same
    as for a crew read.
    """
    from kiro_crew.dashboard.handlers_instances_crew_reads import _slot_refusal

    refusal = _slot_refusal(slot)
    return refusal[1] if refusal is not None else ""


async def owner_arm_reason(
    state: "DashboardState", slot: object, slot_key: str, caller: str, verb: str, *, lead: bool
) -> str:
    """Rule 8 for *slot*: ``""`` when its running turn may use ``crew=``, else why not.

    The one reading of rule 8, for the gate and for ``session_status``'s crew state
    (``crew_workers_remote._may_read_crews``). The owner sent the turn: for a chat
    :func:`owner_unverifiable_reason`; for a Bot's *lead*, whose opener that
    function refuses, its turn arm alone (``_turn_refusal``). Or a patrol wake or a
    granted turn the owner's settings admit, audited for *caller* under *verb*; for
    a lead only on an owner-dispatch record written while
    ``work_ledger.remote_dispatch_bot_leads`` was on
    (``remote_dispatch_lead.record_counts_for_lead``).
    """
    from kiro_crew.dashboard.handlers import remote_dispatch_lead
    from kiro_crew.dashboard.handlers_instances_crew_reads import _turn_refusal

    if lead:
        refusal = _turn_refusal(slot)
        reason = refusal[1] if refusal is not None else ""
    else:
        reason = owner_unverifiable_reason(slot)
    if not reason:
        return ""
    if lead and not await remote_dispatch_lead.record_counts_for_lead(state, slot_key):
        return reason
    if await _patrol_wake_admitted(slot):
        _audit_patrol_wake(caller, verb)
        return ""
    if await _granted_turn_admitted(state, slot, slot_key):
        _audit_granted_turn(caller, verb)
        return ""
    return reason


def _audit_patrol_wake(caller: str, verb: str) -> None:
    """Record that rule 8 admitted *verb* on a patrol wake, not an owner turn."""
    try:
        sel().log_tool_invocation(
            session_key=caller or "unknown",
            tool_name=f"session_control_crew_{verb}",
            outcome="allowed",
            source="dashboard",
            resources="patrol_wake",
        )
    except Exception:  # audit must never break the request path
        logger.debug("SEL audit failed for the patrol wake admission", exc_info=True)


async def _patrol_wake_admitted(slot: object) -> bool:
    """Whether *slot*'s running turn is a patrol wake the operator let use ``crew=``.

    The one turn rule 8 admits besides the owner's own, and only with
    ``work_ledger.remote_dispatch_patrol_wake`` on (default off): the gateway's
    record that the running turn is a wake of the shipped work-ledger patrol
    (``_turn_patrol_wake``; ``slot_ladder`` documents who sets and clears it).
    Rules 1-7 have already held, so the slot is the owner's own persistent
    conductor mode chat, or a Bot's lead, and no other worker. A cron, a ``session_send`` turn, a
    sub-agent completion and a loop carrying any other text never hold the mark.
    """
    if getattr(slot, "_turn_patrol_wake", False) is not True:
        return False
    from kiro_crew.dashboard.remote_dispatch_headroom import remote_dispatch_settings

    settings = await asyncio.to_thread(remote_dispatch_settings)
    return settings.enabled and settings.patrol_wake


def _audit_bot_lead(caller: str, verb: str) -> None:
    """Record that the gate admitted *verb* for a Bot's lead, not a conductor mode chat."""
    try:
        sel().log_tool_invocation(
            session_key=caller or "unknown",
            tool_name=f"session_control_crew_{verb}",
            outcome="allowed",
            source="dashboard",
            resources="bot_lead",
        )
    except Exception:  # audit must never break the request path
        logger.debug("SEL audit failed for the Bot's lead admission", exc_info=True)


def _audit_granted_turn(caller: str, verb: str) -> None:
    """Record that rule 8 admitted *verb* on the conductor's standing grant."""
    try:
        sel().log_tool_invocation(
            session_key=caller or "unknown",
            tool_name=f"session_control_crew_{verb}",
            outcome="allowed",
            source="dashboard",
            resources="granted_turn",
        )
    except Exception:  # audit must never break the request path
        logger.debug("SEL audit failed for the granted turn admission", exc_info=True)


async def _granted_turn_admitted(state: "DashboardState", slot: object, slot_key: str) -> bool:
    """Whether *slot* is a conductor the owner let use ``crew=`` in any of its turns.

    Only with ``work_ledger.remote_dispatch_granted_turns`` on (default off), and
    only while the slot holds an ACTIVE loop that still carries exactly the
    shipped work-ledger patrol and the keystone-gated trust record says the owner
    dispatched from this chat under it: the same two facts a patrol wake's mark
    is built from, read here because no turn-scoped mark exists for a turn a
    message from another session opened. Rules 1-7 have already held, so the
    slot is the owner's own persistent conductor mode chat, or a Bot's lead, and
    no other worker. A
    turn a messaging channel opened is never admitted, and neither is a turn a
    person opened: the owner's own turn never reaches this arm, so a person's
    turn here is a dashboard login that is not the owner's, which rule 8 exists
    to refuse. Total: an unreadable loop or record is no grant.
    """
    if getattr(slot, "_turn_channel_origin", False) is True:
        return False
    if getattr(slot, "_turn_user_sent", False) is not False:
        return False
    from kiro_crew.dashboard.remote_dispatch_headroom import remote_dispatch_settings

    settings = await asyncio.to_thread(remote_dispatch_settings)
    if not (settings.enabled and settings.granted_turns):
        return False
    from kiro_crew import autonudge_selfarm, conductor_patrol

    try:
        _svc, loop, _nudge_slot = conductor_patrol._loop_on(state, slot_key)
        if loop is None or getattr(loop, "active", False) is not True:
            return False
        if not conductor_patrol.is_fixed_patrol_payload(loop):
            return False
        return bool(
            await asyncio.to_thread(
                autonudge_selfarm.is_recorded_owner_patrol, loop.id, loop.slot_key
            )
        )
    except Exception:  # noqa: BLE001 - an unreadable grant is no grant
        logger.debug("granted turn check failed for %s", slot_key, exc_info=True)
        return False


async def _dispatch_patrol(state: "DashboardState", board: str, turn: Any) -> dict[str, Any]:
    """The ``patrol`` fields of a create's reply, after the arm a local create runs.

    A create on another crew is a dispatch like a local one, so it goes through the
    same ``conductor_patrol.ensure_patrol``: the caller is left with the default
    patrol, and an owner-sent turn writes the owner-dispatch record under it. *turn*
    is the turn rule 8 admitted (``conductor_patrol.dispatching_turn``), so a peer
    call that outlives it writes nothing. Never raises, and the create already
    committed.
    """
    from kiro_crew import conductor_patrol
    from kiro_crew.dashboard.handlers.work_ledger import holds_ledger

    ledger = await holds_ledger(board)
    # No attested caller: rule 3 refused a crewmate's own thread before this.
    patrol, reason = await conductor_patrol.ensure_patrol(
        state, board, has_ledger=ledger, source="session-create", turn=turn
    )
    fields: dict[str, Any] = {"patrol": patrol, "patrol_reason": reason}
    note = conductor_patrol.patrol_note(state, board, reason, has_ledger=ledger)
    if note:
        fields["patrol_note"] = note
    return fields


def _instances(state: "DashboardState") -> list[Any]:
    """The registered crews. Blocking: the registry re-reads its file."""
    return list(_registry(state).list())


async def resolve_crew(state: "DashboardState", crew: object) -> tuple[str, str]:
    """``(instance_id, display name)`` for an id or exact name, else raise.

    An exact id wins across every entry before any name is tried, so an id is
    never shadowed by another crew's name. A name resolves only when exactly one
    crew carries it.
    """
    ref = clean_crew_ref(crew)
    if not ref:
        raise CrewCallError(400, "crew_invalid", "crew must be a crew instance id or exact name")
    try:
        rows = await asyncio.to_thread(_instances, state)
    except Exception:
        logger.debug("crew registry unreadable", exc_info=True)
        rows = []
    for row in rows:
        if str(getattr(row, "id", "")) == ref:
            return ref, str(getattr(row, "name", "") or ref)
    named = [row for row in rows if str(getattr(row, "name", "")) == ref]
    if len(named) == 1:
        return str(named[0].id), ref
    if len(named) > 1:
        raise CrewCallError(
            409, "crew_ambiguous", "more than one crew has that name; use its instance id"
        )
    raise CrewCallError(404, "crew_unknown", "no connected crew has that id or name")


def _manager(state: "DashboardState") -> Any:
    mgr = getattr(state, "instances_manager", None)
    if mgr is None:
        raise CrewCallError(503, "instances_manager_unavailable", "remote crews are unavailable")
    return mgr


#: A peer reply that says the crew does not know the call: a crew on another
#: release than this hub's, so the refusal names both versions (RFC §5).
CREW_PEER_INCOMPATIBLE = "crew_peer_incompatible"
#: The last version each crew reported, for :func:`incompatible_error`.
_PEER_VERSIONS: dict[str, str] = {}
#: ``(crew, version)`` pairs already warned about: one log line per pair, not per call.
_SKEW_WARNED: set[tuple[str, str]] = set()


async def check_version(mgr: Any, instance_id: str) -> str:
    """Read the crew's version, and refuse a crew on another ``major.minor``.

    A ``major.minor`` that differs from this hub's, or a version that reads as
    unknown, is refused ``crew_version_mismatch`` before anything reaches the crew.
    On the same ``major.minor`` the call goes ahead: whether a route works is decided
    by calling it, and a reply that shows the crew lacks it is
    :func:`incompatible_error`. A crew that is down, or whose version cannot be
    read, is refused too.
    """
    try:
        ok, payload = await mgr.peer_capability(instance_id, "/api/version")
    except Exception as exc:
        logger.info("crew version read on %s raised (%s)", instance_id, type(exc).__name__)
        ok, payload = False, {}
    if not ok:
        code = payload.get("code") if isinstance(payload, dict) else ""
        # ``peer_capability`` spells the down tunnel ``capability_peer_not_connected``.
        if code == "capability_peer_not_connected":
            raise CrewCallError(503, "proxy_peer_not_connected", "that crew is not connected")
        kind: type[CrewCallError] = CrewCallError
        if code == "capability_unreachable":
            kind = CrewNoAnswerError
        elif code in _ANSWERED_CAPABILITY_CODES:
            kind = CrewAnsweredError
        raise kind(502, "crew_version_unknown", "could not read that crew's version")
    peer = payload.get("version") if isinstance(payload, dict) else ""
    peer = known_version(redact_peer_text(peer)[:64]) if isinstance(peer, str) else ""
    _PEER_VERSIONS[instance_id] = peer
    if not versions_compatible(kiro_crew.__version__, peer):
        # The tighter of the two rules is kept: this fork refuses a crew on another
        # major.minor outright, where upstream v0.14.0 logs the skew and lets the
        # call go ahead to be refused per call (``CREW_PEER_INCOMPATIBLE``).
        raise CrewAnsweredError(
            409,
            "crew_version_mismatch",
            f"that crew runs {peer or 'an unknown version'}; this hub runs "
            f"{kiro_crew.__version__} (major.minor must match)",
        )
    return peer


def skewed_reply(status: int, payload: Any) -> bool:
    """Whether a peer reply says the crew does not know the call.

    Only a plain (non-JSON) ``404``: a route the crew does not serve (:func:`peer_call`
    returns it with no body). A JSON ``404`` is the crew's own answer (no such
    session), and a ``5xx`` is a fault, not a skew. No peer route the hub calls
    refuses an unknown body field with a code of its own (slot create ignores one;
    the ``work-item`` PATCH answers ``invalid_value`` naming the field), so a 400 is
    left as the crew's refusal.
    """
    return status == 404 and payload is None


#: The first release whose ``POST api/chat`` honours ``turn_origin: agent``.
TURN_ORIGIN_SINCE = (0, 12, 0)


def _ignores_turn_origin(peer: str) -> bool:
    """Whether a crew at *peer* is KNOWN to drop the agent-origin mark on a send.

    The one parameter an older crew silently ignores that crosses a safety line:
    an agent turn read as person-sent gets the person's approval rights. This is
    not the version gate: :func:`check_version` has already refused an unknown
    or unparseable version, and a crew on another ``major.minor``.
    """
    if not peer:
        return False
    try:
        return parse_version(peer) < TURN_ORIGIN_SINCE
    except ValueError:
        return False


def incompatible_error(instance_id: str, what: str) -> CrewCallError:
    """The refusal for a call the crew does not know, naming both versions."""
    peer = _PEER_VERSIONS.get(instance_id, "") or "an unknown version"
    return CrewCallError(
        502,
        CREW_PEER_INCOMPATIBLE,
        f"{what}: that crew runs {peer}, this hub runs {kiro_crew.__version__}, "
        "and the crew does not know this call; check that crew's version and "
        "upgrade the older side",
    )


async def peer_call(
    mgr: Any,
    instance_id: str,
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    """One fenced, redacted peer call: ``(status, decoded redacted JSON)``.

    *path* must pass :func:`_proxy_canonical_path`; the canonical form is what is
    sent. The reply must be JSON within :data:`PROXY_REDACT_BUFFER_MAX_BYTES`, and
    is redacted as one document before it is decoded for use.
    """
    canonical, reason = _proxy_canonical_path(path)
    if reason:
        raise CrewCallError(400, "proxy_path_denied", reason)
    data = json.dumps(body).encode() if body is not None else None
    try:
        async with mgr.proxy_request(
            instance_id,
            method,
            canonical,
            params=params,
            data=data,
            content_type="application/json" if data is not None else "",
        ) as upstream:
            ctype = (upstream.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json" and int(upstream.status) == 404:
                # A route the crew does not serve (an older crew, or one with the
                # remote-dispatch preview off) answers aiohttp's plain 404. It is
                # still a 404: callers branch on the status, and no body is read.
                return 404, None
            if ctype != "application/json":
                raise CrewCallError(
                    502, "proxy_content_type_refused", "that crew answered with a non-JSON reply"
                )
            raw = bytearray()
            async for chunk in upstream.content.iter_any():
                raw += chunk
                if len(raw) > PROXY_REDACT_BUFFER_MAX_BYTES:
                    raise CrewCallError(
                        502, "proxy_reply_too_large", "that crew's reply is too large"
                    )
            status = int(upstream.status)
    except ProxyRequestError as exc:
        raise CrewCallError(503 if exc.http_status == 503 else 502, exc.code, exc.message) from None
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        # The carrier wraps only the phase before the response: a tunnel that
        # drops mid-body or a read that idles out raises straight through it.
        logger.info("crew call to %s was interrupted (%s)", instance_id, type(exc).__name__)
        raise CrewCallError(
            502, "crew_peer_interrupted", "that crew stopped answering partway through"
        ) from None
    try:
        text = await asyncio.to_thread(_redact_peer_payload, raw.decode("utf-8", "replace"))
    except ProxyReplyUnredactable:
        raise CrewCallError(
            502, "proxy_reply_unredactable", "that crew's reply could not be redacted"
        ) from None
    try:
        return status, json.loads(text)
    except (ValueError, RecursionError):
        raise CrewCallError(502, "crew_reply_malformed", "that crew's reply is not JSON") from None


def _peer_error(status: int, payload: Any, what: str, *, crew: str) -> CrewCallError:
    """A peer refusal on *crew* as a hub refusal. The peer's text is already redacted."""
    if skewed_reply(status, payload):
        return incompatible_error(crew, what)
    msg = payload.get("error") if isinstance(payload, dict) else ""
    code = payload.get("code") if isinstance(payload, dict) else ""
    detail = f": {str(msg)[:300]}" if isinstance(msg, str) and msg else ""
    peer_code = f" ({str(code)[:64]})" if isinstance(code, str) and code else ""
    if status == 404:
        return CrewCallError(404, "crew_slot_not_found", f"{what}: the crew has no such session")
    return CrewCallError(
        502, "crew_peer_refused", f"{what}: the crew answered {status}{detail}{peer_code}"
    )


def _outbound(text: str) -> str:
    """Agent-authored *text* on its way to another machine, scrubbed first.

    The same two passes the create route applies to a title: exfiltration URLs,
    then credentials. Model text can quote a credential it read; the crew is
    another machine's transcript and model, so it is scrubbed before it leaves.
    """
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _slot_ok(slot: object) -> bool:
    return isinstance(slot, str) and bool(_PEER_SLOT_RE.match(slot)) and bool(slot.strip("."))


def _record(state: "DashboardState") -> dict[str, set[tuple[str, str]]]:
    rec = _DISPATCHED.get(state)
    if rec is None:
        rec = {}
        _DISPATCHED[state] = rec
    return rec


async def load_record(state: "DashboardState") -> bool:
    """Fold what the data home stored into *state*'s record, once per gateway state.

    Answers whether the record now holds it. Run before anything reads or changes
    the record (a fence check, a create, a retire), so a write never stores a
    record that misses what an earlier process kept. A stored pair is held to the
    create's own rules again: a slot key of one plain segment, and no more than the
    cap per caller. Torn content reads as no record. A store that is there but
    cannot be read (an I/O error, a file over the size ceiling) is NOT read as
    empty: the state stays unloaded, nothing is stored over it, and the next call
    tries again. Until then a create is refused, a retire does not land, and the
    fence answers from what this process recorded and from the item pair, which
    admits no slot the stored copy would not.
    """
    if state in _LOADED:
        return True
    from kiro_crew import work_ledger

    try:
        stored = await asyncio.to_thread(work_ledger.read_crew_sessions)
    except (work_ledger.WorkLedgerError, OSError):
        logger.warning("dispatch record unreadable; not loaded", exc_info=True)
        return False
    if state in _LOADED:
        # Another call loaded meanwhile and may have changed the record since.
        return True
    rec = _record(state)
    for caller, pairs in stored.items():
        held = rec.setdefault(caller, set())
        for instance_id, slot in pairs:
            if len(held) >= MAX_CREW_SLOTS_PER_CALLER:
                break
            if _slot_ok(slot):
                held.add((instance_id, slot))
        if not held:
            rec.pop(caller, None)
    _LOADED.add(state)
    return True


async def _persist(state: "DashboardState", *callers: str) -> bool:
    """Store each caller's record as it now stands; whether every write landed.

    Run under :func:`cap_lock`. A record that was never loaded is not written, so
    it cannot overwrite what an earlier process kept, and that answers ``False``. A
    failed write is logged and answers ``False``; the record in memory still
    answers until a restart reads the older copy. A retire treats ``False`` as a
    retire that did not land; a create or a close only logs it.
    """
    if state not in _LOADED:
        logger.warning("dispatch record not loaded; not stored")
        return False
    from kiro_crew import work_ledger

    stored = True
    for caller in dict.fromkeys(callers):
        pairs = sorted(_record(state).get(caller, ()))
        try:
            await asyncio.to_thread(work_ledger.write_crew_sessions, caller, pairs)
        except (work_ledger.WorkLedgerError, OSError):
            logger.warning("dispatch record write failed for %s", caller, exc_info=True)
            stored = False
    return stored


def _record_dispatch(state: "DashboardState", caller: str, instance_id: str, slot: str) -> None:
    _record(state).setdefault(caller, set()).add((instance_id, slot))


def _forget_dispatch(state: "DashboardState", caller: str, instance_id: str, slot: str) -> None:
    held = _record(state).get(caller)
    if held is not None:
        held.discard((instance_id, slot))
        if not held:
            _record(state).pop(caller, None)


def forget_dispatched_slot(state: "DashboardState", instance_id: str, slot: str) -> None:
    """Drop *slot* on *instance_id* from every caller's record: it is closed (wave 8)."""
    for caller in list(_record(state)):
        _forget_dispatch(state, caller, instance_id, slot)


def dispatched_by(state: "DashboardState", caller: str, instance_id: str, slot: str) -> bool:
    """Whether *caller* created peer *slot* on *instance_id* through ``crew=``."""
    return (instance_id, slot) in _record(state).get(caller, set())


def _fenced_target(state: "DashboardState", caller: str, instance_id: str, target: object) -> str:
    """*target* when this caller dispatched it on this crew, else raise ``crew_target_not_dispatched``."""
    if not isinstance(target, str) or not target.strip():
        raise CrewCallError(400, "target_required", "target is required")
    slot = target.strip()
    if slot.startswith("dashboard:"):
        slot = slot[len("dashboard:") :]
    if not _slot_ok(slot) or not dispatched_by(state, caller, instance_id, slot):
        raise CrewCallError(
            403,
            "crew_target_not_dispatched",
            "this session holds no record of opening that crew session with "
            "session_create(crew=) on that crew, and your work ledger shows no open item "
            "bound to it there; open a crew session you will keep driving with work_item=",
        )
    return slot


async def _fenced_target_or_item(
    state: "DashboardState",
    caller: str,
    board: str,
    instance_id: str,
    target: object,
    verb: str = "",
) -> tuple[str, bool]:
    """:func:`_fenced_target`, or a slot an open item on *board* is bound to on that crew.

    The item pair (``worker_session_key`` + ``worker_instance_id``) admits a slot the
    record does not hold, such as one opened before the record was stored (wave 4).
    A retired binding's slot (wave 8) is dropped from the record when it is retired, so ``send``,
    ``read`` and ``stop`` reach only the current binding and need no read of the
    history; only ``close`` may name a retired slot, and only when the history can
    be read and holds it. ``close`` may also name the slot a finished item is still
    bound to: a worker is closed after its item, and by then no open item names it.

    The second value is ``True`` only for a ``close`` of a slot the history holds as
    ``destroyed``: this hub already closed it on its crew, so the close is answered
    from that entry and nothing is sent to the crew.
    """
    from kiro_crew.dashboard.handlers import remote_ingest

    await load_record(state)
    try:
        return _fenced_target(state, caller, instance_id, target), False
    except CrewCallError as exc:
        if exc.code != "crew_target_not_dispatched" or not isinstance(target, str):
            raise
        slot = target.strip()
        if slot.startswith("dashboard:"):
            slot = slot[len("dashboard:") :]
        if not _slot_ok(slot):
            raise
        if await remote_ingest.holds_peer_slot(board, instance_id, slot):
            return slot, False
        if verb == "close" and await remote_ingest.holds_finished_slot(board, instance_id, slot):
            return slot, False
        retired = await remote_ingest.retired_slot_state(board, instance_id, slot)
        if retired and verb == "close":
            return slot, retired == "destroyed"
        # Refused either way; the code only says why.
        if retired == "retired":
            raise CrewCallError(
                403,
                remote_ingest.CODE_TARGET_RETIRED,
                "that crew session's binding was retired; it can only be closed",
            ) from None
        if retired == "destroyed":
            raise CrewCallError(
                403,
                remote_ingest.CODE_TARGET_DESTROYED,
                "that crew session's binding was retired and this hub closed it",
            ) from None
        raise


async def _create(
    state: "DashboardState",
    mgr: Any,
    caller: str,
    instance_id: str,
    body: dict[str, Any],
    *,
    board: str = "",
) -> dict[str, Any]:
    extra = sorted(k for k in body if k not in _CREATE_FIELDS)
    if extra:
        raise CrewCallError(
            400,
            "crew_field_unsupported",
            f"session_create with crew= does not take {', '.join(extra)}",
        )
    fields = {}
    for name in ("title", "agent", "model"):
        value = body.get(name, "")
        if not isinstance(value, str):
            raise CrewCallError(400, "invalid_field_type", f"{name} must be a string")
        fields[name] = value.strip()
    for name in ("agent", "model"):
        # A selection is a name, not prose: scrubbing cannot leave a usable one,
        # so a value the scrub would change is refused, never sent.
        if fields[name] and _outbound(fields[name]) != fields[name]:
            raise CrewCallError(
                400, "crew_field_invalid", f"{name} carries text that cannot leave this machine"
            )
    # The local create's rule, checked before any peer call: one value, and only
    # beside an explicit agent (an omitted agent is the peer's default, which a
    # kind cannot qualify).
    agent_kind = body.get("agent_kind", "")
    if agent_kind not in ("", "template"):
        raise CrewCallError(400, "invalid_agent_kind", 'agent_kind must be "template"')
    if agent_kind and not fields["agent"]:
        raise CrewCallError(
            400,
            "agent_kind_requires_agent",
            "agent_kind qualifies an explicit agent; name the agent too",
        )
    # The cap check and the record each take the cap lock, which a retire holds
    # from evict to restore: the cap never reads a record a retire is settling.
    # The peer call between them is not held, so creates still run side by side.
    if not await load_record(state):
        # The cap cannot be counted and the new slot could not be stored over a
        # record this hub cannot read, so nothing is created.
        raise CrewCallError(
            503,
            DISPATCH_RECORD_UNREADABLE,
            "this hub cannot read its record of the crew sessions it opened, so it "
            "created nothing; try again",
        )
    async with cap_lock(state):
        if len(_record(state).get(caller, set())) >= MAX_CREW_SLOTS_PER_CALLER:
            raise CrewCallError(
                409,
                "crew_dispatch_limit",
                f"this session already holds {MAX_CREW_SLOTS_PER_CALLER} crew sessions; close one first",
            )
    from kiro_crew.config.loader import KiroCrewConfig

    memory_mode = (await asyncio.to_thread(KiroCrewConfig.load)).dashboard.default_memory_mode
    # `memory_mode` always rides the create (the window view's rule: it is the
    # person's privacy boundary). An omitted agent sends nothing, so the peer
    # applies its own default; this hub's "inherit the caller's agent" fallback
    # names an agent from THIS machine's roster and does not cross.
    create: dict[str, Any] = {"memory_mode": memory_mode}
    if fields["agent"]:
        create["agent"] = fields["agent"]
    if agent_kind:
        create["agent_kind"] = agent_kind
    if fields["model"]:
        create["model"] = fields["model"]
    work_item_id = ""
    if body.get("work_item") is not None:
        # Wave 4: born bound (RFC §3). The peer binds the slot to its mailbox copy
        # and echoes the id; this hub records the pair once it did.
        from kiro_crew.dashboard.handlers import remote_ingest

        slot, payload, bound = await remote_ingest.create_bound(
            state, mgr, board, instance_id, body.get("work_item"), create
        )
        work_item_id = bound.item_id
        # The new worker's reports reach this board through its 30 s pull.
        from kiro_crew.dashboard.handlers import remote_puller

        remote_puller.ensure_running(state, board)
        if not fields["title"]:
            fields["title"] = bound.title
    else:
        status, payload = await peer_call(mgr, instance_id, "POST", "api/chat/slots", body=create)
        if not 200 <= status < 300:
            raise _peer_error(
                status, payload, "could not create the crew session", crew=instance_id
            )
        key = payload.get("key") if isinstance(payload, dict) else None
        if not _slot_ok(key):
            raise CrewCallError(
                502, "crew_reply_malformed", "the crew's create reply named no usable session key"
            )
        assert isinstance(key, str)
        slot = key
    # Recorded before the rename, so a failed rename still leaves the slot this
    # caller's to close.
    async with cap_lock(state):
        _record_dispatch(state, caller, instance_id, slot)
        await _persist(state, caller)
    result: dict[str, Any] = {
        "target": slot,
        "crew": instance_id,
        "title": fields["title"],
        "agent": payload.get("agent") if isinstance(payload.get("agent"), str) else fields["agent"],
        "model": fields["model"],
        "memory_mode": memory_mode,
    }
    if work_item_id:
        result["work_item_id"] = work_item_id
        if isinstance(payload, dict) and payload.get("decision_error"):
            # The latest decision did not reach the new worker; it holds the one
            # the create carried until the next decide.
            result["decision_error"] = payload["decision_error"]
        # The bind's default-patrol outcome: that patrol's tick is what pulls this
        # worker's reports, so the reply says whether one runs (RFC §2).
        for name in ("patrol", "patrol_reason", "patrol_note"):
            if isinstance(payload, dict) and isinstance(payload.get(name), str):
                result[name] = payload[name]
    if fields["title"]:
        # The session exists from here on: a failed rename is reported beside its
        # key, never as a refusal that would hide a session the caller must close.
        try:
            t_status, t_payload = await peer_call(
                mgr,
                instance_id,
                "PATCH",
                f"api/chat/slots/{quote(slot, safe='')}/title",
                body={"title": _outbound(fields["title"])},
            )
        except CrewCallError as exc:
            t_status, t_payload = 0, {"error": exc.message, "code": exc.code}
        if not 200 <= t_status < 300:
            result["title_error"] = _peer_error(
                t_status, t_payload, "rename failed", crew=instance_id
            ).message
            result["title"] = ""
    return result


async def _send(mgr: Any, instance_id: str, slot: str, body: dict[str, Any]) -> dict[str, Any]:
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        raise CrewCallError(400, "message_required", "message is required")
    steer = body.get("steer", False)
    if not isinstance(steer, bool):
        raise CrewCallError(400, "invalid_steer", "steer must be a boolean")
    from kiro_crew.dashboard.agent_origin import TURN_ORIGIN_AGENT, TURN_ORIGIN_KEY

    # The crew must not read a conductor's message as a person's turn: the
    # agent-origin mark removes every person-only right from that turn.
    peer_body: dict[str, Any] = {
        "message": _outbound(message),
        "slot": slot,
        TURN_ORIGIN_KEY: TURN_ORIGIN_AGENT,
    }
    if steer:
        peer_body["steer"] = True
    if _ignores_turn_origin(_PEER_VERSIONS.get(instance_id, "")):
        # The one deliberate version floor: a crew that silently drops the
        # agent-origin mark would run this turn with a person's rights.
        raise incompatible_error(instance_id, "could not send to the crew session")
    status, payload = await peer_call(
        mgr, instance_id, "POST", "api/chat", params={"ws": "1"}, body=peer_body
    )
    if not 200 <= status < 300:
        raise _peer_error(status, payload, "could not send to the crew session", crew=instance_id)
    # What the crew did, not what was asked: a steer it could not land is queued,
    # and the crew's own reason for that rides back to the sender. A steer its
    # agent holds behind a tool call is accepted, and not read yet.
    reply = payload if isinstance(payload, dict) else {}
    steered = reply.get("steered") is True
    # An idle session starts a turn on the message at once; a busy one queues it.
    # 202 is a turn held for fair admission, and ``stopped`` one a Stop ended
    # before it began: neither has started.
    # A queued entry the crew's drain started before it answered (the turn a steer
    # waited on had ended, or the sub-agent hold it waited behind lifted) carries
    # ``started`` beside ``queued``: it is running. One the drain dropped has none.
    began = reply.get("started") is True
    queued = (
        (reply.get("queued") is True and not began) or status == 202 or reply.get("stopped") is True
    )
    result = {
        "target": slot,
        "crew": instance_id,
        "delivered": True,
        "steered": steered,
        "started": not steered and not queued,
    }
    if steered and reply.get("held") is True:
        result["held"] = True
    carried = reply.get("carried")
    if isinstance(carried, int) and not isinstance(carried, bool) and carried > 0:
        # Earlier queued sends of this conductor went into the running turn, whether
        # or not this one followed them in.
        result["carried"] = carried
    from kiro_crew import steer_refusal

    refusal = "" if steered or began else steer_refusal.known(reply.get("steerRefusal"))
    if refusal:
        result["steerRefusal"] = refusal
    if not steered and reply.get("heldForPerson") is True:
        # No steer was tried: a person is driving that turn on the crew.
        result["heldForPerson"] = True
    return result


def _int_field(payload: dict[str, Any], name: str) -> int | None:
    value = payload.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


async def _read(
    mgr: Any, instance_id: str, slot: str, limit: int, since: int | None = None
) -> dict[str, Any]:
    """Read a crew session's tail, or its rows from *since* on.

    Positions are the peer's own: ``GET api/chat/slots/{s}?limit=L`` answers the
    rows ``[next_before, total)`` of its collapsed wire rows, so row ``i`` of the
    page sits at ``next_before + i``. The peer's ``from``/``since``/``digest``
    cursor (``slot_detail_delta``) is not used: it needs a digest only the peer
    can compute, and it always re-sends the page's last row. ``since=N`` is a
    plain older-page read instead, ``before=N+L&limit=L``, which answers the rows
    ``[N, N+L)`` (fewer at the end), so a since read is one peer GET like a tail
    read. ``next_since`` stops before the first in-flight row (a streaming fold, a
    pending approval): those rows are replaced when they land, and a cursor past
    them would skip the finished reply, as the local read's cursor does.
    """
    from kiro_crew.dashboard.chat_persistence import _TRANSIENT_ROLES

    params = {"limit": str(limit)}
    if since is not None:
        params["before"] = str(since + limit)
    status, payload = await peer_call(
        mgr, instance_id, "GET", f"api/chat/slots/{quote(slot, safe='')}", params=params
    )
    if not 200 <= status < 300:
        raise _peer_error(status, payload, "could not read the crew session", crew=instance_id)
    if not isinstance(payload, dict):
        raise CrewCallError(502, "crew_reply_malformed", "the crew's read reply is not an object")
    rows = payload.get("messages")
    rows = rows if isinstance(rows, list) else []
    first, total = _int_field(payload, "next_before"), _int_field(payload, "total")
    span = (first, total) if first is not None and total is not None and first <= total else None
    if since is not None:
        if span is None:
            raise CrewCallError(
                502, "crew_reply_malformed", "the crew's read reply carries no row positions"
            )
        first, total = span
        if since > total:
            # Same refusal as the local read: a rewind or regenerate shrank the
            # transcript, so the held position points past its end.
            raise CrewCallError(
                409,
                "cursor_unavailable",
                "that crew session is shorter than your cursor (it was rewound or "
                "regenerated); read without since to get the latest messages",
            )
        if first > since:
            # shortcut: the crew cut its page by bytes (oldest rows first), so
            # [since, first) did not fit; a smaller limit reaches them, and
            # limit=1 always does (the newest row of a page is always sent).
            raise CrewCallError(
                409,
                "crew_page_cut",
                "the messages at your cursor are too large for one page; "
                "read again with a smaller limit",
            )
    messages: list[dict[str, Any]] = []
    cursor: int | None = None
    for offset, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        role = role if isinstance(role, str) else ""
        index = span[0] + offset if span is not None else None
        if index is not None and since is not None and index < since:
            continue
        if role in _TRANSIENT_ROLES and cursor is None:
            cursor = index
        if since is not None and cursor is not None:
            # A since read stops at the in-flight row: the next read starts there.
            break
        content = row.get("content")
        if isinstance(content, list):
            content = "\n".join(
                str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("text")
            )
        out: dict[str, Any] = {"role": role, "content": content if isinstance(content, str) else ""}
        if index is not None:
            out["index"] = index
        messages.append(out)
    if since is None:
        messages = messages[-limit:]
    result: dict[str, Any] = {
        "target": slot,
        "crew": instance_id,
        "title": payload.get("title") if isinstance(payload.get("title"), str) else "",
        "running": payload.get("running") is True,
        "messages": messages,
    }
    if span is not None:
        first, total = span
        # A peer row that renders as nothing (an empty streaming fold) holds a
        # position but is not sent, so the page is short of its span; positions
        # after it then read low, which re-sends a row rather than skipping one.
        end = first + len(rows) if since is None else min(since + limit, total, first + len(rows))
        result["total"] = total
        if cursor is not None:
            result["streaming"] = True
        if since is None and result["running"]:
            # A tail read of a running session issues no cursor. An in-flight
            # row can sit BEFORE the page: a segment cut deferred for an open
            # construct keeps the chunk run in place while tool rows land after
            # it, and the later cut deletes that run, so every row after it
            # moves down one. No position this page sees is safe to resume
            # from, so the caller reads the tail again. A since read can resume:
            # its rows from since on are all on its page, and since itself came
            # from an idle read or an earlier since read, so no in-flight row
            # sits below it.
            return result
        result["next_since"] = cursor if cursor is not None else max(end, since or 0)
    return result


async def _stop(mgr: Any, instance_id: str, slot: str) -> dict[str, Any]:
    status, payload = await peer_call(
        mgr, instance_id, "POST", f"api/chat/slots/{quote(slot, safe='')}/stop", body={}
    )
    if not 200 <= status < 300:
        raise _peer_error(status, payload, "could not stop the crew session", crew=instance_id)
    # The crew can decline: a slot that is compacting answers 200 with
    # ``compacting`` and keeps running, so the receipt says what happened.
    compacting = isinstance(payload, dict) and payload.get("compacting") is True
    return {
        "target": slot,
        "crew": instance_id,
        "stopped": not compacting,
        "compacting": compacting,
    }


async def _forget_locked(state: "DashboardState", caller: str, instance_id: str, slot: str) -> None:
    """:func:`_forget_dispatch` under the cap lock, so no retire restore undoes it."""
    from kiro_crew.dashboard.handlers import remote_kept_closes

    async with cap_lock(state):
        _forget_dispatch(state, caller, instance_id, slot)
        await _persist(state, caller)
        await remote_kept_closes.forget(state, caller, instance_id, slot)


async def _close(
    state: "DashboardState", mgr: Any, caller: str, instance_id: str, slot: str, board: str = ""
) -> dict[str, Any]:
    """Close *slot* on its crew: closed, an error the caller reads, or a kept close.

    The record forgets the chat only on an answer that settles it: the crew closed
    it, or says it holds no such chat (``slot_not_found``). An answer that settles
    nothing because no close ran (the crew is not connected, its version cannot be
    read or differs, the reply broke off, or the crew failed on its own side) is
    kept and made again by the background puller (``remote_kept_closes``); its
    receipt says ``kept``, never ``closed``. A refusal the crew chose is raised
    and the chat stays on the record.
    """
    from kiro_crew.dashboard.handlers import remote_ingest, remote_kept_closes

    what = "could not close the crew session"
    try:
        await check_version(mgr, instance_id)
        status, payload = await peer_call(
            mgr, instance_id, "DELETE", f"api/chat/slots/{quote(slot, safe='')}"
        )
    except CrewCallError as exc:
        if exc.status < 500 and exc.code != "crew_version_mismatch":
            raise
        return await remote_kept_closes.kept_or_raise(state, caller, instance_id, slot, exc)
    gone = remote_ingest.slot_gone(status, payload)
    closed = bool(board) and (200 <= status < 300 or gone)
    if closed:
        # No pull reads a finished item again, so this write is what records the close.
        await remote_ingest.mark_slot_closed(board, instance_id, slot)
    if closed and await remote_ingest.retired_slot_state(board, instance_id, slot) == "retired":
        # A retired binding's slot is closed on its crew: its entry reads destroyed.
        await _forget_locked(state, caller, instance_id, slot)
        destroyed = await remote_ingest.mark_destroyed(state, board, instance_id, slot)
        return {"target": slot, "crew": instance_id, "closed": True, "destroyed": destroyed}
    if gone:
        # Already gone on the crew: nothing left to drive, so the record goes too.
        await _forget_locked(state, caller, instance_id, slot)
        raise _peer_error(status, payload, what, crew=instance_id)
    if status == 404:
        # A 404 that names no session is a route the answering side does not
        # serve. It says nothing about the chat, which may still be open.
        raise CrewCallError(
            502,
            "crew_peer_refused",
            f"{what}: the crew answered 404 without naming the session, so it is "
            "still listed as open",
        )
    if status >= 500:
        return await remote_kept_closes.kept_or_raise(
            state,
            caller,
            instance_id,
            slot,
            _peer_error(status, payload, what, crew=instance_id),
        )
    if not 200 <= status < 300:
        raise _peer_error(status, payload, what, crew=instance_id)
    await _forget_locked(state, caller, instance_id, slot)
    return {"target": slot, "crew": instance_id, "closed": True}


def _read_since(raw: object) -> int | None:
    if raw in (None, ""):
        return None
    try:
        since = int(str(raw))
    except ValueError:
        raise CrewCallError(400, "invalid_pagination", "since must be an integer") from None
    if since < 0:
        raise CrewCallError(400, "invalid_since", "since must be >= 0")
    return since


def _read_limit(raw: object) -> int:
    if raw in (None, ""):
        return 20
    try:
        limit = int(str(raw))
    except ValueError:
        raise CrewCallError(400, "invalid_pagination", "limit must be an integer") from None
    if not 1 <= limit <= _READ_LIMIT_MAX:
        raise CrewCallError(400, "invalid_pagination", f"limit must be 1-{_READ_LIMIT_MAX}")
    return limit


async def handle_crew_call(request: web.Request, verb: str, body: dict[str, Any]) -> web.Response:
    """Run one ``crew=`` session-control call. *body* is the JSON body (query for read).

    The caller has already passed the route's ``_require_internal``.
    """
    from kiro_crew.dashboard.handlers._shared import _read_session_key

    declared = _read_session_key(request)
    disabled = await refuse_if_disabled(declared, verb)
    if disabled is not None:
        return disabled
    # ``agent.session_control`` withdraws every session verb at once; a crew call
    # is one of them, so it honours the same switch the local verbs do.
    from kiro_crew.dashboard import session_control as sc

    if not await asyncio.to_thread(sc.session_control_enabled):
        _audit(declared, verb, "denied", error="session_control_disabled")
        return web.json_response(
            {
                "error": "session control is disabled (agent.session_control)",
                "code": "session_control_disabled",
            },
            status=403,
        )
    state: DashboardState = request.app["state"]
    crew_ref = clean_crew_ref(body.get("crew"))
    slot, limit, since, name, destroyed = "", 20, None, "", False
    try:
        caller = await authorize_remote_dispatch(
            request,
            verb,
            untied_create=verb == "create" and has_crew(body) and body.get("work_item") is None,
        )
        # The turn rule 8 just admitted, read before any peer call: the record a
        # call may leave is written for that turn or not at all.
        from kiro_crew import conductor_patrol

        dispatch_turn = conductor_patrol.dispatching_turn(
            state, session_ledger.ledger_key(declared)
        )
        if verb == "create" and not has_crew(body):
            # Wave 5: a work item with no crew is placed by the hub (RFC §2b).
            from kiro_crew.dashboard.handlers import remote_placement

            board = session_ledger.ledger_key(declared)
            result, name = await remote_placement.place(
                state, _manager(state), caller, body, board=board
            )
            _audit(declared, verb, "success", crew=result["crew"])
            result = {**result, **await _dispatch_patrol(state, board, dispatch_turn)}
            return web.json_response({**result, "crew_name": name, "placed": True})
        instance_id, name = await resolve_crew(state, body.get("crew"))
        mgr = _manager(state)
        if verb == "read":
            limit = _read_limit(body.get("limit"))
            since = _read_since(body.get("since"))
        board = session_ledger.ledger_key(declared)
        if verb != "create":
            slot, destroyed = await _fenced_target_or_item(
                state, caller, board, instance_id, body.get("target"), verb
            )
        if verb == "send":
            from kiro_crew.dashboard.handlers import remote_kept_closes

            await remote_kept_closes.refuse_send_while_closing(state, caller, instance_id, slot)
        if verb != "close":
            # A close reads the version itself: one it cannot read is a kept close.
            await check_version(mgr, instance_id)
        if verb == "create" and body.get("requires") is not None:
            from kiro_crew.dashboard.handlers import remote_placement

            await remote_placement.check_crew_requires(mgr, instance_id, name, body["requires"])
        if verb == "create" and body.get("work_item") is not None:
            # Counted in flight so a placement running meanwhile sees it (wave 5).
            from kiro_crew.dashboard.handlers import remote_placement

            async with remote_placement.holding(state, instance_id):
                result = await _create(state, mgr, caller, instance_id, body, board=board)
        elif verb == "create":
            result = await _create(state, mgr, caller, instance_id, body, board=board)
        elif verb == "send":
            result = await _send(mgr, instance_id, slot, body)
        elif verb == "read":
            result = await _read(mgr, instance_id, slot, limit, since)
        elif verb == "stop":
            result = await _stop(mgr, instance_id, slot)
        elif verb == "close" and destroyed:
            # This hub closed that chat on its crew and recorded it: nothing to send.
            result = {"target": slot, "crew": instance_id, "closed": True, "destroyed": True}
        elif verb == "close":
            result = await _close(state, mgr, caller, instance_id, slot, board)
        else:  # pragma: no cover - the routes pass a literal from CREW_VERBS
            raise CrewCallError(400, "crew_verb_unknown", "unknown crew verb")
    except CrewCallError as exc:
        _audit(
            declared,
            verb,
            "denied" if exc.status < 500 else "failure",
            crew=crew_ref,
            error=exc.code,
        )
        return _response(exc)
    if result.get("kept") is True:
        # Not closed: the hub holds the close and makes it again (202, no ``code``).
        _audit(declared, verb, "failure", crew=instance_id, error=str(result.get("why_code")))
        return web.json_response({**result, "crew_name": name}, status=202)
    _audit(declared, verb, "success", crew=instance_id)
    if verb == "create":
        result = {**result, **await _dispatch_patrol(state, board, dispatch_turn)}
    else:
        # No dispatch, so no patrol is armed: the record only, under the fixed
        # patrol the chat already runs, and only on a turn the owner sent.
        await conductor_patrol.record_crew_call(state, board, dispatch_turn)
    return web.json_response({**result, "crew_name": name})
