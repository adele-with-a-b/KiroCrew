"""Space the session starts of a gateway start one at a time, as the host allows.

After a restart every loop that came due while the gateway was down, and every
conductor's work-ledger replay, would otherwise wake in the same second. Each wake
can start a session and its MCP servers, and a conductor's wake starts its workers
too, through messages to idle workers, and the memory consolidation job starts
sessions of its own. So one :class:`BootPacer` per process
(``kiro_crew.boot_restore.pacer``) orders every start of the restore:

* ``AutoNudgeService.start()`` queues the loops due at boot, conductors' work-ledger
  replays first, and each loop's timer waits its turn (:meth:`BootPacer.wait_turn`)
  ahead of its own countdown; a loop whose first countdown ends while the restore is
  open joins the tail (``firing._timer``);
* a peer's message (``session_send``, a broadcast) to an idle chat with no live
  session is held in that chat's queue and the chat takes a turn here
  (``dashboard.boot_hold``); the message is delivered when the turn is released;
* the boot's resume of the chats a stop cut (``restart_resume``) and each memory
  consolidation pass take a turn here too.

A message a person typed never comes here: it starts at once, ahead of all of them.

The restore opens at the first :meth:`BootPacer.open_restore` (the gateway's start,
before the dashboard serves), and is open from then until the loop service says it
has queued the loops due at boot (:meth:`BootPacer.boot_queued`), even on a boot
with nothing to restore. It ends once the boot's own entries (the loops due at boot,
queued ``boot=True``, and the resumed chats, each counted from when the resume names
it, :meth:`BootPacer.expect`) have left and :data:`BOOT_RESTORE_GRACE_SECS` has
passed since the last one did; with none, at ``boot_queued``.
:data:`BOOT_RESTORE_BOUND_SECS` from the opening ends it whatever is left. The end
stops new holds only. The gap between two releases follows two readings of the
host until the bound:

* memory, the ``decision_posture`` of ``resource_status.probe`` (``ample`` /
  ``tight`` / ``critical``). Memory, not disk: what a woken session costs at start
  is memory, and a full temp disk is not freed by waiting;
* load, the 1-minute load average per CPU (``resource_status._read_load_per_cpu``);
  ``None`` where the platform has none, and memory alone decides there.

The gap is :data:`BOOT_WAKE_GAP_SECS` while memory is ``ample`` and load is below
:data:`BOOT_LOAD_PER_CPU_BUSY`; up to :data:`BOOT_WAKE_TIGHT_GAP_SECS` while memory
is ``tight`` or unreadable; up to :data:`BOOT_WAKE_LOADED_GAP_SECS` while load is at
or above it (released sooner once it falls); and memory ``critical`` holds the head
until memory reads ``ample`` again. Whatever the readings, the entry at the head is
released once it has waited :data:`BOOT_WAKE_MAX_HOLD_SECS`. An entry still queued
when the restore ends early keeps those gaps. Past the bound the readings are not
read: the rest drains :data:`BOOT_WAKE_DRAIN_GAP_SECS` apart, so entry *k* goes by
the bound plus *k* drain gaps. A held entry only waits. A waiter that is cancelled (a
user turn, a stop, a replacing arm) leaves the queue, so the entries behind it move
up. A waiter behind a head that has not moved by the bound plus
:data:`BOOT_STUCK_HEAD_SECS` drops that head from the queue: the head's own waiter,
if it has one, then returns as released, so nothing is lost, and every waiter gives
up on such a head that margin after the bound or after it began waiting, whichever is
later, for each such head.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Awaitable, Callable, Iterable

# Logged under the service's name, as every autonudge owner is.
logger = logging.getLogger("kiro_crew.autonudge")

#: Gap after a release while memory is ``ample`` and load is below the busy mark.
BOOT_WAKE_GAP_SECS = 10.0
#: Longest gap after a release while memory is ``tight`` or its posture is unknown.
BOOT_WAKE_TIGHT_GAP_SECS = 30.0
#: Load per CPU at or above which the host counts as busy.
BOOT_LOAD_PER_CPU_BUSY = 1.0
#: Longest gap after a release while the host is busy.
BOOT_WAKE_LOADED_GAP_SECS = 60.0
#: Longest the entry at the head waits, whatever the readings.
BOOT_WAKE_MAX_HOLD_SECS = 300.0
#: Longest the restore lasts from its opening; past it the readings are ignored.
BOOT_RESTORE_BOUND_SECS = 900.0
#: How long the restore stays open after the boot's own entries have left the queue,
#: so the messages the last chats it woke send to idle chats still take turns.
BOOT_RESTORE_GRACE_SECS = 60.0
#: Gap between releases past the restore's bound.
BOOT_WAKE_DRAIN_GAP_SECS = 2.0
#: How long past the bound a waiter waits for a head that does not move.
BOOT_STUCK_HEAD_SECS = 2 * BOOT_WAKE_DRAIN_GAP_SECS
#: How often the entry at the head of the queue re-reads the host while it waits.
POSTURE_POLL_SECS = 1.0

_AMPLE, _CRITICAL = "ample", "critical"


async def probe_host_posture() -> str:
    """The host's memory posture, from a fresh ``resource_status.probe``.

    The probe reads ``/proc`` and the config, so it runs off the loop. The pacing is a
    decision, so it reads ``decision_posture``: the advisory ``unknown`` reported for a
    container limit out of view must not slow the wakes. A probe that fails reads
    ``unknown``, which the pacer treats as ``tight``.
    """
    from kiro_crew import resource_status

    try:
        return str((await asyncio.to_thread(resource_status.probe)).decision_posture)
    except Exception:  # noqa: BLE001 - a failed probe is an unknown posture
        logger.debug("AutoNudge boot pacer: posture probe failed", exc_info=True)
        return resource_status.POSTURE_UNKNOWN


async def probe_host_load() -> float | None:
    """The 1-minute load average per CPU, or ``None`` where the platform has none."""
    from kiro_crew.resource_status import _read_load_per_cpu

    return _read_load_per_cpu(os.cpu_count() or 1)


#: The readers a pacer built without its own uses, looked up at each read.
read_host_posture = probe_host_posture
read_host_load = probe_host_load


class BootPacer:
    """A FIFO of entry ids; the head is released when the host's gap has passed.

    An entry id names what waits: a loop id, ``chat:<slot key>`` for a held chat,
    ``consolidation:<session key>`` for a consolidation pass, ``resume:<name>`` for a
    chat the boot's resume continues.
    """

    def __init__(
        self,
        read_posture: Callable[[], Awaitable[str]] | None = None,
        *,
        read_load: Callable[[], Awaitable[float | None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._read_posture = read_posture
        self._read_load = read_load
        self._clock = clock
        self._sleep = sleep
        self._order: list[str] = []
        #: The entries queued with ``first=True`` (conductors), still waiting.
        self._first: set[str] = set()
        self._released_at: float | None = None
        self._head_since = 0.0
        self._held_critical = False
        self._last_posture = ""
        self._last_load: float | None = None
        #: When the restore opened (or, never opened, when the first entry came).
        self._opened_at: float | None = None
        self._moved: asyncio.Event | None = None
        #: The boot's own entries still queued (``queue(boot=True)``) or expected.
        self._boot: set[str] = set()
        #: Whether the loop service has queued every boot entry (``boot_queued``).
        self._boot_known = False
        #: When the last boot entry left the queue; ``None`` while none has.
        self._boot_left_at: float | None = None

    def open_restore(self) -> None:
        """Open the restore now; a second call keeps the first opening."""
        if self._opened_at is None:
            self._opened_at = self._clock()

    def boot_queued(self) -> None:
        """The boot has queued its own entries: the restore ends once they are gone."""
        self._boot_known = True

    def expect(self, entry_ids: Iterable[str]) -> None:
        """Count *entry_ids* as boot entries before they queue.

        Each keeps the restore open, as a queued boot entry does, until it has taken
        its turn or is forgotten (:meth:`forget`, for one that leaves unpaced).
        """
        self._boot.update(entry_ids)

    def _past_bound(self) -> bool:
        return (
            self._opened_at is not None
            and self._clock() - self._opened_at >= BOOT_RESTORE_BOUND_SECS
        )

    def _ended(self) -> bool:
        """Past the bound, or the boot's own entries gone and the grace over."""
        if self._opened_at is None:
            return False
        if self._past_bound():
            return True
        if not self._boot_known or self._boot:
            return False
        left = self._boot_left_at
        return left is None or self._clock() - left >= BOOT_RESTORE_GRACE_SECS

    def restoring(self) -> bool:
        """Whether a start that is not queued yet should take a turn here now.

        True from the restore's opening until it ends (the module docstring);
        False before it opens and after.
        """
        return self._opened_at is not None and not self._ended()

    def queue(self, loop_ids: Iterable[str], *, first: bool = False, boot: bool = False) -> None:
        """Append *loop_ids* to the queue, in order.

        With *first* they go ahead of every entry not queued *first*, behind the
        ones that were: conductors' own wakes before the rest, each group in the
        order it came. An id already queued keeps its place. With *boot* they are
        the boot's own entries, which keep the restore open while they wait.
        """
        if self._opened_at is None:
            self._opened_at = self._clock()
        for loop_id in loop_ids:
            if loop_id in self._order:
                continue
            if boot:
                self._boot.add(loop_id)
            if first:
                # Never ahead of the head: it may be mid-release.
                at = next(
                    (n for n, queued in enumerate(self._order[1:], 1) if queued not in self._first),
                    len(self._order),
                )
                self._order.insert(at, loop_id)
                self._first.add(loop_id)
            else:
                self._order.append(loop_id)
        self._wake_waiters()

    def queued(self, loop_id: str) -> bool:
        return loop_id in self._order

    def waiting(self) -> list[str]:
        """The queue, head first."""
        return list(self._order)

    def forget(self, loop_id: str) -> None:
        """Drop *loop_id* without releasing it; the entries behind it move up."""
        self._first.discard(loop_id)
        if loop_id in self._boot:
            self._boot.discard(loop_id)
            self._boot_left_at = self._clock()
        if loop_id in self._order:
            self._order.remove(loop_id)
            self._wake_waiters()

    def _wake_waiters(self) -> None:
        if self._moved is not None:
            self._moved.set()
            self._moved = None

    async def _head_changed(self) -> bool:
        """Wait for the queue to move; False when the bound plus a margin passed first."""
        if self._moved is None:
            self._moved = asyncio.Event()
        opened = self._clock() if self._opened_at is None else self._opened_at
        left = max(0.0, opened + BOOT_RESTORE_BOUND_SECS - self._clock())
        try:
            await asyncio.wait_for(self._moved.wait(), left + BOOT_STUCK_HEAD_SECS)
        except asyncio.TimeoutError:
            return False
        return True

    async def _ready(self) -> float:
        """Seconds the head still waits, or 0 when it may go now."""
        if self._past_bound():
            # Past the bound the readings hold nothing back. An entry still queued
            # after the restore ended early waits on them until then.
            self._last_posture, self._last_load = "past the restore bound", None
            if self._released_at is None:
                return 0.0
            return BOOT_WAKE_DRAIN_GAP_SECS - (self._clock() - self._released_at)
        # Looked up per read, so a caller that passed no reader gets the module's
        # current one.
        posture = await (self._read_posture or read_host_posture)()
        load = await (self._read_load or read_host_load)()
        self._last_posture, self._last_load = posture, load
        # A critical host holds the queue until it reads ample, not merely tight.
        if posture == _CRITICAL:
            self._held_critical = True
        elif posture == _AMPLE:
            self._held_critical = False
        if self._clock() - self._head_since >= BOOT_WAKE_MAX_HOLD_SECS:
            return 0.0
        if self._held_critical:
            return POSTURE_POLL_SECS
        if self._released_at is None:
            return 0.0
        gap = BOOT_WAKE_GAP_SECS if posture == _AMPLE else BOOT_WAKE_TIGHT_GAP_SECS
        if load is not None and load >= BOOT_LOAD_PER_CPU_BUSY:
            gap = max(gap, BOOT_WAKE_LOADED_GAP_SECS)
        return gap - (self._clock() - self._released_at)

    async def wait_turn(self, loop_id: str) -> None:
        """Return once *loop_id* is released. An id not queued returns at once."""
        head = False
        try:
            while loop_id in self._order:
                if self._order[0] != loop_id:
                    head = False
                    stuck = self._order[0]
                    if not await self._head_changed() and self._order[:1] == [stuck]:
                        # Past the bound and unmoved: nothing waits on it to release.
                        self.forget(stuck)
                    continue
                if not head:
                    head = True
                    self._head_since = self._clock()
                wait = await self._ready()
                # A conductor queued meanwhile, or this entry forgotten: ask again.
                if not self._order or self._order[0] != loop_id:
                    continue
                if wait <= 0:
                    self._released_at = self._clock()
                    logger.info(
                        "AutoNudge boot pacer: released %s (host %s, load %s, %d still queued)",
                        loop_id,
                        self._last_posture,
                        "unknown" if self._last_load is None else f"{self._last_load}/core",
                        len(self._order) - 1,
                    )
                    break
                await self._sleep(min(wait, POSTURE_POLL_SECS))
        finally:
            self.forget(loop_id)

    async def take_turn(self, entry_id: str, *, first: bool = False, boot: bool = False) -> None:
        """Queue *entry_id* (unless it is queued already) and wait for its release."""
        self.queue([entry_id], first=first, boot=boot)
        await self.wait_turn(entry_id)
