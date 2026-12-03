"""The owner's orders on a board: the store's one write.

An order is the owner's own message typed in the board's front chat
(``dashboard/seat_front.py``). The gateway writes one before it hands the message to
the board's chat (``dashboard/handlers/seat_front_order.record_order``), in the
shape a person's ``steer`` on an item has: the time, the chat it was typed in, and
the text, already redacted by the caller and cut here at the event cap. It is a
header write, like a release: no item and no item event. No conductor action and no
worker report reaches this function.

:mod:`kiro_crew.work_ledger` binds every name defined here, so each one reads,
imports and patches as ``kiro_crew.work_ledger.<name>``.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.work_ledger_records import ConductorRecord, _now_iso
from kiro_crew.work_ledger_store import (
    _CONDUCTOR_FILE,
    _existing_conductor_lock,
    _header_under_lock,
    _write_record,
    conductor_dir,
)
from kiro_crew.work_vocab import WORK_ORDER_TEXT_CHARS, coerce_orders, work_event_id

#: The ``kind`` an order's id is addressed under, beside an item event's kinds.
ORDER_ID_KIND = "order"


def apply_order(slot_key: str, front: str, text: Any, *, id_salt: str = "") -> dict[str, Any]:
    """Append one order to *slot_key*'s board header and answer it.

    *front* is the key of the chat the owner typed in. *id_salt* tells apart two
    orders with the same text in the same second (the caller passes a value of its
    own per message). Returns ``{"conductor": record, "order": {id, ts, front, text}}``.
    Raises ``WorkLedgerError`` (``no_ledger``) when the board is gone.
    """
    checked_text = text[:WORK_ORDER_TEXT_CHARS] if isinstance(text, str) else ""
    checked_front = front if isinstance(front, str) else ""
    with _existing_conductor_lock(slot_key):
        live: ConductorRecord = _header_under_lock(slot_key, "no order can be recorded in it")
        ts = _now_iso()
        order = {
            "id": work_event_id(ts, checked_front, ORDER_ID_KIND, checked_text, status=id_salt),
            "ts": ts,
            "front": checked_front,
            "text": checked_text,
        }
        live.orders = coerce_orders([*live.orders, order])
        _write_record(conductor_dir(slot_key) / _CONDUCTOR_FILE, live.to_dict())
    return {"conductor": live, "order": order}
