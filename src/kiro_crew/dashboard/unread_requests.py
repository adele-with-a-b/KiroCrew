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
it in the turn's own call (``_current_message``), a dashboard send, a linked
channel's reply, Edit & Resend and Rewind as they dispatch (:func:`opened_by`), a
nested ``/prompts get`` turn takes its outer turn's, and the turn's exit record
keeps it (``_TurnExit.opener``, an :class:`Opener`). Only a person's request is
noted: a row a person's message wrote (``meta.human``), or one whose maker said
its turn is a person's as it named it. An agent run the queue puts back runs
again by itself, and a Regenerate's request is one the model has. The next turn's prompt build takes the rows
one-shot where it takes ``prev_turn_cancelled`` (``chat_turn/prompt_assembly.py``)
and prepends the not-read restore (``replay.stopped_unread_preamble``). A turn that
took them gives them back at its end (:func:`give_back`) unless the provider session
kept its prompt, on the terms the merge cards are consumed on
(``turn_stats._merge_cards_reached_the_model``), so a chain of stops loses none of
them. The rows are read from the slot's live window, not the transcript on disk:
the window is written to disk by the periodic flush, and a successor a stop's
hand-off starts at once can build its prompt before that.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Opener:
    """The row that opened a turn, and what the turn's maker said of it.

    *person*: a person's message opened the turn, so a Stop before the model read it
    carries the row. *channel*: the turn came in through a messaging channel
    (``_directive_channel_origin``), so the row narrows a turn it rides as a steer
    of channel text does (:func:`prepend`).
    """

    row: dict
    person: bool = False
    channel: bool = False


#: The opener a turn starting in this task was made with, set by :func:`opened_by`
#: and claimed once by :func:`opening_row`.
_OPENING_ROW: ContextVar[Opener | None] = ContextVar("unread_requests_opening_row", default=None)


def _mid(row: Any) -> Any:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta.get("mid") if isinstance(meta, dict) else None


def _same(a: Any, b: Any) -> bool:
    """One transcript row: the same object, or the same ``meta.mid`` (a rebuilt window)."""
    return a is b or (_mid(a) is not None and _mid(a) == _mid(b))


def _human(row: Any) -> bool:
    meta = row.get("meta") if isinstance(row, dict) else None
    return isinstance(meta, dict) and meta.get(HUMAN_TURN_META_KEY) is True


async def opened_by(opener: Any, turn: Awaitable[_T], *, person: bool = False) -> _T:
    """Await *turn* as the turn *opener* opened, so its exit record names it.

    *opener* is the row the maker wrote, or a whole :class:`Opener` (a nested turn
    runs as its outer turn's). *person* is the maker's word that a person's message
    opened the turn, for a row that carries no ``meta.human`` of its own; the maker
    passes the same fact it gives the turn as ``_directive_user_origin``.
    """
    if not isinstance(opener, Opener):
        opener = Opener(opener, person=person) if isinstance(opener, dict) else None
    _OPENING_ROW.set(opener)
    return await turn


def opening_row(kwargs: Mapping[str, Any]) -> Opener | None:
    """The opener of the turn starting in this task, as the turn was made; the one rule.

    The queue drain names the row in the turn's call (``_current_message``); a maker
    that dispatches names it as it does (:func:`opened_by`). The turn is a person's
    when its row carries ``meta.human`` or its maker said so of that row, and a
    channel's when it runs with ``_directive_channel_origin``. A Regenerate's turn
    (``regenerate_hint``) has none: the model already holds its request and answer.
    Claimed once: a turn this one starts later (its successor, a nested turn) copies
    this task's context and must not inherit it.
    """
    named = _OPENING_ROW.get()
    _OPENING_ROW.set(None)
    if kwargs.get("regenerate_hint"):
        return None
    row = kwargs.get("_current_message")
    if not isinstance(row, dict):
        if named is None:
            return None
        row = named.row
    own = named if named is not None and named.row is row else None
    return Opener(
        row,
        person=_human(row) or (own is not None and own.person),
        channel=kwargs.get("_directive_channel_origin") is True
        or (own is not None and own.channel),
    )


def note_stopped(slot: Any, opener: Any) -> bool:
    """Carry *opener*, the opener of a turn a Stop ended unread, into *slot*'s next turn.

    Whether it was added: only a person's request is (:class:`Opener`), once; a bare
    row (a send its hold or admission ended) is one when it carries ``meta.human``.
    An agent run's rows, a cron's or an app's are not a person's request, and a run
    the queue puts back runs again by itself (``_settle_unread_run``).
    """
    if not isinstance(opener, Opener):
        opener = Opener(opener, person=_human(opener)) if isinstance(opener, dict) else None
    carried = getattr(slot, "_unread_requests", None)
    if (
        opener is None
        or not opener.person
        or not isinstance(carried, list)
        or any(_same(opener.row, c.row) for c in carried)
    ):
        return False
    carried.append(opener)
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


def take(slot: Any, turn: Any, *, skip: bool = False) -> list[Opener]:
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
    kept = [c for c in carried if any(_same(c.row, r) for r in live)]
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


def prepend(turn: Any, carried: list[Opener], message: str, *, replay: str) -> tuple[str, bool]:
    """*message* with the not-read restore for *carried* ahead of it, and whether it narrows.

    Each request is named by its own sender's line (``attribution.sender_line``), as
    the prompt names a message, and its text goes uncut. A request the history *replay*
    already holds, or whose block *message* already carries (a verbatim recovery
    replay of a turn that took it), is left out. The turn takes the narrowings a
    steer of that text would (``attribution.narrow_turn``): a channel's request
    narrows it to the channel, a request the turn's sender did not write clears the
    user mark, and one the owner did not write clears the owner mark. The turn's
    sender is the author of its opening row (``turn_exit.opener``), else of the row
    the turn found for its text. The second value is True when the user mark was
    cleared: the caller sends the turn's tool prompts back to the owner alone. The
    message is returned and ``turn.message`` is left as it is: the caller stores it,
    the one writer of ``turn.message`` for this step.
    """
    from kiro_crew.shared_crew.attribution import (
        TurnStanding,
        is_person,
        message_author,
        narrow_turn,
        sender_line,
    )
    from kiro_crew.shared_crew.owner import owner_principal_ids

    if not carried:
        return message, False
    slot = turn.slot
    owner_id = str(getattr(turn.state, "owner_id", "") or "")
    rows = [c.row for c in carried]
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
    opener = getattr(getattr(turn, "turn_exit", None), "opener", None)
    current = opener.row if isinstance(opener, Opener) else turn._current_replay_message

    def _standing(c: Opener) -> TurnStanding:
        author = message_author(c.row.get("meta"))
        return TurnStanding(
            user=not c.channel and _same_sender(c.row, current, owners),
            channel=c.channel,
            owner=is_person(author) and author.id in owners,
        )

    marks = narrow_turn(slot, *(_standing(c) for c in carried))
    return message, not marks.user


def cancelled_turn_builder(slot: Any, carried: list[Opener]) -> Callable[..., str] | None:
    """The cancelled-turn restore's builder while unread *carried* ride the same prompt.

    None when there are none. A walk from the newest stop card to the request before
    it could then name an unread request a second time, as a turn the model had:
    the newest card can be an unread request's, and a request given back can sit
    before the cancelled turn. The builder walks the live window with the unread
    rows left out, where the request before the newest card is the turn the
    provider did cancel, and takes the same arguments as
    ``build_cancelled_turn_preamble``.
    """
    if not carried:
        return None
    window = [
        row
        for row in slot.messages
        if not is_warm_task_brief_message(row) and not any(_same(row, c.row) for c in carried)
    ]
    head = window[-_CANCELLED_TAIL_ROWS:]

    def build(_log: Any, _key: str, *, replay: str | None = None) -> str:
        return _replay.cancelled_turn_preamble(
            head, user_cap=2000, assist_cap=2000, replay=replay or ""
        )

    return build


def delivered(turn_exit: Any) -> None:
    """The provider session kept the prompt that took the carry: nothing to give back."""
    turn_exit.unread_requests = None


def give_back(slot: Any, turn_exit: Any) -> None:
    """Return what *turn_exit*'s turn took and did not deliver (:func:`delivered`).

    Given back oldest first, ahead of a request its own Stop just carried. The
    turn's outcome record clears them only when the provider session kept its prompt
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
    slot._unread_requests = [
        r for r in rows if not any(_same(r.row, c.row) for c in carried)
    ] + carried
