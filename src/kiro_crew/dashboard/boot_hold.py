"""Hold a peer's message to a cold chat during the restore, and deliver it at its turn.

A conductor's messages to idle workers start most of a restore's sessions. So while
the process's restore is open (``kiro_crew.boot_restore``), a peer's message (a
``session_send``, a broadcast row, a steer's queued fallback, a note proven at slot
restore) to an idle chat that has no live session does not start the chat's turn.
It is queued on the chat, as a message to a busy chat is, and the chat takes ONE
turn on the boot pacer (``chat:<slot key>``). When the turn is released the queue's
head starts, through the same drain an idle chat's queued message takes.

:func:`holds` is the one test of whether a message is held: the delivery
(``session_deliver._deliver_peer``) queues on it, and ``session_send`` reads it with
no await between, so a held note keeps the queue cap and a broadcast's replacement
of its older unread note, and its sender is told it is held.

* Delivered once: the queue is the one owner of the entry. A turn the chat starts
  meanwhile (the person typing, which never waits here) drains it at its end, and
  the release then finds the chat running and starts nothing.
* Some wait for a person instead, as any queued message does: a note whose chat
  was closed or replaced while held stays a card in that chat, and its sender is
  not told; after a restart, a note with no sender receipt (a steer's queued
  fallback) comes back as a card; and nothing starts while memory preparation has
  failed. An entry past ``MAX_DURABLE_QUEUE_ENTRIES`` is not written to disk, so a
  restart before it runs drops it, with a warning in the gateway log.
* Bounded: the release first waits out memory preparation, a wait outside the
  pacer's bound, and then queues and waits in one call (``take_turn``), so no entry
  is queued with no waiter. That waiter gives up on a head that does not move by the
  bound plus ``BOOT_STUCK_HEAD_SECS`` (``boot_pacer``).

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
    name = "boot-hold:" + entry_id(slot)
    background = getattr(state, "_background_tasks", None)
    if any(task.get_name() == name and not task.done() for task in background or ()):
        return
    # The pacer of this restore: a released one is not looked up again at the
    # release, which would build an empty one.
    task = asyncio.create_task(_release(state, slot, boot_restore.pacer()), name=name)
    if background is not None:
        background.add(task)
        task.add_done_callback(background.discard)


async def _release(state: "DashboardState", slot: "_ChatSlot", pacer: "BootPacer") -> None:
    from kiro_crew.dashboard.chat_runner import (
        _gateway_shutdown_requested,
        _start_next_queued_turn,
        idle_slot_admits_drain,
    )
    from kiro_crew.memory_startup import wait_for_memory_preparation

    try:
        # Released before memory is prepared, the turn would park and start with
        # every other parked chat when preparation ends.
        await wait_for_memory_preparation(
            lambda: getattr(state, "memory_startup_task", None), bounded=False
        )
    except Exception:  # noqa: BLE001 - nothing starts; the note stays queued
        logger.warning("boot hold: %s keeps its note: memory is not ready", slot.key)
        return
    await pacer.take_turn(entry_id(slot), first=_conducts(slot))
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
