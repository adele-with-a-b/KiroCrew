"""The store's own test store, read as the gateway reads a real one (its read contract 1).

``test/data/waiting_asks_door/`` is the store's fixture folder, with its comments
reworded and ``read_door.py`` laid out by black for this repository's format
gate; every statement, row and column is the store's. It holds the store's schema
as a new file of the store's own code holds it, nine made-up chats' rows, and its
read recipe. The file is built here in WAL mode, the journal every writer of the
store sets, and read by the gateway's reader through the two views an app
declares, at rest: the writer has closed and no side file sits beside the store.
Crew stamps its row of each reply 2 s after the transcript did (the store's
``through_at``), and every row is drawn an hour after the fixture's last reply:
the store is alive for each chat it shows (its ``seen_at`` is after Crew's
stamp), so each such chat is counted by its records.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from kiro_crew.dashboard import needs_you, slot_projection, waiting_asks_store
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.waiting_asks_store import Declared, StoreReader
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock

DOOR = Path(__file__).parent / "data" / "waiting_asks_door"
#: 17:30 UTC on the fixture's day: an hour after its last reply.
NOW = 1_795_627_800.0
#: How much later Crew stamps its own row of a reply than the transcript does.
CREW_LATER = 2.0
# The fixture's own times, UTC epoch seconds, named by the hour.
AT_10_00 = 1_795_600_800.0
AT_10_30 = 1_795_602_600.0
AT_11_00 = 1_795_604_400.0
AT_12_00 = 1_795_608_000.0
AT_12_30 = 1_795_609_800.0
AT_13_00 = 1_795_611_600.0
AT_14_30 = 1_795_617_000.0
AT_15_30 = 1_795_620_600.0
AT_16_00 = 1_795_622_400.0
AT_16_30 = 1_795_624_200.0
#: The chats both views show; the other four (not filled, a terminal session,
#: closed, its agent not known) are in neither.
SHOWN = {"fixture:chat-1", "fixture:chat-2", "fixture:chat-3", "fixture:chat-8", "fixture:chat-9"}


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    ManualClock(NOW).install(_floor_monkeypatch, slot_projection)


@pytest.fixture
def door(tmp_path: Path) -> Iterator[Path]:
    """The fixture's store on disk, at rest, read once by the gateway's reader."""
    path = tmp_path / "store.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript((DOOR / "schema.sql").read_text(encoding="utf-8"))
        conn.executescript((DOOR / "rows.sql").read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()
    # At rest: the writer's close took both side files away, as the store's own does.
    assert not Path(f"{path}-wal").exists() and not Path(f"{path}-shm").exists()
    home = tmp_path / "crew-home"
    home.mkdir()
    declared = Declared("door-fixture", str(path), 1, "door_chats_v1", "door_waiting_v1", "quiet")
    reader = StoreReader(
        declared=lambda: [declared], data_home=lambda: str(home), monotonic=lambda: 0.0
    )
    try:
        assert reader.check_once()
        yield path
    finally:
        reader.close()
        waiting_asks_store._publish(waiting_asks_store.EMPTY)
        needs_you._behind.clear()


def _recipe() -> ModuleType:
    """The store's own read recipe, loaded from the copied folder."""
    spec = importlib.util.spec_from_file_location("read_door", DOOR / "read_door.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _person(text: str, at: float) -> dict[str, Any]:
    return {"role": "user", "content": text, "ts": _stamp(at), "meta": {HUMAN_TURN_META_KEY: True}}


def _sent(text: str, at: float) -> dict[str, Any]:
    """A turn no person started: another session's send, a wake."""
    return {"role": "user", "content": text, "ts": _stamp(at)}


def _reply(text: str, transcript_at: float, mid: str) -> dict[str, Any]:
    """The agent's reply as Crew writes it: stamped a moment after the transcript did."""
    return {
        "role": "assistant",
        "content": text,
        "ts": _stamp(transcript_at + CREW_LATER),
        "meta": {"mid": mid},
    }


def _chat(store_key: str, *rows: dict[str, Any]) -> _ChatSlot:
    """A chat whose session runs under *store_key*, the key the store files it under."""
    slot = _ChatSlot(store_key.split(":", 1)[-1])
    slot.linked_session_key = store_key
    slot.messages.extend(rows)
    return slot


def _chat_3() -> _ChatSlot:
    return _chat(
        "fixture:chat-3",
        _sent("From the dispatching chat: plan three.", AT_12_00 - 100),
        _reply("[Q1a] Question three? I would wait.", AT_12_00, "fixture-reply-3"),
        _sent("A wake: the numbering starts again.", AT_12_30 - 100),
        _reply("[Q1a] Question four? I would go.", AT_12_30, "fixture-reply-4"),
    )


def test_the_gateways_reader_and_the_stores_recipe_read_the_same_chats(door: Path):
    state, recipe = _recipe().read(str(door))
    assert state == "read"
    chats = waiting_asks_store.current().chats
    assert set(chats) == set(recipe) == SHOWN
    for key, chat in chats.items():
        held = recipe[key]
        assert (chat.through_at, chat.seen_at, chat.quiet_at) == (
            held["through_at"],
            held["seen_at"],
            held["quiet_at"],
        )
        assert [(row.label, row.asked_at) for row in chat.waiting] == [
            (row["label"], row["asked_at"]) for row in held["waiting"]
        ]


def test_a_terminal_session_a_closed_chat_and_an_unknown_agent_are_not_read(door: Path):
    chats = waiting_asks_store.current().chats
    # The terminal session's waiting row is in the questions view; only the join leaves it out.
    for key in ("fixture-session-5", "fixture:chat-6", "fixture:chat-7"):
        assert key not in chats
    # So such a chat reads by the newest-reply rule: its reply's own label counts.
    slot = _chat(
        "fixture:chat-6",
        _person("Question seven, please.", AT_14_30 - 100),
        _reply("[Q1a] Question seven? I would say no.", AT_14_30, "fixture-reply-7"),
    )
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"]) == (1, ["label:Q1a"])


def test_an_answered_question_named_again_does_not_light_the_chat(door: Path):
    slot = _chat(
        "fixture:chat-1",
        _person("Plan one, please.", AT_10_00 - 100),
        _reply("[R1] Plan one.\n[Q1a] Question one? I would say yes.", AT_10_00, "fixture-reply-1"),
        _person("Yes.", AT_10_30 - 100),
        _reply("[Q1a] Question one is settled: yes.", AT_10_30, "fixture-reply-1b"),
    )
    assert slot.to_dict()["needs_you"] is None


def test_a_question_set_aside_with_not_now_stays_quiet(door: Path):
    slot = _chat(
        "fixture:chat-2",
        _person("Question two, please.", AT_11_00 - 100),
        _reply("[Q1a] Question two? I would say no.", AT_11_00, "fixture-message-2"),
    )
    row = slot.to_dict()
    assert row["needs_you"] is None
    assert row["reply_ask"]["set_aside"] is True


def test_a_plain_chat_counts_only_the_question_that_asks_the_person(door: Path):
    # Its first Q1a asks the dispatching session (asks_owner 1); the second asks the person.
    value = _chat_3().to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"], value["oldest_ts"]) == (1, ["label:Q1a"], AT_12_30)


def test_a_conductors_chat_counts_both_questions_of_one_label(door: Path):
    slot = _chat_3()
    slot.agent = "lead-conductor"
    slot.crew_mode_agent = "lead-conductor"
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"], value["oldest_ts"]) == (
        2,
        ["label:Q1a", "label:Q1a#2"],
        AT_12_00,
    )


def test_a_chat_the_store_has_not_filled_reads_by_the_newest_reply(door: Path):
    assert "fixture:chat-4" not in waiting_asks_store.current().chats
    slot = _chat(
        "fixture:chat-4",
        _person("Question five, please.", AT_13_00 - 100),
        _reply("[Q1a] Question five? I would say yes.", AT_13_00, "fixture-reply-5"),
    )
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"]) == (1, ["label:Q1a"])


def test_a_question_set_aside_or_withdrawn_in_the_finder_does_not_light_again(door: Path):
    chat = waiting_asks_store.current().chats["fixture:chat-8"]
    # Set aside and withdrawn: closed; the record past its 30 days is in no view.
    assert chat.waiting == () and chat.closed_labels == {"Q1a", "Q2a"}
    slot = _chat(
        "fixture:chat-8",
        _person("Questions nine and ten, please.", AT_15_30 - 100),
        _reply(
            "[Q1a] Question nine? I would go.\n[Q2a] Question ten? I would say yes.",
            AT_15_30,
            "fixture-reply-9",
        ),
        _person("Not those now.", AT_15_30 + 300),
        _reply(
            "[Q1a] stays set aside, and [Q2a] is withdrawn.", AT_15_30 + 600, "fixture-reply-9b"
        ),
    )
    assert slot.to_dict()["needs_you"] is None


def test_an_r_label_and_a_q_line_that_asks_nothing_count_as_waiting_questions(door: Path):
    chat = waiting_asks_store.current().chats["fixture:chat-9"]
    # Q2a was asked again in other words: the view keeps its first words.
    assert {row.label: row.line for row in chat.waiting} == {
        "Q1a": "[Q1a] Plan nine is ready.",
        "Q2a": "[Q2a] Question eleven? I would say yes.",
        "R1": "[R1] Plan nine.",
    }
    slot = _chat(
        "fixture:chat-9",
        _person("Plan nine, please.", AT_16_00 - 100),
        _reply(
            "[R1] Plan nine.\n[Q1a] Plan nine is ready.\n[Q2a] Question eleven? I would say yes.",
            AT_16_00,
            "fixture-reply-11",
        ),
        _person("Ask Q2a again.", AT_16_30 - 100),
        _reply("[Q2a] Question eleven, said again? I would say yes.", AT_16_30, "fixture-reply-12"),
    )
    value = slot.to_dict()["needs_you"]
    assert (value["count"], value["ask_ids"], value["first_words"]) == (
        3,
        ["label:Q1a", "label:Q2a", "label:R1"],
        "Q1a Plan nine is ready.",
    )
