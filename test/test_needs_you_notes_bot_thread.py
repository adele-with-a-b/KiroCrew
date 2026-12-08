"""A needs-you note for a Bot's thread: where its link goes, and that it is raised.

The chat page never draws a Bot's thread (``mode == "member"``); the Members
page does. So the note's link for such a thread is the Members route its
sessions-list row opens, carrying the ask's message deep link, and every other
chat's link is the chat page's, unchanged. And a question a Bot asks in a turn
nobody typed still waits and raises its note when an app's question store holds
it for that thread's own session key.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from test_needs_you_notes import Bell, _is_raise, _person, _reply, _wake
from waiting_asks_helpers import Store

from kiro_crew.dashboard import needs_you_notes, slot_projection
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.clock import ManualClock

#: 2027-01-15T08:00:00Z, the frozen "now" of the sibling note tests.
NOW = 1_800_000_000.0
THREAD = "member-juniper"


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(NOW)
    clock.install(_floor_monkeypatch, slot_projection)
    return clock


@pytest.fixture
def bell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bell:
    return Bell(monkeypatch, tmp_path)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    made = Store(tmp_path)
    yield made
    made.close()


def _thread(*rows: dict, agent: str = "Juniper Bot") -> _ChatSlot:
    slot = _ChatSlot(THREAD, title="Juniper", agent=agent, mode="member")
    slot.messages.extend(rows)
    return slot


ASK = {"ask_ids": ["label:Q1a"], "row_id": "m-ask", "oldest_ts": NOW - 240}


def test_a_bot_threads_link_is_the_members_route_with_the_asks_message():
    row = {"key": THREAD, "mode": "member", "agent": "Juniper Bot", "needs_you": ASK}
    assert needs_you_notes._link(row) == (
        "/members?member=Juniper%20Bot&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask"
    )
    # An ask on no row opens the thread; a row naming no Bot, the Members page.
    assert needs_you_notes._link({**row, "needs_you": {"ask_ids": ["card:c1"]}}) == (
        "/members?member=Juniper%20Bot"
    )
    assert needs_you_notes._link({**row, "agent": ""}) == "/members"


@pytest.mark.parametrize("mode", ["", "orchestrator", "dm"])
def test_every_other_chats_link_is_the_chat_page_link_as_before(mode: str):
    row = {"key": "chat-1", "mode": mode, "agent": "Juniper Bot", "needs_you": ASK}
    assert needs_you_notes._link(row) == (
        "/chat?sid=chat-1&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask"
    )
    assert needs_you_notes._link({**row, "needs_you": None}) == "/chat?sid=chat-1"


@pytest.mark.asyncio
async def test_a_bot_threads_raised_note_carries_the_members_link(bell: Bell):
    await bell.warm()
    slot = _thread(
        _person("Plan the release.", NOW - 300),
        _reply("Ready.\n[Q1a] Ship tonight?", NOW - 240, "m-ask"),
    )
    await bell.show(slot)
    (payload,) = bell.published
    assert _is_raise(payload)
    assert bell.note()["url"] == (
        "/members?member=Juniper%20Bot&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask"
    )


@pytest.mark.asyncio
async def test_a_question_asked_in_a_turn_nobody_typed_waits_through_the_store(
    bell: Bell, store: Store
):
    """Another session's send woke the Bot; its reply asks; the app's store holds it."""
    await bell.warm()
    slot = _thread(
        _person("Plan the release.", NOW - 500),
        _reply("On it.", NOW - 480, "m-first"),
        _wake(NOW - 300),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 240, "m-ask"),
    )
    key = f"dashboard:{THREAD}"
    store.chat(key, NOW - 240)
    store.ask(key, "Q7a", NOW - 240, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q7a"]
    (payload,) = bell.published
    assert _is_raise(payload)
    assert len(bell.pushed) == 1
