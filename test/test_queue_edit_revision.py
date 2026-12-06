"""Each queue edit advances a per-entry revision, and slot detail serves it.

A client orders ``queue_edit`` frames by this revision, so slot detail must carry it or a row
rebuilt by a refetch cannot refuse a late, older frame.
"""

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.chat_delivery import queue_entry_view
from kiro_crew.dashboard.slot_queue_repository import (
    SlotQueueRepository,
    durable_queue_entries,
    sanitize_restored_queue,
)


class _Owner:
    def __init__(self, queue):
        self._queue = queue


def _mine(entry_id: str, content: str) -> dict:
    """The person's own queued send: only it is edited."""
    return {"id": entry_id, "content": content, "_directive_user_origin": True}


def _edit(repo, owner, entry_id: str, content: str) -> bool:
    return repo.queue_edit_by_id(owner, entry_id, content, directive_user_origin=True)


def test_each_edit_advances_the_revision():
    owner = _Owner([_mine("q1", "original")])
    repo = SlotQueueRepository()
    assert _edit(repo, owner, "q1", "first") is True
    assert owner._queue[0]["edit_rev"] == 1
    assert _edit(repo, owner, "q1", "second") is True
    assert owner._queue[0]["edit_rev"] == 2


def test_revisions_count_per_entry():
    owner = _Owner([_mine("q1", "a"), _mine("q2", "b")])
    repo = SlotQueueRepository()
    assert _edit(repo, owner, "q1", "a1") is True
    assert _edit(repo, owner, "q1", "a2") is True
    assert _edit(repo, owner, "q2", "b1") is True
    assert owner._queue[0]["edit_rev"] == 2
    assert owner._queue[1]["edit_rev"] == 1


def test_an_unedited_entry_carries_no_revision():
    owner = _Owner([{"id": "q1", "content": "original"}])
    assert "edit_rev" not in owner._queue[0]


def test_slot_detail_view_carries_the_revision():
    assert queue_entry_view({"id": "q1", "content": "x", "edit_rev": 3})["editRev"] == 3


def test_slot_detail_view_omits_it_when_absent():
    assert "editRev" not in queue_entry_view({"id": "q1", "content": "x"})


def test_slot_detail_view_ignores_a_boolean_revision():
    """``True`` is an ``int``, so a bare isinstance check would publish it as revision 1."""
    assert "editRev" not in queue_entry_view({"id": "q1", "content": "x", "edit_rev": True})


@pytest.mark.asyncio
async def test_slot_detail_serves_the_revision_after_an_edit(tmp_path):
    """GET slot detail renders off a snapshot built in the handler, not the live entry."""
    state = _make_state(tmp_path)
    state.push_slots_update = lambda: None
    slot = state.get_or_create_slot("chat-1")
    slot.messages = [{"role": "user", "content": "hi"}]
    untouched = slot.queue_append("left alone", directive_user_origin=True)
    edited = slot.queue_append("original", directive_user_origin=True)
    assert slot.queue_edit_by_id(edited, "first", directive_user_origin=True) is True
    assert slot.queue_edit_by_id(edited, "second", directive_user_origin=True) is True

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get("/api/chat/slots/chat-1")
        assert resp.status == 200
        body = await resp.json()

    by_id = {q["id"]: q for q in body["queue"]}
    assert by_id[edited]["editRev"] == 2
    assert "editRev" not in by_id[untouched]


def test_a_restart_keeps_the_revision_and_the_restored_card_is_not_edited():
    """A tab still holds the card at its pre-restart revision, so the revision survives.
    A restart keeps no sender, so the restored card is nobody's to edit: the edit is
    refused and the revision stays where the tab last saw it."""
    owner = _Owner([_mine("q1", "original")])
    repo = SlotQueueRepository()
    _edit(repo, owner, "q1", "first")
    _edit(repo, owner, "q1", "second")

    restored = _Owner(sanitize_restored_queue(durable_queue_entries(owner._queue)))
    assert restored._queue[0]["edit_rev"] == 2
    assert _edit(repo, restored, "q1", "third") is False
    assert restored._queue[0]["content"] == "second"
    assert restored._queue[0]["edit_rev"] == 2


@pytest.mark.parametrize("stored", [True, 0, -4, "7", 2.5, None])
def test_restore_drops_a_revision_that_is_not_a_positive_integer(stored):
    restored = sanitize_restored_queue([{"id": "q1", "content": "x", "edit_rev": stored}])
    assert "edit_rev" not in restored[0]
