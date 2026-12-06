"""Observe one conductor's work ledger: the domain half of the wake gate.

A conductor today re-reads its ledger on a timer and spends a model turn to find
out that nothing moved. This probe answers *what does the ledger look like right
now* so :mod:`kiro_crew.irq` can decide, and a tick where no worker said anything
the conductor must act on costs no turn at all.

The split is deliberate and matches :mod:`kiro_crew.probes.gh_pr`. Everything
generic -- state persistence, epoch reset, time-bounded dedupe, the coalescing
window, the consecutive-failure backstop -- is the kernel's. Every POLICY
question -- which statuses need the conductor, which event kinds a worker can
even write, how many wakes one item may cause -- lives in
:mod:`kiro_crew.ledger_wake` as pure functions. What is left here is the reading
itself, which is the only part that needs a disk.

Three facts this probe cannot read for itself and takes as values instead:

* ``worker_running`` -- whether the worker's session owns proven current or
  queued work: a turn, or work that outlives it such as a running or queued
  sub-agent, a workflow, synthesis, preparation or compaction (the gateway binds
  ``session_activity.session_work_pending``). That lives in the dashboard's
  in-process state, which a probe running on a worker thread has no handle on, so
  the driver injects a resolver.
* ``worker_closed`` -- whether that slot is GONE. Same table, same reason, and a
  separate question: "not running" is true of a worker thinking between turns as
  well as of one that ended, which is why ``is_stale`` makes the first wait out a
  window and lets the second skip it.
* ``worker_looping`` -- whether the worker's own session holds an active loop that
  will wake it. That lives in the AutoNudge service's loop table, not in the
  ledger, so the driver injects a resolver for it too.

All three default to ``False`` rather than to nothing. For ``worker_running`` and
``worker_looping`` that is the safe direction: "not running" and "not looping" can
only make the gate LOUDER (a stall wake the conductor did not need costs one turn),
never quieter about a worker that stopped, and the opposite default would turn a
missing handle into a watch that never reports a stalled worker, which is the
failure this gate exists to remove. ``worker_closed`` is the other way round:
``True`` is the answer that flags, so "not closed" is the default that cannot invent
a stall, and a worker that is gone is judged as a quiet one (see
:func:`_always_open`).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
from collections import OrderedDict
from typing import Callable, NamedTuple

from kiro_crew import irq, ledger_wake, work_ledger, work_preview
from kiro_crew.session_ledger_layout import ledger_key
from kiro_crew.work_plan_vocab import counts_toward_concurrency, pick_key
from kiro_crew.work_vocab import (
    WORK_BLOCKED_REASONS,
    WORK_REASON_STATUSES,
    WORK_REMOTE_DISPATCH_STATUSES,
    ask_is_current,
)

logger = logging.getLogger(__name__)

#: Events read per item to date its ask record: the Board's own tail size.
_ASK_TAIL = 20

#: This probe's subject kind. ``probes/__init__`` imports this module only inside
#: ``build``, which keeps the ledger store off the gateway boot path, so it spells the
#: kind a second time as its own literal (``WORK_LEDGER``) rather than importing this
#: one; the two must stay equal.
WORK_LEDGER_KIND = "work-ledger"

#: The footer of every work-ledger wake. A name, because ``held_blocks`` leaves it
#: out of a wake whose Conductor context already holds it.
WAKE_SUFFIX = (
    "The work-ledger watch stays armed. Read the items with work_ledger_read "
    "before acting: this text names what changed, not the whole board."
)

#: Events read per item per tick. The kernel masks a repeat by key, so the tail
#: only has to be long enough that a BURST between two ticks is not missed: a
#: worker that reports ``blocked`` and then ``progress`` before the next tick must
#: still wake its conductor on the ``blocked``. Reading only the newest event
#: would drop exactly that transition. Matches the kernel's own list bound.
_EVENT_TAIL = 8

#: Prefix for a report wake's dedupe key. The rest of the key is the event's
#: content-addressed id, so the key is unique to one line in one item's log.
_REPORT_KEY = "report"

#: Prefix for a silence wake's dedupe key.
_STALL_KEY = "stall"

#: Prefix for a host posture-change wake's dedupe key (rfc-host-memory-guard.md §5.2).
_POSTURE_KEY = "posture"


def _posture_token(level: str, causes: tuple[str, ...]) -> str:
    """One announced posture's dedupe key: ``posture:<level>`` and each cause."""
    return ":".join((_POSTURE_KEY, level, *causes))


#: Prefixes for a same-level worsening wake and a worker growth wake (same budget).
_WORSE_KEY = "worse"
_GROWTH_KEY = "growth"

#: Prefix for an idle-worker wake's dedupe key. The rest is the idle spell's start,
#: so one spell wakes once and a worker that runs a turn again can wake again.
_IDLE_KEY = "idle"

#: Prefix for an undelivered-report wake's dedupe key
#: (:mod:`kiro_crew.work_ledger_undelivered`).
_UNDELIVERED_KEY = "undelivered"

#: Prefix for an unread-message wake's dedupe key. The rest is the oldest waiting
#: entry's queue id, so one stuck message wakes the conductor once.
_UNREAD_KEY = "unread"

#: Prefix for an unconfirmed-note wake's dedupe key, kept apart from
#: :data:`_UNREAD_KEY` so neither replaces the other's spent wake.
_UNCONFIRMED_KEY = "unconfirmed"

#: Prefix for the other direction's dedupe key: a worker's note unread in its
#: conductor's own queue. Its own prefix, so neither direction's record replaces
#: the other's.
_REPORT_UNREAD_KEY = "report_unread"

#: What a reader's queue and turn hold that a sender wanted read now:
#: ``(count, oldest_secs, oldest_id, unconfirmed, queued)``, or ``None``. *count* is
#: proven unread; *unconfirmed* is steers the turn took on a harness that reports a
#: read only at turn end (``queue_age.QueueWait.unconfirmed``); *queued* is
#: ``(count, oldest_secs, oldest_id)`` over the queue entries alone, or ``None``.
UnreadResolver = Callable[
    [str, str], "tuple[int, float | None, str, int, tuple[int, float | None, str] | None] | None"
]

#: The one terminal item state that means the item's bar was MET. The other two
#: (``rejected``, ``abandoned``) close an item without meeting it, so a ledger is
#: only a success when every item ended in THIS state. Pinned against
#: :data:`~kiro_crew.work_ledger.TERMINAL_ITEM_STATES` by a test, because a rename
#: there would otherwise make every finished ledger read as a failure in silence.
ACCEPTED_STATE = "accepted"

#: Key of the TERMINAL for "every item is closed, and every item's bar was met"
#: (:func:`_finished`). The one end of this watch that counts as a success.
ACCEPTED_KEY = "all-accepted"

#: Key of the TERMINAL for "every item is closed, and at least one was NOT
#: accepted" (rejected or abandoned).
CLOSED_KEY = "all-closed"

#: The rate-file entry the "every item is closed" wake is charged to. Not an item
#: id (those start ``it_``), so it shares no budget or seen set with a real item.
_ALL_CLOSED_ENTRY = "_all_closed"

#: :attr:`WorkLedgerProbe.revision` for a ledger that was read but holds no worker
#: report yet. Not empty, because empty means "not known" to the gate.
_NO_REPORTS = "no-reports"


def _finished(items: list[work_ledger.WorkItem]) -> irq.Observation:
    """The TERMINAL that ends a finished board's patrol: accepted, or closed short."""
    accepted = sum(1 for item in items if item.state == ACCEPTED_STATE)
    if accepted == len(items):
        key, said = ACCEPTED_KEY, f"every item is closed and accepted ({len(items)} total)"
    else:
        key, said = CLOSED_KEY, f"every item is closed, {accepted} accepted of {len(items)}"
    return irq.Observation(
        key, irq.Severity.TERMINAL, f"[work-ledger] {said}; the gateway ended the patrol."
    )


def _is_channel_conductor(conductor_key: str) -> bool:
    """Whether *conductor_key* names a messaging-channel session, not a dashboard slot."""
    from kiro_crew.autonudge_service.model import is_channel_key

    return is_channel_key(conductor_key)


def _always_idle(_session_key: str) -> bool:
    """Default liveness resolver: nothing is running.

    Not ``True``: an unknown liveness must not be able to SUPPRESS a stall wake.
    See the module docstring for the full argument. On a board whose every item is
    closed it ends the watch at once; a next item's bind arms a new patrol.
    """
    return False


def _always_open(_session_key: str) -> bool:
    """Default close resolver: nothing is closed.

    Not ``True``, and the reason is the opposite side of :func:`_always_idle`'s. This
    input only ever makes the gate flag MORE or SOONER -- it skips the staleness window
    for an item that has reported, flags a reported ``blocked`` / ``question`` item at
    once, and outranks an active loop -- so answering ``True`` without a handle on the
    slot table would flag an item the moment its worker reported ``progress``: a wake
    per item for a worker that is simply still working. ``False`` falls back to
    measuring the window.
    """
    return False


def _never_looping(_session_key: str) -> bool:
    """Default loop resolver: no worker holds an active loop.

    Not ``True``, for :func:`_always_idle`'s reason: this input only ever SUPPRESSES a
    stall wake, so an unknown answer must not be able to.
    """
    return False


def _idle_unknown(_session_key: str) -> None:
    """Default idle resolver: no chat is known idle, so only the stall window flags."""
    return None


def _nothing_unread(_worker_key: str, _sender: str) -> None:
    """Default unread resolver: no queue to read, so no unread-message wake.

    Unlike the liveness defaults, "nothing" here is the quiet answer, and that is
    the right one: this wake is ADDED news about a worker that is still working, so
    a build without a slot table loses only it and keeps every report and stall wake.
    """
    return None


class WorkLedgerProbe(irq.Probe):
    """Watch one conductor's work ledger.

    Args:
        worker_running: ``session_key -> owns proven current or queued session
            work`` (a turn is one kind). Defaults to :func:`_always_idle`.
        worker_closed: ``session_key -> its slot is gone``. Defaults to
            :func:`_always_open`, so a build with no resolver never skips the
            staleness window.
        worker_looping: ``session_key -> its session holds an active loop``.
            Defaults to :func:`_never_looping`, which never suppresses a flag.
        worker_loop_held: ``session_key -> its session holds an active loop that
            cannot fire``, which voids a ``wake_at``. Defaults to never.
        worker_unread: ``(reader key, sender key) -> (count, oldest_secs,
            oldest_id, unconfirmed, queued) | None`` (:data:`UnreadResolver`), the
            sender's messages the reader has not read that asked for the running
            turn: the conductor's in its worker's queue or turn, and, from *queued*
            alone, the worker's in its conductor's queue. Defaults to
            :func:`_nothing_unread`.
        worker_idle_since: ``session_key -> when its chat went idle with nothing of
            its own to wake it | None`` (``slot_retention.worker_idle_since``), read for
            the ``reason=worker_idle`` wake. Defaults to :func:`_idle_unknown`.
    """

    def __init__(
        self,
        *,
        worker_running: Callable[[str], bool] | None = None,
        worker_closed: Callable[[str], bool] | None = None,
        worker_looping: Callable[[str], bool] | None = None,
        worker_loop_held: Callable[[str], bool] | None = None,
        worker_unread: UnreadResolver | None = None,
        worker_idle_since: Callable[[str], float | None] | None = None,
    ) -> None:
        self._worker_running = worker_running or _always_idle
        self._worker_closed = worker_closed or _always_open
        self._worker_looping = worker_looping or _never_looping
        self._worker_loop_held = worker_loop_held or _never_looping
        self._worker_unread: UnreadResolver = worker_unread or _nothing_unread
        self._worker_idle_since = worker_idle_since or _idle_unknown
        self._conductor = ""
        #: The polling driver's identity, read off the ctx each tick. The seen set
        #: is kept per driver; see ``ledger_wake._MAX_WATCHERS_PER_ITEM``.
        self._watcher = ""
        #: A digest of each item's worker-owned report fields (``last_report_at``,
        #: ``status``, ``summary``), read on the last successful observation, or
        #: ``None`` when nothing was read. The AutoNudge
        #: gate lengthens a work-ledger watch's quiet floor while it matches the one
        #: its last turn was delivered at. Only worker reports count: the
        #: conductor's own writes (a verdict, a dispatch) are things it already
        #: knows, and counting them would spend the next floor turn reading them
        #: back. A ledger read with no worker report yet still gets a token, so an
        #: early, quiet board is recognised as unchanged too.
        self.revision: str | None = None
        #: The store key and ``change_mark`` the last board read was taken at, or
        #: ``None``. A driver ending the watch on a finished board compares the mark
        #: with the key's mark then: a write since (the next item's create or bind)
        #: keeps the watch.
        self.board_mark: tuple[str, int] | None = None

    # -- Probe contract ---------------------------------------------------

    def tuning(self) -> dict[str, float]:
        """No coalescing window: every fresh wake in a tick is delivered at once.

        A report is complete the moment it is written, so the kernel's default
        floor would only hold it back. The observations are WAKE rather than
        IMMEDIATE because the kernel delivers an IMMEDIATE on its own and masks
        only that one key: a tick that finds two workers' reports would deliver
        the first and leave the second to wake the conductor again later for news
        the first turn already read off the board. With the window at zero the
        kernel folds every fresh WAKE of the tick into one delivery and masks them
        all together.
        """
        return {"coalesce_secs": 0}

    def identity(self, ctx: object) -> tuple[str, str]:
        """``("work-ledger", <conductor session key>)``, parsed from the message.

        Raises :class:`ValueError` for a message that can never become valid. The
        kernel converts that to ``Done``: a watch whose subject is unnameable
        cannot self-heal, and retrying it every interval is a crash loop wearing a
        schedule.
        """
        self._conductor = _conductor_key(getattr(ctx, "message", ""))
        return (WORK_LEDGER_KIND, self._conductor)

    def observe(self, ctx: object) -> irq.Tick:
        """One bounded read of the conductor's items, classified.

        Never raises for an expected failure. An unreadable ledger returns
        ``fetch_ok=False``, which the kernel turns into a BLIND skip and
        :func:`kiro_crew.irq.poll` into ``FALLBACK`` -- the driver then keeps the
        timer it already had. That is the one answer a missing read is entitled
        to: ``QUIET`` would assert "nothing changed" about a ledger this tick
        never saw, which is how a broken read becomes an indefinitely silent
        watch.
        """
        key = self._conductor or _conductor_key(getattr(ctx, "message", ""))
        self._watcher = str(getattr(getattr(ctx, "job", None), "id", "") or "")
        read = _read_board(key)
        if read is None:
            # No ledger, or one that could not be read. Deliberately NOT the same
            # answer as "a ledger with no items": a conductor that has not opened
            # one yet is indistinguishable from a torn read at this layer, and the
            # cheap failure is to keep firing on the existing timer.
            return irq.Tick(fetch_ok=False, detail="work ledger unreadable")
        items, all_readable, tails = read.items, read.all_readable, read.tails
        self.board_mark = (key, read.mark)
        # Open items only: a closed item never wakes again, and every observation
        # this probe raises is ``ResetsOn.NEVER``, which an epoch reset keeps.
        newest = {item_id: events[-1].id for item_id, events in tails.items() if events}
        epoch = ledger_wake.revision(newest)
        self.revision = worker_report_revision(items)

        # A closed item never wakes again, so its seen set has nothing left to
        # suppress. Dropping it here is what keeps that set bounded by the item's
        # life rather than by the ledger's.
        closed = [item.item_id for item in items if item.is_terminal]
        if closed:
            ledger_wake.forget_items(key, closed)

        if items and all_readable and len(closed) == len(items):
            # Every item closed. The conductor sends its final report in the turn
            # that closes the last item, and opens the next item in that same turn
            # when the goal goes on. So while that turn runs or is queued the tick
            # stays quiet, and once it is over with no new item the watch ENDS: a
            # wake would only buy a turn to stop the loop. A next round dispatched
            # later is patrolled again by its bind (``conductor_patrol``) or the
            # conductor's own ``monitor_start``. Requires at least one item, so an
            # empty ledger (a watch armed before the first item) says nothing.
            #
            # A channel conductor (Slack, Discord) keeps the one "every item is
            # closed" wake and stops the loop itself: the liveness resolver reads
            # dashboard slots only, and a channel terminal settles through an owed
            # turn whose awaited settlement a concurrent bind could race.
            if _is_channel_conductor(key):
                return irq.Tick(
                    epoch=epoch,
                    observations=self._all_closed(key, items)
                    + self._posture_observations(key, items),
                )
            if self._worker_running(key):
                return irq.Tick(epoch=epoch, observations=self._posture_observations(key, items))
            return irq.Tick(epoch=epoch, observations=[_finished(items)])

        observations: list[irq.Observation] = self._posture_observations(key, items)
        for item in items:
            if item.is_terminal:
                continue
            observations.extend(self._item_observations(key, item, tails.get(item.item_id, [])))
        # ``pending`` stays 0. It is what the coalescing window waits to drain, and
        # an item still being worked on never drains -- modelling work-in-progress
        # as pending would hold a ``question`` wake for the window's hard cap while
        # the worker it blocks waits for the answer.
        return irq.Tick(epoch=epoch, observations=observations)

    def board_moved_since_read(self) -> bool:
        """Whether the store was written here since the last board read, or no read is
        recorded. In memory, no file read, so a driver can ask with no await between
        the answer and what it does on it."""
        if self.board_mark is None:
            return True
        key, mark = self.board_mark
        return work_ledger.change_mark(key) != mark

    def wake_suffix(self) -> str:
        """Said once per wake, not once per item."""
        return WAKE_SUFFIX

    # -- internals --------------------------------------------------------

    def _all_closed(
        self, conductor_key: str, items: list[work_ledger.WorkItem]
    ) -> list[irq.Observation]:
        """The one wake for a board whose every item is closed, or nothing.

        The token is a digest of the items' ids and states, so the same closed
        board wakes once, and a different one (a new item that has since closed)
        wakes once more. It is charged to its own entry in the rate file, so it
        never spends a real item's budget.

        A closed item ended accepted, rejected or abandoned, and only the first
        met its bar, so the text says how many were accepted.
        """
        token = ledger_wake.revision({item.item_id: item.state for item in items})
        accepted = sum(1 for item in items if item.state == ACCEPTED_STATE)
        finished_well = accepted == len(items)
        prefix = ACCEPTED_KEY if finished_well else CLOSED_KEY
        if not self._spend(
            conductor_key, _ALL_CLOSED_ENTRY, f"{prefix}:{token}", replaces=f"{prefix}:"
        ):
            return []
        detail = (
            f"[work-ledger wake] every item is closed and accepted ({len(items)} total)"
            if finished_well
            else f"[work-ledger wake] every item is closed, {accepted} accepted of {len(items)}"
        )
        return [
            irq.Observation(
                f"{prefix}:{token}",
                irq.Severity.WAKE,
                detail + ". The watch stays armed: create the next item, or call autonudge_stop "
                "if the goal is done.",
                irq.ResetsOn.NEVER,
            )
        ]

    def _posture_observations(
        self, conductor_key: str, items: list[work_ledger.WorkItem]
    ) -> list[irq.Observation]:
        """Host wakes: a posture change, a further fall at the same level, a worker's growth.

        rfc-host-memory-guard.md §5.2. The posture is read live from the gateway's
        notifier, never from a record file, and is the posture it announces
        (``resource_pressure.hold_posture``: a worse reading at once, a better one once
        it has held). The seen set keeps one posture token per watcher (``replaces``,
        :func:`_posture_token`: the level and its causes), so a repeat wakes nobody and
        a new announced posture wakes once. With no posture token seen yet, ``ample``
        is the baseline and wakes nobody. A same-level step of decline (``worsened``,
        rfc-resource-control.md §4.2) wakes once per token and is charged to the
        posture rate entry like a level change. That hourly budget is one wake per
        patrol tick, so it caps a flapping value's cost without quieting it; the
        notifier's recovery hold and its step reference, which a recovery never
        raises, are what keep a swing from re-waking. A growth
        step of one open item's worker tree (``worker_growth``, §4.3) wakes once per
        step and is charged to THAT item's budget.
        """
        from kiro_crew.conductor_wake import POSTURE_ITEM
        from kiro_crew.notifications import resource_pressure

        # shortcut: two reads of values the notifier swaps one after the other, so a
        # sample landing between them can pair a level with the next causes and cost
        # one extra wake; publish them as one tuple if that is ever seen.
        current, causes = resource_pressure.current_posture(), resource_pressure.posture_causes()
        if current is None:
            return []
        level, reading = current
        found: list[irq.Observation] = []

        def wake(token: str, replaces: str, brief: str, entry: str = POSTURE_ITEM) -> None:
            if self._spend(conductor_key, entry, token, replaces=replaces):
                # Unique per wake: the kernel masks a key for ``realert_secs``, and
                # tight -> ample -> tight inside that window is two changes.
                found.append(
                    irq.Observation(
                        # The entry too: two workers' growth in one tick share a stamp.
                        f"{entry}:{token}:{time.time():.3f}",
                        irq.Severity.WAKE,
                        f"[work-ledger wake] {brief}",
                        irq.ResetsOn.NEVER,
                    )
                )

        # A posture token is kept only for a non-ample posture or after one, so any
        # token at all means a worse posture was seen.
        if level != "ample" or ledger_wake.woke_with_prefix(
            conductor_key, POSTURE_ITEM, f"{_POSTURE_KEY}:", watcher=self._watcher
        ):
            wake(
                _posture_token(level, causes),
                f"{_POSTURE_KEY}:",
                f"host posture is {level} ({reading})",
            )
        worse = resource_pressure.worsened()
        if worse is not None and level != "ample":
            wake(f"{_WORSE_KEY}:{worse[0]}", f"{_WORSE_KEY}:", worse[1])
        growth = resource_pressure.worker_growth()
        for item in items:
            step = growth.get(ledger_key(item.worker_session_key or ""))
            # A remote worker's key names a peer's session, never a local tree.
            if item.is_terminal or not item.worker_session_key or item.worker_instance_id:
                continue
            if step is None:
                continue
            stamp, size_mb, share, grown_mb = step
            if grown_mb > 0:
                text = (
                    f"worker {item.item_id} grew to {size_mb / 1024:.1f} GB ({share:.0f}% of "
                    f"RAM; +{grown_mb / 1024:.1f} GB since the last wake)"
                )
            else:
                text = f"worker {item.item_id} holds {size_mb / 1024:.1f} GB ({share:.0f}% of RAM)"
            wake(f"{_GROWTH_KEY}:{stamp}", f"{_GROWTH_KEY}:", text, entry=item.item_id)
        return found

    def _item_observations(
        self,
        conductor_key: str,
        item: work_ledger.WorkItem,
        events: list[work_ledger.WorkEvent],
    ) -> list[irq.Observation]:
        """Everything about one open item that needs the conductor.

        Every observation here is ``WAKE``, and :meth:`tuning` sets the coalescing
        window to zero, so no ``WAKE`` waits out the kernel's default floor
        (``irq.DEFAULT_COALESCE_SECS``): every fresh one in a tick is delivered at
        once, in one delivery, and masked together. A report is complete the moment
        it is written, and a stall is a decision already made, so waiting would
        observe nothing further. ``WAKE`` rather than ``IMMEDIATE`` is what lets two
        reports found in one tick share that delivery; see :meth:`tuning`. These
        keys never recur anyway.
        """
        found: list[irq.Observation] = []
        remote_dispatch: bool | None = None
        # A tail longer than ``_EVENT_TAIL`` carries one extra, oldest event that is
        # only the next one's predecessor, never a wake of its own.
        first = 1 if len(events) > _EVENT_TAIL else 0
        newest_report = max(
            (i for i, e in enumerate(events) if (e.kind or "").strip() == "report"), default=-1
        )
        for index in range(first, len(events)):
            event = events[index]
            previous = events[index - 1] if index else None
            prior = ledger_wake.previous_report(events, index)
            cause = ""
            if prior is not None and ledger_wake.repeats_wait(
                prior.status, prior.text, event.status, event.text
            ):
                # The same wait as the worker's report before it, even with the
                # conductor's own decide between them. Only the newest report's
                # reason is known (the item's), so it alone is checked against the
                # cause last delivered: a new reason is news.
                if index != newest_report or ledger_wake.already_woke(
                    conductor_key,
                    item.item_id,
                    ledger_wake.cause_token(event.status, item.reason),
                    watcher=self._watcher,
                ):
                    continue
            elif previous is not None and ledger_wake.repeats_status(
                previous.kind, previous.status, event.status
            ):
                # Same status as the report just before: the conductor already woke
                # on that one (``ledger_wake.repeats_status``).
                continue
            if index == newest_report and (event.status or "").strip() in ("blocked", "question"):
                cause = ledger_wake.cause_token(event.status, item.reason)
            if remote_dispatch is None and (event.status or "").strip() in (
                WORK_REMOTE_DISPATCH_STATUSES
            ):
                # Only a preview status pays for the switch's config read.
                remote_dispatch = work_preview.remote_dispatch()
            if not ledger_wake.is_actionable_event(
                event.kind, event.status, remote_dispatch=bool(remote_dispatch)
            ):
                continue
            # Keyed on the event's content-addressed id, which is why these never
            # reset on a revision: the key already cannot recur, and clearing it
            # when some OTHER item reports would re-fire a wake this one already
            # delivered.
            if not self._spend(conductor_key, item.item_id, event.id, cause=cause):
                continue
            found.append(
                irq.Observation(
                    f"{_REPORT_KEY}:{event.id}",
                    irq.Severity.WAKE,
                    ledger_wake.wake_brief(
                        item_id=item.item_id,
                        status=event.status or "",
                    ),
                    irq.ResetsOn.NEVER,
                )
            )

        undelivered = work_ledger.read_undelivered(conductor_key, item)
        if undelivered is not None:
            # The worker tried to report and the harness never delivered the call, so
            # there is no report event to wake on and the silence would otherwise read
            # as a stall. Keyed on the failed call's own stamp: a second failure later
            # is news, a re-read of the same one is not.
            token = f"{_UNDELIVERED_KEY}:{undelivered['at']}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_UNDELIVERED_KEY}:"):
                found.append(
                    irq.Observation(
                        f"{_UNDELIVERED_KEY}:{item.item_id}:{undelivered['at']}",
                        irq.Severity.WAKE,
                        ledger_wake.undelivered_wake_brief(
                            item_id=item.item_id, tool=undelivered["tool"]
                        ),
                        irq.ResetsOn.NEVER,
                    )
                )

        found.extend(self._unread_observations(conductor_key, item))
        found.extend(self._report_unread_observations(conductor_key, item))

        running, closed, looping, held = work_ledger.item_liveness(
            conductor_key,
            item,
            running=self._worker_running,
            closed=self._worker_closed,
            looping=self._worker_looping,
            held=self._worker_loop_held,
        )
        # An open ``ask`` record says the conductor is waiting on a person for this
        # item, so its silence is not the worker's to explain. The board's own
        # ``stale`` flag is left alone, and a closed worker session still raises.
        waits_on_person = bool(item.ask) and not closed
        idle_since = None
        if not running and not item.worker_instance_id and item.worker_session_key:
            idle_since = self._worker_idle_since(item.worker_session_key)
        spell = work_ledger.idle_spell(
            item,
            worker_running=running,
            worker_closed=closed,
            worker_looping=looping,
            worker_idle_since=idle_since,
        )
        if spell is not None:
            # Open, idle and owing the next move, with nothing of its own to wake it:
            # one wake per spell (``work_ledger.idle_spell``). While the spell lasts it
            # stands for the stall wake below too, so the two never both fire for it.
            token = f"{_IDLE_KEY}:{spell:.3f}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_IDLE_KEY}:"):
                found.append(
                    irq.Observation(
                        f"{_IDLE_KEY}:{item.item_id}:{spell:.3f}",
                        irq.Severity.WAKE,
                        ledger_wake.idle_wake_brief(
                            item_id=item.item_id,
                            status=item.status,
                            idle_secs=time.time() - spell,
                        ),
                        irq.ResetsOn.NEVER,
                    )
                )
        elif not waits_on_person and work_ledger.is_stale(
            item,
            worker_running=running,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
        ):
            # The whole liveness conjunction is ``is_stale``'s, not this module's:
            # quiet past the window -- or the worker's session gone, which needs no
            # window -- AND the worker not running AND its last word still leaving the
            # move with it. Restating any part of it here would be a second copy of a
            # shipped rule. The token is the stall's episode
            # (``ledger_wake.stall_episode``), not the last report's stamp: a
            # ``progress`` that keeps the status is not a second stall.
            episode = ledger_wake.stall_episode(
                item,
                events,
                closed=closed,
                handed_back=work_ledger._decided_after_report(item),
            )
            token = f"{_STALL_KEY}:{episode}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_STALL_KEY}:"):
                found.append(
                    irq.Observation(
                        # The episode, not the report stamp: the kernel masks a key
                        # for ``realert_secs``, so a re-armed stall needs a new one.
                        f"{_STALL_KEY}:{item.item_id}:{episode}",
                        irq.Severity.WAKE,
                        ledger_wake.stall_brief(
                            item_id=item.item_id,
                            status=item.status,
                        ),
                        irq.ResetsOn.NEVER,
                    )
                )
        return found

    def _unread_observations(
        self, conductor_key: str, item: work_ledger.WorkItem
    ) -> list[irq.Observation]:
        """The wake for a worker that has not read what its conductor sent it.

        Only a message that asked for the running turn counts: one queued instead
        (the target's turn could not take it), or a steer the turn accepted and has
        not reached a step to read (one long tool call), and only once it has waited past
        ``ledger_wake.UNREAD_WAKE_SECS``. A steer the running turn took on a harness
        that reports a read only at turn end counts as unconfirmed, never as unread:
        the model may have read it. Keyed on the oldest such entry's queue id,
        so one stuck message wakes once and the next stuck one is news. An
        unconfirmed steer sets the age and key only while nothing is proven unread,
        so a message queued later in the same turn wakes on its own; that harness
        holds its steers until the turn ends, so they wake their sender once per
        worker turn. A note the
        worker's turn took in and then failed without confirming wakes at once, as
        ``reason=message_unconfirmed`` (``ledger_wake.is_unconfirmed_wait``): that
        turn is over and nothing runs the note again, whether or not the worker
        has started another turn; it spends its own key (``unconfirmed:``), so it
        never re-arms an older note's spent ``unread:`` wake. A remote worker's
        queue is on its peer, which this gateway cannot read.
        """
        worker = item.worker_session_key or ""
        if not worker or item.worker_instance_id:
            return []
        try:
            unread = self._worker_unread(worker, conductor_key)
        except Exception:  # noqa: BLE001 - a slot read must not fail a tick
            logger.debug("work-ledger probe: unread read failed for %s", worker)
            return []
        if unread is None:
            return []
        count, oldest_secs, oldest_id, unconfirmed, _queued = unread
        if not oldest_id or not ledger_wake.is_unread_overdue(oldest_secs, oldest_id):
            return []
        # An unconfirmed note spends its own key, so it never replaces the spent
        # wake of an older queued note, which would then wake a second time once
        # the unconfirmed one stops counting.
        failed_turn = ledger_wake.is_unconfirmed_wait(oldest_id)
        key = _UNCONFIRMED_KEY if failed_turn else _UNREAD_KEY
        token = f"{key}:{oldest_id}"
        if not self._spend(conductor_key, item.item_id, token, replaces=f"{key}:"):
            return []
        brief = (
            ledger_wake.unconfirmed_wake_brief(item_id=item.item_id, count=count, target=worker)
            if failed_turn
            else ledger_wake.unread_wake_brief(
                item_id=item.item_id,
                target=worker,
                count=count,
                unconfirmed=unconfirmed,
                waited_secs=float(oldest_secs or 0),
            )
        )
        return [
            irq.Observation(
                f"{_UNREAD_KEY}:{item.item_id}:{oldest_id}",
                irq.Severity.WAKE,
                brief,
                irq.ResetsOn.NEVER,
            )
        ]

    def _report_unread_observations(
        self, conductor_key: str, item: work_ledger.WorkItem
    ) -> list[irq.Observation]:
        """The wake for a conductor that has not read what its worker sent it.

        :meth:`_unread_observations` the other way, through the same resolver with
        the two keys swapped, reading only its queued part (:func:`_overdue_report`).
        A worker's note to the session that created it queues behind the
        conductor's running turn, except a reply into the turn that asked and a
        note from a worker a handoff made the conductor's manager, which steer in;
        one that names no delivery is marked ``STEER_WANTED_META``
        (``session_messaging``). This wake reaches that turn as a steer and says a
        note waits, from whom, and how long. Only a queued note counts, past
        ``ledger_wake.UNREAD_WAKE_SECS``, keyed on the oldest one's queue id. A turn
        the owner sent takes no wake, so there it lands when that turn ends.
        """
        worker = item.worker_session_key or ""
        if not worker or item.worker_instance_id:
            return []
        try:
            unread = self._worker_unread(conductor_key, worker)
        except Exception:  # noqa: BLE001 - a slot read must not fail a tick
            logger.debug("work-ledger probe: report read failed for %s", conductor_key)
            return []
        queued = None if unread is None else _overdue_report(unread)
        if queued is None:
            return []
        count, oldest_secs, oldest_id = queued
        token = f"{_REPORT_UNREAD_KEY}:{oldest_id}"
        if not self._spend(conductor_key, item.item_id, token, replaces=f"{_REPORT_UNREAD_KEY}:"):
            return []
        return [
            irq.Observation(
                f"{_REPORT_UNREAD_KEY}:{item.item_id}:{oldest_id}",
                irq.Severity.WAKE,
                ledger_wake.report_unread_wake_brief(
                    item_id=item.item_id,
                    sender=worker,
                    count=count,
                    waited_secs=float(oldest_secs or 0),
                ),
                irq.ResetsOn.NEVER,
            )
        ]

    def _spend(
        self,
        conductor_key: str,
        item_id: str,
        token: str,
        *,
        replaces: str = "",
        cause: str = "",
    ) -> bool:
        """Whether this item may wake now, charging the budget if it does.

        A *token* that already woke the conductor never wakes it again while the item
        is open. The kernel masks its key for ``realert_secs`` only,
        and this probe re-reads the same events and the same silence on every tick, so
        the kernel cannot be the dedupe here.

        The same check is what makes the budget count DISTINCT wakes: a re-read never
        reaches it, so an unchanged fact cannot burn the hour's allowance and swallow
        a genuinely new report on the same item.

        A charge that does not persist refuses the wake. The alternative reads as the
        safer one and is not: an unwritable rate file leaves every later tick reading
        an unspent budget, so waking anyway removes the ceiling entirely rather than
        costing one extra wake. Refusing costs the conductor its event-driven wakes
        while the file cannot be written, and its plain timer still runs the goal.
        """
        if ledger_wake.already_woke(conductor_key, item_id, token, watcher=self._watcher):
            return False
        if not ledger_wake.within_rate_limit(conductor_key, item_id):
            logger.debug(
                "work-ledger probe: item %s is over its wake budget; folding forward",
                item_id,
            )
            return False
        if not ledger_wake.note_wake(
            conductor_key,
            item_id,
            token=token,
            replaces=replaces,
            watcher=self._watcher,
            cause=cause,
        ):
            logger.warning(
                "work-ledger probe: item %s's wake could not be charged; folding "
                "forward rather than waking uncounted",
                item_id,
            )
            return False
        return True


#: How long an unchanged board read may be served again without reading the store.
#: Only a backstop: a store write in this process moves ``change_mark``, and one in
#: another process renames a file into the directory and moves its mtime. This bounds
#: an edit that does neither (a file rewritten in place by hand). Six patrol ticks.
_REUSE_MAX_AGE_SECS = 1800.0

#: A read is kept for reuse only when the store's directories last changed at least
#: this long before it started. A write in the same mtime tick as the stat would
#: otherwise leave the mtime unmoved and be missed (git's "racy" rule).
_RACY_SECS = 2.0

#: Boards whose last read is kept, oldest read dropped first, and the items
#: all kept reads may hold together. The same budgets as the store's listing memo
#: (``work_ledger_store._LISTING_MEMO_BOARDS`` / ``_LISTING_MEMO_ITEMS``): a board too
#: big for that memo is not kept here either.
_KEPT_BOARDS = 256
_KEPT_ITEMS = 10_000


@dataclasses.dataclass(frozen=True)
class _BoardRead:
    """One read of a board. Shared between ticks: callers must not mutate it."""

    items: list[work_ledger.WorkItem]
    all_readable: bool
    #: Each OPEN item's event tail, by item id.
    tails: dict[str, list[work_ledger.WorkEvent]]
    mark: int
    signature: tuple[int, int]
    read_at: float


_BOARD_READS: OrderedDict[str, _BoardRead] = OrderedDict()
_BOARD_READS_LOCK = threading.Lock()


def _read_board(key: str) -> _BoardRead | None:
    """*key*'s items and each open item's event tail, or ``None`` for no readable ledger.

    Serves the last read again while nothing could have written the store since:
    the same ``change_mark`` (every write here), the same directory mtimes (a file
    renamed in by another process), and younger than :data:`_REUSE_MAX_AGE_SECS`.
    Liveness, undelivered reports and staleness are not part of it; the caller
    still judges those every tick.
    """
    started = time.time()
    mark = work_ledger.change_mark(key)
    signature: tuple[int, int] | None
    try:
        items_dir = work_ledger.items_dir(key)
        signature = (items_dir.parent.stat().st_mtime_ns, items_dir.stat().st_mtime_ns)
    except OSError:
        items_dir, signature = None, None
    slot = str(items_dir) if items_dir is not None else ""
    with _BOARD_READS_LOCK:
        kept = _BOARD_READS.get(slot)
    if (
        kept is not None
        and kept.mark == mark
        and kept.signature == signature
        and 0 <= started - kept.read_at < _REUSE_MAX_AGE_SECS
    ):
        return kept

    # After the stat, not before: a listing that joins a walk begun earlier gets that
    # walk's result, which can predate a write by another process the stat already
    # saw. With no walk in flight now, any walk this read leads or joins began after
    # the stat. ``work_ledger_store.list_work_items`` keys its walks the same way.
    with work_ledger._LISTINGS_LOCK:
        fresh_walk = slot not in work_ledger._LISTINGS
    if work_ledger.read_conductor(key) is None:
        with _BOARD_READS_LOCK:
            _BOARD_READS.pop(slot, None)
        return None
    items = work_ledger.list_work_items(key)
    # How many item files EXIST, against how many were readable. ``list_work_items``
    # skips a torn file so one bad item cannot hide the rest, which is right for a
    # board and wrong for the "every item is closed" wake: if the only OPEN item
    # is the unreadable one, every item this tick can see is closed, and the
    # wake would tell the conductor its board is done while work is still live.
    try:
        stored = sum(1 for _ in (items_dir or work_ledger.items_dir(key)).glob("it_*.json"))
    except OSError:
        stored = len(items)
    tails = {
        # One event past the tail, read only as the oldest event's predecessor:
        # without it a repeat rolling into the oldest slot reads as news.
        item.item_id: work_ledger.read_events(key, item.item_id, limit=_EVENT_TAIL + 1)
        for item in items
        if not item.is_terminal
    }
    read = _BoardRead(items, stored <= len(items), tails, mark, signature or (0, 0), started)
    # An item file the listing could not read once is retried next tick rather than
    # kept missing, and so is an empty tail: every item's log starts with its ``create`` event, so an empty
    # one is a read that failed (``read_events`` answers ``[]`` for an I/O error).
    # An empty listing is not kept either: it is also what a failed scan returns,
    # and an empty board costs little to read again.
    keep = (
        fresh_walk
        and bool(items)
        and read.all_readable
        and all(tails.values())
        and signature is not None
        and started - max(signature) / 1e9 >= _RACY_SECS
    )
    with _BOARD_READS_LOCK:
        _BOARD_READS.pop(slot, None)
        if keep and len(items) <= _KEPT_ITEMS:
            _BOARD_READS[slot] = read
            kept_items = sum(len(r.items) for r in _BOARD_READS.values())
            while len(_BOARD_READS) > _KEPT_BOARDS or kept_items > _KEPT_ITEMS:
                kept_items -= len(_BOARD_READS.popitem(last=False)[1].items)
    return read


def has_open_items(conductor_key: str) -> bool:
    """Whether *conductor_key*'s ledger holds at least one non-terminal item.

    What the AutoNudge timer asks before it lets a spent cycle cap or runtime
    budget end a work-ledger watch. Positive evidence only: an unreadable ledger,
    or a torn item file ``list_work_items`` skips, answers False, so doubt leaves
    the loop's own bound in force rather than lifting it, because doubt must not
    keep a watch running past its bound. Read-only; blocking file
    reads, so call it off the event loop.
    """
    try:
        return any(not item.is_terminal for item in work_ledger.list_work_items(conductor_key))
    except Exception:  # noqa: BLE001 - a read fault must leave the bound in force
        logger.debug("work-ledger probe: open-items read failed for %s", conductor_key)
        return False


def items_moved_on(
    conductor_key: str, item_ids: list[str], statuses: dict[str, str | None]
) -> list[str] | None:
    """Whether every one of *item_ids* has MOVED ON on *conductor_key*'s board.

    What the gate asks before it DROPS an owed wake it is holding. An item has
    moved on when it is CLOSED, or -- for an id in *statuses*, the status its
    report brief carried -- when its current reported status is another one: the
    report the wake is news of has been overtaken by a later one. Both answers come
    from the one item read; nothing else is read.

    ``None`` unless every item has moved on, so the wake is delivered. Otherwise
    the ids among them that are still OPEN (moved on by status only), which the
    caller names when it drops the wake: an empty list means every one closed.

    Positive evidence only, in the opposite direction to :func:`has_open_items`:
    an empty list, an item that is absent, and a read that raises all answer
    ``None``, so doubt DELIVERS the wake rather than discarding it. Dropping news
    is the loss that cannot be recovered by waiting; one surplus turn can.

    Read-only; blocking file reads, so call it off the event loop.
    """
    if not item_ids:
        return None
    still_open: list[str] = []
    try:
        for item_id in item_ids:
            item = work_ledger.read_work_item(conductor_key, item_id)
            if item is None:
                return None
            if item.is_terminal:
                continue
            if item_id in statuses and item.status != statuses[item_id]:
                still_open.append(item_id)
                continue
            return None
    except Exception:  # noqa: BLE001 - a read fault must leave the wake deliverable
        logger.debug("work-ledger probe: item-state read failed for %s", conductor_key)
        return None
    return still_open


class SeatFacts(NamedTuple):
    """What the patrol's ``[seats]`` line says, as the store counts seats."""

    #: Open stories holding a seat with no worker bound: bind one now. Pick order.
    ready: tuple[str, ...]
    #: Marked backlog stories (``plan.backlog: true``): each needs a free seat to pull
    #: into. Pick order, so the first is the backlog's next pick.
    backlog: tuple[str, ...]
    #: ``concurrency_cap`` minus the seats held, or ``None`` with no goal recorded
    #: (the store then enforces no cap: ``work_ledger_plan.refuse_if_no_seat``).
    seats_free: int | None
    cap: int | None
    #: One closed item per finished worker session still open: the newest one.
    finished_open: tuple[str, ...]
    #: The crews a finished worker session was on, whatever their liveness: the
    #: crews whose slot lists the next read must take for *crew_slot_open* to answer.
    finished_crews: tuple[str, ...] = ()


def seat_facts(
    conductor_key: str,
    *,
    slot_present: Callable[[str], bool],
    crew_reachable: Callable[[str], bool],
    crew_slot_open: Callable[[str, str], bool] | None = None,
) -> SeatFacts | None:
    """The patrol's ``[seats]`` facts for *conductor_key*, or ``None`` with no ledger.

    Seats are the goal's ``concurrency_cap`` slots, counted the way the store
    refuses on (``work_ledger.count_seated``). An epic and a sub-task hold none and
    are never bound, so neither is named.

    Finished workers are counted per session, not per item: a Conductor may bind a
    new item to the session a closed one used, so a session any open item names is
    that item's worker and never a finished one, and a session several closed items
    shared is one worker, read from the newest of them (:func:`_session`).
    Such a worker is open only on positive evidence: *slot_present* answers for a
    slot that is really there now, or, for a crew-bound item, *crew_slot_open* says
    a FRESH read of that crew's slot list named it, no stored record says a
    ``session_close(crew=)`` closed it, and *crew_reachable* says such a close can
    reach that crew now, since a worker no close can reach would stay on the line
    for good. The hub's stored record alone is no evidence it is open: the puller
    stops reading an item once it closes, so that record is what the slot list said
    while the item was still open, and a chat closed on the crew afterwards would be
    counted for good. No *crew_slot_open*, or a crew whose list was not read, counts
    none.

    Blocking file reads; call it off the event loop. Never raises.
    """
    try:
        record = work_ledger.read_conductor(conductor_key)
        if record is None:
            return None
        items = work_ledger.list_work_items(conductor_key)
        ready: list[work_ledger.WorkItem] = []
        backlog: list[work_ledger.WorkItem] = []
        held = {_session(i) for i in items if not i.is_terminal and i.worker_session_key}
        finished: dict[tuple[str, str], work_ledger.WorkItem] = {}
        for item in items:
            if item.is_terminal:
                session = _session(item)
                if item.worker_session_key and session not in held:
                    newest = finished.get(session)
                    if newest is None or _closed_order(item) > _closed_order(newest):
                        finished[session] = item
            elif not item.worker_session_key:
                if counts_toward_concurrency(item.plan):
                    ready.append(item)
                elif (item.plan or {}).get("level") not in ("epic", "task"):
                    backlog.append(item)
        finished_open = [
            item.item_id
            for item in finished.values()
            if _worker_still_open(conductor_key, item, slot_present, crew_reachable, crew_slot_open)
        ]
        finished_crews = sorted({crew for crew, _slot in finished if crew})
        capped = record.goal_version > 0
        cap = int(record.concurrency_cap) if capped else None
        return SeatFacts(
            ready=tuple(i.item_id for i in sorted(ready, key=pick_key)),
            backlog=tuple(i.item_id for i in sorted(backlog, key=pick_key)),
            seats_free=max(cap - work_ledger.count_seated(items), 0) if cap is not None else None,
            cap=cap,
            finished_open=tuple(sorted(finished_open)),
            finished_crews=tuple(finished_crews),
        )
    except Exception:  # noqa: BLE001 - a read fault leaves the wake without the line
        logger.debug("work-ledger probe: seat read failed for %s", conductor_key)
        return None


def _session(item: work_ledger.WorkItem) -> tuple[str, str]:
    """The worker session *item* names: ``(crew, peer slot)``, or ``("", ledger key)``.

    A local key is folded by ``ledger_key``, since one dashboard session is spelled
    both with and without its ``dashboard_`` prefix; a peer's slot key is its own.
    """
    key = item.worker_session_key or ""
    if item.worker_instance_id:
        return item.worker_instance_id, key
    return "", ledger_key(key)


def _closed_order(item: work_ledger.WorkItem) -> tuple[str, str]:
    return item.closed_at or "", item.item_id


def _worker_still_open(
    conductor_key: str,
    item: work_ledger.WorkItem,
    slot_present: Callable[[str], bool],
    crew_reachable: Callable[[str], bool],
    crew_slot_open: Callable[[str, str], bool] | None = None,
) -> bool:
    """Whether closed *item*'s worker session is positively known to be open."""
    key = item.worker_session_key or ""
    if item.worker_instance_id:
        if crew_slot_open is None:
            return False
        stored = work_ledger.read_remote_state(conductor_key, item.item_id)
        if (
            stored is not None
            and stored.closed
            and stored.binding in (None, work_ledger.binding_id(item))
        ):
            # ``session_close(crew=)`` marked it: gone now, before the next list read.
            return False
        try:
            return crew_slot_open(item.worker_instance_id, key) and crew_reachable(
                item.worker_instance_id
            )
        except Exception:  # noqa: BLE001 - an unreadable list or registry proves nothing
            return False
    for candidate in (key, f"dashboard_{key}"):
        try:
            if slot_present(candidate):
                return True
        except Exception:  # noqa: BLE001 - an unreadable slot table proves nothing open
            return False
    return False


def worker_report_revision(items: list[work_ledger.WorkItem]) -> str:
    """A digest of each item's newest WORKER report: the one rule both readers share.

    The quiet floor (:attr:`WorkLedgerProbe.revision`) and the person-wait hold
    (:func:`person_wait_fingerprint`) both ask "has a worker said anything since the
    conductor last looked?", so both read this. Worker-owned fields only, not the
    event tail: the conductor's own writes are things it already knows, and eight of
    them would push the newest report out of a tail. Every report moves
    ``last_report_at``, so a report that repeats the last one still counts. A ledger
    with no report yet answers :data:`_NO_REPORTS`, never empty.
    """
    newest_report: dict[str, str] = {}
    for item in items:
        if item.last_report_at:
            newest_report[item.item_id] = json.dumps(
                [item.last_report_at, item.status, item.summary], default=str
            )
    return ledger_wake.revision(newest_report) or _NO_REPORTS


def person_wait_fingerprint(
    conductor_key: str,
    *,
    worker_closed: Callable[[str], bool] | None = None,
    worker_unread: UnreadResolver | None = None,
) -> str | None:
    """The ledger's fingerprint when every open item waits on a person, else ``None``.

    What the AutoNudge timer asks before a work-ledger watch spends a turn: an open
    item that is ``blocked`` or ``question`` with a ``reason`` of ``approval`` or
    ``needs_human`` cannot move until someone acts, and when every open item is one,
    the patrol has nothing to read that its last turn did not. The fingerprint IS
    :func:`worker_report_revision`, the digest the quiet floor uses, so a worker's
    report -- even one that stays blocked, because ``last_report_at`` moves -- changes
    it and the conductor's own writes do not. The timer holds only while it equals the
    copy taken at the loop's last delivered turn (``ledger_seen_fp``), which the timer
    keeps apart from the floor's ``ledger_delivered_revision`` because the two are
    forgotten at different times: the hold's copy is read at the top of the tick and
    cleared when a cycle never starts, fails, or a person presses Nudge.

    An item whose worker session is gone (*worker_closed*) is not a wait on a person:
    nobody is left to answer its approval, so the patrol must run and the probe's
    stall wake must reach the conductor. A worker's ``work_report`` / ``work_brief``
    that never reached the ledger (:func:`kiro_crew.work_ledger.read_undelivered`)
    moves no report field, so its record is folded into the fingerprint: each new
    failure releases the hold once, for the probe's undelivered wake. A message of
    the conductor's that has sat unread past ``ledger_wake.UNREAD_WAKE_SECS``
    (*worker_unread*) is folded the same way, for the probe's unread wake, and so is
    a worker's note that has sat unread that long in the conductor's own queue, for
    its ``report_unread`` wake.

    Positive evidence only, like :func:`has_open_items`: no open item, a torn item
    file, an unreadable header or a read that raises all answer ``None``, so doubt
    leaves the loop firing as it always has. Blocking file reads; call it off-loop.
    """
    try:
        record = work_ledger.read_conductor(conductor_key)
        if record is None:
            return None
        items = work_ledger.list_work_items(conductor_key)
        stored = sum(1 for _ in work_ledger.items_dir(conductor_key).glob("it_*.json"))
        if stored > len(items):
            return None
        open_items = [item for item in items if not item.is_terminal]
        if not open_items:
            return None
        # Only a seated item can wait on a person: an epic, a sub-task or a backlog
        # item is never bound. A backlog story is the conductor's next move while a
        # seat is free, so the patrol holds only when none is.
        seated = [
            i for i in open_items if i.worker_session_key or counts_toward_concurrency(i.plan)
        ]
        pullable = any(
            (i.plan or {}).get("level") not in ("epic", "task") and (i.plan or {}).get("backlog")
            for i in open_items
            if not i.worker_session_key
        )
        if pullable and (record.goal_version <= 0 or len(seated) < record.concurrency_cap):
            return None
        open_items = seated
        if not open_items:
            return None
        if not all(
            item.status in WORK_REASON_STATUSES and item.reason in WORK_BLOCKED_REASONS
            for item in open_items
        ):
            return None
        remote = [item for item in open_items if item.worker_instance_id]
        if remote and not (
            work_preview.remote_dispatch()
            and all(work_ledger.remote_pull_fresh(conductor_key, item) for item in remote)
        ):
            # A remote worker's reports reach this board through the pull the
            # patrol tick runs before this read (``remote_puller.pull_on_patrol``).
            # While its last pull is fresh the fields here stand for the peer's and
            # a new report moves the fingerprint like a local one. A stale, failed
            # or missing pull, or the switch off (no pull), could hold the patrol
            # past the report that moves the item, so the patrol runs instead: the
            # liveness fallback.
            return None
        closed = worker_closed or _always_open
        if any(_worker_gone(conductor_key, item, closed) for item in open_items):
            return None
        # A worker whose report the harness never delivered has news the report
        # fields do not carry, so its record joins the fingerprint: a new failure
        # releases the hold for the tick that brings it, and the patrol holds again
        # once that turn has seen it.
        undelivered: dict[str, str] = {}
        for item in open_items:
            lost = work_ledger.read_undelivered(conductor_key, item)
            if lost is not None:
                undelivered[item.item_id] = lost["at"]
        revision = worker_report_revision(items)
        if undelivered:
            revision = f"{revision}|undelivered:{ledger_wake.revision(undelivered)}"
        # The same for a message that has sat unread past the threshold, either way:
        # the conductor's in its worker's queue, or the worker's in the conductor's.
        # Its reader has not seen it, so the probe's unread wake must run.
        unread = _overdue_unread(conductor_key, open_items, worker_unread)
        if unread:
            revision = f"{revision}|unread:{ledger_wake.revision(unread)}"
        # The host posture is news no report carries either (rfc-host-memory-guard.md
        # §5.2): a change of the announced posture, a further fall at its level, or an
        # open item's worker growth step releases the hold for the tick that wakes on
        # it. A flip the notifier holds back announces nothing and releases nothing.
        from kiro_crew.notifications import resource_pressure

        # The same two reads as ``_posture_observations``, with its shortcut.
        posture, causes = resource_pressure.current_posture(), resource_pressure.posture_causes()
        if posture is None:
            return revision
        growth = resource_pressure.worker_growth()
        steps = {
            item.item_id: growth[key][0]
            for item in open_items
            if not item.worker_instance_id
            and (key := ledger_key(item.worker_session_key or "")) in growth
        }
        worse = resource_pressure.worsened()
        revision = f"{revision}|{_posture_token(posture[0], causes)}:{worse[0] if worse else ''}"
        return f"{revision}|growth:{ledger_wake.revision(steps)}" if steps else revision
    except Exception:  # noqa: BLE001 - a read fault must never hold a patrol
        logger.debug("work-ledger probe: person-wait read failed for %s", conductor_key)
        return None


def _overdue_unread(
    conductor_key: str, items: list[work_ledger.WorkItem], resolver: UnreadResolver | None
) -> dict[str, str]:
    """``{item id: oldest unread id}`` for each local item whose worker has left a
    message of *conductor_key*'s unread past the wake threshold, or took one into a
    turn that failed without confirming it, and ``{report_unread:<item id>: id}`` for
    each whose own note has sat unread that long in *conductor_key*'s queue: the
    waits the probe wakes for."""
    if resolver is None:
        return {}
    found: dict[str, str] = {}
    for item in items:
        if item.worker_instance_id or not item.worker_session_key:
            continue
        worker = item.worker_session_key
        try:
            answer = resolver(worker, conductor_key)
        except Exception:  # noqa: BLE001 - a slot read never holds or fails a tick
            answer = None
        if answer is not None and answer[2] and ledger_wake.is_unread_overdue(answer[1], answer[2]):
            found[item.item_id] = answer[2]
        try:
            report = resolver(conductor_key, worker)
        except Exception:  # noqa: BLE001 - a slot read never holds or fails a tick
            report = None
        queued = None if report is None else _overdue_report(report)
        if queued is not None:
            found[f"{_REPORT_UNREAD_KEY}:{item.item_id}"] = queued[2]
    return found


def _overdue_report(
    answer: tuple[int, float | None, str, int, tuple[int, float | None, str] | None],
) -> tuple[int, float | None, str] | None:
    """The queued part of a conductor's *answer* (:data:`UnreadResolver`) when its
    worker's note there needs the conductor woken: one with an identity, waiting
    past the threshold. ``None`` otherwise.

    Only the queue counts, ages and keys this wake. A steer of the worker's (unread,
    unconfirmed, or settled unconfirmed by a failed turn) is in the conductor's turn
    already, where the wake itself would go, so a count, an age or an id taken from
    one would wake for a note in no queue, or spend the wake a queued note needs."""
    queued = answer[4]
    if queued is None:
        return None
    count, oldest_secs, oldest_id = queued
    if count > 0 and oldest_id and ledger_wake.is_unread_overdue(oldest_secs):
        return queued
    return None


def _worker_gone(
    conductor_key: str, item: work_ledger.WorkItem, closed: Callable[[str], bool]
) -> bool:
    """Whether *item*'s worker session is gone. A remote item answers from its stored
    pull record (``remote_liveness``), never from this gateway's slot table, where
    the peer's key names nothing."""
    remote = work_ledger.remote_liveness(conductor_key, item)
    if remote is not None:
        return remote[1]
    return closed(item.worker_session_key or "")


def _conductor_key(raw: object) -> str:
    """The conductor session key named by a watch's config message."""
    text = raw if isinstance(raw, str) else ""
    try:
        config = json.loads(text) if text.strip() else None
    except ValueError as exc:
        raise ValueError(f"work-ledger watch config is not JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("work-ledger watch config must be a JSON object")
    key = str(config.get("conductor") or "").strip()
    if not key:
        raise ValueError("work-ledger watch config needs a 'conductor' session key")
    return key


def person_wait_asked(conductor_key: str) -> bool:
    """Whether the conductor relayed every open item's question with a current ``ask``.

    The person-wait hold's second half. The Board lists a person wait only with a
    current ``ask`` record (``work_vocab.ask_is_current``: no report after the newest
    ``ask`` event), so the hold does too: a question the conductor has not relayed,
    or one a newer report superseded, is still the conductor's, and holding its
    patrol would stall the crew while the Board says nothing needs the person.

    Kept apart from :func:`person_wait_fingerprint` on purpose: the fingerprint
    covers worker-owned fields only, so the conductor's own ``work_ask_record`` write
    in the relay turn does not move it, and the next tick can hold at once.
    Positive evidence only: a read that raises answers False, so doubt never holds.
    Blocking file reads; call it off-loop.
    """
    try:
        open_items = [
            item for item in work_ledger.list_work_items(conductor_key) if not item.is_terminal
        ]
        return bool(open_items) and all(
            item.ask
            and ask_is_current(
                [
                    event.to_dict()
                    for event in work_ledger.read_events(
                        conductor_key, item.item_id, limit=_ASK_TAIL
                    )
                ]
            )
            for item in open_items
        )
    except Exception:  # noqa: BLE001 - a read fault must not hold the patrol
        logger.debug("work-ledger probe: ask read failed for %s", conductor_key)
        return False
