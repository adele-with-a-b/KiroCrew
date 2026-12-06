"""The owed work-ledger wake: stored until it is delivered.

A work-ledger wake is raised by a tick and carried to delivery on an in-memory
claim. That claim is released by every cancel (``timers._cancel_timer``) and by the
process ending, while the item's wake token is already spent in the rate file -- so
a wake raised while the conductor's owner was mid-turn was LOST the moment the owner
typed again or the service restarted, and no later probe raised it a second time.

This module is the durable half of that claim: one store and its re-take. The gate
owns when they are called (:func:`store`, before the fire it is about to request;
:func:`retake`, before it fires a stored one), and ``firing`` owns the place a
stored wake is discharged -- where a claimed wake is confirmed DELIVERED, in the
write that charges the cycle. Nothing else drops one but a retarget or a removal of
its loop, which take the watch state with them, and a load that finds the stored
value not text or past the delivered-text bound (``MonitorState``; :func:`store`
cuts at that bound, so only a corrupt or hand-edited record reaches it): not its
age and not what its items did since. The work-ledger probe dedupes on its seen
token with no clock, so nothing re-raises a charged report later, and a stored wake
is the only copy of that news. So a delivered wake can name an item that has closed
or reported again since; the turn it buys acts as the wake's own footer tells it
(``ledger_wake.WAKE_READ_POINTER``): for a ``done`` it calls ``accept_eval``, which
skips an item that is no longer open and done, and otherwise it reads the ledger
before it acts.

Kept out of ``gate`` because the gate is the file every monitor change contends
for, and the lock-step it needs here is two functions with one caller each.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from kiro_crew import probes
from kiro_crew.monitoring.models import MonitorState

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService
    from kiro_crew.autonudge_service.model import NudgeLoop

# The service's own logger, as everywhere else in this package.
logger = logging.getLogger("kiro_crew.autonudge")


def is_owed(loop: "NudgeLoop") -> bool:
    """Whether *loop*'s watch state holds a work-ledger wake no turn has delivered.

    In the STORE rather than in the claim set, which is what makes it readable after
    a cancelled timer and after a restart. An owed wake is always delivered, so this
    is also whether the next tick fires it (:func:`retake`).
    """
    monitor = loop.monitor
    return monitor is not None and monitor.kind == probes.WORK_LEDGER and bool(monitor.owed_wake)


async def store(svc: "AutoNudgeService", loop: "NudgeLoop", monitor: MonitorState) -> None:
    """Record the wake text *loop* owes beside its watch state, durably.

    The AWAITED snapshot write, not ``_persist_soon``: the case this protects
    against is the process ending before the turn lands, and a scheduled write does
    not survive it. That is the argument ``poll_in_flight`` already makes for its own
    marker, and this is the same write.

    ``_write_monitor_snapshot_locked``, like that marker, rather than
    ``_persist_locked``: that one releases ``_lock`` on cancellation mid-write, so a
    pause or a retarget could be overwritten by a stale snapshot.

    A write that fails CLEARS the pair instead of leaving half a truth standing: the
    live claim still delivers this wake inside this process, and a field that says
    "stored" when the disk does not would make the next save write it unannounced.
    Logged at WARNING with the item ids.
    """
    from kiro_crew import ledger_wake

    briefs = svc._pending_monitor_wake.get(loop.id, "")
    # Bounded here as well as on load, so the store never holds more than the text a
    # turn would carry; a longer body is a kernel or probe defect, and its tail is
    # what the delivered turn loses too.
    monitor.owed_wake = briefs[: ledger_wake.MAX_WAKE_BRIEF_CHARS]
    monitor.owed_wake_at = time.time()
    try:
        async with svc._lock:
            await svc._write_monitor_snapshot_locked()
    except Exception:
        monitor.owed_wake = ""
        monitor.owed_wake_at = 0.0
        logger.warning(
            "AutoNudge: could not store loop %s's owed wake for items %s -- it is "
            "deliverable in this process only, so a restart before the turn lands loses it",
            loop.id,
            ledger_wake.wake_brief_item_ids(briefs),
            exc_info=True,
        )


def retake(svc: "AutoNudgeService", loop: "NudgeLoop", monitor: MonitorState) -> bool:
    """Re-take the claim from a stored wake and say the tick must fire it.

    True: the claim holds the stored text again and the caller fires WITHOUT
    observing, for the reason ``floor_fire_pending`` fires unobserved and one more:
    the item's wake token is already spent, so a fresh probe reads the ledger as
    calm and would bury the news for good. Re-taking is needed because a restart
    empties the claim set and a cancelled timer drops its entry, while the stored
    field survives both; it is the same text, so re-taking is idempotent. Delivery
    clears the field in the write that charges the cycle, so a refusal leaves it
    owed and the next tick comes back here. Nothing here tests the wake's items:
    it is delivered whole whatever they did since it was stored.

    False: nothing is owed after all, and the caller goes on as on any tick.

    When a floor debt is owed as well it is left standing and costs one more turn
    on a later tick, the cheap way round: the news goes first.
    """
    if not monitor.owed_wake:
        return False
    svc._pending_monitor_wake.setdefault(loop.id, monitor.owed_wake)
    logger.info(
        "AutoNudge: loop %s still owes a work-ledger wake -- delivering it rather "
        "than re-observing a ledger whose token is already spent",
        loop.id,
    )
    return True
