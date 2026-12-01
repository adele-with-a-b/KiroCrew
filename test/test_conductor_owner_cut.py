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
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_owner_steer_delivered_again import BOUND, GO, _Conductor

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
from kiro_crew.dashboard.chat_utils import is_synthetic_recovery_item
from kiro_crew.dashboard.handlers.remote_dispatch_routes import owner_unverifiable_reason
from kiro_crew.dashboard.slot_queue_repository import _is_durable_queue_entry

#: What each opener's turn reads as its own text.
OPENER_TEXT = {"wake": "check the work ledger", "note": "a worker's note"}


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
async def test_a_restart_between_the_cut_and_the_rerun_runs_nothing_twice(
    tmp_path, monkeypatch
) -> None:
    """While the owner's turn runs, the opener waits behind it as the runner's retry,
    which no restart hands back (``_is_durable_queue_entry``): nothing of the cut turn
    is on disk to run a second time, and the owner's message has left the queue."""
    live = _Cut(tmp_path, monkeypatch)
    await live.open_with("wake")
    await live.type(GO)
    await live.grace_ends()
    await live.finish()

    assert live.queue_at_owner_turn == [(OPENER_TEXT["wake"], True, False)]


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
