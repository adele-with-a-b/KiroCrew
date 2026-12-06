"""The standing of the turn that just ended, kept for its own Continue.

A turn's marks (``_turn_user_sent``, ``_turn_owner_sent``, ``_turn_patrol_wake``,
the channel origin) are cleared at its end (``queue_cycle._end_turn_tail``). A
Continue pressed after a turn that failed is a second turn of the same request, so
it holds that turn's owner mark, narrowed by who pressed: no more, no less. The tail
keeps the standing here just before the clear; the next turn's entry drops it
(``turn_entry``), and so does any user row that enters the window after it, as a
linked channel's turn or a cron run on its tab writes one with no slot task of its
own (:func:`user_row_entered`); a hard Stop forfeits it (``turn_stop``). It lives in
process memory only, so a restart carries nothing and the gate refuses as it did.

No recovery holds a patrol mark: a Continue of a patrol wake and the runner's own
retry of one run without it, so the patrol-wake arm admits neither; the next patrol
wake can dispatch.
"""

from __future__ import annotations

from typing import Any, NamedTuple


class EndedTurnStanding(NamedTuple):
    """Who the ended turn ran for, and which slot turn it was."""

    #: ``slot._turn_generation`` at the turn's end: a later turn makes it stale.
    generation: int
    user_sent: bool
    owner_sent: bool
    #: The turn's channel origin, or a channel steer that narrowed it.
    channel: bool
    #: A hard Stop ended the turn: its recovery holds nothing of this standing.
    forfeited: bool = False


def keep(slot: Any) -> None:
    """Keep the ending turn's standing, before its marks clear.

    Called on every exit (``queue_cycle._end_turn_tail``), a depth-1 exit included,
    so the last keep before the next turn's entry is the one a Continue reads.
    """
    generation = slot._turn_generation
    held = slot._ended_turn_standing
    if held is not None and held.forfeited and held.generation == generation:
        return
    slot._ended_turn_standing = EndedTurnStanding(
        generation=generation,
        user_sent=getattr(slot, "_turn_user_sent", False) is True,
        owner_sent=getattr(slot, "_turn_owner_sent", False) is True,
        channel=(
            getattr(slot, "_turn_channel_origin", False) is True
            or getattr(slot, "_turn_channel_narrowed", False) is True
        ),
    )


def forfeit(slot: Any) -> None:
    """A hard Stop of the running turn: nothing of its standing carries."""
    slot._ended_turn_standing = EndedTurnStanding(
        slot._turn_generation, False, False, False, forfeited=True
    )


def user_row_entered(slot: Any) -> None:
    """A user row entered *slot*'s window (``slot_transcript.append``): the standing ends.

    A linked channel's turn, a cron run on its tab, or a window rebuilt from the
    channel's transcript writes the slot with no slot task of its own, so the
    generation alone would still name the earlier turn; a Continue now is of what
    that row asked. A forfeit stays: the killed turn's exit must still find it.
    """
    held = getattr(slot, "_ended_turn_standing", None)
    if held is not None and not held.forfeited:
        slot._ended_turn_standing = None


def of_last_turn(slot: Any) -> EndedTurnStanding | None:
    """The standing of the slot's last turn, or None when none may carry."""
    held = getattr(slot, "_ended_turn_standing", None)
    if held is None or held.forfeited or held.generation != slot._turn_generation:
        return None
    return held


def press_holds(slot: Any, *, may_hold: bool) -> EndedTurnStanding | None:
    """The standing a Continue of *slot*'s failed last turn may hold, read before its insert.

    *may_hold* is the caller's: a person the owner gate passes pressed, for a turn
    that failed, and the press is neither an app's nor a channel's.
    """
    standing = of_last_turn(slot) if may_hold else None
    if standing is None or standing.channel:
        return None
    return standing


def held_owner_mark(slot: Any, hold: EndedTurnStanding | None) -> bool:
    """The owner mark for the insert: *hold*'s, unless a turn ended it meanwhile."""
    if hold is None or of_last_turn(slot) is not hold:
        return False
    return hold.owner_sent
