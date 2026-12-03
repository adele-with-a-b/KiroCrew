"""An answering send's "N answers sent" fold on every road it takes into the chat.

The plain idle send keeps ``meta.answers`` on its row (``chat_send``'s gate,
``dashboard/answers_meta.py``). Every other road writes its row from a reduced
meta: a steer into the running turn, a steer the turn ends before taking, a send
queued behind the turn, a held send, a steer taken back to the queue. Each one
carries the fold through ``answers_of``, the same gate with the same bounds. Only
a person's own send can carry it, and the text the model gets is the same with
or without it. The labels it names (``items``) stay where the text of the row,
entry or frame they are written on holds their words, as on the plain send.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import steer_requeue_helpers
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from steer_requeue_helpers import _owners_running_slot

from kiro_crew.dashboard import chat_runner

_patch_sel = steer_requeue_helpers._patch_sel

_SLOT = "test"
_TEXT = "Q1a go, but phone first.\nQ4a go."
_FOLD = {"count": 2, "app": "Answer Cards"}
_ITEM = {"message": {"ts": "t1", "id": "m1"}, "text": "[Q1a]", "words": "go, but phone first"}
# Words the text does not hold: this item drops itself and the fold stays.
_STRAY = {"message": {"ts": "t2"}, "text": "[Q6a]", "words": "water them all"}
_MARKED = {**_FOLD, "items": [_ITEM]}
# What a send names, and what each road keeps of it.
_SENT_AND_KEPT = pytest.mark.parametrize(
    "sent,kept", [(_FOLD, _FOLD), ({**_FOLD, "items": [_ITEM, _STRAY]}, _MARKED)]
)


def _user_rows(slot) -> list[dict]:
    return [m for m in slot.messages if m.get("role") == "user"]


def _frames(state, kind: str) -> list[dict]:
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == kind]


def _steer_client(**steer) -> MagicMock:
    client = MagicMock(supports_steer=True, steer=AsyncMock(**steer))
    client.supports_steer_retract = False
    return client


@pytest.fixture
def running(tmp_path, monkeypatch, _patch_sel):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", MagicMock())
    return state, _owners_running_slot(state, _SLOT)


async def _post(state, app, body: dict) -> dict:
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat", json={"slot": _SLOT, "message": _TEXT, **body})
        assert resp.status == 200
        return await resp.json()


async def _drain(state, slot):
    slot.task = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()) as run,
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    return run


@pytest.mark.asyncio
@_SENT_AND_KEPT
async def test_a_steered_answering_send_is_saved_and_pushed_folded(running, sent, kept):
    state, slot = running
    slot._acp_client = _steer_client(return_value=True)

    answer = await _post(state, _make_app(state), {"steer": True, "meta": {"answers": sent}})

    assert answer.get("steered") is True
    # The model gets the whole text, as it would without the fold.
    slot._acp_client.steer.assert_awaited_once_with(_TEXT)
    [row] = _user_rows(slot)
    assert row["content"] == _TEXT
    assert row["meta"]["steer"] is True
    assert row["meta"]["answers"] == kept
    [push] = _frames(state, "steer_push")
    assert push["meta"]["answers"] == kept


@pytest.mark.asyncio
async def test_a_persons_steer_keeps_only_the_items_its_own_text_holds(running):
    from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn

    state, slot = running
    slot._acp_client = _steer_client(return_value=True)
    sent = {**_FOLD, "items": [_ITEM, _STRAY]}

    outcome = await steer_into_running_turn(
        state, slot, _TEXT, attachments={"answers": sent}, user_origin=True
    )

    assert outcome == STEER_STEERED
    assert _user_rows(slot)[-1]["meta"]["answers"] == _MARKED
    assert _frames(state, "steer_push")[-1]["meta"]["answers"] == _MARKED


@pytest.mark.asyncio
@pytest.mark.parametrize("meta", [{}, {"answers": {"count": 0, "app": "Answer Cards"}}])
async def test_a_steered_send_without_a_fold_is_saved_as_before(running, meta):
    state, slot = running
    slot._acp_client = _steer_client(return_value=True)

    answer = await _post(state, _make_app(state), {"steer": True, "meta": meta})

    assert answer.get("steered") is True
    slot._acp_client.steer.assert_awaited_once_with(_TEXT)
    [row] = _user_rows(slot)
    assert "answers" not in row["meta"]
    assert "answers" not in (_frames(state, "steer_push")[0].get("meta") or {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin", [{"user_origin": False}, {"user_origin": True, "channel_origin": True}]
)
async def test_a_note_another_sender_steers_in_never_gains_the_fold(running, origin):
    from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn

    state, slot = running
    slot._acp_client = _steer_client(return_value=True)
    note = "a note from another chat: go, but phone first"

    outcome = await steer_into_running_turn(
        state, slot, note, attachments={"answers": {**_FOLD, "items": [_ITEM]}}, **origin
    )

    assert outcome == STEER_STEERED
    assert [r for r in _user_rows(slot) if "answers" in (r.get("meta") or {})] == []
    assert [f for f in _frames(state, "steer_push") if "answers" in (f.get("meta") or {})] == []
    assert "answers" not in (slot._steer_attachment_meta.get(note) or {})


@pytest.mark.asyncio
@_SENT_AND_KEPT
async def test_a_steer_the_turn_ends_before_taking_drains_folded(running, sent, kept):
    state, slot = running

    async def _steer(_message):
        chat_runner._requeue_unconsumed_steers(state, slot)
        return True

    slot._acp_client = _steer_client(side_effect=_steer)

    answer = await _post(state, _make_app(state), {"steer": True, "meta": {"answers": sent}})

    assert answer.get("queued") is True
    [entry] = slot._queue
    assert entry["meta"]["answers"] == kept
    run = await _drain(state, slot)
    assert run.call_args.args[2] == _TEXT
    row = _user_rows(slot)[-1]
    assert row["content"] == _TEXT
    assert row["meta"]["answers"] == kept
    assert _frames(state, "queue_pop")[-1]["meta"]["answers"] == kept


@pytest.mark.asyncio
@_SENT_AND_KEPT
async def test_a_queued_answering_send_drains_alone_and_folded(running, sent, kept):
    state, slot = running
    app = _make_app(state)

    assert (await _post(state, app, {"meta": {"answers": sent}})).get("queued") is True
    assert (await _post(state, app, {"message": "plain"})).get("queued") is True

    run = await _drain(state, slot)

    assert run.call_args.args[2] == _TEXT
    [row] = _user_rows(slot)
    assert row["content"] == _TEXT
    assert row["meta"]["answers"] == kept
    assert _frames(state, "queue_pop")[0]["meta"]["answers"] == kept
    # The fold counts one send, so the next queued send runs on its own.
    assert [entry["content"] for entry in slot._queue] == ["plain"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content,origin,kept",
    [
        (_TEXT, {"directive_user_origin": True}, _MARKED),
        # The row's own text, not the send's: words it does not hold drop out.
        ("Q4a go.", {"directive_user_origin": True}, _FOLD),
        (_TEXT, {"directive_user_origin": False}, None),
        (_TEXT, {"directive_user_origin": True, "directive_channel_origin": True}, None),
    ],
)
async def test_a_drained_entry_keeps_the_items_its_own_text_holds(running, content, origin, kept):
    state, slot = running
    slot.queue_append(content, meta={"answers": {**_FOLD, "items": [_ITEM, _STRAY]}}, **origin)

    await _drain(state, slot)

    [row] = [r for r in slot.messages if r.get("content") == content]
    assert (row.get("meta") or {}).get("answers") == kept
    [pop] = _frames(state, "queue_pop")
    assert (pop.get("meta") or {}).get("answers") == kept


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,kept",
    [
        ({"meta": {"answers": _FOLD}}, _FOLD),
        ({"meta": {"answers": {**_FOLD, "items": [_ITEM, _STRAY]}}}, _MARKED),
        # A hub conductor's send (``turn_origin``): no person typed it.
        ({"turn_origin": "agent", "meta": {"answers": _MARKED}}, None),
    ],
)
async def test_a_held_answering_send_keeps_its_fold(running, monkeypatch, body, kept):
    state, slot = running
    slot.task = None
    # A queued card's open editor holds the queue: the send waits behind it, and
    # background children keep the drain from starting it at once.
    monkeypatch.setattr(
        "kiro_crew.dashboard.queue_edit_hold.edit_hold_blocks_user_turn", lambda _slot: True
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.subagents_hold_user_messages", lambda *_a: True
    )

    answer = await _post(state, _make_app(state), body)

    assert answer.get("queued") is True
    [entry] = slot._queue
    assert entry["content"] == _TEXT
    assert entry["meta"].get("answers") == kept


@pytest.mark.asyncio
@_SENT_AND_KEPT
async def test_a_steer_taken_back_to_the_queue_keeps_its_fold(running, sent, kept):
    from kiro_crew.dashboard import steer_retract
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_steer_retract

    state, slot = running
    slot._acp_client = _steer_client(return_value=True)
    slot._acp_client.supports_steer_retract = True
    slot._acp_client.clear_pending_steers = AsyncMock(return_value=True)
    app = _make_app(state)
    app.router.add_post("/api/chat/slots/{slot}/steers/{mid}/retract", api_chat_slot_steer_retract)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat",
            json={"slot": _SLOT, "message": _TEXT, "steer": True, "meta": {"answers": sent}},
        )
        assert resp.status == 200
        [row] = _user_rows(slot)
        resp = await client.post(
            f"/api/chat/slots/{_SLOT}/steers/{row['meta']['mid']}/retract",
            json={"action": "queue"},
        )
        assert resp.status < 300
    await steer_retract.on_dropped(state, slot)

    [entry] = slot._queue
    assert entry["content"] == _TEXT
    assert entry["meta"]["answers"] == kept


@pytest.mark.parametrize(
    "text,origin,kept",
    [
        (_TEXT, {"directive_user_origin": True}, _MARKED),
        # The entry's own text, not the send's: words it does not hold drop out.
        ("Q4a go.", {"directive_user_origin": True}, _FOLD),
        (_TEXT, {"directive_user_origin": False}, None),
        (_TEXT, {"directive_user_origin": True, "directive_channel_origin": True}, None),
    ],
)
def test_a_queue_entry_keeps_the_fold_only_for_the_persons_own_send(tmp_path, text, origin, kept):
    from kiro_crew.dashboard.chat_delivery import queue_for_next_turn

    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot(_SLOT)
    sent = {**_FOLD, "items": [_ITEM, _STRAY]}

    qid = queue_for_next_turn(
        state, slot, text, answers_from={"answers": sent, "files": ["x"]}, **origin
    )

    [entry] = [item for item in slot._queue if item["id"] == qid]
    assert entry["meta"].get("answers") == kept
    assert kept or "answers" not in entry["meta"]


@pytest.mark.parametrize("content,kept", [(_TEXT, True), ("my own words now", False)])
def test_an_edit_that_changes_the_words_drops_the_fold(tmp_path, content, kept):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(_SLOT)
    qid = slot.queue_append(_TEXT, meta={"answers": dict(_FOLD)}, directive_user_origin=True)

    assert slot.queue_edit_by_id(qid, content, directive_user_origin=True) is True

    [entry] = slot._queue
    assert ("answers" in entry["meta"]) is kept
