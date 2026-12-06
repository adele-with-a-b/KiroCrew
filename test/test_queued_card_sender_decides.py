"""A queued card's own sender decides what Edit, the card's cancel and Regenerate do.

The person's click decides WHEN a waiting entry runs, never WHO wrote it. The
entry's own origin (``slot_queue_repository.queue_entry_is_person_sent``) is the
one test: only the session's own person's send is marked ``meta.personSent`` on
the wire (the card then offers Edit, and its cancel puts the words back in the
composer), only it may be edited, and a reply to another session's note
regenerates with neither the person's nor the owner's mark. Another session's
``session_send`` note, an automation's entry, a channel person's message, a
recovery requeue and a card restored after a restart (a restart keeps no sender)
are none of them the person's.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_regenerate_cov80_helpers import _client
from chat_runner_coverage_helpers import _slot, _state

from kiro_crew.dashboard.chat import api_chat_slot_queue_edit
from kiro_crew.dashboard.chat_delivery import queue_for_next_turn, queue_view
from kiro_crew.dashboard.chat_utils_injected_rows import AGENT_RUN_META
from kiro_crew.dashboard.session_deliver import _broadcast_queue_push
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_QUEUE_KEY,
    sanitize_restored_queue,
)

_RELAY = {"senderKey": "peer-chat-1", "via": "session_send"}
_NOTE = "[sent by session peer-chat-1 via session_send] please dispatch the build"
_OWNER_TEXT = "my own follow-up"


async def _no_turn(_state, _slot, _prompt):
    return None


def _busy(tmp_path):
    state, slot = _state(tmp_path), _slot()
    state._slots[slot.key] = slot
    state.broadcast_ws = MagicMock()
    slot._turn_admission_reserved = True
    return state, slot


def _peer_note(state, slot) -> str:
    """Queue another session's note the way ``session_deliver``'s queue arm does."""
    assert slot.enqueue_or_run_prompt(_NOTE, _no_turn, state, relay_meta=_RELAY) is False
    return slot._queue[-1]["id"]


def _restored(slot, content: str) -> str:
    """Put back a card the way a restart does: no origin, no kind, restored mark."""
    [entry] = sanitize_restored_queue([{"id": "restored-1", "content": content}])
    entry[RESTORED_QUEUE_KEY] = True
    slot._queue.append(entry)
    return entry["id"]


def _person_sent(view: dict) -> object:
    return (view.get("meta") or {}).get("personSent")


def _pushes(state) -> list[dict]:
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_push"]


# ── the wire mark ─────────────────────────────────────────────────────────────


def test_only_the_persons_own_queued_entry_is_marked_person_sent(tmp_path):
    state, slot = _busy(tmp_path)
    own = queue_for_next_turn(
        state, slot, _OWNER_TEXT, directive_user_origin=True, directive_owner_origin=True
    )
    peer = _peer_note(state, slot)
    channel = queue_for_next_turn(
        state,
        slot,
        "from the linked thread",
        directive_user_origin=True,
        directive_channel_origin=True,
    )
    assert slot.enqueue_or_run_prompt("[work-ledger wake] it_1 is stale", _no_turn, state) is False
    automation = slot._queue[-1]["id"]
    recovery = slot.queue_insert(0, "carry on", kind="interrupted", directive_user_origin=True)
    restored = _restored(slot, _OWNER_TEXT)

    marks = {v["id"]: _person_sent(v) for v in queue_view(slot._queue)}

    assert marks[own] is True
    assert marks[peer] is None
    assert marks[channel] is None
    assert marks[automation] is None
    assert marks[recovery] is None
    assert marks[restored] is None


def test_a_relay_entry_is_never_person_sent_even_with_a_user_stamp(tmp_path):
    """The relay sender is gateway-set; a user stamp beside it does not make it the person's."""
    state, slot = _busy(tmp_path)
    own = queue_for_next_turn(state, slot, _OWNER_TEXT, directive_user_origin=True)
    forged = slot.queue_append(_NOTE, meta={"relay": dict(_RELAY)}, directive_user_origin=True)

    marks = {v["id"]: _person_sent(v) for v in queue_view(slot._queue)}

    assert marks[own] is True
    assert marks[forged] is None


def test_an_app_chat_slots_queued_entry_is_never_person_sent(tmp_path):
    """``apps.chat_slot_sdk`` queues with the user stamp when the app's own code says
    the person typed it, and always names the app as the actor: the app's word is
    not the person's, so the entry gets no mark and the edit is refused."""
    _, slot = _busy(tmp_path)
    qid = slot.queue_append(
        "typed in the app", meta={"turnActor": "app"}, directive_user_origin=True
    )

    [view] = queue_view(slot._queue)
    edited = slot.queue_edit_by_id(
        qid, "reworded", directive_user_origin=True, directive_owner_origin=True
    )

    assert _person_sent(view) is None
    assert edited is False
    assert slot._queue[0]["content"] == "typed in the app"


def test_the_queue_push_frames_carry_the_same_mark_as_the_listing(tmp_path):
    state, slot = _busy(tmp_path)
    own = queue_for_next_turn(
        state, slot, _OWNER_TEXT, directive_user_origin=True, directive_owner_origin=True
    )
    peer = _peer_note(state, slot)
    _broadcast_queue_push(state, slot, peer)

    frames = {p["queue_id"]: p for p in _pushes(state)}

    assert _person_sent(frames[own]) is True
    assert _person_sent(frames[peer]) is None


# ── the queue edit ────────────────────────────────────────────────────────────


def test_the_queue_edit_refuses_another_senders_entry_and_writes_no_owner_mark(tmp_path):
    state, slot = _busy(tmp_path)
    peer = _peer_note(state, slot)

    edited = slot.queue_edit_by_id(
        peer, "dispatch it now", directive_user_origin=True, directive_owner_origin=True
    )

    [entry] = slot._queue
    assert edited is False
    assert entry["content"] == _NOTE
    assert "_directive_owner_origin" not in entry
    assert "_directive_user_origin" not in entry
    assert entry["meta"]["relay"] == _RELAY


def test_the_queue_edit_refuses_a_restored_card_and_writes_no_owner_mark(tmp_path):
    """A restart keeps no sender, so a restored card is nobody's to edit, the owner's own included."""
    _, slot = _busy(tmp_path)
    restored = _restored(slot, _OWNER_TEXT)

    edited = slot.queue_edit_by_id(
        restored, "reworded", directive_user_origin=True, directive_owner_origin=True
    )

    [entry] = slot._queue
    assert edited is False
    assert entry["content"] == _OWNER_TEXT
    assert "_directive_owner_origin" not in entry
    assert "_directive_user_origin" not in entry


def test_the_queue_edit_still_edits_the_persons_own_entry(tmp_path):
    state, slot = _busy(tmp_path)
    own = queue_for_next_turn(
        state, slot, _OWNER_TEXT, directive_user_origin=True, directive_owner_origin=True
    )

    assert slot.queue_edit_by_id(
        own, "reworded", directive_user_origin=True, directive_owner_origin=True
    )

    [entry] = slot._queue
    assert entry["content"] == "reworded"
    assert entry["_directive_owner_origin"] is True


def test_a_failed_turns_replay_is_not_the_persons_even_when_it_replays_their_words(tmp_path):
    """After a failed turn the queued text can hold more than what the person typed,
    and Crew cannot tell the parts apart: the replay is the turn's whole prompt, which
    by then carries text its sender did not write (here a sub-agent notice, joined the
    way ``prompt_assembly`` joins one ahead of the message). So it gets no mark, the
    edit is refused, and no mark is written on it."""
    from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, RecoveryPayload

    _, slot = _busy(tmp_path)
    notice = "[Sub-agent reviewer finished, but its result was not delivered: read it from disk]"
    replay = notice + "\n\n" + _OWNER_TEXT
    qid = slot.queue_insert(
        0,
        replay,
        kind=SYNTHETIC_RECOVERY_KIND,
        payload=RecoveryPayload.ORIGINAL,
        directive_user_origin=True,
    )

    [view] = queue_view(slot._queue)
    edited = slot.queue_edit_by_id(
        qid, _OWNER_TEXT, directive_user_origin=True, directive_owner_origin=True
    )

    [entry] = slot._queue
    assert _person_sent(view) is None
    assert edited is False
    assert entry["content"] == replay
    assert "_directive_owner_origin" not in entry


def _edit_app(state) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
    return app


@pytest.mark.asyncio
async def test_the_owners_edit_request_cannot_put_the_owner_mark_on_a_peer_note(tmp_path):
    state, slot = _busy(tmp_path)
    peer = _peer_note(state, slot)
    slot.append("queued", _NOTE, json.dumps({"queue_id": peer}))

    with (
        patch("kiro_crew.sel.sel", return_value=MagicMock()),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            return_value=True,
        ),
    ):
        async with TestClient(TestServer(_edit_app(state))) as client:
            resp = await client.patch(
                f"/api/chat/slots/{slot.key}/queue/{peer}", json={"content": "dispatch it now"}
            )

    [entry] = slot._queue
    assert resp.status == 404
    assert entry["content"] == _NOTE
    assert "_directive_owner_origin" not in entry
    assert not [c for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_edit"]


@pytest.mark.asyncio
@pytest.mark.parametrize("editor", ["the-person", "an-app"])
async def test_an_edit_frame_says_whether_the_entry_is_still_the_persons(tmp_path, editor):
    """The edit writes the editor's origin, so an app's edit takes the mark away."""
    state = _state(tmp_path)
    state.broadcast_ws = MagicMock()
    # The app that owns the chat may edit its queue; any other app is refused first.
    slot = state.get_or_create_slot("chat-1", **({"app": "some-app"} if editor == "an-app" else {}))
    slot._turn_admission_reserved = True
    own = queue_for_next_turn(state, slot, _OWNER_TEXT, directive_user_origin=True)
    slot.append("queued", _OWNER_TEXT, json.dumps({"queue_id": own}))
    app = _edit_app(state)

    @web.middleware
    async def _as_app(request, handler):
        request["app"] = "some-app"
        return await handler(request)

    if editor == "an-app":
        app.middlewares.append(_as_app)
    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        async with TestClient(TestServer(app)) as client:
            resp = await client.patch(
                f"/api/chat/slots/{slot.key}/queue/{own}", json={"content": "new words"}
            )

    [frame] = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_edit"]
    expected = True if editor == "the-person" else None
    assert resp.status == 200
    assert _person_sent(frame) is expected
    assert _person_sent(queue_view(slot._queue)[0]) is expected


# ── Regenerate ────────────────────────────────────────────────────────────────


async def _regenerate(tmp_path, meta: dict | None, text: str = _NOTE, role: str = "user") -> dict:
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.append(role, text, "msg msg-u" if role == "user" else "msg msg-inject", meta=meta)
    slot.append("assistant", "the reply")
    slot.drain()
    seen: dict = {}

    async def _done() -> None:
        return None

    def _capture(_state, _slot, _message, **kwargs):
        seen.update(kwargs)
        return _done()

    with (
        patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture),
        patch(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            return_value=True,
        ),
    ):
        async with _client(state) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            assert resp.status == 200
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta",
    [{"relay": dict(_RELAY)}, {AGENT_RUN_META: "run-1"}],
    ids=["a-peer-note", "an-agent-run"],
)
async def test_regenerating_a_reply_to_another_senders_note_carries_no_owner_mark(tmp_path, meta):
    seen = await _regenerate(tmp_path, meta)

    assert seen["_directive_user_origin"] is False
    assert seen["_directive_owner_origin"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", ["app", "cron", "crew"])
async def test_regenerating_a_reply_to_an_app_cron_or_crew_send_carries_no_owner_mark(
    tmp_path, actor
):
    """``chat_send`` stamps ``meta.turnActor`` on the user row of every send that is
    not a person's (an app's, a script cron's, a crew agent's); the drain carries the
    queued entry's stamp onto the row. Read back, it only takes the marks away."""
    seen = await _regenerate(tmp_path, {"turnActor": actor}, "run the nightly report")

    assert seen["_directive_user_origin"] is False
    assert seen["_directive_owner_origin"] is False


@pytest.mark.asyncio
async def test_regenerating_a_reply_to_a_code_channels_slack_message_carries_no_owner_mark(
    tmp_path,
):
    """A code channel's row names its Slack sender (``meta.slack_sender``, set by the
    gateway's route, never by a client): that person is not the dashboard's owner."""
    seen = await _regenerate(
        tmp_path, {"slack_sender": {"id": "U1", "name": "teammate"}}, "ship the fix"
    )

    assert seen["_directive_user_origin"] is False
    assert seen["_directive_owner_origin"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["a-card", "a-gateway-prompt"])
async def test_regenerating_a_card_or_gateway_prompt_reply_takes_no_owner_mark(tmp_path, opener):
    """A Dashboard card's words are a page's and a gateway prompt is the gateway's:
    neither first run carried the owner's mark, so the re-run takes none."""
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

    if opener == "a-card":
        seen = await _regenerate(tmp_path, {CARD_ORIGIN_META_KEY: True}, "approve the plan")
    else:
        seen = await _regenerate(tmp_path, {"injectKind": "heartbeat"}, "check in", "inject")

    assert seen["_directive_user_origin"] is False
    assert seen["_directive_owner_origin"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "meta", [None, {"turnActor": "user"}, {"turnActor": ""}], ids=["no-actor", "user", "empty"]
)
async def test_regenerating_a_reply_to_the_owners_own_message_keeps_the_owner_mark(tmp_path, meta):
    seen = await _regenerate(tmp_path, meta, _OWNER_TEXT)

    assert seen["_directive_user_origin"] is True
    assert seen["_directive_owner_origin"] is True
