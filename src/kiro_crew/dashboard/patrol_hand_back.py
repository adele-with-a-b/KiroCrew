"""Hand a session's own loop back to the gateway's default patrol, in one call.

A conductor that armed its own ``monitor_start`` loop replaced the gateway's default
patrol with it. Its own loop is not the fixed patrol, so the remote-dispatch routes
refuse ``crew=`` on its wakes (``conductor_patrol.is_fixed_patrol_payload``), and the
only way back was to stop the loop and wait for the next bind. ``monitor_update`` with
``default_patrol=true`` is that way back as one request, which a loop's own wake can
make with nobody at the keyboard.

What the applier does, in order, and why each step is where it is:

1. Refuses a turn that is not the session's own (a cron injection, an app-driven
   turn, a sub-agent sharing the slot): the request removes a loop, and only the
   session that runs the loop may give it up.
2. Reads whether the default patrol could be armed at all
   (``conductor_patrol.hand_back_refusal``) BEFORE anything is removed, so a
   hand-back that cannot finish leaves the loop it found.
3. Refuses a loop a person stopped. A stopped row that is not on the system-stop
   allowlist is a person's (``_stopped_row_is_replaceable``, the split every re-arm
   uses), and the hand-back stores no marker of its own that could say otherwise: an
   agent's hand-back never leaves a stopped row behind, so there is nothing for an
   agent to forge.
4. Removes the session's own ACTIVE prompt loop through the one stop implementation
   an agent's own ``autonudge_stop`` uses, with the same stale-wake guard. The loop
   was read lock-free in step 3, so the removal goes ahead only while the live row
   still runs inside the lock hold that removes it: a pause that reached the lock
   first leaves the loop paused. On a wake, the wake's own loop must still be there:
   one a person's Stop removed after the dispatcher's check (during the ledger read,
   or while the removal waited on the lock) ends the hand-back with nothing armed,
   because a check-in a person stopped never comes back by itself.
5. Arms the default patrol through ``conductor_patrol.hand_back``: the fixed text,
   watch and bounds, as an outside arm, create-only. No trust record is written. On a
   wake whose loop the gateway stopped, step 4 removed nothing and the arm itself
   replaces that row, so the arm carries the wake's identity to the service's add
   (``_apply._WakeArmGuard``), which takes it under the lock that writes: a person's
   Delete or pause during the arm's awaits leaves nothing armed.

What the new patrol's wakes may do is not decided here. The owner-dispatch record is
keyed by loop id, the new patrol is a new loop, and the record's two writers are the
dispatch routes; the reply says so.

Reached from ``session_directive_apply`` for the ``monitor_update`` directive. It
is outside that family, so it reads the owners' helpers through the facade at call
time (``_apply.<name>``) and imports no owner: a patch on the facade reaches the
code that runs here.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew import conductor_patrol
from kiro_crew.autonudge_service.model import SERVICE_STARTING_MESSAGE
from kiro_crew.dashboard import session_directive_apply as _apply

logger = logging.getLogger("kiro_crew.dashboard.session_directive_apply")

#: Opens every refusal, so the notice row and the model read the same first words.
NOT_RESTORED = "Default patrol NOT restored: "

#: The stop detail the removed loop's WARNING stop line carries.
HAND_BACK_STOP_DETAIL = "handed back to the gateway's default patrol"

_LEFT_ALONE = " Your loop was left as it is."

#: Opens the transcript notice when the arm failed, in place of the revision
#: wording. A refused revision leaves a loop running with its previous instruction;
#: a hand-back whose arm failed leaves none, so its notice opens with that.
NO_LOOP_NOTICE_PREFIX = "⚠️ Default patrol NOT armed — no loop runs on this session now: "

#: Opens the notice when the arm failed because another loop was armed on the session
#: after the removal: that loop runs, so "no loop runs" would be untrue.
OTHER_LOOP_NOTICE_PREFIX = "⚠️ Default patrol NOT armed — another loop runs on this session now: "

#: ``REASON_*`` token from ``hand_back_refusal`` -> what the caller is told. The
#: outside-arm refusal depends on the thread's mode (:func:`_outside_arm_refusal`).
_REFUSALS: dict[str, str] = {
    conductor_patrol.REASON_DISABLED: "auto-nudge is disabled on this host.",
    conductor_patrol.REASON_STARTING: SERVICE_STARTING_MESSAGE,
    conductor_patrol.REASON_CANNOT_HOST: "this session cannot host a loop." + _LEFT_ALONE,
    conductor_patrol.REASON_NO_LEDGER: (
        "you hold no work ledger, so a work-ledger patrol would have nothing to read." + _LEFT_ALONE
    ),
}

_CREWMATE_THREAD = (
    "on a crewmate thread the gateway arms its default patrol only from a dispatch it "
    "can attest, and a hand-back is not one. Stop your loop with autonudge_stop; your "
    "next work_ledger_record action=bind or session_create then arms the default "
    "patrol." + _LEFT_ALONE
)

_CREW_THREAD = (
    "a crew thread takes no loop armed from outside it, and the gateway's default "
    "patrol is always armed from outside, so it never runs on this thread. There is no "
    "default patrol to hand back to: your own loop is this thread's patrol." + _LEFT_ALONE
)

_PERSON_STOPPED_MEANWHILE = (
    "this session's loop was paused or stopped while the hand-back was waiting, not by "
    "the gateway on its own, and a hand-back never replaces such a stop." + _LEFT_ALONE
)

_SYSTEM_STOPPED_MEANWHILE = (
    "the gateway stopped this session's loop on its own (a spent bound, a finished "
    "subject or failing turns) while the hand-back was waiting, so nothing was removed "
    "or armed. Call monitor_update with default_patrol=true again: the default patrol "
    "replaces a loop the gateway stopped."
)

_WAKE_LOOP_GONE = (
    "the loop that delivered this wake was stopped or removed before the hand-back "
    "could remove it, so this turn may not arm a loop in its place: a check-in a "
    "person stopped never comes back by itself. Nothing was armed. A new request from "
    "a person in this chat is needed to arm the default patrol."
)

#: Refuses a wake that does not name the loop that delivered it. Every wake fence here
#: keys on that id, so without it the hand-back could not tell the loop is still there.
WAKE_NAMES_NO_LOOP = (
    "this wake does not name the loop that delivered it, so the hand-back cannot check "
    "that loop is still this session's. Nothing was removed or armed. A new request from "
    "a person in this chat is needed."
)

#: ``_StopRefused.why`` -> what the caller is told when the removal was refused.
_STOP_REFUSALS: dict[str, str] = {
    "person": _PERSON_STOPPED_MEANWHILE,
    "current": (
        "another loop took this session's place while the hand-back was waiting, and "
        "the wake of a loop that is gone may not give up the loop that replaced it. That "
        "loop was left as it is. A new request from a person in this chat is needed."
    ),
    "replaced": (
        "a new loop replaced yours while the hand-back was waiting, and the new loop was "
        "left running. To hand it back, call monitor_update with default_patrol=true "
        "again."
    ),
    "not-applied": (
        "the loop service did not apply the removal (it is paused for maintenance), so "
        "nothing was removed or armed. Call monitor_update with default_patrol=true again "
        "to retry."
    ),
}


class HandBackLeftNoLoop(_apply._DirectiveDenied):
    """The arm failed, so no loop runs on the session. The dispatcher opens the
    notice of a denial that carries ``notice_prefix`` with those words."""

    notice_prefix = NO_LOOP_NOTICE_PREFIX
    line = _apply.RefusalLine.HAND_BACK_NO_LOOP


class HandBackLeftOtherLoop(_apply._DirectiveDenied):
    """The arm failed because another loop was armed after the removal; it runs."""

    notice_prefix = OTHER_LOOP_NOTICE_PREFIX
    line = _apply.RefusalLine.HAND_BACK_OTHER_LOOP


def _denied(text: str, line: _apply.RefusalLine = _apply.RefusalLine.GENERIC) -> Exception:
    return _apply._DirectiveDenied(NOT_RESTORED + text, line)


def _outside_arm_refusal(slot: Any) -> str:
    """The outside-arm refusal for the thread's mode: only a crewmate has another road."""
    return _CREW_THREAD if str(getattr(slot, "mode", "") or "") == "crew" else _CREWMATE_THREAD


async def hand_back_default_patrol(
    state: Any,
    slot: Any,
    session_key: str,
    *,
    own_turn: bool,
    wake_loop_id: str = "",
) -> str:
    """Replace this session's own loop with the gateway's default patrol.

    *own_turn* is the directive consumer's provenance mark: a turn a person started
    in this session, or the delivered wake of a loop bound to it. *wake_loop_id*
    names that loop when the turn is its wake, so the removal ends that loop and no
    other. Raises ``_DirectiveDenied`` for every refusal; the dispatcher audits it
    and surfaces it as a notice.
    """
    from kiro_crew import session_ledger
    from kiro_crew.autonudge import get_instance, is_structured_monitor_loop
    from kiro_crew.dashboard.handlers.work_ledger import holds_ledger

    svc = get_instance()
    if svc is None:
        raise _denied(
            _REFUSALS[conductor_patrol.no_service_reason()], _apply.RefusalLine.SERVICE_OFF
        )
    binding = _apply._binding(session_key)
    if not binding:
        raise _denied(
            "monitor_update is not supported from this session type.",
            _apply.RefusalLine.UNSUPPORTED,
        )
    if not own_turn:
        raise _denied(
            "this turn was not started by a person in this session or by this "
            "session's own loop, so it may not give the session's loop up." + _LEFT_ALONE,
            _apply.RefusalLine.NOT_OWN_TURN,
        )
    conductor_key = session_ledger.ledger_key(session_key)
    if conductor_patrol.nudge_slot_for(state, conductor_key) != binding:
        raise _denied(_REFUSALS[conductor_patrol.REASON_CANNOT_HOST])
    has_ledger = await holds_ledger(conductor_key)
    refusal = conductor_patrol.hand_back_refusal(state, conductor_key, has_ledger=has_ledger)
    if refusal == conductor_patrol.REASON_OUTSIDE_ARM:
        # The mode the refusal read: the same slot row, read with no await between.
        raise _denied(_outside_arm_refusal(state.get_slot(binding)))
    if refusal is not None:
        raise _denied(_REFUSALS.get(refusal, f"the default patrol cannot be armed ({refusal})."))

    loop = svc.get_by_slot(binding)
    # The dispatcher checked that the wake's loop was the session's own, but the ledger
    # read above left the event loop. A running loop goes on to the removal, whose
    # stale-wake guard takes the wake's identity again under the lock; the two roads
    # that remove nothing (an empty slot, a stopped row) are fenced here.
    if (
        wake_loop_id
        and getattr(loop, "id", "") != wake_loop_id
        and not getattr(loop, "active", False)
    ):
        raise _denied(_WAKE_LOOP_GONE)
    removed = ""
    if loop is not None and getattr(loop, "active", False):
        if conductor_patrol.is_fixed_patrol_payload(loop):
            return (
                f"The gateway's default patrol (loop {loop.id}) already runs on this "
                "session; nothing was changed."
            )
        if is_structured_monitor_loop(loop):
            raise _denied(
                "this session's loop is a structured monitor (monitor_watch), and a "
                "hand-back replaces a prompt loop only." + _LEFT_ALONE
            )
        if _apply._keeps_stopped_loop(slot, binding):
            raise _denied(
                "this chat keeps its stopped loop as a finish record for the app that "
                "drives it, so its loop cannot be replaced." + _LEFT_ALONE
            )
        # The loop was read lock-free, so a pause that was already waiting on the
        # lock lands before the removal. The removal re-reads the row inside its own
        # lock hold and goes ahead only while the loop still runs.
        stopped_meanwhile: list[str] = []
        admitted: list[bool] = []

        def _still_active(row: Any) -> bool:
            if getattr(row, "active", False) is True:
                admitted.append(True)
                return True
            stopped_meanwhile.append("system" if _apply._system_stopped(row) else "person")
            return False

        # The one stop implementation, with the wake's own identity: a stale wake
        # cannot end a loop a person armed after it, nor one a person paused.
        try:
            await _apply._stop_resolved_loop(
                slot,
                svc,
                binding,
                loop,
                {"reason": HAND_BACK_STOP_DETAIL},
                wake_loop_id=wake_loop_id,
                precondition=_still_active,
            )
        except _apply._StopRefused as exc:
            # The stop's own words name the stop; say what happened to the hand-back.
            if stopped_meanwhile:
                system = stopped_meanwhile[-1] == "system"
                raise _denied(
                    _SYSTEM_STOPPED_MEANWHILE if system else _PERSON_STOPPED_MEANWHILE
                ) from None
            raise _denied(_STOP_REFUSALS.get(exc.why, str(exc))) from None
        if wake_loop_id and not admitted:
            # The service calls the precondition only on a live row the guard
            # admitted, and every refusal raises: a stop that returned with no row
            # admitted is the guard's "gone". A person's Stop removed the wake's loop
            # while the removal waited on the lock.
            raise _denied(_WAKE_LOOP_GONE)
        removed = str(loop.id)
    elif loop is not None and not _apply._system_stopped(loop):
        raise _denied(
            "this session's loop is stopped, and not by the gateway on its own: a person "
            "paused or stopped it, this chat's own stop was kept for the app that drives "
            "it, the app that drives this chat stopped it, or its reason is one this "
            "version does not know. A hand-back never "
            "restarts or replaces such a stop. A person can resume or clear it from the "
            "goal popover."
        )

    # On a wake whose loop the gateway stopped, nothing was removed: the arm itself
    # replaces that row, so it takes the wake's identity again under the lock that
    # writes. A Delete or a pause that landed after the read above arms nothing. After
    # a removal the slot is empty and the create-only arm refuses whatever came since.
    wake_guard = _apply._WakeArmGuard(wake_loop_id) if wake_loop_id and not removed else None
    outcome, reason = await conductor_patrol.hand_back(
        state, conductor_key, has_ledger=True, precondition=wake_guard
    )
    if wake_guard is not None and wake_guard.refusal:
        raise _denied(
            _WAKE_LOOP_GONE if wake_guard.refusal == "gone" else _PERSON_STOPPED_MEANWHILE
        )
    armed = svc.get_by_slot(binding)
    if (
        armed is None
        or getattr(armed, "active", False) is not True
        or not conductor_patrol.is_fixed_patrol_payload(armed)
    ):
        logger.warning(
            "patrol hand-back on %s ended without the default patrol: %s (%s)",
            binding,
            outcome,
            reason,
        )
        not_armed = NOT_RESTORED + f"the default patrol was not armed ({outcome}: {reason})."
        if armed is not None and getattr(armed, "active", False) is True:
            if not removed and armed.id == getattr(loop, "id", None):
                # Nothing was removed, so the loop that runs is the stopped one read
                # above: it was resumed while the arm waited, and runs as it did before.
                raise _apply._DirectiveDenied(
                    not_armed + f" Your loop ({armed.id}) was resumed and runs now. To hand "
                    "it back, call monitor_update with default_patrol=true again."
                )
            # Another loop was armed between the removal and this read: it runs.
            raise HandBackLeftOtherLoop(
                not_armed
                + f" Another loop ({armed.id}) was armed on this session"
                + (f" after your own loop {removed} was removed" if removed else "")
                + ", and it runs now. To hand it back, call monitor_update with "
                "default_patrol=true again."
            )
        raise HandBackLeftNoLoop(
            not_armed
            + (
                f" Your own loop {removed} was already removed, so NO loop runs on this "
                "session now: your next work_ledger_record action=bind or session_create "
                "arms the default patrol."
                if removed
                else ""
            )
        )
    interval = _apply._describe_interval(int(getattr(armed, "idle_secs", 0) or 0))
    first_wake = _apply._describe_next_wake(armed)
    _apply._surface_arm_success(
        state,
        slot,
        f"default patrol {armed.id} · every {interval} · no cycle cap"
        + (f" · {first_wake}" if first_wake else ""),
    )
    return (
        f"The gateway's default patrol now runs on this session (loop {armed.id})"
        + (f", in place of your own loop {removed}" if removed else "")
        + ": the gateway's own text, watching your work ledger"
        + (f"; {first_wake}" if first_wake else "")
        + f". {conductor_patrol.AFTER_HAND_BACK_NOTE}"
    )
