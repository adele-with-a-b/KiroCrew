"""The applied outcome of a loop directive reaches the agent that asked for it.

The monitor tools answer "requested" over their own pipe and the directive is applied
only after the turn's result is processed, so the agent cannot read the outcome from
the tool. A Bot's chat and a Bot's worker session never replay a ``notice`` row to the
model, so there the outcome is queued as an ``[Automation notice]`` that drains as the
session's next turn. Every session gets a notice when an arm, revision or stop fails,
whether it was refused or broke. Any other chat reads a directive refused at apply as
one ``[Automation notice] <kind>: <reason>`` line ahead of its next prompt's text,
whoever sends that prompt, and no turn is started for it. The reason is a
``RefusalLine`` constant, never text from the call, a file or an exception.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard import patrol_hand_back
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard.chat_turn.steer_queue import _QUEUE_KIND_ACTORS
from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND, is_system_injection_item
from kiro_crew.dashboard.session_directive_apply import RefusalLine, apply_session_directive
from kiro_crew.members import forget_crewmate_worker_session, note_crewmate_worker_session
from kiro_crew.monitoring.models import MonitorBudgets

WORKER_SLOT = "chat-worker-1"


@pytest.fixture
def worker_session():
    note_crewmate_worker_session(WORKER_SLOT, "mem-builder")
    yield WORKER_SLOT
    forget_crewmate_worker_session(WORKER_SLOT)


def _slot(key: str, queued: list[dict]) -> SimpleNamespace:
    return SimpleNamespace(
        key=key,
        _app="",
        messages=[],
        queue_append=lambda content, *a, **k: queued.append({"content": content, **k}) or "q1",
        _pending_subagent_failures=[],
    )


def _assert_queued_as_a_turn(entry: dict) -> None:
    # A system-injection kind drains as the session's next turn and is never taken
    # for the person stepping in.
    assert entry["content"].startswith("[Automation notice] ")
    assert entry["kind"] == AUTOMATION_NOTICE_KIND
    assert is_system_injection_item({"kind": entry["kind"], "content": entry["content"]})
    assert _QUEUE_KIND_ACTORS[AUTOMATION_NOTICE_KIND] == "autonudge"


@pytest.mark.asyncio
async def test_a_refused_arm_in_a_worker_session_is_queued_for_the_worker(worker_session):
    queued: list[dict] = []
    surfaced = MagicMock()
    refused = AsyncMock(side_effect=sda._DirectiveDenied("this binding cannot host a loop"))
    with (
        patch("kiro_crew.dashboard.session_directive_apply._monitor_start", refused),
        patch("kiro_crew.dashboard.state.append_and_surface", surfaced),
        patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
    ):
        result = await apply_session_directive(
            SimpleNamespace(),
            _slot(worker_session, queued),
            f"dashboard:{worker_session}",
            "monitor_start",
            {"message": "watch the PR", "idle_secs": 600},
            producer_is_user_facing=True,
        )

    assert "cannot host a loop" in result
    surfaced.assert_called_once()
    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert sda.ARM_REFUSAL_NOTICE_PREFIX in queued[0]["content"]
    assert "cannot host a loop" in queued[0]["content"]


@pytest.mark.asyncio
async def test_an_arm_that_breaks_is_reported_as_not_armed(worker_session):
    queued: list[dict] = []
    surfaced = MagicMock()
    broken = AsyncMock(side_effect=RuntimeError("scheduler unavailable"))
    with (
        patch("kiro_crew.dashboard.session_directive_apply._monitor_start", broken),
        patch("kiro_crew.dashboard.state.append_and_surface", surfaced),
        patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
    ):
        result = await apply_session_directive(
            SimpleNamespace(),
            _slot(worker_session, queued),
            f"dashboard:{worker_session}",
            "monitor_start",
            {"message": "watch the PR", "idle_secs": 600},
            producer_is_user_facing=True,
        )

    assert result.startswith("Error applying monitor_start")
    surfaced.assert_called_once()
    assert surfaced.call_args.args[3].startswith(sda.ARM_REFUSAL_NOTICE_PREFIX)
    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert "scheduler unavailable" in queued[0]["content"]


@pytest.mark.asyncio
async def test_a_stop_in_a_worker_session_reports_stopped_to_the_worker(tmp_path, worker_session):
    service = AutoNudgeService(base_dir=tmp_path)
    await service.add(slot_key=worker_session, message="Watch it.", idle_secs=300)
    queued: list[dict] = []
    try:
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
        ):
            result = await apply_session_directive(
                SimpleNamespace(),
                _slot(worker_session, queued),
                f"dashboard:{worker_session}",
                "monitor_stop",
                {"reason": "done"},
            )
    finally:
        service.stop()

    assert "stopped" in result
    assert service.get_by_slot(worker_session) is None
    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert sda.STOP_OUTCOME_NOTICE_PREFIX in queued[0]["content"]
    assert result in queued[0]["content"]


@pytest.mark.asyncio
async def test_a_wake_delivered_stop_outcome_keeps_the_wakes_provenance(tmp_path, worker_session):
    # The queued outcome drains as the worker's next turn. A stop that turn retries
    # must still meet the stale-wake guard, so the originating wake's identity rides
    # on the entry, as it does for a refused stop.
    service = AutoNudgeService(base_dir=tmp_path)
    loop = await service.add(slot_key=worker_session, message="Watch it.", idle_secs=300)
    queued: list[dict] = []
    try:
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
        ):
            await apply_session_directive(
                SimpleNamespace(),
                _slot(worker_session, queued),
                f"dashboard:{worker_session}",
                "monitor_stop",
                {"reason": "done"},
                producer_is_self_wake=True,
                producer_wake_loop_id=loop.id,
            )
    finally:
        service.stop()

    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert queued[0]["meta"] == {
        sda.REFUSAL_SELF_WAKE_META_KEY: True,
        sda.REFUSAL_WAKE_LOOP_ID_META_KEY: loop.id,
    }


@pytest.mark.asyncio
async def test_a_stop_with_no_loop_tells_the_worker_nothing_was_stopped(tmp_path, worker_session):
    service = AutoNudgeService(base_dir=tmp_path)
    queued: list[dict] = []
    try:
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
        ):
            result = await apply_session_directive(
                SimpleNamespace(),
                _slot(worker_session, queued),
                f"dashboard:{worker_session}",
                "monitor_stop",
                {"reason": "done"},
            )
    finally:
        service.stop()

    assert "nothing to stop" in result
    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert "nothing to stop" in queued[0]["content"]


@pytest.mark.asyncio
async def test_a_plain_session_stop_queues_nothing(tmp_path):
    # A plain chat's transcript is read by the person who drives it, so only the
    # sessions that cannot read their notices are woken.
    service = AutoNudgeService(base_dir=tmp_path)
    await service.add(slot_key="chat-1", message="Watch it.", idle_secs=300)
    queued: list[dict] = []
    try:
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
        ):
            result = await apply_session_directive(
                SimpleNamespace(),
                _slot("chat-1", queued),
                "dashboard:chat-1",
                "monitor_stop",
                {"reason": "done"},
            )
    finally:
        service.stop()

    assert "stopped" in result
    assert queued == []


# A plain chat's agent learns of a refusal ahead of its next prompt's text.

MARKER = "caller-marker-41c7"


def _line(kind: str, reason: RefusalLine) -> str:
    return f"{sda.AUTOMATION_NOTICE_PREFIX}{kind}: {reason.value}"


def _surfaces():
    return (
        patch("kiro_crew.dashboard.state.append_and_surface", MagicMock()),
        patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
    )


async def _apply(slot, key: str, kind: str, args: dict, state=None, **producer) -> str:
    rows, audit = _surfaces()
    with rows, audit:
        return await apply_session_directive(
            state or SimpleNamespace(), slot, key, kind, args, **producer
        )


@pytest.mark.asyncio
async def test_a_hand_back_refused_in_a_turn_no_person_started_leads_the_next_prompt(tmp_path):
    # Seen live: a conductor chat handed its loop back in a turn another chat's
    # note started. The tool said "requested" and the notice row reaches the person
    # only, so the agent went on as if the default patrol were back.
    service = AutoNudgeService(base_dir=tmp_path)
    queued: list[dict] = []
    slot = _slot("chat-1", queued)
    try:
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            result = await _apply(
                slot, "dashboard:chat-1", "monitor_update", {"default_patrol": True}
            )
    finally:
        service.stop()

    assert result.startswith(patrol_hand_back.NOT_RESTORED)
    assert "not started by a person" in result
    assert slot._pending_subagent_failures == [_line("monitor_update", RefusalLine.NOT_OWN_TURN)]
    assert queued == [], "no turn is started for it"


@pytest.mark.asyncio
async def test_a_refusal_in_a_loops_wake_leads_the_next_prompt():
    queued: list[dict] = []
    slot = _slot("chat-1", queued)
    result = await _apply(
        slot,
        "dashboard:chat-1",
        "monitor_update",
        {"default_patrol": True},
        producer_is_self_wake=True,
    )

    assert patrol_hand_back.WAKE_NAMES_NO_LOOP in result
    assert slot._pending_subagent_failures == [_line("monitor_update", RefusalLine.GENERIC)]
    assert queued == []


@pytest.mark.asyncio
async def test_the_line_carries_no_text_from_the_call(tmp_path):
    # A revision's new instruction is the caller's text: the line is the kind and
    # the gateway's own refusal, never the arguments.
    service = AutoNudgeService(base_dir=tmp_path)
    slot = _slot("chat-1", [])
    try:
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            result = await _apply(
                slot,
                "dashboard:chat-1",
                "monitor_update",
                {"patch": {"message": f"watch {MARKER}"}},
                producer_is_user_facing=True,
            )
    finally:
        service.stop()

    assert result == "No active monitor loop on this session to update."
    assert slot._pending_subagent_failures == [_line("monitor_update", RefusalLine.NO_LOOP)]
    assert MARKER not in "".join(slot._pending_subagent_failures)


@pytest.mark.asyncio
async def test_only_the_session_that_asked_gets_the_line(tmp_path):
    # Two real slots in one state: the dispatcher writes only to the slot it is handed.
    state = _make_state(tmp_path)
    asking = state.get_or_create_slot("chat-1")
    other = state.get_or_create_slot("chat-2")
    await _apply(
        asking,
        "dashboard:chat-1",
        "monitor_update",
        {"default_patrol": True},
        state=state,
        producer_is_self_wake=True,
    )

    assert asking._pending_subagent_failures == [_line("monitor_update", RefusalLine.GENERIC)]
    assert other._pending_subagent_failures == []


@pytest.mark.asyncio
async def test_refusals_before_the_next_prompt_keep_one_line_each(tmp_path):
    # Retries refused for the same reason add nothing, even when their numbers differ:
    # the list holds one line per kind and reason until a prompt reads it.
    service = AutoNudgeService(base_dir=tmp_path)
    slot = _slot("chat-1", [])
    wake = {"producer_is_self_wake": True}
    person = {"producer_is_user_facing": True}
    try:
        loop = await service.add(slot_key="chat-1", message="Watch it.", idle_secs=300)
        loop.cycle_count = 9
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            for cap in (3, 5):
                await _apply(
                    slot,
                    "dashboard:chat-1",
                    "monitor_update",
                    {"patch": {"max_cycles": cap}},
                    **person,
                )
            for _ in range(2):
                await _apply(
                    slot, "dashboard:chat-1", "monitor_update", {"default_patrol": True}, **wake
                )
            await _apply(slot, "dashboard:chat-1", "chat_tag", {"add": ["x"]})
    finally:
        service.stop()

    assert slot._pending_subagent_failures == [
        _line("monitor_update", RefusalLine.GENERIC),
        _line("chat_tag", RefusalLine.PERSON_ONLY),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("bot", ["member-scout", WORKER_SLOT])
async def test_a_bots_refusal_goes_by_its_queue_alone(bot: str):
    # A Bot's chat and a Bot's worker already read the refusal as a queued turn, so
    # the next prompt does not carry it a second time.
    if bot == WORKER_SLOT:
        note_crewmate_worker_session(WORKER_SLOT, "mem-builder")
    queued: list[dict] = []
    slot = _slot(bot, queued)
    refused = AsyncMock(side_effect=sda._DirectiveDenied("this binding cannot host a loop"))
    try:
        with patch("kiro_crew.dashboard.session_directive_apply._monitor_start", refused):
            await _apply(
                slot,
                f"dashboard:{bot}",
                "monitor_start",
                {"message": "watch the PR", "idle_secs": 600},
                producer_is_user_facing=True,
            )
    finally:
        forget_crewmate_worker_session(WORKER_SLOT)

    assert len(queued) == 1
    _assert_queued_as_a_turn(queued[0])
    assert slot._pending_subagent_failures == []


@pytest.mark.asyncio
async def test_an_applied_stop_in_a_plain_chat_adds_no_line(tmp_path):
    service = AutoNudgeService(base_dir=tmp_path)
    slot = _slot("chat-1", [])
    try:
        await service.add(slot_key="chat-1", message="Watch it.", idle_secs=300)
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            result = await _apply(slot, "dashboard:chat-1", "monitor_stop", {"reason": "done"})
    finally:
        service.stop()

    assert "stopped" in result
    assert slot._pending_subagent_failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opener",
    [
        {"_directive_user_origin": True},
        {"_directive_self_wake": True, "_directive_loop_id": "loop-1"},
    ],
    ids=["a person's message", "a loop's wake"],
)
async def test_the_next_prompt_opens_with_the_refusal_once(tmp_path, monkeypatch, opener: dict):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader

    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.context_builder.build_message = MagicMock(return_value=("task", None))
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()

    async def stream(*args, **kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    provider.stream = stream
    state.sessions.get_or_create = AsyncMock(return_value=(provider, False, True))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    rows, audit = _surfaces()
    with rows, audit:
        await apply_session_directive(
            state,
            slot,
            "dashboard:chat-1",
            "monitor_update",
            {"default_patrol": True},
            producer_is_self_wake=True,
        )
    line = _line("monitor_update", RefusalLine.GENERIC)

    await asyncio.wait_for(chat_runner._run_chat(state, slot, "next", **opener), 30)
    await asyncio.wait_for(chat_runner._run_chat(state, slot, "after", **opener), 30)

    prompts = [call.args[0] for call in state.context_builder.build_message.call_args_list]
    assert len(prompts) == 2
    assert prompts[0].startswith(line)
    assert prompts[0].count(line) == 1
    assert line not in prompts[1], "the line is read once"


# Both dispatcher gates, and an applier that refused by returning text before.


@pytest.mark.asyncio
async def test_a_refusal_at_the_dashboard_only_gate_leads_the_next_prompt():
    slot = _slot("chat-1", [])
    result = await _apply(slot, "cron:nightly", "suggest_followup", {"items": [MARKER]})

    assert result.startswith("Error: suggest_followup only works from a dashboard chat")
    assert slot._pending_subagent_failures == [
        _line("suggest_followup", RefusalLine.DASHBOARD_ONLY)
    ]


@pytest.mark.asyncio
async def test_a_person_only_kind_in_a_turn_nobody_typed_leads_the_next_prompt():
    queued: list[dict] = []
    slot = _slot("chat-1", queued)
    surfaced = MagicMock()
    with (
        patch("kiro_crew.dashboard.state.append_and_surface", surfaced),
        patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
    ):
        result = await apply_session_directive(
            SimpleNamespace(),
            slot,
            "dashboard:chat-1",
            "chat_rename",
            {"title": MARKER},
            producer_turn_actor="cron",
        )

    assert result.startswith("Error: chat_rename only works from a user-facing session")
    assert slot._pending_subagent_failures == [_line("chat_rename", RefusalLine.PERSON_ONLY)]
    # The person's notice row is unchanged: one row, in the gate's own words.
    surfaced.assert_called_once()
    assert surfaced.call_args.args[3].startswith(sda.USER_ORIGIN_REFUSAL_NOTICE_PREFIX)
    assert queued == []


@pytest.mark.asyncio
async def test_a_chat_tag_policy_refusal_leads_the_next_prompt(tmp_path, monkeypatch):
    from kiro_crew.config import paths
    from kiro_crew.dashboard import chat_tag_grants, token_secret

    monkeypatch.setattr(token_secret, "_get_secret", lambda: b"test-signing-key")
    home = tmp_path / "crew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    for name, value in (
        ("_cache", None),
        ("_degraded", None),
        ("_quarantined_this_boot", False),
        ("_quarantine_repaired", False),
    ):
        monkeypatch.setattr(chat_tag_grants, name, value)
    chat_tag_grants.seed_default_grants([])
    chat_tag_grants.refresh_cache()
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.slot_history_key", lambda slot: slot.key)

    class _TagState:  # the tag lock keys a weak map by state, so not a SimpleNamespace
        _tags = [{"id": "customer", "name": "Customer"}]  # no grant row: policy none
        _tags_authoritative = True
        _slots: dict = {}
        push_slots_update = MagicMock()

    state = _TagState()
    slot = SimpleNamespace(
        key="dashboard:chat-1", tags=[], tags_revision="r0", _pending_subagent_failures=[]
    )
    result = await _apply(
        slot,
        "dashboard:chat-1",
        "chat_tag",
        {"add": ["customer"]},
        state=state,
        producer_is_user_facing=True,
    )

    assert result == "Error: tag_policy_denied:customer"
    assert slot.tags == []
    assert slot._pending_subagent_failures == [_line("chat_tag", RefusalLine.GENERIC)]


# The line carries no text from the call, a file or an exception (the sites whose
# refusal text does).


def _stalled(path: str, base_dir: str | None = None) -> str | None:
    from kiro_crew.security import UNVERIFIABLE_PATH_PREFIX

    if MARKER not in path:
        return None
    return f"{UNVERIFIABLE_PATH_PREFIX} (symlink resolution did not complete). Path: {path!r}"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["the path", "a symlink target"])
async def test_a_stalled_project_path_never_reaches_the_line(tmp_path, where: str):
    target = tmp_path / f"repo-{MARKER}"
    target.mkdir()
    project = target
    if where == "a symlink target":
        project = tmp_path / "plain-link"
        os.symlink(target, project)
    slot = _slot("chat-1", [])
    slot.project = ""
    with patch("kiro_crew.security.sensitive_path_refusal", _stalled):
        result = await _apply(
            slot,
            "dashboard:chat-1",
            "set_project",
            {"project": str(project)},
            producer_is_user_facing=True,
        )

    assert MARKER in result, "the refusal itself names the path"
    assert slot.project == ""
    assert slot._pending_subagent_failures == [_line("set_project", RefusalLine.GENERIC)]


@pytest.mark.asyncio
async def test_the_numbers_of_a_refused_revision_never_reach_the_line(tmp_path):
    service = AutoNudgeService(base_dir=tmp_path)
    slot = _slot("chat-1", [])
    surfaced = MagicMock()
    try:
        loop = await service.add(slot_key="chat-1", message="Watch it.", idle_secs=300)
        loop.cycle_count = 5000
        loop.created_ts = time.time() - 90_000
        with (
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch("kiro_crew.dashboard.state.append_and_surface", surfaced),
            patch("kiro_crew.dashboard.session_directive_apply._audit", MagicMock()),
        ):
            results = [
                await apply_session_directive(
                    SimpleNamespace(),
                    slot,
                    "dashboard:chat-1",
                    "monitor_update",
                    {"patch": patch_},
                    producer_is_user_facing=True,
                )
                for patch_ in ({"max_cycles": 4171}, {"max_runtime_secs": 4172})
            ]
    finally:
        service.stop()

    assert "max_cycles=4171" in results[0]
    assert "max_runtime_secs=4172" in results[1]
    assert slot._pending_subagent_failures == [_line("monitor_update", RefusalLine.GENERIC)]
    # Each refusal still writes its one notice row for the person.
    assert surfaced.call_count == 2


async def _structured_refusal(tmp_path, patch_: dict) -> tuple[str, list[str]]:
    service = AutoNudgeService(base_dir=tmp_path)
    slot = _slot("chat-1", [])
    try:
        await service.add_monitor(
            slot_key="chat-1",
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
        )
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            result = await _apply(
                slot,
                "dashboard:chat-1",
                "monitor_update",
                {"patch": patch_},
                producer_is_user_facing=True,
            )
    finally:
        service.stop()
    return result, slot._pending_subagent_failures


def _parser_quoting_its_input(kind: str, target: str, **_kw) -> str:
    # A target parser (a plugin's, say) whose error quotes the target it was given.
    raise ValueError(f"not a pull request: {target}")


@pytest.mark.asyncio
async def test_a_structured_monitors_target_error_never_reaches_the_line(tmp_path):
    with patch(
        "kiro_crew.monitoring.targets.normalize_pull_request_target", _parser_quoting_its_input
    ):
        result, lines = await _structured_refusal(tmp_path, {"target": f"not a pr {MARKER}"})

    assert MARKER in result, "the target parser's error quotes the call"
    assert lines == [_line("monitor_update", RefusalLine.GENERIC)]


@pytest.mark.asyncio
async def test_a_structured_monitors_objective_never_reaches_the_line(tmp_path):
    async def _refuses_the_objective(**kw):
        return None, f"unknown objective {kw['patch']['objective']!r}", 400

    with patch("kiro_crew.autonudge_authz.authorize_and_update_monitor", _refuses_the_objective):
        result, lines = await _structured_refusal(tmp_path, {"objective": f"objective-{MARKER}"})

    assert MARKER in result, "the record's error quotes the call"
    assert lines == [_line("monitor_update", RefusalLine.GENERIC)]


@pytest.mark.asyncio
async def test_a_bot_check_that_raises_leaves_the_refusal_as_it_was():
    slot = _slot("chat-1", [])
    with patch("kiro_crew.members.is_member_session_key", side_effect=RuntimeError("boom")):
        result = await _apply(
            slot,
            "dashboard:chat-1",
            "monitor_update",
            {"default_patrol": True},
            producer_is_self_wake=True,
        )

    assert patrol_hand_back.WAKE_NAMES_NO_LOOP in result
    assert slot._pending_subagent_failures == []


# The closed set, held by the code's structure.

_REFUSAL_FILES = (
    "session_directive_apply.py",
    "session_directive_apply_monitor.py",
    "session_directive_apply_slot.py",
    "session_directive_apply_outcome.py",
    "patrol_hand_back.py",
)
# Refusal constructors whose second positional argument is the line's reason.
_LINE_SECOND = {"_DirectiveDenied", "HandBackLeftNoLoop", "HandBackLeftOtherLoop", "_denied"}
# Refusal constructors that take the line only by keyword or from their class.
_LINE_KEYWORD = {"_StopRefused", "_deny", "_store_refusal", "_policy_refusal"}


def _names_a_member(node: ast.AST, typed: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in typed
    if not (isinstance(node, ast.Attribute) and node.attr in RefusalLine.__members__):
        return False
    owner = node.value
    return (isinstance(owner, ast.Name) and owner.id == "RefusalLine") or (
        isinstance(owner, ast.Attribute) and owner.attr == "RefusalLine"
    )


def test_every_refusal_line_is_a_declared_constant():
    src = Path(inspect.getfile(sda)).parent
    outcome = ast.parse((src / "session_directive_apply_outcome.py").read_text())
    enum_class = next(
        n for n in ast.walk(outcome) if isinstance(n, ast.ClassDef) and n.name == "RefusalLine"
    )
    members = [n for n in enum_class.body if isinstance(n, ast.Assign)]
    assert {m.targets[0].id for m in members} == set(RefusalLine.__members__)
    for member in members:
        # One literal: no f-string, format, % or concatenation.
        assert isinstance(member.value, ast.Constant), member.targets[0].id
        assert isinstance(member.value.value, str), member.targets[0].id

    sites = 0
    for name in _REFUSAL_FILES:
        tree = ast.parse((src / name).read_text())
        # A name may stand for a member only as a parameter annotated RefusalLine.
        typed: dict[int, set[str]] = {}
        for func in ast.walk(tree):
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = {
                    a.arg
                    for a in func.args.args + func.args.kwonlyargs
                    if a.annotation is not None and "RefusalLine" in ast.unparse(a.annotation)
                }
                for node in ast.walk(func):
                    typed[id(node)] = params
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                for stmt in node.body:
                    if isinstance(stmt, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "line" for t in stmt.targets
                    ):
                        assert _names_a_member(stmt.value, set()), f"{name}:{stmt.lineno}"
            if not isinstance(node, ast.Call):
                continue
            func_node = node.func
            callee = func_node.attr if isinstance(func_node, ast.Attribute) else ""
            callee = callee or (func_node.id if isinstance(func_node, ast.Name) else "")
            if callee not in _LINE_SECOND | _LINE_KEYWORD:
                continue
            sites += 1
            given = [k.value for k in node.keywords if k.arg == "line"]
            if callee in _LINE_SECOND:
                given += node.args[1:2]
            for value in given:
                assert _names_a_member(
                    value, typed.get(id(node), set())
                ), f"{name}:{node.lineno} builds the line's reason: {ast.unparse(value)}"
    assert sites >= 60, "the walk found the refusal sites"

    # The line itself is the kind and the member's value, and nothing else.
    helper = next(
        n
        for n in ast.walk(outcome)
        if isinstance(n, ast.FunctionDef) and n.name == "_refusal_leads_next_prompt"
    )
    pieces = {
        ast.unparse(v.value)
        for f in ast.walk(helper)
        if isinstance(f, ast.JoinedStr)
        for v in f.values
        if isinstance(v, ast.FormattedValue)
    }
    assert pieces == {"AUTOMATION_NOTICE_PREFIX", "kind", "refusal.line.value"}


def test_a_refusal_given_anything_but_a_member_takes_the_generic_line():
    assert sda._DirectiveDenied("text", f"built {MARKER}").line is RefusalLine.GENERIC  # type: ignore[arg-type]
    assert sda._DirectiveDenied("text").line is RefusalLine.GENERIC
    assert str(sda._DirectiveDenied("text", RefusalLine.NO_LOOP)) == "text"


@pytest.mark.asyncio
async def test_a_kind_outside_the_directive_set_adds_no_line():
    slot = _slot("chat-1", [])
    sda._refusal_leads_next_prompt(slot, "dashboard:chat-1", MARKER, sda._DirectiveDenied("x"))

    assert slot._pending_subagent_failures == []
