"""The owed work-ledger wake: stored until it is delivered, dropped when it is old.

A work-ledger wake is raised by a tick and carried to delivery on an in-memory
claim. That claim is released by every cancel (``timers._cancel_timer``) and by the
process ending, while the item's wake token is already spent in the rate file -- so
a wake raised while the conductor's owner was mid-turn was LOST the moment the owner
typed again or the service restarted, and no later probe raised it a second time.

This module is the durable half of that claim: one store, one drop rule. The gate
owns when they are called (:func:`store`, before the fire it is about to request;
:func:`is_stale`, before it re-takes a stored one), and ``firing`` owns the one
place a stored wake is cleared -- where a claimed wake is confirmed DELIVERED, in
the write that charges the cycle.

Kept out of ``gate`` because the gate is the file every monitor change contends
for, and the lock-step it needs here is two functions with one caller each.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew import irq, probes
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
    :func:`is_stale`'s question, not this one: that test reads the ledger, and both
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
    live claim still delivers this wake inside this process, and a stored text whose
    time never reached disk could never be aged out of the store.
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
            "AutoNudge: could not store loop %s's owed wake -- it is deliverable in "
            "this process only, so a restart before the turn lands loses it",
            loop.id,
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
    owed and the next tick comes back here -- bounded by :func:`is_stale`, never by
    a fresh observation.

    False: the wake was stale and is DROPPED, claim and field together; the caller
    observes as on any tick. The clear rides the debounced write, since losing it
    only means the next tick drops the same wake again.

    When a floor debt is owed as well it is left standing and costs one more turn
    on a later tick, the cheap way round: the news goes first.
    """
    if await is_stale(monitor):
        monitor.owed_wake = ""
        monitor.owed_wake_at = 0.0
        svc._pending_monitor_wake.pop(loop.id, None)
        svc._persist_soon()
        logger.info(
            "AutoNudge: dropped loop %s's owed work-ledger wake -- it is past the "
            "re-alert bound or every item it named has closed",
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


async def is_stale(monitor: MonitorState) -> bool:
    """Whether a stored owed wake must be DROPPED rather than delivered.

    Two ways, and no others:

    * it is older than the kernel's own re-alert bound
      (:data:`kiro_crew.irq.DEFAULT_REALERT_SECS`, six hours). Past that the kernel
      would re-assert a live condition itself, so a stored wake older than the bound
      can only be news about a state that has already moved on, and a two-day-old
      wake must not arrive as if a worker had just reported;
    * every item it names has since CLOSED. The turn it would buy could only say
      that finished work finished.

    The age is checked first because it costs no read. The closed test is positive
    evidence only (``probes.work_ledger.every_item_closed``): a brief naming no item
    at all, an item that cannot be read, and a read that raises all answer "not
    stale", so doubt DELIVERS. Dropping news is the loss no amount of waiting
    recovers; one surplus turn is.
    """
    from kiro_crew import ledger_wake

    if monitor.owed_wake_at <= 0:
        return True
    if time.time() - monitor.owed_wake_at >= irq.DEFAULT_REALERT_SECS:
        return True
    item_ids = ledger_wake.wake_brief_item_ids(monitor.owed_wake)
    if not item_ids:
        return False
    conductor_key = monitor.target
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: _every_item_closed(conductor_key, item_ids)
    )


def _every_item_closed(conductor_key: str, item_ids: list[str]) -> bool:
    """Whether every named item reads closed. Blocking: called off the event loop.

    Read through the work-ledger probe, the store's in-process seam for watches,
    deferred for the reason ``probes.build`` defers it: the ledger subsystem belongs
    off every gateway's import path.
    """
    from kiro_crew.probes.work_ledger import every_item_closed

    return every_item_closed(conductor_key, item_ids)
