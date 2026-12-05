"""One bell note per chat that starts to wait on the owner.

Every test drives the real slots broadcast (``DashboardState._do_slots_broadcast``)
over rows built by the real projection (``_ChatSlot.to_dict``) and reads what
came out: the payloads handed to the notification bus (``Bell.published``), the
notes Web Push was handed (``Bell.pushed``) and the stored bell. The three
settings are read through the config snapshot the tests stand in for. Store
tests write a real SQLite store under ``tmp_path``; time is the frozen clock,
and every delivery is awaited to its end (``_drain``), never slept for.
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.streams import StreamReader
from aiohttp.test_utils import make_mocked_request
from waiting_asks_helpers import Store

from kiro_crew.dashboard import needs_you_notes, slot_projection, waiting_asks_store
from kiro_crew.dashboard.handlers.messaging import (
    api_notification_agent_dismiss,
    api_notification_agent_push,
)
from kiro_crew.dashboard.handlers.notifications_push import api_push_notification
from kiro_crew.dashboard.notification_coordinator import unread_count
from kiro_crew.dashboard.slot_persistence import metadata_codec as mc
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.history_schema import HUMAN_TURN_META_KEY, SLOT_OWNED_META_KEYS
from kiro_crew.notifications.bridge import BridgeDispatcher
from kiro_crew.notifications.bus import SYSTEM_CHANNELS, NotificationPayload
from kiro_crew.notifications.settings import PROTECTED_CHANNELS
from kiro_crew.testing.clock import ManualClock

#: The frozen "now" every test reads: 2027-01-15T08:00:00Z.
NOW = 1_800_000_000.0
#: The session key of ``_ChatSlot("chat-1")``, as the store must spell it.
KEY = "dashboard:chat-1"

SOURCE = "needs-you"
CHANNEL = "system.needs_you"
NOTE_KEY = "needs-you:chat-1"
TOLD_KEY = "needs_you_told"
ANSWERED = "Answered · note settled on its own"
NO_LONGER = "No longer waiting · note settled on its own"


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(NOW)
    clock.install(_floor_monkeypatch, slot_projection)
    return clock


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    made = Store(tmp_path)
    yield made
    made.close()


def _person(text: str, at: float) -> dict:
    return {"role": "user", "content": text, "ts": _stamp(at), "meta": {HUMAN_TURN_META_KEY: True}}


def _reply(text: str, at: float, mid: str = "m-reply") -> dict:
    return {"role": "assistant", "content": text, "ts": _stamp(at), "meta": {"mid": mid}}


def _wake(at: float) -> dict:
    """An input row the gateway wrote itself: it starts a turn nobody typed."""
    return {"role": "inject", "content": "Carry on.", "ts": _stamp(at)}


def _slot(*rows: dict, key: str = "chat-1", title: str = "Release plan") -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.title = title
    slot.messages.extend(rows)
    return slot


def _asking(label: str = "Q1a", key: str = "chat-1") -> _ChatSlot:
    """A chat whose newest reply asks the person one labelled question."""
    return _slot(
        _person("Plan the release.", NOW - 300),
        _reply(f"Ready.\n[{label}] Ship tonight?", NOW - 240, "m-ask"),
        key=key,
    )


def _moved_on() -> _ChatSlot:
    """A chat whose newest reply asks nothing: its questions wait in the store."""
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


def _card(slot: _ChatSlot, card_id: str = "card-1", at: float = NOW - 100) -> None:
    slot._question_pending = {card_id: {"ts": at, "questions": [{"question": "Which region?"}]}}


async def _drain() -> None:
    """Run every task started so far to its end: the keyed write, a dismissal, a save."""
    me = asyncio.current_task()
    while waiting := [task for task in asyncio.all_tasks() if task is not me and not task.done()]:
        await asyncio.gather(*waiting, return_exceptions=True)


def _make_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    state.is_yolo_active = lambda: False
    return state


class Bell:
    """One gateway under test: its state, its three settings, and what came out."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.monkeypatch = monkeypatch
        self.tmp_path = tmp_path
        #: ``None`` stands for a gateway with no config snapshot in memory yet.
        self.settings: dict[str, bool] | None = {"note": True, "banner": True, "push": True}
        monkeypatch.setattr("kiro_crew.config.live.snapshot", self._snapshot)
        self.saved: list[str] = []

        async def save(state: Any, slot: Any, *args: Any, **kwargs: Any) -> bool:
            self.saved.append(slot.key)
            return True

        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", save)
        self.start()

    def _snapshot(self) -> Any:
        if self.settings is None:
            return None
        return SimpleNamespace(
            dashboard=SimpleNamespace(
                needs_you_note=self.settings["note"],
                needs_you_banner=self.settings["banner"],
                needs_you_push=self.settings["push"],
            )
        )

    def start(self) -> None:
        """Start the gateway: again, it reads the bell an earlier start left on disk."""
        self.state = _make_state(self.monkeypatch, self.tmp_path)
        self.published: list[NotificationPayload] = []
        self.pushed: list[dict] = []
        self.monkeypatch.setattr(self.state, "_fan_out_web_push", self.pushed.append)
        push = self.state.notification_bus.push

        def recording_push(payload: NotificationPayload) -> dict:
            if payload.channel == CHANNEL:
                self.published.append(copy.deepcopy(payload))
            return push(payload)

        self.monkeypatch.setattr(self.state.notification_bus, "push", recording_push)

    async def show(
        self, *slots: _ChatSlot, edit: Callable[[list[dict]], None] | None = None
    ) -> list[dict]:
        """One slots broadcast over *slots*; returns the rows it carried."""
        self.state._slots.clear()
        for slot in slots:
            self.state._slots[slot.key] = slot
        rows = [slot.to_dict() for slot in slots]
        if edit is not None:
            edit(rows)
        self.monkeypatch.setattr(
            self.state, "serialize_slot_views", lambda **kwargs: (rows, rows, None)
        )
        self.state._do_slots_broadcast()
        await _drain()
        return rows

    async def warm(self) -> None:
        """The first pass after a start is the quiet one: run it over no chat."""
        await self.show()

    def notes(self) -> list[dict]:
        return [note for note in self.state._notification_log if note.get("source") == SOURCE]

    def note(self) -> dict:
        (note,) = self.notes()
        return note

    def told(self, slot: _ChatSlot) -> dict:
        return getattr(slot, "_needs_you_told", None) or {}


@pytest.fixture
def bell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bell:
    return Bell(monkeypatch, tmp_path)


def _is_quiet(payload: NotificationPayload) -> bool:
    return (
        payload.no_banner is True
        and payload.no_push is True
        and payload.meta.get("needs_you_quiet") is True
    )


def _stays_quiet(note: dict) -> bool:
    """A stored note the open page neither sounds, banners nor toasts: it reads ``quiet``."""
    return note.get("quiet") is True and note["no_banner"] is True and note["no_push"] is True


def _alerts(note: dict) -> bool:
    """A stored note the open page sounds, banners and toasts."""
    return not {"quiet", "silenced", "no_banner"} & set(note) and note["priority"] != "passive"


def _is_raise(payload: NotificationPayload) -> bool:
    return (
        payload.priority is None
        and not payload.no_banner
        and not payload.no_push
        and "needs_you_quiet" not in payload.meta
    )


# ── the channel ──


def test_the_channel_is_a_default_priority_system_channel_the_owner_may_mute():
    assert SYSTEM_CHANNELS.get(CHANNEL) == "default"
    assert CHANNEL not in PROTECTED_CHANNELS


# ── rule C: raise, update in place, settle ──


@pytest.mark.asyncio
async def test_a_new_waiting_ask_raises_one_note_with_a_banner_and_a_push(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    (payload,) = bell.published
    assert _is_raise(payload)
    assert (payload.source, payload.channel, payload.key) == (SOURCE, CHANNEL, NOTE_KEY)
    assert payload.publisher_session is None and payload.member is None
    note = bell.note()
    assert note["title"] == "Release plan needs you"
    assert note["body"] == "Q1a Ship tonight?"
    assert note["url"] == "/chat?sid=chat-1&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask"
    assert (note["slot"], note["group_key"], note["priority"]) == ("chat-1", "chat-1", "default")
    assert not {"no_banner", "no_push", "quiet", "needs_you_quiet"} & set(note)
    assert unread_count(bell.state._notification_log) == 1
    assert [pushed["key"] for pushed in bell.pushed] == [NOTE_KEY]
    assert bell.told(slot)["ids"] == {"label:Q1a": NOW - 300}
    assert bell.told(slot)["note"] is True


@pytest.mark.asyncio
async def test_a_pass_that_changes_nothing_publishes_and_saves_nothing(bell: Bell):
    await bell.warm()
    slot = _asking()
    marked = slot._dirty_gen
    await bell.show(slot)
    assert len(bell.published) == 1 and slot._dirty_gen == marked + 1
    for _ in range(3):
        await bell.show(slot)
    assert len(bell.published) == 1
    assert slot._dirty_gen == marked + 1


@pytest.mark.asyncio
async def test_the_told_record_reaches_disk_through_the_periodic_flush_unforced(
    bell: Bell, monkeypatch: pytest.MonkeyPatch
):
    """A forced full save can erase a close it races; the flush skips a closing slot."""
    written: list[tuple[dict, bool]] = []

    def write(state: Any, slot: Any, **kwargs: Any) -> None:
        written.append((copy.deepcopy(bell.told(slot)), kwargs.get("force", False)))

    monkeypatch.setattr("kiro_crew.dashboard.chat._save_slot_to_history", write)
    monkeypatch.setattr(bell.state, "conversation_log", object())
    await bell.warm()
    slot = _asking()
    slot._dirty = False  # its rows are on disk already
    await bell.show(slot)
    bell.state.flush_slot_now(slot)
    told = {"ids": {"label:Q1a": NOW - 300}, "note": True, "person": NOW - 300}
    assert written == [(told, False)]
    assert bell.saved == []


@pytest.mark.asyncio
async def test_a_turn_nobody_typed_that_asks_the_same_again_does_not_shout(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    # A wake starts a turn: the reply's ask leaves the row while it runs.
    slot.messages.append(_wake(NOW - 200))
    slot.task = asyncio.get_running_loop().create_future()
    rows = await bell.show(slot)
    assert rows[0]["needs_you"] is None
    assert len(bell.published) == 1  # the note is held as it is
    assert bell.note()["body"] == "Q1a Ship tonight?"
    slot.task = None
    slot.messages.append(_reply("Still open.\n[Q1a] Ship tonight or wait?", NOW - 100, "m-again"))
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q1a"]
    assert len(bell.pushed) == 1
    assert len(bell.published) == 2 and _is_quiet(bell.published[1])
    note = bell.note()
    assert note["body"] == "Q1a Ship tonight or wait?"
    assert note["no_banner"] is True and note["no_push"] is True and note["quiet"] is True


@pytest.mark.asyncio
async def test_a_second_different_ask_raises_again_on_the_one_note(bell: Bell, store: Store):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    assert len(bell.pushed) == 1
    store.ask(KEY, "Q8a", NOW - 150, crew_mid="m-last")
    assert store.read()
    await bell.show(slot)
    assert len(bell.published) == 2 and _is_raise(bell.published[1])
    assert len(bell.pushed) == 2
    note = bell.note()
    assert note["body"] == "Q7a Ship tonight? I would. · and 1 more"
    assert set(bell.told(slot)["ids"]) == {"label:Q7a", "label:Q8a"}


@pytest.mark.asyncio
async def test_the_owners_answer_settles_the_note_as_answered(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    slot.messages.append(_person("Ship it.", NOW - 60))
    slot.task = asyncio.get_running_loop().create_future()
    await bell.show(slot)
    settled = bell.published[-1]
    assert (settled.priority, settled.body) == ("passive", ANSWERED)
    assert _is_quiet(settled) and settled.meta["needs_you_settled"] is True
    note = bell.note()
    assert (note["title"], note["body"]) == ("Release plan needs you", ANSWERED)
    assert note["priority"] == "passive" and note["quiet"] is True
    assert unread_count(bell.state._notification_log) == 0
    assert len(bell.pushed) == 1
    assert bell.told(slot)["note"] is False
    # Settled once: later passes leave the dimmed row alone.
    slot.task = None
    slot.messages.append(_reply("Shipped.", NOW - 30, "m-done"))
    await bell.show(slot)
    assert bell.published[-1] is settled


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["withdrawn", "expired"])
async def test_a_withdrawal_and_an_expiry_settle_as_no_longer_waiting(
    bell: Bell, store: Store, how: str
):
    await bell.warm()
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, expires_at=NOW + 60, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    assert len(bell.pushed) == 1
    if how == "withdrawn":
        store.set_status(KEY, "Q7a", "withdrawn")
    else:
        store.run("UPDATE questions SET expires_at = ? WHERE label = ?", NOW - 1, "Q7a")
    assert store.read()
    await bell.show(slot)
    assert (bell.published[-1].priority, bell.published[-1].body) == ("passive", NO_LONGER)
    assert bell.note()["body"] == NO_LONGER
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_question_card_raises_and_settles_the_moment_it_is_closed(bell: Bell):
    await bell.warm()
    slot = _slot(_person("Deploy it.", NOW - 200))
    slot.task = asyncio.get_running_loop().create_future()
    _card(slot)
    await bell.show(slot)  # a running turn is no gate
    assert len(bell.pushed) == 1 and bell.note()["body"] == "Which region?"
    slot._question_pending = {}
    await bell.show(slot)  # the turn still runs: a card is never out of sight
    assert bell.note()["body"] == NO_LONGER
    assert slot._needs_you_told is None  # the card's id left the record with the card
    # A card that opens under the id of the closed one is a new ask.
    _card(slot, at=NOW - 10)
    await bell.show(slot)
    assert len(bell.pushed) == 2


# ── rule D: told once per wait, and again for a new ask under a used id ──


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["the app", "Crew"])
async def test_an_ask_set_aside_and_brought_back_does_not_shout(bell: Bell, store: Store, by: str):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    if by == "the app":
        store.chat(KEY, NOW - 200, quiet_at=NOW - 300)
        assert store.read()
    else:
        slot._needs_you_set_aside = "m-ask"
    rows = await bell.show(slot)
    assert rows[0]["needs_you"] is None
    assert bell.note()["body"] == NO_LONGER
    if by == "the app":
        store.chat(KEY, NOW - 200)
        assert store.read()
    else:
        slot._needs_you_set_aside = ""
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q7a"]
    assert _is_quiet(bell.published[-1])
    assert bell.note()["body"] == "Q7a Ship tonight? I would."
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_store_that_becomes_unreadable_and_comes_back_does_not_shout(
    bell: Bell, store: Store
):
    await bell.warm()
    slot = _slot(_person("Plan it.", NOW - 120), _reply("[Q7a] Ship tonight?", NOW - 60, "m-ask"))
    store.chat(KEY, NOW - 60)
    store.ask(KEY, "Q7a", NOW - 60, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    assert len(bell.published) == 1 and len(bell.pushed) == 1
    store.declared = []  # the app stopped
    store.reader.forget_declaration()
    store.read()
    assert KEY not in waiting_asks_store.current().chats
    await bell.show(slot)
    store.declared = [store.declaration()]
    store.reader.forget_declaration()
    assert store.read()
    await bell.show(slot)
    assert len(bell.pushed) == 1
    assert all(_is_quiet(payload) for payload in bell.published[1:])
    assert len(bell.notes()) == 1


@pytest.mark.asyncio
async def test_the_store_one_reply_behind_adds_no_second_note(bell: Bell, store: Store):
    await bell.warm()
    slot = _slot(
        _person("Plan it.", NOW - 500),
        _reply("[Q7a] Ship tonight?", NOW - 400, "m-ask"),
        _person("Go on.", NOW - 30),
        _reply("[Q7b] Tag it too?", NOW - 20, "m-new"),
    )
    store.chat(KEY, NOW - 400)  # it has not read the newest reply
    store.ask(KEY, "Q7a", NOW - 400, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    assert len(bell.pushed) == 1
    store.chat(KEY, NOW - 20)
    store.ask(KEY, "Q7b", NOW - 20, crew_mid="m-new")
    assert store.read()
    await bell.show(slot)
    assert len(bell.pushed) == 1
    assert len(bell.notes()) == 1


@pytest.mark.asyncio
async def test_a_renumbered_second_record_of_a_label_does_not_shout(bell: Bell, store: Store):
    await bell.warm()
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q1a", NOW - 450, epoch=1, crew_mid="m-ask")
    store.ask(KEY, "Q1a", NOW - 350, epoch=2, crew_mid="m-ask")
    assert store.read()
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q1a", "label:Q1a#2"]
    assert len(bell.pushed) == 1
    assert set(bell.told(slot)["ids"]) == {"label:Q1a"}
    store.run("UPDATE questions SET status = 'answered' WHERE epoch = 1")
    assert store.read()
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q1a"]  # the second, renumbered
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_restart_does_not_shout_and_the_bell_row_comes_back_quiet(bell: Bell):
    assert TOLD_KEY in SLOT_OWNED_META_KEYS
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    assert len(bell.pushed) == 1
    line = json.loads(json.dumps(mc.encode(slot, folds=mc.SaveFolds(memory_mode="persistent"))))
    assert line[TOLD_KEY] == {"ids": {"label:Q1a": NOW - 300}, "note": True, "person": NOW - 300}

    bell.start()  # the gateway restarts and reads its bell back from disk
    assert [note["key"] for note in bell.notes()] == [NOTE_KEY]
    restored = _asking()
    field = mc._BY_KEY[TOLD_KEY]
    assert field.read is not None
    field.read(mc._Read(state=None, slot=restored, meta=line, purpose=None, applied=None))
    await bell.show(restored)
    (again,) = bell.published
    assert _is_quiet(again) and again.priority is None
    assert bell.pushed == []
    assert len(bell.notes()) == 1 and bell.note()["body"] == "Q1a Ship tonight?"
    # An ask the restart found told stays told once the first pass is over.
    restored.messages.append(_wake(NOW - 50))
    restored.messages.append(_reply("[Q1a] Ship tonight?", NOW - 40, "m-again"))
    await bell.show(restored)
    assert bell.pushed == []


def test_a_malformed_told_record_on_the_line_is_read_as_none_and_a_long_one_is_cut():
    field = mc._BY_KEY[TOLD_KEY]
    assert field.read is not None
    for bad in (7, "x", ["label:Q1a"], {"ids": {"label:Q1a": "soon"}}, {"ids": {"": 1.0}}):
        slot = _asking()
        field.read(
            mc._Read(state=None, slot=slot, meta={TOLD_KEY: bad}, purpose=None, applied=None)
        )
        assert slot._needs_you_told is None
    slot = _asking()
    many = {"ids": {f"label:Q{n}a": float(n) for n in range(200)}, "note": True}
    field.read(mc._Read(state=None, slot=slot, meta={TOLD_KEY: many}, purpose=None, applied=None))
    kept = slot._needs_you_told["ids"]
    assert len(kept) == 64 and list(kept)[-1] == "label:Q199a"
    # Nothing told writes no key, and the merge clears it.
    empty = _asking()
    folds = mc.SaveFolds(memory_mode="persistent")
    assert TOLD_KEY not in mc.encode(empty, folds=folds)
    assert mc.encode(empty, merge=True, folds=folds)[TOLD_KEY] is None


@pytest.mark.asyncio
async def test_the_persons_message_then_a_new_ask_under_the_same_label_shouts(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    slot.messages.append(_person("Not tonight.", NOW - 200))
    slot.task = asyncio.get_running_loop().create_future()
    await bell.show(slot)
    assert bell.note()["body"] == ANSWERED
    slot.task = None
    slot.messages.append(_reply("Then:\n[Q1a] Ship on Friday?", NOW - 150, "m-new"))
    await bell.show(slot)
    assert _is_raise(bell.published[-1])
    assert len(bell.pushed) == 2
    assert bell.note()["body"] == "Q1a Ship on Friday?"
    assert bell.told(slot)["ids"] == {"label:Q1a": NOW - 200}


@pytest.mark.asyncio
async def test_a_second_options_ask_shouts_and_the_same_one_asked_again_does_not(bell: Bell):
    await bell.warm()
    slot = _slot(
        _person("Refresh the docs.", NOW - 300),
        _reply("Done.\n\nDrop the old page?\n[OPTIONS: Drop it | Keep it]", NOW - 280, "m-a"),
    )
    await bell.show(slot)
    assert len(bell.pushed) == 1 and bell.note()["body"] == "Drop the old page?"
    slot.messages += [
        _wake(NOW - 260),
        _reply("Drop it?\n[OPTIONS: Drop | Keep]", NOW - 250, "m-b"),
    ]
    await bell.show(slot)
    assert len(bell.pushed) == 1
    slot.messages += [
        _person("Keep it.", NOW - 200),
        _reply("Kept.\n\nPublish now?\n[OPTIONS: Publish | Wait]", NOW - 180, "m-c"),
    ]
    await bell.show(slot)
    assert len(bell.pushed) == 2 and bell.note()["body"] == "Publish now?"


@pytest.mark.asyncio
async def test_a_question_that_was_waiting_when_the_person_wrote_does_not_shout_again(
    bell: Bell, store: Store
):
    """Set aside, the person writes about something else, brought back: the same wait."""
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    slot._needs_you_set_aside = "m-ask"
    await bell.show(slot)
    slot.messages += [_person("And bump the version.", NOW - 100), _reply("Bumped.", NOW - 90)]
    store.chat(KEY, NOW - 90)
    assert store.read()
    slot._needs_you_set_aside = ""
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q7a"]
    assert rows[0]["needs_you_person"] == {
        "person_ts": NOW - 100,
        "standing_ids": ["label:Q7a"],
        "store_replies": {"label:Q7a": NOW - 400},
    }
    assert len(bell.pushed) == 1


# ── approvals ──


@pytest.mark.asyncio
async def test_an_approval_only_chat_gets_a_passive_note_and_no_shout(bell: Bell):
    await bell.warm()
    slot = _slot(_person("Run the shard.", NOW - 200))
    loop = asyncio.get_running_loop()
    slot.register_approval("r1", loop.create_future(), _permission(slot, "r1", NOW - 120))
    await bell.show(slot)
    (payload,) = bell.published
    assert payload.priority == "passive" and _is_quiet(payload)
    assert bell.note()["priority"] == "passive"
    assert bell.pushed == []
    assert unread_count(bell.state._notification_log) == 0
    assert bell.told(slot)["ids"] == {}  # an approval id is never kept


@pytest.mark.asyncio
async def test_an_approval_joining_a_waiting_chat_updates_the_note_in_place(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    slot.register_approval(
        "r1", asyncio.get_running_loop().create_future(), _permission(slot, "r1", NOW - 120)
    )
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["kinds"] == ["approval", "labelled"]
    assert len(bell.published) == 2 and _is_quiet(bell.published[1])
    assert bell.published[1].priority is None
    assert bell.note()["body"] == "Q1a Ship tonight? · and 1 more"
    assert len(bell.pushed) == 1


# ── rule F: the quiet cases ──


@pytest.mark.asyncio
async def test_a_chat_the_owner_muted_gets_a_passive_note(bell: Bell):
    await bell.warm()
    slot = _asking()
    slot.muted = True
    await bell.show(slot)
    (payload,) = bell.published
    assert payload.priority == "passive" and _is_quiet(payload)
    assert bell.pushed == []
    assert bell.told(slot)["ids"] == {"label:Q1a": NOW - 300}
    # Unmuted while it still waits: the same wait, so no shout.
    slot.muted = False
    await bell.show(slot)
    assert _is_quiet(bell.published[-1]) and bell.published[-1].priority is None
    assert bell.pushed == []


@pytest.mark.asyncio
async def test_a_crew_mode_workers_chat_and_another_computers_chat_get_no_note(bell: Bell):
    await bell.warm()
    worker = _asking(key="worker-1")
    _card(worker)
    away = _asking(key="away-1")

    def edit(rows: list[dict]) -> None:
        rows[0]["crew_root"] = "root-1"
        rows[1]["executor"] = "remote"
        # A row of a chat this gateway does not hold.
        rows.append({**rows[1], "key": "peer-9", "executor": "local"})

    await bell.show(worker, away, edit=edit)
    assert bell.published == [] and bell.notes() == []
    # A chat that becomes a worker's while its note is up loses the note.
    mine = _asking()
    await bell.show(mine)
    assert len(bell.notes()) == 1
    await bell.show(mine, edit=lambda rows: rows[0].update(crew_root="root-1"))
    assert bell.notes() == []


@pytest.mark.asyncio
async def test_a_closed_chat_and_a_reused_key_lose_the_note(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    assert len(bell.notes()) == 1
    del bell.state._slots["chat-1"]
    bell.state.push_slot_removed("chat-1")  # a pass that builds no rows
    await _drain()
    assert bell.notes() == []

    first = _asking()
    await bell.show(first)
    assert len(bell.notes()) == 1 and len(bell.pushed) == 2
    # The key goes to a new chat with nothing waiting: the old chat's note goes.
    second = _slot(_person("Hello.", NOW - 20), _reply("Hello.", NOW - 10))
    await bell.show(second)
    assert bell.notes() == []
    # A new chat under that key that waits is told of its own ask.
    third = _asking()
    await bell.show(third)
    assert len(bell.notes()) == 1 and len(bell.pushed) == 3


@pytest.mark.asyncio
async def test_the_first_pass_after_a_start_is_quiet_and_records_the_asks_as_told(bell: Bell):
    slot = _asking()
    await bell.show(slot)
    (payload,) = bell.published
    assert _is_quiet(payload) and payload.priority is None
    assert bell.pushed == []
    assert bell.note()["body"] == "Q1a Ship tonight?"
    assert bell.told(slot)["ids"] == {"label:Q1a": NOW - 300}
    await bell.show(slot)
    assert len(bell.published) == 1
    # A new ask after the first pass shouts as usual.
    _card(slot)
    await bell.show(slot)
    assert _is_raise(bell.published[-1]) and len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_no_config_snapshot_yet_publishes_nothing_and_keeps_the_first_pass_quiet(bell: Bell):
    bell.settings = None
    slot = _asking()
    await bell.show(slot)
    assert bell.published == []
    bell.settings = {"note": True, "banner": True, "push": True}
    await bell.show(slot)
    assert _is_quiet(bell.published[0]) and bell.pushed == []


# ── rule E: the three switches ──


@pytest.mark.asyncio
async def test_the_note_switch_off_publishes_nothing_dismisses_and_comes_back_quiet(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    assert len(bell.notes()) == 1
    assert bell.settings is not None
    bell.settings["note"] = False
    await bell.show(slot)
    assert bell.notes() == []
    # No note is up while the switch is off; what was told stays told.
    assert bell.told(slot) == {"ids": {"label:Q1a": NOW - 300}, "note": False, "person": NOW - 300}
    assert slot.to_dict()["needs_you_person"] is not None  # it still waits
    other = _asking("Q2a", key="chat-2")
    await bell.show(slot, other)
    assert len(bell.published) == 1 and bell.notes() == []
    bell.settings["note"] = True
    await bell.show(slot, other)
    assert len(bell.notes()) == 2
    assert all(_is_quiet(payload) for payload in bell.published[1:])
    assert len(bell.pushed) == 1
    assert bell.told(other)["ids"] == {"label:Q2a": NOW - 300}


@pytest.mark.asyncio
@pytest.mark.parametrize("off", ["banner", "push"])
async def test_the_banner_and_push_switches_mark_the_raise(bell: Bell, off: str):
    await bell.warm()
    assert bell.settings is not None
    bell.settings[off] = False
    await bell.show(_asking())
    (payload,) = bell.published
    assert payload.priority is None and "needs_you_quiet" not in payload.meta
    assert (payload.no_banner, payload.no_push) == (off == "banner", off == "push")
    note = bell.note()
    assert note.get("no_banner", False) is (off == "banner")
    assert note.get("no_push", False) is (off == "push")
    assert unread_count(bell.state._notification_log) == 1
    assert len(bell.pushed) == (1 if off == "banner" else 0)


@pytest.mark.asyncio
async def test_the_owners_switches_win_over_a_channel_the_owner_raised(bell: Bell):
    await bell.warm()
    bell.state.notification_channel_settings.update(CHANNEL, priority="critical")
    assert bell.settings is not None
    bell.settings.update(banner=False, push=False)
    await bell.show(_asking())
    note = bell.note()
    assert note["priority"] == "critical"
    assert note["no_banner"] is True and note["no_push"] is True
    assert bell.pushed == []
    # With the switches on, the raised channel alerts as the owner set it.
    bell.settings.update(banner=True, push=True)
    await bell.show(_asking("Q2a", key="chat-2"))
    raised = [note for note in bell.notes() if note["key"] == "needs-you:chat-2"][0]
    assert raised["priority"] == "critical" and "no_banner" not in raised
    assert [pushed["key"] for pushed in bell.pushed] == ["needs-you:chat-2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("override", ["default", "critical"])
async def test_a_new_ask_still_alerts_on_a_channel_whose_priority_the_owner_set(
    bell: Bell, override: str
):
    """A channel override gives every note one priority: the raise must still be heard."""
    await bell.warm()
    bell.state.notification_channel_settings.update(CHANNEL, priority=override)
    slot = _asking()
    await bell.show(slot)
    _card(slot)
    await bell.show(slot)
    note = bell.note()
    assert note["priority"] == override and "quiet" not in note
    assert note["body"] == "Q1a Ship tonight? · and 1 more"
    assert len(bell.pushed) == 2


@pytest.mark.asyncio
async def test_two_passes_in_a_row_reach_the_bell_in_their_order(bell: Bell):
    await bell.warm()
    slot = _asking()
    bell.state._slots[slot.key] = slot
    rows = [slot.to_dict()]
    bell.monkeypatch.setattr(
        bell.state, "serialize_slot_views", lambda **kwargs: (rows, rows, None)
    )
    bell.state._do_slots_broadcast()  # a raise
    _card(slot)
    rows[:] = [slot.to_dict()]
    bell.state._do_slots_broadcast()  # a second raise, before the first was written
    slot._question_pending = {}
    rows[:] = [slot.to_dict()]
    bell.state._do_slots_broadcast()  # an update in place
    await _drain()
    assert [payload.body for payload in bell.published] == [
        "Q1a Ship tonight?",
        "Q1a Ship tonight? · and 1 more",
        "Q1a Ship tonight?",
    ]
    assert bell.note()["body"] == "Q1a Ship tonight?"
    assert len(bell.pushed) == 2


@pytest.mark.asyncio
async def test_a_muted_channel_silences_the_note(bell: Bell):
    await bell.warm()
    bell.state.notification_channel_settings.update(CHANNEL, muted=True)
    await bell.show(_asking())
    note = bell.note()
    assert note["silenced"] is True and note["priority"] == "passive"
    assert bell.pushed == []


# ── rule B: one source, and nobody else's mute or note reaches it ──


@pytest.mark.asyncio
@pytest.mark.parametrize("muted", ["the creator's chat", "the app's chat", "the agent's chat"])
async def test_another_sessions_mute_never_silences_the_note(bell: Bell, muted: str):
    await bell.warm()
    lead = _slot(key="lead-1", title="Lead")
    lead.muted = True
    lead.mutes_opened = True
    if muted == "the app's chat":
        lead._app = "oncall-radar"
    elif muted == "the agent's chat":
        lead.agent = "reviewer"
    slot = _asking()
    slot._created_by = "lead-1"
    await bell.show(lead, slot)
    (payload,) = bell.published
    assert _is_raise(payload) and payload.publisher_session is None
    note = bell.note()
    assert "silenced" not in note and note["priority"] == "default"
    assert len(bell.pushed) == 1


def _json_request(app: web.Application, path: str, body: dict) -> web.Request:
    raw = json.dumps(body).encode()
    reader = StreamReader(MagicMock(_reading_paused=False), 2**16)
    reader.feed_data(raw)
    reader.feed_eof()
    return make_mocked_request(
        "POST",
        path,
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=reader,
        app=app,
    )


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    return app


_FORGED = {
    "title": "Forged",
    "body": "forged",
    "key": NOTE_KEY,
    "source": SOURCE,
    "channel": CHANNEL,
    "priority": "passive",
}


@pytest.mark.asyncio
async def test_an_app_can_neither_publish_replace_nor_dismiss_the_note(bell: Bell):
    await bell.warm()
    await bell.show(_asking())
    before = dict(bell.note())
    app = _app(bell.state)
    # An app names channels of its own manifest only, and no source or key at all.
    request = _json_request(app, "/api/notifications/push", _FORGED)
    request["app"] = "oncall-radar"
    with patch(
        "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
        return_value={"ticket-update": "default"},
    ):
        refused = await api_push_notification(request)
        request = _json_request(
            app, "/api/notifications/push", {**_FORGED, "channel": "ticket-update"}
        )
        request["app"] = "oncall-radar"
        taken = await api_push_notification(request)
    await _drain()
    assert refused.status == 400 and taken.status == 200
    forged = [note for note in bell.state._notification_log if note["title"] == "Forged"]
    assert [(note["source"], note["channel"]) for note in forged] == [
        ("app:oncall-radar", "oncall-radar.ticket-update")
    ]
    assert "key" not in forged[0]
    assert bell.note() == before


@pytest.mark.asyncio
async def test_an_agent_can_neither_publish_replace_nor_dismiss_the_note(bell: Bell):
    await bell.warm()
    await bell.show(_asking())
    before = dict(bell.note())
    app = _app(bell.state)
    request = _json_request(app, "/api/notifications/agent", _FORGED)
    request["internal_auth"] = True
    assert (await api_notification_agent_push(request)).status == 200
    await _drain()
    forged = [note for note in bell.state._notification_log if note["title"] == "Forged"]
    assert [(note["source"], note["channel"]) for note in forged] == [("system", "system.agent")]
    assert bell.note() == before
    request = _json_request(app, "/api/notifications/agent/dismiss", {"key": NOTE_KEY})
    request["internal_auth"] = True
    response = await api_notification_agent_dismiss(request)
    await _drain()
    assert response.status == 200 and json.loads(response.body)["dismissed"] is True
    # It dismissed its own note of that key; the chat's note is where it was.
    assert bell.note() == before
    assert not [note for note in bell.state._notification_log if note["title"] == "Forged"]


def test_the_notification_tools_name_no_source_and_no_channel(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.mcp_tools import messaging as tools

    posted: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        tools.mcp_core, "require_strict_session_key", lambda message: ("dashboard:s", "")
    )
    monkeypatch.setattr(tools.mcp_core, "_deny_channel_agent_messaging", lambda *a: "")
    monkeypatch.setattr(tools.mcp_core, "_vet_messaging_governance", lambda *a, **k: "")
    monkeypatch.setattr(
        tools.mcp_core, "_post", lambda path, body: posted.append((path, body)) or {"ok": True}
    )
    tools.send_notification("send_notification", dict(_FORGED))
    tools.dismiss_notification("dismiss_notification", {"key": NOTE_KEY, "source": SOURCE})
    assert [path for path, _body in posted] == [
        "/api/notifications/agent",
        "/api/notifications/agent/dismiss",
    ]
    for _path, body in posted:
        assert not {"source", "channel"} & set(body)


# ── rule A: the rows are the one source ──


@pytest.mark.asyncio
async def test_the_pass_reads_the_rows_and_neither_the_store_nor_the_transcript(
    bell: Bell, monkeypatch: pytest.MonkeyPatch
):
    await bell.warm()
    slot = _slot(key="chat-1")  # an empty transcript: only the row says it waits

    def edit(rows: list[dict]) -> None:
        rows[0]["needs_you"] = {
            "count": 2,
            "oldest_ts": NOW - 60,
            "first_words": "Q4a Merge now?",
            "row_id": None,
            "kinds": ["labelled"],
            "ask_ids": ["label:Q4a", "label:Q4b"],
        }
        rows[0]["needs_you_person"] = {"person_ts": NOW - 90, "standing_ids": []}

        def no_store() -> Any:
            raise AssertionError("the pass read the store of waiting asks")

        monkeypatch.setattr(waiting_asks_store, "current", no_store)
        monkeypatch.setattr(
            _ChatSlot, "messages", property(lambda self: (_ for _ in ()).throw(AssertionError()))
        )

    await bell.show(slot, edit=edit)
    assert bell.note()["body"] == "Q4a Merge now? · and 1 more"
    assert len(bell.pushed) == 1
    assert bell.told(slot)["ids"] == {"label:Q4a": NOW - 90, "label:Q4b": NOW - 90}


# ── rule G: the notification bridge ──


@pytest.mark.asyncio
async def test_only_a_raise_reaches_a_chat_route_and_no_other_channel_changes(bell: Bell):
    settings = bell.state.notification_channel_settings
    settings.update(CHANNEL, deliver_to=["slack"], deliver_min_priority="all")
    settings.update("system.agent", deliver_to=["slack"], deliver_min_priority="all")
    bridge = BridgeDispatcher(lambda: settings)
    await bell.warm()
    assert bell.settings is not None
    bell.settings["push"] = False  # the phone push only: the chat route still posts
    slot = _asking()
    await bell.show(slot)
    assert bridge.routes(bell.note()) == ("slack",)
    assert bell.pushed == []
    # An update in place.
    slot.register_approval(
        "r1", asyncio.get_running_loop().create_future(), _permission(slot, "r1", NOW - 120)
    )
    await bell.show(slot)
    assert bell.note()["body"].endswith("· and 1 more")
    assert bridge.routes(bell.note()) == ()
    # A settled note.
    slot._approval_futures["r1"].set_result("approve")
    slot.messages.append(_person("Ship it.", NOW - 60))
    slot.task = asyncio.get_running_loop().create_future()
    await bell.show(slot)
    assert bell.note()["body"] == ANSWERED
    assert bridge.routes(bell.note()) == ()
    # A muted chat's passive note and an approval-only chat's.
    muted = _asking("Q2a", key="chat-2")
    muted.muted = True
    approving = _slot(_person("Run it.", NOW - 200), key="chat-3")
    approving.register_approval(
        "r3", asyncio.get_running_loop().create_future(), _permission(approving, "r3", NOW - 90)
    )
    await bell.show(slot, muted, approving)
    by_key = {note["key"]: note for note in bell.notes()}
    for key in ("needs-you:chat-2", "needs-you:chat-3"):
        assert by_key[key]["priority"] == "passive"
        assert bridge.routes(by_key[key]) == ()
    # Another channel's passive note routes as before, whatever fields it carries.
    bell.state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel="system.agent",
            title="An agent's note",
            body="",
            priority="passive",
            meta={"needs_you_quiet": True},
        )
    )
    await _drain()
    other = [note for note in bell.state._notification_log if note["channel"] == "system.agent"]
    assert bridge.routes(other[0]) == ("slack",)


# ── quiet on every surface: the field of the stored note the open page reads ──


@pytest.mark.asyncio
async def test_a_raise_stores_a_note_the_page_alerts_on(bell: Bell):
    await bell.warm()
    await bell.show(_asking())
    assert _alerts(bell.note())
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_start_with_a_chat_waiting_stores_a_note_the_page_does_not_alert_on(bell: Bell):
    await bell.show(_asking())
    note = bell.note()
    assert _stays_quiet(note) and note["priority"] == "default"
    assert bell.pushed == []
    # Its place in the bell is the same: one unread row.
    assert unread_count(bell.state._notification_log) == 1


@pytest.mark.asyncio
async def test_the_note_switch_off_and_on_alerts_for_no_waiting_chat(bell: Bell):
    await bell.warm()
    first, second = _asking(), _asking("Q2a", key="chat-2")
    await bell.show(first, second)
    assert all(_alerts(note) for note in bell.notes()) and len(bell.pushed) == 2
    assert bell.settings is not None
    bell.settings["note"] = False
    await bell.show(first, second)
    bell.settings["note"] = True
    await bell.show(first, second)
    assert len(bell.notes()) == 2 and all(_stays_quiet(note) for note in bell.notes())
    assert len(bell.pushed) == 2


@pytest.mark.asyncio
async def test_an_ask_set_aside_and_brought_back_stores_a_quiet_note(bell: Bell, store: Store):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    assert _alerts(bell.note())
    slot._needs_you_set_aside = "m-ask"
    await bell.show(slot)
    assert bell.note()["body"] == NO_LONGER and _stays_quiet(bell.note())
    slot._needs_you_set_aside = ""
    await bell.show(slot)
    note = bell.note()
    assert note["body"] == "Q7a Ship tonight? I would." and note["priority"] == "default"
    assert _stays_quiet(note)
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_store_only_ask_whose_store_comes_back_stores_a_quiet_note(
    bell: Bell, store: Store
):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    store.declared = []  # the app stopped
    store.reader.forget_declaration()
    store.read()
    await bell.show(slot)
    assert bell.note()["body"] == NO_LONGER
    store.declared = [store.declaration()]
    store.reader.forget_declaration()
    assert store.read()
    await bell.show(slot)
    note = bell.note()
    assert note["body"] == "Q7a Ship tonight? I would." and note["priority"] == "default"
    assert _stays_quiet(note)
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_a_waiting_chat_unmuted_stores_a_quiet_note(bell: Bell):
    await bell.warm()
    slot = _asking()
    slot.muted = True
    await bell.show(slot)
    assert _stays_quiet(bell.note()) and bell.note()["priority"] == "passive"
    slot.muted = False
    await bell.show(slot)
    assert _stays_quiet(bell.note()) and bell.note()["priority"] == "default"
    assert bell.pushed == []


@pytest.mark.asyncio
async def test_an_options_ask_that_settled_and_is_asked_again_by_a_turn_nobody_typed_stays_quiet(
    bell: Bell, _frozen: ManualClock
):
    await bell.warm()
    slot = _slot(
        _person("Refresh the docs.", NOW - 300),
        _reply("Done.\n\nDrop the old page?\n[OPTIONS: Drop it | Keep it]", NOW - 280, "m-a"),
    )
    await bell.show(slot)
    assert _alerts(bell.note())
    # Past the options cutoff the ask stops waiting, and nobody answered it.
    _frozen.advance(slot_projection.OPTIONS_WAITING_MAX_AGE_SECS)
    rows = await bell.show(slot)
    assert rows[0]["needs_you"] is None and bell.note()["body"] == NO_LONGER
    later = NOW + slot_projection.OPTIONS_WAITING_MAX_AGE_SECS
    slot.messages += [
        _wake(later - 20),
        _reply("Drop it?\n[OPTIONS: Drop | Keep]", later - 10, "m-b"),
    ]
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["options"]
    note = bell.note()
    assert note["body"] == "Drop it?" and note["priority"] == "default"
    assert _stays_quiet(note)
    assert len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_no_other_channels_note_is_made_quiet_by_the_needs_you_fields(bell: Bell):
    def publish(key: str | None) -> None:
        bell.state.notification_bus.push(
            NotificationPayload(
                source="system",
                channel="system.agent",
                title="An agent's note",
                body="",
                key=key,
                meta={"needs_you_quiet": True},
                no_banner=True,
                no_push=True,
            )
        )

    for key in (None, "job-1"):
        publish(key)
        await _drain()
    notes = [note for note in bell.state._notification_log if note["channel"] == "system.agent"]
    assert len(notes) == 2 and all("quiet" not in note for note in notes)
    # Its keyed replacement is stamped by the rule every keyed note has.
    publish("job-1")
    await _drain()
    (again,) = [note for note in bell.state._notification_log if note.get("key") == "job-1"]
    assert again["quiet"] is True and again["replaced"] is True


# ── an app's store alone never shouts ──


@pytest.mark.asyncio
async def test_store_rows_with_fresh_labels_and_no_reply_of_the_chat_never_shout(
    bell: Bell, store: Store
):
    await bell.warm()
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    # No row id, an id no row has, and the id of a row the person wrote.
    slot.messages[2].setdefault("meta", {})["mid"] = "m-person"
    for n, mid in enumerate((None, None, "m-nowhere", "m-person", None), start=1):
        store.ask(KEY, f"Q{n}a", NOW - 190 + n, crew_mid=mid)
        assert store.read()
        rows = await bell.show(slot)
        assert rows[0]["needs_you"]["count"] == n
        assert bell.pushed == []
        assert _stays_quiet(bell.note())
    assert len(bell.notes()) == 1
    assert bell.note()["body"] == "Q1a Is Q1a right? · and 4 more"
    assert unread_count(bell.state._notification_log) == 1
    assert set(bell.told(slot)["ids"]) == {f"label:Q{n}a" for n in range(1, 6)}
    assert "reply" not in bell.told(slot)


@pytest.mark.asyncio
async def test_a_store_ask_shouts_once_per_reply_of_the_chat(bell: Bell, store: Store):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)  # tied to the reply "m-ask"
    await bell.show(slot)
    assert len(bell.pushed) == 1 and _alerts(bell.note())
    # Two more labels the store adds for that same reply update the note quietly.
    for label in ("Q7b", "Q7c"):
        store.ask(KEY, label, NOW - 400, crew_mid="m-ask")
        assert store.read()
        await bell.show(slot)
        assert len(bell.pushed) == 1
        assert _stays_quiet(bell.note())
    assert bell.note()["body"] == "Q7a Ship tonight? I would. · and 2 more"
    assert bell.told(slot)["reply"] == NOW - 400
    # A later reply's store row shouts again.
    store.ask(KEY, "Q8a", NOW - 200, crew_mid="m-last")
    assert store.read()
    await bell.show(slot)
    assert len(bell.pushed) == 2 and _alerts(bell.note())
    assert bell.told(slot)["reply"] == NOW - 200
    assert len(bell.notes()) == 1


def test_the_told_reply_stamp_is_cleaned_on_read_like_the_other_fields():
    ids = {"label:Q1a": 1.0}
    for bad in ("soon", True, -1.0, float("nan"), float("inf"), None, 0):
        assert "reply" not in (needs_you_notes.clean_told({"ids": ids, "reply": bad}) or {})
    assert needs_you_notes.clean_told({"ids": ids, "reply": 5})["reply"] == 5.0
    assert needs_you_notes.clean_told({"reply": 5.0}) is None  # nothing told: no record


# ── what the settled note says ──


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["withdrawn", "expired", "set aside"])
async def test_the_person_wrote_of_something_else_and_the_ask_then_ended_unanswered(
    bell: Bell, store: Store, how: str
):
    await bell.warm()
    slot = _moved_on()
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, expires_at=NOW + 60, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    slot.messages += [_person("And bump the version.", NOW - 100), _reply("Bumped.", NOW - 90)]
    store.chat(KEY, NOW - 90)
    assert store.read()
    rows = await bell.show(slot)
    assert rows[0]["needs_you"]["ask_ids"] == ["label:Q7a"]  # it still waits
    if how == "withdrawn":
        store.set_status(KEY, "Q7a", "withdrawn")
    elif how == "expired":
        store.run("UPDATE questions SET expires_at = ? WHERE label = ?", NOW - 1, "Q7a")
    else:
        store.set_status(KEY, "Q7a", "aside")
    assert store.read()
    await bell.show(slot)
    assert bell.note()["body"] == NO_LONGER
    assert bell.published[-1].meta["needs_you_settled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("wrote", [False, True])
async def test_a_question_the_store_records_as_answered_settles_as_answered(
    bell: Bell, store: Store, wrote: bool
):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    if wrote:
        # The store reads the person's message a pass after the row shows it.
        slot.messages += [_person("Ship it.", NOW - 100), _reply("Shipping.", NOW - 90)]
        store.chat(KEY, NOW - 90)
        assert store.read()
        await bell.show(slot)
        assert bell.note()["body"] == "Q7a Ship tonight? I would."
    store.set_status(KEY, "Q7a", "answered")
    assert store.read()
    await bell.show(slot)
    assert bell.note()["body"] == ANSWERED
    assert _stays_quiet(bell.note()) and len(bell.pushed) == 1


@pytest.mark.asyncio
async def test_one_answered_and_one_withdrawn_question_settle_as_no_longer_waiting(
    bell: Bell, store: Store
):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    store.ask(KEY, "Q7b", NOW - 400, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    store.set_status(KEY, "Q7a", "answered")
    store.set_status(KEY, "Q7b", "withdrawn")
    assert store.read()
    await bell.show(slot)
    assert bell.note()["body"] == NO_LONGER


# ── the dashboard copy each note names ──


def _chat(note: dict) -> str:
    return note["title"].removesuffix(" needs you")


@pytest.mark.asyncio
async def test_a_waiting_note_names_its_copy_and_keeps_its_english(bell: Bell, store: Store):
    """The bell draws the title and the counted words from the catalog by the id;
    the stored English title and body stay for every reader with no catalog."""
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    await bell.show(slot)
    note = bell.note()
    assert note["i18n"] == {"id": "needs_you_waiting", "params": {"chat": _chat(note)}}
    assert note["body"] == "Q7a Ship tonight? I would."
    store.ask(KEY, "Q8a", NOW - 150, crew_mid="m-last")
    assert store.read()
    await bell.show(slot)
    note = bell.note()
    assert note["body"] == "Q7a Ship tonight? I would. · and 1 more"
    assert note["i18n"] == {
        "id": "needs_you_waiting_more",
        "params": {"chat": _chat(note), "words": "Q7a Ship tonight? I would.", "count": 1},
    }


@pytest.mark.asyncio
async def test_a_waiting_note_with_no_words_names_the_count_of_the_other_asks(bell: Bell):
    await bell.warm()
    slot = _slot(key="chat-1")

    def edit(rows: list[dict]) -> None:
        rows[0]["needs_you"] = {
            "count": 3,
            "oldest_ts": NOW - 60,
            "first_words": "",
            "row_id": None,
            "kinds": ["labelled"],
            "ask_ids": ["label:Q4a", "label:Q4b", "label:Q4c"],
        }
        rows[0]["needs_you_person"] = {"person_ts": NOW - 90, "standing_ids": []}

    await bell.show(slot, edit=edit)
    note = bell.note()
    assert note["body"] == "and 2 more"
    assert note["i18n"] == {"id": "needs_you_more", "params": {"chat": _chat(note), "count": 2}}


@pytest.mark.asyncio
async def test_a_settled_note_names_answered_or_no_longer_waiting(bell: Bell, store: Store):
    await bell.warm()
    slot = _moved_on()
    _asked_q7a(store)
    store.ask(KEY, "Q7b", NOW - 400, crew_mid="m-ask")
    assert store.read()
    await bell.show(slot)
    store.set_status(KEY, "Q7a", "answered")
    store.set_status(KEY, "Q7b", "withdrawn")
    assert store.read()
    await bell.show(slot)
    note = bell.note()
    assert note["body"] == NO_LONGER
    assert note["i18n"] == {"id": "needs_you_no_longer_waiting", "params": {"chat": _chat(note)}}


@pytest.mark.asyncio
async def test_a_note_settled_by_the_owners_answer_names_answered(bell: Bell):
    await bell.warm()
    slot = _asking()
    await bell.show(slot)
    slot.messages.append(_person("Ship it.", NOW - 60))
    slot.task = asyncio.get_running_loop().create_future()
    await bell.show(slot)
    note = bell.note()
    assert note["body"] == ANSWERED
    assert note["i18n"] == {"id": "needs_you_answered", "params": {"chat": "Release plan"}}
    # The stored English and the dashboard's English copy say the same thing.
    catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
    notes_copy = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
    system_note = notes_copy["systemNote"]
    assert note["title"] == system_note["needs_you_title"].replace("{{chat}}", "Release plan")
    assert ANSWERED == system_note["needs_you_answered_body"]
    assert NO_LONGER == system_note["needs_you_no_longer_waiting_body"]


# ── the hook's guard and the record's bounds ──


@pytest.mark.asyncio
async def test_a_producer_that_cannot_be_loaded_does_not_cost_the_broadcast(
    bell: Bell, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(sys.modules, "kiro_crew.dashboard.needs_you_notes", None)
    sent: list[Any] = []
    monkeypatch.setattr(bell.state, "_emit_member_slot_transitions", lambda: sent.append(1))
    await bell.show(_asking())  # the import fails inside the pass
    assert sent == [1] and bell.notes() == []


@pytest.mark.asyncio
async def test_the_bound_drops_an_id_that_no_longer_waits_before_one_that_does(bell: Bell):
    await bell.warm()
    slot = _asking()
    gone = {f"label:Q{n}b": 1.0 for n in range(2, needs_you_notes.TOLD_MAX + 1)}
    slot._needs_you_told = {
        "ids": {"label:Q1a": NOW - 300, **gone},  # the waiting ask is the oldest told
        "note": True,
        "person": NOW - 300,
    }
    await bell.show(slot)
    assert bell.pushed == []
    _card(slot)
    await bell.show(slot)
    kept = bell.told(slot)["ids"]
    assert len(kept) == needs_you_notes.TOLD_MAX and len(bell.pushed) == 1
    assert "label:Q1a" in kept and "label:Q2b" not in kept
    assert list(kept)[-1] == "question:card-1"
    slot._question_pending = {}
    await bell.show(slot)
    assert len(bell.pushed) == 1  # the ask that still waits did not shout again


@pytest.mark.asyncio
async def test_a_long_ask_id_is_cut_when_it_is_told_and_is_still_told_after_a_read(bell: Bell):
    await bell.warm()
    slot = _slot(_person("Deploy it.", NOW - 200))
    _card(slot, card_id="c" * 300)
    await bell.show(slot)
    assert len(bell.pushed) == 1
    (told_id,) = bell.told(slot)["ids"]
    assert len(told_id) == needs_you_notes.TOLD_ID_MAX
    # What a restart reads back is the same record.
    slot._needs_you_told = needs_you_notes.clean_told(json.loads(json.dumps(bell.told(slot))))
    assert list(bell.told(slot)["ids"]) == [told_id]
    _permission(slot, "r1", NOW - 50)  # the words change, so the note is published again
    slot.register_approval("r1", asyncio.get_running_loop().create_future(), slot.messages[-1])
    await bell.show(slot)
    assert len(bell.pushed) == 1
