"""The owed work-ledger wake: stored until it is delivered, or until its news moved on.

A work-ledger wake is raised by a tick and carried to delivery on an in-memory
claim. That claim is released by every cancel (``timers._cancel_timer``) and by the
process ending, while the item's wake token is already spent in the rate file -- so
a wake raised while the conductor's owner was mid-turn was LOST the moment the owner
typed again or the service restarted, and no later probe raised it a second time.

This module is the durable half of that claim: one store, one drop rule. The gate
owns when they are called (:func:`store`, before the fire it is about to request;
:func:`retake`, before it fires a stored one), and ``firing`` owns the place a
stored wake is discharged -- where a claimed wake is confirmed DELIVERED, in the
write that charges the cycle. Age alone never drops one: the work-ledger probe
dedupes on its seen token with no clock, so nothing re-raises a charged report
later, and a stored wake is the only copy of that news however old it is.

Kept out of ``gate`` because the gate is the file every monitor change contends
for, and the lock-step it needs here is two functions with one caller each.
"""

from __future__ import annotations

import asyncio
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
    a cancelled timer and after a restart. Whether it is still DELIVERABLE is
    :func:`retake`'s question, not this one: that test reads the ledger, and both
    callers here (the turn-end retry, the memory hold) answer on the event loop.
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
    Logged at WARNING with the item ids, since those items are still open.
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


async def retake(svc: "AutoNudgeService", loop: "NudgeLoop", monitor: MonitorState) -> bool:
    """Re-take the claim from a stored wake and say the tick must fire, or drop it.

    True: the claim holds the stored text again and the caller fires WITHOUT
    observing, for the reason ``floor_fire_pending`` fires unobserved and one more:
    the item's wake token is already spent, so a fresh probe reads the ledger as
    calm and would bury the news for good. Re-taking is needed because a restart
    empties the claim set and a cancelled timer drops its entry, while the stored
    field survives both; it is the same text, so re-taking is idempotent. Delivery
    clears the field in the write that charges the cycle, so a refusal leaves it
    owed and the next tick comes back here -- ended by delivery or by the news
    moving on (:func:`_still_open_if_moved_on`), never by age or a fresh observation.

    False: every item the wake names has moved on, so it is DROPPED, claim and
    field together; the caller observes as on any tick. The clear rides the
    debounced write, since losing it only means the next tick drops the same wake
    again. A drop that names an item still OPEN is logged at WARNING with its ids.

    When a floor debt is owed as well it is left standing and costs one more turn
    on a later tick, the cheap way round: the news goes first.
    """
    still_open = await _still_open_if_moved_on(monitor)
    if still_open is not None:
        monitor_owed_at = monitor.owed_wake_at
        monitor.owed_wake = ""
        monitor.owed_wake_at = 0.0
        svc._pending_monitor_wake.pop(loop.id, None)
        svc._persist_soon()
        if still_open:
            logger.warning(
                "AutoNudge: dropped loop %s's owed work-ledger wake, owed since %s -- "
                "items %s are still open but each reported another status since",
                loop.id,
                monitor_owed_at,
                still_open,
            )
        else:
            logger.info(
                "AutoNudge: dropped loop %s's owed work-ledger wake -- every item it "
                "named has closed",
                loop.id,
            )
        return False
    svc._pending_monitor_wake.setdefault(loop.id, monitor.owed_wake)
    logger.info(
        "AutoNudge: loop %s still owes a work-ledger wake -- delivering it rather "
        "than re-observing a ledger whose token is already spent",
        loop.id,
    )
    return True


async def _still_open_if_moved_on(monitor: MonitorState) -> list[str] | None:
    """``None`` while the stored wake is still news; else the named items still open.

    The ONE drop rule, and it takes positive evidence that the news moved on: every
    item the wake names is CLOSED, or reports another status than the one its
    report brief carried (``probes.work_ledger.items_moved_on``, one item read
    each). Age is not a reason: ``owed_wake_at`` is kept for the log only.

    A brief naming no item at all, an item that cannot be read, and a read that
    raises all answer ``None``, so doubt DELIVERS. Dropping news is the loss no
    amount of waiting recovers; one surplus turn is.
    """
    from kiro_crew import ledger_wake

    item_ids = ledger_wake.wake_brief_item_ids(monitor.owed_wake)
    if not item_ids:
        return None
    statuses = ledger_wake.wake_brief_statuses(monitor.owed_wake)
    conductor_key = monitor.target
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: _items_moved_on(conductor_key, item_ids, statuses)
    )


def _items_moved_on(
    conductor_key: str, item_ids: list[str], statuses: dict[str, str | None]
) -> list[str] | None:
    """:func:`_still_open_if_moved_on`'s read. Blocking: called off the event loop.

    Read through the work-ledger probe, the store's in-process seam for watches,
    deferred for the reason ``probes.build`` defers it: the ledger subsystem belongs
    off every gateway's import path.
    """
    from kiro_crew.probes.work_ledger import items_moved_on

    return items_moved_on(conductor_key, item_ids, statuses)
