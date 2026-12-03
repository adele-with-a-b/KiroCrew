"""The owner's typed message in a front chat reaches its seat as the owner's own.

A seat is a conductor mode chat that owns a board; a front is the small second chat
the owner types in. Pinned through the real ``api_chat`` handler, the real running
``_run_chat`` turn, the real steer seam and the owner's cut, with only the model, the
cancel RPC and the crew-log append stubbed:

* a typed message in the front stops a Crew-started turn in the seat and runs first,
  with the owner's mark, and no agent turn runs in the front;
* exactly one order is written on the seat's board, before the seat is handed the
  message, and a rebuild from the crew log restores it;
* with the link removed the next typed message is the front's own;
* nobody but the owner's own typing is forwarded: no order, nothing in the seat;
* a restart between the order and the delivery hands the message back once;
* no check-in is armed on a front.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import work_ledger_projection_helpers
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from redaction_structured_cases import github_classic
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_conductor_owner_cut import OPENER_TEXT, _a_restart_hands_back, _Cut, _runs_of
from test_owner_steer_delivered_again import BOUND, GO
from work_ledger_projection_helpers import CONDUCTOR, _board, _real_units, _record, _req

from kiro_crew import work_ledger as wl
from kiro_crew.autonudge_service import mutations
from kiro_crew.autonudge_service.model import MonitorUpdateConflict
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import card_send, chat_delivery
from kiro_crew.dashboard import chat_delivery_owner_steer as owner_steer
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.dashboard import seat_front
from kiro_crew.dashboard import seat_front_delivery as delivery
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn
from kiro_crew.dashboard.handlers import seat_front_order as order_routes
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.shared_crew import teammate_access

# The projection suites' isolated data home and open ledger routes, for every test here.
_isolated = work_ledger_projection_helpers._isolated
recorded = work_ledger_projection_helpers.recorded

TEXT = "Pause the release and tell me why."


class _Seat(_Cut):
    """A seat (``chat-1``, a Conductor chat that owns a board) and a front (``chat-2``).

    The crew-log append is the stub: every ``work/recorded`` entry lands in
    ``entries``, and ``timeline`` says in which order the order entry and the seat's
    steer happened.
    """

    def __init__(self, tmp_path, monkeypatch, *, linked: bool = True, board: bool = True) -> None:
        super().__init__(tmp_path, monkeypatch)
        seat_front.reset_cache()
        self.monkeypatch = monkeypatch
        self.front = self.state.get_or_create_slot("chat-2")
        self.front._titled = True
        self.entries: list[dict] = []
        self.timeline: list[str] = []
        if board:
            wl.ensure_conductor(self.slot.key, goal="run the board")
        monkeypatch.setattr(routes, "_steer_unit", lambda *a, **k: "unit-seat")
        monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)

        def _landed(unit: str, data: dict, **_k) -> bool:
            self.entries.append(data)
            self.timeline.append("order")
            return True

        monkeypatch.setattr(crew_log_emit, "on_work_recorded", _landed)

        async def _steered(*_a, **_k) -> bool:
            self.timeline.append("steer")
            return True

        self.agent.steer.side_effect = _steered
        if linked:
            self.link()

    def link(self) -> None:
        seat_front.write({self.slot.key: (self.front.key, self.slot._tab_id, self.front._tab_id)})

    async def type_in(self, slot, text: str, *, claims: dict | None = None, **body) -> dict:
        """*text* sent to *slot* through the real handler; *claims* replace the owner's."""
        app = _make_app(self.state)
        if claims:

            @web.middleware
            async def _claims(request: web.Request, handler):
                for name, value in claims.items():
                    request[name] = value
                return await handler(request)

            app.middlewares.insert(0, _claims)
        async with TestClient(TestServer(app)) as http:
            resp = await http.post(
                "/api/chat?ws=1", json={"message": text, "slot": slot.key, "steer": True, **body}
            )
            answer = await resp.json()
            answer["_status"] = resp.status
            return answer

    def orders(self) -> list[dict]:
        return list(wl.read_conductor(self.slot.key).orders)

    def in_seat(self, text: str) -> bool:
        """Whether *text* reached the seat in any form: a row, a queue entry, a steer."""
        slot = self.slot
        return (
            any(text in str(m.get("content", "")) for m in slot.messages)
            or any(text in str(q.get("content", "")) for q in slot._queue)
            or text in slot._pending_steers
            or bool(owner_steer.front_messages_held(slot))
        )

    def rows(self, slot, role: str) -> list[dict]:
        return [m for m in slot.messages if m.get("role") == role]


async def _settled(slot) -> None:
    while slot.task is not None and not slot.task.done():
        await asyncio.wait_for(asyncio.shield(slot.task), BOUND)


# ── B2: the seat takes it as a message typed in the seat ─────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["wake", "note"])
async def test_a_typed_message_in_the_front_cuts_the_seats_crew_started_turn_and_runs_first(
    tmp_path, monkeypatch, opener: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with(opener)
    owner_task = live.slot.task

    receipt = await live.type_in(live.front, GO)

    assert receipt["seat_front"]["seat"] == live.slot.key
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_CUT
    assert GO in live.slot._pending_steers, "steered into the seat's running turn"
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()
    assert live.state.sessions.cancel_owned_turn.await_args.args[1] is owner_task
    await live.finish()

    # The owner's message runs next in the seat, once, with the owner's mark: the
    # real crew= gate admits its call. Then the cut turn's opener, once.
    assert _runs_of(live, GO) == [1], live.texts()
    assert live.turns[1][1:] == (True, ""), "with the owner's mark"
    assert [status for status, _ in live.crew_calls] == [200]
    assert _runs_of(live, OPENER_TEXT[opener]) == [0, 2], live.texts()
    # The seat's row is the owner's own and names the front it was typed in.
    typed = [m for m in live.rows(live.slot, "user") if m.get("content") == GO]
    assert typed and typed[-1]["meta"].get(delivery.FRONT_CHAT_META) == live.front.key
    # No agent turn ran in the front: the owner's row, then the gateway's notice.
    assert live.front.task is None and not live.front.turn_running
    assert [m["role"] for m in live.front.messages] == ["user", "notice"]
    assert live.front.messages[0]["content"] == GO
    assert live.front.messages[0]["meta"][delivery.SENT_TO_SEAT_META] == live.slot.key
    assert live.front.messages[1]["content"] == delivery._NOTICES[delivery.TAKEN_CUT]


@pytest.mark.asyncio
async def test_an_idle_seat_starts_a_turn_that_is_the_owners_own(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()

    receipt = await live.type_in(live.front, TEXT)
    await _settled(live.slot)

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    assert [(prompt.endswith(TEXT), mark, gate) for prompt, mark, gate in live.turns] == [
        (True, True, "")
    ], "one turn, in the seat, with the owner's mark"
    assert live.front.task is None
    assert [m["role"] for m in live.front.messages] == ["user", "notice"]


@pytest.mark.asyncio
async def test_the_owners_own_running_turn_takes_it_as_it_takes_one_typed_in_the_seat(
    tmp_path, monkeypatch
) -> None:
    """Today's rule for a second typed message while the owner's turn runs: it is
    steered in and nothing is cut. The front adds nothing to it."""
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("owner")

    in_seat = await live.type_in(live.slot, "typed in the seat")
    receipt = await live.type_in(live.front, TEXT)

    assert in_seat.get("steered") is True
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_JOINED
    assert live.slot._pending_steers == ["typed in the seat", TEXT]
    assert not live.armed(), "the owner's own turn is never cut"
    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    live.slot._pending_steers.clear()  # the stubbed agent sends no consumed echo
    await live.finish()
    assert live.front.task is None


# ── B3: the front keeps the owner's row and the notice; the page is set free ──


@pytest.mark.asyncio
async def test_the_fronts_two_rows_read_the_same_live_and_after_a_reload(
    tmp_path, monkeypatch
) -> None:
    """The gateway writes the owner's line and the notice into the front's own
    transcript: what a reload reads from disk is what the open page was sent."""
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()
    await live.type_in(live.front, TEXT)
    await _settled(live.slot)

    def shown(slot) -> list[tuple]:
        # What the page draws a row from: its role, text, id and meta. A stored row
        # keeps no presentation class (a reload gives every non-user row the default
        # one), and the page draws a notice by its role.
        return [
            (m["role"], m["content"], m["meta"].get("mid"))
            + tuple(m["meta"].get(k) for k in (delivery.SENT_TO_SEAT_META, "human"))
            for m in slot.messages
        ]

    before = shown(live.front)
    assert [row[0] for row in before] == ["user", "notice"]
    assert before[0][1] == TEXT and before[0][3:] == (live.slot.key, True)
    assert before[1][1] == delivery._NOTICES[delivery.TAKEN_STARTED]

    live.front.drain()
    _save_slot_to_history(live.state, live.front, closed=False)
    del live.state._slots[live.front.key]
    reloaded = _rehydrate_slot_from_history(live.state, "chat-2")

    assert reloaded is not None and shown(reloaded) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [TEXT, "/front"])
async def test_the_fronts_page_gets_the_accepted_answer_and_then_the_turn_over_frame(
    tmp_path, monkeypatch, typed: str
) -> None:
    """No turn runs in the front, so the page must not wait on one: the answer is the
    ordinary accepted one for the row (``ok``, ``slot``, ``mid``, never ``queued`` or
    ``steered``), and one ``chat_done`` for the front follows its rows."""
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()
    frames: list[tuple[str, dict]] = []
    send = live.state.broadcast_ws

    def _sent(kind: str, data=None, *args, **kwargs):
        frames.append((kind, data))
        return send(kind, data, *args, **kwargs)

    monkeypatch.setattr(live.state, "broadcast_ws", _sent)

    receipt = await live.type_in(live.front, typed)
    await _settled(live.slot)

    assert receipt["ok"] is True and receipt["slot"] == live.front.key
    assert receipt["mid"] == live.front.messages[0]["meta"]["mid"]
    assert "queued" not in receipt and "steered" not in receipt and "stopped" not in receipt
    done = [data for kind, data in frames if kind == "chat_done" and data["slot"] == "chat-2"]
    assert len(done) == 1, "one turn-over frame for the front"
    assert live.front.task is None and not live.front.turn_running


@pytest.mark.asyncio
async def test_no_turn_over_frame_cuts_into_a_turn_the_front_is_running(
    tmp_path, monkeypatch
) -> None:
    """A front can still run a turn of its own (another session's note). A message
    typed meanwhile goes to the seat, and that running turn's end stays its own."""
    live = _Seat(tmp_path, monkeypatch)
    await session_deliver.deliver(
        live.state,
        live.front,
        "a note for the front",
        session_deliver.peer(steer=False, sender="dashboard:other"),
        admission=sc.containment_meta(live.state, live.front),
    )
    await asyncio.wait_for(live.entered.wait(), BOUND)
    frames: list[str] = []
    send = live.state.broadcast_ws
    monkeypatch.setattr(
        live.state,
        "broadcast_ws",
        lambda kind, data=None, *a, **k: frames.append(kind) or send(kind, data, *a, **k),
    )

    receipt = await live.type_in(live.front, TEXT)

    assert receipt["seat_front"]["seat"] == live.slot.key
    assert "chat_done" not in frames
    live.release.set()
    await _settled(live.front)
    await _settled(live.slot)


# ── B1: one order, before delivery, restored by a rebuild ────────────────────


@pytest.mark.asyncio
async def test_exactly_one_order_is_written_before_the_seat_is_handed_the_message(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("wake")
    secret = github_classic(seed=7)

    receipt = await live.type_in(live.front, f"use {secret} " + "x" * 900)

    assert live.timeline == ["order", "steer"], "the board holds it before the seat does"
    (order,) = live.orders()
    assert receipt["seat_front"]["order"] == order["id"]
    assert order["front"] == live.front.key and order["ts"]
    assert secret not in order["text"] and order["text"].startswith("use ")
    assert len(order["text"]) == wl.MAX_EVENT_TEXT_CHARS
    (entry,) = live.entries
    assert (entry["actor"], entry["action"], entry["by"]) == ("person", "steer", live.slot.key)
    assert "item_id" not in entry, "a person's steer that names no item is the board's order"
    assert entry["artifacts"] == {"front": live.front.key}
    assert entry["event"] == order["text"] and entry["event_id"] == order["id"]
    assert secret not in json.dumps(entry)

    await live.type_in(live.front, "and a second one")
    assert [o["text"] for o in live.orders()][1:] == ["and a second one"]
    assert len(live.entries) == 2
    live.slot._pending_steers.clear()
    await live.finish()


@pytest.mark.asyncio
async def test_an_order_the_log_did_not_take_is_undone_and_the_message_still_goes(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    monkeypatch.setattr(crew_log_emit, "on_work_recorded", lambda *a, **k: False)
    live.release.set()

    receipt = await live.type_in(live.front, TEXT)
    await _settled(live.slot)

    assert receipt["seat_front"]["order"] is None and live.orders() == []
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_STARTED
    assert "holds no record of it" in live.front.messages[-1]["content"]


@pytest.mark.asyncio
async def test_a_rebuild_from_the_crew_log_restores_the_order_and_the_read_shows_it(
    monkeypatch,
) -> None:
    _real_units(monkeypatch)
    await _board()
    monkeypatch.setattr(routes, "_steer_unit", lambda *a, **k: "u-conductor")

    order, why = await order_routes.record_order(SimpleNamespace(), CONDUCTOR, "chat-front", TEXT)
    assert order is not None and why == ""
    again, _ = await order_routes.record_order(SimpleNamespace(), CONDUCTOR, "chat-front", "next")

    header = wl.read_conductor(CONDUCTOR)
    assert [o["text"] for o in header.orders] == [TEXT, "next"]
    read = await routes.api_work_ledger_get(_req("GET", "/api/work-ledger", sk=CONDUCTOR))
    shown = json.loads(read.text)["conductor"]["orders"]
    assert [o["id"] for o in shown] == [order["id"], again["id"]]

    # The cache loses its orders; the record still holds them.
    header.orders = []
    (wl.conductor_dir(CONDUCTOR) / "conductor.json").write_text(json.dumps(header.to_dict()))
    assert wl.read_conductor(CONDUCTOR).orders == []
    wl.rebuild_from_projection(CONDUCTOR)
    assert wl.read_conductor(CONDUCTOR).orders == [order, again]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["order", "steer"])
async def test_no_ledger_action_an_agent_can_call_writes_an_order(recorded, action: str) -> None:
    await _board()
    status, body = await _record(
        CONDUCTOR, {"action": action, "text": "forged", "order": {"text": "forged"}}
    )
    assert status == 400, body
    assert wl.read_conductor(CONDUCTOR).orders == []
    assert not any(data.get("action") == "steer" for _unit, data in recorded)


# ── the link removed: the front is an ordinary chat again ────────────────────


@pytest.mark.asyncio
async def test_with_the_link_removed_the_next_typed_message_is_the_fronts_own(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.release.set()
    off = await live.type_in(live.slot, "/front off")
    assert off["seat_front"]["refused"] is None and seat_front.recorded_front("chat-1") == ""

    receipt = await live.type_in(live.front, TEXT)
    await _settled(live.front)

    assert "seat_front" not in receipt
    assert live.front.messages[-1]["role"] != "notice"
    assert [prompt.endswith(TEXT) for prompt, _, _ in live.turns] == [True], "the front's turn"
    assert live.orders() == [] and live.entries == []
    assert not any(TEXT in str(m.get("content")) for m in live.slot.messages)
    assert live.slot._queue == [] and live.slot._pending_steers == []


@pytest.mark.asyncio
async def test_a_record_for_other_tabs_decides_nothing(tmp_path, monkeypatch) -> None:
    """A chat reopened under the front's key is not the chat the owner linked."""
    live = _Seat(tmp_path, monkeypatch)
    live.front._tab_id = "another-tab"
    live.release.set()

    receipt = await live.type_in(live.front, TEXT)
    await _settled(live.front)

    assert "seat_front" not in receipt and live.orders() == []
    assert not any(TEXT in str(m.get("content")) for m in live.slot.messages)


# ── C: who never gets it ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sender",
    ["another person", "an app", "a loopback caller", "a teammate", "agent origin", "a card"],
)
async def test_a_send_the_owner_did_not_type_is_the_fronts_own(
    tmp_path, monkeypatch, sender: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    live.state.owner_id = ""
    await live.open_with("wake")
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

    receipt = await live.type_in(live.front, TEXT, claims=claims, **body)
    await _settled(live.front)

    assert "seat_front" not in receipt, receipt
    assert live.orders() == [] and live.entries == [], "no order"
    assert not live.in_seat(TEXT), "nothing in the seat"
    assert not live.armed()
    assert not any(m.get("role") == "notice" for m in live.front.messages)
    live.release.set()
    await live.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["session", "cron", "queued copy"])
async def test_what_reaches_the_front_without_the_send_handler_stays_there(
    tmp_path, monkeypatch, sender: str
) -> None:
    """Another session's send, a cron's notice and a queued copy run later never pass
    the gate: only the handler's own decision that the owner typed forwards."""
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("wake")
    state, front = live.state, live.front
    if sender == "session":
        await session_deliver.deliver(
            state,
            front,
            TEXT,
            session_deliver.peer(steer=False, sender="dashboard:other"),
            admission=sc.containment_meta(state, front),
        )
    elif sender == "cron":
        await session_deliver.deliver(state, front, TEXT, session_deliver.cron("nightly"))
    else:
        chat_delivery.queue_for_next_turn(
            state,
            front,
            TEXT,
            directive_user_origin=True,
            directive_owner_origin=True,
            composer_send=True,
        )
        await _start_next_queued_turn(state, front)
    await _settled(front)

    assert live.orders() == [] and live.entries == []
    assert not any(TEXT in str(m.get("content")) for m in live.slot.messages)
    assert live.slot._queue == [] and live.slot._pending_steers == []
    assert not live.armed()
    live.release.set()
    await live.finish()


# ── B4: a restart between the order and the delivery ─────────────────────────


@pytest.mark.asyncio
async def test_a_restart_between_the_order_and_the_delivery_hands_it_back_once(
    tmp_path, monkeypatch
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("wake")
    seen: dict[str, list] = {}
    send = delivery._send_to_seat

    async def _restart_here(request, seat, front, body):
        seen["orders"] = live.orders()
        seen["on disk"] = [e["content"] for e in _a_restart_hands_back(seat)]
        return await send(request, seat, front, body)

    monkeypatch.setattr(delivery, "_send_to_seat", _restart_here)

    await live.type_in(live.front, TEXT)

    # At the restart: the order is on the board and the message is owed to the seat.
    assert [o["text"] for o in seen["orders"]] == [TEXT]
    assert seen["on disk"] == [TEXT], "once: not never"
    # After the delivery the seat's own record of the unread steer carries it.
    assert [e["content"] for e in _a_restart_hands_back(live.slot)] == [TEXT], "not twice"
    assert owner_steer.front_messages_held(live.slot) == {}
    live.slot._pending_steers.clear()
    await live.finish()


@pytest.mark.asyncio
async def test_the_seats_copy_carries_the_words_and_nothing_about_the_fronts_session(
    tmp_path, monkeypatch
) -> None:
    """The front's own send fields (a queue-not-steer choice, the revision its send is
    based on, its agent) would change how the seat takes the message. They stay behind,
    and the seat's copy always asks for a steer."""
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("wake")
    bodies: list[dict] = []
    send = delivery._send_to_seat

    async def _seen(request, seat, front, body):
        bodies.append(body)
        return await send(request, seat, front, body)

    monkeypatch.setattr(delivery, "_send_to_seat", _seen)

    receipt = await live.type_in(
        live.front, TEXT, steer=False, send_now=True, base_revision=7, meta={"sendId": "s-1"}
    )

    (body,) = bodies
    assert set(body) == {"slot", "steer", "message", "meta"}
    assert (body["slot"], body["steer"], body["message"]) == (live.slot.key, True, TEXT)
    assert body["meta"]["sendId"].startswith("front-"), "the delivery's own id, not the page's"
    assert receipt["seat_front"]["taken"] == delivery.TAKEN_CUT
    assert live.front.messages[0]["meta"]["sendId"] == "s-1", "the front's row keeps the page's"
    live.slot._pending_steers.clear()
    await live.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "raised"])
async def test_a_send_the_seat_does_not_take_becomes_the_owners_queued_message_there(
    tmp_path, monkeypatch, failure: str
) -> None:
    live = _Seat(tmp_path, monkeypatch)
    await live.open_with("wake")

    async def _not_taken(request, seat, front, body):
        if failure == "raised":
            raise RuntimeError("the seat's send path failed")
        return web.json_response(
            {"error": "This crew is paused.", "code": "crew_paused"}, status=409
        )

    monkeypatch.setattr(delivery, "_send_to_seat", _not_taken)

    receipt = await live.type_in(live.front, GO)

    assert receipt["seat_front"]["taken"] == delivery.TAKEN_HELD
    assert [o["text"] for o in live.orders()] == [GO]
    (entry,) = [item for item in live.slot._queue if item["content"] == GO]
    assert entry["_directive_owner_origin"] is True and entry["_directive_user_origin"] is True
    assert entry["meta"][delivery.FRONT_CHAT_META] == live.front.key
    assert [e["content"] for e in _a_restart_hands_back(live.slot)] == [GO], "on disk once"
    notice = live.front.messages[-1]["content"]
    assert notice.startswith("Not delivered to the seat yet")
    if failure == "refused":
        assert "This crew is paused." in notice
    # At the wake's end it runs in the seat as the owner's own turn.
    await live.finish()
    assert _runs_of(live, GO) == [1] and live.turns[1][1:] == (True, "")


def test_the_request_test_of_the_cut_is_the_one_the_front_asks() -> None:
    """One definition of "the owner typed this": the cut's claim reads it through
    ``owner_typed``, and the gate calls the same function."""
    import inspect

    assert "owner_typed(request, sent)" in inspect.getsource(rc.owner_cut_claim)
    assert "responsive_chat.owner_typed(request, typed)" in inspect.getsource(delivery.seat_gate)
    request = MagicMock(spec=web.Request)
    held = {"user": "local-app", "app": "", "internal_auth": True}
    request.get = lambda key, default=None: held.get(key, default)
    assert rc.owner_typed(request) is False, "a loopback caller"
    held["internal_auth"] = False
    assert rc.owner_typed(request, False) is False, "a card reply"


# ── D: no check-in in the front ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_check_in_is_armed_on_a_recorded_front(tmp_path, monkeypatch) -> None:
    live = _Seat(tmp_path, monkeypatch)
    service = MagicMock()

    with pytest.raises(MonitorUpdateConflict) as refused:
        await mutations.add(service, live.front.key, "check the board")

    assert str(refused.value) == seat_front.NO_CHECK_IN
    service._admit_mutation.assert_not_called()
    assert seat_front.is_front(live.slot.key) is False, "the seat keeps its patrol"
