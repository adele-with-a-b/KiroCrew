"""Server-side default patrol for a conductor that dispatched work.

A conductor hands an item to a worker with ``work_ledger_record action=bind``.
Its prompt tells it to arm a ``monitor_start`` loop on itself afterwards, but
nothing enforced that: a conductor that forgot left its workers reporting to a
ledger nobody read. Two pieces close the gap:

* :func:`ensure_patrol` -- called by the bind route after a bind commits, and by
  the ``session_create`` route after a create commits. When
  the conductor's slot has no ACTIVE loop, it arms a ``watch="work-ledger"``
  patrol through the same chokepoint an agent's own ``monitor_start`` uses
  (``autonudge_authz.authorize_and_add_nudge``). A loop the system stopped
  counts as none and is replaced; an active loop is never displaced or
  stacked; a loop a person stopped is kept and the arm is refused with
  ``user-stopped``. A refusal is logged at WARNING and never fails the bind; the shutdown refusal a dispatch racing the gateway's teardown meets is logged at DEBUG instead.
  The loop is tagged ``default_patrol``: the conductor's own later
  ``monitor_start`` replaces it rather than meeting a 409. A conductor that runs
  its own loop is told so on every dispatch reply (:data:`OWN_LOOP_NOTE`), and
  hands it back with one call (:func:`hand_back`).
* :func:`has_active_patrol` -- read by ``work_ledger_read`` to flag each open
  item ``unpatrolled`` while the conductor holds no active ``work-ledger`` watch,
  so the next turn sees it.
* :func:`arm_owed_patrols` -- called by the gateway once it publishes the loop
  service, for each dispatch answered ``autonudge-starting`` before that.

Provenance: the arm is EXTERNAL -- no ``initiator_slot_key``. The bind route
knows which session called it, not which turn: a cron injection, an app-driven
turn or a sub-agent sharing the slot sends the same ``X-Session-Key`` as the
session's own turn, and only the session-directive consumer can tell them apart.
So a crew conductor's slot refuses this arm as it refuses any outside arm; the
refusal is logged and the ``unpatrolled`` flag carries the signal.

A crewmate's (``member``) thread is the one exception, and only for this arm:
when the dispatch route ATTESTS its caller (:func:`attested_caller_slot`: the
transport vouches for the session key and the session's execution record is a
member's) and the slot is that caller's own thread, the authorizer admits this
fixed patrol and nothing else (``autonudge_authz.admits_member_default_patrol``).
A turn sharing the thread can still make the dispatch call, so the arm carries
no agent input: the message, the watch and the bounds are fixed text and numbers
authored here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: The one interval of every work-ledger patrol: this default patrol, and a loop the
#: conductor arms itself (``monitor_start`` forces it for ``watch="work-ledger"``).
#: No cycle cap: the patrol runs until every item is closed and the conductor's turn
#: is over (the gateway then ends it), or until the conductor or a person stops it. Its one bound is the runaway backstop
#: :func:`patrol_max_runtime_secs` (``rfc-permanent-patrol.md``).
PATROL_INTERVAL_SECS = 300
PATROL_MAX_CYCLES = 0


def patrol_max_runtime_secs() -> int:
    """The patrol's runtime: the operator's ``monitoring.max_runtime_secs`` ceiling.

    Read at arm time and at the member-thread admission check alike, so both agree
    whatever ceiling the operator configured (7 days as shipped).
    """
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    return runtime_ceiling_secs()


PATROL_WATCH = "work-ledger"

#: The ``caller`` this module arms under, and the only one a member slot admits
#: as an outside arm.
PATROL_CALLER = "conductor-patrol"

PATROL_MESSAGE = (
    "Conductor patrol (armed by the gateway when you dispatched work and had no "
    "active loop). Run work_ledger_read with compact=true, unless this wake names "
    "an item whose status is done. For done items call the accept_eval tool with no "
    "arguments: it reads each done item's bar from your ledger and returns the "
    "worker's report beside each verdict. Settle a pass with "
    "one write, work_ledger_record action=close state=accepted verdict=pass; "
    "record any other answer with "
    "work_ledger_record action=verdict. A done whose report says it "
    "finished a step and whose own acceptance is a later step is not a failed "
    "attempt: do not count it in fails or reject it; send it the next step with "
    "session_send with steer: true. "
    "Answer question and blocked "
    "items with session_send with steer: true. An item whose reason is approval "
    "waits on a person, and so does one whose reason is needs_human unless your "
    "own rules let you decide it. Do not answer such an item yourself: load and "
    "call work_ask_record for it, then put the question to the user in your "
    "reply, not with ask_question, which would block this turn. Ignore "
    "progress. This loop has no cycle cap; its one "
    "bound is the 7-day runaway backstop. When you close the last item, send the "
    "user one final report (what landed, what is left, links) in that turn: once "
    "every item is closed and your turn is over, the gateway ends this loop, so "
    "open the next item in that same turn to keep it. If the user says stop "
    "while items are open, send that report, then, in a later step, call "
    "autonudge_stop."
)

#: Every text the gateway has armed a default patrol with. A persisted loop keeps
#: the text it was armed with, so the fire-time check accepts each one; the old
#: text names the evaluator script, which still runs (by shell) for its reader.
SHIPPED_PATROL_MESSAGES: frozenset[str] = frozenset(
    {
        PATROL_MESSAGE,
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When you close the last item, send the "
        "user one final report (what landed, what is left, links) in that turn: once "
        "every item is closed and your turn is over, the gateway ends this loop, so "
        "open the next item in that same turn to keep it. If the user says stop "
        "while items are open, send that report, then, in a later step, call "
        "autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send with steer: true. "
        "Answer question and blocked "
        "items with session_send with steer: true. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal and nothing "
        "is queued, or the user says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal and nothing "
        "is queued, or the user says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true, unless this wake names "
        "an item whose status is done. For done items call the accept_eval tool with no "
        "arguments: it reads each done item's bar from your ledger and returns the "
        "worker's report beside each verdict. Settle a pass with "
        "one write, work_ledger_record action=close state=accepted verdict=pass; "
        "record any other answer with "
        "work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. A done whose report says it "
        "finished a step and whose own acceptance is a later step is not a failed "
        "attempt: do not count it in fails or reject it; send it the next step with "
        "session_send. "
        "Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. This loop has no cycle cap; its one "
        "bound is the 7-day runaway backstop. When every item is terminal or the user "
        "says stop, first send "
        "the user one final report (what landed, what is left, links); then, in a "
        "later step, call autonudge_stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pass the done-only "
        "accept_batch to the accept_eval tool, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. Tune this loop with "
        "monitor_update; call autonudge_stop when every item is terminal or the user "
        "says stop.",
        "Conductor patrol (armed by the gateway when you dispatched work and had no "
        "active loop). Run work_ledger_read with compact=true. For each item with status "
        "done, read its bar with a full work_ledger_read, pipe the done-only "
        "accept_batch into the goal-conductor skill's accept_eval.py, and record the "
        "answer with work_ledger_record action=verdict. Answer question and blocked "
        "items with session_send. Ignore progress. Tune this loop with "
        "monitor_update; call autonudge_stop when every item is terminal or the user "
        "says stop.",
    }
)

#: Rides the bind reply whenever no ``work-ledger`` watch is active after the
#: bind -- a refused arm (a crew/member slot), a disabled service, or a slot whose
#: one loop is stopped or watches something else -- so the conductor is told in
#: the same turn that nobody is patrolling and what to call.
ARM_YOURSELF_NOTE = (
    "No patrol runs on your session. Arm one yourself with monitor_start "
    'watch="work-ledger" before you end this turn, or your workers\' reports go unread.'
)

#: Rides a dispatch reply when the caller holds no work ledger: a work-ledger
#: watch would have nothing to read, so none is armed and the caller is told
#: what fits instead.
NO_LEDGER_NOTE = (
    "No patrol runs on your session and you hold no work ledger. Before you end "
    "this turn, arm a monitor_start loop that reads the session you opened with "
    "session_read_message, or watches the one PR you wait on."
)

#: Ends the dispatch note while the loop service is still starting, after
#: ``model.SERVICE_STARTING_MESSAGE``: a caller that stored no loop has nothing coming
#: back, and :func:`arm_owed_patrols` arms its default patrol once the service is up.
STARTING_OWED_NOTE = (
    "If this session stored none, the gateway arms its default patrol once it is up, "
    "as a bind does, though its wakes use no crew= until you dispatch again once the "
    "service is up; if monitor_inspect then shows no loop, arm one with monitor_start."
)

#: The same for a caller that holds no work ledger: nothing is owed to it.
STARTING_NO_LEDGER_NOTE = (
    "If this session stored none, nothing comes back: once monitor_inspect answers, "
    "arm one with monitor_start."
)

#: The one call that hands a session's own loop back to the gateway's default patrol
#: (``dashboard/patrol_hand_back.py``), as the replies below spell it.
HAND_BACK_CALL = "monitor_update with default_patrol=true"

#: Rides a dispatch reply and the ``monitor_start`` reply while the loop reading the
#: caller's ledger is one the caller armed itself. Such a loop is not the fixed patrol
#: (:func:`is_fixed_patrol_payload`), so the remote-dispatch routes refuse ``crew=``
#: on its wakes. The outcome line alone cannot say that: a bind answers
#: ``patrol=existing (active-work-ledger)`` for the default patrol and for the
#: caller's own loop alike. The hand-back restores the patrol and nothing more: the
#: owner-dispatch record is keyed by loop id, :func:`_record_owner_dispatch` first
#: writes it for a loop only on a turn the owner sent, and
#: ``autonudge_selfarm.record_owner_patrol`` adds nothing to a crewmate thread's grant.
OWN_LOOP_NOTE = (
    "The loop on your session is your own, not the gateway's default patrol, so "
    "calls to a second computer's workers (crew=) are refused on its wakes. To get "
    f"the default patrol back, call {HAND_BACK_CALL}. That restores the patrol but "
    "grants its wakes nothing: their leave to call a second computer's workers is "
    "first written when a turn the owner sent binds an item or opens a session while "
    "the default patrol runs, and never on a crewmate's thread."
)

#: Ends the hand-back reply. The owner-dispatch record is keyed by loop id and the
#: default patrol armed by a hand-back is a new loop, so what its wakes may do waits
#: on the same thing a first default patrol's wakes wait on.
AFTER_HAND_BACK_NOTE = (
    "Its wakes may call a second computer's workers (crew=) once the owner has sent "
    "a turn in which you bind an item or open a session, where the operator allows "
    "patrol wakes to."
)

#: Outcomes :func:`ensure_patrol` returns, surfaced on the bind reply as ``patrol``.
ARMED = "armed"
EXISTING = "existing"
REFUSED = "refused"
UNSUPPORTED = "unsupported"


def reply_line(resp: dict[str, Any]) -> str:
    """The patrol outcome a dispatch reply ends with, always present.

    A dispatch route answers ``patrol``, ``patrol_reason`` and, when no
    work-ledger watch is active afterwards or the active one is the caller's own
    loop, ``patrol_note``. A reply missing
    ``patrol`` reads ``unknown`` with the arm-yourself note, so a dispatch never
    looks patrolled when nothing says it is.
    """
    patrol = str(resp.get("patrol") or "")
    if not patrol:
        return f" patrol=unknown. {ARM_YOURSELF_NOTE}"
    reason = str(resp.get("patrol_reason") or "unspecified")
    note = str(resp.get("patrol_note") or "")
    return f" patrol={patrol} ({reason})" + (f". {note}" if note else "")


def nudge_slot_for(state: Any, conductor_key: str) -> str | None:
    """The autonudge binding key of *conductor_key*, or ``None`` if none exists.

    The ledger key is the dashboard-prefix-stripped spelling, which for a
    dashboard session IS the bare slot key loops bind to; channel keys map
    through ``autonudge.binding_key_for``. Anything else (a ``cron:`` or
    ``subagent:`` key, a slot that is gone) has no loop to arm or read.
    """
    from kiro_crew.autonudge import binding_key_for

    key = (conductor_key or "").strip()
    if not key:
        return None
    channel = binding_key_for(key)
    if channel is not None:
        return channel
    try:
        return key if state.get_slot(key) is not None else None
    except Exception:  # noqa: BLE001 - a slot-table read must not fail the caller
        logger.debug("slot lookup failed for %s", key, exc_info=True)
        return None


def is_fixed_patrol_payload(loop: Any) -> bool:
    """Whether a stored *loop* still carries exactly the fixed default patrol.

    The fire-time guard reads this before a default-patrol grant admits a wake on
    a crewmate's thread: the loop store is agent-writable, so the grant covers the
    fixed text and watch it was given for, not whatever the row holds later. Every
    field a wake's text or subject is built from must be the fixed one.
    """
    monitor = getattr(loop, "monitor", None)
    return (
        getattr(loop, "default_patrol", False) is True
        # Gated, as armed: an ungated row would hand delivery to the structured
        # monitor controller, whose envelope carries text this grant never covered.
        and getattr(loop, "gate", False) is True
        and getattr(loop, "message", None) in SHIPPED_PATROL_MESSAGES
        and not getattr(loop, "banner", "")
        and not getattr(loop, "judge", None)
        and monitor is not None
        and getattr(monitor, "kind", None) == PATROL_WATCH
        and not getattr(monitor, "wake_instructions", "")
    )


async def attested_caller_slot(request: Any, state: Any) -> str:
    """The binding key of the member thread this dispatch request comes from, or "".

    Answers non-blank only when both hold:

    * the transport attests the request's ``X-Session-Key`` (the Unix-socket peer
      check or the signed per-session token, ``member_memory_auth.session_key_is_attested``),
      read through ``member_request_scope`` -- the header alone is never enough;
    * that session's execution record names a member (``selection_kind == "member"``).

    The answer is derived from the attested session alone, not from the ledger the
    route wrote to. ``admits_member_default_patrol`` then compares it with the
    patrol's target slot, so the patrol lands only on the caller's own thread.
    Never raises: any failure is "".
    """
    try:
        from kiro_crew import session_ledger
        from kiro_crew.dashboard.handlers._shared import member_request_scope

        scope = await member_request_scope(request)
        execution = scope.execution
        if not scope.verified or not scope.session or execution is None:
            return ""
        if getattr(execution, "selection_kind", "") != "member":
            return ""
        # Derived from the ATTESTED session alone, never from *conductor_key*, so the
        # authorizer's own-thread check compares two independent values.
        return nudge_slot_for(state, session_ledger.ledger_key(scope.session)) or ""
    except Exception:  # noqa: BLE001 - an unattested caller is simply not admitted
        logger.debug("patrol caller attestation failed", exc_info=True)
        return ""


def _stopped_row_is_replaceable(loop: Any) -> bool:
    from kiro_crew.autonudge_service.model import _stopped_row_is_replaceable as replaceable

    try:
        return bool(replaceable(loop))
    except Exception:  # noqa: BLE001 - an unreadable row is evidence, not replaceable
        return False


def _loop_on(state: Any, conductor_key: str) -> tuple[Any, Any, str | None]:
    from kiro_crew.autonudge import get_instance

    svc = get_instance()
    slot = nudge_slot_for(state, conductor_key)
    if svc is None or slot is None:
        return svc, None, slot
    try:
        return svc, svc.get_by_slot(slot), slot
    except Exception:  # noqa: BLE001 - a store read must not fail the caller
        logger.debug("loop lookup failed for %s", slot, exc_info=True)
        return svc, None, slot


def has_active_patrol(state: Any, conductor_key: str) -> bool:
    """Whether the conductor's slot holds an ACTIVE ``work-ledger`` watch.

    Keyed on the watch, not on any loop: a slot holds one loop, so a conductor
    whose loop watches a pull request has nobody reading its ledger. Unreadable
    reads False.
    """
    svc, loop, _slot = _loop_on(state, conductor_key)
    if svc is None or loop is None or not getattr(loop, "active", False):
        return False
    try:
        return bool(svc._observes_work_ledger(loop))
    except Exception:  # noqa: BLE001 - a store read must not fail the caller
        logger.debug("work-ledger watch check failed for %s", conductor_key, exc_info=True)
        return False


#: Why :func:`ensure_patrol` answered what it did, surfaced as ``patrol_reason``.
REASON_NO_LOOP = "no-loop"
REASON_REPLACED = "replaced-system-stopped"
REASON_ACTIVE_LEDGER = "active-work-ledger"
REASON_ACTIVE_OTHER = "active-other-watch"
REASON_USER_STOPPED = "user-stopped"
REASON_OUTSIDE_ARM = "outside-arm-refused"
REASON_CANNOT_HOST = "session-cannot-host-loop"
REASON_ARM_FAILED = "arm-failed"
REASON_DISABLED = "autonudge-disabled"
REASON_STARTING = "autonudge-starting"
REASON_NO_LEDGER = "no-ledger"


def no_service_reason() -> str:
    """Why ``get_instance()`` is None: ``autonudge-disabled`` or ``autonudge-starting``.

    Off by the setting (``autonudge.enabled``, the switch the gateway reads before it
    builds the service), or on and not yet published: the routes answer from the
    socket bind, and the service is published only once its stored loops are
    restored, late in the gateway's start.
    """
    from kiro_crew.autonudge import enabled

    return REASON_STARTING if enabled() else REASON_DISABLED


def patrol_note(
    state: Any, conductor_key: str, reason: str, *, has_ledger: bool = True
) -> str | None:
    """The note a dispatch reply carries, or ``None`` when there is nothing to say.

    With a ledger, patrolled means an active work-ledger watch; when that watch is
    the caller's own loop and not the default patrol, the reply says so
    (:data:`OWN_LOOP_NOTE`). Without a ledger, any active loop is the patrol: it
    watches the session or PR the caller opened. While the loop service is still
    starting, no loop can be read, so the note says that instead of "no patrol runs",
    and what a caller that stored no loop gets once it is up.
    """
    if reason == REASON_STARTING:
        from kiro_crew.autonudge_service.model import SERVICE_STARTING_MESSAGE

        tail = STARTING_OWED_NOTE if has_ledger else STARTING_NO_LEDGER_NOTE
        return f"{SERVICE_STARTING_MESSAGE} {tail}"
    if not has_ledger:
        return None if reason in (REASON_ACTIVE_LEDGER, REASON_ACTIVE_OTHER) else NO_LEDGER_NOTE
    if has_active_patrol(state, conductor_key):
        return OWN_LOOP_NOTE if runs_own_loop(state, conductor_key) else None
    return ARM_YOURSELF_NOTE


def runs_own_loop(state: Any, conductor_key: str) -> bool:
    """Whether the conductor's slot holds an ACTIVE loop that is not the default patrol.

    The reading the fire path takes before it marks a wake as a patrol wake
    (:func:`is_fixed_patrol_payload`), so the note and the refusal it explains cannot
    disagree. No loop, a stopped loop and an unreadable store all read False.
    """
    _svc, loop, _slot = _loop_on(state, conductor_key)
    if loop is None or getattr(loop, "active", False) is not True:
        return False
    return not is_fixed_patrol_payload(loop)


def hand_back_refusal(state: Any, conductor_key: str, *, has_ledger: bool) -> str | None:
    """Why a hand-back to the default patrol would arm nothing, or ``None``.

    Read BEFORE the caller's own loop is removed, so a hand-back that cannot end
    with the default patrol running leaves the loop it found. The reasons are the
    ``REASON_*`` tokens :func:`ensure_patrol` answers for the same states.

    A crew or crewmate (``member``) slot is refused here: the default patrol reaches
    a crewmate's thread only through a dispatch route that attests its caller
    (:func:`attested_caller_slot`), and a hand-back is not one.
    """
    from kiro_crew.autonudge import get_instance
    from kiro_crew.autonudge_authz import _EXTERNAL_ARM_REFUSED_MODES, loop_hosting_refusal

    if get_instance() is None:
        return no_service_reason()
    slot = nudge_slot_for(state, conductor_key)
    if slot is None:
        return REASON_CANNOT_HOST
    if not has_ledger:
        return REASON_NO_LEDGER
    try:
        current = state.get_slot(slot)
    except Exception:  # noqa: BLE001 - a slot-table read must not fail the caller
        current = None
    if current is None:
        # A channel session: no slot row to read, and no crew or member mode.
        return None
    if str(getattr(current, "mode", "") or "") in _EXTERNAL_ARM_REFUSED_MODES:
        return REASON_OUTSIDE_ARM
    if loop_hosting_refusal(current):
        return REASON_CANNOT_HOST
    return None


async def hand_back(
    state: Any,
    conductor_key: str,
    *,
    has_ledger: bool,
    precondition: Callable[[Any], bool] | None = None,
) -> tuple[str, str]:
    """Arm the default patrol for a session that handed its own loop back.

    :func:`_ensure_patrol` and nothing more: the same fixed text, watch and bounds,
    through the same authorizer, as an outside arm, create-only. It attests no
    caller, writes NO owner-dispatch record and carries none over, so a hand-back
    never decides what the patrol's wakes may do; the dispatch routes stay the only
    writers of that record (:func:`ensure_patrol`, :func:`record_crew_call`). *precondition* is a wake's check of the
    slot's row, handed to the service's add (``authorize_and_add_nudge``).
    """
    return await _ensure_patrol(
        state,
        conductor_key,
        has_ledger=has_ledger,
        source="patrol-hand-back",
        precondition=precondition,
    )


def _refusal_reason(state: Any, slot: str, status: object) -> str:
    from kiro_crew.autonudge_authz import _EXTERNAL_ARM_REFUSED_MODES

    try:
        current = state.get_slot(slot)
    except Exception:  # noqa: BLE001 - a slot-table read must not fail the caller
        current = None
    if str(getattr(current, "mode", "") or "") in _EXTERNAL_ARM_REFUSED_MODES:
        return REASON_OUTSIDE_ARM
    if status == 403:
        return REASON_CANNOT_HOST
    return REASON_ARM_FAILED


#: ``turn`` of :func:`ensure_patrol` and :func:`record_crew_call` when the caller took
#: no reading at its entry: the record is judged on the slot's turn at the write.
_TURN_AT_WRITE: Any = object()


def dispatching_turn(state: Any, conductor_key: str) -> Any:
    """The running turn a dispatch request came in on, when it may write the record.

    A dispatch route reads this at its entry, before its first long await, and hands
    it to :func:`ensure_patrol` or :func:`record_crew_call`. The record is then
    written only when that same turn is still the slot's running turn at the write
    and still holds its mark, so a request that outlives its turn (a turn the person
    stopped, with the tool call still in flight) never borrows the mark of the turn
    that came after it. ``None`` when the turn holds neither the owner's mark nor the
    patrol mark, or cannot be read: no record. Never raises.
    """
    try:
        slot = nudge_slot_for(state, conductor_key)
        current = state.get_slot(slot) if slot is not None else None
    except Exception:  # noqa: BLE001 - an unreadable turn writes no record
        return None
    if current is None or (
        getattr(current, "_turn_owner_sent", False) is not True
        and getattr(current, "_turn_patrol_wake", False) is not True
    ):
        return None
    return (current, getattr(current, "task", None))


async def ensure_patrol(
    state: Any,
    conductor_key: str,
    *,
    has_ledger: bool = True,
    source: str = "work-ledger-bind",
    attested_caller: str = "",
    turn: Any = _TURN_AT_WRITE,
) -> tuple[str, str]:
    """:func:`_ensure_patrol`, then the owner-dispatch record for that patrol.

    The one arm every dispatch route runs: a ledger bind, a local create, and a
    create on another crew (``remote_dispatch_routes``). A fixed patrol the system
    stopped is replaced with its owner-dispatch grant carried to the new loop
    (*carry_grant*), so the grant lasts as long as the patrol does and not only
    until the gateway next re-arms it.

    A dispatch answered ``autonudge-starting`` with a ledger is remembered, so
    :func:`arm_owed_patrols` arms it once the loop service is published.
    """
    outcome, reason = await _ensure_patrol(
        state,
        conductor_key,
        has_ledger=has_ledger,
        source=source,
        attested_caller=attested_caller,
        carry_grant=True,
    )
    if reason == REASON_STARTING and has_ledger:
        _owe_patrol(state, conductor_key, source, attested_caller)
    if outcome in (ARMED, EXISTING):
        await _record_owner_dispatch(state, conductor_key, turn)
    return outcome, reason


#: Where the dispatches answered ``autonudge-starting`` wait: an attribute of the
#: dashboard state, so they live and die with the gateway process, as the window does.
#: Each maps the caller's key to the ``(source, attested_caller)`` its dispatch passed.
_OWED_ATTR = "_patrols_owed_once_up"
#: shortcut: a fixed cap; past it a dispatch in the window is answered the same but is
#: not remembered. Raise it if one gateway ever dispatches from more sessions than this.
_OWED_CAP = 256


def _owe_patrol(state: Any, conductor_key: str, source: str, attested_caller: str) -> None:
    """Remember that *conductor_key*'s dispatch in the start window armed nothing."""
    try:
        owed = getattr(state, _OWED_ATTR, None)
        if owed is None:
            owed = {}
            setattr(state, _OWED_ATTR, owed)
        if not isinstance(owed, dict):
            return
        if conductor_key not in owed and len(owed) >= _OWED_CAP:
            logger.warning("conductor patrol not owed to %s: the list is full", conductor_key)
            return
        owed[conductor_key] = (source, attested_caller)
    except Exception:  # noqa: BLE001 - the dispatch already committed
        logger.warning("conductor patrol not owed to %s", conductor_key, exc_info=True)


async def arm_owed_patrols(state: Any) -> list[tuple[str, str, str]]:
    """Arm the default patrol each dispatch in the start window was owed. Never raises.

    Answers ``(conductor_key, outcome, reason)`` for each one, in the order armed.

    Called once the gateway has published the loop service. Each remembered caller
    goes through :func:`_ensure_patrol`, the arm a bind runs, so every rule decides on
    the store as it is now: a loop it restored is ``existing`` and left alone, a loop a
    person stopped is kept, a session that cannot host a loop gets none, and the
    authorizer judges the slot. A loop stored when the replay began and gone at its
    caller's turn was deleted while an earlier arm awaited: it is refused
    ``user-stopped``, as a loop a person stopped is, and nothing is armed; one deleted
    during that caller's own arm is refused by the add's precondition under the lock.
    It writes no owner-dispatch record, because
    :func:`_record_owner_dispatch` reads the slot's CURRENT turn and the turn that
    dispatched may be over: the patrol's wakes are granted nothing until the owner's
    next dispatch, as after a hand-back.
    """
    armed: list[tuple[str, str, str]] = []
    owed = getattr(state, _OWED_ATTR, None)
    if not isinstance(owed, dict):
        return armed
    # Read before the first await: a later caller's row can be deleted while an
    # earlier caller's arm awaits its audit, and the bind it owes predates that Delete.
    stored = {key for key in owed if _loop_on(state, key)[1] is not None}
    while owed:
        conductor_key, (source, attested_caller) = owed.popitem()
        kept = conductor_key in stored
        if kept and _loop_on(state, conductor_key)[1] is None:
            outcome, reason = REFUSED, REASON_USER_STOPPED
        else:
            outcome, reason = await _ensure_patrol(
                state,
                conductor_key,
                source=source,
                attested_caller=attested_caller,
                # Re-taken on the live row under the store's lock, so a Delete during
                # this caller's own arm (a system-stopped row it replaces) holds too.
                precondition=(lambda row: row is not None) if kept else None,
            )
        logger.info(
            "conductor patrol owed since the start, for %s: %s (%s)", conductor_key, outcome, reason
        )
        armed.append((conductor_key, outcome, reason))
    return armed


async def record_crew_call(state: Any, conductor_key: str, turn: Any = _TURN_AT_WRITE) -> None:
    """The owner-dispatch record for a ``crew=`` call that reached another crew.

    :func:`_record_owner_dispatch` and nothing more, for the verbs that are no
    dispatch (a read, a send, a stop, a close): the owner sent the turn and the
    conductor drove another crew in it, which is the fact a create states. It arms
    no patrol, so a chat with none, or with a loop that is not the active fixed
    patrol, gets no record. Never raises.
    """
    await _record_owner_dispatch(state, conductor_key, turn)


async def _record_owner_dispatch(
    state: Any, conductor_key: str, turn: Any = _TURN_AT_WRITE
) -> None:
    """Note in the trust record that the owner dispatched under this slot's patrol.

    Only when the dispatching turn is one the owner sent, or a patrol wake that
    record already admitted, and only for an active loop that carries exactly the
    fixed patrol. The record is what the loop fire reads before it lets a wake use
    ``crew=`` (``work_ledger.remote_dispatch_patrol_wake``); the loop store alone
    is agent-writable and proves nothing. *turn* is the route's reading of
    :func:`dispatching_turn`: the write then also needs that turn to be the one
    still running. Never raises: no record is no grant.
    """
    if turn is None:
        return
    try:
        _svc, loop, slot = _loop_on(state, conductor_key)
        if loop is None or slot is None or getattr(loop, "active", False) is not True:
            return
        if not is_fixed_patrol_payload(loop):
            return
        current = state.get_slot(slot)
        from kiro_crew import autonudge_selfarm
        from kiro_crew.dashboard.handlers import remote_dispatch_lead

        # Looked up first, so nothing awaits between the turn checks below and the write.
        bot = await remote_dispatch_lead.lead_bot(state, current)
        if (
            getattr(current, "_turn_owner_sent", False) is not True
            and getattr(current, "_turn_patrol_wake", False) is not True
        ):
            return
        if turn is not _TURN_AT_WRITE and (
            current is not turn[0] or getattr(current, "task", None) is not turn[1]
        ):
            # Another turn runs on the slot now: its mark is not the dispatch's.
            return
        # A Bot's lead's record counts on another crew only when a turn the owner typed
        # wrote it while the owner lets leads use crew= (``remote_dispatch_bot_leads``).
        # A wake's write passes no mark, and the entry keeps the one it has.
        lead = bot is not None and getattr(current, "_turn_owner_sent", False) is True
        await asyncio.to_thread(
            autonudge_selfarm.record_owner_patrol, str(loop.id), slot, lead=lead
        )
    except Exception:  # noqa: BLE001 - the dispatch already committed
        logger.warning("owner-dispatch record not written for %s", conductor_key, exc_info=True)


async def _ensure_patrol(
    state: Any,
    conductor_key: str,
    *,
    has_ledger: bool = True,
    source: str = "work-ledger-bind",
    attested_caller: str = "",
    precondition: Callable[[Any], bool] | None = None,
    carry_grant: bool = False,
) -> tuple[str, str]:
    """Leave the conductor's slot with a work-ledger patrol, or say why not.

    Answers ``(outcome, reason)``: *outcome* is one of ``ARMED``, ``EXISTING``,
    ``REFUSED``, ``UNSUPPORTED`` and *reason* one of the ``REASON_*`` tokens.

    A slot holds one loop. An ACTIVE loop is left alone. An inactive loop the
    SYSTEM stopped -- its subject went terminal, a bound ran out, whoever armed
    it -- counts as no loop and is replaced, because a new bind is new work to
    patrol. An inactive loop a PERSON stopped is retained evidence and is
    refused with ``user-stopped``. The split is ``_stopped_row_is_replaceable``,
    the allowlist a directive re-arm uses, so this path cannot revive a stop a
    directive could not.

    A caller with no work ledger (*has_ledger* False, which the caller reads
    through the store's own route seam) gets nothing armed (``no-ledger``): the
    watch would read nothing and fire on its timer for a day.

    *attested_caller* is what :func:`attested_caller_slot` answered for the
    dispatch request, or "". It lets a crewmate's own thread take this patrol;
    any other slot ignores it.

    *carry_grant* (a dispatch route's arm only) names the replaced row to the
    authorizer when that row still carries the fixed patrol and the trust record
    holds an owner-dispatch grant for it. The authorizer then moves the grant
    under the record's lock; the read here only decides whether to ask.

    Never raises: every failure is logged and answered as an outcome, because
    the dispatch that called this has already committed.
    """
    try:
        svc, loop, slot = _loop_on(state, conductor_key)
        if svc is None or slot is None:
            reason = no_service_reason() if svc is None else REASON_CANNOT_HOST
            logger.warning(
                "conductor patrol not armed for %s: %s",
                conductor_key,
                {
                    REASON_DISABLED: "auto-nudge is disabled",
                    REASON_STARTING: "auto-nudge is still starting",
                }.get(reason, "session cannot host a loop"),
            )
            return UNSUPPORTED, reason
        rearm = False
        if loop is not None:
            if getattr(loop, "active", False):
                try:
                    ledger = bool(svc._observes_work_ledger(loop))
                except Exception:  # noqa: BLE001 - a store read must not fail the caller
                    ledger = False
                return EXISTING, REASON_ACTIVE_LEDGER if ledger else REASON_ACTIVE_OTHER
        if not has_ledger:
            return UNSUPPORTED, REASON_NO_LEDGER
        if loop is not None:
            if not _stopped_row_is_replaceable(loop):
                logger.warning(
                    "conductor patrol not armed for %s: its loop was stopped by a person",
                    conductor_key,
                )
                return REFUSED, REASON_USER_STOPPED
            rearm = True
        carry_from = ""
        if rearm and carry_grant and is_fixed_patrol_payload(loop):
            from kiro_crew import autonudge_selfarm

            if await asyncio.to_thread(
                autonudge_selfarm.is_recorded_owner_patrol, str(loop.id), slot
            ):
                carry_from = str(loop.id)
        from kiro_crew.autonudge import is_channel_key
        from kiro_crew.autonudge_authz import authorize_and_add_nudge
        from kiro_crew.autonudge_service.model import SERVICE_SHUTTING_DOWN_MESSAGE
        from kiro_crew.monitoring.models import MonitorCreationSurface

        _armed, error, status = await authorize_and_add_nudge(
            svc=svc,
            state=state,
            slot_key=slot,
            message=PATROL_MESSAGE,
            idle_secs=PATROL_INTERVAL_SECS,
            max_cycles=PATROL_MAX_CYCLES,
            max_runtime_secs=patrol_max_runtime_secs(),
            watch=PATROL_WATCH,
            gate=True,
            # The audit tag: which dispatch route armed this patrol.
            source=source,
            caller=PATROL_CALLER,
            # Create-only: a loop that appeared since the read above wins, and
            # nothing is ever stacked beside it. Stopped-row displacement only for
            # the system-stopped row above.
            replace_existing=False,
            replace_stopped=rearm,
            # The tag that lets the conductor's own ``monitor_start`` replace this
            # loop instead of meeting a 409 (``NudgeLoop.default_patrol``).
            default_patrol=True,
            # Admits this arm on the caller's OWN member thread only; "" (any
            # caller the route could not attest) admits nothing extra.
            attested_caller_slot_key=attested_caller,
            creation_surface=(
                MonitorCreationSurface.CHANNEL
                if is_channel_key(slot)
                else MonitorCreationSurface.DASHBOARD
            ),
            precondition=precondition,
            carry_owner_patrol_from=carry_from,
        )
    except Exception:  # noqa: BLE001 - the bind already committed
        logger.warning("conductor patrol arm failed for %s", conductor_key, exc_info=True)
        return REFUSED, REASON_ARM_FAILED
    if error is not None:
        if (
            status == 503
            and error == SERVICE_SHUTTING_DOWN_MESSAGE
            and getattr(svc, "accepting_mutations", True) is False
        ):
            # The gateway is shutting down: ``add`` returned its canonical admission
            # refusal after closure. Other 503s (audit or credential outages) remain
            # warnings even when they race the same closed-admission window.
            logger.debug(
                "conductor patrol not armed for %s: auto-nudge is shutting down", conductor_key
            )
            return REFUSED, _refusal_reason(state, slot, status)
        logger.warning(
            "conductor patrol arm refused for %s: %s [status %s]", conductor_key, error, status
        )
        return REFUSED, _refusal_reason(state, slot, status)
    logger.info("conductor patrol armed on %s", slot)
    return ARMED, REASON_REPLACED if rearm else REASON_NO_LOOP
