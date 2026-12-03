"""The labelled-question switch: ``dashboard.needs_you_count_labelled`` gates the count everywhere.

On (the default, and a key that is absent) nothing changes. Off, a labelled
question counts on neither road (an app's store, the newest reply), so no row's
``needs_you`` holds it, while approvals, question cards and options lines still
count. A flip reaches every open chat through the real applier and the real
slots broadcast, with no restart, and the note producer makes the pass after a
flip a quiet one.

The switch is set the way a gateway holds it: a config file loaded and adopted
by the process watcher, read back through ``config.live.snapshot()``. Rows come
from the real projection (``_ChatSlot.to_dict``); time is one frozen clock.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from _hot_reload_helpers import write_config as _write
from aiohttp import web
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name
from test_needs_you_notes import NO_LONGER, Bell, _drain, _is_quiet, _is_raise, _reply, _stamp
from waiting_asks_helpers import Store

from kiro_crew.config import KiroCrewConfig, live
from kiro_crew.dashboard import slot_projection
from kiro_crew.dashboard.needs_you_aside import ATTR as SET_ASIDE_ATTR
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.state_parts import slots_push
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock

#: The frozen "now" every test reads: 2027-01-15T08:00:00Z.
NOW = 1_800_000_000.0
#: The session key of ``_ChatSlot("chat-1")``, as the store must spell it.
KEY = "dashboard:chat-1"
#: The process watcher's own reader, kept before ``Bell`` stands a stub in for it.
_REAL_SNAPSHOT = live.snapshot
_BASE_DOC = {"agent": {"model": "model-a", "log_level": "INFO"}}


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(NOW)
    clock.install(_floor_monkeypatch, slot_projection)
    # The slots coalescing window reads the same clock, so a flip's push is never held.
    clock.install(_floor_monkeypatch, slots_push)
    return clock


def _doc(on: bool | None) -> dict:
    return {**_BASE_DOC, "dashboard": {} if on is None else {"needs_you_count_labelled": on}}


@pytest.fixture
def switch(cfg_file: Path) -> Callable[[bool | None], None]:  # noqa: F811
    """Set the switch (``None``: the key absent) and have the process watcher adopt it."""

    def set_to(on: bool | None) -> None:
        _write(cfg_file, _doc(on))
        live.watch().prime(KiroCrewConfig.load())
        assert live.snapshot() is not None

    return set_to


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


def _slot(*rows: dict, key: str = "chat-1", title: str = "Release plan") -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.title = title
    slot.messages.extend(rows)
    return slot


def _asking(text: str, key: str = "chat-1", title: str = "Release plan") -> _ChatSlot:
    """A chat a person asked, whose newest reply is *text*."""
    return _slot(
        _person("Plan the release.", NOW - 300),
        _reply(text, NOW - 240, "m-ask"),
        key=key,
        title=title,
    )


def _value(slot: _ChatSlot) -> dict | None:
    """The chat's ``needs_you``, its count checked against its ids on every read."""
    value = slot.to_dict()["needs_you"]
    if value is not None:
        assert value["count"] == len(value["ask_ids"]), value
    return value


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


# ── on: the base, whether the key is true, absent or not read yet ──

LABELS_AND_OPTIONS = "Ready.\n[Q1a] Ship tonight?\n[OPTIONS: Ship | Hold]"


def test_on_absent_and_no_snapshot_yet_read_as_the_base(switch) -> None:
    expected = {
        "count": 1,
        "oldest_ts": NOW - 240,
        "first_words": "Q1a Ship tonight?",
        "row_id": "m-ask",
        "kinds": ["options", "labelled"],
        "ask_ids": ["label:Q1a"],
    }
    slot = _asking(LABELS_AND_OPTIONS)
    assert live.snapshot() is None
    assert _value(slot) == expected
    switch(None)
    assert _value(slot) == expected
    switch(True)
    assert _value(slot) == expected


# ── off: the newest-reply road ──


def test_off_a_reply_with_only_labels_waits_on_nothing(switch) -> None:
    slot = _asking("Ready.\n[Q1a] Ship tonight?\n[Q1b] Tag it too?")
    switch(True)
    assert _value(slot)["ask_ids"] == ["label:Q1a", "label:Q1b"]
    switch(False)
    assert _value(slot) is None
    assert slot.to_dict()["reply_ask"] is None
    assert slot.to_dict()["needs_you_person"] is None
    switch(True)
    assert _value(slot)["ask_ids"] == ["label:Q1a", "label:Q1b"]


def test_off_an_options_line_beside_labels_is_one_options_ask(switch) -> None:
    slot = _asking(LABELS_AND_OPTIONS)
    switch(False)
    value = _value(slot)
    assert value is not None
    assert (value["kinds"], value["ask_ids"]) == (["options"], ["options"])
    assert (value["oldest_ts"], value["row_id"]) == (NOW - 240, "m-ask")


# ── off: the store road ──


def _moved_on(last: str = "The test is fixed.") -> _ChatSlot:
    """A chat that asked ``[Q7a]`` once and went on; the store holds the question."""
    return _slot(
        _person("Plan the release.", NOW - 500),
        _reply("Ready.\n[Q7a] Ship tonight? I would.", NOW - 400, "m-ask"),
        _person("Later. Fix the flaky test first.", NOW - 300),
        _reply(last, NOW - 200, "m-last"),
    )


def _asked_q7a(store: Store) -> None:
    store.chat(KEY, NOW - 200)
    store.ask(KEY, "Q7a", NOW - 400, line="[Q7a] Ship tonight? I would.", crew_mid="m-ask")
    assert store.read()


def test_off_a_store_counts_no_record(switch, store: Store) -> None:
    slot = _moved_on()
    _asked_q7a(store)
    switch(True)
    assert _value(slot)["ask_ids"] == ["label:Q7a"]
    switch(False)
    assert _value(slot) is None
    assert slot.to_dict()["reply_ask"] is None
    switch(True)
    assert _value(slot)["ask_ids"] == ["label:Q7a"]


def test_off_a_store_leaves_the_newest_replys_options_line_counting(switch, store: Store) -> None:
    slot = _moved_on("The test is fixed.\n[OPTIONS: Ship | Hold]")
    _asked_q7a(store)
    switch(True)
    on = _value(slot)
    assert (on["kinds"], on["ask_ids"]) == (["options", "labelled"], ["label:Q7a", "options"])
    switch(False)
    off = _value(slot)
    assert off is not None
    assert (off["kinds"], off["ask_ids"]) == (["options"], ["options"])
    assert off["row_id"] == "m-last"


# ── off: the three other kinds, alone and beside a labelled question ──

ASK_ID = {"approval": "approval:r1", "question": "question:card-1", "options": "options"}


def _waiting_on(kind: str, beside: bool, loop: asyncio.AbstractEventLoop) -> _ChatSlot:
    label = "\n[Q1a] Ship tonight?" if beside else ""
    options = "\n[OPTIONS: Ship | Hold]" if kind == "options" else ""
    slot = _asking(f"Ready.{label}{options}")
    if kind == "approval":
        slot.register_approval("r1", loop.create_future(), _permission(slot, "r1", NOW - 120))
    if kind == "question":
        slot._question_pending = {
            "card-1": {"ts": NOW - 100, "questions": [{"question": "Which region?"}]}
        }
    return slot


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside-a-label"])
@pytest.mark.parametrize("kind", ["approval", "question", "options"])
def test_off_the_other_kinds_still_wait(
    switch, loop: asyncio.AbstractEventLoop, kind: str, beside: bool
) -> None:
    slot = _waiting_on(kind, beside, loop)
    switch(True)
    on = _value(slot)
    assert on is not None
    switch(False)
    off = _value(slot)
    assert off is not None
    assert (off["kinds"], off["ask_ids"]) == ([kind], [ASK_ID[kind]])
    if not beside:
        assert off == on
    else:
        assert "label:Q1a" in on["ask_ids"] and "labelled" in on["kinds"]


# ── off: an ask set aside ──


def test_off_a_set_aside_reply_ask_stays_aside_and_its_mark_is_kept(switch) -> None:
    both = _asking(LABELS_AND_OPTIONS)
    labels_only = _asking("Ready.\n[Q1a] Ship tonight?", key="chat-2")
    for slot in (both, labels_only):
        setattr(slot, SET_ASIDE_ATTR, "m-ask")
    aside = {"row_id": "m-ask", "first_words": "Q1a Ship tonight?", "set_aside": True}
    switch(True)
    for slot in (both, labels_only):
        assert _value(slot) is None
        assert slot.to_dict()["reply_ask"] == aside
    switch(False)
    # The options line is still an ask, and still the one set aside.
    assert _value(both) is None
    assert both.to_dict()["reply_ask"] == aside
    # Nothing of the labels-only reply counts, so there is nothing to set aside.
    assert _value(labels_only) is None
    assert labels_only.to_dict()["reply_ask"] is None
    switch(True)
    assert labels_only.to_dict()["reply_ask"] == aside
    assert getattr(labels_only, SET_ASIDE_ATTR) == "m-ask"


# ── a flip: the real applier, the real broadcast, no restart ──


class Gateway:
    """A gateway under test whose settings are the process watcher's real snapshot."""

    def __init__(
        self,
        bell: Bell,
        cfg_file: Path,
        clock: ManualClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from kiro_crew.dashboard.server import _register_config_watch

        self.bell, self.cfg_file, self.clock = bell, cfg_file, clock
        monkeypatch.setattr(live, "snapshot", _REAL_SNAPSHOT)
        live.watch().prime(KiroCrewConfig.load())
        _register_config_watch(web.Application(), bell.state, None)
        #: The rows of every slots pass, in order.
        self.passes: list[list[dict[str, Any]]] = []

        def views(**kwargs: Any) -> tuple[list[dict], list[dict], None]:
            rows = [slot.to_dict() for slot in bell.state._slots.values()]
            self.passes.append(rows)
            return rows, rows, None

        monkeypatch.setattr(bell.state, "serialize_slot_views", views)

    def open(self, *slots: _ChatSlot) -> None:
        for slot in slots:
            self.bell.state._slots[slot.key] = slot

    async def broadcast(self) -> list[dict[str, Any]]:
        self.bell.state._do_slots_broadcast()
        await _drain()
        return self.passes[-1]

    async def flip(self, on: bool) -> list[dict[str, Any]]:
        """Change the key in the file; the watcher's own cycle applies it."""
        passes = len(self.passes)
        self.clock.advance(1.0)
        _write(self.cfg_file, _doc(on))
        change = await live.watch().refresh_now()
        await _drain()
        assert change is not None
        assert change.changed == frozenset({"dashboard.needs_you_count_labelled"})
        assert len(self.passes) == passes + 1, "the flip sent one slots pass"
        return self.passes[-1]

    def value(self, rows: list[dict[str, Any]], key: str) -> Any:
        (row,) = [row for row in rows if row["key"] == key]
        value = row["needs_you"]
        if value is not None:
            assert value["count"] == len(value["ask_ids"]), value
        return value

    def note(self, key: str) -> dict:
        (note,) = [note for note in self.bell.notes() if note["key"] == f"needs-you:{key}"]
        return note


@pytest.fixture
def gateway(
    cfg_file: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    _frozen: ManualClock,
) -> Gateway:
    return Gateway(Bell(monkeypatch, tmp_path), cfg_file, _frozen, monkeypatch)


@pytest.mark.asyncio
async def test_a_flip_reaches_every_open_chat_with_no_restart_and_never_rings(
    gateway: Gateway,
) -> None:
    bell = gateway.bell
    await gateway.broadcast()  # the quiet first pass after a start, over no chat
    only = _asking("Ready.\n[Q1a] Ship tonight?")
    mixed = _asking("Ready.\n[Q2a] Tag it?\n[OPTIONS: Tag | Skip]", key="chat-2", title="Tags")
    gateway.open(only, mixed)
    rows = await gateway.broadcast()
    assert gateway.value(rows, "chat-1")["ask_ids"] == ["label:Q1a"]
    assert gateway.value(rows, "chat-2")["ask_ids"] == ["label:Q2a"]
    assert all(_is_raise(payload) for payload in bell.published) and len(bell.pushed) == 2
    raised = len(bell.published)

    # Off: the labelled questions leave every open chat at once.
    rows = await gateway.flip(False)
    assert gateway.value(rows, "chat-1") is None
    assert gateway.value(rows, "chat-2")["ask_ids"] == ["options"]
    note = gateway.note("chat-1")
    assert note["body"] == NO_LONGER and note.get("needs_you_settled") is True
    assert gateway.note("chat-2").get("needs_you_settled") is None
    assert all(_is_quiet(payload) for payload in bell.published[raised:])
    assert len(bell.pushed) == 2

    # Asked while off: it counts nowhere and no note is raised for it.
    late = _asking("Ready.\n[Q3a] Merge it?", key="chat-3", title="Merge")
    gateway.open(late)
    rows = await gateway.broadcast()
    assert gateway.value(rows, "chat-3") is None
    assert [note for note in bell.notes() if note["key"] == "needs-you:chat-3"] == []

    # Back on: every chat counts again; the notes come back with no banner and no push.
    shown = len(bell.published)
    rows = await gateway.flip(True)
    assert gateway.value(rows, "chat-1")["ask_ids"] == ["label:Q1a"]
    assert gateway.value(rows, "chat-2")["ask_ids"] == ["label:Q2a"]
    assert gateway.value(rows, "chat-3")["ask_ids"] == ["label:Q3a"]
    assert gateway.note("chat-1").get("needs_you_settled") is None
    assert gateway.note("chat-3")["body"] == "Q3a Merge it?"
    assert bell.published[shown:] and all(_is_quiet(p) for p in bell.published[shown:])
    assert len(bell.pushed) == 2

    # Off again: the same as the first time, still quiet.
    shown = len(bell.published)
    rows = await gateway.flip(False)
    assert [gateway.value(rows, key) for key in ("chat-1", "chat-3")] == [None, None]
    assert gateway.value(rows, "chat-2")["ask_ids"] == ["options"]
    assert gateway.note("chat-3")["body"] == NO_LONGER
    assert all(_is_quiet(payload) for payload in bell.published[shown:])
    assert len(bell.pushed) == 2


@pytest.mark.asyncio
async def test_after_a_flip_a_new_ask_rings_as_usual(gateway: Gateway) -> None:
    bell = gateway.bell
    await gateway.broadcast()
    slot = _asking("Ready.\n[Q1a] Ship tonight?\n[OPTIONS: Ship | Hold]")
    gateway.open(slot)
    await gateway.broadcast()
    assert len(bell.pushed) == 1
    await gateway.flip(False)
    assert len(bell.pushed) == 1, "the options ask was already waiting: told quietly"
    # A question card asked after the flip's quiet pass is new, and it shouts.
    slot._question_pending = {"card-1": {"ts": NOW, "questions": [{"question": "Which region?"}]}}
    await gateway.broadcast()
    assert _is_raise(bell.published[-1]) and len(bell.pushed) == 2
