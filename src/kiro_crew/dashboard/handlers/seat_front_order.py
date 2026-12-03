"""The owner's order on a board: the gateway's one transaction that records it.

An order is the owner's own message typed in a board's front chat
(``dashboard/seat_front.py``). :func:`record_order` is called by the gateway's own
delivery (``dashboard/seat_front_delivery``) before the message is handed to the
board's chat, and by nothing else: no route serves it, so no agent call, tool or app
can write one. It follows the person's steer (``record_person_steer_result``): the
board lock, the dirty check, the fit probe, the commit, one ``work/recorded`` entry,
and the undo when that entry does not land.

The entry is a person's ``steer`` that names no item, which is what tells an order
from a steer into a crew member: ``event`` is the text, ``event_id`` and ``event_ts``
are the order's id and time, and ``artifacts.front`` is the chat it was typed in. The
fold (``crew_log/projection_work``) restores the board's orders from those entries.

Every ledger helper is read through ``kiro_crew.dashboard.handlers.work_ledger``, the
routes' own facade, so a patch of a name there reaches this write too.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from kiro_crew import work_ledger
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.work_ledger import WorkLedgerError

logger = logging.getLogger(__name__)

#: The audit operation of an order write.
ORDER_OPERATION = "seat_front.order"
#: Why no order was written: the seat holds no board (purged, or never set a goal).
ORDER_NO_BOARD = "no_board"
#: Why no order was written: the entry would not fit one crew-log line.
ORDER_TOO_LARGE = "order_too_large"


def order_text(message: str) -> str:
    """*message* as an order holds it: cleaned whole, and only then cut at the store's cap.

    The text takes the road a person's steer takes to a board
    (``crew_workers._steer_text``, a registered output path), so a secret that
    straddles the cap is gone before the cut and leaves no first half behind. Then
    the crew log's own text pass, so the board's cache and its entry hold the same
    bytes.
    """
    from kiro_crew.dashboard.handlers import crew_workers

    cleaned = crew_log_emit.safe_work_fields({"event": crew_workers._steer_text(message)})["event"]
    return str(cleaned)[: work_ledger.MAX_EVENT_TEXT_CHARS]


def _denied(board_key: str, front_key: str, why: str) -> tuple[None, str]:
    routes._audit(board_key, ORDER_OPERATION, "denied", resources=front_key, error=why)
    return None, why


async def record_order(
    state: Any, board_key: str, front_key: str, message: str, *, id_salt: str = ""
) -> tuple[dict[str, str] | None, str]:
    """One order on *board_key*'s board for the owner's *message* typed in *front_key*.

    Returns ``(order, "")`` once the order is committed and its crew-log entry has
    landed, or ``(None, why)`` with nothing left written. Never raises for a refusal
    the board can state; the caller decides what a missing order means.
    """
    if not crew_log_emit.enabled():
        return _denied(board_key, front_key, routes.STEER_CREW_LOG_OFF)
    unit = await asyncio.to_thread(routes._steer_unit, state, (), board_key)
    if not unit:
        return _denied(board_key, front_key, routes.STEER_NO_UNIT)
    text = order_text(message)
    async with routes._board_lock(board_key):
        if await routes._refuse_if_dirty(board_key, board_key, ORDER_OPERATION) is not None:
            return None, routes.STEER_NOT_RECORDED
        _item, probe_board = await asyncio.to_thread(
            routes._current_item_and_board, board_key, None
        )
        if probe_board is None:
            return _denied(board_key, front_key, ORDER_NO_BOARD)
        probe, invalid = routes._entry_probe_with_baseline(
            board_key,
            None,
            probe_board,
            actor="person",
            by=board_key,
            action="steer",
            generation=routes._WIDEST_HEX_ID,
            event=routes._WIDEST_EVENT_TEXT,
            event_kind="steer",
            event_id=routes._WIDEST_HEX_ID,
            event_ts=routes._WIDEST_STAMP,
            artifacts={"front": front_key},
        )
        if invalid is not None or probe is None or not crew_log_emit.work_entry_fits(probe):
            return _denied(board_key, front_key, ORDER_TOO_LARGE)

        # Commit then record as one drained transaction, as the person's steer is: a
        # cancellation between the two would leave an order the log never held.
        async def _commit_and_record() -> tuple[dict[str, str] | None, str]:
            snapshot = await asyncio.to_thread(work_ledger.snapshot_for_write, board_key)
            try:
                result = await asyncio.to_thread(
                    functools.partial(
                        work_ledger.apply_order, board_key, front_key, text, id_salt=id_salt
                    )
                )
            except WorkLedgerError:
                return _denied(board_key, front_key, ORDER_NO_BOARD)
            order = result["order"]
            established, board = await routes._board_header(board_key, result["conductor"])
            landed = established and await asyncio.to_thread(
                crew_log_emit.on_work_recorded,
                unit,
                routes._entry_with_baseline(
                    board_key,
                    None,
                    board,
                    actor="person",
                    by=board_key,
                    action="steer",
                    generation=getattr(board, "generation", None) or None,
                    event=order["text"],
                    event_kind="steer",
                    event_id=order["id"],
                    event_ts=order["ts"],
                    artifacts={"front": order["front"]},
                ),
            )
            if not landed:
                await routes._refuse_unrecorded(
                    board_key, ORDER_OPERATION, None, board_key, snapshot
                )
                return None, routes.STEER_NOT_RECORDED
            routes._audit(board_key, ORDER_OPERATION, "ok", resources=front_key)
            return dict(order), ""

        return await routes._drain_before_cancelling(_commit_and_record())
