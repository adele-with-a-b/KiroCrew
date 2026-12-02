"""In a Conductor chat the owner's typed message cuts a turn Crew started.

A patrol wake or another session's note opens a Conductor's turn and the owner types
"go". The message is steered in; when the turn has not read it within the grace
(``responsive_chat.STEER_GRACE_SECONDS``) the model turn is cancelled, the message
runs at once as the owner's own turn with the owner's mark, and the cut turn's opener
runs again after it, once. Pinned through the real ``api_chat`` handler, the real
running ``_run_chat`` turn, the real teardown and drain, and the real ``crew=`` gate
(``api_session_control_create``, which refuses ``crew_owner_unverifiable`` without the
owner's mark), with only the model, the cancel RPC and the peer crew stubbed.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)
from test_agent_rows_drain_as_one_turn import SENDERS, _queue_note
from test_owner_steer_delivered_again import BOUND, GO, _Conductor
from test_typed_message_runs_alone import _make_app

from kiro_crew import conductor_step, crew_mode
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_CANCELLED,
    AcpEvent,
)
from kiro_crew.dashboard import chat_delivery
from kiro_crew.dashboard import chat_delivery_owner_steer as owner_steer
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import is_synthetic_recovery_item
from kiro_crew.dashboard.handlers.remote_dispatch_routes import owner_unverifiable_reason
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_SEND_CHOSEN_KEY,
    _is_durable_queue_entry,
    durable_queue_entries,
    sanitize_restored_queue,
)
from kiro_crew.shared_crew import teammate_access

#: What each opener's turn reads as its own text.
OPENER_TEXT = {"wake": "check the work ledger", "note": "a worker's note"}


def _a_restart_hands_back(slot) -> list[dict]:
    """The queue a restart would restore now: the durable copy, read back as the restore reads it."""
    return sanitize_restored_queue(durable_queue_entries(owner_steer.durable_queue(slot)))


class _Clock:
    """The grace timer's clock: returns only when the test releases it."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.release = asyncio.Event()

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        await asyncio.wait_for(self.release.wait(), BOUND)


class _Cut(_Conductor):
    """A Conductor chat whose first turn is held open and ends cancelled when cut.

    The cancel RPC is the stub: it marks the first turn cut and lets its stream end
    with the harness's own ``cancelled`` completion, as a real cancel does.
    """

    def __init__(self, tmp_path, monkeypatch, *, conductor: bool = True) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.clock = _Clock()
        monkeypatch.setattr(rc, "_grace_sleep", self.clock)
        self.cut = False
        self.agent.awaiting_permission = False  # the mock agent asks for no permission
        self.queue_at_owner_turn: list[tuple[str, bool, bool]] = []
        # What a restart would hand back, read as each turn's model starts.
        self.on_disk: list[list[dict]] = []
        self.state.sessions.is_compacting = lambda key: False
        self.state.sessions.cancel_owned_turn = AsyncMock(side_effect=self._cancel)
        live = self
        if conductor:
            # The slot is a Conductor chat for the one rule that says so. Its stub
            # turns run no agent spec, so the agent is not set here; the rule itself
            # is read for real in the claim test below.
            monkeypatch.setattr(
                conductor_step, "is_conductor_slot", lambda slot, key="": slot is live.slot
            )

        async def _stream(message):
            slot = live.slot
            live.turns.append((message, slot._turn_owner_sent, owner_unverifiable_reason(slot)))
            live.on_disk.append(_a_restart_hands_back(slot))
            if len(live.turns) == 1:
                live.entered.set()
                await asyncio.wait_for(live.release.wait(), BOUND)
                if live.cut:
                    yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
                    return
            elif GO in message:
                live.queue_at_owner_turn = [
                    (
                        item["content"],
                        is_synthetic_recovery_item(item),
                        _is_durable_queue_entry(item),
                    )
                    for item in slot._queue
                ]
                live.crew_calls.append(await live.crew_create())
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
            yield AcpEvent(kind=EVENT_COMPLETE)

        provider = self.state.sessions.get_or_create.return_value[0]
        provider.stream = _stream
        provider.stream_command = _stream

    async def _cancel(self, key, owner, *, wait_ack_timeout=0.0):
        self.cut = True
        self.release.set()
        return "acked"

    async def grace_ends(self) -> None:
        """The grace runs out: its timer task, when one was armed, runs to its end."""
        grace = rc.turn_state(self.slot).grace
        self.clock.release.set()
        if grace is not None:
            await asyncio.wait_for(asyncio.gather(grace, return_exceptions=True), BOUND)

    def armed(self) -> bool:
        turn = rc.turn_state(self.slot)
        return turn.grace is not None or getattr(turn, "owner_cut", False)

    def texts(self) -> list[str]:
        return [prompt for prompt, _, _ in self.turns]


def _runs_of(live: _Cut, text: str) -> list[int]:
    """The indexes of the turns whose request is *text*: the prompt ends with it,
    behind whatever note the gateway leads the turn with."""
    return [i for i, prompt in enumerate(live.texts()) if prompt.endswith(text)]


# ── 1-3: cut after the grace, the owner's turn with the mark, the opener again once ──


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["wake", "note"])
async def test_an_unread_go_cuts_the_crew_started_turn_and_runs_as_the_owners_turn(
    tmp_path, monkeypatch, opener: str
) -> None:
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with(opener)
    owner_task = live.slot.task

    receipt = await live.type(GO)

    assert receipt.get("steered") is True, "steered first, as today"
    assert live.clock.delays in ([], [rc.STEER_GRACE_SECONDS])
    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    await live.grace_ends()
    assert live.clock.delays == [rc.STEER_GRACE_SECONDS], "the Bot road's own grace"
    live.state.sessions.cancel_owned_turn.assert_awaited_once()
    assert live.state.sessions.cancel_owned_turn.await_args.args[1] is owner_task

    await live.finish()

    # The owner's message runs next, once, as the owner's own turn: the real crew=
    # gate (remote_dispatch_routes.authorize_remote_dispatch) admits its call.
    assert _runs_of(live, GO) == [1], live.texts()
    assert live.turns[1][1:] == (True, ""), "with the owner's mark"
    assert [status for status, _ in live.crew_calls] == [200]
    # Then the cut turn's opener, once, and never as the owner's.
    assert _runs_of(live, OPENER_TEXT[opener]) == [0, 2], live.texts()
    assert live.turns[2][1] is False and live.turns[2][2] != "", "without the owner's mark"
    assert len(live.turns) == 3 and live.slot.queue_depth == 0
    assert len([m for m in live.slot.messages if m.get("content") == GO]) >= 1


@pytest.mark.asyncio
async def test_a_go_read_within_the_grace_cuts_nothing(tmp_path, monkeypatch) -> None:
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await live.type(GO)
    live.read(GO)

    await live.grace_ends()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    await live.finish()
    assert len(live.turns) == 1 and live.slot.queue_depth == 0, "nothing runs again"


@pytest.mark.asyncio
async def test_the_owners_turn_is_told_the_cut_work_comes_again_and_the_rerun_is_not(
    tmp_path, monkeypatch
) -> None:
    """The reference copy leads the owner's turn only, under the Conductor's own note."""
    seen: list[tuple[list, bool]] = []
    real = rc.prompt_context

    def spy(recovery, owner_cut=False):
        seen.append((list(recovery), owner_cut))
        return real(recovery, owner_cut)

    monkeypatch.setattr(rc, "prompt_context", spy)
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("note")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert len(live.turns) == 3
    assert [flag for _, flag in seen] == [True], "once, for the owner's turn alone"
    assert seen[0][0] == [
        {"role": "user", "content": OPENER_TEXT["note"]}
    ], "the reference is the paused work, without the owner's own unread message"
    owners, rerun = live.texts()[1], live.texts()[2]
    assert owners.startswith(rc.OWNER_CUT_GUIDANCE) and rc.RESPONSE_GUIDANCE not in owners
    assert rc.OWNER_CUT_GUIDANCE not in rerun and rc.RESPONSE_GUIDANCE not in rerun


@pytest.mark.asyncio
async def test_a_restart_between_the_cut_and_the_rerun_hands_the_opener_back_once(
    tmp_path, monkeypatch
) -> None:
    """While the owner's turn runs, the opener waits behind it and is on disk as one
    plain card (``OWNER_CUT_OPENER_KEY``): a restart then hands it back, with no kind,
    payload or origin mark, where before it was lost without a trace. Once its re-run
    starts it has left the queue and the disk, so nothing is there to run twice."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert live.queue_at_owner_turn == [(OPENER_TEXT["wake"], True, True)]
    at_first, at_owners, at_rerun = live.on_disk
    assert at_first == [] and at_rerun == [], "on disk only while it waits"
    (card,) = at_owners
    assert card["content"] == OPENER_TEXT["wake"]
    for key in ("kind", "payload", "_directive_owner_origin", "_directive_user_origin"):
        assert not card.get(key), key


@pytest.mark.asyncio
async def test_the_owners_message_restored_by_a_restart_is_never_cut_and_runs_once(
    tmp_path, monkeypatch
) -> None:
    """The owner's message waited through a restart and came back as a held card, with
    no mark of who sent it. The owner presses Send on it and, while it runs, types
    another. The restored turn is not cut: it runs once and whole, the new message
    runs after it, and no turn is told the owner did not send the first."""
    from kiro_crew.dashboard import chat_runner as cr

    live = _Cut(tmp_path, monkeypatch)
    waited = "the owner's message that waited through a restart"
    live.slot._queue[:] = sanitize_restored_queue(
        durable_queue_entries([{"id": "w1", "content": waited}])
    )
    live.slot._queue[0][RESTORED_SEND_CHOSEN_KEY] = True  # the owner's Send on the card
    assert await cr._start_next_queued_turn(live.state, live.slot) is True
    await asyncio.wait_for(live.entered.wait(), BOUND)

    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    assert _runs_of(live, waited) == [0] and _runs_of(live, GO) == [1], live.texts()
    assert len(live.turns) == 2 and live.slot.queue_depth == 0
    assert not any(rc.OWNER_CUT_GUIDANCE in text for text in live.texts())


@pytest.mark.asyncio
async def test_a_cancel_that_came_too_late_queues_nothing_again(tmp_path, monkeypatch) -> None:
    """The cancel went out but the turn finished on its own: its work is done once."""
    live = _Cut(tmp_path, monkeypatch)

    async def late(key, owner, *, wait_ack_timeout=0.0):
        live.release.set()  # the turn ends complete, not cancelled
        return "error"

    live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=late)
    await live.open_with("wake")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert _runs_of(live, OPENER_TEXT["wake"]) == [0], live.texts()
    assert _runs_of(live, GO) == [1] and len(live.turns) == 2


@pytest.mark.asyncio
async def test_a_stop_the_person_pressed_after_the_cut_keeps_the_opener_stopped(
    tmp_path, monkeypatch
) -> None:
    live = _Cut(tmp_path, monkeypatch)

    async def cancel_then_stop(key, owner, *, wait_ack_timeout=0.0):
        live.slot._stop_generation += 1  # a Stop pressed and already resolved
        return await live._cancel(key, owner)

    live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=cancel_then_stop)
    await live.open_with("wake")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert _runs_of(live, OPENER_TEXT["wake"]) == [0], "a Stop outranks the requeue"


# ── 4: only the model turn is cancelled ──


@pytest.mark.asyncio
async def test_the_cut_cancels_the_model_turn_and_no_tool_process(tmp_path, monkeypatch) -> None:
    """The one call the cut makes is the session manager's exact-owner turn cancel
    (``cancel_owned_turn``), which ends the model turn: no Stop, no reset, no kill."""
    live = _Cut(tmp_path, monkeypatch)
    sessions = live.state.sessions
    for name in ("stop_turn", "cancel", "reset", "destroy", "remove", "discard_conversation"):
        setattr(sessions, name, AsyncMock())
    await live.open_with("wake")
    await live.type(GO)
    await live.grace_ends()

    sessions.cancel_owned_turn.assert_awaited_once()
    assert sessions.cancel_owned_turn.await_args.kwargs == {
        "wait_ack_timeout": rc.CANCEL_ACK_SECONDS
    }
    for name in ("stop_turn", "cancel", "reset", "destroy", "remove", "discard_conversation"):
        getattr(sessions, name).assert_not_awaited()
    assert live.slot._stop_generation == 0 and live.slot._stop_state == "idle"
    await live.finish()


# ── 5, 6: a pending question and a compaction keep the turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_kind", ["approval", "question", "native_permission", "compaction"])
async def test_a_pending_question_or_a_compaction_keeps_the_turn(
    tmp_path, monkeypatch, wait_kind: str
) -> None:
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await live.type(GO)
    slot = live.slot
    if wait_kind == "approval":
        slot._approval_futures["call-1"] = asyncio.get_running_loop().create_future()
    elif wait_kind == "question":
        slot._question_pending["q-1"] = {"blocking": True}
    elif wait_kind == "native_permission":
        live.agent.awaiting_permission = True
    else:
        live.state.sessions.is_compacting = lambda key: True

    await live.grace_ends()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    assert slot._pending_steers == [GO], "the message waits in the turn, unread and whole"
    assert not slot.task.done()
    slot._approval_futures.clear()
    slot._question_pending.clear()
    live.agent.awaiting_permission = False
    await live.finish()
    assert _runs_of(live, GO) == [1], "and runs once when the turn ends, as the owner's"
    assert _runs_of(live, OPENER_TEXT["wake"]) == [0], "a turn that ended itself is not run again"


# ── 7: the owner's own turn ──


@pytest.mark.asyncio
@pytest.mark.parametrize("joined", [False, True])
async def test_the_owners_own_running_turn_is_never_cut(
    tmp_path, monkeypatch, joined: bool
) -> None:
    """Also once another session's steer joined it and ended its mark: still the owner's."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("owner")
    if joined:
        outcome = await session_deliver.deliver(
            live.state,
            live.slot,
            "a peer's steer",
            session_deliver.peer(steer=True, sender="dashboard:other"),
            admission=sc.containment_meta(live.state, live.slot),
        )
        assert outcome == session_deliver.DELIVERED_STEERED
        live.read("a peer's steer")
        assert live.slot._turn_owner_sent is False

    receipt = await live.type("and also this")

    assert receipt.get("steered") is True
    assert not live.armed()
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    live.slot._pending_steers.clear()  # the stubbed agent sends no consumed echo
    await live.finish()


# ── 8: nobody else, and no other chat ──


@pytest.mark.asyncio
async def test_a_plain_chat_only_steers(tmp_path, monkeypatch) -> None:
    live = _Cut(tmp_path, monkeypatch, conductor=False)
    await live.open_with("wake")

    assert (await live.type(GO)).get("steered") is True

    assert not live.armed()
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    live.read(GO)
    await live.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("sender", ["session", "channel", "wake"])
async def test_no_other_senders_steer_cuts_a_conductors_turn(
    tmp_path, monkeypatch, sender: str
) -> None:
    """Another session's steer, a channel person's steer and a loop's wake go through
    the same steer seam and arm nothing: only ``api_chat``'s composer branch does."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("note")
    admission = sc.containment_meta(live.state, live.slot)
    if sender == "session":
        outcome = await session_deliver.deliver(
            live.state,
            live.slot,
            "from a session",
            session_deliver.peer(steer=True, sender="dashboard:other"),
            admission=admission,
        )
        assert outcome == session_deliver.DELIVERED_STEERED
    elif sender == "wake":
        outcome = await session_deliver.deliver(
            live.state,
            live.slot,
            "[work-ledger wake] item=it_1 status=done",
            session_deliver.automation(1, "loop-1"),
            admission=admission,
        )
        assert outcome == session_deliver.DELIVERED_STEERED
    else:
        outcome = await chat_delivery.steer_into_running_turn(
            live.state,
            live.slot,
            "from a channel",
            user_origin=True,
            channel_origin=True,
            admission=admission,
        )
        assert outcome == chat_delivery.STEER_STEERED

    assert not live.armed()
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    assert live.slot._turn_owner_sent is False
    live.slot._pending_steers.clear()  # the stubbed agent sends no consumed echo
    await live.finish()
    assert all(mark is False for _, mark, _ in live.turns), "and none gains the owner's mark"


def _request(state, **claims) -> MagicMock:
    held = {"user": "local-app", "app": "", **claims}
    request = MagicMock(spec=web.Request)
    request.app = {"state": state}
    request.query = {"ws": "1"}
    request.get = lambda key, default=None: held.get(key, default)
    request.__contains__.side_effect = held.__contains__
    request.__getitem__.side_effect = held.__getitem__
    return request


@pytest.mark.asyncio
async def test_only_the_owners_own_request_into_a_conductor_chat_names_a_turn_to_cut(
    tmp_path, monkeypatch
) -> None:
    live = _Cut(tmp_path, monkeypatch, conductor=False)
    live.state.owner_id = ""
    await live.open_with("wake")
    slot, state = live.slot, live.state
    assert rc.owner_cut_claim(_request(state), slot) is None, "a plain chat"
    # The real rule: a chat whose own agent its Crew Mode stamp names.
    slot.agent = "lead"
    setattr(slot, crew_mode.STAMP_FIELD, "lead")

    owner, key, stop_generation = rc.owner_cut_claim(_request(state), slot)
    assert owner is slot.task and key == rc.effective_session_key(slot)
    assert stop_generation == slot._stop_generation

    # A person who is not the owner, an app, and a loopback caller (another session).
    for claims in ({"user": "someone-else"}, {"app": "other"}, {"internal_auth": True}):
        assert rc.owner_cut_claim(_request(state, **claims), slot) is None, claims

    def refused(**changes) -> bool:
        before = {name: getattr(slot, name) for name in changes}
        for name, value in changes.items():
            setattr(slot, name, value)
        try:
            return rc.owner_cut_claim(_request(state), slot) is None
        finally:
            for name, value in before.items():
                setattr(slot, name, value)

    assert refused(mode="member"), "a Bot chat keeps its own road"
    assert refused(_app="an-app")
    assert refused(linked_session_key="slack:C1:1.0")
    assert refused(executor="remote")
    assert refused(**{crew_mode.STAMP_FIELD: ""}), "a plain chat"
    assert refused(_turn_owner_sent=True)
    turn = rc.turn_state(slot)
    turn.crew_started = False
    assert rc.owner_cut_claim(_request(state), slot) is None, "a turn Crew did not start"
    turn.crew_started = True
    assert rc.owner_cut_claim(_request(state), slot) is not None

    live.release.set()
    await live.finish()
    assert rc.owner_cut_claim(_request(state), slot) is None, "no turn is running"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "crew_started"),
    [
        ({"_directive_patrol_wake": True}, True),
        ({}, True),
        ({"_directive_user_origin": True, "_directive_owner_origin": True}, False),
        ({"_directive_user_origin": True}, False),
        ({"_directive_channel_origin": True}, False),
        ({"_turn_actor": "subagent"}, False),
        ({"_turn_actor": "cron"}, True),
        # Restored from disk, which keeps no mark of who sent it: never cut.
        ({"_turn_provenance_restored": True}, False),
    ],
)
async def test_which_turns_crew_started(tmp_path, monkeypatch, kwargs, crew_started) -> None:
    """A wake, a note, a cron: Crew's. A person's turn and a completion: never cut."""
    from kiro_crew.dashboard import chat_runner as cr

    live = _Cut(tmp_path, monkeypatch)
    live.slot.task = asyncio.ensure_future(
        cr._run_chat(live.state, live.slot, "an opener", **kwargs)
    )
    await asyncio.wait_for(live.entered.wait(), BOUND)

    assert rc.turn_state(live.slot).crew_started is crew_started

    await live.finish()


def test_the_cut_is_armed_only_for_a_steer_still_unread() -> None:
    slot = SimpleNamespace(_pending_steers=[], _responsive=None)
    turn = rc.turn_state(slot)
    turn.owner = object()

    assert rc.arm_owner_cut(None, slot, None, GO) is False
    assert rc.arm_owner_cut(None, slot, (turn.owner, "key", 0), GO) is False, "already read"
    slot._pending_steers.append(GO)
    assert rc.arm_owner_cut(None, slot, (object(), "key", 0), GO) is False, "another turn"
    assert turn.owner_cut is False and turn.grace is None


def test_the_conductors_note_replaces_the_bot_guidance() -> None:
    recovery = [{"role": "nudge", "content": "check the work ledger"}]

    cut = rc.prompt_context(recovery, True)

    assert cut.startswith(rc.OWNER_CUT_GUIDANCE) and "Bot conversation" not in cut
    assert rc.prompt_context(recovery).startswith(rc.RESPONSE_GUIDANCE)
    assert owner_steer.AGAIN_NOTE not in cut


# ── The fix round: order, a cut that owes nothing, runs, a read message, a restart ──


class _Hold(_Cut):
    """As ``_Cut``, and every turn *held* names waits until it is cut or let go.

    A turn is named by the text its request ends with, or, for a turn that is not the
    owner's, by a text anywhere in it (an agent run's prompt ends with a marker).
    *begun*: the model starts to answer a held turn before it waits.
    """

    def __init__(self, tmp_path, monkeypatch, *held: str, begun: bool = False) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.held = held
        self.gate = asyncio.Event()
        self.waits = asyncio.Event()
        self.cut_now = False
        live = self

        async def _stream(message):
            slot = live.slot
            live.turns.append((message, slot._turn_owner_sent, owner_unverifiable_reason(slot)))
            if any(message.endswith(h) or (GO not in message and h in message) for h in live.held):
                if begun:
                    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="working")
                live.gate = asyncio.Event()
                live.entered.set()
                live.waits.set()
                await asyncio.wait_for(live.gate.wait(), BOUND)
                if live.cut_now:
                    live.cut_now = False
                    yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
                    return
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
            yield AcpEvent(kind=EVENT_COMPLETE)

        async def _cancel(key, owner, *, wait_ack_timeout=0.0):
            live.cut_now = True
            live.gate.set()
            return "acked"

        self.state.sessions.cancel_owned_turn = AsyncMock(side_effect=_cancel)
        provider = self.state.sessions.get_or_create.return_value[0]
        provider.stream = _stream
        provider.stream_command = _stream

    async def cut_with(self, text: str) -> None:
        """The owner types *text* into the held turn, which does not read it in the grace."""
        self.waits.clear()
        self.clock.release.clear()
        assert (await self.type(text)).get("steered") is True
        await self.grace_ends()

    async def next_hold(self) -> None:
        await asyncio.wait_for(self.waits.wait(), BOUND)

    async def let_go(self) -> None:
        """No turn is held any more; every queued turn runs to its end."""
        self.held = ()
        self.gate.set()
        await self.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("steer", [True, False])
async def test_a_message_typed_during_the_owners_turn_runs_before_the_opener(
    tmp_path, monkeypatch, steer: bool
) -> None:
    """The opener queued again is no retry that leads the queue: an entry of the owner's
    typed after it was queued, steered or queued, still runs first."""
    live = _Hold(tmp_path, monkeypatch, OPENER_TEXT["note"])
    await live.open_with("note")
    live.held = (GO,)
    await live.cut_with(GO)
    await live.next_hold()  # the owner's own turn runs, the opener waits behind it
    assert [item["content"] for item in live.slot._queue] == [OPENER_TEXT["note"]]
    second = GO + " And one more thing."

    async with TestClient(TestServer(_make_app(live.state))) as http:
        resp = await http.post(
            "/api/chat?ws=1", json={"message": second, "slot": live.slot.key, "steer": steer}
        )
        assert resp.status == 200

    await live.let_go()
    assert _runs_of(live, second) == [2], live.texts()
    assert _runs_of(live, OPENER_TEXT["note"]) == [0, 3], "the opener after both, once"
    assert [mark for _, mark, _ in live.turns] == [False, True, True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["late", "stop"])
async def test_a_cut_that_owes_nothing_hands_the_owners_turn_no_guidance_and_no_reference(
    tmp_path, monkeypatch, how: str
) -> None:
    """The cancel went out, and the turn landed anyway or a Stop came: the reference
    copy the cancel took is dropped, so no turn of the owner's is told that work is
    owed or shown what the turn did."""
    live = _Cut(tmp_path, monkeypatch)

    async def late(key, owner, *, wait_ack_timeout=0.0):
        live.release.set()  # the turn ends complete, not cancelled
        return "error"

    async def cancel_then_stop(key, owner, *, wait_ack_timeout=0.0):
        live.slot._stop_generation += 1  # a Stop pressed and already resolved
        return await live._cancel(key, owner)

    live.state.sessions.cancel_owned_turn = AsyncMock(
        side_effect=late if how == "late" else cancel_then_stop
    )
    await live.open_with("note")
    await live.type(GO)
    await live.grace_ends()
    assert rc.turn_state(live.slot).recovery, "the cancel took its reference copy"
    await live.finish()
    if not _runs_of(live, GO):  # a Stop keeps the queue: the owner sends it on
        live.slot._queue.clear()
        live.slot.task = asyncio.ensure_future(
            _run_chat(
                live.state,
                live.slot,
                GO,
                _directive_user_origin=True,
                _directive_owner_origin=True,
            )
        )
        await live.finish()

    assert rc.turn_state(live.slot).recovery == []
    (owners,) = [text for text, mark, _ in live.turns if mark]
    assert owners.endswith(GO)
    assert rc.RESPONSE_GUIDANCE not in owners and rc.OWNER_CUT_GUIDANCE not in owners
    assert OPENER_TEXT["note"] not in owners, "nor the cut turn's reference"


async def _a_run_of_two_notes(live: _Hold) -> tuple[str, str]:
    """Two workers' notes queue behind a wake's turn and drain as one run, which is held."""
    for sender in SENDERS[:2]:
        live.state.get_or_create_slot(sender)
    await live.open_with("wake")
    one = await _queue_note(live.state, live.slot, SENDERS[0], "report one")
    two = await _queue_note(live.state, live.slot, SENDERS[1], "report two")
    live.waits.clear()
    live.held = ("report two",)
    live.gate.set()
    await live.next_hold()
    assert one in live.texts()[1] and two in live.texts()[1], "one turn for both notes"
    return one, two


def _notes_told_not_delivered(live: _Hold) -> list[str]:
    return [
        row["content"]
        for sender in SENDERS[:2]
        for row in live.state.get_or_create_slot(sender).messages
        if "not delivered" in str(row.get("content"))
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("begun", [False, True])
async def test_a_cut_run_of_notes_runs_each_note_once_more(
    tmp_path, monkeypatch, begun: bool
) -> None:
    """Cut unread, the run goes back by its own rule; cut after the model began, the
    cut puts it back. Either way once: each note runs again in one turn after the
    owner's, and an unread run leaves the owner's turn no guidance and no reference."""
    live = _Hold(tmp_path, monkeypatch, OPENER_TEXT["wake"], begun=begun)
    one, two = await _a_run_of_two_notes(live)

    await live.cut_with(GO)
    await live.let_go()

    assert len(live.turns) == 4 and _runs_of(live, GO) == [2], live.texts()
    assert live.turns[2][1] is True and live.turns[3][1] is False
    rerun = live.texts()[3]
    assert (rerun.count(one), rerun.count(two)) == (1, 1), "both notes, once more each"
    assert live.slot.queue_depth == 0 and _notes_told_not_delivered(live) == []
    owners = live.texts()[2]
    assert rc.RESPONSE_GUIDANCE not in owners
    assert (rc.OWNER_CUT_GUIDANCE in owners) is begun


@pytest.mark.asyncio
@pytest.mark.parametrize("begun", [False, True])
async def test_a_run_of_notes_the_owner_cuts_twice_is_still_answered(
    tmp_path, monkeypatch, begun: bool
) -> None:
    """An owner's cut is not the run's one counted put-back: cut a second time, the
    notes go back again and are answered, and no sender is told "not delivered"."""
    live = _Hold(tmp_path, monkeypatch, OPENER_TEXT["wake"], begun=begun)
    one, two = await _a_run_of_two_notes(live)
    again = GO + " And again."

    await live.cut_with(GO)
    await live.next_hold()  # the run's second turn
    await live.cut_with(again)
    await live.let_go()

    assert _notes_told_not_delivered(live) == []
    assert _runs_of(live, GO) == [2] and _runs_of(live, again) == [4], live.texts()
    assert len(live.turns) == 6, "wake, run, go, run, again, run"
    last = live.texts()[5]
    assert (last.count(one), last.count(two)) == (1, 1) and live.slot.queue_depth == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["before the second message", "as the cancel goes out"])
async def test_a_message_the_cut_turn_had_read_runs_again_as_the_owners_turn(
    tmp_path, monkeypatch, read: str
) -> None:
    """The owner types A, the Crew-started turn reads it, and a later message B cuts
    the turn (or A itself is read between the grace's last check and the cancel). A is
    not lost: it runs again once, as the owner's own turn and ahead of B, under the
    delivered-again note and not under "leave its work to the paused turn"."""
    live = _Cut(tmp_path, monkeypatch)
    then = GO + " And then this."
    await live.open_with("wake")
    await live.type(GO)
    if read == "before the second message":
        live.read(GO)
        assert (await live.type(then)).get("steered") is True
    else:

        async def read_then_cut(key, owner, *, wait_ack_timeout=0.0):
            live.read(GO)
            return await live._cancel(key, owner)

        live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=read_then_cut)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()
    await live.finish()

    assert live.turns[1] == (owner_steer.AGAIN_NOTE + GO, True, ""), live.texts()
    after = 2
    if read == "before the second message":
        assert live.turns[2][:2] == (then, True), "then the message that cut, as typed"
        after = 3
    assert _runs_of(live, OPENER_TEXT["wake"]) == [0, after], "then the opener, once"
    assert len(live.turns) == after + 1 and live.slot.queue_depth == 0
    assert not any(rc.OWNER_CUT_GUIDANCE in text for text in live.texts())
    assert not any(rc.RESPONSE_GUIDANCE in text for text in live.texts())


@pytest.mark.asyncio
async def test_a_turn_after_the_cut_that_is_not_the_owners_gets_no_owner_guidance(
    tmp_path, monkeypatch
) -> None:
    """The owner takes the message back as the cut lands, so the turn after the cut is
    the opener's own re-run: it is not told "this turn is the owner's own"."""
    live = _Cut(tmp_path, monkeypatch)

    async def cut_and_take_back(key, owner, *, wait_ack_timeout=0.0):
        live.slot._pending_steers.clear()
        owner_steer.forget(live.slot, GO)
        return await live._cancel(key, owner)

    live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=cut_and_take_back)
    await live.open_with("note")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert _runs_of(live, OPENER_TEXT["note"]) == [0, 1] and len(live.turns) == 2
    rerun, mark, _ = live.turns[1]
    assert mark is False
    assert rc.OWNER_CUT_GUIDANCE not in rerun and rc.RESPONSE_GUIDANCE not in rerun


# ── A peer steer held for a tool boundary, a Stop in the hand-off, a teammate ──

#: Another session's steer the running turn cannot take now.
HELD = "a peer's held steer"
THEN = GO + " And then this."
WAITING = "and this, when the turn is done"


async def _hold_a_peer_steer(live: _Cut) -> None:
    """Another session steers *HELD* in and the turn does not take it: the real send
    road holds it for a tool boundary this turn never reaches, so the hand-off puts
    it at the queue's head, behind the owner's waiting entries
    (``deferred_steer.requeue_all``)."""
    caller = live.state.get_or_create_slot("chat-2")
    live.agent.steer.side_effect = lambda text, *args, **kwargs: HELD not in text
    out = await sc.send_to_target(
        live.state, caller_session_key=_key(caller), target=live.slot.key, message=HELD, steer=True
    )
    assert out.get("pending_steer") is True, out
    assert [held.text.count(HELD) for held in live.slot._deferred_steers] == [1]


def _order(live: _Cut) -> list[str]:
    """The turns after the first, by what each carries: A, an owner's message run
    again; U, an owner's message as typed; O, the opener; H, the held peer steer."""

    def name(text: str) -> str:
        if HELD in text:
            return "H"
        if text == owner_steer.AGAIN_NOTE + GO:
            return "A"
        return "U" if text.endswith((GO, THEN, WAITING)) else "O"

    return [name(text) for text in live.texts()[1:]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "order"),
    [
        ("read, then cut by a second message", ["A", "U", "O", "H"]),
        ("read as the cancel goes out", ["A", "O", "H"]),
        ("never read", ["U", "O", "H"]),
    ],
)
async def test_the_opener_runs_behind_the_owners_messages_and_ahead_of_a_held_peer_steer(
    tmp_path, monkeypatch, case: str, order: list[str]
) -> None:
    """A held peer steer joins the queue's head when the cut turn ends. The owner's
    messages still run first, in the order typed, then the opener, then the steer."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    await live.type(GO)
    if case == "read, then cut by a second message":
        live.read(GO)
        assert (await live.type(THEN)).get("steered") is True
    elif case == "read as the cancel goes out":

        async def read_then_cut(key, owner, *, wait_ack_timeout=0.0):
            live.read(GO)
            return await live._cancel(key, owner)

        live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=read_then_cut)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()

    await live.finish()

    assert _order(live) == order, live.texts()
    marks = [mark for _, mark, _ in live.turns[1:]]
    assert marks == [name in ("A", "U") for name in order], "the owner's mark on the owner's alone"
    assert _runs_of(live, OPENER_TEXT["wake"]) == [0, order.index("O") + 1], "the opener once"
    assert live.slot.queue_depth == 0 and not live.slot._deferred_steers


@pytest.mark.asyncio
async def test_two_held_steers_from_one_sender_run_after_the_opener_in_send_order(
    tmp_path, monkeypatch
) -> None:
    """One peer sends two steers the cut turn never takes, and the turn reads the
    owner's message as the cancel goes out, so that message is queued again before
    the steers join. Both steers run after it and the opener, in the order sent."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    caller = live.state.get_or_create_slot("chat-2")
    live.agent.steer.side_effect = lambda text, *args, **kwargs: HELD not in text
    first, second = HELD + ", the first", HELD + ", the second"
    for text in (first, second):
        out = await sc.send_to_target(
            live.state,
            caller_session_key=_key(caller),
            target=live.slot.key,
            message=text,
            steer=True,
        )
        assert out.get("pending_steer") is True, out
    await live.type(GO)

    async def read_then_cut(key, owner, *, wait_ack_timeout=0.0):
        live.read(GO)
        return await live._cancel(key, owner)

    live.state.sessions.cancel_owned_turn = AsyncMock(side_effect=read_then_cut)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()

    await live.finish()

    order = _order(live)
    assert order[:2] == ["A", "O"] and set(order[2:]) == {"H"}, live.texts()
    after = "\n".join(live.texts()[3:])
    assert -1 < after.find(first) < after.find(second), live.texts()
    assert live.slot.queue_depth == 0 and not live.slot._deferred_steers


@pytest.mark.asyncio
async def test_a_message_sent_while_held_steers_join_runs_after_the_one_that_cut(
    tmp_path, monkeypatch
) -> None:
    """The owner's first message cuts the turn. The cut turn's end awaits while a held
    peer steer joins the queue, and in that wait the owner sends a second message.
    The first runs before the second, as typed, then the opener, then the steer."""
    from kiro_crew.dashboard import deferred_steer

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    joined = deferred_steer.requeue_all
    sent: list[dict] = []

    async def join_then_the_owner_sends(state, slot):
        await joined(state, slot)
        sent.append(await live.type(THEN))

    monkeypatch.setattr(deferred_steer, "requeue_all", join_then_the_owner_sends)
    await live.type(GO)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()

    await live.finish()

    assert len(sent) == 1, "the second message came in the hand-off's wait"
    assert sent[0].get("queued") is True, "queued, not steered: the turn's prompt was over"
    assert _order(live) == ["U", "U", "O", "H"], live.texts()
    assert _runs_of(live, GO) == [1] and _runs_of(live, THEN) == [2], live.texts()


@pytest.mark.asyncio
async def test_a_message_sent_as_the_cut_turn_ends_runs_after_the_one_that_cut(
    tmp_path, monkeypatch
) -> None:
    """The owner's first message cuts the turn. Its prompt is over and its end has
    begun, before any wait, when the owner sends a second message: it is queued at
    once. The first runs before the second, as typed, then the opener."""
    from kiro_crew.dashboard import chat_runner as cr

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    settle = cr.settle_regenerate
    sent: list[dict] = []

    async def the_owner_sends_as_it_ends(state, slot):
        if not sent:
            sent.append(await live.type(THEN))
        await settle(state, slot)

    monkeypatch.setattr(cr, "settle_regenerate", the_owner_sends_as_it_ends)
    await live.type(GO)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()

    await live.finish()

    assert [receipt.get("queued") for receipt in sent] == [True], sent
    assert _runs_of(live, GO) == [1] and _runs_of(live, THEN) == [2], live.texts()
    assert _runs_of(live, OPENER_TEXT["wake"]) == [0, 3], live.texts()


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["as the cut turn ends", "while held steers join"])
async def test_a_restart_in_the_cut_turns_end_hands_back_the_owners_messages_in_order(
    tmp_path, monkeypatch, window: str
) -> None:
    """The owner's second message is queued in the cut turn's end, and the gateway
    stops right then: what it hands back has the message that cut first."""
    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.dashboard import deferred_steer

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    on_disk: list[list[str]] = []

    async def send_then_stop_here() -> None:
        assert (await live.type(THEN)).get("queued") is True
        on_disk.append([item["content"] for item in _a_restart_hands_back(live.slot)])

    if window == "as the cut turn ends":
        settle = cr.settle_regenerate

        async def at_the_end(state, slot):
            if not on_disk:
                await send_then_stop_here()
            await settle(state, slot)

        monkeypatch.setattr(cr, "settle_regenerate", at_the_end)
    else:
        await _hold_a_peer_steer(live)
        joined = deferred_steer.requeue_all

        async def in_the_wait(state, slot):
            await joined(state, slot)
            await send_then_stop_here()

        monkeypatch.setattr(deferred_steer, "requeue_all", in_the_wait)
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    (restored,) = on_disk
    assert [text for text in restored if text in (GO, THEN)] == [GO, THEN], restored


@pytest.mark.asyncio
async def test_a_result_queued_right_behind_a_message_sent_in_the_wait_runs_after_it(
    tmp_path, monkeypatch
) -> None:
    """In the cut turn's wait for a held steer, before it joins, the owner sends a
    second message and a sub-agent's result joins the queue right behind it. The
    result does not run ahead of the owner's messages: the one that cut, the second,
    then the result."""
    from kiro_crew.dashboard import deferred_steer
    from kiro_crew.dashboard.chat_utils_injected_rows import SUBAGENT_COMPLETION_KIND

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    joined = deferred_steer.requeue_all
    result = "a sub-agent's result"

    async def in_the_wait(state, slot):
        assert (await live.type(THEN)).get("queued") is True
        slot.queue_append(result, kind=SUBAGENT_COMPLETION_KIND)
        await joined(state, slot)

    monkeypatch.setattr(deferred_steer, "requeue_all", in_the_wait)
    provider = live.state.sessions.get_or_create.return_value[0]
    stream, waiting = provider.stream, []

    async def watching(message):
        waiting.append([item["content"] for item in live.slot._queue])
        async for event in stream(message):
            yield event

    provider.stream = provider.stream_command = watching
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert live.texts()[1].endswith(GO), live.texts()
    # The queue as the owner's first message starts its turn: the second, then the result.
    assert [text for text in waiting[0] if text in (THEN, result)] == [THEN, result], waiting


#: A steer the owner sends and then takes back.
TAKEN_BACK = "this, which the owner takes back"


async def _take_back(live: _Cut, action: str) -> None:
    """The owner steers *TAKEN_BACK* into the running turn, which does not read it,
    then presses Unsend or Edit on it. The harness takes the clear and never reports
    the drop, so the turn's end settles the take-back."""
    from kiro_crew.dashboard import steer_retract
    from kiro_crew.dashboard.chat_delivery import find_written_steer_row

    live.agent.supports_steer_retract = True
    live.agent.clear_pending_steers = AsyncMock(return_value=True)
    assert (await live.type(TAKEN_BACK)).get("steered") is True
    mid = find_written_steer_row(live.slot, TAKEN_BACK)["meta"]["mid"]
    answer = await steer_retract.begin(live.state, live.slot, mid, action)
    assert answer == steer_retract.RETRACT_ACCEPTED


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["unsend", "edit"])
@pytest.mark.parametrize("then", ["a cut", "a refused call"])
async def test_a_steer_the_owner_took_back_never_runs_again(
    tmp_path, monkeypatch, then: str, action: str
) -> None:
    """The owner steers a message into a turn Crew started and takes it back; the
    harness reports it dropped. Then the owner's next message cuts the turn, or a call
    in it is refused for want of the owner's rights: either owes the owner's read
    steers a second run, and the one taken back is none of them."""
    from kiro_crew.dashboard import steer_retract

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _take_back(live, action)
    await steer_retract.on_dropped(live.state, live.slot)
    assert TAKEN_BACK not in live.slot._pending_steers
    if then == "a cut":
        assert (await live.type(GO)).get("steered") is True
        await live.grace_ends()
        live.state.sessions.cancel_owned_turn.assert_awaited_once()
    else:
        status, _ = await live.crew_create()
        assert status == 403
    await live.finish()

    assert not any(TAKEN_BACK in text for text in live.texts()[1:]), live.texts()
    if then == "a cut":
        assert _runs_of(live, GO) == [1], "the message that cut runs as the owner's turn"
    assert live.slot.queue_depth == 0


async def _take_back_the_copy(live: _Cut, receipt: dict, action: str) -> None:
    """The owner takes back an identical second copy of a message: Unsend or Edit on
    its steer row when it was steered, or its card's cancel when it was queued (both
    hand the text back to the composer, so it never runs)."""
    from aiohttp import web

    from kiro_crew.dashboard import steer_retract
    from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_cancel
    from kiro_crew.dashboard.chat_delivery import find_written_steer_row

    if receipt.get("steered"):
        mid = find_written_steer_row(live.slot, GO)["meta"]["mid"]
        answer = await steer_retract.begin(live.state, live.slot, mid, action)
        assert answer == steer_retract.RETRACT_ACCEPTED
        await steer_retract.on_dropped(live.state, live.slot)
        return
    app = web.Application()
    app["state"] = live.state
    app.router.add_delete("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_cancel)
    async with TestClient(TestServer(app)) as http:
        resp = await http.delete(f"/api/chat/slots/{live.slot.key}/queue/{receipt['queue_id']}")
        assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["unsend", "edit"])
@pytest.mark.parametrize("then", ["a cut", "a refused call"])
async def test_taking_back_an_identical_copy_keeps_the_first_messages_second_run(
    tmp_path, monkeypatch, then: str, action: str
) -> None:
    """The turn reads the owner's message. The owner sends the same text again and
    takes that copy back. Then the turn is cut, or a call in it is refused for want
    of the owner's rights: the first message runs again exactly once, the copy never."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    live.agent.supports_steer_retract = True
    live.agent.clear_pending_steers = AsyncMock(return_value=True)
    assert (await live.type(GO)).get("steered") is True
    live.read(GO)
    await _take_back_the_copy(live, await live.type(GO), action)
    if then == "a cut":
        assert (await live.type(THEN)).get("steered") is True
        await live.grace_ends()
        live.state.sessions.cancel_owned_turn.assert_awaited_once()
        expected = ["A", "U", "O"]
    else:
        status, _ = await live.crew_create()
        assert status == 403
        expected = ["A"]
    await live.finish()

    assert _order(live) == expected, live.texts()
    assert live.slot.queue_depth == 0


@pytest.mark.asyncio
async def test_after_a_take_back_the_owners_next_messages_run_in_the_order_sent(
    tmp_path, monkeypatch
) -> None:
    """A take-back settles at a turn's end. As the next turn, a note, starts, the owner
    sends a message (queued: that turn has no prompt yet), then a later one into
    that turn, which it does not read. The first runs before the later one."""
    from test_typed_message_runs_alone import _note

    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _take_back(live, "unsend")
    await _note(live.state, live.slot, "a worker's note")
    first, later = "the owner's message as the note starts", "and a later one"
    provider = live.state.sessions.get_or_create.return_value[0]
    stream, sent = provider.stream, []

    async def the_note_starts(message):
        if not sent:
            live.agent.has_active_turn = lambda: False
            sent.append(await live.type(first))
            live.agent.has_active_turn = lambda: True
            sent.append(await live.type(later))
        async for event in stream(message):
            yield event

    provider.stream = provider.stream_command = the_note_starts
    await live.finish()

    assert [receipt.get("queued") for receipt in sent] == [True, None], sent
    assert sent[1].get("steered") is True, sent
    ran = [next(n for n, t in enumerate(live.texts()) if t.endswith(x)) for x in (first, later)]
    assert ran[0] < ran[1], live.texts()
    assert not any(TAKEN_BACK in text for text in live.texts()[1:]), live.texts()


@pytest.mark.asyncio
async def test_the_owners_waiting_message_runs_before_a_held_peer_steer(
    tmp_path, monkeypatch
) -> None:
    """No cut: the owner's message waits in the queue and a peer steer is held when
    the turn ends. Text no person sent does not run ahead of the owner's message."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await _hold_a_peer_steer(live)
    async with TestClient(TestServer(_make_app(live.state))) as http:
        resp = await http.post(
            "/api/chat?ws=1", json={"message": WAITING, "slot": live.slot.key, "steer": False}
        )
        assert resp.status == 200 and (await resp.json()).get("queued") is True

    await live.finish()

    live.state.sessions.cancel_owned_turn.assert_not_awaited()
    assert _order(live) == ["U", "H"], live.texts()
    assert [mark for _, mark, _ in live.turns[1:]] == [True, False]
    assert live.slot.queue_depth == 0


@pytest.mark.asyncio
async def test_a_stop_pressed_while_held_steers_join_the_queue_keeps_the_opener_stopped(
    tmp_path, monkeypatch
) -> None:
    """The hand-off awaits while a held steer joins the queue. A Stop pressed in that
    wait outranks the cut: the opener is not queued, and no turn is handed its
    reference or told that its work comes again."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("note")
    await _hold_a_peer_steer(live)
    (held,) = live.slot._deferred_steers
    joins = held.to_queue

    async def stop_then_join(*args, **kwargs):
        live.slot._stop_generation += 1  # a Stop pressed and already resolved
        return await joins(*args, **kwargs)

    held.to_queue = stop_then_join
    await live.type(GO)
    await live.grace_ends()
    live.state.sessions.cancel_owned_turn.assert_awaited_once()
    assert rc.turn_state(live.slot).recovery, "the cancel took its reference copy"

    await live.finish()

    assert live.slot._stop_generation == 1, "the Stop came in the hand-off's wait"
    assert _runs_of(live, OPENER_TEXT["note"]) == [0], live.texts()
    assert OPENER_TEXT["note"] not in [item["content"] for item in live.slot._queue]
    assert rc.turn_state(live.slot).recovery == []
    assert not any(rc.OWNER_CUT_GUIDANCE in text for text in live.texts())


@pytest.mark.asyncio
async def test_a_shared_crew_teammates_message_names_no_turn_to_cut(tmp_path, monkeypatch) -> None:
    """The owner gate admits a Shared Crew teammate; the cut asks for the machine
    owner alone. And a send the send path does not count as the owner's typed
    message (a card reply) names no turn either."""
    live = _Cut(tmp_path, monkeypatch)
    live.state.owner_id = ""
    await live.open_with("wake")
    monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda request: True)
    teammate = _request(live.state, user="a-teammate")

    assert is_owner_dashboard_request(teammate), "the owner gate admits the teammate"
    assert rc.owner_cut_claim(teammate, live.slot) is None
    assert rc.owner_cut_claim(_request(live.state), live.slot, False) is None, "not typed"
    assert rc.owner_cut_claim(_request(live.state), live.slot) is not None, "the machine owner"

    live.release.set()
    await live.finish()
