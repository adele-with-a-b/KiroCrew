"""Hold a peer's message to a cold chat during the restore, and deliver it at its turn.

On the boot this was built for, 14 of 18 first turns were started by a conductor's
``session_send`` to an idle worker, unpaced, beside the gateway's own paced wakes.
So while the process's restore is open (``kiro_crew.boot_restore``), a peer's
message (a ``session_send``, a broadcast row) to an idle chat that has no live
session does not start the chat's turn. It is queued on the chat, as a message to
a busy chat is, and the chat takes ONE turn on the boot pacer
(``chat:<slot key>``). When the turn is released the queue's head starts, through
the same drain an idle chat's queued message takes (``_deliver_idle``).

* Never lost: the queue entry is the message's record from the moment it is held,
  written to disk like every queued message (``enqueue_or_run_prompt``) and covered
  by the sender's receipt; a release that cannot start it leaves it queued for the
  next drain.
* Never doubled: the queue is the one owner of the entry. A turn the chat starts
  meanwhile (the person typing, which never waits here) drains it at its end, and
  the release then finds the chat running and starts nothing.
* Bounded: the pacer's own bound (``BOOT_RESTORE_BOUND_SECS``) ends the readings,
  after which the rest drain two seconds apart.

A chat with a live session takes the message at once: no session starts.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew import boot_restore

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.autonudge_service.boot_pacer import BootPacer
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

#: The entry a held chat takes on the boot pacer.
ENTRY_PREFIX = "chat:"


def entry_id(slot: "_ChatSlot") -> str:
    return ENTRY_PREFIX + slot.key


def holds(state: "DashboardState", slot: "_ChatSlot") -> bool:
    """Whether a peer's message to *slot* is held for the restore now.

    The restore is open, the chat runs no turn and no session is live for it, so
    the message would start a session cold.
    """
    if boot_restore.restoring_pacer() is None or slot.running:
        return False
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        live = state.sessions.has_session(effective_session_key(slot)) is True
    except Exception:  # noqa: BLE001 - an unreadable registry holds nothing back
        logger.debug("boot hold: could not read the session registry", exc_info=True)
        return False
    return not live


def _conducts(slot: "_ChatSlot") -> bool:
    """Whether *slot* is a Crew Mode root: its turn goes ahead of the rest."""
    try:
        from kiro_crew import crew_mode

        return bool(crew_mode.slot_is_crew_mode_root(slot))
    except Exception:  # noqa: BLE001 - a fault costs the order only
        return False


def release_at_turn(state: "DashboardState", slot: "_ChatSlot") -> None:
    """Give held *slot* its turn on the pacer; start its queue when released.

    One turn per chat: a second message held while the first waits rides the same
    turn, and the drain at its turn's end takes it.
    """
    pacer = boot_restore.pacer()
    if pacer.queued(entry_id(slot)):
        return
    pacer.queue([entry_id(slot)], first=_conducts(slot))
    task = asyncio.ensure_future(_release(state, slot, pacer))
    background = getattr(state, "_background_tasks", None)
    if background is not None:
        background.add(task)
        task.add_done_callback(background.discard)


async def _release(state: "DashboardState", slot: "_ChatSlot", pacer: "BootPacer") -> None:
    from kiro_crew.dashboard.chat_runner import (
        _gateway_shutdown_requested,
        _start_next_queued_turn,
        idle_slot_admits_drain,
    )

    # The pacer the turn was queued on: a released one is not looked up again,
    # which would build an empty one.
    await pacer.wait_turn(entry_id(slot))
    try:
        async with slot._lock:
            if _gateway_shutdown_requested(state) or not slot._queue:
                return
            if not idle_slot_admits_drain(state, slot):
                # Running (a person's turn drains it at its end), closing, or held
                # for another reason: the entry waits in the queue as before.
                return
            slot._turn_admission_reserved = True
            try:
                started = await _start_next_queued_turn(state, slot)
            finally:
                slot._turn_admission_reserved = False
        if started:
            state.push_slots_update()
    except Exception:
        logger.warning("boot hold: could not start the held queue of %s", slot.key, exc_info=True)
