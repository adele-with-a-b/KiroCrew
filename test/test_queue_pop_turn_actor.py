"""A queued automated send names its sender on the row every open tab rebuilds.

A send that lands on a busy session is queued, and no ``chat_message`` echo
follows its drained user row: each open tab rebuilds that row from the drain's
``queue_pop`` frame alone. The stored row carries the entry's ``turnActor``
stamp (an app, a script's cron, another agent), so the frame carries it too:
a reader that tells a person's turn from an automated one then gets the same
answer on the live row as on the row a reload loads.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY, queue_for_next_turn


@pytest.fixture
def busy(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.broadcast_ws_owners = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = ""
    state.subagents = None
    slot = state.get_or_create_slot("busy-chat")
    slot.task = MagicMock(done=MagicMock(return_value=False))  # the busy queue path
    return state, slot


async def _drain(state, slot) -> dict:
    from kiro_crew.dashboard import chat_runner

    slot.task = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    return next(c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_pop")


def _stored_user_row(slot) -> dict:
    return [m for m in slot.messages if m.get("role") == "user"][-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", ["cron", "crew", "app"])
async def test_a_stamped_entry_rebuilds_a_row_with_the_stamp_the_stored_row_has(busy, actor):
    state, slot = busy
    queue_for_next_turn(state, slot, "the nightly report is ready", turn_actor=actor)
    pop = await _drain(state, slot)
    assert _stored_user_row(slot)["meta"][TURN_ACTOR_META_KEY] == actor
    assert pop["meta"][TURN_ACTOR_META_KEY] == actor


@pytest.mark.asyncio
async def test_a_persons_entry_rebuilds_a_row_with_no_stamp(busy):
    state, slot = busy
    queue_for_next_turn(state, slot, "what changed?", directive_user_origin=True)
    pop = await _drain(state, slot)
    assert TURN_ACTOR_META_KEY not in (_stored_user_row(slot).get("meta") or {})
    assert TURN_ACTOR_META_KEY not in (pop.get("meta") or {})


@pytest.mark.asyncio
async def test_a_stamp_that_is_not_text_is_not_sent(busy):
    state, slot = busy
    slot.queue_append("restored from disk", meta={TURN_ACTOR_META_KEY: {"forged": True}})
    pop = await _drain(state, slot)
    assert TURN_ACTOR_META_KEY not in (pop.get("meta") or {})
