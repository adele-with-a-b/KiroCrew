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
   first leaves the loop paused.
5. Arms the default patrol through ``conductor_patrol.hand_back``: the fixed text,
   watch and bounds, as an outside arm, create-only. No trust record is written.

What the new patrol's wakes may do is not decided here. The owner-dispatch record is
keyed by loop id, the new patrol is a new loop, and the record's two writers are the
dispatch routes; the reply says so.

Reached from ``session_directive_apply`` for the ``monitor_update`` directive. It
reads the monitor owner's helpers through that module at call time, so a patch on the
facade reaches the code that runs here.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew import conductor_patrol
from kiro_crew.dashboard import session_directive_apply_monitor as _monitor
from kiro_crew.dashboard import session_directive_apply_outcome as _outcome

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

#: ``REASON_*`` token from ``hand_back_refusal`` -> what the caller is told.
_REFUSALS: dict[str, str] = {
    conductor_patrol.REASON_DISABLED: "auto-nudge is disabled on this host.",
    conductor_patrol.REASON_CANNOT_HOST: "this session cannot host a loop." + _LEFT_ALONE,
    conductor_patrol.REASON_NO_LEDGER: (
        "you hold no work ledger, so a work-ledger patrol would have nothing to read." + _LEFT_ALONE
    ),
    conductor_patrol.REASON_OUTSIDE_ARM: (
        "on a crew or crewmate thread the gateway arms its default patrol only from a "
        "dispatch it can attest. On a crewmate thread, stop your loop with "
        "autonudge_stop; your next work_ledger_record action=bind then arms the "
        "default patrol." + _LEFT_ALONE
    ),
}


class HandBackLeftNoLoop(_outcome._DirectiveDenied):
    """The arm failed, so no loop runs on the session. The dispatcher opens the
    notice of a denial that carries ``notice_prefix`` with those words."""

    notice_prefix = NO_LOOP_NOTICE_PREFIX


def _denied(text: str) -> Exception:
    return _outcome._DirectiveDenied(NOT_RESTORED + text)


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
        raise _denied(_REFUSALS[conductor_patrol.REASON_DISABLED])
    binding = _monitor._binding(session_key)
    if not binding:
        raise _denied("monitor_update is not supported from this session type.")
    if not own_turn:
        raise _denied(
            "this turn was not started by a person in this session or by this "
            "session's own loop, so it may not give the session's loop up." + _LEFT_ALONE
        )
    conductor_key = session_ledger.ledger_key(session_key)
    if conductor_patrol.nudge_slot_for(state, conductor_key) != binding:
        raise _denied(_REFUSALS[conductor_patrol.REASON_CANNOT_HOST])
    has_ledger = await holds_ledger(conductor_key)
    refusal = conductor_patrol.hand_back_refusal(state, conductor_key, has_ledger=has_ledger)
    if refusal is not None:
        raise _denied(_REFUSALS.get(refusal, f"the default patrol cannot be armed ({refusal})."))

    loop = svc.get_by_slot(binding)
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
        if _monitor._keeps_stopped_loop(slot, binding):
            raise _denied(
                "this chat keeps its stopped loop as a finish record for the app that "
                "drives it, so its loop cannot be replaced." + _LEFT_ALONE
            )
        # The loop was read lock-free, so a pause that was already waiting on the
        # lock lands before the removal. The removal re-reads the row inside its own
        # lock hold and goes ahead only while the loop still runs.
        stopped_meanwhile: list[bool] = []

        def _still_active(row: Any) -> bool:
            if getattr(row, "active", False) is True:
                return True
            stopped_meanwhile.append(True)
            return False

        # The one stop implementation, with the wake's own identity: a stale wake
        # cannot end a loop a person armed after it, nor one a person paused.
        try:
            await _monitor._stop_resolved_loop(
                slot,
                svc,
                binding,
                loop,
                {"reason": HAND_BACK_STOP_DETAIL},
                wake_loop_id=wake_loop_id,
                precondition=_still_active,
            )
        except _outcome._DirectiveDenied:
            if stopped_meanwhile:
                raise _denied(
                    "this session's loop was paused or stopped while the hand-back "
                    "was waiting, and a hand-back replaces only a loop that runs." + _LEFT_ALONE
                ) from None
            raise
        removed = str(loop.id)
    elif loop is not None and not _monitor._system_stopped(loop):
        raise _denied(
            "a person stopped this session's loop, and a hand-back never restarts or "
            "replaces a loop a person stopped. They can resume or clear it from the "
            "goal popover."
        )

    outcome, reason = await conductor_patrol.hand_back(state, conductor_key, has_ledger=True)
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
        raise HandBackLeftNoLoop(
            NOT_RESTORED
            + f"the default patrol was not armed ({outcome}: {reason})."
            + (
                f" Your own loop {removed} was already removed, so NO loop runs on this "
                "session now: your next work_ledger_record action=bind or session_create "
                "arms the default patrol."
                if removed
                else ""
            )
        )
    interval = _outcome._describe_interval(int(getattr(armed, "idle_secs", 0) or 0))
    first_wake = _outcome._describe_next_wake(armed)
    _outcome._surface_arm_success(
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
