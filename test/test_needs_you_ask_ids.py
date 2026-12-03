"""``needs_you.ask_ids``: one stable id per waiting ask, on every road that changes the set.

Each test changes a chat's waiting set by one road and reads the ids before and
after. ``_ids`` also checks that the count is the number of ids. Where a test
pins the value's other fields (``_rest``), the ids leave every one of them as it
is. Store tests write a real SQLite store under ``tmp_path``
(``waiting_asks_helpers``); time is the frozen clock.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from waiting_asks_helpers import WAITING_VIEW, Store

from kiro_crew.dashboard import needs_you, slot_projection, waiting_asks_store
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock

#: The frozen "now" every test reads: 2027-01-15T08:00:00Z.
NOW = 1_800_000_000.0
#: The session key of ``_ChatSlot("chat-1")``, as the store must spell it.
KEY = "dashboard:chat-1"


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    ManualClock(NOW).install(_floor_monkeypatch, slot_projection)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    made = Store(tmp_path)
    yield made
    made.close()


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    created = asyncio.new_event_loop()
    yield created
    created.close()


def _person(text: str, at: float) -> dict:
    return {"role": "user", "content": text, "ts": _stamp(at), "meta": {HUMAN_TURN_META_KEY: True}}


def _reply(text: str, at: float, mid: str = "m-reply") -> dict:
    return {"role": "assistant", "content": text, "ts": _stamp(at), "meta": {"mid": mid}}


def _slot(*rows: dict, key: str = "chat-1") -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.messages.extend(rows)
    return slot


def _ids(source: _ChatSlot | dict[str, Any] | None) -> list[str]:
    """The ids of a ``needs_you`` value or a slot's, after checking that it counts them."""
    value = source.to_dict()["needs_you"] if isinstance(source, _ChatSlot) else source
    if value is None:
        return []
    assert value["count"] == len(value["ask_ids"])
    return value["ask_ids"]


def _rest(value: dict[str, Any]) -> dict[str, Any]:
    return {field: value[field] for field in value if field != "ask_ids"}


def _moved_on() -> _ChatSlot:
    """A chat that asked ``[Q7a]`` once, then went on: its newest reply names no question."""
    return _slot(
        _person("Plan the release.", NOW - 500),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
        _person("Later. Fix the flaky test first.", NOW - 300),
        _reply("The test is fixed.", NOW - 200, "m-last"),
    )


def _asked_q7a(store: Store) -> None:
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()


# ── the newest-reply road ──


def test_a_replys_labels_and_options_line_are_named_never_worded():
    labelled = _slot(
        _person("Plan the release.", NOW - 300),
        _reply("Ready.\n[Q4a] Ship 0.13.2 tonight? I would.\n[Q4b] Tag it too?", NOW - 240),
    )
    value = labelled.to_dict()["needs_you"]
    assert _rest(value) == {
        "count": 2,
        "oldest_ts": NOW - 240,
        "first_words": "Q4a Ship 0.13.2 tonight? I would.",
        "row_id": "m-reply",
        "kinds": ["labelled"],
    }
    assert _ids(value) == ["label:Q4a", "label:Q4b"]
    offered = _slot(
        _person("Refresh the docs.", NOW - 120),
        _reply("Done.\n\nDrop the old page?\n[OPTIONS: Drop it | Keep it]", NOW - 60),
    )
    value = offered.to_dict()["needs_you"]
    assert _rest(value) == {
        "count": 1,
        "oldest_ts": NOW - 60,
        "first_words": "Drop the old page?",
        "row_id": "m-reply",
        "kinds": ["options"],
    }
    assert _ids(value) == [needs_you.OPTIONS_ASK_ID]
    # With labels the options line answers them and adds no id of its own.
    both = _slot(
        _person("Go on.", NOW - 30), _reply("[Q1a] Merge now?\n[OPTIONS: Merge | Wait]", NOW - 20)
    )
    assert _ids(both) == ["label:Q1a"]


def test_a_later_reply_that_asks_the_same_again_keeps_the_ids():
    first = [
        _person("Plan it.", NOW - 300),
        _reply("[Q1a] Ship it?\n[Q1b] Tag it?", NOW - 240, "m-1"),
    ]
    slot = _slot(*first)
    assert _ids(slot) == ["label:Q1a", "label:Q1b"]
    slot.messages.append(_person("Not sure yet.", NOW - 200))
    assert _ids(slot) == []  # the person's next message clears the reply's asks
    slot.messages.append(_reply("Still open:\n[Q1a] Ship it?\n[Q1b] Tag it?", NOW - 100, "m-2"))
    assert _ids(slot) == ["label:Q1a", "label:Q1b"]
    offered = _slot(
        _person("Go.", NOW - 90), _reply("Pick one.\n[OPTIONS: A | B]", NOW - 80, "m-a")
    )
    assert _ids(offered) == ["options"]
    offered.messages += [
        _person("Hm.", NOW - 70),
        _reply("Pick?\n[OPTIONS: C | D]", NOW - 60, "m-b"),
    ]
    assert _ids(offered) == ["options"]  # no part of the reply is in the id


def test_a_running_turn_drops_the_replys_ids_and_keeps_the_stores(
    store: Store, loop: asyncio.AbstractEventLoop
):
    reply = _slot(_person("Go.", NOW - 30), _reply("[Q1a] Go?", NOW - 20))
    assert _ids(reply) == ["label:Q1a"]
    reply.task = loop.create_future()
    assert _ids(reply) == []
    stored = _moved_on()
    _asked_q7a(store)
    stored.task = loop.create_future()
    assert _ids(stored) == ["label:Q7a"]


def test_crews_not_now_drops_the_replys_ids_and_bringing_back_restores_them():
    slot = _slot(_person("Plan it.", NOW - 300), _reply("[Q1a] Ship?\n[Q1b] Tag?", NOW - 240))
    assert _ids(slot) == ["label:Q1a", "label:Q1b"]
    slot._needs_you_set_aside = "m-reply"
    assert _ids(slot) == []
    slot._needs_you_set_aside = ""
    assert _ids(slot) == ["label:Q1a", "label:Q1b"]


def test_a_restart_keeps_the_ids():
    rows = [_person("Plan it.", NOW - 300), _reply("[Q2a] Ship?\n[OPTIONS: Yes | No]", NOW - 240)]
    before = _ids(_slot(*rows))
    # A restored chat is a new slot over the rows its transcript kept.
    restored = _slot(*json.loads(json.dumps(rows)))
    assert before == _ids(restored) == ["label:Q2a"]


# ── approvals and question cards ──


def _permission(slot: _ChatSlot, request_id: str, at: float) -> dict:
    row = {
        "role": "permission",
        "content": "Bash",
        "cls": json.dumps({"request_id": request_id, "tool_input": "ls"}),
        "ts": _stamp(at),
        "meta": {"mid": f"m-{request_id}"},
    }
    slot.messages.append(row)
    return row


def test_approvals_and_cards_are_named_by_their_ids(loop: asyncio.AbstractEventLoop):
    slot = _slot(_person("Run the shard.", NOW - 200))
    first = loop.create_future()
    slot.register_approval("r1", first, _permission(slot, "r1", NOW - 120))
    # A live approval whose permission row is not in the window still counts.
    second = loop.create_future()
    slot.register_approval("r2", second, {"role": "permission", "meta": {"mid": "m-r2"}})
    slot._coordinator_approvals = lambda key: [
        {"id": "spawn:1", "tool": "spawn", "tool_purpose": "review", "ts": NOW - 300}
    ]
    slot._question_pending = {"card-1": {"ts": NOW - 400, "questions": [{"question": "Which?"}]}}
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["kinds"], value["oldest_ts"]) == (
        4,
        ["approval", "question"],
        NOW - 400,
    )
    assert _ids(value) == ["approval:r1", "approval:r2", "approval:spawn:1", "question:card-1"]
    # Deciding, withdrawing or answering one takes its id and no other.
    first.set_result("approve")
    assert _ids(slot) == ["approval:r2", "approval:spawn:1", "question:card-1"]
    slot._coordinator_approvals = lambda key: []
    slot._question_pending = {}
    assert _ids(slot) == ["approval:r2"]


def test_a_workers_approval_keeps_its_id_on_its_conductors_row(
    store: Store, loop: asyncio.AbstractEventLoop
):
    root = _slot(
        _person("Lead the crew.", NOW - 50), _reply("[Q9a] Start?", NOW - 40), key="root-1"
    )
    worker = _slot(
        {"role": "user", "content": "[From root] Build it.", "ts": _stamp(NOW - 300)},
        _reply("Built.\n[Q1a] Cache it?", NOW - 200),
        key="worker-1",
    )
    worker.register_approval("r1", loop.create_future(), _permission(worker, "r1", NOW - 150))
    store.chat("dashboard:worker-1", NOW - 200)
    store.ask("dashboard:worker-1", "Q1b", NOW - 250)
    assert store.read()
    rows = [root.to_dict(), worker.to_dict()]
    assert _ids(rows[1]["needs_you"]) == ["approval:r1", "label:Q1b"]
    rows[0]["crew_mode_root"] = True
    rows[1]["crew_root"] = "root-1"
    needs_you.settle_crew_rows(SimpleNamespace(_slots={"root-1": root, "worker-1": worker}), rows)
    assert rows[1]["needs_you"] is None  # a worker never asks the person
    assert _ids(rows[0]["needs_you"]) == ["approval:r1", "label:Q9a"]


# ── the store road ──


def test_a_new_store_record_adds_its_id_and_a_later_reply_naming_it_adds_none(store: Store):
    slot = _moved_on()
    _asked_q7a(store)
    value = slot.to_dict()["needs_you"]
    assert _rest(value) == {
        "count": 1,
        "oldest_ts": NOW - 400,
        "first_words": "Q7a Ship tonight? I would.",
        "row_id": "m-ask",
        "kinds": ["labelled"],
    }
    assert _ids(value) == ["label:Q7a"]
    store.ask(KEY, "Q8a", NOW - 150, crew_mid="m-later")  # a second, different question
    assert store.read()
    assert _ids(slot) == ["label:Q7a", "label:Q8a"]
    # A later reply names Q7a again; the store has read it and keeps one record.
    slot.messages += [_person("Remind me.", NOW - 120), _reply("[Q7a] Ship tonight?", NOW - 100)]
    store.chat(KEY, NOW - 100)
    assert store.read()
    assert _ids(slot) == ["label:Q7a", "label:Q8a"]


@pytest.mark.parametrize("status", ["answered", "withdrawn", "aside"])
def test_closing_one_record_takes_its_id_and_no_other(store: Store, status: str):
    slot = _moved_on()
    _asked_q7a(store)
    store.ask(KEY, "Q8a", NOW - 150)
    assert store.read()
    store.set_status(KEY, "Q7a", status)
    assert store.read()
    assert _ids(slot) == ["label:Q8a"]


def test_an_expired_record_takes_its_id(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, expires_at=NOW + 60)
    assert store.read()
    assert _ids(slot) == ["label:Q7a"]
    store.run("UPDATE questions SET expires_at = ? WHERE label = ?", NOW - 1, "Q7a")
    assert store.read()
    assert _ids(slot) == []


def test_the_apps_not_now_and_crews_own_mark_hide_ids_and_bringing_back_restores_them(
    store: Store,
):
    slot = _moved_on()
    _asked_q7a(store)
    store.ask(KEY, "Q8a", NOW - 150)
    assert store.read()
    store.chat(KEY, NOW - 200, quiet_at=NOW - 300)  # the app's mark
    assert store.read()
    assert _ids(slot) == ["label:Q8a"]
    store.chat(KEY, NOW - 200)
    assert store.read()
    assert _ids(slot) == ["label:Q7a", "label:Q8a"]
    slot._needs_you_set_aside = "m-ask"  # the chat's own mark, on the asking reply
    assert _ids(slot) == ["label:Q8a"]
    slot._needs_you_set_aside = ""
    assert _ids(slot) == ["label:Q7a", "label:Q8a"]


def test_a_label_the_store_holds_twice_is_numbered_and_a_not_now_moves_no_number(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 450, epoch=1)
    store.ask(KEY, "Q1a", NOW - 350, epoch=2)
    assert store.read()
    assert _ids(slot) == ["label:Q1a", "label:Q1a#2"]
    store.chat(KEY, NOW - 200, quiet_at=NOW - 400)  # hides the first only
    assert store.read()
    assert _ids(slot) == ["label:Q1a#2"]
    store.chat(KEY, NOW - 200)
    assert store.read()
    assert _ids(slot) == ["label:Q1a", "label:Q1a#2"]


def test_a_record_of_an_earlier_chat_under_the_same_key_gives_no_id(store: Store):
    slot = _moved_on()
    slot.created_at = _stamp(NOW - 1000)
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 2000)  # asked before this chat was made
    store.ask(KEY, "Q1a", NOW - 900, epoch=2)
    assert store.read()
    assert _ids(slot) == ["label:Q1a"]  # this chat's own first Q1a, unnumbered


def test_the_store_one_reply_behind_changes_no_id(store: Store):
    slot = _slot(
        _person("Plan it.", NOW - 500),
        _reply("[Q7a] Ship tonight?", NOW - 400, "m-ask"),
        _person("Go on.", NOW - 30),
        _reply("[Q7b] Tag it too?", NOW - 20, "m-new"),
    )
    store.chat(KEY, NOW - 400)  # it has not read the newest reply
    store.ask(KEY, "Q7a", NOW - 400, crew_mid="m-ask")
    assert store.read()
    assert _ids(slot) == ["label:Q7a", "label:Q7b"]
    store.chat(KEY, NOW - 20)
    store.ask(KEY, "Q7b", NOW - 20, crew_mid="m-new")
    assert store.read()
    assert _ids(slot) == ["label:Q7a", "label:Q7b"]


def _break(store: Store, how: str) -> None:
    if how == "another schema":
        store.declared = [store.declaration(schema=2)]
    elif how == "app stopped":
        store.declared = []
    elif how == "half written":
        store.run_script(f"DROP VIEW {WAITING_VIEW};")
    else:  # unparsable
        os.remove(store.path)
        store.path.write_bytes(b"not a store " * 64)
    store.reader.forget_declaration()


def _mend(store: Store, how: str) -> None:
    if how == "half written":
        store.run_script(
            f"CREATE VIEW {WAITING_VIEW} AS SELECT key, label, epoch, status, asked_at, "
            "expires_at, line, crew_mid, crew_ts, reply_ts, turn_by_person, asks_owner "
            "FROM questions;"
        )
    elif how == "unparsable":
        os.remove(store.path)
        store.create()
        store.chat(KEY, NOW - 60)
        store.ask(KEY, "Q7a", NOW - 60, crew_mid="m-ask")
    store.declared = [store.declaration()]
    store.reader.forget_declaration()


@pytest.mark.parametrize("how", ["another schema", "app stopped", "half written", "unparsable"])
def test_a_store_ask_and_its_newest_reply_twin_share_one_id(store: Store, how: str):
    slot = _slot(_person("Plan it.", NOW - 120), _reply("[Q7a] Ship tonight?", NOW - 60, "m-ask"))
    store.chat(KEY, NOW - 60)  # the store has read the reply
    store.ask(KEY, "Q7a", NOW - 60, crew_mid="m-ask")
    assert store.read()
    assert _ids(slot) == ["label:Q7a"]
    _break(store, how)
    store.read()
    assert KEY not in waiting_asks_store.current().chats  # the newest-reply rule reads it
    assert _ids(slot) == ["label:Q7a"]
    _mend(store, how)
    assert store.read()
    assert KEY in waiting_asks_store.current().chats
    assert _ids(slot) == ["label:Q7a"]
