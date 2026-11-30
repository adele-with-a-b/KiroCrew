"""A default patrol the gateway stood down for failing turns comes back by itself.

In an outage every model call fails, so a conductor's default patrol reaches one of
the two failure stand-downs and stops. A turn that completes on the slot restarts it
(``timers.notify_cycle_landed``), but a conductor whose only turns were that patrol's
wakes gets no such turn: its workers report to a ledger nobody reads until a person
writes in the chat. This module is the restart that needs no turn.

What it restarts, and nothing else:

* a loop stopped for a failure stand-down (``FAILURE_STANDDOWN_REASONS``). A person's
  pause records ``manual`` even over a stand-down, a spent bound and a finished
  subject carry their own reasons, and none of those is in the set;
* that still carries exactly the gateway's fixed default patrol
  (``conductor_patrol.is_fixed_patrol_payload``): the tag, the shipped text, the
  ledger watch, gated, no judge and no banner. A loop an agent wrote is never
  restarted here;
* whose ledger still has open items, read at the moment of the restart.

The restart is the writer every other resume uses, ``update(active=True)`` under the
stand-down precondition, so the row keeps its id and with it whatever the trust
record holds for it. Nothing here arms a new loop or writes a trust record.

It does not spin while the outage lasts. The first restart waits
``RETRY_BASE_SECS`` after the stand-down is first seen; each stand-down after a
restart doubles the wait, up to ``RETRY_MAX_SECS``. A restarted patrol is on
probation: its streak is set one short of the stand-down threshold, so ONE failed
cycle stops it again instead of five. A turn that lands clears the streak
(``notify_cycle_landed``) and the wait starts over at the base.

The waits live in memory. After a gateway restart a patrol read back stood down
waits the base again, which is the slow direction.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.autonudge_service.model import (
    _CONSECUTIVE_FAILURE_STANDDOWN_AFTER,
    _START_FAILURE_STANDDOWN_AFTER,
    SESSION_START_FAILURE_REASON,
    NudgeAdmissionRefused,
    NudgeLoop,
)
from kiro_crew.autonudge_service.timers import _stood_down_for_failures

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

#: The wait before the first restart of a stood-down default patrol, and the unit the
#: wait doubles from. Three patrol intervals: long enough that a blip which stood the
#: patrol down has either passed or is an outage.
RETRY_BASE_SECS = 900
#: The longest wait between two restarts, however long the outage lasts.
RETRY_MAX_SECS = 3600


@dataclass
class _Retry:
    """One stood-down patrol's place in the retry schedule."""

    #: Restarts already made since a turn last landed on the patrol's slot.
    restarts: int
    #: The clock reading before which no restart is tried.
    due: float
    #: Set while the patrol runs after a restart, so the stand-down that follows is
    #: seen as a new one and its wait is counted from that moment.
    running: bool = False


#: ``service -> {loop id -> _Retry}``. Keyed weakly so a service a test dropped takes
#: its schedule with it; never persisted (module docstring).
_SCHEDULES: "weakref.WeakKeyDictionary[Any, dict[str, _Retry]]" = weakref.WeakKeyDictionary()
#: ``service -> the pass still running``, so one slow ledger read cannot stack passes.
_RUNNING: "weakref.WeakKeyDictionary[Any, asyncio.Task[list[str]]]" = weakref.WeakKeyDictionary()


def retry_wait_secs(restarts: int) -> int:
    """The wait before the next restart, after *restarts* restarts in this outage."""
    return int(min(RETRY_BASE_SECS * (2 ** min(max(restarts, 0), 16)), RETRY_MAX_SECS))


def _is_stood_down_default_patrol(loop: NudgeLoop) -> bool:
    from kiro_crew import conductor_patrol

    return _stood_down_for_failures(loop) and conductor_patrol.is_fixed_patrol_payload(loop)


def _schedule(svc: AutoNudgeService) -> dict[str, _Retry]:
    schedule = _SCHEDULES.get(svc)
    if schedule is None:
        schedule = _SCHEDULES[svc] = {}
    return schedule


def due_patrols(svc: AutoNudgeService, now: float) -> list[NudgeLoop]:
    """The stood-down default patrols whose wait has run out at *now*.

    Synchronous and cheap: the reconciler calls it on every beat. It also keeps the
    schedule: a patrol first seen stood down starts its base wait, and an entry is
    dropped once its loop is gone, is stopped for anything else (a person's pause
    included), or is running with no failure streak, which is what a landed turn
    leaves.
    """
    schedule = _schedule(svc)
    for loop_id in list(schedule):
        loop = svc._loops.get(loop_id)
        if loop is None:
            del schedule[loop_id]
        elif loop.active:
            if not (loop.consecutive_failed_cycles or loop.consecutive_start_failures):
                del schedule[loop_id]
            else:
                schedule[loop_id].running = True
        elif not _is_stood_down_default_patrol(loop):
            del schedule[loop_id]
    due: list[NudgeLoop] = []
    for loop in list(svc._loops.values()):
        if not _is_stood_down_default_patrol(loop):
            continue
        entry = schedule.get(loop.id)
        if entry is None:
            schedule[loop.id] = _Retry(restarts=0, due=now + retry_wait_secs(0))
        elif entry.running:
            # Stood down again after a restart: the doubled wait starts now, however
            # long the restarted patrol ran quiet before its one failed cycle.
            entry.running = False
            entry.due = now + retry_wait_secs(entry.restarts)
        elif now >= entry.due:
            due.append(loop)
    return due


async def _has_open_items(slot_key: str) -> bool | None:
    """Whether the ledger of *slot_key* has open items; ``None`` when it cannot be read."""
    from kiro_crew.autonudge_service import firing

    try:
        return bool(
            await asyncio.get_running_loop().run_in_executor(
                None, firing._ledger_has_open_items, slot_key
            )
        )
    except Exception:  # noqa: BLE001 - an unreadable ledger restarts nothing
        logger.debug("AutoNudge: ledger of %s unreadable for a patrol restart", slot_key)
        return None


async def retry_stood_down_patrols(svc: AutoNudgeService, *, now: float | None = None) -> list[str]:
    """Restart each stood-down default patrol whose wait has run out; answer their ids.

    *now* is the schedule's clock reading (``time.monotonic()`` when omitted), passed
    in by tests. A patrol with no open item is left stopped and looked at again a base
    wait later, with no restart counted. A restart that the service declines (a pause
    that got to the lock first, a shutdown) counts as one and is not repeated before
    the next wait.
    """
    clock = time.monotonic() if now is None else now
    restarted: list[str] = []
    for loop in due_patrols(svc, clock):
        entry = _schedule(svc).get(loop.id)
        if entry is None:
            continue
        has_open = await _has_open_items(loop.slot_key)
        # Read again: the ledger read left the event loop, and a pause, a removal or
        # a completed turn's own restart may have landed meanwhile.
        if svc._loops.get(loop.id) is not loop or not _is_stood_down_default_patrol(loop):
            continue
        if not has_open:
            entry.due = clock + retry_wait_secs(0)
            continue
        stood_down_for = loop.stopped_reason
        entry.restarts += 1
        entry.due = clock + retry_wait_secs(entry.restarts)
        try:
            resumed = await svc.update(
                loop.id, active=True, precondition=_is_stood_down_default_patrol
            )
        except NudgeAdmissionRefused as exc:
            logger.debug("AutoNudge: default patrol %s not restarted: %s", loop.id, exc)
            continue
        except Exception:  # noqa: BLE001 - one patrol's failed write must not end the pass
            logger.warning(
                "AutoNudge: default patrol %s could not be restarted after its %s "
                "stand-down; it stays stopped until the next retry",
                loop.id,
                stood_down_for,
                exc_info=True,
            )
            continue
        if resumed is None or not resumed.active:
            continue
        # Probation: the revival cleared both streaks, which would buy five more
        # failing turns in an outage that has not ended. One short of the threshold
        # that stopped it, so one failed cycle stops it again and a landed turn
        # clears it. Lock-free with a detached write, as ``notify_cycle_start_failed``
        # records its own streak: a lost write only costs extra failing turns.
        if stood_down_for == SESSION_START_FAILURE_REASON:
            resumed.consecutive_start_failures = _START_FAILURE_STANDDOWN_AFTER - 1
        else:
            resumed.consecutive_failed_cycles = _CONSECUTIVE_FAILURE_STANDDOWN_AFTER - 1
        svc._persist_soon()
        entry.running = True
        restarted.append(loop.id)
        logger.warning(
            "AutoNudge: default patrol %s on slot %s restarted after its %s stand-down "
            "(restart %d, open ledger items); one failed cycle stands it down again, "
            "and the next restart waits %ds",
            loop.id,
            loop.slot_key,
            stood_down_for,
            entry.restarts,
            retry_wait_secs(entry.restarts),
        )
    return restarted


def schedule_pass(svc: AutoNudgeService, *, now: float | None = None) -> None:
    """Start one detached retry pass when a patrol is due. Never raises.

    Called on the reconciler's beat, which is synchronous and must not wait on a
    ledger read or a store write. The pass is supervised through ``_inflight_adds``
    like every other detached mutation, and a pass still running is not doubled.
    """
    try:
        running = _RUNNING.get(svc)
        if running is not None and not running.done():
            return
        clock = time.monotonic() if now is None else now
        if not due_patrols(svc, clock):
            return
        task = asyncio.get_running_loop().create_task(retry_stood_down_patrols(svc, now=clock))
    except Exception:  # noqa: BLE001 - the reconciler's beat must survive this
        logger.exception("AutoNudge: stood-down patrol retry could not be scheduled")
        return
    _RUNNING[svc] = task
    svc._inflight_adds.add(task)

    def _finish(t: "asyncio.Task[list[str]]") -> None:
        svc._inflight_adds.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.warning("AutoNudge: stood-down patrol retry pass failed", exc_info=t.exception())

    task.add_done_callback(_finish)
