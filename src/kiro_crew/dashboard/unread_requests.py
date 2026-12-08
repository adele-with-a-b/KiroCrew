"""Requests a Stop ended before the model read them, carried into the chat's next turn.

A dashboard turn can be ended while it is still being prepared (fair admission, a
cold start, its context build): the press finds no provider turn and ends the
runner or the admission wait itself (``chat_api/turn_stop.py``), or the dispatch
gate refuses the turn because a Stop was recorded (``chat_turn/turn_dispatch_gates``).
The request's row is already in the chat's record, but no provider read it, and
the cancelled-turn restore never runs for it: no provider turn was cancelled, so
``prev_turn_cancelled`` is not set, and on a cold start no provider session exists
to carry that flag at all.

So the slot carries the row itself (``_ChatSlot._unread_requests``), which every
chat has whatever its provider state. The stop marks it, the next turn's prompt
build takes it one-shot where it takes ``prev_turn_cancelled``
(``chat_turn/prompt_assembly.py``) and prepends the not-read restore
(``replay.stopped_unread_preamble``), and a turn that took it and ended before its
own stream opened gives it back (:func:`give_back`), so a chain of such stops loses
none of them. The rows are read from the slot's live window, not the transcript on
disk: the window is written to disk by the periodic flush, and a successor the
stop's hand-off starts at once can build its prompt before that.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.clear_command import is_clear_command_row
from kiro_crew.context_assembly import replay as _replay
from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

#: Rows that say the model saw the turn, or that a delivery other than a person's
#: request opened it. Met before a plain ``user`` row, they mean there is no unread
#: request to carry: the restore only ever names a person's request, as the
#: cancelled-turn restore does.
_NOT_THE_STOPPED_OPENER = frozenset({"assistant", "inject", "nudge", "subagent", "tool"})
#: Rows before the oldest carried request the cancelled-turn restore reads, as many
#: as ``build_cancelled_turn_preamble`` reads off the transcript.
_CANCELLED_TAIL_ROWS = 20


def _mid(row: Any) -> Any:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta.get("mid") if isinstance(meta, dict) else None


def _same(a: Any, b: Any) -> bool:
    """One transcript row: the same object, or the same ``meta.mid`` (a rebuilt window)."""
    return a is b or (_mid(a) is not None and _mid(a) == _mid(b))


def _stop_card_id(row: dict) -> Any:
    """The ``id`` of a ``stop_event`` card row (``turn_stop._open_stop_event_card``)."""
    if row.get("role") != "system" or not isinstance(row.get("content"), str):
        return None
    try:
        data = json.loads(row["content"])
    except ValueError:
        return None
    return data.get("id") if isinstance(data, dict) and data.get("kind") == "stop_event" else None


def _opener_before(rows: list[dict], end: int) -> dict | None:
    """The plain ``user`` row that opened the turn ending at *end*, or None.

    Steers are stepped past: one a turn never started on is put back on the queue
    and runs as its own turn. Any row in :data:`_NOT_THE_STOPPED_OPENER` met first
    means the newest request was answered or the turn was not a person's request.
    """
    for row in reversed(rows[:end]):
        role = row.get("role")
        if role == "user" and not _replay._is_steer_row(row):
            return row
        if role in _NOT_THE_STOPPED_OPENER:
            return None
    return None


def stopped_request_row(rows: list[dict], stop_id: str) -> dict | None:
    """The request the stop card *stop_id* ended before the provider read it, or None."""
    for i in range(len(rows) - 1, -1, -1):
        if _stop_card_id(rows[i]) == stop_id:
            return _opener_before(rows, i)
    return None


def note_stopped_row(slot: Any, row: dict | None) -> bool:
    """Carry *row* into *slot*'s next turn; whether it was added."""
    carried = getattr(slot, "_unread_requests", None)
    if row is None or not isinstance(carried, list) or any(_same(row, c) for c in carried):
        return False
    carried.append(row)
    return True


def note_refused_turn(slot: Any, row: Any) -> None:
    """The dispatch gate refused the turn *row* opened because a Stop was recorded."""
    rows = list(slot.messages)
    if isinstance(row, dict) and _same(_opener_before(rows, len(rows)), row):
        note_stopped_row(slot, row)


async def stop_before_provider(
    slot: Any,
    stop_id: str,
    cancel_runner: Callable[[], bool],
    cancel_admission_wait: Callable[[], Awaitable[bool]],
) -> bool:
    """End the turn a press found with no provider turn; whether it did.

    *cancel_runner* ends a runner still preparing, *cancel_admission_wait* a send
    still waiting in fair admission. The request the press's card *stop_id* stopped
    is carried BEFORE either runs, so a successor the stopped turn's hand-off starts
    already finds it, and is withdrawn when neither ended anything.
    """
    row = stopped_request_row(list(slot.messages), stop_id)
    added = note_stopped_row(slot, row)
    if cancel_runner() or await cancel_admission_wait():
        return True
    if added:
        slot._unread_requests = [c for c in slot._unread_requests if c is not row]
    return False


def take(slot: Any, turn: Any, *, skip: bool = False) -> list[dict]:
    """Read-and-clear the requests *slot* carries, for the prompt *turn* builds.

    Only rows still in the chat's record after its newest ``/clear`` are kept: a
    request the person cleared or rewound away is not brought back. The taken rows
    ride *turn*'s exit record for :func:`give_back`. *skip* takes nothing and leaves
    them for a later turn (a responsive recovery prompt carries a transcript of its
    own, which the cancelled-turn restore also stays out of).
    """
    carried = getattr(slot, "_unread_requests", None)
    if skip or not isinstance(carried, list) or not carried:
        return []
    slot._unread_requests = []
    live: list[dict] = []
    for row in reversed(slot.messages):
        if is_clear_command_row(row):
            break
        live.append(row)
    kept = [c for c in carried if any(_same(c, r) for r in live)]
    turn_exit = getattr(turn, "turn_exit", None)
    if turn_exit is not None:
        turn_exit.unread_requests = kept or None
    return kept


def preamble(rows: list[dict], *, replay: str) -> str:
    """The not-read restore for *rows*, or ``""`` (none, or the *replay* holds them)."""
    if not rows:
        return ""
    return _replay.stopped_unread_preamble(
        [str(row.get("content") or "") for row in rows], replay=replay
    )


def cancelled_turn_builder(slot: Any, rows: list[dict]) -> Callable[..., str] | None:
    """The cancelled-turn restore's builder while unread *rows* ride the same prompt.

    None when there are none. The newest stop card is then an unread request's, so
    a walk from it would name that request a second time, as a turn the model had.
    The builder walks only the rows before the oldest unread request instead, where
    the turn the provider did cancel is, and takes the same arguments as
    ``build_cancelled_turn_preamble``.
    """
    if not rows:
        return None
    window = [row for row in slot.messages if not is_warm_task_brief_message(row)]
    first = next((i for i, row in enumerate(window) if _same(row, rows[0])), 0)
    head = window[max(0, first - _CANCELLED_TAIL_ROWS) : first]

    def build(_log: Any, _key: str, *, replay: str | None = None) -> str:
        return _replay.cancelled_turn_preamble(
            head, user_cap=2000, assist_cap=2000, replay=replay or ""
        )

    return build


def give_back(slot: Any, turn_exit: Any) -> None:
    """Return what *turn_exit*'s turn took when it ended before its stream opened.

    Given back oldest first, ahead of a request its own Stop just carried. A turn
    whose stream opened delivered them and returns nothing.
    """
    rows = getattr(turn_exit, "unread_requests", None)
    if not rows:
        return
    turn_exit.unread_requests = None
    carried = getattr(slot, "_unread_requests", None)
    if turn_exit.reached_provider or not isinstance(carried, list):
        return
    slot._unread_requests = [r for r in rows if not any(_same(r, c) for c in carried)] + carried
