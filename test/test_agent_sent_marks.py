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


def _drain(state, target, monkeypatch) -> list[dict]:
    """Drain *target*'s queue once through the real drain (the turn itself
    stubbed), and answer the ``queue_pop`` frames it broadcast."""
    from unittest.mock import MagicMock

    from test_queue_drain_preserve_attachments import _drain_once

    target.task = None
    state.subagents = None
    state.broadcast_ws = MagicMock()
    asyncio.run(_drain_once(state, target))
    return [
        c.args[1]
        for c in state.broadcast_ws.call_args_list
        if c.args and c.args[0] == "queue_pop"
    ]


def _rows_with(target, text: str) -> list[dict]:
    return [m for m in target.messages if m.get("role") == "user" and text in m.get("content", "")]


def test_an_agent_run_carries_its_id_on_the_stored_rows_the_pops_and_the_wire(
    tmp_path, monkeypatch
):
    """Two agents' notes that waited together drain as ONE turn (an agent run):
    every row of the run keeps the run's id (``meta.agentRun``), stored, on its
    ``queue_pop`` frame (the row the page rebuilds live) and on the slot-detail
    wire, so a Bot's chat reads the run as one turn before and after a reload."""
    from kiro_crew.dashboard.chat_utils_display import _prepare_messages

    state = _make_state(tmp_path)
    atlas = _titled(_slot(state, "chat-1"), "Atlas lead")
    harbor = _titled(_slot(state, "chat-3"), "Harbor lead")
    target = _busy(_peer_target(state, "chat-2", atlas))
    _send(state, atlas, "chat-2", "run note one")
    _send(state, harbor, "chat-2", "run note two")

    pops = _drain(state, target, monkeypatch)

    rows = _rows_with(target, "run note")
    assert target._queue == [] and len(rows) == 2
    runs = {row["meta"]["agentRun"] for row in rows}
    assert len(runs) == 1
    (run,) = runs
    assert isinstance(run, str) and run
    assert [p["meta"]["agentRun"] for p in pops if "run note" in p["content"]] == [run, run]
    wire = [m for m in _prepare_messages(rows, False, live_child="") if m.get("role") == "user"]
    assert [m["meta"]["agentRun"] for m in wire] == [run, run]


def test_the_merged_row_keeps_the_last_senders_title():
    """A row merged from one sender's sends (the drain keeps ``relay`` only when
    every entry names the same sender, ``drained_rows``) wears that sender's
    newest title: the chat was renamed between its two sends."""
    relays = [
        {"senderKey": "chat-1", "via": "session_send", "senderTitle": "Atlas lead"},
        {"senderKey": "chat-1", "via": "session_send", "senderTitle": "Atlas lead (renamed)"},
    ]
    record = relay_spans.relay_for("body", relays, "[sent by session {caller} via {via}]")
    assert record is not None
    assert record["senderKey"] == "chat-1"
    assert record["senderTitle"] == "Atlas lead (renamed)"


def _idle_send(state, caller, target: str, message: str, monkeypatch) -> None:
    """``session_send`` to an idle target: delivered at once, the turn stubbed."""

    async def _fake_run_chat(_state, _slot, _prompt, **_kwargs):
        return None

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)

    async def _drive():
        await sc.send_to_target(
            state, caller_session_key=_key(caller), target=target, message=message
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(_drive())


def test_a_send_to_an_idle_target_stores_its_row_with_the_mark_and_the_title(
    tmp_path, monkeypatch
):
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Atlas lead")
    target = _peer_target(state, "chat-2", caller)

    _idle_send(state, caller, "chat-2", "straight to the Bot", monkeypatch)

    (row,) = _rows_with(target, "straight to the Bot")
    relay = row["meta"]["relay"]
    assert relay["senderKey"] == caller.key
    assert relay["senderTitle"] == "Atlas lead"
    assert row["meta"].get("human") is not True


def test_a_queued_send_keeps_the_mark_and_the_title_through_the_real_drain(
    tmp_path, monkeypatch
):
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Atlas lead")
    target = _busy(_peer_target(state, "chat-2", caller))
    _send(state, caller, "chat-2", "queued then drained")

    pops = _drain(state, target, monkeypatch)

    (row,) = _rows_with(target, "queued then drained")
    relay = row["meta"]["relay"]
    assert relay["senderKey"] == caller.key
    assert relay["senderTitle"] == "Atlas lead"
    (pop,) = [p for p in pops if "queued then drained" in p["content"]]
    assert pop["meta"]["relay"]["senderTitle"] == "Atlas lead"


def test_a_typed_row_carries_none_of_the_agent_marks(tmp_path, monkeypatch):
    """The person's typed message, queued and drained like the agent's, carries
    no ``relay``, no ``agentSent`` and no ``crew`` or ``cron`` actor: the keys the
    agent row has and the typed row lacks are exactly the delivery mark and the
    sender's address."""
    state = _make_state(tmp_path)
    caller = _titled(_slot(state, "chat-1"), "Atlas lead")
    target = _busy(_titled(_peer_target(state, "chat-2", caller), "Bot"))
    _send(state, caller, "chat-2", "the agent's words")
    cd.queue_for_next_turn(state, target, "my own words", composer_send=True)

    _drain(state, target, monkeypatch)
    if target._queue:
        _drain(state, target, monkeypatch)

    (agent,) = _rows_with(target, "the agent's words")
    (typed,) = _rows_with(target, "my own words")
    agent_keys, typed_keys = set(agent["meta"]), set(typed.get("meta") or {})
    assert not typed_keys & {"relay", "agentSent"}
    assert (typed.get("meta") or {}).get("turnActor") not in ("crew", "cron")
    # Compared key by key: the agent row has the delivery mark and its sender's
    # address; the typed row has nothing the agent row lacks.
    assert agent_keys - typed_keys == {"relay", "send_origin_slot"}
    assert typed_keys - agent_keys == set()


def test_a_merged_row_from_before_the_stamp_has_no_title():
    relays = [{"senderKey": "chat-1", "via": "session_send"}]
    record = relay_spans.relay_for("body", relays, "[sent by session {caller} via {via}]")
    assert record is not None
    assert "senderTitle" not in record
