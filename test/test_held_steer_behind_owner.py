"""A peer steer held for a tool boundary joins the queue when its turn ends.

It is text no person sent, so it lands behind the owner's waiting entries
(``after_owner_front``), like every other put-back: the owner's words run
first, in the order typed, then the held steer.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)
from test_owner_steer_delivered_again import GO, _Conductor
from test_typed_message_runs_alone import _make_app

from kiro_crew.dashboard import deferred_steer
from kiro_crew.dashboard import session_control as sc

HELD = "a peer's held steer"
CARD = "and this, when the turn is done"
LATER = "a later note"


async def _hold_a_peer_steer(live: _Conductor) -> None:
    """Another session steers *HELD* in and the turn's agent does not take it: the
    real send road holds it for a tool boundary this turn never reaches."""
    caller = live.state.get_or_create_slot("chat-2")
    live.agent.steer.side_effect = lambda text, *args, **kwargs: HELD not in text
    out = await sc.send_to_target(
        live.state, caller_session_key=_key(caller), target=live.slot.key, message=HELD, steer=True
    )
    assert out.get("pending_steer") is True, out
    assert [held.text.count(HELD) for held in live.slot._deferred_steers] == [1]


async def _queue_the_owners_card(live: _Conductor) -> None:
    async with TestClient(TestServer(_make_app(live.state))) as http:
        resp = await http.post(
            "/api/chat?ws=1", json={"message": CARD, "slot": live.slot.key, "steer": False}
        )
        assert resp.status == 200 and (await resp.json()).get("queued") is True


def _order(live: _Conductor) -> list[str]:
    """The turns after the first: the owner's card, the owner's steer, the held steer."""
    names = {CARD: "card", GO: "steer", HELD: "peer"}
    return [
        next(name for text, name in names.items() if text in turn[0]) for turn in live.turns[1:]
    ]


@pytest.mark.asyncio
async def test_the_owners_card_and_unread_steer_run_before_a_held_peer_steer(
    tmp_path, monkeypatch
) -> None:
    """The owner queues a card, a peer steer is held, and the owner's steer is never
    read. The turn ends: the card, then the steer, then the peer's note."""
    live = _Conductor(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _queue_the_owners_card(live)
    await _hold_a_peer_steer(live)
    assert (await live.type(GO)).get("steered") is True

    await live.finish()

    assert _order(live) == ["card", "steer", "peer"], [turn[0] for turn in live.turns]
    assert [mark for _, mark, _ in live.turns[1:]] == [True, True, False]
    assert live.slot.queue_depth == 0 and not live.slot._deferred_steers


@pytest.mark.asyncio
async def test_the_owners_waiting_message_runs_before_a_held_peer_steer(
    tmp_path, monkeypatch
) -> None:
    """The owner's message waits in the queue and a peer steer is held when the turn
    ends. Text no person sent does not run ahead of the owner's message."""
    live = _Conductor(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    await _queue_the_owners_card(live)

    await live.finish()

    assert _order(live) == ["card", "peer"], [turn[0] for turn in live.turns]
    assert [mark for _, mark, _ in live.turns[1:]] == [True, False]
    assert live.slot.queue_depth == 0 and not live.slot._deferred_steers


@pytest.mark.asyncio
async def test_a_held_steer_a_later_boundary_finds_lands_behind_the_owners_message(
    tmp_path, monkeypatch
) -> None:
    """The turn a steer was held for is over and nothing handed it on. The next
    tool boundary queues it at the head, and that head is behind the owner's
    waiting message too."""
    live = _Conductor(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    await _queue_the_owners_card(live)
    held = live.slot._deferred_steers[0]
    live.slot._turn_generation += 1

    assert await held.attempt(held) == deferred_steer.QUEUED
    deferred_steer._settle(live.slot, held, deferred_steer.QUEUED)

    assert [CARD in text for text in live.waiting()] == [True, False], live.waiting()
    assert HELD in live.waiting()[1]
    await live.finish()
    assert _order(live) == ["card", "peer"], [turn[0] for turn in live.turns]


@pytest.mark.asyncio
async def test_a_held_peer_steer_still_runs_ahead_of_a_note_queued_meanwhile(
    tmp_path, monkeypatch
) -> None:
    """With nothing of the owner's waiting, a held steer keeps the head: it runs
    before a peer's note that was queued while the turn ran."""
    live = _Conductor(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    caller = live.state.get_or_create_slot("chat-2")
    out = await sc.send_to_target(
        live.state, caller_session_key=_key(caller), target=live.slot.key, message=LATER
    )
    assert out.get("started") is False and out.get("steered") is False, out

    await live.finish()

    # One sender's notes run as one turn, in queue order.
    ran = "".join(turn[0] for turn in live.turns[1:])
    assert -1 < ran.find(HELD) < ran.find(LATER), live.turns
