"""The link between a seat and its front: who sets it, what is refused, where it lives.

Only the owner's own typed ``/front`` in the seat's chat sets the link, and the
gateway itself answers it: no agent turn runs and no agent has a tool for it. Pinned
through the real ``api_chat`` handler. Every refusal has its case here, and each
leaves no record behind.
"""

from __future__ import annotations

import json

import pytest
import work_ledger_projection_helpers
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_seat_front_delivery import _Seat, _settled

from kiro_crew import autonudge
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import card_send, seat_front
from kiro_crew.dashboard import seat_front_delivery as delivery
from kiro_crew.dashboard import session_managers
from kiro_crew.shared_crew import teammate_access

_isolated = work_ledger_projection_helpers._isolated

SEAT, FRONT = "chat-1", "chat-2"


def _notice(slot) -> str:
    assert slot.messages[-1]["role"] == "notice"
    return slot.messages[-1]["content"]


async def _refused(live: _Seat, typed_in, text: str, code: str, linked: str = "") -> None:
    """*linked* is the key of the chat a link already holds, which the line names."""
    before = dict(seat_front.load())
    receipt = await live.type_in(typed_in, text)
    assert receipt["seat_front"] == {"command": True, "refused": code}, receipt
    line = delivery.REFUSALS[code].format(linked=f"the chat with the key {linked}")
    assert _notice(typed_in) == line, "the plain line"
    assert seat_front.load() == before, "a refusal writes nothing"
    assert typed_in.task is None and live.turns == [], "no agent turn ran for it"


# ── set, show, remove ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owners_typed_command_in_the_seat_sets_the_link(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)

    receipt = await live.type_in(live.slot, f"/front {FRONT}")

    assert receipt["seat_front"] == {"command": True, "refused": None}
    assert seat_front.load() == {
        SEAT: {"front": FRONT, "seat_tab": live.slot._tab_id, "front_tab": live.front._tab_id}
    }
    assert seat_front.seat_of_front(live.state._slots, FRONT) == SEAT
    # The owner's line stays as the owner's row, then one notice; no agent ran.
    assert [m["role"] for m in live.slot.messages] == ["user", "notice"]
    assert live.slot.messages[0]["content"] == f"/front {FRONT}"
    assert FRONT in _notice(live.slot)
    assert live.slot.task is None and live.turns == []
    live.agent.steer.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_link_names_a_front_by_its_exact_title_when_one_chat_has_it(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    live.front.title = "Quick notes"

    await live.type_in(live.slot, "/front quick NOTES")
    assert seat_front.recorded_front(SEAT) == FRONT

    await live.type_in(live.slot, "/front off")
    live.state.get_or_create_slot("chat-3").title = "Quick notes"
    await _refused(live, live.slot, "/front Quick notes", "seat_front_ambiguous")


@pytest.mark.asyncio
async def test_the_record_lives_beside_the_managers_record_and_survives_a_restart(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    path = seat_front._path()

    assert path.parent == session_managers._path().parent and path.parent.name == "crew-log"
    assert json.loads(path.read_text("utf-8"))[SEAT]["front"] == FRONT
    seat_front.reset_cache()  # a new process reads the file
    assert seat_front.seat_of_front(live.state._slots, FRONT) == SEAT
    assert seat_front.is_front(FRONT) and not seat_front.is_front(SEAT)


@pytest.mark.asyncio
@pytest.mark.parametrize("typed_in", ["seat", "front"])
async def test_the_owner_removes_the_link_from_either_chat(
    tmp_path, monkeypatch, typed_in: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    slot = live.slot if typed_in == "seat" else live.front

    shown = await live.type_in(slot, "/front")
    assert shown["seat_front"]["refused"] is None
    assert (FRONT if typed_in == "seat" else SEAT) in _notice(slot)

    receipt = await live.type_in(slot, "/front off")

    assert receipt["seat_front"]["refused"] is None
    assert seat_front.load() == {} and not seat_front.is_front(FRONT)
    assert live.orders() == [] and live.turns == [], "a command is no message for the seat"
    await _refused(live, slot, "/front off", "seat_front_none")
    await _refused(live, slot, "/front", "seat_front_none")


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [SEAT, FRONT])
async def test_the_link_goes_when_either_chat_is_closed_for_good(
    tmp_path, monkeypatch, closed: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    seat_front.write({"chat-7": ("chat-8", "t7", "t8")})

    await seat_front.forget_closed(closed)

    assert seat_front.load() == {"chat-7": {"front": "chat-8", "seat_tab": "t7", "front_tab": "t8"}}
    assert seat_front.seat_of_front(live.state._slots, FRONT) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("reopened", [SEAT, FRONT])
async def test_the_link_follows_a_chat_reopened_from_history(
    tmp_path, monkeypatch, reopened: str
) -> None:
    """A reopen gives the chat a new tab id. The record follows it through the one
    seam every reopen passes, so the front still delivers and no dead link stays."""
    live = _Seat(tmp_path, monkeypatch)
    slot = live.slot if reopened == SEAT else live.front
    archived_tab, slot._tab_id = slot._tab_id, "tab-after-the-reopen"
    assert seat_front.seat_of_front(live.state._slots, FRONT) == "", "the old tab links nobody"

    await session_managers.rebind_resumed(slot, archived_tab)

    assert seat_front.seat_of_front(live.state._slots, FRONT) == SEAT
    record = seat_front.load()[SEAT]
    assert record["front"] == FRONT
    assert (record["seat_tab"], record["front_tab"]) == (live.slot._tab_id, live.front._tab_id)
    live.release.set()
    receipt = await live.type_in(live.front, "still reaches the seat")
    await _settled(live.slot)
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED


@pytest.mark.asyncio
async def test_a_reopen_rebinds_only_the_record_of_the_archived_tab(tmp_path, monkeypatch) -> None:
    """Another chat under the front's key is not the chat the owner linked: its
    archived tab id is not the record's, so the record is left as it is."""
    live = _Seat(tmp_path, monkeypatch)
    before = dict(seat_front.load())
    live.front._tab_id = "a-different-chat"

    await session_managers.rebind_resumed(live.front, "not-the-recorded-tab")

    assert seat_front.load() == before
    assert seat_front.seat_of_front(live.state._slots, FRONT) == ""


@pytest.mark.asyncio
async def test_the_notice_that_confirms_a_link_names_the_title_and_the_key(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    live.front.title = "Quick notes"

    await live.type_in(live.slot, "/front quick notes")

    told = _notice(live.slot)
    assert '"Quick notes"' in told and f"key {FRONT}" in told, "the title and the key"
    await live.type_in(live.slot, "/front")
    assert '"Quick notes"' in _notice(live.slot) and FRONT in _notice(live.slot)


def test_the_close_path_drops_the_link_only_where_it_hands_sessions_back() -> None:
    """A close for good hands managed sessions back and drops the link in the same
    branch; an idle archive (``hand_back=False``) keeps both."""
    import inspect

    from kiro_crew.dashboard.chat_api import slot_lifecycle

    source = inspect.getsource(slot_lifecycle)
    branch = source[source.index("if hand_back and state.get_slot(name) is not slot:") :]
    assert branch.index("hand_back_on_close(state, slot)") < branch.index(
        "seat_front.forget_closed(slot.key)"
    )


# ── every refusal ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sender",
    ["another person", "an app", "a loopback caller", "a teammate", "agent origin", "a card"],
)
async def test_a_command_the_owner_did_not_type_links_nothing(
    tmp_path, monkeypatch, sender: str
) -> None:
    """Only the owner's own typing is read as the command. From anyone else the words
    are an ordinary message (or refused by the send path), and no record is written."""
    live = _Seat(tmp_path, monkeypatch, linked=False)
    live.state.owner_id = ""
    live.release.set()
    claims = {
        "another person": {"user": "someone-else"},
        "an app": {"app": "other", "is_dashboard_user": False},
        "a loopback caller": {"internal_auth": True},
        "a teammate": {"user": "a-teammate"},
    }.get(sender)
    body = {
        "agent origin": {"turn_origin": "agent"},
        "a card": {"origin": card_send.CARD_ORIGIN},
    }.get(sender, {})
    if sender == "a teammate":
        monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda request: True)

    receipt = await live.type_in(live.slot, f"/front {FRONT}", claims=claims, **body)
    await _settled(live.slot)

    assert "seat_front" not in receipt, receipt
    assert seat_front.load() == {}
    assert not any(m.get("role") == "notice" for m in live.slot.messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["a plain chat", "no board", "temporary", "opened by another"])
async def test_a_chat_that_is_not_a_seat_cannot_have_a_front(
    tmp_path, monkeypatch, why: str
) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False, board=why != "no board")
    if why == "a plain chat":
        # The front is no conductor mode root: the command typed there names no seat.
        await _refused(live, live.front, f"/front {SEAT}", "seat_front_not_a_seat")
        return
    if why == "no board":
        assert wl.read_conductor(SEAT) is None
    elif why == "temporary":
        live.slot.memory_mode = "temporary"
    else:
        live.slot._created_by = "chat-9"
    await _refused(live, live.slot, f"/front {FRONT}", "seat_front_not_a_seat")


@pytest.mark.asyncio
async def test_a_front_that_is_missing_or_the_seat_itself_is_refused(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    await _refused(live, live.slot, "/front chat-404", "seat_front_not_found")
    await _refused(live, live.slot, f"/front {SEAT}", "seat_front_is_seat")


@pytest.mark.asyncio
async def test_a_front_that_owns_a_board_is_refused(tmp_path, monkeypatch) -> None:
    """A chat that owns a ledger is a seat of its own, never a front."""
    live = _Seat(tmp_path, monkeypatch, linked=False)
    wl.ensure_conductor(FRONT, goal="its own board")
    await _refused(live, live.slot, f"/front {FRONT}", "seat_front_owns_board")


@pytest.mark.asyncio
async def test_a_front_bound_to_a_work_item_is_refused(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    item = wl.apply_conductor_action(
        SEAT, "create", title="a job", acceptance={"kind": "human_approval"}
    )["item"]
    wl.apply_conductor_action(SEAT, "bind", item_id=item.item_id, worker_session_key=FRONT)
    await _refused(live, live.slot, f"/front {FRONT}", "seat_front_is_worker")


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["created by a chat", "minted for a caller", "an app's", "handed"])
async def test_a_front_the_owner_did_not_open_is_refused(tmp_path, monkeypatch, how: str) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)
    if how == "created by a chat":
        live.front._created_by = SEAT
    elif how == "minted for a caller":
        live.front._lineage_minted = True
    elif how == "an app's":
        live.front._app = "an-app"
    else:
        session_managers.write({FRONT: ("chat-9", live.front._tab_id)})
    try:
        await _refused(live, live.slot, f"/front {FRONT}", "seat_front_not_owners_own")
    finally:
        session_managers.reset_cache()


@pytest.mark.asyncio
async def test_a_second_front_for_a_seat_and_a_second_seat_for_a_front_are_refused(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.state.get_or_create_slot("chat-3")
    await _refused(live, live.slot, "/front chat-3", "seat_front_seat_taken", linked=FRONT)

    seat_front.write({SEAT: None, "chat-8": (FRONT, "t8", live.front._tab_id)})
    await _refused(live, live.slot, f"/front {FRONT}", "seat_front_front_taken", linked="chat-8")


@pytest.mark.asyncio
async def test_a_front_with_a_check_in_armed_is_refused(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch, linked=False)

    class _Service:
        def get_by_slot(self, key: str):
            return type("Loop", (), {"active": True})() if key == FRONT else None

    monkeypatch.setattr(autonudge, "get_instance", lambda: _Service())
    await _refused(live, live.slot, f"/front {FRONT}", "seat_front_has_check_in")


def test_every_refusal_has_a_plain_line() -> None:
    for code, line in delivery.REFUSALS.items():
        assert code.startswith("seat_front_") and line.endswith(".") and "\n" not in line
