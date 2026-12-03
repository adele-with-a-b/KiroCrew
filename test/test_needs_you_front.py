"""An ask the seat raised in an answer its front shows counts once, on the front's row.

A seat is a conductor mode chat that owns a board; a front is the small second chat
the owner types in. Pinned on the slot list the state really builds
(``serialize_slots``), after a line typed through the real ``api_chat`` handler ran
a real turn in the seat and the real copier wrote the answer into the front; only
the model is stubbed (``test_seat_front_answer._Answers``):

* an ask the owner can answer by typing in the front counts on the front's row and
  not on the seat's: the newest reply's labels and options line, a store record of
  a copied row, a card that does not block the turn;
* an approval and a blocking card stay on the seat's row;
* an ask no copy holds stays on the seat, and a chat with no link reads as before;
* the count only moves: one ask is one count across the two rows, also when an
  app's store holds a record of the copy, after a reload, and when the step fails.
"""

from __future__ import annotations

import asyncio
import json

import pytest
import work_ledger_projection_helpers
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_owner_steer_delivered_again import BOUND
from test_seat_front_answer import ANSWER, REPORT, _Answers, says
from test_seat_front_delivery import TEXT
from waiting_asks_helpers import Store

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import needs_you, seat_front
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.chat_utils import effective_session_key

# The projection suites' isolated data home and open ledger routes, for every test here.
_isolated = work_ledger_projection_helpers._isolated

#: What the seat says when it ends its answer on a question for the owner.
ASKS = (
    "The build is red on main since noon, so the release is paused for now.\n"
    "[Q1a] Should the release ship tonight anyway? I would hold it."
)
ASKS_WORDS = "Q1a Should the release ship tonight anyway? I would hold it."
CHOICES = (
    "The build is red on main since noon. Should the release ship tonight anyway?\n"
    "[OPTIONS: Ship it tonight | Hold the release]"
)
ASKS_AGAIN = (
    "The staging deploy is green again and the board has nothing else that is open.\n"
    "[Q2a] Should the patrol run every hour from now on?"
)
#: The owner's answer, typed in the front.
REPLY = "Hold it until the build is green."
#: The fixed reading of the step's clock; a test moves it to make an answer old.
AT = 1000.0


def _step():
    """The settle step's module, ``None`` on a tree that has none: rows then read as built."""
    try:
        from kiro_crew.dashboard import needs_you_front
    except ImportError:
        return None
    return needs_you_front


@pytest.fixture(autouse=True)
def clock(_floor_monkeypatch: pytest.MonkeyPatch) -> dict:
    """A new process for the step, and its one clock held still."""
    at = {"now": AT}
    step = _step()
    if step is not None:
        step.reset()
        _floor_monkeypatch.setattr(step, "_clock", lambda: at["now"])
    return at


@pytest.fixture
def store(tmp_path):
    made = Store(tmp_path)
    yield made
    made.close()


async def _rows(live: _Answers) -> dict[str, dict]:
    """The slot list by chat key, built again until the step has nothing left to ask."""
    step = _step()
    while True:
        rows = {row["key"]: row for row in live.state.serialize_slots()}
        asking = [task for task in getattr(step, "_TASKS", ()) if not task.done()]
        if not asking:
            return rows
        await asyncio.wait_for(asyncio.gather(*asking), BOUND)


def _count(row: dict) -> int:
    value = row[needs_you.FIELD]
    return 0 if value is None else value["count"]


async def _counts(live: _Answers) -> tuple[int, int]:
    """``(the front's count, the seat's count)`` on the list as built now."""
    rows = await _rows(live)
    return _count(rows[live.front.key]), _count(rows[live.slot.key])


async def _asked(tmp_path, monkeypatch, *steps, **kwargs) -> _Answers:
    """A seat that answered the line typed in its front with *steps*."""
    live = _Answers(tmp_path, monkeypatch, **kwargs)
    live.script[TEXT] = list(steps)
    await live.type_in(live.front, TEXT)
    await live.ends()
    return live


def _card(card_id: str, *, blocking: bool):
    """A step: the seat's agent opens a question card."""
    return lambda live: live.state.mark_question_pending(
        live.slot.key,
        blocking=blocking,
        card_id=card_id,
        questions=[{"question": "Which branch should the release be cut from?"}],
    )


def _copy_of(live: _Answers, text: str) -> dict:
    return next(row for row in live.copies() if row["content"] == text)


def _seat_mid(live: _Answers, text: str) -> str:
    return next(m for m in live.slot.messages if m.get("content") == text)["meta"]["mid"]


# ── 1: an ask the owner answers by typing in the front counts on the front ────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "kinds", "words"),
    [
        (ASKS, ["labelled"], ASKS_WORDS),
        (CHOICES, ["options"], "Should the release ship tonight anyway?"),
    ],
    ids=["a labelled question", "an options line"],
)
async def test_a_question_in_a_copied_answer_counts_on_the_front_and_names_the_copy(
    tmp_path, monkeypatch, said: str, kinds: list[str], words: str
) -> None:
    live = await _asked(tmp_path, monkeypatch, said)

    rows = await _rows(live)

    copy = _copy_of(live, said)
    assert copy["meta"]["rows"] == [_seat_mid(live, said)]
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None, "the front shows the question and its row says nothing waits"
    assert (value["count"], value["kinds"], value["first_words"]) == (1, kinds, words)
    assert value["row_id"] == copy["meta"]["mid"], "the row it names is the copy, in the front"
    assert rows[live.slot.key][needs_you.FIELD] is None, "counted a second time on the seat"


@pytest.mark.asyncio
async def test_a_card_that_does_not_block_counts_on_the_front_and_names_the_pointer(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(
        tmp_path, monkeypatch, says(REPORT), _card("card-7", blocking=False), ANSWER
    )
    assert "card-7" in live.slot._question_pending

    rows = await _rows(live)

    (pointer,) = live.pointers()
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and (value["count"], value["kinds"]) == (1, ["question"])
    assert value["first_words"] == "Which branch should the release be cut from?"
    assert value["row_id"] == pointer["meta"]["mid"]
    assert rows[live.slot.key][needs_you.FIELD] is None


@pytest.mark.asyncio
async def test_a_store_record_of_a_copied_row_counts_on_the_front_once(
    tmp_path, monkeypatch, store: Store
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    seat_row = next(m for m in live.slot.messages if m.get("content") == ASKS)
    asked_at = needs_you.ask_epoch(seat_row["ts"])
    seat_key, front_key = effective_session_key(live.slot), effective_session_key(live.front)
    store.chat(seat_key, asked_at)
    store.ask(
        seat_key, "Q1a", asked_at, line=ASKS.splitlines()[1], crew_mid=seat_row["meta"]["mid"]
    )
    assert store.read()

    rows = await _rows(live)

    copy = _copy_of(live, ASKS)
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and (value["count"], value["kinds"]) == (1, ["labelled"])
    assert (value["row_id"], value["first_words"]) == (copy["meta"]["mid"], ASKS_WORDS)
    assert rows[live.slot.key][needs_you.FIELD] is None

    # The app read the front too and keeps a record of the copy: still one ask in all.
    store.chat(front_key, asked_at)
    store.ask(front_key, "Q1a", asked_at, line=ASKS.splitlines()[1], crew_mid=copy["meta"]["mid"])
    assert store.read()

    assert await _counts(live) == (1, 0), "the store's record of the copy is a second count"


@pytest.mark.asyncio
async def test_a_record_of_the_copy_alone_counts_on_the_front_once_the_seat_answers_anew(
    tmp_path, monkeypatch, store: Store
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    seat_row = next(m for m in live.slot.messages if m.get("content") == ASKS)
    asked_at = needs_you.ask_epoch(seat_row["ts"])
    front_key = effective_session_key(live.front)
    # The app's store knows the front's copy and not the seat's original.
    store.chat(front_key, asked_at)
    store.ask(
        front_key,
        "Q1a",
        asked_at,
        line=ASKS.splitlines()[1],
        crew_mid=_copy_of(live, ASKS)["meta"]["mid"],
    )
    assert store.read()
    assert await _counts(live) == (1, 0), "the record repeats the ask that moved"

    # The seat answers a line typed in the seat itself: its own ask for the copy ends.
    live.script["patrol"] = [ANSWER]
    await live.type_in(live.slot, "How is the patrol doing?")
    await live.ends()

    assert await _counts(live) == (1, 0), "the record is the front's own and counts there"


# ── 2: what only the seat can answer stays on the seat ───────────────────────


@pytest.mark.asyncio
async def test_a_blocking_card_stays_on_the_seat_beside_the_question_that_moved(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, says(REPORT), _card("card-1", blocking=True), ASKS)

    rows = await _rows(live)

    front, seat = rows[live.front.key][needs_you.FIELD], rows[live.slot.key][needs_you.FIELD]
    assert front is not None and (front["count"], front["kinds"]) == (1, ["labelled"])
    assert seat is not None and (seat["count"], seat["kinds"]) == (1, ["question"])
    assert seat["row_id"] is None, "a card has no row, on either chat"


@pytest.mark.asyncio
async def test_an_approval_stays_on_the_seat_beside_the_question_that_moved(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    waits = asyncio.get_running_loop().create_future()
    live.slot._approval_futures["req-1"] = waits
    try:
        rows = await _rows(live)
    finally:
        waits.cancel()

    front, seat = rows[live.front.key][needs_you.FIELD], rows[live.slot.key][needs_you.FIELD]
    assert front is not None and (front["count"], front["kinds"]) == (1, ["labelled"])
    assert seat is not None and (seat["count"], seat["kinds"]) == (1, ["approval"])


# ── 3: everything else is untouched ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_ask_of_the_seat_that_no_copy_holds_stays_on_the_seat(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)

    # The owner types in the seat itself: that answer is copied nowhere.
    live.script["patrol"] = [ASKS_AGAIN]
    await live.type_in(live.slot, "How is the patrol doing?")
    await live.ends()

    assert _seat_mid(live, ASKS_AGAIN) not in [m for c in live.copies() for m in c["meta"]["rows"]]
    rows = await _rows(live)
    assert rows[live.front.key][needs_you.FIELD] is None
    seat = rows[live.slot.key][needs_you.FIELD]
    assert seat is not None and (seat["count"], seat["row_id"]) == (1, _seat_mid(live, ASKS_AGAIN))


@pytest.mark.asyncio
async def test_a_chat_with_no_link_reads_byte_for_byte_as_the_rows_were_built(
    tmp_path, monkeypatch
) -> None:
    live = _Answers(tmp_path, monkeypatch, linked=False)
    live.script[TEXT] = [ASKS]
    await live.type_in(live.slot, TEXT)
    await live.ends()

    rows = await _rows(live)

    assert (_count(rows[live.front.key]), _count(rows[live.slot.key])) == (0, 1)
    step = _step()
    assert step is not None and step._NOTED == {} and step._HOLDS == {}, "kept for no link"
    monkeypatch.setattr(step, "_settle_front_rows", lambda state, rows: None)
    assert json.dumps(live.state.serialize_slots(), sort_keys=True, default=str) == json.dumps(
        list(rows.values()), sort_keys=True, default=str
    )


# ── 4, 6: derived on every list; the seat counts again when the link is gone ──


@pytest.mark.asyncio
async def test_the_seat_counts_its_ask_again_on_the_list_after_the_link_is_removed(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)
    before = [(m["role"], m["content"], dict(m["meta"])) for m in live.front.messages]

    seat_front.write({live.slot.key: None})

    rows = {row["key"]: row for row in live.state.serialize_slots()}
    assert (_count(rows[live.front.key]), _count(rows[live.slot.key])) == (0, 1), "the next list"
    assert rows[live.slot.key][needs_you.FIELD]["row_id"] == _seat_mid(live, ASKS)
    assert [(m["role"], m["content"], m["meta"]) for m in live.front.messages] == before


@pytest.mark.asyncio
async def test_the_seat_counts_its_ask_again_once_a_condition_of_the_link_fails(
    tmp_path, monkeypatch, clock: dict
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)

    wl.ensure_conductor(live.front.key, goal="a board of its own")
    clock["now"] += _step().RECHECK_SECS

    assert await _counts(live) == (0, 1)


@pytest.mark.asyncio
async def test_the_counts_are_the_same_after_both_chats_are_saved_dropped_and_restored(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)
    copy_mid = _copy_of(live, ASKS)["meta"]["mid"]

    for name in ("slot", "front"):
        slot = getattr(live, name)
        slot.drain()
        _save_slot_to_history(live.state, slot, closed=False)
        del live.state._slots[slot.key]
        restored = _rehydrate_slot_from_history(live.state, slot.key)
        assert restored is not None and restored is not slot
        setattr(live, name, restored)
    seat_front.reset_cache()
    _step().reset()

    rows = await _rows(live)

    assert (_count(rows[live.front.key]), _count(rows[live.slot.key])) == (1, 0)
    assert rows[live.front.key][needs_you.FIELD]["row_id"] == copy_mid


# ── 7: the owner answers by typing in the front ──────────────────────────────


@pytest.mark.asyncio
async def test_an_answer_typed_in_the_front_clears_both_rows(tmp_path, monkeypatch) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)

    live.script[REPLY] = [ANSWER]
    await live.type_in(live.front, REPLY)
    await live.ends()

    assert any(m["role"] == "user" and REPLY in m["content"] for m in live.slot.messages)
    assert await _counts(live) == (0, 0)


# ── a fault costs the step only ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_fault_inside_the_step_sends_the_list_with_the_rows_as_they_were_built(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)
    step = _step()

    def _broken(front, seat_key):
        raise RuntimeError("the front's rows could not be read")

    monkeypatch.setattr(step, "_copies", _broken)

    rows = {row["key"]: row for row in live.state.serialize_slots()}

    assert len(rows) == 2, "the list did not go out"
    assert (_count(rows[live.front.key]), _count(rows[live.slot.key])) == (0, 1)
    assert rows[live.slot.key][needs_you.FIELD]["row_id"] == _seat_mid(live, ASKS)


@pytest.mark.asyncio
async def test_a_fault_inside_the_note_sends_the_list_with_the_rows_as_they_were_built(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    assert await _counts(live) == (1, 0)

    def _broken(*parts):
        raise RuntimeError("the row's asks could not be kept")

    monkeypatch.setattr(_step(), "_Parts", _broken)

    rows = {row["key"]: row for row in live.state.serialize_slots()}

    assert len(rows) == 2, "the list did not go out"
    assert (_count(rows[live.front.key]), _count(rows[live.slot.key])) == (0, 1)
    assert rows[live.slot.key][needs_you.FIELD]["row_id"] == _seat_mid(live, ASKS)


# ── 8: two asks on one row are two entries with their own rows ───────────────


@pytest.mark.asyncio
async def test_a_leftover_ask_of_the_front_and_a_moved_one_are_counted_apart(
    tmp_path, monkeypatch
) -> None:
    live = await _asked(tmp_path, monkeypatch, ASKS)
    live.state.mark_question_pending(
        live.front.key,
        blocking=True,
        card_id="own-1",
        questions=[{"question": "Keep these notes for next week?"}],
    )

    rows = await _rows(live)

    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and (value["count"], value["kinds"]) == (2, ["question", "labelled"])
    assert rows[live.slot.key][needs_you.FIELD] is None

    # Each goes on its own: the front's card answered, the moved ask is what is left.
    live.state.clear_question_pending(live.front.key, card_id="own-1")
    rows = await _rows(live)
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and value["count"] == 1
    assert value["row_id"] == _copy_of(live, ASKS)["meta"]["mid"]


@pytest.mark.asyncio
async def test_two_moved_asks_name_two_rows_of_the_front(tmp_path, monkeypatch) -> None:
    live = await _asked(tmp_path, monkeypatch, says(REPORT), _card("card-7", blocking=False), ASKS)

    rows = await _rows(live)

    (pointer,) = live.pointers()
    copy = _copy_of(live, ASKS)
    assert pointer["meta"]["mid"] != copy["meta"]["mid"]
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and (value["count"], value["kinds"]) == (2, ["question", "labelled"])
    assert value["row_id"] == pointer["meta"]["mid"], "the oldest of the two names the row"
    assert rows[live.slot.key][needs_you.FIELD] is None
    step = _step()
    kept, moved = step.moved_asks(
        step._NOTED[live.slot.key], *step._copies(live.front, live.slot.key)
    )
    assert kept == []
    assert sorted(ask.row_id for ask in moved) == sorted(
        [pointer["meta"]["mid"], copy["meta"]["mid"]]
    )

    # The card answered in the seat: the question in the copy is what is left.
    live.state.clear_question_pending(live.slot.key, card_id="card-7")
    rows = await _rows(live)
    value = rows[live.front.key][needs_you.FIELD]
    assert value is not None and (value["count"], value["row_id"]) == (1, copy["meta"]["mid"])
