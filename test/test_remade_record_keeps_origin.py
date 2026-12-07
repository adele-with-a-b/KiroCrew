"""A chat whose transcript Crew remakes keeps the origin it was opened with.

While a chat lives in memory its file can be lost. Every full save of it is then
refused as a delete (the delete-won guard in ``slot_persistence/write_guards.py``),
and the next write that finds no file creates a fresh first line: the turn's
binder, an agent switch, a cron fire's binding, or a row a workflow or cron
result lands in the open tab. That line is what a restart restores the chat from,
so it carries the chat's own origin: a writer that holds the chat names it, and
every other line creator asks the dashboard's lookup by history key
(``kiro_crew/history_live_origin.py``). A chat with no origin still gets none, an
app's chat gets ``app``, and nothing turns a missing origin into ``user``. The
close hand-over drain is not a road: for a chat that saved before it refuses, as
the full save does.

The OpenAI-compatible route declares ``user`` for a chat it mints under a
caller-named id only for a signed-in dashboard user and only when the key has no
saved first line; every other caller declares none.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_agent_selection_helpers import _finished, _turn_state
from chat_test_helpers import _make_state, drain_background_tasks
from test_openai_compat import _make_request, _make_slot
from test_openai_compat import _make_state as _openai_state

from kiro_crew.config import loader
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import chat_handlers, chat_runner, openai_compat
from kiro_crew.dashboard.chat_api.slot_guards import _record_explicit_agent_selection
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
    append_window_rows,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.dashboard.workflow_inject import inject_workflow_result
from kiro_crew.dashboard.ws_event_scope import _slot_visible
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution
from kiro_crew.history import ConversationLog

KEY = "chat-1"
APP = "app-a"

# The three kinds of chat in memory: a person's dashboard tab, an app's chat, and a
# chat that declared no origin (a channel chat, a workflow tab, a task run).
ORIGINS = {"user": SlotOrigin.USER, "app": SlotOrigin.APP, "none": ""}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One data home for the dashboard state and the history layer's own log."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    loader._invalidate_config_cache()
    return tmp_path


def _first_line(path: Path) -> dict:
    return json.loads(path.read_text().splitlines()[0])


def _live_chat_whose_file_is_lost(state, kind: str):
    """A chat that saved once, still in memory, whose file is then removed."""
    if kind == "app":
        slot = state.get_or_create_slot(KEY, app=APP)
    else:
        slot = state.get_or_create_slot(KEY, origin=ORIGINS[kind] or None)
    assert slot._origin == ORIGINS[kind]
    slot.append("user", "first question")
    assert _save_slot_to_history(state, slot, force=True) is True
    path = state.conversation_log._path(slot_history_key(slot))
    assert _first_line(path).get("origin", "") == ORIGINS[kind]
    assert slot._disk_meta_created_at
    path.unlink()
    return slot, path


def _install_live_lookup(state) -> None:
    """Install the history layer's origin lookup for *state*, as the dashboard does at start."""
    from kiro_crew.dashboard.live_origin import install_for

    install_for(state)


TEMPLATE = "kirocrew"


def _template_bindings():
    """A plain template pick, the shape an agent switch records."""
    return SimpleNamespace(
        selection_kind="template",
        resolved_alias=TEMPLATE,
        requested_resolved=True,
        kiro_agent=TEMPLATE,
        memory_store_name="default",
        selection_revision="",
        execution_context=None,
    )


def _execution() -> ExecutionContext:
    return ExecutionContext(
        None, MemoryStoreRef("default"), "template", TEMPLATE, "persistent", "", TEMPLATE
    )


def _restored(home: Path, monkeypatch: pytest.MonkeyPatch, *, turn_state: bool = False):
    """The chat as the next restart rebuilds it from its file."""
    fresh = _turn_state(home, monkeypatch) if turn_state else _make_state(home)
    fresh.conversation_log = ConversationLog()
    slot = _rehydrate_slot_from_history(fresh, KEY)
    assert slot is not None
    return fresh, slot


def _named_to_an_app_holding_user_chats(state, slot) -> bool:
    return _slot_visible(slot, "other-app", frozenset({"slots:user"}), state)


# -- the delete still wins ---------------------------------------------------


def test_a_full_save_after_the_file_is_gone_is_still_refused(home):
    """The person's delete while a turn runs must win: nothing here moves the guard."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    slot, path = _live_chat_whose_file_is_lost(state, "user")
    slot.append("user", "a row after the delete")
    slot._dirty = True

    assert _save_slot_to_history(state, slot, force=True) is False
    assert not path.exists()


# -- the writers that remake the line ----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(ORIGINS))
async def test_the_turn_after_the_loss_remakes_the_line_with_the_chats_origin(
    home, monkeypatch, kind
):
    """The turn's binder creates the line; the turn's own full save is refused."""
    state = _turn_state(home, monkeypatch)
    state.conversation_log = ConversationLog()
    slot, path = _live_chat_whose_file_is_lost(state, kind)

    await _finished(chat_runner._run_chat(state, slot, "Next."), "the chat turn")
    await _finished(drain_background_tasks(state), "the background tasks draining")

    assert path.exists()
    assert _first_line(path).get("origin", "") == ORIGINS[kind]
    # Only the full save records the owner app; a remade line names none.
    assert "app" not in _first_line(path)
    restored_state, restored = _restored(home, monkeypatch, turn_state=True)
    assert restored._origin == ORIGINS[kind]
    assert _named_to_an_app_holding_user_chats(restored_state, restored) is (kind == "user")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(ORIGINS))
async def test_an_agent_switch_after_the_loss_remakes_the_line_with_the_chats_origin(
    home, monkeypatch, kind
):
    """Lose the file, switch agent, restart: the switch's record creates the line.

    The switch records through ``record_agent_selection(replace=True)`` as
    ``chat_api/agent_switch.py`` does, naming no origin; the line it creates asks
    the dashboard's lookup, which finds the chat in memory.
    """
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    slot, path = _live_chat_whose_file_is_lost(state, kind)

    await _record_explicit_agent_selection(
        slot_history_key(slot),
        TEMPLATE,
        _template_bindings(),
        config=SimpleNamespace(),
        memory_mode=slot.memory_mode,
        app=slot._app or "",
    )

    assert path.exists()
    assert _first_line(path).get("origin", "") == ORIGINS[kind]
    assert "app" not in _first_line(path)
    restored_state, restored = _restored(home, monkeypatch)
    assert restored._origin == ORIGINS[kind]
    assert _named_to_an_app_holding_user_chats(restored_state, restored) is (kind == "user")


@pytest.mark.asyncio
async def test_the_close_hand_over_of_a_chat_whose_file_was_lost_writes_nothing(home, monkeypatch):
    """The drain is no third road: a chat that saved before and lost its file stays deleted.

    Its full save is refused by the delete-won guard, and the append-safe arm
    refuses the same way (``chat_api/handover_drain.py``); the takeover arm is
    pinned beside a takeover in ``test_slot_close_recreation_race_takeover_ordering``.
    """
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    monkeypatch.setattr(state, "notify", MagicMock())
    slot, path = _live_chat_whose_file_is_lost(state, "user")
    state._slots.pop(slot.key)
    slot.append("user", "a row after the delete")

    drained = await _finished(
        chat_handlers._persist_handover_tail(state, slot.key, slot), "the hand-over drain"
    )

    assert drained.rows_committed is False
    assert not path.exists()


@pytest.mark.parametrize("kind", sorted(ORIGINS))
@pytest.mark.parametrize("memory_mode", ["persistent", "temporary"])
def test_the_close_hand_over_of_a_chat_that_never_saved_creates_its_line_with_its_origin(
    home, monkeypatch, kind, memory_mode
):
    """A chat closed before its first save mints its line in the drain, origin included."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    if kind == "app":
        slot = state.get_or_create_slot(KEY, app=APP)
    else:
        slot = state.get_or_create_slot(KEY, origin=ORIGINS[kind] or None)
    slot.memory_mode = memory_mode
    slot.append("user", "first question")
    log = state.conversation_log
    history_key = slot_history_key(slot)
    path = log._path(history_key)
    assert not path.exists() and not slot._disk_meta_created_at

    with log.atomic_appends(history_key):
        appended = append_window_rows(
            log, slot, history_key, list(slot.messages), live_session=history_key
        )

    assert appended == 1
    line = _first_line(path)
    assert line.get("origin", "") == ORIGINS[kind]
    assert line.get("memory_mode", "persistent") == memory_mode
    _, restored = _restored(home, monkeypatch)
    assert restored._origin == ORIGINS[kind]


@pytest.mark.parametrize("kind", sorted(ORIGINS))
def test_a_workflow_result_landing_in_the_live_chat_remakes_the_line_with_its_origin(
    home, monkeypatch, kind
):
    """The result row is appended to the open chat and creates the line."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    slot, path = _live_chat_whose_file_is_lost(state, kind)
    snapshot = {
        "run_id": "wf-1",
        "name": "flow-1",
        "status": "finished",
        "result": {"ok": True},
        "session_key": slot_history_key(slot),
    }

    assert inject_workflow_result(state, "wf-1", snapshot) is True

    assert _first_line(path).get("origin", "") == ORIGINS[kind]
    assert "app" not in _first_line(path)
    _, restored = _restored(home, monkeypatch)
    assert restored._origin == ORIGINS[kind]


def test_a_cron_run_landing_in_its_live_tab_remakes_the_line_with_the_tabs_origin(home):
    """The run's grouped rows create the line, named ``cron`` as the tab is."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    job = CronJob(id="job42", name="job 42", message="Say hello.")
    job.set_run_result("the first result")
    inject_cron_result_to_dashboard(state, job, "the first result", history=[])
    slot = state.get_slot("cron-job42")
    assert slot is not None and slot._origin == SlotOrigin.CRON
    assert _save_slot_to_history(state, slot, force=True) is True
    path = state.conversation_log._path(slot_history_key(slot))
    assert _first_line(path)["origin"] == SlotOrigin.CRON
    path.unlink()

    job.set_run_result("the second result")
    inject_cron_result_to_dashboard(state, job, "the second result", history=[])

    assert _first_line(path).get("origin", "") == SlotOrigin.CRON


def test_a_cron_fire_after_the_loss_remakes_the_line_named_cron_before_its_result(
    home, monkeypatch
):
    """Lose the file, fire, inject, restart: the fire's binding creates the line first.

    ``slack/gateway_runtime/cron_fire.py`` binds ``cron:<id>`` at every fire, before
    the run, naming no origin; the line it creates asks the dashboard's lookup,
    which finds the open cron tab.
    """
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    job = CronJob(id="job42", name="job 42", message="Say hello.")
    job.set_run_result("the first result")
    inject_cron_result_to_dashboard(state, job, "the first result", history=[])
    slot = state.get_slot("cron-job42")
    assert slot is not None and slot._origin == SlotOrigin.CRON
    assert slot_history_key(slot) == "cron:job42"
    assert _save_slot_to_history(state, slot, force=True) is True
    path = state.conversation_log._path("cron:job42")
    path.unlink()

    bind_session_execution("cron:job42", _execution())
    assert _first_line(path).get("origin", "") == SlotOrigin.CRON
    job.set_run_result("the second result")
    inject_cron_result_to_dashboard(state, job, "the second result", history=[])

    # A restart rebuilds the tab from this line, reading ``origin`` off it as every
    # restore does (``slot_persistence/metadata_codec.py``, ``slot_args``).
    assert _first_line(path).get("origin", "") == SlotOrigin.CRON


def test_a_workflow_result_for_a_transcript_the_live_chat_does_not_hold_names_no_origin(home):
    """The originating chat now reads another transcript: the row it creates names nothing."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    slot = state.get_or_create_slot(KEY, origin=SlotOrigin.USER)
    slot.linked_session_key = "dashboard:another-chat"
    session_key = f"dashboard:{KEY}"
    snapshot = {
        "run_id": "wf-1",
        "name": "flow-1",
        "status": "finished",
        "result": {"ok": True},
        "session_key": session_key,
    }

    assert inject_workflow_result(state, "wf-1", snapshot) is True

    assert "origin" not in _first_line(state.conversation_log._path(session_key))


def test_a_workflow_result_whose_chat_is_gone_lands_in_a_fallback_with_no_origin(home):
    """The fallback tab is not the chat the transcript belongs to: the row names nothing."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    session_key = f"dashboard:{KEY}"
    snapshot = {
        "run_id": "wf-1",
        "name": "flow-1",
        "status": "finished",
        "result": {"ok": True},
        "session_key": session_key,
    }

    assert inject_workflow_result(state, "wf-1", snapshot) is True

    fallback = state.get_slot("workflow-wf-1")
    assert fallback is not None and fallback._origin == ""
    assert "origin" not in _first_line(state.conversation_log._path(session_key))


# -- the lookup by history key -------------------------------------------------


def test_with_no_dashboard_installed_a_created_line_names_no_origin(home):
    log = ConversationLog()

    log.append("dashboard:fresh", "user", "hello")
    bind_session_execution("dashboard:bound", _execution())

    assert "origin" not in _first_line(log._path("dashboard:fresh"))
    assert "origin" not in _first_line(log._path("dashboard:bound"))


def test_two_live_chats_of_different_origins_on_one_transcript_name_none(home):
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    person = state.get_or_create_slot(KEY, origin=SlotOrigin.USER)
    other = state.get_or_create_slot("chat-2", app=APP)
    other.linked_session_key = slot_history_key(person)

    bind_session_execution(slot_history_key(person), _execution())

    assert "origin" not in _first_line(state.conversation_log._path(slot_history_key(person)))


def test_a_live_chat_with_no_origin_adds_none_and_a_named_origin_wins(home):
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    log = state.conversation_log
    state.get_or_create_slot(KEY)
    state.get_or_create_slot("chat-2", origin=SlotOrigin.USER)

    log.append(f"dashboard:{KEY}", "user", "hello")
    log.append("dashboard:chat-2", "user", "hello", origin=SlotOrigin.APP)

    assert "origin" not in _first_line(log._path(f"dashboard:{KEY}"))
    assert _first_line(log._path("dashboard:chat-2"))["origin"] == SlotOrigin.APP


# -- the history layer names the origin only on a line it creates -------------


@pytest.mark.parametrize("writer", ["append", "append_if_absent"])
def test_an_append_names_the_origin_only_on_the_line_it_creates(tmp_path, writer):
    log = ConversationLog(base_dir=tmp_path)
    write = getattr(log, writer)

    write("dashboard:fresh", "user", "hello", origin=SlotOrigin.USER)
    assert _first_line(log._path("dashboard:fresh"))["origin"] == SlotOrigin.USER

    log.append("dashboard:older", "user", "hello")
    write("dashboard:older", "assistant", "hi", origin=SlotOrigin.USER)
    assert "origin" not in _first_line(log._path("dashboard:older"))


def test_the_binder_names_the_origin_only_on_the_line_it_creates(home):
    execution = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew", "persistent", "", "kirocrew"
    )
    log = ConversationLog()

    bind_session_execution("dashboard:fresh", execution, origin=SlotOrigin.USER)
    assert _first_line(log._path("dashboard:fresh"))["origin"] == SlotOrigin.USER

    log.append("dashboard:older", "user", "hello")
    bind_session_execution("dashboard:older", execution, origin=SlotOrigin.USER)
    assert "origin" not in _first_line(log._path("dashboard:older"))


# -- the OpenAI-compatible route ----------------------------------------------


# The marks the auth layer leaves on a request (``dashboard/token_auth.py``): a
# validated dashboard sign-in, the internal secret (a cron and a sandboxed process
# arrive on it), and an app's token.
DASHBOARD_USER = {"app": "", "is_dashboard_user": True}
INTERNAL_SECRET = {"internal_auth": True}
APP_TOKEN = {"app": APP, "is_dashboard_user": False}

# What the sandboxed-caller and cron-creator checks would say for each caller. The
# route asks neither now; they are patched so a call to them could not decide.
CALLERS = {
    "dashboard-user": (DASHBOARD_USER, "", False, SlotOrigin.USER),
    "internal-secret": (INTERNAL_SECRET, "", False, None),
    "cron": (INTERNAL_SECRET, "cron:job-1", False, None),
    "sandboxed": (INTERNAL_SECRET, "", True, None),
    "app-token": (APP_TOKEN, "", False, None),
}


async def _openai_mint(
    state, marks: dict, *, cron: str = "", sandboxed: bool = False, key: str = KEY
):
    """One blocking completion under the caller-named id *key*, with *marks* on it."""
    slot = _make_slot()
    request = _make_request(
        {
            "id": key,
            "model": "kiro",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": False,
        },
        state,
    )
    request.get = MagicMock(side_effect=lambda k, d="": marks.get(k, d))
    state.get_or_create_slot.return_value = slot

    async def fake_run_chat(_state, _slot, _prompt, **_kwargs):
        slot._pending.append({"role": "assistant", "content": "hi"})
        slot._pending.append({"cls": "done"})
        slot.event.set()

    with (
        patch.object(openai_compat, "_run_chat", side_effect=fake_run_chat),
        patch(
            "kiro_crew.dashboard.handlers._shared_route_guards.cron_slot_creator",
            new=AsyncMock(return_value=cron),
        ),
        patch(
            "kiro_crew.dashboard.sandboxed_internal_caller.is_sandboxed_internal_caller",
            new=AsyncMock(return_value=sandboxed),
        ),
    ):
        await openai_compat.api_completions(request)

    state.get_or_create_slot.assert_called_once()
    assert state.get_or_create_slot.call_args.args == (key,)
    return state.get_or_create_slot.call_args.kwargs.get("origin")


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", list(CALLERS))
async def test_the_openai_route_declares_user_only_for_a_signed_in_dashboard_user(tmp_path, caller):
    """A dashboard user's mint is USER; the internal secret's, a cron's, a sandboxed
    process's and an app's are none."""
    marks, cron, sandboxed, declared = CALLERS[caller]
    state = _openai_state(_make_slot())
    state._slots = {}
    state.conversation_log = ConversationLog(base_dir=tmp_path)

    assert await _openai_mint(state, marks, cron=cron, sandboxed=sandboxed) == declared


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_origin", [SlotOrigin.APP, ""])
async def test_naming_the_key_of_a_saved_chat_on_the_openai_route_relabels_nothing(
    tmp_path, saved_origin
):
    """A saved chat of another origin, or of none, keeps its line: no origin is declared."""
    log = ConversationLog(base_dir=tmp_path)
    log.append(f"dashboard:{KEY}", "user", "an older question", origin=saved_origin)
    before = log._path(f"dashboard:{KEY}").read_text()
    state = _openai_state(_make_slot())
    state._slots = {}
    state.conversation_log = log

    assert await _openai_mint(state, DASHBOARD_USER) is None
    assert log._path(f"dashboard:{KEY}").read_text() == before
    assert _first_line(log._path(f"dashboard:{KEY}")).get("origin", "") == saved_origin


# The route's id grammar refuses a '.', so a Slack thread's stem never reaches the
# mint; a stem of digits, as another channel's is, does.
CHANNEL_KEY = "discord:1783733803877979"


@pytest.mark.asyncio
async def test_a_dashboard_user_naming_a_saved_channel_conversation_relabels_nothing(home):
    """A channel-stem id is the channel's conversation, whose transcript is another file.

    ``get_or_create_slot`` binds a slot named by the stem to the channel's own
    session key, so the route declares nothing, and the slot's own full save leaves
    the channel line's origin as it was. The mint and the save are the real ones,
    fed what the route declared.
    """
    from kiro_crew.history import _safe_key

    stem = _safe_key(CHANNEL_KEY)
    real = _make_state(home)
    real.conversation_log = ConversationLog()
    real.sessions.channel_key_for_stem = lambda _stem: CHANNEL_KEY
    log = real.conversation_log
    log.append(CHANNEL_KEY, "user", "hello from the thread")
    await asyncio.to_thread(log.update_metadata, CHANNEL_KEY, {"tab_id": "aaaabbbbcccc"})
    saved_origin = _first_line(log._path(CHANNEL_KEY)).get("origin", "")
    route_state = _openai_state(_make_slot())
    route_state._slots = real._slots
    route_state.conversation_log = log

    declared = await _openai_mint(route_state, DASHBOARD_USER, key=stem)

    assert declared is None
    slot = real.get_or_create_slot(stem, origin=declared)
    assert slot_history_key(slot) == CHANNEL_KEY
    slot.append("user", "a question from the dashboard")
    assert _save_slot_to_history(real, slot, force=True) is True
    assert _first_line(log._path(CHANNEL_KEY)).get("origin", "") == saved_origin


# -- each side of the lookup, and only where a line is created -----------------


@pytest.mark.parametrize("kind", ["user", "app"])
def test_an_append_naming_no_origin_remakes_a_lost_line_with_the_live_chats_origin(home, kind):
    """A writer that holds no chat names none; the line its append creates asks."""
    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    slot, path = _live_chat_whose_file_is_lost(state, kind)

    state.conversation_log.append(slot_history_key(slot), "assistant", "a row from elsewhere")

    assert _first_line(path).get("origin", "") == ORIGINS[kind]


def test_the_lookup_never_gives_an_existing_line_an_origin(home):
    """A line saved with no origin keeps none, whatever the live chat on its key is."""
    from kiro_crew.history_live_origin import live_origin

    state = _make_state(home)
    state.conversation_log = ConversationLog()
    _install_live_lookup(state)
    log = state.conversation_log
    key = f"dashboard:{KEY}"
    log.append(key, "user", "an older question")
    state.get_or_create_slot(KEY, origin=SlotOrigin.USER)
    assert live_origin(key) == SlotOrigin.USER

    log.append(key, "assistant", "a reply")
    log.append_if_absent(key, "assistant", "another reply")
    log.update_metadata(key, {"title": "a title"})
    bind_session_execution(key, _execution())

    assert "origin" not in _first_line(log._path(key))
