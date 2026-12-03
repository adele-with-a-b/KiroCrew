"""The seat's answer to a line the owner typed in its front shows in the front.

A line typed in a front is handed to its seat (``seat_front_delivery``), and the
seat's agent answers it in the seat's own chat. This module copies that answer into
the front as rows the person reads and no model ever does: role ``notice``, which
every model-bound reader leaves out (``history_projection_contract.DISPLAY_ONLY_ROLES``).
Only the gateway writes them, here, through the transcript's own append.

**What is owed.** ``seat_front_delivery.deliver`` mints one delivery id per line and
calls :func:`owe` before the seat is handed the line. The list is process memory,
per seat. Nothing is copied for a turn no owed line is in: a turn Crew started, a
worker's report, a check-in, a line typed in the seat itself.

**Which rows answer a line (the stretch).** The seat's rows after the line's
anchor, up to the first row another sender opened: a ``nudge``, ``subagent`` or
``inject`` row, or a ``user`` row the turn read. The anchor is the window's last row
when the turn the line opened is admitted (:func:`_admitted`), or the line's own
row when a running turn read it (its steer row is marked ``consumed``). A ``user``
row the turn did not read (a steer still unread, a queued message's row written
where it was sent) ends nothing.

**Which of those rows are copied.** Only what the agent said: ``assistant`` rows
that are speech, carry no system-notice kind and no agent-origin mark.

* A line that opened its turn gets what the seat's own chat keeps in view when the
  turn's steps are folded away: the conclusion (the last spoken row with at least
  :data:`CONCLUSION_MIN_CHARS` visible characters, else the last spoken row), every
  spoken row after it, and each earlier spoken row the agent marked to stay in view
  (the keep-visible comment as its last line, an ``[OPTIONS:]`` line, or a reply the
  model ended on).
* A line a running turn read gets every spoken row of its stretch: nothing says
  which of them answers it.

**When.** Once, when the turn that holds the line retires (:func:`_retired`), and
before that at an ask card or a tool approval raised inside the stretch: the copy
so far, then one pointer row saying where the seat waits. A stretch that holds an
error row ends with a pointer row instead of the error's text. Each copy records
the seat rows it took, so no row is copied twice.

**A turn that ends with its own re-run queued settles nothing.** Every recovery
queues the re-run as an entry that names the turn it repeats, and the turn retires
before the queue is drained. A retry queued since the turn was admitted is that
turn's. One line waits for it: the newest owed line of the turn, whose stretch runs
to the turn's last row. It stays owed, what the agent already said to it is kept
for the copy, and the front gets one quiet line saying the turn runs again. An
older line of that turn, whose stretch the next line's read row ended, is answered
at once. So one turn names at most one waiting line, and no seat row is kept or
copied for two. The re-run is the turn whose opening ``inject`` row names the same
turn; the line is anchored there, through as many retries as the recovery makes.
Until then the line is in no other turn's stretch. A re-run that left the queue
without running is told as the error it was.

**Before each write** the link is asked again (``seat_front_delivery._link_state``):
both chats open, the record naming their tab ids, every condition the link was set
under. When it does not hold, nothing is written and the answer stays in the seat.

After a restart the list is empty. A line the restart handed back carries its
delivery id on its row (``frontSend``, kept on the durable queue entry); it is owed
again only when the record names that front for this seat and the front holds the
gateway's own row for the same id. A queued re-run is not kept across a restart,
so a line that waited for one is not copied.

**The seat's own frame.** The copies a turn makes at its retirement that ring the
front (an answer, or the error line) are counted for that turn of the seat. The
seat's turn-end ``chat_done`` waits for them to be written and then names the
front in :data:`FRAME_FRONT` when one was (:func:`name_front`), so the page rings
once, in the front. What a turn rang is forgotten at the seat's next admission.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: ``meta.kind`` of the copy row and of the pointer row in the front.
ANSWER_KIND = "seat_answer"
POINTER_KIND = "seat_pointer"
#: What a pointer row says the seat waits on (``meta.waits``).
WAITS_CARD = "card"
WAITS_APPROVAL = "approval"
WAITS_ERROR = "error"
WAITS_RETRY = "retry"
#: ``injectKind`` of the row a queued re-run opens its turn from.
_RERUN_INJECT_KINDS = frozenset({"recovery", "user_replay"})

#: One copy holds at most this many characters; past it one line says where the rest is.
#: shortcut: a fixed cap, raise it when a real answer is cut.
COPY_MAX_CHARS = 20_000
#: A spoken row with at least this many visible characters is a turn's conclusion.
CONCLUSION_MIN_CHARS = 50

_CUT_LINE = "The rest of this answer is in {seat}."
_POINTERS = {
    (WAITS_CARD, True): "{seat} waits for an answer on a card{words}. Open that chat to answer it.",
    (WAITS_CARD, False): (
        "{seat} asks on a card{words}. Type the answer here, or open that chat to pick "
        "on the card."
    ),
    (WAITS_APPROVAL, True): (
        "{seat} waits on a tool approval{words}. Open that chat to decide it."
    ),
    (WAITS_ERROR, True): "The turn in {seat} ended in an error. Open that chat to see it.",
    (WAITS_RETRY, True): (
        "{seat} is running the turn again by itself. Its answer shows here when it is done."
    ),
}

#: Roles whose row another sender opened: the stretch of an owed line stops there.
_OTHER_SENDER_ROLES = frozenset({"nudge", "subagent", "inject"})

#: The field of a seat's turn-end ``chat_done`` that names the front its answer rang.
FRAME_FRONT = "answered_in_front"
#: The longest that frame waits for the turn's copies to be written.
#: shortcut: a fixed bound; a copy written later leaves the seat's frame as before it.
FRAME_WAIT_SECS = 5.0


@dataclass
class _Owed:
    """One line typed in a front whose answer the seat still owes that front."""

    delivery: str
    front_key: str
    #: ``""`` until the line's turn is known, then ``"opened"`` or ``"joined"``.
    mode: str = ""
    anchor: Any = None
    anchor_mid: str = ""
    #: Seat row ids already copied for this line.
    taken: set[str] = field(default_factory=set)
    #: Taken back from a row after a restart: the front's own row must prove it.
    restored: bool = False
    #: The turn whose queued re-run this line waits for, ``""`` when it waits for none.
    rerun: str = ""
    #: What the agent said to the line in runs that ended with a re-run queued.
    carried: list[Any] = field(default_factory=list)
    #: The front holds this line's one "runs again" row.
    told: bool = False


@dataclass
class _Rang:
    """The copies one turn of a seat made that ring its front, read by that turn's frame."""

    seat: Any
    turn: int
    #: Copies of the turn not yet written or given up.
    left: int
    #: Done once ``left`` is 0.
    written: asyncio.Future[None]
    #: The front a copy of the turn was written into, ``""`` while none was.
    front_key: str = ""


@dataclass
class _Copy:
    """What one write puts into a front: the rows' text and, at most, one pointer."""

    delivery: str
    front_key: str
    parts: list[str]
    mids: list[str]
    mixed: bool = False
    restored: bool = False
    waits: str = ""
    blocking: bool = True
    card_id: str = ""
    words: str = ""
    #: The copy ends the seat's turn that made it and rings the front.
    rings: bool = False
    rang: _Rang | None = None


#: Seat slot (by identity, held so the identity cannot be reused) -> its owed lines
#: by delivery id, in typed order.
_OWED: dict[int, tuple[Any, dict[str, _Owed]]] = {}
#: Seat slot id -> the re-runs already queued when its running turn was admitted.
_QUEUED_BEFORE: dict[int, set[str]] = {}
#: The dashboard state the observer writes through; set by :func:`watch`.
_STATE: Any = None
#: Copies waiting to be written, oldest first: ``(state, seat, copy)``. One writer
#: takes them in order, so a copy made at a card lands above the turn's last one.
_QUEUED: list[tuple[Any, Any, "_Copy"]] = []
#: The writer while it runs, held so the loop does not drop it.
_WRITES: "set[asyncio.Future[Any]]" = set()
#: Seat slot id -> what its last retired turn rang, until its next admission.
#: shortcut: a seat closed before its next turn keeps its entry until the process ends.
_RANG: dict[int, _Rang] = {}


# ── the owed list ─────────────────────────────────────────────────────────


def watch(state: Any) -> None:
    """Observe local turns for *state* (idempotent). Called from the send gate."""
    global _STATE
    _STATE = state
    from kiro_crew.dashboard.chat_turn.turn_marker import register_turn_observer

    register_turn_observer(_admitted, _retired)


def _owed_of(slot: Any) -> dict[str, _Owed]:
    record = _OWED.get(id(slot))
    return record[1] if record is not None and record[0] is slot else {}


def owe(state: Any, seat: Any, delivery: str, front_key: str) -> None:
    """The gateway minted *delivery* for a line typed in *front_key*: *seat* owes its answer."""
    watch(state)
    record = _OWED.get(id(seat))
    if record is None or record[0] is not seat:
        record = _OWED[id(seat)] = (seat, {})
    record[1][delivery] = _Owed(delivery, front_key)


def reset() -> None:
    """Forget everything owed and queued (tests: a new process)."""
    _OWED.clear()
    _QUEUED_BEFORE.clear()
    _QUEUED.clear()
    _WRITES.clear()
    _RANG.clear()


def forget(seat: Any, delivery: str) -> None:
    """The seat never took *delivery* (refused, stopped, closed): nothing is owed for it."""
    owed = _owed_of(seat)
    owed.pop(delivery, None)
    if not owed:
        _OWED.pop(id(seat), None)


# ── rows ──────────────────────────────────────────────────────────────────


def _meta(row: Any) -> dict[str, Any]:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta if isinstance(meta, dict) else {}


def _mid(row: Any) -> str:
    mid = _meta(row).get("mid")
    return mid if isinstance(mid, str) else ""


def _is_line(row: Any, delivery: str) -> bool:
    """Whether *row* is the seat's own row of the line *delivery*."""
    from kiro_crew.dashboard.seat_front_delivery import FRONT_SEND_META

    return _meta(row).get(FRONT_SEND_META) == delivery


def _reruns(slot: Any) -> set[str]:
    """The turns whose re-run waits in *slot*'s queue: a retry names the turn it repeats."""
    from kiro_crew.dashboard.chat_turn.queue_drain import _RECOVERY_TURN_META_KEY
    from kiro_crew.dashboard.chat_utils import is_synthetic_recovery_item

    named = (
        _meta(item).get(_RECOVERY_TURN_META_KEY)
        for item in getattr(slot, "_queue", None) or ()
        if is_synthetic_recovery_item(item)
    )
    return {turn for turn in named if isinstance(turn, str) and turn}


def _unread(row: Any) -> bool:
    """Whether the running turn has not read the ``user`` row *row*."""
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_CONSUMED
    from kiro_crew.dashboard.responsive_chat import QUEUED_ROW_META_KEY

    meta = _meta(row)
    state = meta.get("steerState")
    return QUEUED_ROW_META_KEY in meta or (state is not None and state != STEER_STATE_CONSUMED)


def _spoken(row: Any) -> bool:
    """Whether *row* is something the seat's agent said to the person."""
    from kiro_crew.dashboard.chat_turn.agent_started import AGENT_ORIGIN_META_KEY
    from kiro_crew.dashboard.system_notices import is_speech_row

    if not isinstance(row, dict) or row.get("role") != "assistant":
        return False
    meta = _meta(row)
    return AGENT_ORIGIN_META_KEY not in meta and is_speech_row(
        "assistant", row.get("content"), meta, variants=row.get("variants")
    )


def _words(row: Any) -> str:
    """The row's text as a notice carries it: trailing control comments dropped."""
    from kiro_crew.constants import strip_control_comments

    return strip_control_comments(str(row.get("content") or "")).strip()


def _marked(row: Any) -> bool:
    """Whether the agent marked *row* to stay in view when a turn's steps fold away."""
    from kiro_crew.constants import strip_control_comments
    from kiro_crew.dashboard.chat_turn.segment_flush import REPLY_END_META_KEY
    from kiro_crew.dashboard.state import _parse_options

    text = str(row.get("content") or "")
    tail = text[len(strip_control_comments(text)) :]
    return (
        "keep-visible" in tail.lower()
        or _meta(row).get(REPLY_END_META_KEY) is True
        or bool(_parse_options(text))
    )


def _kept_in_view(spoken: list[Any]) -> list[Any]:
    """Of a turn's *spoken* rows, those the seat's chat keeps in view with its steps folded."""
    if not spoken:
        return []
    last = len(spoken) - 1
    conclusion = next(
        (i for i in range(last, -1, -1) if len(_words(spoken[i])) >= CONCLUSION_MIN_CHARS), last
    )
    return [row for i, row in enumerate(spoken) if i >= conclusion or _marked(row)]


def _stretch(rows: list[Any], entry: _Owed) -> list[Any] | None:
    """The seat rows that answer *entry* so far, or ``None`` when its turn is not this one."""
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_CONSUMED

    start: int | None = None
    if entry.rerun:
        return None
    if entry.mode == "opened":
        start = 0
        for i, row in enumerate(rows):
            if row is entry.anchor or (entry.anchor_mid and _mid(row) == entry.anchor_mid):
                start = i + 1
    else:
        for i, row in enumerate(rows):
            if (
                row.get("role") == "user"
                and _is_line(row, entry.delivery)
                and _meta(row).get("steerState") == STEER_STATE_CONSUMED
            ):
                start = i + 1
        if start is not None:
            entry.mode = "joined"
    if start is None:
        return None
    out: list[Any] = []
    for row in rows[start:]:
        role = row.get("role")
        if role in _OTHER_SENDER_ROLES:
            break
        if role == "user" and not _is_line(row, entry.delivery) and not _unread(row):
            break
        out.append(row)
    return out


def _copy_of(slot: Any, entry: _Owed, stretch: list[Any]) -> _Copy:
    """The rows of *stretch* not yet copied for *entry*; marks them taken."""
    spoken = entry.carried + [row for row in stretch if _spoken(row)]
    kept = spoken if entry.mode == "joined" else _kept_in_view(spoken)
    fresh = [row for row in kept if _mid(row) not in entry.taken]
    entry.taken.update(_mid(row) for row in fresh if _mid(row))
    return _Copy(
        delivery=entry.delivery,
        front_key=entry.front_key,
        parts=[_words(row) for row in fresh],
        mids=[_mid(row) for row in fresh],
        # Read inside a turn Crew started (``ResponsiveTurn.crew_started``): that
        # turn's own work goes on around the answer.
        mixed=entry.mode == "joined"
        and getattr(getattr(slot, "_responsive", None), "crew_started", False) is True,
        restored=entry.restored,
    )


# ── the turn observer ─────────────────────────────────────────────────────


def _never_ran(slot: Any, owed: dict[str, _Owed], queued: set[str]) -> list[_Copy]:
    """Lines whose re-run left *slot*'s queue without running: the turn ended in its error."""
    ended: list[_Copy] = []
    for entry in [entry for entry in owed.values() if entry.rerun and entry.rerun not in queued]:
        entry.rerun = ""
        copy = _copy_of(slot, entry, [])
        copy.waits = WAITS_ERROR
        ended.append(copy)
        owed.pop(entry.delivery, None)
    return ended


async def _admitted(slot: Any, row: "dict[str, Any] | None") -> None:
    """A turn of *slot* is admitted from *row*: an owed line that opened it gets its anchor."""
    from kiro_crew.dashboard.chat_delivery_owner_steer import front_messages_held
    from kiro_crew.dashboard.chat_turn.queue_drain import _RECOVERY_TURN_META_KEY
    from kiro_crew.dashboard.seat_front_delivery import FRONT_CHAT_META, FRONT_SEND_META

    # What the previous turn rang is that turn's: no later frame names it.
    _RANG.pop(id(slot), None)
    queued = _QUEUED_BEFORE[id(slot)] = _reruns(slot)
    owed = _owed_of(slot)
    mid = _mid(row)
    opener = next((r for r in reversed(slot.messages) if mid and _mid(r) == mid), None)
    meta = _meta(opener)
    tail = slot.messages[-1] if slot.messages else None
    repeats = meta.get(_RECOVERY_TURN_META_KEY) if opener and opener["role"] == "inject" else None
    if meta.get("injectKind") not in _RERUN_INJECT_KINDS:
        repeats = None
    for waiting in [entry for entry in owed.values() if entry.rerun == repeats and repeats]:
        # This turn is the line's re-run: its answer starts here.
        waiting.rerun, waiting.mode = "", "opened"
        waiting.anchor, waiting.anchor_mid = tail, _mid(tail)
    _start(slot, _never_ran(slot, owed, queued))
    stamped = meta.get(FRONT_SEND_META)
    if not stamped and opener is not None:
        # A line the gateway is handing over right now gets its stamp when that
        # send returns; until then the gateway's own hold names its delivery.
        held = front_messages_held(slot).get(str(opener.get("content") or ""), {})
        stamped = meta.get("sendId") if held.get(FRONT_SEND_META) == meta.get("sendId") else None
    entry = None
    if isinstance(stamped, str) and stamped:
        entry = owed.get(stamped)
        front_key = meta.get(FRONT_CHAT_META)
        if entry is None and isinstance(front_key, str) and front_key:
            # Handed back by a restart: owed again, proven before anything is written.
            record = _OWED.get(id(slot))
            if record is None or record[0] is not slot:
                record = _OWED[id(slot)] = (slot, {})
            entry = record[1][stamped] = _Owed(stamped, front_key, restored=True)
    if entry is None:
        return
    entry.mode = "opened"
    entry.anchor, entry.anchor_mid = tail, _mid(tail)


def _retired(slot: Any) -> None:
    """A turn of *slot* retired: every owed line it held is answered now, once.

    Unless the turn queued its own re-run: then its newest line stays owed and waits
    for it, and only that one, so the re-run's rows answer one line.
    """
    before = _QUEUED_BEFORE.pop(id(slot), set())
    owed = _owed_of(slot)
    if not owed:
        return
    queued = _reruns(slot)
    rerun = next(iter(sorted(queued - before)), "")
    rows = list(slot.messages)
    copies = _never_ran(slot, owed, queued)
    # The newest line of the turn: its stretch runs to the turn's last row, so the
    # re-run is its alone. An older line's stretch ended where the next was read.
    newest = [entry for entry in owed.values() if _stretch(rows, entry) is not None][-1:]
    for entry in list(owed.values()):
        stretch = _stretch(rows, entry)
        if stretch is None:
            continue
        if rerun and entry is newest[0]:
            entry.rerun = rerun
            entry.carried += [row for row in stretch if _spoken(row)]
            if not entry.told:
                entry.told = True
                copies.append(
                    _Copy(
                        entry.delivery, entry.front_key, [], [], False, entry.restored, WAITS_RETRY
                    )
                )
            continue
        copy = _copy_of(slot, entry, stretch)
        if any(row.get("role") == "error" for row in stretch):
            copy.waits = WAITS_ERROR
        copy.rings = bool(copy.parts) or copy.waits == WAITS_ERROR
        copies.append(copy)
        owed.pop(entry.delivery, None)
    if not owed:
        _OWED.pop(id(slot), None)
    _start(slot, copies)


# ── the seat waits mid-turn ───────────────────────────────────────────────


def _so_far(slot: Any, waits: str, *, blocking: bool, card_id: str, words: str) -> None:
    """The seat stopped to wait inside an owed line's stretch: the copy so far and a pointer."""
    owed = _owed_of(slot)
    if not owed:
        return
    rows = list(slot.messages)
    held = [(entry, _stretch(rows, entry)) for entry in owed.values()]
    open_now = [(entry, stretch) for entry, stretch in held if stretch is not None]
    if not open_now:
        return
    # The newest line of the running turn: its stretch is the one still open.
    entry, stretch = open_now[-1]
    copy = _copy_of(slot, entry, stretch)
    copy.waits, copy.blocking, copy.card_id, copy.words = waits, blocking, card_id, words
    _start(slot, [copy])


def card_waits(
    state: Any, slot_key: str, *, blocking: bool, card_id: str, questions: list[dict] | None
) -> None:
    """An ask card opened in *slot_key*. Never raises."""
    try:
        slot = state._slots.get(slot_key)
        if slot is None or not _owed_of(slot):
            return
        first = questions[0] if questions else None
        asked = (
            (first.get("question") or first.get("header") or "") if isinstance(first, dict) else ""
        )
        _so_far(slot, WAITS_CARD, blocking=bool(blocking), card_id=str(card_id), words=str(asked))
    except Exception:  # noqa: BLE001 - the card is the seat's own; the front only misses a line
        logger.warning("seat front: ask card not told to the front of %s", slot_key, exc_info=True)


def approval_waits(slot: Any, title: str) -> None:
    """A tool approval waits in *slot*. Never raises, never waits, answers nothing.

    Called from the approval prompt after its row and its wait exist. With nothing
    owed it is one dictionary read. Otherwise it reads the rows already written
    and starts a task; the prompt neither awaits that task nor reads anything of it.
    """
    try:
        if _owed_of(slot):
            _so_far(slot, WAITS_APPROVAL, blocking=True, card_id="", words=str(title or ""))
    except Exception:  # noqa: BLE001 - the approval is decided on its own card, whatever this did
        logger.warning("seat front: approval not told to a front", exc_info=True)


# ── the write ─────────────────────────────────────────────────────────────


def _start(slot: Any, copies: list[_Copy]) -> None:
    """Queue *copies* for the one writer, which writes them in the order they were made."""
    copies = [copy for copy in copies if copy.parts or copy.waits]
    if not copies or _STATE is None:
        return
    ringing = [copy for copy in copies if copy.rings]
    if ringing:
        rang = _Rang(
            slot,
            int(getattr(slot, "_turn_generation", 0)),
            len(ringing),
            asyncio.get_running_loop().create_future(),
        )
        _RANG[id(slot)] = rang
        for copy in ringing:
            copy.rang = rang
    _QUEUED.extend((_STATE, slot, copy) for copy in copies)
    if any(not task.done() and task.get_loop() is asyncio.get_running_loop() for task in _WRITES):
        return
    task = asyncio.ensure_future(_write_queued())
    _WRITES.add(task)
    task.add_done_callback(_WRITES.discard)


async def _write_queued() -> None:
    while _QUEUED:
        state, seat, copy = _QUEUED.pop(0)
        try:
            await _write(state, seat, copy)
        except Exception:  # noqa: BLE001 - the answer is in the seat; the next copy still goes
            logger.warning("seat front: answer of %s not copied", seat.key, exc_info=True)
        finally:
            rang = copy.rang
            if rang is not None:
                rang.left -= 1
                if rang.left <= 0 and not rang.written.done():
                    rang.written.set_result(None)


async def name_front(seat: Any, frame: dict[str, Any]) -> None:
    """Name the front in *seat*'s turn-end *frame* when that turn's copy rang it. Never raises.

    Only the frame that ends the turn the copies were made for (its ``turn``). It
    waits, at most :data:`FRAME_WAIT_SECS`, for them to be written; nothing else
    of the frame is read or changed.
    """
    try:
        rang = _RANG.get(id(seat))
        if rang is None or rang.seat is not seat or rang.turn != frame.get("turn"):
            return
        if not rang.written.done():
            await asyncio.wait_for(asyncio.shield(rang.written), FRAME_WAIT_SECS)
        if rang.front_key:
            frame[FRAME_FRONT] = rang.front_key
    except Exception:  # noqa: BLE001 - the frame goes out as it was
        logger.warning(
            "seat front: frame of %s names no front", getattr(seat, "key", ""), exc_info=True
        )


def _front_row(front: Any, seat_key: str, delivery: str) -> str | None:
    """The ``mid`` of the gateway's own row for *delivery* in *front*, ``None`` when it has none."""
    from kiro_crew.dashboard.seat_front_delivery import FRONT_SEND_META, SENT_TO_SEAT_META

    for row in reversed(front.messages):
        meta = _meta(row)
        if (
            row.get("role") == "user"
            and meta.get(FRONT_SEND_META) == delivery
            and meta.get(SENT_TO_SEAT_META) == seat_key
        ):
            return _mid(row)
    return None


def _pointer_words(text: str) -> str:
    """*text* as a pointer line quotes it: one clean line, cut as a needs-you ask is."""
    from kiro_crew.dashboard.handlers.crew_workers import _steer_text
    from kiro_crew.dashboard.needs_you import clean_words

    shown = clean_words(text, _steer_text) if text.strip() else ""
    return f': "{shown}"' if shown else ""


async def _write(state: Any, seat: Any, copy: _Copy) -> None:
    """Write *copy* into its front, when the link still holds; then save and ring once."""
    from kiro_crew.dashboard import chat_utils
    from kiro_crew.dashboard import seat_front_delivery as delivery
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.state import append_and_surface

    linked, _code = await delivery._link_state(state, copy.front_key)
    front = state._slots.get(copy.front_key)
    if linked is not seat or front is None:
        return
    if copy.restored:
        from kiro_crew.dashboard.chat_handlers import load_window_off_loop

        await load_window_off_loop(front)
    answers = _front_row(front, seat.key, copy.delivery)
    if answers is None:
        return
    named = f"the chat {delivery._named(state, seat.key)}"
    base: dict[str, Any] = {
        "seat": seat.key,
        delivery.FRONT_SEND_META: copy.delivery,
        "answers": answers,
    }
    if copy.parts:
        text = "\n\n".join(copy.parts)
        meta: dict[str, Any] = {**base, "kind": ANSWER_KIND, "rows": list(copy.mids)}
        if len(text) > COPY_MAX_CHARS:
            text = text[:COPY_MAX_CHARS].rstrip() + "\n\n" + _CUT_LINE.format(seat=named)
            meta["cut"] = True
        if copy.mixed:
            meta["mixed"] = True
        append_and_surface(state, front, "notice", text, "msg msg-info", meta=meta)
    if copy.waits:
        line = _POINTERS[(copy.waits, copy.blocking or copy.waits != WAITS_CARD)]
        line = line.format(seat=named, words=_pointer_words(copy.words))
        meta = {**base, "kind": POINTER_KIND, "waits": copy.waits}
        if copy.waits == WAITS_CARD:
            meta.update(card=copy.card_id, blocking=copy.blocking)
        append_and_surface(
            state, front, "notice", line[:1].upper() + line[1:], "msg msg-info", meta=meta
        )
    if copy.rang is not None:
        copy.rang.front_key = front.key
    delivery._audit(front.key, "seat_front.answer", "allowed", resources=seat.key)
    state.push_slots_update()
    try:
        await save_slot_off_loop(state, front, force=True)
    except Exception:  # noqa: BLE001 - the rows are in the window; the periodic save takes them
        logger.warning("seat front: copy in %s not saved at once", front.key, exc_info=True)
    if getattr(front, "turn_running", False) or getattr(front, "running", False):
        return
    # The one frame that rings for the front: the answer is here, or the seat waits.
    # A turn that runs again rings nothing: its frame says the answer is still to come.
    frame = await chat_utils.chat_done_payload(state, front)
    frame["continuing"] = copy.waits == WAITS_RETRY
    frame["needs_input"] = bool(copy.waits) and copy.waits != WAITS_RETRY
    state.broadcast_ws("chat_done", frame)
