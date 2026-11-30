"""A session hands its own loop back to the gateway's default patrol with one call.

``monitor_update`` with ``default_patrol=true`` removes the session's own loop and
arms the gateway's default patrol in its place: the shipped text, the ledger watch
and the tag. These tests run the directive through ``apply_session_directive`` on
the real loop store and the real arm authorizer, and pin:

* the call works from a turn a person sent AND from the loop's own wake, so a
  conductor can make it with nobody at the keyboard;
* a loop a person stopped is never replaced or restarted by it;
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
from kiro_crew.dashboard import patrol_hand_back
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
async def test_a_crew_or_crewmate_thread_keeps_its_loop_and_is_told_the_other_road(
    service, env, mode
):
    """The default patrol reaches a crewmate's thread only through a dispatch the
    gateway can attest, and a hand-back is not one. It is refused before anything is
    removed, and the refusal names the two steps that do work there."""
    own = await _own_loop(service)

    result = await _hand_back(_state(mode=mode), producer_is_user_facing=True)

    assert service.get_by_slot(SLOT) is own and own.active is True
    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "autonudge_stop" in result and "work_ledger_record action=bind" in result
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
    monkeypatch.setattr(autonudge, "get_instance", lambda: None)

    result = await _hand_back(producer_is_user_facing=True)

    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "disabled" in result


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
    assert keywords == {"has_ledger", "source"}
