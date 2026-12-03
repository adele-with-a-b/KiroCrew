"""Which chat is the front of which seat.

A SEAT is a persistent conductor mode chat that owns a board (a work ledger). Every
report and every check-in opens a turn in it, so the owner's own lines are hard to
find there. A FRONT is a small second chat the owner types in: the owner's own typed
message in a front reaches its seat as if typed in the seat
(``seat_front_delivery``). One record names one front for one seat, and one seat for
one front.

The record lives beside the session managers' record, in one small JSON file under
the data home's ``crew-log`` root, keyed by the seat's slot key:

    {"chat-seat": {"front": "chat-front", "seat_tab": "<tab id>", "front_tab": "<tab id>"}}

The ``crew-log`` root is hidden from every sandboxed process and fenced from the
agent's own file tools, so no session can write itself a front or a seat. Only the
gateway writes the file, and only on the owner's own typed command
(``seat_front_delivery.link_command``).

The tab ids are the two chats' tab identities when the link was set. A chat reopened
from History gets a new tab id, and its record follows it (:func:`rebind_resumed`).
A record whose tab ids do not match the live chats delivers nothing: another chat
under an old key, or a record edited by hand, reaches no seat, and the front says so
(``seat_front_delivery``). A malformed record and an unreadable file name no front
at all.

The record is dropped when either chat is closed for good (:func:`forget_closed`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import data_home
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

FILENAME = "seat_fronts.json"

#: The refusal for a patrol or an auto-nudge asked for on a recorded front
#: (``autonudge_service.mutations.add``, the one seam every arm goes through).
NO_CHECK_IN = (
    "this chat is linked to another with /front: the owner's typed messages go from "
    "it to the linked chat, and no check-in is armed on it"
)

_lock = threading.Lock()
#: Serializes every decide-then-write on the records across awaits: a link's checks
#: and its write, a removal, a close.
LINK_LOCK = LoopBoundLock()
#: ``(path, records)`` for the file last read or written, so a test that moves the data
#: home gets a fresh read.
_cache: "tuple[Path, dict[str, Any]] | None" = None


def _path() -> Path:
    return data_home() / "crew-log" / FILENAME


def _read(path: Path) -> "dict[str, Any]":
    try:
        data = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("seat fronts: %s is unreadable; no chat is a front", path)
        return {}
    if not isinstance(data, dict):
        logger.warning("seat fronts: %s is not an object; no chat is a front", path)
        return {}
    return data


def load() -> "dict[str, Any]":
    """Every record, read from disk on the first call and from memory after it.

    Blocking on the first call. A published snapshot is never mutated, so a read
    needs no lock.
    """
    global _cache
    path = _path()
    cached = _cache
    if cached is not None and cached[0] == path:
        return cached[1]
    with _lock:
        if _cache is None or _cache[0] != path:
            _cache = (path, _read(path))
        return _cache[1]


def loaded() -> "dict[str, Any] | None":
    """The records as last read or written, ``None`` before any read. No I/O.

    For a reader that must not block (the slot list): it asks :func:`load` off the
    loop when this answers ``None``, and it still asks :func:`seat_of_front` before
    it acts on a record.
    """
    cached = _cache
    return cached[1] if cached is not None else None


def reset_cache() -> None:
    """Forget the cached records, so the next read comes from disk (a restart, in tests)."""
    global _cache
    with _lock:
        _cache = None


def write(changes: "Mapping[str, tuple[str, str, str] | None]") -> None:
    """Apply *changes* and persist them: ``seat -> (front, seat_tab, front_tab)``, or ``None``.

    Blocking. The file is replaced atomically before the cache, so no reader sees a
    link the disk does not hold. Raises what the write raises, with nothing changed.
    """
    global _cache
    path = _path()
    with _lock:
        records = dict(_cache[1]) if _cache is not None and _cache[0] == path else _read(path)
        for seat, change in changes.items():
            if change is None:
                records.pop(seat, None)
            else:
                records[seat] = {"front": change[0], "seat_tab": change[1], "front_tab": change[2]}
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(records, indent=1, sort_keys=True) + "\n")
        _cache = (path, records)


def _record(seat_key: str) -> "tuple[str, str, str] | None":
    """``(front, seat_tab, front_tab)`` recorded for *seat_key*, or ``None`` when unusable."""
    record = load().get(seat_key)
    if not isinstance(record, Mapping):
        return None
    front, seat_tab, front_tab = (
        record.get("front"),
        record.get("seat_tab"),
        record.get("front_tab"),
    )
    if not (isinstance(front, str) and front and isinstance(seat_tab, str) and seat_tab):
        return None
    if not isinstance(front_tab, str) or not front_tab or front == seat_key:
        return None
    return front, seat_tab, front_tab


def _tab(slot: Any) -> str:
    return str(getattr(slot, "_tab_id", "") or "")


def recorded_front(seat_key: str) -> str:
    """The front key recorded for *seat_key*, whatever is live, or ``""``."""
    record = _record(seat_key)
    return record[0] if record is not None else ""


def recorded_seat(front_key: str) -> str:
    """The seat key whose record names *front_key* as its front, or ``""``."""
    if not front_key:
        return ""
    for seat in load():
        record = _record(seat)
        if record is not None and record[0] == front_key:
            return seat
    return ""


def is_front(slot_key: str) -> bool:
    """Whether a record names *slot_key* as a front, live or not.

    The answer for arming a check-in: a recorded front gets no patrol and no
    auto-nudge, and a record that matches no live chat still says no.
    """
    return bool(recorded_seat(slot_key))


def seat_of_front(slots: "Mapping[str, Any]", front_key: str) -> str:
    """The seat *front_key* delivers to now, or ``""``.

    Only when both chats are open under the tab ids the link was set for; any other
    record decides nothing, and the front is then an ordinary chat.
    """
    seat_key = recorded_seat(front_key)
    record = _record(seat_key) if seat_key else None
    if record is None:
        return ""
    seat, front = slots.get(seat_key), slots.get(front_key)
    if seat is None or front is None:
        return ""
    if _tab(seat) != record[1] or _tab(front) != record[2]:
        return ""
    return seat_key


async def link(seat: Any, front: Any) -> None:
    """Record *front* as *seat*'s front. The caller holds :data:`LINK_LOCK` and has checked.

    Raises ``ValueError`` for a chat with no tab identity: its record could match
    no live chat, so nothing is written.
    """
    if not _tab(seat) or not _tab(front):
        raise ValueError("a chat without a tab identity cannot be linked")
    await asyncio.to_thread(write, {seat.key: (front.key, _tab(seat), _tab(front))})


async def unlink(seat_key: str) -> bool:
    """Drop *seat_key*'s record. Answers whether there was one. Caller holds the lock."""
    if seat_key not in load():
        return False
    await asyncio.to_thread(write, {seat_key: None})
    return True


async def rebind_resumed(slot_key: str, archived_tab: str, tab: str) -> None:
    """Keep a link on a chat reopened from History. Best-effort; never raises.

    A reopen gives the chat the new tab id *tab*, and a record naming the old one
    reaches no seat. Rebound only where the record named *archived_tab*, the tab id
    the archived transcript carries, for *slot_key* as the seat or as the front:
    the same test the session managers' record applies on a reopen.
    """
    if not slot_key or not archived_tab or not tab or tab == archived_tab:
        return
    try:
        async with LINK_LOCK:
            records = await asyncio.to_thread(load)
            moved: dict[str, tuple[str, str, str]] = {}
            for seat in records:
                record = _record(seat)
                if record is None:
                    continue
                front, seat_tab, front_tab = record
                if seat == slot_key and seat_tab == archived_tab:
                    moved[seat] = (front, tab, front_tab)
                elif front == slot_key and front_tab == archived_tab:
                    moved[seat] = (front, seat_tab, tab)
            if moved:
                await asyncio.to_thread(write, moved)
    except Exception as exc:  # noqa: BLE001 - the reopen stands either way
        logger.warning("seat fronts: link of reopened %s not kept: %s", slot_key, exc)


async def forget_closed(slot_key: str) -> None:
    """Drop every record naming *slot_key*, as seat or as front: the chat closed for good.

    Best-effort and never raises: a close has already committed.
    """
    try:
        async with LINK_LOCK:
            records = await asyncio.to_thread(load)
            gone = {
                seat: None
                for seat, record in records.items()
                if seat == slot_key
                or (isinstance(record, Mapping) and record.get("front") == slot_key)
            }
            if gone:
                await asyncio.to_thread(write, gone)
                logger.info("seat fronts: %s closed; %d link(s) dropped", slot_key, len(gone))
    except Exception as exc:  # noqa: BLE001 - the close stands either way
        logger.warning("seat fronts: link of closed %s not dropped: %s", slot_key, exc)
