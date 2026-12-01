"""A closed chat starts no queued turn.

A close cancels the running turn, and that turn's tail puts the steer it never
confirmed back at the head of the queue and drains. The close has already
popped the slot with its fence up, so a turn started there would load the same
session in a new process and run on a chat nobody sees. The drain
(``_start_next_queued_turn``) refuses a fenced slot, and turn admission refuses
a fenced slot that left the table before the turn was admitted, so a door that
does not pass the drain cannot start one either. The put-back message stays
queued, so the close's archive keeps it as a card. A close that does not happen
(refused before the pop, or rolled back after a failed save) drains the queue
its fence held back, and only that queue.
"""

from __future__ import annotations

import asyncio
import types

import pytest
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _app_client,
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn.turn_admission import (
    _current_binding,
    _require_current_binding,
)
from kiro_crew.testing.wait import await_until

_STEER = "the steer the cancelled turn put back"


class _TurnRecorder:
    """Stands in for ``chat_runner._run_chat`` for a turn the drain starts."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    async def __call__(self, _state, _slot, message: str, **_kwargs) -> None:
        self.messages.append(message)


@pytest.mark.asyncio
async def test_a_closed_slot_starts_no_queued_turn(state, monkeypatch) -> None:
    slot = state.get_or_create_slot("closed-w1")
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)
    slot._queue.append({"id": "q1", "content": _STEER})
    # What a committed close leaves behind: the fence up, the slot out of the table.
    slot.begin_close()
    state._slots.pop(slot.key, None)

    started = await chat_runner._start_next_queued_turn(state, slot)
    if slot.task is not None:
        await asyncio.wait({slot.task}, timeout=5)

    assert started is False
    assert successor.messages == []
    assert [entry["content"] for entry in slot._queue] == [_STEER]


@pytest.mark.asyncio
async def test_closing_a_chat_whose_turn_holds_a_steer_starts_no_turn(
    tmp_path, monkeypatch
) -> None:
    """The real close, on a running turn that holds a folded steer."""
    name = "chat-closing-1"
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name)
    slot.append("user", "start the work")
    slot.drain()
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)
    archived_queue: list[list[str]] = []

    async def _persist(*_a, **_kw) -> bool:
        archived_queue.append([entry.get("content") for entry in slot._queue])
        return True

    monkeypatch.setattr(handlers, "save_slot_off_loop", _persist)
    order: list[str] = []
    state.sessions.remove.side_effect = lambda *_a: order.append("session_teardown")
    running = asyncio.Event()

    async def _turn() -> None:
        # A steer typed into the running turn, folded and never confirmed.
        slot._pending_steers.append(_STEER)
        running.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # The cancelled turn's tail, as `_end_turn_tail` runs it.
            await chat_runner._hand_off_queue(
                state, slot, drain=True, allow_automatic_successor=True
            )
            raise

    slot.task = asyncio.create_task(_turn())
    await await_until(running, what="the turn began")

    await await_until(
        asyncio.ensure_future(handlers.close_slot(state, slot, name)),
        what="the close returned",
    )
    if slot.task is not None and not slot.task.done():
        await asyncio.wait({slot.task}, timeout=5)

    assert state.get_slot(name) is None
    assert successor.messages == [], "a closed chat started a queued turn"
    assert order == ["session_teardown"]
    assert archived_queue and archived_queue[-1] == [_STEER]


def test_admission_refuses_a_slot_a_close_fenced_and_popped(state) -> None:
    slot = state.get_or_create_slot("closed-w2")
    turn = types.SimpleNamespace(slot=slot, state=state, registered_slot=None)
    turn.selected_binding = _current_binding(turn)
    slot.begin_close()
    state._slots.pop(slot.key, None)

    with pytest.raises(chat_runner._MemoryUnavailable):
        _require_current_binding(turn)


def test_admission_still_runs_a_slot_that_was_never_registered(state) -> None:
    slot = state.get_or_create_slot("unregistered-w3")
    state._slots.pop(slot.key, None)
    turn = types.SimpleNamespace(slot=slot, state=state, registered_slot=None)
    turn.selected_binding = _current_binding(turn)

    _require_current_binding(turn)


@pytest.mark.asyncio
async def test_an_open_slot_still_drains_its_queue(state, monkeypatch) -> None:
    slot = state.get_or_create_slot("open-w4")
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)
    slot._queue.append({"id": "q4", "content": "the next message"})

    started = await chat_runner._start_next_queued_turn(state, slot)
    if slot.task is not None:
        await asyncio.wait({slot.task}, timeout=5)

    assert started is True
    assert successor.messages == ["the next message"]


def _refuse_the_close() -> None:
    raise handlers.SlotCloseError("refused before the pop", code="forbidden", status=403)


async def _settle(state, slot) -> None:
    """Wait, bounded, for the drain and the turn a close left behind."""
    for _ in range(3):
        pending = {task for task in state._background_tasks if not task.done()}
        if slot.task is not None and not slot.task.done():
            pending.add(slot.task)
        if not pending:
            return
        await asyncio.wait(pending, timeout=5)


@pytest.mark.asyncio
async def test_a_close_refused_before_the_pop_drains_the_queue_it_held(
    tmp_path, monkeypatch
) -> None:
    """A turn that ends inside a close keeps its queue; the refused close drains it."""
    name = "chat-refused-5"
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name)
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)
    slot._queue.append({"id": "q5", "content": "the next message"})
    ended_inside: list[bool] = []

    async def _a_turn_ends_while_the_close_awaits(_name):
        if not ended_inside:
            ended_inside.append(await chat_runner._start_next_queued_turn(state, slot))
        return None

    monkeypatch.setattr(handlers, "_retire_slot_nudge_loop", _a_turn_ends_while_the_close_awaits)

    with pytest.raises(handlers.SlotCloseError):
        await await_until(
            asyncio.ensure_future(
                handlers.close_slot(state, slot, name, pre_pop_check=_refuse_the_close)
            ),
            what="the refused close returned",
        )
    await _settle(state, slot)

    assert successor.messages == ["the next message"]
    assert len(ended_inside) == 1
    assert state.get_slot(name) is slot and not slot.is_closing
    assert slot._queue == []


@pytest.mark.asyncio
async def test_a_close_rolled_back_after_a_failed_save_runs_the_put_back_steer(
    tmp_path, monkeypatch
) -> None:
    """The close pops and cancels the turn, the save fails, the chat comes back."""
    name = "chat-rolled-back-6"
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name)
    slot.append("user", "start the work")
    slot.drain()
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)

    async def _failed_save(*_a, **_kw) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(handlers, "save_slot_off_loop", _failed_save)
    running = asyncio.Event()

    async def _turn() -> None:
        slot._pending_steers.append(_STEER)
        running.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await chat_runner._hand_off_queue(
                state, slot, drain=True, allow_automatic_successor=True
            )
            raise

    slot.task = asyncio.create_task(_turn())
    await await_until(running, what="the turn began")

    with pytest.raises(handlers.SlotCloseError):
        await await_until(
            asyncio.ensure_future(handlers.close_slot(state, slot, name)),
            what="the close returned",
        )
    await _settle(state, slot)

    assert successor.messages == [_STEER]
    assert state.get_slot(name) is slot and not slot.is_closing
    assert slot._queue == []


@pytest.mark.asyncio
async def test_a_refused_close_leaves_cards_no_drain_held_waiting(tmp_path, monkeypatch) -> None:
    """A queue the fence never held keeps waiting for the person, as on an idle chat."""
    name = "chat-refused-7"
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name)
    successor = _TurnRecorder()
    monkeypatch.setattr(chat_runner, "_run_chat", successor)
    slot._queue.append({"id": "q7", "content": "a card waiting for the person"})

    with pytest.raises(handlers.SlotCloseError):
        await await_until(
            asyncio.ensure_future(
                handlers.close_slot(state, slot, name, pre_pop_check=_refuse_the_close)
            ),
            what="the refused close returned",
        )
    await _settle(state, slot)

    assert successor.messages == []
    assert [entry["content"] for entry in slot._queue] == ["a card waiting for the person"]


def test_admission_refuses_a_closed_slot_whose_key_a_reopen_holds(state) -> None:
    closed = state.get_or_create_slot("reopened-w8")
    turn = types.SimpleNamespace(slot=closed, state=state, registered_slot=closed)
    turn.selected_binding = _current_binding(turn)
    closed.begin_close()
    state._slots.pop(closed.key, None)
    reopened = state.get_or_create_slot("reopened-w8")
    assert reopened is not closed
    # The turn read the key under the dispatch lock after the reopen.
    turn.registered_slot = reopened

    with pytest.raises(chat_runner._MemoryUnavailable):
        _require_current_binding(turn)
