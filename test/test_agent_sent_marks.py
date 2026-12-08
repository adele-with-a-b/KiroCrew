"""The marks a Bot's chat folds another agent's message by.

A chat-to-chat send stamps the sending chat's title on the row it delivers
(``meta.relay.senderTitle``), so the folded row can name its sender after that
chat is renamed or closed. A queued entry another agent sent carries
``meta.agentSent`` on the wire (the slot-detail listing and the live
``queue_push`` frame), so its queued card folds too. Nothing the person types
carries either mark, and the delivered row's other relay keys are unchanged.
"""

from __future__ import annotations

import asyncio

from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _peer_target,
    _slot,
)

from kiro_crew.dashboard import chat_delivery as cd
from kiro_crew.dashboard import relay_spans
from kiro_crew.dashboard import responsive_chat
from kiro_crew.dashboard import session_control as sc


def _titled(slot, title: str):
    slot.title = title
    slot._titled = True
    return slot


def _send(state, caller, target: str, message: str) -> dict:
    async def _drive():
        return await sc.send_to_target(
            state, caller_session_key=_key(caller), target=target, message=message
        )

    return asyncio.run(_drive())


def _entry(target, text: str) -> dict:
    return next(q for q in target._queue if text in q.get("content", ""))


def test_a_chat_to_chat_send_stamps_the_senders_title(tmp_path):
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Atlas lead")
    target = _busy(_peer_target(state, "chat-2", caller))

    _send(state, caller, "chat-2", "report for the Bot")

    relay = _entry(target, "report for the Bot")["meta"]["relay"]
    assert relay["senderTitle"] == "Atlas lead"
    # Additive only: the keys the delivery wrote before are all still there, as they were.
    assert set(relay) == {"senderKey", "via", "envelope", "senderTitle"}
    assert relay["senderKey"] == caller.key
    assert relay["via"] == "session_send"


def test_an_untitled_sender_stamps_no_title(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _busy(_peer_target(state, "chat-2", caller))

    _send(state, caller, "chat-2", "from a new chat")

    relay = _entry(target, "from a new chat")["meta"]["relay"]
    assert "senderTitle" not in relay
    assert set(relay) == {"senderKey", "via", "envelope"}


def test_a_long_title_is_bounded(tmp_path):
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Harbor lead " + "x" * 500)
    target = _busy(_peer_target(state, "chat-2", caller))

    _send(state, caller, "chat-2", "long title")

    title = _entry(target, "long title")["meta"]["relay"]["senderTitle"]
    assert title.startswith("Harbor lead") and len(title) == 120


def test_the_persons_typed_message_carries_no_agent_mark(tmp_path):
    state = _make_state(tmp_path)
    slot = _busy(_titled(_slot(state, "chat-2"), "Bot"))

    qid = cd.queue_for_next_turn(state, slot, "my own words", composer_send=True)

    entry = next(q for q in slot._queue if q["id"] == qid)
    meta = entry.get("meta") or {}
    assert "relay" not in meta
    view = cd.queue_entry_view(entry)
    assert "agentSent" not in (view.get("meta") or {})
    push: dict = {}
    responsive_chat.mark_written_on_push(slot, qid, push)
    assert "agentSent" not in (push.get("meta") or {})


def test_a_queued_relay_is_marked_agent_sent_on_the_wire(tmp_path):
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Atlas lead")
    target = _busy(_peer_target(state, "chat-2", caller))

    _send(state, caller, "chat-2", "queued from Atlas")

    entry = _entry(target, "queued from Atlas")
    want = {"senderKey": caller.key, "senderTitle": "Atlas lead"}
    assert cd.queue_entry_view(entry)["meta"]["agentSent"] == want
    push: dict = {}
    responsive_chat.mark_written_on_push(target, entry["id"], push)
    assert push["meta"]["agentSent"] == want


def test_a_queued_crew_actor_entry_is_marked_with_no_name(tmp_path):
    state = _make_state(tmp_path)
    slot = _busy(_slot(state, "chat-2"))

    qid = cd.queue_for_next_turn(state, slot, "a crew note", turn_actor="crew")

    entry = next(q for q in slot._queue if q["id"] == qid)
    assert cd.queue_entry_view(entry)["meta"]["agentSent"] == {}


def test_the_merged_row_keeps_the_last_senders_title():
    relays = [
        {"senderKey": "chat-1", "via": "session_send", "senderTitle": "Atlas lead"},
        {"senderKey": "chat-3", "via": "session_send", "senderTitle": "Harbor lead"},
    ]
    record = relay_spans.relay_for("body", relays, "[sent by session {caller} via {via}]")
    assert record is not None
    assert record["senderKey"] == "chat-3"
    assert record["senderTitle"] == "Harbor lead"


def test_a_merged_row_from_before_the_stamp_has_no_title():
    relays = [{"senderKey": "chat-1", "via": "session_send"}]
    record = relay_spans.relay_for("body", relays, "[sent by session {caller} via {via}]")
    assert record is not None
    assert "senderTitle" not in record
