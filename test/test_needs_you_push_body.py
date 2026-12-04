"""What a phone is sent for a chat that starts to wait on the person.

Every case drives the real slots broadcast over rows the real projection built
(``_ChatSlot.to_dict``), the real producer (``dashboard/needs_you_notes.py``), the
real delivery and the real Web Push drain, and reads the payload handed to the
sender (``web_push.send_web_push``): that payload is all a push carries off the
host. The settings are a real ``KiroCrewConfig`` standing in for the config
snapshot in memory; time is the frozen clock, and every delivery is awaited to
its end (``_drain``), never slept for.
"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import slot_projection
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.dashboard.state_parts.dashboard_services import _web_push_payload
from kiro_crew.history_schema import HUMAN_TURN_META_KEY
from kiro_crew.notifications import web_push
from kiro_crew.testing.clock import ManualClock

#: The frozen "now" every test reads: 2027-01-15T08:00:00Z.
NOW = 1_800_000_000.0
CHANNEL = "system.needs_you"
HIDDEN = "Open Kiro Crew to read the question."
#: The snapshot stand-in for a gateway whose watcher has none in memory.
NO_SNAPSHOT = object()


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


@pytest.fixture(autouse=True)
def _frozen(_floor_monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock(NOW)
    clock.install(_floor_monkeypatch, slot_projection)
    return clock


def _person(text: str, at: float) -> dict:
    return {"role": "user", "content": text, "ts": _stamp(at), "meta": {HUMAN_TURN_META_KEY: True}}


def _reply(text: str, at: float, mid: str) -> dict:
    return {"role": "assistant", "content": text, "ts": _stamp(at), "meta": {"mid": mid}}


def _slot(*rows: dict, key: str = "chat-1", title: str = "Release plan") -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.title = title
    slot.messages.extend(rows)
    return slot


def _asking(key: str = "chat-1", title: str = "Release plan") -> _ChatSlot:
    """A chat whose newest reply asks the person one labelled question."""
    return _slot(
        _person("Plan the release.", NOW - 300),
        _reply("Ready.\n[Q1a] Ship tonight?", NOW - 240, "m-ask"),
        key=key,
        title=title,
    )


def _approve(slot: _ChatSlot, purpose: str, at: float) -> None:
    """A live tool approval on *slot*, its permission row saying what the call is for."""
    row = {
        "role": "permission",
        "content": "Bash",
        "cls": json.dumps({"request_id": "r1", "tool_input": "ls", "tool_purpose": purpose}),
        "ts": _stamp(at),
        "meta": {"mid": "m-r1"},
    }
    slot.messages.append(row)
    slot.register_approval("r1", asyncio.get_running_loop().create_future(), row)


async def _drain() -> None:
    """Run every task started so far to its end: the keyed write, the push drain."""
    me = asyncio.current_task()
    while waiting := [task for task in asyncio.all_tasks() if task is not me and not task.done()]:
        await asyncio.gather(*waiting, return_exceptions=True)


class _Session:
    """The push drain's HTTP session; the sender stand-in never posts through it."""

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class Phone:
    """One gateway with one paired phone: its state, its settings and what was sent."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.monkeypatch = monkeypatch
        #: What the snapshot holds: a real config, ``NO_SNAPSHOT``, or any stand-in.
        self.config: Any = KiroCrewConfig()
        monkeypatch.setattr("kiro_crew.config.live.snapshot", self._snapshot)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.notifications.push_store.config_dir", lambda: tmp_path)
        self.state = DashboardState(
            sessions=MagicMock(count=0),
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
        )
        self.state.is_yolo_active = lambda: False
        subscription = {"endpoint": "https://push.example.invalid/one", "keys": {}}
        monkeypatch.setattr(self.state.push_subscription_store, "all", lambda: [subscription])
        monkeypatch.setattr(web_push, "load_vapid_keys", lambda: (None, "vapid"))
        monkeypatch.setattr(web_push, "public_push_session", _Session)
        #: Each payload handed to the sender, in order.
        self.sent: list[dict] = []
        #: Each note handed to the Web Push fan-out, in order.
        self.fanned: list[dict] = []

        async def send(session: Any, sub: Any, payload: dict, vapid: Any) -> Any:
            self.sent.append(copy.deepcopy(payload))
            return web_push.PushResult(gone=False)

        monkeypatch.setattr(web_push, "send_web_push", send)
        fan_out = self.state._fan_out_web_push

        def recording_fan_out(note: dict) -> None:
            self.fanned.append(copy.deepcopy(note))
            fan_out(note)

        monkeypatch.setattr(self.state, "_fan_out_web_push", recording_fan_out)

    def _snapshot(self) -> Any:
        return None if self.config is NO_SNAPSHOT else self.config

    def hide(self, value: Any) -> None:
        self.config.dashboard.needs_you_push_hide_words = value

    async def show(self, *slots: _ChatSlot) -> list[dict]:
        """One slots broadcast over *slots*, delivered and pushed to its end."""
        self.state._slots.clear()
        for slot in slots:
            self.state._slots[slot.key] = slot
        rows = [slot.to_dict() for slot in slots]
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
        return [note for note in self.state._notification_log if note.get("channel") == CHANNEL]


@pytest.fixture
def phone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Phone:
    return Phone(monkeypatch, tmp_path)


def _carried(payload: dict) -> str:
    """Every field of *payload* as the sender serializes it before encrypting."""
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


# ── 1. hide words off: the push the base sends ──


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["absent", False])
async def test_with_hide_words_off_the_push_is_the_note_itself(phone: Phone, stored: Any):
    await phone.warm()
    if stored != "absent":
        phone.hide(stored)
    await phone.show(_asking())
    (note,) = phone.notes()
    assert phone.sent == [
        {
            "web_push": 8030,
            "notification": {
                "title": "Release plan needs you",
                "body": "Q1a Ship tonight?",
                "navigate": note["url"],
                "data": {"ts": note["ts"], "channel": CHANNEL, "url": note["url"]},
                "tag": note["tag"],
                "renotify": True,
            },
        }
    ]
    assert note["body"] == "Q1a Ship tonight?"


# ── 2. hide words on: no word of the chat leaves the host ──


@pytest.mark.asyncio
async def test_with_hide_words_on_no_word_of_the_chat_is_in_any_field(phone: Phone):
    await phone.warm()
    phone.hide(True)
    slot = _slot(_person("Plan the zanzibar release.", NOW - 600))
    _approve(slot, "purge the walrus archive", NOW - 500)
    slot.messages.append(
        _reply(
            "Two things.\n[Q1a] Paint the heron shed?\n\n[OPTIONS: Paint it teal | Leave it bare]",
            NOW - 240,
            "m-ask",
        )
    )
    await phone.show(slot)
    (payload,) = phone.sent
    assert payload["notification"]["body"] == HIDDEN
    assert payload["notification"]["title"] == "Release plan needs you"
    carried = _carried(payload).lower()
    for word in ("zanzibar", "walrus", "purge", "heron", "paint", "teal", "bare", "bash"):
        assert word not in carried, word
    # The bell note keeps its words: only what goes to the push service is cut.
    (note,) = phone.notes()
    assert note["body"] == "Bash · purge the walrus archive · and 1 more"
    assert note["title"] == "Release plan needs you"


def test_the_fixed_sentence_is_the_gateways_constant():
    from kiro_crew.dashboard.state_parts import dashboard_services

    assert getattr(dashboard_services, "NEEDS_YOU_HIDDEN_PUSH_BODY", None) == HIDDEN


@pytest.mark.asyncio
async def test_hide_words_on_leaves_every_other_channels_push_alone(phone: Phone):
    await phone.warm()
    phone.hide(True)
    phone.state.notify("agent", "Build finished", "Ship tonight? 42 rows", url="/chat?sid=b")
    phone.state.notify("approval", "Approve Bash", "purge the walrus archive")
    phone.state.notify("agent", "Turn stopped", "The heron job died", channel="system.turn")
    await _drain()
    assert len(phone.sent) == 3
    assert {payload["notification"]["data"]["channel"] for payload in phone.sent} == {
        "system.agent",
        "system.approval",
        "system.turn",
    }
    phone.hide(False)
    assert phone.sent == [_web_push_payload(note) for note in phone.fanned]
    assert [payload["notification"]["body"] for payload in phone.sent] == [
        "Ship tonight? 42 rows",
        "purge the walrus archive",
        "The heron job died",
    ]


# ── 3. decided on the host, from the snapshot, at each push ──


@pytest.mark.asyncio
async def test_a_flip_holds_for_the_next_push_with_no_restart(phone: Phone):
    await phone.warm()
    slot = _asking()
    phone.hide(True)
    await phone.show(slot)
    slot.messages.append(_person("Yes, ship it.", NOW - 200))
    slot.messages.append(_reply("Done.\n[Q2a] Tag the build?", NOW - 150, "m-2"))
    phone.hide(False)
    await phone.show(slot)
    slot.messages.append(_person("Tag it.", NOW - 100))
    slot.messages.append(_reply("Tagged.\n[Q3a] Tell the team?", NOW - 50, "m-3"))
    phone.hide(True)
    await phone.show(slot)
    assert [payload["notification"]["body"] for payload in phone.sent] == [
        HIDDEN,
        "Q2a Tag the build?",
        HIDDEN,
    ]


@pytest.mark.asyncio
async def test_the_push_reads_no_config_from_disk(phone: Phone, monkeypatch: pytest.MonkeyPatch):
    await phone.warm()

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the push read the config from disk")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(refuse))
    monkeypatch.setattr("kiro_crew.config.loader._raw_config", refuse)
    phone.hide(True)
    await phone.show(_asking())
    assert [payload["notification"]["body"] for payload in phone.sent] == [HIDDEN]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unreadable",
    [NO_SNAPSHOT, SimpleNamespace(dashboard=SimpleNamespace()), SimpleNamespace(), "yes"],
    ids=["no snapshot", "no such key", "no dashboard section", "not a boolean"],
)
async def test_a_key_that_cannot_be_read_hides_the_words(phone: Phone, unreadable: Any):
    await phone.warm()
    phone.hide(False)
    await phone.show(_asking())
    (note,) = phone.fanned
    assert _web_push_payload(note)["notification"]["body"] == "Q1a Ship tonight?"
    if unreadable == "yes":
        phone.hide(unreadable)
    else:
        phone.config = unreadable
    hidden = _web_push_payload(note)["notification"]
    assert hidden["body"] == HIDDEN
    assert hidden["title"] == "Release plan needs you"


@pytest.mark.asyncio
async def test_a_note_stamped_no_push_still_sends_nothing(phone: Phone):
    await phone.warm()
    phone.hide(True)
    phone.config.dashboard.needs_you_push = False
    slot = _asking()
    await phone.show(slot)
    slot.messages.append(_reply("Still open.\n[Q1a] Ship tonight or wait?", NOW - 100, "m-again"))
    await phone.show(slot)  # an update in place: quiet on every surface
    assert len(phone.notes()) == 1
    assert phone.sent == [] and phone.fanned == []


# ── 4. the title and body carry only the chat's name and the ask ──


@pytest.mark.asyncio
@pytest.mark.parametrize("hidden", [False, True])
async def test_the_persons_own_words_are_in_neither_title_nor_body(phone: Phone, hidden: bool):
    await phone.warm()
    phone.hide(hidden)
    slot = _slot(
        _person("Plan the zanzibar release with the quokka team.", NOW - 300),
        _reply("Ready.\n[Q1a] Ship tonight?", NOW - 240, "m-ask"),
    )
    await phone.show(slot)
    (payload,) = phone.sent
    (note,) = phone.notes()
    shown = payload["notification"]
    assert shown["title"] == "Release plan needs you"
    assert shown["body"] == (HIDDEN if hidden else note["body"])
    for word in ("zanzibar", "quokka"):
        assert word not in shown["title"].lower() and word not in shown["body"].lower()


# ── 5. one banner per chat ──


@pytest.mark.asyncio
async def test_two_asks_of_one_chat_share_one_tag_and_two_chats_have_two(phone: Phone):
    await phone.warm()
    first = _asking()
    await phone.show(first)
    first.messages.append(_person("Yes, ship it.", NOW - 200))
    first.messages.append(_reply("Done.\n[Q2a] Tag the build?", NOW - 150, "m-2"))
    await phone.show(first)
    second = _asking(key="chat-2", title="Docs pass")
    await phone.show(first, second)
    tags = [payload["notification"]["tag"] for payload in phone.sent]
    assert len(tags) == 3
    assert tags[0] == tags[1] != tags[2]
    assert all(payload["notification"]["renotify"] is True for payload in phone.sent)


# ── 6. the click lands on the ask ──


@pytest.mark.asyncio
async def test_the_click_opens_the_chat_at_the_asks_row(phone: Phone):
    await phone.warm()
    await phone.show(_asking())
    link = "/chat?sid=chat-1&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask"
    (note,) = phone.notes()
    assert note["url"] == link
    (payload,) = phone.sent
    assert payload["notification"]["navigate"] == link
    assert payload["notification"]["data"]["url"] == link


@pytest.mark.asyncio
async def test_an_ask_on_no_row_opens_the_chat(phone: Phone):
    await phone.warm()
    slot = _slot(_person("Pick a region.", NOW - 300))
    slot._question_pending = {
        "card-1": {"ts": NOW - 100, "questions": [{"question": "Which region?"}]}
    }
    await phone.show(slot)
    (note,) = phone.notes()
    assert note["url"] == "/chat?sid=chat-1"
    assert phone.sent[0]["notification"]["navigate"] == "/chat?sid=chat-1"


@pytest.mark.asyncio
async def test_the_link_stays_a_dashboard_path_whatever_the_row_id(phone: Phone):
    await phone.warm()
    slot = _slot(
        _person("Plan the release.", NOW - 300),
        _reply("Ready.\n[Q1a] Ship tonight?", NOW - 240, "m&x=//evil.example\\a"),
        key="chat 1/x",
    )
    await phone.show(slot)
    (note,) = phone.notes()
    assert note["url"] == (
        "/chat?sid=chat%201%2Fx&msg=2027-01-15T07%3A56%3A00.000Z&mid=m%26x%3D%2F%2Fevil.example%5Ca"
    )


# ── 7. an answered ask's banner is named by the next push ──


def _answer(slot: _ChatSlot, at: float) -> None:
    slot.messages.append(_person("Yes, ship it.", at))


@pytest.mark.asyncio
async def test_the_next_push_names_the_banner_of_an_answered_ask(phone: Phone):
    await phone.warm()
    first = _asking()
    await phone.show(first)
    (raised,) = phone.sent
    assert "settled_tags" not in raised["notification"]["data"]
    _answer(first, NOW - 200)
    await phone.show(first)
    (settled,) = phone.notes()
    assert settled.get("needs_you_settled") is True
    assert settled["tag"] == raised["notification"]["tag"]
    # The settle itself sends nothing: no silent replacement push.
    assert len(phone.sent) == 1
    await phone.show(first, _asking(key="chat-2", title="Docs pass"))
    phone.state.notify("agent", "Build finished", "42 rows", url="/chat?sid=b")
    await _drain()
    assert len(phone.sent) == 3
    # Any later push, of this channel or another, names the answered chat's banner.
    for payload in phone.sent[1:]:
        assert payload["notification"]["data"]["settled_tags"] == [settled["tag"]]


@pytest.mark.asyncio
async def test_a_chat_that_asks_again_is_not_named_answered(phone: Phone):
    await phone.warm()
    first = _asking()
    await phone.show(first)
    _answer(first, NOW - 200)
    await phone.show(first)
    first.messages.append(_reply("Done.\n[Q2a] Tag the build?", NOW - 150, "m-2"))
    await phone.show(first)
    assert len(phone.sent) == 2
    again = phone.sent[1]["notification"]
    assert again["tag"] == phone.sent[0]["notification"]["tag"]
    assert "settled_tags" not in again["data"]


@pytest.mark.asyncio
async def test_a_muted_or_quiet_settle_is_named_like_any_other(phone: Phone):
    # A settled note of a chat whose raise never pushed still names its tag: a
    # banner the open tab raised for it may be on screen.
    await phone.warm()
    phone.config.dashboard.needs_you_push = False
    first = _asking()
    await phone.show(first)
    _answer(first, NOW - 200)
    await phone.show(first)
    phone.config.dashboard.needs_you_push = True
    await phone.show(first, _asking(key="chat-2", title="Docs pass"))
    (payload,) = phone.sent
    (settled,) = [note for note in phone.notes() if note.get("needs_you_settled")]
    assert payload["notification"]["data"]["settled_tags"] == [settled["tag"]]


def test_named_banners_keep_the_push_inside_its_budget():
    """The worst-case keyed note plus many answered chats still fits: tags are
    added newest first only while the whole payload stays inside the budget,
    and the note's own tag is never among them."""
    from kiro_crew.dashboard.notification_coordinator import NATIVE_TAG_MAX_BYTES
    from kiro_crew.dashboard.state_parts.dashboard_services import _PUSH_PAYLOAD_BYTES

    own = "key:needs-you:" + "k" * (NATIVE_TAG_MAX_BYTES - len("key:needs-you:"))
    note = {
        "ts": "2026-10-23T05:00:00.000000+00:00",
        "title": "件" * 500,
        "body": "件" * 20000,
        "url": "/" + "%" * 383,
        "channel": "件" * 2000,
        "key": "k",
        "tag": own,
    }
    answered = [f"key:needs-you:needs-you:chat-{i:03d}" + "x" * 80 for i in range(40)]
    payload = _web_push_payload(note, settled_tags=[own, *answered])
    named = payload["notification"]["data"].get("settled_tags", [])
    assert own not in named
    assert named == answered[: len(named)]
    assert len(_carried(payload).encode("utf-8")) <= _PUSH_PAYLOAD_BYTES
    small = _web_push_payload(
        {"ts": "t", "title": "Hi", "body": "b", "channel": "c", "tag": "t1"},
        settled_tags=answered[:3],
    )
    assert small["notification"]["data"]["settled_tags"] == answered[:3]
    # No answered chat: the payload is the one built before, with no new key.
    assert _web_push_payload(note, settled_tags=[]) == _web_push_payload(note)
