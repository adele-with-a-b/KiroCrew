"""Requests a Stop ended before the model read them, carried into the chat's next turn.

A dashboard turn can be ended while it is still being prepared: in the send's hold
before dispatch (``chat_api/chat_send.py``), in fair admission (the Stop cancels the
wait, or revalidation ends the work because a Stop was recorded on the session:
``shared_crew/turn_gate.py``), in its cold start or context build (the press ends
the runner, ``chat_api/turn_stop.py``), or at the dispatch gate, which refuses the
turn because a Stop was recorded (``chat_turn/turn_dispatch_gates``). The request's
row is already in the chat's record, but no provider read it, and the
cancelled-turn restore never runs for it: no provider turn was cancelled, so
``prev_turn_cancelled`` is not set, and on a cold start no provider session exists
to carry that flag at all.

So the slot carries the row itself (``_ChatSlot._unread_requests``), which every
chat has whatever its provider state. Each site that ends such a turn notes the
row that opened THAT turn, named where the turn was made: the queue drain passes
it in the turn's own call (``_current_message``), a dashboard send as it dispatches
(:func:`opened_by`), and the turn's exit record keeps it (``_TurnExit.opener``).
Only a row a person's message wrote is noted (``meta.human``): an agent run the
queue puts back runs again by itself. The next turn's prompt build takes the rows
one-shot where it takes ``prev_turn_cancelled`` (``chat_turn/prompt_assembly.py``)
and prepends the not-read restore (``replay.stopped_unread_preamble``). A turn that
took them gives them back at its end (:func:`give_back`) unless its prompt reached
the model, on the terms the merge cards are consumed on
(``turn_stats._merge_cards_reached_the_model``), so a chain of stops loses none of
them. The rows are read from the slot's live window, not the transcript on disk:
the window is written to disk by the periodic flush, and a successor a stop's
hand-off starts at once can build its prompt before that.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from typing import Any, TypeVar

from kiro_crew.clear_command import is_clear_command_row
from kiro_crew.context_assembly import replay as _replay
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.warm_task_brief_contract import is_warm_task_brief_message

_T = TypeVar("_T")

#: Newest rows of the live window the cancelled-turn restore reads while unread
#: requests ride the prompt, as many as ``build_cancelled_turn_preamble`` reads off
#: the transcript.
_CANCELLED_TAIL_ROWS = 20
#: The row a dashboard send's turn opens with, set in the turn's own task by
#: :func:`opened_by` and claimed once by :func:`opening_row`.
_OPENING_ROW: ContextVar[dict | None] = ContextVar("unread_requests_opening_row", default=None)


def _mid(row: Any) -> Any:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta.get("mid") if isinstance(meta, dict) else None


def _same(a: Any, b: Any) -> bool:
    """One transcript row: the same object, or the same ``meta.mid`` (a rebuilt window)."""
    return a is b or (_mid(a) is not None and _mid(a) == _mid(b))


async def opened_by(row: Any, turn: Awaitable[_T]) -> _T:
    """Await *turn* as the turn *row* opened, so its exit record names it (:func:`opening_row`)."""
    _OPENING_ROW.set(row if isinstance(row, dict) else None)
    return await turn


def opening_row(kwargs: Mapping[str, Any]) -> dict | None:
    """The row that opened the turn starting in this task, as the turn was made.

    The queue drain names it in the turn's call (``_current_message``); a dashboard
    send names it as it dispatches (:func:`opened_by`). Claimed once: a turn this one
    starts later (its successor, a nested turn) copies this task's context and must
    not inherit it.
    """
    named = _OPENING_ROW.get()
    _OPENING_ROW.set(None)
    row = kwargs.get("_current_message")
    row = row if isinstance(row, dict) else named
    return row if isinstance(row, dict) else None


def note_stopped(slot: Any, row: Any) -> bool:
    """Carry *row*, the opener of a turn a Stop ended unread, into *slot*'s next turn.

    Whether it was added: only a row a person's message wrote (``meta.human``) is,
    once. An agent run's rows, a cron's or an app's are not a person's request, and
    a run the queue puts back runs again by itself (``_settle_unread_run``).
    """
    meta = row.get("meta") if isinstance(row, dict) else None
    carried = getattr(slot, "_unread_requests", None)
    if (
        not isinstance(meta, dict)
        or meta.get(HUMAN_TURN_META_KEY) is not True
        or not isinstance(carried, list)
        or any(_same(row, c) for c in carried)
    ):
        return False
    carried.append(row)
    return True


def note_held_send(slot: Any, row: Any, stop_generation: int) -> None:
    """A send whose hold before dispatch a Stop ended (the press moved *stop_generation*)."""
    if getattr(slot, "_stop_generation", stop_generation) != stop_generation:
        note_stopped(slot, row)


async def stop_before_provider(
    slot: Any,
    preparing: Any,
    cancel_runner: Callable[[], bool],
    cancel_admission_wait: Callable[[], Awaitable[bool]],
) -> bool:
    """End the turn a press found with no provider turn; whether it did.

    *cancel_runner* ends a runner still preparing, whose exit record *preparing*
    names the row that opened it; that row is carried before the runner unwinds,
    so a successor its hand-off starts already finds it. *cancel_admission_wait*
    ends a send still waiting in fair admission, which carries its own row as its
    work ends (``turn_gate.note_admission_ended``). Nothing is carried when neither
    ended a turn.
    """
    if cancel_runner():
        note_stopped(slot, getattr(preparing, "opener", None))
        return True
    return await cancel_admission_wait()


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


def _same_sender(row: Any, current: Any, owners: frozenset[str]) -> bool:
    """Whether one person wrote both rows; an unknown or non-person author never matches."""
    from kiro_crew.shared_crew.attribution import is_person, message_author

    a = message_author(row.get("meta") if isinstance(row, dict) else None)
    b = message_author(current.get("meta") if isinstance(current, dict) else None)
    if not (is_person(a) and is_person(b)):
        return False
    return a.id == b.id or (a.id in owners and b.id in owners)


def prepend(turn: Any, rows: list[dict], message: str, *, replay: str) -> tuple[str, bool]:
    """*message* with the not-read restore for *rows* ahead of it, and whether it narrows.

    Each request is named by its own sender's line (``attribution.sender_line``), as
    the prompt names a message, and goes whole. A request the history *replay*
    already holds, or whose block *message* already carries (a verbatim recovery
    replay of a turn that took it), is left out. When any carried request is not
    the current sender's, the turn loses the owner's standing the way a steer of
    another's text takes it (``attribution.owner_standing``), and the second value
    is True: the caller sends the turn's tool prompts back to the owner alone.
    Both values are returned and *turn* is left as it is: the caller stores the
    message on the turn, the one writer of ``turn.message`` for this step.
    """
    from kiro_crew.shared_crew.attribution import owner_standing, sender_line
    from kiro_crew.shared_crew.owner import owner_principal_ids

    if not rows:
        return message, False
    slot = turn.slot
    owner_id = str(getattr(turn.state, "owner_id", "") or "")
    text = _replay.stopped_unread_preamble(
        [str(row.get("content") or "") for row in rows],
        senders=[sender_line(slot, row, owner_id=owner_id) for row in rows],
        replay=replay,
        message=message,
    )
    if not text:
        return message, False
    message = text + "\n\n" + message
    owners = owner_principal_ids(owner_id)
    current = turn._current_replay_message
    if owner_standing(True, *(_same_sender(row, current, owners) for row in rows)):
        return message, False
    slot._turn_owner_sent = False
    return message, True


def cancelled_turn_builder(slot: Any, rows: list[dict]) -> Callable[..., str] | None:
    """The cancelled-turn restore's builder while unread *rows* ride the same prompt.

    None when there are none. A walk from the newest stop card to the request before
    it could then name an unread request a second time, as a turn the model had:
    the newest card can be an unread request's, and a request given back can sit
    before the cancelled turn. The builder walks the live window with the unread
    rows left out, where the request before the newest card is the turn the
    provider did cancel, and takes the same arguments as
    ``build_cancelled_turn_preamble``.
    """
    if not rows:
        return None
    window = [
        row
        for row in slot.messages
        if not is_warm_task_brief_message(row) and not any(_same(row, r) for r in rows)
    ]
    head = window[-_CANCELLED_TAIL_ROWS:]

    def build(_log: Any, _key: str, *, replay: str | None = None) -> str:
        return _replay.cancelled_turn_preamble(
            head, user_cap=2000, assist_cap=2000, replay=replay or ""
        )

    return build


def delivered(turn_exit: Any) -> None:
    """The turn that took the carry reached the model with it: nothing to give back."""
    turn_exit.unread_requests = None


def give_back(slot: Any, turn_exit: Any) -> None:
    """Return what *turn_exit*'s turn took and did not deliver (:func:`delivered`).

    Given back oldest first, ahead of a request its own Stop just carried. The
    turn's outcome record clears them only when its prompt reached the model
    (``queue_cycle._turn_record_outcome``), so a turn stopped or failed before
    that, its own stream opened or not, hands them on.
    """
    rows = getattr(turn_exit, "unread_requests", None)
    if not rows:
        return
    turn_exit.unread_requests = None
    carried = getattr(slot, "_unread_requests", None)
    if not isinstance(carried, list):
        return
    slot._unread_requests = [r for r in rows if not any(_same(r, c) for c in carried)] + carried
