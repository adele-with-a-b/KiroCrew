"""A Continue holds the owner mark of the turn it resumes; no recovery holds a patrol mark.

A turn's owner and patrol marks end with it (``queue_cycle._end_turn_tail``), so a
Continue queued after that held neither, and ``crew=`` refused the call the
interrupted owner's turn itself could make. The ended turn's standing is now kept in
process memory (``dashboard.ended_turn_standing``) and a Continue holds its owner
mark, narrowed by who pressed. Pinned through the real runner, the real queue drain,
the real Continue, slot repair, Resume all and Stop routes and the real gate arms of
``remote_dispatch_routes``; only the model, the loop store and the trust record are
stubbed:

* a Continue of a patrol wake that failed (the button, slot repair, the usage-limit
  reset, Resume all, Pause all's Resume) and the runner's own retry of one hold no
  patrol mark: the patrol arm refuses and no owner-dispatch record is written, as on
  the base; the next patrol wake can dispatch;
* the owner's Continue of the owner's own turn holds the owner mark, by every road
  that passes the presser's identity: the button, slot repair, the usage-limit
  reset, Resume all, and Pause all's Resume of a turn the pause's dispatch gate ended;
* nothing carries from another session's ``session_continue``, a channel's Resume, a
  dashboard login that is not the owner's, the boot resume, a peer's
  ``session_send`` turn (its Continue stays user-sent, so the granted-turns arm
  refuses it as before), a wake a peer's steer joined, a turn that finished, a hard
  Stop, a channel turn on the tab, a cron run on its tab or a restart.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import weakref
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_acp_tool_identity import _stub_state

from kiro_crew import autonudge_selfarm, conductor_patrol
from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import limit_continue
from kiro_crew.dashboard import remote_dispatch_headroom as headroom
from kiro_crew.dashboard.chat_resume_all import _claims, _new_outcome, _resume_candidates
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew

#: A dashboard login that is not the owner's and holds no teammate grant: the kind
#: a messaging channel mints for its users.
_NOT_THE_OWNER = "slack-U0001"


@dataclasses.dataclass(frozen=True)
class _Seen:
    """What one turn held while its prompt streamed, and what each arm said."""

    user: bool
    owner: bool
    patrol: bool
    patrol_arm: bool
    owner_arm: bool
    granted_arm: bool


@dataclasses.dataclass
class _Patrol:
    """The slot's loop and the owner-dispatch record, as the fire and the arms read them."""

    loop: Any
    recorded: set[str]
    #: Loop ids an owner-dispatch record was written for, in order.
    written: list[str]


@pytest.fixture
def arms(monkeypatch) -> _Patrol:
    """The patrol-wake and granted-turns settings on, and the fixed patrol the record names."""
    value = dataclasses.replace(
        headroom._DISABLED, enabled=True, patrol_wake=True, granted_turns=True
    )
    monkeypatch.setattr(headroom, "remote_dispatch_settings", lambda: value)
    patrol = _Patrol(MagicMock(id="loop-1", slot_key="chat-1", active=True), {"loop-1"}, [])
    monkeypatch.setattr(
        conductor_patrol,
        "_loop_on",
        lambda _state, _key: (None, patrol.loop, "chat-1" if patrol.loop is not None else None),
    )
    monkeypatch.setattr(conductor_patrol, "is_fixed_patrol_payload", lambda _loop: True)
    monkeypatch.setattr(
        autonudge_selfarm,
        "is_recorded_owner_patrol",
        lambda loop_id, _slot: str(loop_id) in patrol.recorded,
    )
    monkeypatch.setattr(
        autonudge_selfarm,
        "record_owner_patrol",
        lambda loop_id, _slot, **_kw: patrol.written.append(str(loop_id)),
    )
    return patrol


def _chat(tmp_path, seen: list[_Seen], *, first=None, name: str = "chat-1"):
    """A slot whose model records each turn's marks, and tries the owner-dispatch
    record write a ``crew=`` call makes; *first* runs inside turn one."""
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot(name)
    slot._titled = True

    async def _stream(_msg):
        seen.append(
            _Seen(
                user=slot._turn_user_sent,
                owner=slot._turn_owner_sent,
                patrol=slot._turn_patrol_wake,
                patrol_arm=await crew._patrol_wake_admitted(slot),
                owner_arm=crew.owner_unverifiable_reason(slot) == "",
                granted_arm=await crew._granted_turn_admitted(state, slot, slot.key),
            )
        )
        await conductor_patrol.record_crew_call(state, slot.key)
        if first is not None and len(seen) == 1:
            ran = first(slot)
            if inspect.isawaitable(ran):
                await ran
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.reset = AsyncMock()
    state.sessions.stop_turn = AsyncMock(return_value="stopping")
    state.sessions.is_compacting = MagicMock(return_value=False)
    return state, slot


async def _settled(slot) -> None:
    """Wait for every turn the slot started to end."""
    while (task := slot.task) is not None and not task.done():
        await asyncio.wait_for(task, 30)


async def _patrol_wake(state, slot) -> None:
    """The loop fire's patrol wake of loop-1 (``nudge_dashboard_fire``)."""
    await cr._run_chat(
        state,
        slot,
        "patrol",
        _directive_self_wake=True,
        _directive_loop_id="loop-1",
        _directive_loop_gen=1,
        _directive_patrol_wake=True,
    )


async def _wake(state, slot) -> None:
    """The patrol wake, which then failed."""
    await _patrol_wake(state, slot)
    slot.append("error", "the model call failed", "msg msg-err")


async def _owners_turn(state, slot) -> None:
    """The owner's own message (``chat_send``), whose turn then failed."""
    await cr._run_chat(
        state,
        slot,
        "read the other crew",
        _directive_user_origin=True,
        _directive_owner_origin=True,
    )
    slot.append("error", "the model call failed", "msg msg-err")


async def _peers_turn(state, slot) -> None:
    """Another session's ``session_send`` note, whose turn then failed."""
    await cr._run_chat(state, slot, "a note from another chat", _directive_user_origin=False)
    slot.append("error", "the model call failed", "msg msg-err")


def _request(state, slot, path: str, user: str) -> web.Request:
    """A dashboard press on *slot* by the login *user*."""
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "POST", f"/api/chat/slots/{slot.key}/{path}", match_info={"slot": slot.key}, app=app
    )
    request["app"] = ""
    request["user"] = user
    return request


async def _continue_by(state, slot, user: str) -> None:
    response = await ch.api_chat_slot_continue(_request(state, slot, "continue", user))
    assert response.status == 200, response.text


async def _repair_by(state, slot, user: str) -> None:
    async def _reloaded(*_a, **_k):
        # The reload's teardown and the transcript repair are their own tests'.
        return web.json_response({"ok": True})

    with patch.object(ch, "reload_slot_session", _reloaded):
        response = await ch.api_chat_slot_repair_images(
            _request(state, slot, "repair-images", user)
        )
    assert response.status == 200, response.text


async def _button(state, slot) -> None:
    """The owner presses Continue (``api_chat_slot_continue``)."""
    await _continue_by(state, slot, "local-app")


async def _slot_repair(state, slot) -> None:
    """The owner presses the image-repair Continue (``api_chat_slot_repair_images``)."""
    await _repair_by(state, slot, "local-app")


async def _another_logins_button(state, slot) -> None:
    await _continue_by(state, slot, _NOT_THE_OWNER)


async def _another_logins_slot_repair(state, slot) -> None:
    await _repair_by(state, slot, _NOT_THE_OWNER)


async def _usage_limit_reset(state, slot) -> None:
    """The wait the owner armed on a usage-limit card runs out (``limit_continue``)."""
    armed = limit_continue._Armed(
        key=slot.key,
        slot=weakref.ref(slot),
        reset_at=0.0,
        turns=slot._turns_started,
        resume_at=0.0,
        loop=asyncio.get_running_loop(),
    )
    with patch.object(limit_continue, "_may_continue", lambda *_a: True):
        await limit_continue._continue(state, armed)
    assert armed.queued is True


async def _resume_all(state, slot) -> None:
    """The owner's Resume all (``api_chat_slots_resume_all`` hands ``_claims`` on)."""
    outcome = _new_outcome(1, "run-1")
    claims = _claims(_request(state, slot, "resume-all", "local-app"))
    await _resume_candidates(state, [(slot.key, slot)], claims, outcome)
    assert outcome["resumed"] == [slot.key], outcome


async def _boot_resume(state, slot) -> None:
    """The resume after a restart (``restart_resume``): no person pressed."""
    outcome = _new_outcome(1, "run-1")
    await _resume_candidates(state, [(slot.key, slot)], {"app": ""}, outcome)
    assert outcome["resumed"] == [slot.key], outcome


async def _pause_all_resume(state, slot) -> None:
    """Pause all's owner-gated Resume hands the member back (``crew_pause._hand_back``)."""
    from kiro_crew.dashboard.handlers.crew_pause import _hand_back

    assert await _hand_back(state, slot.key) == "continued"


def _refused(seen: _Seen) -> bool:
    """No mark, and every arm refuses."""
    return not (seen.owner or seen.patrol or seen.patrol_arm or seen.owner_arm or seen.granted_arm)


# ── no recovery holds a patrol mark ──────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "press", [_button, _slot_repair, _usage_limit_reset, _resume_all, _pause_all_resume]
)
async def test_no_continue_of_a_patrol_wake_holds_the_patrol_mark(tmp_path, arms, press) -> None:
    """The wake passed the patrol arm; the owner's Continue of it, by every road, is the
    person's press as on the base: the patrol arm refuses and no record is written."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await _wake(state, slot)
    await press(state, slot)
    await _settled(slot)
    wake, recovery = seen
    assert wake.patrol and wake.patrol_arm
    assert recovery.patrol is False and recovery.patrol_arm is False, "the patrol arm refuses"
    assert arms.written == ["loop-1"], "the Continue wrote no owner-dispatch record"
    assert recovery.user is True, "the person's press, as on the base"
    assert _refused(recovery), recovery


@pytest.mark.asyncio
async def test_the_runners_own_retry_of_a_patrol_wake_holds_no_patrol_mark(tmp_path, arms):
    """A transient death queues ``_queue_recovery``; the retry runs without the mark."""
    from kiro_crew.acp.transport_errors import AcpProcessDied

    seen: list[_Seen] = []

    def _die(_slot) -> None:
        raise AcpProcessDied("kiro-cli exited")

    state, slot = _chat(tmp_path, seen, first=_die)
    with patch.object(cr, "_recovery_delay", new_callable=AsyncMock):
        await _patrol_wake(state, slot)
        await _settled(slot)
    wake, retry = seen
    assert wake.patrol and wake.patrol_arm
    assert retry.patrol is False and retry.patrol_arm is False, "the patrol arm refuses"
    assert arms.written == ["loop-1"], "the retry wrote no owner-dispatch record"
    assert retry.owner is False and retry.owner_arm is False


# ── what carries: the owner mark ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("press", [_button, _slot_repair, _usage_limit_reset, _resume_all])
async def test_the_owners_continue_of_the_owners_turn_holds_the_owner_mark(tmp_path, arms, press):
    """Every road the owner presses passes the presser's identity (``presser_owner``)."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await _owners_turn(state, slot)
    await press(state, slot)
    await _settled(slot)
    turn, recovery = seen
    assert turn.owner and turn.owner_arm
    assert recovery.owner is True and recovery.owner_arm is True, "crew= passes the owner arm"
    assert recovery.user is True and recovery.patrol is False


@pytest.fixture
def paused(tmp_path, monkeypatch):
    """This test's own Pause all record (``kiro_crew.crew_pause``), empty."""
    from kiro_crew import crew_pause

    path = tmp_path / "work-ledger" / "crew-pause.json"
    monkeypatch.setattr(crew_pause, "_path", lambda: path)
    monkeypatch.setattr(crew_pause, "_loaded_from", None)
    monkeypatch.setattr(crew_pause, "_records", {})
    monkeypatch.setattr(crew_pause, "_stored", {})
    monkeypatch.setattr(crew_pause, "_memory_only", {})
    monkeypatch.setattr(crew_pause, "_continuing", set())
    monkeypatch.setattr(crew_pause, "_resuming", {})
    monkeypatch.setattr(crew_pause, "_unsaved", False)
    return crew_pause


@pytest.mark.asyncio
async def test_pause_alls_resume_of_the_owners_turn_the_pause_held_holds_the_owner_mark(
    tmp_path, arms, paused
) -> None:
    """The owner's own turn (a Regenerate, an Edit & Resend) reaches a member Pause all
    holds: the dispatch gate ends it before the model, owed to Resume all
    (``crew_pause.owe_turn``), with no Stop card. Pause all's Resume is the owner's
    press, so its Continue holds the owner mark."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    paused.pause("chat-root", [slot.key], [])
    # The route writes the turn's own row before it dispatches the turn.
    slot.append("user", "read the other crew", "msg msg-u")
    await cr._run_chat(
        state,
        slot,
        "read the other crew",
        _directive_user_origin=True,
        _directive_owner_origin=True,
    )
    assert seen == [], "the pause's dispatch gate ended the turn"
    assert paused.record("chat-root")["stopped"] == [slot.key]
    paused.resume("chat-root")
    await _pause_all_resume(state, slot)
    await _settled(slot)
    (recovery,) = seen
    assert recovery.owner is True and recovery.owner_arm is True, "crew= passes the owner arm"
    assert recovery.user is True and recovery.patrol is False


# ── what never carries ───────────────────────────────────────────────────────


async def _session_continue(state, slot) -> None:
    """Another session's ``session_continue`` (``turn_control.continue_target``)."""
    await ch.continue_slot_turn(state, slot, directive_user_origin=False, via="session_control")


async def _channel_resume(state, slot) -> None:
    """A code channel's Resume (``code_channels.resume``)."""
    await ch.continue_slot_turn(
        state, slot, directive_user_origin=False, directive_channel_origin=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_wake, _owners_turn], ids=["patrol wake", "owner's turn"])
@pytest.mark.parametrize("press", [_session_continue, _channel_resume])
async def test_a_continue_no_person_pressed_holds_no_mark(tmp_path, arms, turn, press) -> None:
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await turn(state, slot)
    await press(state, slot)
    await _settled(slot)
    _first, recovery = seen
    assert (recovery.user, recovery.owner, recovery.patrol) == (False, False, False)
    assert not (recovery.owner_arm or recovery.patrol_arm)


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_wake, _owners_turn], ids=["patrol wake", "owner's turn"])
@pytest.mark.parametrize("press", [_another_logins_button, _another_logins_slot_repair])
async def test_another_dashboard_logins_continue_holds_no_mark(tmp_path, arms, turn, press):
    """The press is user-sent as on the tip, and nothing of the owner's standing carries."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await turn(state, slot)
    await press(state, slot)
    await _settled(slot)
    _first, recovery = seen
    assert recovery.user is True, "the presser's user origin, as on the tip"
    assert _refused(recovery), recovery
    assert arms.written == ["loop-1"], "only the turn's own record, none from the press"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_wake, _owners_turn], ids=["patrol wake", "owner's turn"])
async def test_the_boot_resume_holds_no_mark(tmp_path, arms, turn) -> None:
    """Resume all reached from the boot path: no person pressed, so its claims pass no
    presser identity and not even the owner's own turn holds the owner mark."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await turn(state, slot)
    await _boot_resume(state, slot)
    await _settled(slot)
    _first, recovery = seen
    assert recovery.patrol is False and recovery.patrol_arm is False
    assert recovery.owner is False and recovery.owner_arm is False


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_patrol_wake, _owners_turn], ids=["patrol wake", "owner's turn"])
async def test_a_continue_of_a_turn_that_finished_holds_no_mark(tmp_path, arms, turn):
    """Only a turn that failed is resumed with its standing: a finished one is carried on."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    if turn is _owners_turn:
        await cr._run_chat(
            state,
            slot,
            "read the other crew",
            _directive_user_origin=True,
            _directive_owner_origin=True,
        )
    else:
        await turn(state, slot)
    await _button(state, slot)
    await _settled(slot)
    _first, recovery = seen
    assert recovery.user is True
    assert (recovery.owner, recovery.patrol) == (False, False)
    assert not (recovery.owner_arm or recovery.patrol_arm)


async def _hard_stop(state, slot) -> None:
    """The person's Stop, then the second press that escalates to the hard kill."""
    await ch.stop_slot_turn(state, slot)
    assert slot._stop_state == "soft_pending"
    await ch.stop_slot_turn(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["patrol wake", "owner's turn"])
async def test_after_a_hard_stop_the_continue_holds_no_mark(tmp_path, arms, opener) -> None:
    """Through the real Stop escalation (``stop_slot_turn``), then the Continue button.
    The kill forfeits the turn's standing before its exit can keep it. (The Stop card
    also makes the transcript read as ended on purpose, so the Continue's own
    interrupted check refuses the carry a second time.)"""
    from kiro_crew.dashboard import ended_turn_standing

    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen, first=lambda s: _hard_stop(state, s))
    # The slot's own running turn, as a dispatch starts it, so Stop finds it running.
    slot.task = asyncio.ensure_future(
        (_wake if opener == "patrol wake" else _owners_turn)(state, slot)
    )
    await _settled(slot)
    assert ended_turn_standing.of_last_turn(slot) is None, "the hard Stop forfeited it"
    await _button(state, slot)
    await _settled(slot)
    first, recovery = seen
    assert first.patrol or first.owner
    assert _refused(recovery), recovery


@pytest.mark.asyncio
async def test_a_persons_continue_of_a_peers_turn_stays_user_sent_and_the_granted_arm_refuses(
    tmp_path, arms
) -> None:
    """The peer's turn is no person's, so the granted-turns arm admits that turn itself.
    The owner's Continue of it is the owner's press, user-sent as before, so that arm
    refuses it as before: nothing of the peer's turn carries."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await _peers_turn(state, slot)
    await _button(state, slot)
    await _settled(slot)
    peer, recovery = seen
    assert peer.user is False and peer.granted_arm is True
    assert recovery.user is True, "the presser's user origin, exactly as before"
    assert recovery.granted_arm is False
    assert (recovery.owner, recovery.patrol, recovery.patrol_arm) == (False, False, False)


@pytest.mark.asyncio
async def test_a_continue_of_a_wake_a_peers_steer_joined_holds_no_patrol_mark(tmp_path, arms):
    """A peer's steer ends the wake's mark mid-turn (``chat_delivery``): nothing to carry."""
    seen: list[_Seen] = []

    def _peer_steer(slot) -> None:
        # What the steer seam does for text that is not the owner's.
        slot._turn_user_sent = False
        slot._turn_owner_sent = False
        slot._turn_patrol_wake = False

    state, slot = _chat(tmp_path, seen, first=_peer_steer)
    await _wake(state, slot)
    await _button(state, slot)
    await _settled(slot)
    _wake_seen, recovery = seen
    assert recovery.patrol is False and recovery.patrol_arm is False
    assert recovery.owner_arm is False


@pytest.mark.asyncio
async def test_a_channel_turn_on_the_tab_ends_the_kept_standing(tmp_path, arms) -> None:
    """A channel turn on a linked tab runs with no slot task
    (``channel_slots.project_channel_turn_live``): a Continue then is of that turn."""
    from kiro_crew.dashboard import channel_slots

    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)
    await _wake(state, slot)
    assert channel_slots.project_channel_turn_live(state, "dashboard:chat-1", "hi", "") is not None
    slot.append("error", "the channel turn failed", "msg msg-err")
    await _button(state, slot)
    await _settled(slot)
    _wake_seen, recovery = seen
    assert recovery.patrol is False and recovery.patrol_arm is False
    assert arms.written == ["loop-1"]


@pytest.mark.asyncio
async def test_a_cron_run_on_its_tab_ends_the_kept_standing(tmp_path, arms, monkeypatch):
    """A cron run writes its prompt row into its tab with no slot task
    (``cron_inject.inject_cron_result_to_dashboard``): a Continue of the owner's
    follow-up turn then is of that run, and holds no owner mark."""
    from kiro_crew.cron import CronJob
    from kiro_crew.dashboard import cron_inject

    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen, name="cron-report1")
    state.push_slots_update = lambda: None
    await _owners_turn(state, slot)
    job = CronJob(id="report1", name="queue report", message="report")
    cron_inject.inject_cron_result_to_dashboard(state, job, "the run's result", history=None)
    assert state.get_slot("cron-report1") is slot
    slot.append("error", "the model call failed", "msg msg-err")
    await _button(state, slot)
    await _settled(slot)
    _owners, recovery = seen
    assert (recovery.owner, recovery.owner_arm) == (False, False)
    assert recovery.user is True, "the press is still the person's"


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [_wake, _owners_turn], ids=["patrol wake", "owner's turn"])
async def test_after_a_restart_a_continue_holds_no_mark(tmp_path, arms, turn) -> None:
    """The standing is process memory: a new process reads the transcript back, no mark."""
    seen: list[_Seen] = []
    state, slot = _chat(tmp_path / "before", seen)
    await turn(state, slot)
    after_state, after = _chat(tmp_path / "after", seen)
    for row in slot.messages:
        after.append(row["role"], row["content"], row.get("cls", ""))
    await _button(after_state, after)
    await _settled(after)
    _first, recovery = seen
    assert (recovery.owner, recovery.patrol) == (False, False)
    assert not (recovery.owner_arm or recovery.patrol_arm), "crew= is refused, as before"
    assert recovery.user is True, "the press is still the person's"


@pytest.mark.asyncio
async def test_a_raise_keeping_the_standing_still_clears_the_turns_marks(tmp_path, arms):
    """The tail's keep is guarded: the marks clear and nothing is kept."""
    from kiro_crew.dashboard import ended_turn_standing

    seen: list[_Seen] = []
    state, slot = _chat(tmp_path, seen)

    def _broken(*_a, **_k):
        raise RuntimeError("keep failed")

    with patch.object(ended_turn_standing, "keep", _broken):
        await _patrol_wake(state, slot)
    assert seen[0].patrol is True
    assert slot._turn_patrol_wake is False and slot._turn_owner_sent is False
    assert ended_turn_standing.of_last_turn(slot) is None


@pytest.mark.asyncio
async def test_a_later_turn_or_a_user_row_leaves_nothing_to_carry(tmp_path) -> None:
    """The kept standing names its own turn: a later turn, or a user row that enters
    the window with no slot task (``slot_transcript.append``), ends it; a row that is
    no user's does not; and the killed turn's own exit keeps nothing after a forfeit,
    a user row between the two notwithstanding."""
    from kiro_crew.dashboard import ended_turn_standing as standing

    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._turn_owner_sent = True
    standing.keep(slot)
    slot.append("error", "the model call failed", "msg msg-err")
    assert standing.of_last_turn(slot).owner_sent is True, "an error row is the turn's"
    slot.append("user", "# Cron Run: nightly", "msg msg-u")
    assert standing.of_last_turn(slot) is None, "a linked channel or cron turn"
    standing.keep(slot)
    slot._turn_generation += 1
    assert standing.of_last_turn(slot) is None, "a later turn's generation"
    standing.forfeit(slot)
    slot.append("user", "a steer into the killed turn", "msg msg-u")
    standing.keep(slot)
    assert standing.of_last_turn(slot) is None, "the killed turn's own exit keeps nothing"
