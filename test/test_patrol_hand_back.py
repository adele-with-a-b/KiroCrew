"""A session hands its own loop back to the gateway's default patrol with one call.

``monitor_update`` with ``default_patrol=true`` removes the session's own loop and
arms the gateway's default patrol in its place: the shipped text, the ledger watch
and the tag. These tests run the directive through ``apply_session_directive`` on
the real loop store and the real arm authorizer, and pin:

* the call works from a turn a person sent AND from the loop's own wake, so a
  conductor can make it with nobody at the keyboard;
* a loop a person stopped is never replaced or restarted by it, nor by a wake's
  ``monitor_start`` / ``monitor_watch``, even when the person's Delete or pause lands
  while the arm awaits (the wake's check is taken again under the lock that writes the
  arm), and a stale wake never replaces the loop a person armed meanwhile;
* a hand-back that cannot end with the default patrol running leaves the loop it
  found (no ledger, a crew or crewmate thread, a turn that is not the session's own);
* no trust record is written, so who may use ``crew=`` is unchanged;
* the tool takes ``default_patrol=true`` alone, and the arm replies say when the
  loop a session runs is its own.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

import kiro_crew.mcp_core as mcp_core
from kiro_crew import (
    autonudge,
    autonudge_authz,
    autonudge_selfarm,
    conductor_patrol,
    session_directive,
)
from kiro_crew.autonudge import MANUAL_STOP_REASON, AutoNudgeService
from kiro_crew.autonudge_service.model import SERVICE_STARTING_MESSAGE
from kiro_crew.dashboard import patrol_hand_back
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard.handlers import work_ledger as ledger_routes
from kiro_crew.dashboard.session_directive_apply import (
    REVISION_REFUSAL_NOTICE_PREFIX,
    apply_session_directive,
)
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.mcp_tools import control
from kiro_crew.monitoring.models import MonitorBudgets

SLOT = "chat-1"
SESSION = "dashboard:chat-1"
HAND_BACK = {"default_patrol": True}
OWN_MESSAGE = "my own patrol with my exit condition"


def _state(*, mode: str = "", memory_mode: str = "persistent") -> SimpleNamespace:
    slots = {
        SLOT: SimpleNamespace(
            key=SLOT,
            _app="",
            mode=mode,
            memory_mode=memory_mode,
            workspace="default",
            is_closing=False,
        )
    }
    return SimpleNamespace(_slots=slots, get_slot=slots.get, sessions=None, channel_transports={})


@pytest.fixture
def service(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path / "nudge")
    yield svc
    svc.stop()


@pytest.fixture
def env(service, monkeypatch) -> SimpleNamespace:
    """The loop store, an audit sink, a held ledger, and recorders for what must not happen."""
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    monkeypatch.setattr(autonudge_authz, "sel", lambda: MagicMock())
    ledger = {"held": True}

    async def _holds(_key: str) -> bool:
        return ledger["held"]

    monkeypatch.setattr(ledger_routes, "holds_ledger", _holds)
    trust: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        autonudge_authz, "record_self_arm", lambda *a, **k: trust.append(("self-arm", *a))
    )
    monkeypatch.setattr(
        autonudge_selfarm, "record_owner_patrol", lambda *a, **k: trust.append(("owner", *a))
    )
    notices = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.state.append_and_surface", notices)
    return SimpleNamespace(ledger=ledger, trust=trust, notices=notices)


async def _own_loop(service: AutoNudgeService) -> Any:
    """The session's own loop, as its ``monitor_start`` leaves it."""
    return await service.add(slot_key=SLOT, message=OWN_MESSAGE, idle_secs=300)


async def _default_patrol(service: AutoNudgeService) -> Any:
    """The gateway's default patrol, as a bind arms it."""
    loop = await service.add(
        slot_key=SLOT,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
        watch=conductor_patrol.PATROL_WATCH,
        gate=True,
        replace_existing=False,
        default_patrol=True,
    )
    assert conductor_patrol.is_fixed_patrol_payload(loop)
    return loop


async def _hand_back(state: SimpleNamespace | None = None, **producer: Any) -> str:
    state = state or _state()
    return await apply_session_directive(
        state, state.get_slot(SLOT), SESSION, "monitor_update", dict(HAND_BACK), **producer
    )


def _notice_texts(env: SimpleNamespace) -> list[str]:
    return [" ".join(str(arg) for arg in call.args) for call in env.notices.call_args_list]


def _assert_default_runs(service: AutoNudgeService, *, instead_of: str = "") -> Any:
    armed = service.get_by_slot(SLOT)
    assert armed is not None and armed.active is True
    assert conductor_patrol.is_fixed_patrol_payload(armed)
    assert armed.message == conductor_patrol.PATROL_MESSAGE
    assert armed.default_patrol is True and armed.gate is True
    assert service._observes_work_ledger(armed) is True
    assert armed.max_cycles == conductor_patrol.PATROL_MAX_CYCLES
    if instead_of:
        assert armed.id != instead_of
        assert service.get_by_id(instead_of) is None
    return armed


# ── the hand-back ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_persons_turn_hands_the_own_loop_back(service, env):
    own = await _own_loop(service)

    result = await _hand_back(producer_is_user_facing=True)

    armed = _assert_default_runs(service, instead_of=own.id)
    assert f"default patrol now runs on this session (loop {armed.id})" in result
    assert f"in place of your own loop {own.id}" in result
    assert result.endswith(conductor_patrol.AFTER_HAND_BACK_NOTE)
    assert env.trust == [], "a hand-back writes no trust record"
    assert any(f"default patrol {armed.id}" in text for text in _notice_texts(env))


@pytest.mark.asyncio
async def test_the_loops_own_wake_hands_it_back_with_nobody_there(service, env):
    """The unattended road: the conductor's own loop wakes it, and that turn makes
    the one call. No person's turn is needed for the default patrol to run again."""
    own = await _own_loop(service)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    armed = _assert_default_runs(service, instead_of=own.id)
    assert f"loop {armed.id}" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_work_ledger_loop_of_its_own_is_handed_back(service, env):
    """The loop a conductor arms in the default's place: gated on its own ledger."""
    own = await service.add(
        slot_key=SLOT,
        message=OWN_MESSAGE,
        idle_secs=300,
        watch=conductor_patrol.PATROL_WATCH,
        gate=True,
    )
    assert not conductor_patrol.is_fixed_patrol_payload(own)

    await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    _assert_default_runs(service, instead_of=own.id)


@pytest.mark.asyncio
async def test_a_default_patrol_the_session_revised_comes_back_as_shipped(service, env):
    """A revised default keeps its tag and loses the shipped text. The hand-back
    replaces it with a new loop that carries the shipped text again."""
    revised = await _default_patrol(service)
    revised.message = "my own text for the patrol"
    assert not conductor_patrol.is_fixed_patrol_payload(revised)

    await _hand_back(producer_is_user_facing=True)

    _assert_default_runs(service, instead_of=revised.id)


@pytest.mark.asyncio
async def test_with_no_loop_the_default_patrol_is_armed(service, env):
    result = await _hand_back(producer_is_user_facing=True)

    armed = _assert_default_runs(service)
    assert f"loop {armed.id}" in result
    assert "in place of" not in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_loop_its_own_bound_ended_is_replaced(service, env):
    spent = await service.add(slot_key=SLOT, message=OWN_MESSAGE, max_cycles=1)
    spent.cycle_count = 1
    await service.update(spent.id, active=False, stopped_reason="cycle_cap")

    await _hand_back(producer_is_user_facing=True)

    _assert_default_runs(service, instead_of=spent.id)


@pytest.mark.asyncio
async def test_the_default_patrol_already_running_is_left_as_it_is(service, env):
    default = await _default_patrol(service)

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is default
    assert default.active is True
    assert "already runs on this session; nothing was changed" in result
    assert env.trust == []


# ── what it refuses ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "producer",
    [{"producer_is_user_facing": True}, {"producer_is_self_wake": True}],
    ids=["a-persons-turn", "the-loops-wake"],
)
@pytest.mark.asyncio
async def test_a_loop_a_person_stopped_is_never_replaced(service, env, producer):
    """A person's stop stays a stop, from any turn. The stopped row is kept as it is
    and no default patrol is armed over it."""
    own = await _own_loop(service)
    await service.update(own.id, active=False)  # the pause route records "manual"
    if producer.get("producer_is_self_wake"):
        producer = {**producer, "producer_wake_loop_id": own.id}

    result = await _hand_back(**producer)

    kept = service.get_by_slot(SLOT)
    assert kept is own
    assert (kept.active, kept.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert kept.message == OWN_MESSAGE
    assert "now runs" not in result
    assert "a person" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_pause_that_lands_before_the_removal_keeps_the_loop_paused(
    service, env, monkeypatch
):
    """The hand-back reads the loop running, then removes it. A person's pause that
    was already waiting on the lock lands between the two. The removal reads the row
    again inside its own lock hold, so the paused loop stays, paused, and no default
    patrol is armed over it."""
    own = await _own_loop(service)
    remove = service.remove

    async def _pause_lands_first(loop_id: str, **kwargs: Any) -> bool:
        await service.update(loop_id, active=False)  # the pause route records "manual"
        return await remove(loop_id, **kwargs)

    monkeypatch.setattr(service, "remove", _pause_lands_first)

    result = await _hand_back(producer_is_user_facing=True)

    kept = service.get_by_slot(SLOT)
    assert kept is own, "the paused loop was removed or replaced"
    assert (kept.active, kept.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert kept.message == OWN_MESSAGE
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "paused or stopped while the hand-back was waiting" in result
    assert "left as it is" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_stale_wake_cannot_hand_back_the_loop_that_replaced_its_own(service, env):
    """A delivered wake can outlive its loop. The wake of a loop that is gone may
    not remove the loop a person armed after it."""
    old = await _own_loop(service)
    await service.remove(old.id)
    newer = await service.add(slot_key=SLOT, message="a person's new loop", idle_secs=600)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=old.id)

    assert service.get_by_slot(SLOT) is newer and newer.active is True
    assert "Monitor NOT changed" in result
    assert env.trust == []


async def _persons_stop(service: AutoNudgeService, loop_id: str) -> None:
    """A person's Stop of a prompt loop, as the dashboard route makes it: no row is left.

    Through the class, so a test that wrapped this service's ``remove`` is not re-entered.
    """
    assert await AutoNudgeService.remove(service, loop_id, stop_reason="dashboard_delete")


@pytest.mark.parametrize(
    "when",
    ["before-the-directive", "during-the-ledger-read", "while-the-removal-waits"],
)
@pytest.mark.asyncio
async def test_a_wake_whose_loop_a_persons_stop_removed_arms_nothing(
    service, env, monkeypatch, when
):
    """A check-in a person stopped never comes back by itself. The wake of a loop a
    person's Stop removed may not arm the default patrol in its place, whenever the
    Stop lands: before the directive is applied (the dispatcher refuses), after the
    dispatcher's check while the ledger is read, or while the removal waits on the
    lock (the stale-wake guard finds the row gone)."""
    own = await _own_loop(service)
    if when == "before-the-directive":
        await _persons_stop(service, own.id)
    elif when == "during-the-ledger-read":

        async def _stop_while_reading(_key: str) -> bool:
            await _persons_stop(service, own.id)
            return True

        monkeypatch.setattr(ledger_routes, "holds_ledger", _stop_while_reading)
    else:
        remove = service.remove

        async def _stop_lands_first(loop_id: str, **kwargs: Any) -> bool:
            await _persons_stop(service, loop_id)
            return await remove(loop_id, **kwargs)

        monkeypatch.setattr(service, "remove", _stop_lands_first)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert service.get_by_slot(SLOT) is None, "a loop was armed after a person's Stop"
    assert "now runs" not in result
    if when != "before-the-directive":
        assert result.startswith(patrol_hand_back.NOT_RESTORED)
        assert "Nothing was armed" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_wake_cannot_hand_back_a_loop_armed_during_its_ledger_read(
    service, env, monkeypatch
):
    """The dispatcher saw the wake's own loop. While the ledger was read, a person
    stopped it and armed a new one. The removal's stale-wake guard takes the wake's
    identity again under the lock, so the new loop is kept and nothing is armed."""
    own = await _own_loop(service)
    newer: list[Any] = []

    async def _replace_while_reading(_key: str) -> bool:
        await _persons_stop(service, own.id)
        newer.append(await service.add(slot_key=SLOT, message="a person's new loop"))
        return True

    monkeypatch.setattr(ledger_routes, "holds_ledger", _replace_while_reading)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert service.get_by_slot(SLOT) is newer[0] and newer[0].active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "another loop took this session's place" in result
    assert "Monitor NOT stopped" not in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_stop_the_gateway_made_during_the_wait_names_the_second_call(
    service, env, monkeypatch
):
    """The loop ran out its own bound while the removal waited on the lock. Nothing is
    removed, and the reply says that a second hand-back now arms the default patrol,
    which it does."""
    own = await service.add(slot_key=SLOT, message=OWN_MESSAGE, max_cycles=1)
    own.cycle_count = 1
    remove = service.remove

    async def _bound_ends_first(loop_id: str, **kwargs: Any) -> bool:
        await service.update(loop_id, active=False, stopped_reason="cycle_cap")
        return await remove(loop_id, **kwargs)

    monkeypatch.setattr(service, "remove", _bound_ends_first)

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is own and own.active is False
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "the gateway stopped this session's loop on its own" in result
    assert "Call monitor_update with default_patrol=true again" in result

    monkeypatch.setattr(service, "remove", remove)
    await _hand_back(producer_is_user_facing=True)

    _assert_default_runs(service, instead_of=own.id)


@pytest.mark.parametrize("refused", ["maintenance", "replaced"])
@pytest.mark.asyncio
async def test_a_refused_removal_is_told_in_the_hand_backs_words(
    service, env, monkeypatch, refused
):
    """A removal the service never applied (paused for maintenance), or that met a
    loop a person armed meanwhile, is refused with the hand-back's own opening and its
    next call, never the stop's ("Retry the stop", "Stop it again")."""
    own = await _own_loop(service)
    remove = service.remove
    newer: list[Any] = []

    async def _refused_removal(loop_id: str, **kwargs: Any) -> bool:
        if refused == "maintenance":
            return False  # the write never took the lock
        await _persons_stop(service, loop_id)
        newer.append(await service.add(slot_key=SLOT, message="a person's new loop"))
        return await remove(loop_id, **kwargs)

    monkeypatch.setattr(service, "remove", _refused_removal)

    result = await _hand_back(producer_is_user_facing=True)

    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "Retry the stop" not in result and "Stop it again" not in result
    assert "call monitor_update with default_patrol=true again" in result.lower()
    if refused == "maintenance":
        assert service.get_by_slot(SLOT) is own and own.active is True
        assert "paused for maintenance" in result
    else:
        assert service.get_by_slot(SLOT) is newer[0] and newer[0].active is True
        assert "a new loop replaced yours" in result
    assert env.trust == []


@pytest.mark.parametrize(
    "reason", [autonudge.AUTONUDGE_STOP_REASON, "a_reason_a_later_version_adds"]
)
@pytest.mark.asyncio
async def test_a_stop_the_gateway_did_not_make_is_named_as_such(service, env, reason):
    """This chat's own stop, kept for its app, and a reason this version does not know
    are kept like a person's, and the refusal does not say a person made them. It names
    both of the app's roads: this chat's own ``autonudge_stop`` kept for it, and the
    app's own stop, whose reasons this version may not know."""
    own = await _own_loop(service)
    await service.update(own.id, active=False, stopped_reason=reason)

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is own and own.active is False
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "not by the gateway on its own" in result
    assert "this chat's own stop was kept for the app that drives it" in result
    assert "the app that drives this chat stopped it" in result
    assert "its reason is one this version does not know" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_turn_that_is_not_the_sessions_own_is_refused(service, env):
    """A cron injection, an app-driven turn or a sub-agent sharing the slot carries
    neither mark, and may not give the session's loop up."""
    own = await _own_loop(service)

    result = await _hand_back()

    assert service.get_by_slot(SLOT) is own and own.active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "left as it is" in result


@pytest.mark.asyncio
async def test_a_session_with_no_ledger_keeps_its_loop(service, env):
    own = await _own_loop(service)
    env.ledger["held"] = False

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is own and own.active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "no work ledger" in result
    # The loop runs on as it was, which is what the revision wording says.
    assert any(REVISION_REFUSAL_NOTICE_PREFIX in text for text in _notice_texts(env))


@pytest.mark.parametrize("mode", ["crew", "member"])
@pytest.mark.asyncio
async def test_a_crew_or_crewmate_thread_keeps_its_loop_and_is_told_its_road(service, env, mode):
    """The default patrol reaches a crewmate's thread only through a dispatch the
    gateway can attest, and a hand-back is not one; a crew thread never takes it. The
    hand-back is refused before anything is removed. A crewmate is told the steps
    that do work there; a crew thread is told there is no default to hand back to."""
    own = await _own_loop(service)

    result = await _hand_back(_state(mode=mode), producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is own and own.active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "left as it is" in result
    if mode == "member":
        assert "autonudge_stop" in result
        assert "work_ledger_record action=bind or session_create" in result
    else:
        assert "never runs on this thread" in result
        assert "work_ledger_record" not in result and "session_create" not in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_session_that_cannot_host_a_loop_is_refused(service, env):
    result = await _hand_back(_state(memory_mode="temporary"), producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is None
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "cannot host a loop" in result


@pytest.mark.asyncio
async def test_a_structured_monitor_is_not_replaced(service, env):
    watch = await service.add_monitor(
        slot_key=SLOT,
        kind="github_pull_request",
        target="https://github.com/a/b/pull/1",
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
    )

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is watch and watch.active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "structured monitor" in result


@pytest.mark.asyncio
async def test_with_auto_nudge_off_nothing_is_changed(env, monkeypatch):
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "0")
    monkeypatch.setattr(autonudge, "get_instance", lambda: None)

    result = await _hand_back(producer_is_user_facing=True)

    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "disabled" in result


@pytest.mark.asyncio
async def test_before_the_service_is_up_the_hand_back_says_it_is_starting(env, monkeypatch):
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    monkeypatch.setattr(autonudge, "get_instance", lambda: None)

    result = await _hand_back(producer_is_user_facing=True)

    assert result.startswith(patrol_hand_back.NOT_RESTORED + SERVICE_STARTING_MESSAGE)
    assert "disabled" not in result


@pytest.mark.asyncio
async def test_an_arm_that_fails_after_the_removal_says_no_loop_runs(service, env, monkeypatch):
    """The hand-back removes, then arms. When the arm is refused after the removal
    (here the audit log is down, so the arm is denied unaudited), the reply and the
    notice say that nothing runs, and the reply says how the default patrol is armed
    next."""
    own = await _own_loop(service)

    def _audit_down() -> Any:
        raise OSError("SEL unavailable")

    monkeypatch.setattr(autonudge_authz, "sel", _audit_down)

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is None
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert f"Your own loop {own.id} was already removed, so NO loop runs" in result
    assert "work_ledger_record action=bind or session_create" in result
    assert env.trust == []
    # The notice opens with what happened: no loop runs. The revision wording
    # ("it kept its previous instruction") would say the opposite.
    notices = _notice_texts(env)
    assert any(patrol_hand_back.NO_LOOP_NOTICE_PREFIX in text for text in notices)
    assert not any("kept its previous instruction" in text for text in notices)


@pytest.mark.asyncio
async def test_a_loop_armed_after_the_removal_is_named_not_denied(service, env, monkeypatch):
    """Between the removal and the arm, another loop was armed on the session, so the
    create-only arm finds it and arms nothing. That loop runs: the reply and the
    notice say so, and never that no loop runs."""
    own = await _own_loop(service)
    hand_back = conductor_patrol.hand_back
    other: list[Any] = []

    async def _another_arm_lands_first(*args: Any, **kwargs: Any) -> tuple[str, str]:
        other.append(await service.add(slot_key=SLOT, message="a person's new loop"))
        return await hand_back(*args, **kwargs)

    monkeypatch.setattr(conductor_patrol, "hand_back", _another_arm_lands_first)

    result = await _hand_back(producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is other[0] and other[0].active is True
    assert service.get_by_id(own.id) is None
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert f"Another loop ({other[0].id}) was armed" in result and "it runs now" in result
    assert "NO loop runs" not in result
    notices = _notice_texts(env)
    assert any(patrol_hand_back.OTHER_LOOP_NOTICE_PREFIX in text for text in notices)
    assert not any(patrol_hand_back.NO_LOOP_NOTICE_PREFIX in text for text in notices)
    assert env.trust == []


@pytest.mark.asyncio
async def test_an_ordinary_revision_still_revises_the_loop(service, env):
    """``default_patrol`` absent: ``monitor_update`` is the revision it was."""
    own = await _own_loop(service)
    state = _state()

    await apply_session_directive(
        state,
        state.get_slot(SLOT),
        SESSION,
        "monitor_update",
        {"patch": {"idle_secs": 900}},
        producer_is_user_facing=True,
    )

    assert service.get_by_slot(SLOT) is own
    assert (own.idle_secs, own.message) == (900, OWN_MESSAGE)


# ── the tool ───────────────────────────────────────────────────────────────


@pytest.fixture
def dashboard_session(monkeypatch, gateway_posts):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1-1")
    return gateway_posts


def test_the_tool_emits_the_hand_back_and_nothing_else(dashboard_session):
    result = _call_tool_inner("monitor_update", {"default_patrol": True})

    assert session_directive.decode(result, "monitor_update") == HAND_BACK
    assert "hand-back" in session_directive.strip_marker(result).lower()


def test_the_tool_refuses_default_patrol_false(dashboard_session):
    result = _call_tool_inner("monitor_update", {"default_patrol": False})

    assert session_directive.decode(result, "monitor_update") is None
    assert "default_patrol only takes true" in result


@pytest.mark.parametrize(
    "extra",
    [{"message": "and also this text"}, {"interval_secs": 900}, {"max_runtime_secs": 3600}],
    ids=["message", "interval", "runtime"],
)
def test_the_tool_refuses_a_field_beside_the_hand_back(dashboard_session, extra):
    """The default patrol takes no text, cadence or bound from the caller, so a field
    beside the flag would be dropped without a word. The call is refused whole."""
    result = _call_tool_inner("monitor_update", {"default_patrol": True, **extra})

    assert session_directive.decode(result, "monitor_update") is None
    assert "pass default_patrol=true alone" in result
    assert next(iter(extra)) in result


def test_the_tool_outside_a_session_that_can_hold_a_loop_emits_nothing(monkeypatch, gateway_posts):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "subagent:abc")

    result = _call_tool_inner("monitor_update", {"default_patrol": True})

    assert "only works" in result.lower()
    assert session_directive.decode(result, "monitor_update") is None
    assert gateway_posts == []


def test_the_schema_offers_the_flag_as_a_boolean():
    schema = next(item for item in control.schemas() if item["name"] == "monitor_update")
    flag = schema["inputSchema"]["properties"]["default_patrol"]

    assert flag["type"] == "boolean"
    assert "default patrol" in flag["description"]


# ── the arm replies say when the loop is the session's own ─────────────────


def test_the_arm_ack_of_a_ledger_loop_says_what_it_costs(dashboard_session):
    result = _call_tool_inner("monitor_start", {"message": OWN_MESSAGE, "watch": "work-ledger"})

    assert session_directive.decode(result, "monitor_start") is not None
    assert conductor_patrol.OWN_LOOP_NOTE in session_directive.strip_marker(result)


def test_the_arm_ack_leaves_the_note_out_when_it_would_not_fit(dashboard_session):
    """The ack shares the directive's size cap with the message. A request that fits
    without the note is armed without it, never refused because of it."""
    args = {"message": OWN_MESSAGE, "watch": "work-ledger"}
    short = _call_tool_inner("monitor_start", args)
    assert conductor_patrol.OWN_LOOP_NOTE in short
    # Past the cap with the note by half the note's length, under it without.
    room = session_directive.MAX_DIRECTIVE_CHARS - len(short)
    pad = "a" * (room + len(conductor_patrol.OWN_LOOP_NOTE) // 2)

    result = _call_tool_inner("monitor_start", {**args, "message": f"{OWN_MESSAGE} {pad}"})

    assert session_directive.decode(result, "monitor_start") is not None
    assert conductor_patrol.OWN_LOOP_NOTE not in session_directive.strip_marker(result)


def test_the_arm_ack_of_any_other_loop_does_not(dashboard_session):
    result = _call_tool_inner("monitor_start", {"message": "watch the build"})

    assert session_directive.decode(result, "monitor_start") is not None
    assert conductor_patrol.OWN_LOOP_NOTE not in session_directive.strip_marker(result)


_ARM = {"message": OWN_MESSAGE, "idle_secs": 300, "max_runtime_secs": 3600, "gate": False}


@pytest.mark.asyncio
async def test_the_arm_that_replaces_the_default_patrol_says_so(service, env):
    default = await _default_patrol(service)
    state = _state()

    result = await apply_session_directive(
        state,
        state.get_slot(SLOT),
        SESSION,
        "monitor_start",
        dict(_ARM),
        producer_is_user_facing=True,
    )

    own = service.get_by_slot(SLOT)
    assert own is not None and own.id != default.id and own.default_patrol is False
    assert "started on this session" in result
    assert result.endswith(conductor_patrol.OWN_LOOP_NOTE)


@pytest.mark.asyncio
async def test_an_arm_on_a_session_with_no_default_patrol_adds_nothing(service, env):
    state = _state()

    result = await apply_session_directive(
        state,
        state.get_slot(SLOT),
        SESSION,
        "monitor_start",
        dict(_ARM),
        producer_is_user_facing=True,
    )

    assert "started on this session" in result
    assert conductor_patrol.OWN_LOOP_NOTE not in result


# ── who may use crew= does not widen ───────────────────────────────────────


def test_the_hand_back_arm_is_the_arm_without_the_owner_record():
    """``conductor_patrol.hand_back`` calls the arm alone. ``ensure_patrol`` is the
    arm plus the owner-dispatch record, and stays with the two dispatch routes."""
    # shortcut: reads the call names in source text, so a writer reached through a
    # renamed helper passes it; ``env.trust == []`` in the runtime tests holds the
    # property. Upgrade to a call-graph check if ``hand_back`` gains a helper.
    tree = ast.parse(Path(conductor_patrol.__file__).read_text(encoding="utf-8"))
    hand_back = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "hand_back"
    )
    called = {
        node.func.id
        for node in ast.walk(hand_back)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert called == {"_ensure_patrol"}
    keywords = {
        kw.arg for node in ast.walk(hand_back) if isinstance(node, ast.Call) for kw in node.keywords
    }
    # ``precondition`` is a wake's check of the slot's row, run under the add's lock; it
    # grants nothing. No ``attested_caller``: a hand-back attests no caller.
    assert keywords == {"has_ledger", "source", "precondition"}


# ── a wake's arm, re-checked under the lock that writes it ─────────────────
#
# A wake's check that the loop which delivered it is still there runs lock-free, and
# the arm then awaits (the ledger read, the authorizer's audit and trust writes)
# before the service adds. ``_WakeArmGuard`` carries that check to the service's
# ``add`` / ``add_monitor``, which takes it on the slot's live row inside the lock
# hold that writes. These tests land a person's act in that window by running it on
# the real service just before the add takes the lock. Every await is a direct
# coroutine on the in-memory service; nothing sleeps or reads a clock to order it.

_GONE = "the loop that delivered this wake was stopped or removed"

_ARGS: dict[str, dict[str, Any]] = {
    "monitor_start": {
        "message": "check",
        "idle_secs": 86400,
        "max_runtime_secs": 600,
        "gate": False,
    },
    "monitor_watch": {
        "kind": "github_pull_request",
        "target": "https://github.com/a/b/pull/1",
        "objective": "review_ready",
        "cadence_secs": 300,
        "max_runtime_secs": 600,
        "max_agent_turns": 4,
        "max_tokens": 10000,
        "max_provider_errors": 2,
    },
}

#: The service write each arming directive ends in.
_ADD = {"monitor_start": "add", "monitor_watch": "add_monitor"}


async def _gateway_stopped_own_loop(service: AutoNudgeService) -> Any:
    """The session's own loop, stopped by its own cycle cap: a stop an arm replaces."""
    own = await service.add(slot_key=SLOT, message=OWN_MESSAGE, max_cycles=1)
    own.cycle_count = 1
    await service.update(own.id, active=False, stopped_reason=autonudge.CYCLE_CAP_REASON)
    return own


def _before(service: AutoNudgeService, monkeypatch, methods: tuple[str, ...], change) -> list:
    """Run *change* once, just before the first of *methods* takes the service lock.

    *change* is a person's act on the loop store (a Delete, a resume). It runs on the
    real service, unpatched, so it takes the lock first. Returns what it returned, so a
    test can tell it ran.
    """
    ran: list[Any] = []

    def _wrap(real: Any) -> Any:
        async def _change_lands_first(*args: Any, **kwargs: Any) -> Any:
            if not ran:
                ran.append(await change())
            return await real(*args, **kwargs)

        return _change_lands_first

    for method in methods:
        monkeypatch.setattr(service, method, _wrap(getattr(service, method)))
    return ran


def _persons_delete(service: AutoNudgeService, loop_id: str) -> Any:
    async def _delete() -> bool:
        return await AutoNudgeService.remove(service, loop_id, stop_reason="dashboard_delete")

    return _delete


def _persons_pause(service: AutoNudgeService, loop_id: str) -> Any:
    """A person's pause: the row stays, stopped with the manual reason."""

    async def _pause() -> bool:
        await AutoNudgeService.update(
            service, loop_id, active=False, stopped_reason=MANUAL_STOP_REASON
        )
        return True

    return _pause


async def _arm(kind: str, **producer: Any) -> str:
    state = _state()
    return await apply_session_directive(
        state, state.get_slot(SLOT), SESSION, kind, dict(_ARGS[kind]), **producer
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("writes", [("add",), ("add", "remove")], ids=["at-the-arm", "first"])
async def test_a_delete_during_the_arm_hands_nothing_back(service, env, monkeypatch, writes):
    """The wake of a loop its own cap stopped. Nothing is removed on this road: the arm
    replaces the row. A person's Delete of that loop reaches the lock before the
    hand-back's first write (``first`` also wraps a removal, should one be added)."""
    own = await _gateway_stopped_own_loop(service)
    deleted = _before(service, monkeypatch, writes, _persons_delete(service, own.id))

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert deleted == [True]
    armed = service.get_by_slot(SLOT)
    assert armed is None, f"armed {armed and armed.id} after a person's Delete: {result}"
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "Nothing was armed" in result and "request from a person" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_pause_during_the_arm_hands_nothing_back(service, env, monkeypatch):
    """The wake of a loop its own cap stopped. A person's pause of that loop reaches
    the lock before the hand-back's arm: the paused loop stays, and nothing is armed."""
    own = await _gateway_stopped_own_loop(service)
    paused = _before(service, monkeypatch, ("add",), _persons_pause(service, own.id))

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert paused == [True]
    assert service.get_by_slot(SLOT) is own, result
    assert (own.active, own.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "paused or stopped while the hand-back was waiting" in result
    assert "left as it is" in result
    assert env.trust == []


@pytest.mark.asyncio
async def test_a_wake_of_a_gateway_stopped_loop_still_hands_back(service, env):
    own = await _gateway_stopped_own_loop(service)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    _assert_default_runs(service, instead_of=own.id)
    assert "The gateway's default patrol now runs on this session" in result


@pytest.mark.asyncio
async def test_a_persons_hand_back_passes_no_wake_check(service, env, monkeypatch):
    """A person's own request: the Delete meanwhile leaves an empty slot, and the
    default patrol is armed there, as before."""
    own = await _gateway_stopped_own_loop(service)
    deleted = _before(service, monkeypatch, ("add",), _persons_delete(service, own.id))

    await _hand_back(producer_is_user_facing=True)

    assert deleted == [True]
    _assert_default_runs(service, instead_of=own.id)


@pytest.mark.asyncio
async def test_a_wake_that_names_no_loop_hands_nothing_back(service, env):
    """Every wake fence keys on the loop id, so a wake without one is refused instead
    of running as a person's turn."""
    own = await _own_loop(service)

    result = await _hand_back(producer_is_self_wake=True)

    assert patrol_hand_back.WAKE_NAMES_NO_LOOP in result
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert service.get_by_slot(SLOT) is own and own.active is True
    assert env.trust == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_delete_during_a_wakes_arm_arms_nothing(service, env, monkeypatch, kind):
    """The lock-free check admits the wake (its loop's own cap stopped it). A person's
    Delete of that loop reaches the lock before the add: nothing is armed in its place,
    and the reply is the early check's refusal."""
    own = await _gateway_stopped_own_loop(service)
    deleted = _before(service, monkeypatch, (_ADD[kind],), _persons_delete(service, own.id))

    result = await _arm(kind, producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert deleted == [True]
    armed = service.get_by_slot(SLOT)
    assert armed is None, f"armed {armed and armed.id} after a person's Delete: {result}"
    assert _GONE in result and "A new user request is required" in result
    assert env.trust == []


_PERSON_KEPT = "stopped by a person and is retained"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_pause_during_a_wakes_arm_arms_nothing(service, env, monkeypatch, kind):
    """The lock-free check admits the wake (its loop's own cap stopped it). A person's
    pause of that loop reaches the lock before the add: the paused loop stays, and the
    reply is the early check's refusal for a loop a person stopped."""
    own = await _gateway_stopped_own_loop(service)
    paused = _before(service, monkeypatch, (_ADD[kind],), _persons_pause(service, own.id))

    result = await _arm(kind, producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert paused == [True]
    assert service.get_by_slot(SLOT) is own, result
    assert (own.active, own.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert _PERSON_KEPT in result and "A new user request is required" in result
    assert env.trust == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_pause_of_the_running_own_loop_during_a_wakes_arm_arms_nothing(
    service, env, monkeypatch, kind
):
    """The wake's own loop runs, and a person pauses it while the arm awaits: the
    paused loop stays, and the reply says a person stopped it."""
    own = await _own_loop(service)
    paused = _before(service, monkeypatch, (_ADD[kind],), _persons_pause(service, own.id))

    result = await _arm(kind, producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert paused == [True]
    assert service.get_by_slot(SLOT) is own, result
    assert (own.active, own.stopped_reason) == (False, MANUAL_STOP_REASON)
    assert _PERSON_KEPT in result
    assert env.trust == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_persons_new_loop_after_a_delete_during_a_wakes_arm_stays(
    service, env, monkeypatch, kind
):
    """A person Deletes the wake's running loop and arms their own while the arm
    awaits: the stale wake's arm never replaces the person's new loop."""
    own = await _own_loop(service)
    real_add = service.add

    async def _delete_and_arm() -> str:
        await _persons_stop(service, own.id)
        mine = await real_add(slot_key=SLOT, message="a person's new loop", idle_secs=600)
        return str(mine.id)

    armed = _before(service, monkeypatch, (_ADD[kind],), _delete_and_arm)

    result = await _arm(kind, producer_is_self_wake=True, producer_wake_loop_id=own.id)

    row = service.get_by_slot(SLOT)
    assert row is not None and [row.id] == armed and row.active is True, result
    assert row.message == "a person's new loop"
    assert _GONE in result and "A new user request is required" in result
    assert env.trust == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_wake_of_a_gateway_stopped_loop_still_arms(service, env, kind):
    own = await _gateway_stopped_own_loop(service)

    result = await _arm(kind, producer_is_self_wake=True, producer_wake_loop_id=own.id)

    armed = service.get_by_slot(SLOT)
    assert armed is not None and armed.active is True and armed.id != own.id, result
    assert service.get_by_id(own.id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_ADD))
async def test_a_persons_arm_passes_no_wake_check(service, env, monkeypatch, kind):
    own = await _gateway_stopped_own_loop(service)
    deleted = _before(service, monkeypatch, (_ADD[kind],), _persons_delete(service, own.id))

    result = await _arm(kind, producer_is_user_facing=True)

    assert deleted == [True]
    armed = service.get_by_slot(SLOT)
    assert armed is not None and armed.active is True and armed.id != own.id, result


@pytest.mark.asyncio
async def test_the_tombstone_stop_keeps_the_callers_precondition(service, env, monkeypatch):
    """On a chat whose app keeps its stopped loop, the stop deactivates the row instead
    of removing it. A caller's precondition that refuses the live row leaves it running."""
    own = await _own_loop(service)
    monkeypatch.setattr(sda, "_keeps_stopped_loop", lambda *_a: True)
    seen: list[str] = []

    def _refuses(row: Any) -> bool:
        seen.append(row.id)
        return False

    with pytest.raises(sda._StopRefused):
        await sda._stop_resolved_loop(
            _state().get_slot(SLOT), service, SLOT, own, {}, precondition=_refuses
        )

    assert seen == [own.id]
    assert service.get_by_id(own.id) is own and own.active is True


@pytest.mark.asyncio
async def test_a_resumed_own_loop_is_named_as_resumed(service, env, monkeypatch):
    """Nothing was removed (the gateway had stopped the loop), and a person resumed it
    before the arm's write: the create-only arm meets it running. It is the session's
    own loop, resumed, not another one."""
    own = await _gateway_stopped_own_loop(service)

    async def _resume() -> Any:
        return await AutoNudgeService.update(service, own.id, active=True, fresh_run=True)

    resumed = _before(service, monkeypatch, ("add",), _resume)

    result = await _hand_back(producer_is_self_wake=True, producer_wake_loop_id=own.id)

    assert resumed == [own]
    assert service.get_by_slot(SLOT) is own and own.active is True
    assert f"Your loop ({own.id}) was resumed and runs now" in result
    assert "Another loop" not in result
    assert not any(patrol_hand_back.OTHER_LOOP_NOTICE_PREFIX in t for t in _notice_texts(env))


@pytest.mark.asyncio
async def test_the_thread_text_follows_the_slot_the_refusal_read(service, env):
    """The refusal read a crew slot; the turn's own slot object says crewmate. The text
    is the crew thread's, from the row the refusal came from."""
    await _own_loop(service)
    state = _state(mode="crew")
    turn_slot = SimpleNamespace(**{**vars(state.get_slot(SLOT)), "mode": "member"})

    result = await apply_session_directive(
        state,
        turn_slot,
        SESSION,
        "monitor_update",
        dict(HAND_BACK),
        producer_is_user_facing=True,
    )

    assert "never runs on this thread" in result
    assert "a dispatch it can attest" not in result
