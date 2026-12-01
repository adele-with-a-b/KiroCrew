"""A closed chat starts no queued turn.

A close cancels the running turn, and that turn's tail puts the steer it never
confirmed back at the head of the queue and drains. The close has already
popped the slot with its fence up, so a turn started there would load the same
session in a new process and run on a chat nobody sees. The drain
(``_start_next_queued_turn``) refuses a fenced slot, and turn admission refuses
a fenced slot that left the table before the turn was admitted, so a door that
does not pass the drain cannot start one either. The put-back message stays
queued, so the close's archive keeps it as a card.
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
    await asyncio.wait_for(running.wait(), timeout=5)

    await asyncio.wait_for(handlers.close_slot(state, slot, name), timeout=10)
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
