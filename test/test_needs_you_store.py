"""``needs_you`` with an installed app's store of waiting asks: what counts, and what clears it.

Each test writes a real SQLite store under ``tmp_path`` (``waiting_asks_helpers``)
and runs the reader's one check on its own thread. Time is the frozen clock.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from waiting_asks_helpers import Store

from kiro_crew.dashboard import needs_you, slot_projection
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


@pytest.fixture(autouse=True)
def _no_chat_logged_behind() -> Iterator[None]:
    """Each test starts and ends with no chat logged as far behind, whatever ran before."""
    needs_you._behind.clear()
    yield
    needs_you._behind.clear()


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


def _moved_on() -> _ChatSlot:
    """A chat that asked ``[Q7a]`` once, then went on: its newest reply names no question."""
    return _slot(
        _person("Plan the release.", NOW - 500),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
        _person("Later. Fix the flaky test first.", NOW - 300),
        _reply("The test is fixed.", NOW - 200, "m-last"),
    )


def _asked_q7a(store: Store, **ask: object) -> None:
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask", **ask)
    assert store.read()


Q7A = {
    "count": 1,
    "oldest_ts": NOW - 400,
    "first_words": "Q7a Ship tonight? I would.",
    "row_id": "m-ask",
    "kinds": ["labelled"],
    "ask_ids": ["label:Q7a"],
}


# ── the bar: waits while a record waits; clears when answered, withdrawn or set aside ──


def test_a_waiting_record_keeps_the_chat_waiting_when_the_newest_reply_names_no_question(
    store: Store,
):
    slot = _moved_on()
    assert slot.to_dict()["needs_you"] is None  # the newest-reply rule, before any store
    _asked_q7a(store)
    assert slot.to_dict()["needs_you"] == Q7A


@pytest.mark.parametrize("status", ["answered", "withdrawn", "aside"])
def test_answering_or_withdrawing_the_label_clears_it(store: Store, status: str):
    slot = _moved_on()
    _asked_q7a(store)
    assert slot.to_dict()["needs_you"] == Q7A
    store.set_status(KEY, "Q7a", status)
    assert store.read()
    assert slot.to_dict()["needs_you"] is None


def test_the_quiet_mark_clears_it_and_a_later_question_lights_it_again(store: Store):
    slot = _moved_on()
    _asked_q7a(store)
    assert slot.to_dict()["needs_you"] == Q7A
    store.chat(KEY, NOW - 200, quiet_at=NOW - 100)
    assert store.read()
    assert slot.to_dict()["needs_you"] is None
    # Asked after the mark: it lights the chat; the quieted one stays out of the count.
    store.ask(KEY, "Q8a", NOW - 50, line="[Q8a] Tag it too?", crew_mid="m-later")
    assert store.read()
    assert slot.to_dict()["needs_you"] == {
        "count": 1,
        "oldest_ts": NOW - 50,
        "first_words": "Q8a Tag it too?",
        "row_id": "m-later",
        "kinds": ["labelled"],
        "ask_ids": ["label:Q8a"],
    }


def test_a_question_asked_at_the_mark_is_quiet_too(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200, quiet_at=NOW - 400)
    store.ask(KEY, "Q7a", NOW - 400)
    assert store.read()
    assert slot.to_dict()["needs_you"] is None


# ── never relights ──


def _names_q7a_again(at: float = NOW - 200) -> _ChatSlot:
    return _slot(
        _person("Plan the release.", NOW - 500),
        _reply("[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
        _person("Yes, ship it.", NOW - 300),
        _reply("[Q7a] is settled as you said: shipping tonight.", at, "m-last"),
    )


def test_an_answered_label_named_by_a_later_reply_does_not_relight(store: Store):
    slot = _names_q7a_again()
    assert slot.to_dict()["needs_you"]["kinds"] == ["labelled"]  # the newest-reply rule
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, status="answered")
    assert store.read()
    assert slot.to_dict()["needs_you"] is None


def test_an_unread_reply_naming_an_answered_label_does_not_relight(store: Store):
    slot = _names_q7a_again(at=NOW - 20)
    store.chat(KEY, NOW - 100)  # the store has not read the newest reply yet
    store.ask(KEY, "Q7a", NOW - 400, status="answered")
    assert store.read()
    assert slot.to_dict()["needs_you"] is None


def test_a_reply_the_store_has_not_read_counts_once_not_twice(store: Store):
    slot = _slot(
        _person("Go on.", NOW - 30),
        _reply("[Q7a] Ship tonight?\n[Q7b] Tag it too?", NOW - 20, "m-new"),
    )
    store.chat(KEY, NOW - 100)
    store.ask(KEY, "Q7a", NOW - 400, crew_mid="m-ask")
    assert store.read()
    value = slot.to_dict()["needs_you"]
    assert value["count"] == 2  # the store's Q7a and the unread reply's Q7b
    assert value["kinds"] == ["labelled"]
    assert value["oldest_ts"] == NOW - 400
    # Once the store has read the reply, its records alone count.
    store.chat(KEY, NOW - 20)
    store.ask(KEY, "Q7b", NOW - 20, crew_mid="m-new")
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 2


# ── no store, or no record for the chat: as before ──


def _asks_in_newest_reply() -> _ChatSlot:
    return _slot(
        _person("Plan the release.", NOW - 300),
        _reply("Ready.\n[Q4a] Ship 0.13.2 tonight? I would.\n[Q4b] Tag it too?", NOW - 240),
    )


_TODAY = {
    "count": 2,
    "oldest_ts": NOW - 240,
    "first_words": "Q4a Ship 0.13.2 tonight? I would.",
    "row_id": "m-reply",
    "kinds": ["labelled"],
    "ask_ids": ["label:Q4a", "label:Q4b"],
}


def test_no_store_reads_the_newest_reply_as_today(store: Store):
    store.declared = []
    store.read()
    assert _asks_in_newest_reply().to_dict()["needs_you"] == _TODAY
    assert _moved_on().to_dict()["needs_you"] is None


def test_a_chat_the_store_does_not_know_reads_the_newest_reply_as_today(store: Store):
    store.chat("dashboard:another-chat", NOW - 10)
    store.ask("dashboard:another-chat", "Q1a", NOW - 10)
    assert store.read()
    assert _asks_in_newest_reply().to_dict()["needs_you"] == _TODAY
    assert _moved_on().to_dict()["needs_you"] is None


def test_the_key_is_matched_as_the_exact_string(store: Store):
    for key in ("dashboard:Chat-1", "dashboard_chat-1", "chat-1", " dashboard:chat-1"):
        store.chat(key, NOW - 200)
        store.ask(key, "Q7a", NOW - 400)
    assert store.read()
    assert _moved_on().to_dict()["needs_you"] is None


def test_a_record_and_nothing_waiting_means_nothing_waits(store: Store):
    # The store has read the reply and holds no waiting record: its labels count nothing.
    store.chat(KEY, NOW - 240)
    assert store.read()
    assert _asks_in_newest_reply().to_dict()["needs_you"] is None


# ── the other kinds stay ──


def test_an_options_line_still_counts_once_beside_store_questions(store: Store):
    slot = _slot(
        _person("Plan the release.", NOW - 500),
        _reply("[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
        _person("Later. Refresh the docs.", NOW - 300),
        _reply("Done.\n\nDrop the old page?\n[OPTIONS: Drop it | Keep it]", NOW - 200, "m-last"),
    )
    _asked_q7a(store)
    value = slot.to_dict()["needs_you"]
    assert value["count"] == 2
    assert value["kinds"] == ["options", "labelled"]


def test_options_count_when_the_replys_labels_are_all_closed(store: Store):
    slot = _slot(
        _person("Yes to Q1a.", NOW - 300),
        _reply("[Q1a] Done as you chose.\n\nMerge now?\n[OPTIONS: Merge | Wait]", NOW - 200),
    )
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 900, status="answered")
    assert store.read()
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["kinds"]) == (1, ["options"])
    # While that label still waits, the choices answer it and add no ask of their own.
    store.set_status(KEY, "Q1a", "waiting")
    assert store.read()
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["kinds"]) == (1, ["labelled"])


def test_an_approval_counts_beside_store_questions(store: Store, loop: asyncio.AbstractEventLoop):
    slot = _moved_on()
    _asked_q7a(store)
    row = {
        "role": "permission",
        "content": "Bash",
        "cls": json.dumps({"request_id": "r1", "tool_input": "ls"}),
        "ts": _stamp(NOW - 60),
        "meta": {"mid": "m-r1"},
    }
    slot.messages.append(row)
    slot.register_approval("r1", loop.create_future(), row)
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["kinds"]) == (2, ["approval", "labelled"])


def test_a_question_card_counts_beside_store_questions(store: Store):
    slot = _moved_on()
    _asked_q7a(store)
    slot._question_pending = {
        "card-1": {"ts": NOW - 50, "questions": [{"question": "Which date format?"}]}
    }
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["kinds"]) == (2, ["question", "labelled"])


# ── which records count ──


def test_rows_are_counted_not_labels(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 450, epoch=1)
    store.ask(KEY, "Q1a", NOW - 350, epoch=2)
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 2


def test_a_running_turn_still_counts_a_store_question(
    store: Store, loop: asyncio.AbstractEventLoop
):
    slot = _moved_on()
    _asked_q7a(store)
    slot.task = loop.create_future()
    assert slot.to_dict()["needs_you"] == Q7A


def test_a_passed_expires_at_does_not_count(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, expires_at=NOW - 1)
    assert store.read()
    assert slot.to_dict()["needs_you"] is None
    store.ask(KEY, "Q7b", NOW - 390, expires_at=NOW + 60)
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 1


def test_a_null_asks_owner_counts_like_zero(store: Store):
    slot = _moved_on()
    _asked_q7a(store, asks_owner=None)
    assert slot.to_dict()["needs_you"] == Q7A


def test_a_plain_dispatched_chat_does_not_count_such_a_row(store: Store):
    slot = _moved_on()
    _asked_q7a(store, asks_owner=1)
    assert slot.to_dict()["needs_you"] is None


def test_a_conductors_own_chat_counts_a_row_addressed_to_its_dispatcher(store: Store):
    slot = _moved_on()
    slot.agent = "lead-conductor"
    slot.crew_mode_agent = "lead-conductor"
    _asked_q7a(store, asks_owner=1)
    assert slot.to_dict()["needs_you"] == Q7A


def test_a_workers_row_never_counts_store_questions(store: Store):
    root = _slot(_person("Lead the crew.", NOW - 50), key="root-1")
    worker = _slot(
        {"role": "user", "content": "[From root] Build it.", "ts": _stamp(NOW - 300)},
        _reply("Built.", NOW - 200),
        key="worker-1",
    )
    worker.agent = "lead-conductor"
    worker.crew_mode_agent = "lead-conductor"
    store.chat("dashboard:worker-1", NOW - 200)
    store.ask("dashboard:worker-1", "Q1a", NOW - 250, asks_owner=0)
    store.ask("dashboard:worker-1", "Q1b", NOW - 240, asks_owner=1)
    assert store.read()
    rows = [root.to_dict(), worker.to_dict()]
    assert rows[1]["needs_you"]["count"] == 2  # before the crew settles the list
    rows[0]["crew_mode_root"] = True
    rows[1]["crew_root"] = "root-1"
    state = SimpleNamespace(_slots={"root-1": root, "worker-1": worker})
    needs_you.settle_crew_rows(state, rows)
    assert rows[1]["needs_you"] is None
    assert rows[0]["needs_you"] is None


def test_a_record_older_than_the_chat_is_dropped(store: Store):
    slot = _moved_on()
    slot.created_at = _stamp(NOW - 1000)
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 2000)  # an earlier chat of the same name asked it
    assert store.read()
    assert slot.to_dict()["needs_you"] is None
    store.ask(KEY, "Q2a", NOW - 900)  # after the chat was made
    store.ask(KEY, "Q2b", None)  # an unreadable time is never dropped
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 2


def test_a_restored_legacy_chat_keeps_its_older_records(store: Store):
    # A restore from metadata with no creation time stamps the chat "now"; the
    # rows it holds are older, and so are the questions they asked.
    slot = _moved_on()
    slot.created_at = _stamp(NOW - 10)
    _asked_q7a(store)
    assert slot.to_dict()["needs_you"] == Q7A


def test_a_store_that_stopped_reading_the_chat_falls_back_to_today(
    store: Store, caplog: pytest.LogCaptureFixture
):
    # The owner answered, and nothing writes the store: its newest finished reply
    # has waited unread for longer than the limit.
    waited = needs_you.STORE_BEHIND_MAX_SECS + 1
    slot = _slot(
        _person("Plan the release.", NOW - waited - 300),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - waited - 200, "m-ask"),
        _person("Yes, ship it.", NOW - waited - 100),
        _reply("Shipping tonight.", NOW - waited, "m-last"),
    )
    store.chat(KEY, NOW - waited - 200)  # the store's last read: the asking reply
    store.ask(KEY, "Q7a", NOW - waited - 200)
    assert store.read()
    with caplog.at_level(logging.WARNING, logger=needs_you.__name__):
        assert slot.to_dict()["needs_you"] is None
        assert slot.to_dict()["needs_you"] is None
    said = [r.getMessage() for r in caplog.records if "far behind" in r.getMessage()]
    assert len(said) == 1
    assert KEY not in said[0] and "Q7a" not in said[0]
    # Once the store has read that reply, its record counts again.
    store.chat(KEY, NOW - waited)
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 1


def test_a_long_gap_between_two_replies_does_not_make_the_store_behind(store: Store):
    # The store read the asking reply 1000 s before the newest reply, which landed
    # 30 s ago and is simply the one reply it has not read yet.
    def chat(newest: str) -> _ChatSlot:
        return _slot(
            _person("Plan the release.", NOW - 1100),
            _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 1030, "m-ask"),
            _person("Let me think about it.", NOW - 60),
            _reply(newest, NOW - 30, "m-last"),
        )

    store.chat(KEY, NOW - 1030)
    store.ask(KEY, "Q7a", NOW - 1030, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()
    assert chat("Take your time.").to_dict()["needs_you"] == {
        "count": 1,
        "oldest_ts": NOW - 1030,
        "first_words": "Q7a Ship tonight? I would.",
        "row_id": "m-ask",
        "kinds": ["labelled"],
        "ask_ids": ["label:Q7a"],
    }
    # Answered meanwhile: a newest reply that names the label keeps the chat dark.
    store.set_status(KEY, "Q7a", "answered")
    assert store.read()
    assert chat("[Q7a] is settled: shipping tonight.").to_dict()["needs_you"] is None


# ── whether the store read the newest reply, and whether it is alive for the chat ──


def _asked_again_in_the_newest_reply(newest: str) -> _ChatSlot:
    """A chat whose newest reply, 200 s ago, came after the one the store read last."""
    return _slot(
        _person("Plan the release.", NOW - 1000),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 900, "m-ask"),
        _person("What else is open?", NOW - 300),
        _reply(newest, NOW - 200, "m-new"),
    )


def test_a_write_after_the_newest_reply_is_not_a_read_of_it(store: Store):
    # The store wrote the chat after the newest reply (an answer the app sent, a read
    # cut short) but read only as far as the earlier reply: the new question counts.
    slot = _asked_again_in_the_newest_reply("[Q8a] Ship the docs too? I would.")
    store.chat(KEY, NOW - 902, seen_at=NOW - 150)
    assert store.read()
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"], value["row_id"]) == (1, ["label:Q8a"], "m-new")


def test_an_unread_replys_new_label_counts_beside_the_stores_waiting_one_once(store: Store):
    slot = _asked_again_in_the_newest_reply("[Q7a] Still open.\n[Q8a] Ship the docs too? I would.")
    store.chat(KEY, NOW - 902, seen_at=NOW - 150)
    store.ask(KEY, "Q7a", NOW - 902, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"]) == (2, ["label:Q7a", "label:Q8a"])


def _idle_after_q7a(newest_at: float) -> _ChatSlot:
    """A chat that asked ``[Q7a]``, went on, and has sat idle since its newest reply."""
    return _slot(
        _person("Plan the release.", newest_at - 600),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", newest_at - 500, "m-ask"),
        _person("Later. Fix the flaky test first.", newest_at - 100),
        _reply("The test is fixed.", newest_at, "m-last"),
    )


def _asked_q7a_before(store: Store, newest_at: float, *, through_at: float, seen_at: float) -> None:
    # The transcript stamped the asking reply 2 s before Crew wrote its own row of it.
    store.chat(KEY, through_at, seen_at=seen_at)
    store.ask(KEY, "Q7a", newest_at - 502, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()


def test_an_idle_chat_keeps_its_older_store_question(store: Store):
    # The transcript stamped the newest reply 2 s before Crew wrote its own row of it,
    # and the store wrote the chat 1 s after that, 400 s ago.
    slot = _idle_after_q7a(NOW - 400)
    _asked_q7a_before(store, NOW - 400, through_at=NOW - 402, seen_at=NOW - 399)
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"], value["row_id"]) == (1, ["label:Q7a"], "m-ask")


def test_a_store_that_wrote_just_before_crews_stamp_is_alive(store: Store):
    # Its last write came 5 s before Crew's row of the newest reply, and nothing since.
    slot = _idle_after_q7a(NOW - 400)
    _asked_q7a_before(store, NOW - 400, through_at=NOW - 902, seen_at=NOW - 405)
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"]) == (1, ["label:Q7a"])


def test_a_store_that_stopped_writing_falls_back_to_the_newest_reply(
    store: Store, caplog: pytest.LogCaptureFixture
):
    newest_at = NOW - needs_you.STORE_BEHIND_MAX_SECS - 1
    slot = _idle_after_q7a(newest_at)
    _asked_q7a_before(store, newest_at, through_at=newest_at - 600, seen_at=newest_at - 600)
    with caplog.at_level(logging.WARNING, logger=needs_you.__name__):
        assert slot.to_dict()["needs_you"] is None
        assert slot.to_dict()["needs_you"] is None
    said = [r.getMessage() for r in caplog.records if "far behind" in r.getMessage()]
    assert len(said) == 1


def test_a_reference_the_person_marked_as_a_question_lights_the_chat(store: Store):
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "R3", NOW - 400, line="[R3] The release plan.", crew_mid="m-ask")
    assert store.read()
    assert slot.to_dict()["needs_you"] == {
        "count": 1,
        "oldest_ts": NOW - 400,
        "first_words": "R3 The release plan.",
        "row_id": "m-ask",
        "kinds": ["labelled"],
        "ask_ids": ["label:R3"],
    }


# ── the chat's own "Not now" mark beside the store ──


def _asked_and_set_aside() -> _ChatSlot:
    slot = _slot(
        _person("Plan the release.", NOW - 500),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
    )
    slot._needs_you_set_aside = "m-ask"
    return slot


def test_a_mark_from_before_the_install_still_holds(store: Store):
    slot = _asked_and_set_aside()
    assert slot.to_dict()["needs_you"] is None  # set aside under the newest-reply rule
    store.chat(KEY, NOW - 400)
    store.ask(KEY, "Q7a", NOW - 400, crew_mid="m-ask")  # the rebuilt store: waiting, no mark
    assert store.read()
    assert slot.to_dict()["needs_you"] is None
    # A question asked after that reply lights the chat again.
    store.ask(KEY, "Q8a", NOW - 100)
    assert store.read()
    assert slot.to_dict()["needs_you"]["count"] == 1


def test_a_press_in_the_behind_window_does_not_relight(store: Store):
    slot = _asked_and_set_aside()
    store.chat(KEY, NOW - 450)  # the store knows the chat and has not read the reply
    assert store.read()
    assert slot.to_dict()["needs_you"] is None
    store.chat(KEY, NOW - 400)
    store.ask(KEY, "Q7a", NOW - 400, crew_mid="m-ask")  # then it reads it
    assert store.read()
    assert slot.to_dict()["needs_you"] is None


# ── the row build ──


def test_the_row_build_reads_no_disk(store: Store, monkeypatch: pytest.MonkeyPatch):
    slot = _moved_on()
    _asked_q7a(store)
    slot.to_dict()  # the first build imports its helpers, which stats their files

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the row build touched the disk")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    monkeypatch.setattr(os, "stat", refuse)
    assert slot.to_dict()["needs_you"] == Q7A
