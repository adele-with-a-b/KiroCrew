"""An ask the seat raised in an answer its front shows counts on the front's row.

A line the owner types in a front runs in its seat, and the seat's answer is copied
into the front (``seat_front_answer``). When that answer asks the owner something,
the owner reads the question in the front and answers it there by typing. This
module moves the ask from the seat's ``needs_you`` to the front's, on every slot
list, so one ask is counted once, on the row where the owner answers it.

**What moves.** Of the asks the seat's row was built from:

* the newest reply's ask (its labels, its ``[OPTIONS:]`` line) when a copy in the
  front names that reply's row in ``meta.rows``; the ask's row on the front is the
  copy row;
* each waiting record of an app's store whose asking row is a copied row; its row
  on the front is that copy row;
* a question card that does not block the turn, when a pointer row in the front
  names its card id; its row on the front is the pointer row.

**What stays on the seat.** A tool approval and a blocking question card, which
are decided in the seat; every ask no copy holds (a turn nobody typed, a worker's
report, a record of a row that was not copied).

**Counted once.** A waiting record of the front's own chat that names the row an
ask moved onto is the app's reading of that ask, so it is left out. Any other
record of the front counts as the front's own.

**When.** Only while the link holds. The record and the two chats' tab ids are
read from memory on every list, so a removed link and a closed chat act on the
next one. The conditions that read a file (who owns a board, who is a bound
worker) are asked off the loop (``seat_front_delivery._link_state``), at most once
per :data:`RECHECK_SECS` per link, and the last answer is used until the next one
lands; a changed answer pushes the list. With no answer yet, with the record not
read yet, with a row missing, or when either row is a Crew Mode worker's, nothing
moves: the ask stays on the seat.

**Cost.** :func:`note` runs in each row's projection: with no record it is one
attribute read. The step with no record is the same read. With a link it reads the
two rows' noted parts and the front's rows, at most the newest :data:`SCAN_ROWS`
of what the sidebar summary already holds (never a pending window), memoized on
that list's length and last row. Nothing is stored and no row is written: after a
restart the same rows give the same counts.

The step runs before the Crew Mode step in :func:`settle_rows`, because that one
adds a worker's approvals to the conductor's row as a sum that cannot be taken
apart again. A fault costs this step only: every row keeps the value it had.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from kiro_crew.dashboard import seat_front
from kiro_crew.dashboard.needs_you import FIELD, Ask, StoreView, needs_you_of, settle_crew_rows

logger = logging.getLogger(__name__)

#: How many of the front's newest rows are read for copies and pointers. A copy
#: further back moves nothing: its ask stays on the seat.
SCAN_ROWS = 200
#: The oldest answer about a link's file-read conditions a list still uses before
#: it asks again.
RECHECK_SECS = 5.0

_clock = time.monotonic


class _Parts(NamedTuple):
    """The asks one row's ``needs_you`` was built from, kind by kind."""

    slot: Any
    approvals: tuple[Ask, ...]
    #: ``(card id, blocks its turn, ask)`` per open question card.
    cards: tuple[tuple[str, bool, Ask], ...]
    replies: tuple[Ask, ...]
    store: StoreView | None
    fallback_ts: float
    redact: Callable[[str], str]


class _Held(NamedTuple):
    """The last off-loop answer for one link: whether every condition holds."""

    seat: Any
    front: Any
    holds: bool
    at: float


#: Chat key -> the parts of its newest projection; only chats a record names.
_NOTED: dict[str, _Parts] = {}
#: Front key -> the last answer for its link.
_HOLDS: dict[str, _Held] = {}
#: Front key -> ``(front, row count, last row, seat key, (copied, cards))``.
_SCANS: dict[str, tuple[Any, int, Any, str, tuple[dict[str, str], dict[str, str]]]] = {}
#: Front keys being asked off the loop; ``""`` while the record is being read.
_BUSY: set[str] = set()
#: Those tasks, held so the loop does not drop them.
_TASKS: "set[asyncio.Future[Any]]" = set()


def reset() -> None:
    """Forget everything noted and answered (tests: a new process)."""
    _NOTED.clear()
    _HOLDS.clear()
    _SCANS.clear()
    _BUSY.clear()
    _TASKS.clear()


def _note(
    slot: Any,
    approvals: Sequence[Ask],
    questions: Sequence[Ask],
    replies: Sequence[Ask],
    store: StoreView | None,
    fallback_ts: float,
    redact: Callable[[str], str],
) -> None:
    """Keep the asks *slot*'s row is being built from, when a record names the chat.

    Called by the row projection with the lists it is about to sum. *questions*
    are ``needs_you.question_asks``' answer, one per open card in the order the
    slot holds them; a list that does not line up with the slot's cards is kept
    as blocking cards, which never move.
    """
    records = seat_front.loaded()
    if not records:
        if _NOTED:
            _NOTED.clear()
        return
    key = getattr(slot, "key", None)
    if key not in records and not any(
        isinstance(record, dict) and record.get("front") == key for record in records.values()
    ):
        return
    pending = getattr(slot, "_question_pending", None)
    ids = list(pending.items()) if isinstance(pending, dict) else []
    if len(ids) == len(questions):
        cards = tuple(
            (card_id, not isinstance(record, dict) or bool(record.get("blocking", True)), ask)
            for (card_id, record), ask in zip(ids, questions)
        )
    else:
        cards = tuple(("", True, ask) for ask in questions)
    _NOTED[key] = _Parts(slot, tuple(approvals), cards, tuple(replies), store, fallback_ts, redact)


def note(slot: Any, *parts: Any) -> None:
    """:func:`_note` for the row projection; a fault costs the note only.

    Nothing is then kept for the chat, so its row and the other row of its link
    keep the values they were built with.
    """
    try:
        _note(slot, *parts)
    except Exception:
        _NOTED.pop(getattr(slot, "key", None), None)
        logger.warning("needs_you: the asks of a row were not kept", exc_info=True)


def settle_rows(state: Any, rows: list[dict[str, Any]]) -> None:
    """The whole-list ``needs_you`` steps, in place: linked chats, then Crew Mode workers."""
    try:
        _settle_front_rows(state, rows)
    except Exception:
        logger.warning("needs_you not settled for a linked chat", exc_info=True)
    settle_crew_rows(state, rows)


def _settle_front_rows(state: Any, rows: list[dict[str, Any]]) -> None:
    records = seat_front.loaded()
    if not records:
        if records is None:
            _start("", lambda: _read_records(state))
        if _HOLDS or _SCANS:
            _HOLDS.clear()
            _SCANS.clear()
        return
    # Loaded here as late as ``needs_you.settle_crew_rows`` loads it.
    from kiro_crew import crew_mode

    slots = getattr(state, "_slots", None) or {}
    linked = {*records, *map(seat_front.recorded_front, records)}
    for memo in (_NOTED, _HOLDS, _SCANS):
        for key in [key for key in memo if key not in linked]:
            del memo[key]
    by_key: dict[Any, dict[str, Any]] | None = None
    settled: list[tuple[dict[str, Any], Any, dict[str, Any], Any]] = []
    for seat_key in records:
        front_key = seat_front.recorded_front(seat_key)
        seat, front = slots.get(seat_key), slots.get(front_key)
        if seat is None or front is None:
            continue
        if seat_front.seat_of_front(slots, front_key) != seat_key:
            continue
        if not _holds(state, seat, front):
            continue
        if by_key is None:
            by_key = {row.get("key"): row for row in rows}
        seat_row, front_row = by_key.get(seat_key), by_key.get(front_key)
        if seat_row is None or front_row is None:
            continue
        # The Crew Mode step rebuilds a worker's row from its approvals and cards
        # alone, so an ask moved onto or off such a row would be lost there.
        if seat_row.get(crew_mode.WORKER_FIELD) or front_row.get(crew_mode.WORKER_FIELD):
            continue
        values = _values(seat, front)
        if values is not None:
            settled.append((seat_row, values[0], front_row, values[1]))
    # Every value is computed before the first row changes.
    for seat_row, seat_value, front_row, front_value in settled:
        seat_row[FIELD] = seat_value
        front_row[FIELD] = front_value


def _values(seat: Any, front: Any) -> tuple[Any, Any] | None:
    """The two rows' new ``needs_you`` values, ``None`` when nothing changes."""
    seat_parts, front_parts = _NOTED.get(seat.key), _NOTED.get(front.key)
    if seat_parts is None or seat_parts.slot is not seat:
        return None
    if front_parts is None or front_parts.slot is not front:
        return None
    copied, pointed = _copies(front, seat.key)
    if not copied and not pointed:
        return None
    kept, moved = moved_asks(seat_parts, copied, pointed)
    # The rows asks moved onto; the moved sum of store records names its oldest only.
    seat_lit = seat_parts.store.lit if seat_parts.store is not None else ()
    shown = {ask.row_id for ask in moved}
    shown.update(copied[row.crew_mid] for row in seat_lit if row.crew_mid in copied)
    own_lit = front_parts.store.lit if front_parts.store is not None else ()
    own_kept = [row for row in own_lit if row.crew_mid not in shown]
    if not moved and len(own_kept) == len(own_lit):
        return None
    own = [
        *front_parts.approvals,
        *(ask for _card, _blocking, ask in front_parts.cards),
        *front_parts.replies,
        *_store_asks(front_parts, own_kept),
    ]
    return needs_you_of(kept), needs_you_of([*own, *moved])


def moved_asks(
    parts: _Parts, copied: dict[str, str], pointed: dict[str, str]
) -> tuple[list[Ask], list[Ask]]:
    """The seat's asks that stay on its row, and those its front's row counts.

    *copied* maps a seat row to the copy row that holds it, *pointed* a card id to
    the pointer row that names it. A moved ask names that row of the front; the
    asks that stay keep the order the row summed them in.
    """
    kept: list[Ask] = list(parts.approvals)
    moved: list[Ask] = []
    for card_id, blocking, ask in parts.cards:
        pointer = "" if blocking else pointed.get(card_id, "")
        if pointer:
            moved.append(ask._replace(row_id=pointer))
        else:
            kept.append(ask)
    for ask in parts.replies:
        copy = copied.get(ask.row_id or "", "")
        if copy:
            moved.append(ask._replace(row_id=copy))
        else:
            kept.append(ask)
    lit = parts.store.lit if parts.store is not None else ()
    kept.extend(_store_asks(parts, [row for row in lit if row.crew_mid not in copied]))
    for ask in _store_asks(parts, [row for row in lit if row.crew_mid in copied]):
        moved.append(ask._replace(row_id=copied[ask.row_id or ""]))
    return kept, moved


def _store_asks(parts: _Parts, lit: Sequence[Any]) -> list[Ask]:
    """The store's *lit* rows as the row's one ask, summed as the projection sums them."""
    if parts.store is None or not lit:
        return []
    view = StoreView(parts.store.chat, tuple(lit), ())
    return view.asks(fallback_ts=parts.fallback_ts, redact=parts.redact)


def _copies(front: Any, seat_key: str) -> tuple[dict[str, str], dict[str, str]]:
    """What *front* holds of *seat_key*: copied seat row -> copy row, card id -> pointer row.

    Read from the newest :data:`SCAN_ROWS` rows the sidebar summary reads, and kept
    until that list's length or last row changes. The newest copy of a row wins.
    """
    # circular imports: the projection imports this module, and the copier imports
    # the delivery, which the send handler imports.
    from kiro_crew.dashboard.seat_front_answer import ANSWER_KIND, POINTER_KIND, WAITS_CARD
    from kiro_crew.dashboard.slot_projection import summary_rows

    rows = summary_rows(front)
    tail = rows[-1] if rows else None
    memo = _SCANS.get(front.key)
    if (
        memo is not None
        and memo[0] is front
        and memo[1] == len(rows)
        and memo[2] is tail
        and memo[3] == seat_key
    ):
        return memo[4]
    copied: dict[str, str] = {}
    pointed: dict[str, str] = {}
    for row in rows[-SCAN_ROWS:]:
        meta = row.get("meta") if row.get("role") == "notice" else None
        if not isinstance(meta, dict) or meta.get("seat") != seat_key:
            continue
        mid = meta.get("mid")
        if not isinstance(mid, str) or not mid:
            continue
        if meta.get("kind") == ANSWER_KIND and isinstance(meta.get("rows"), list):
            copied.update(
                (taken, mid) for taken in meta["rows"] if isinstance(taken, str) and taken
            )
        elif (
            meta.get("kind") == POINTER_KIND
            and meta.get("waits") == WAITS_CARD
            and meta.get("blocking") is False
            and isinstance(meta.get("card"), str)
            and meta["card"]
        ):
            pointed[meta["card"]] = mid
    found = (copied, pointed)
    _SCANS[front.key] = (front, len(rows), tail, seat_key, found)
    return found


# ── whether the link holds ────────────────────────────────────────────────


def _holds(state: Any, seat: Any, front: Any) -> bool:
    """The last off-loop answer for this link; asks again when it is old or missing."""
    held = _HOLDS.get(front.key)
    if held is not None and (held.seat is not seat or held.front is not front):
        held = None
    if held is None or _clock() - held.at >= RECHECK_SECS:
        _start(front.key, lambda: _ask(state, seat, front))
    return held is not None and held.holds


def _start(name: str, work: Callable[[], Any]) -> None:
    """Run *work*'s coroutine on the loop, once per *name*; with no running loop, not at all."""
    if name in _BUSY:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _BUSY.add(name)
    task = loop.create_task(work())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _ask(state: Any, seat: Any, front: Any) -> None:
    """Ask every condition of the link off the loop and keep the answer."""
    key = front.key
    holds = False
    try:
        # circular import: the delivery is imported by the send handler.
        from kiro_crew.dashboard import seat_front_delivery

        linked, _code = await seat_front_delivery._link_state(state, key)
        holds = linked is seat and state._slots.get(key) is front
    except Exception:  # noqa: BLE001 - an unreadable link is no link: the seat keeps its asks
        logger.warning("needs_you: the link of a front could not be read", exc_info=True)
    finally:
        _BUSY.discard(key)
    before = _HOLDS.get(key)
    used = before is not None and before.seat is seat and before.front is front and before.holds
    _HOLDS[key] = _Held(seat, front, holds, _clock())
    if used != holds:
        state.push_slots_update()


async def _read_records(state: Any) -> None:
    """Read the link records off the loop; a list built before that moved nothing."""
    try:
        records = await asyncio.to_thread(seat_front.load)
    finally:
        _BUSY.discard("")
    if records:
        state.push_slots_update()
