"""A chat whose transcript Crew remakes keeps the origin it was opened with.

While a chat lives in memory its file can be lost. Every full save of it is then
refused as a delete (the delete-won guard in ``slot_persistence/write_guards.py``),
and the next write that finds no file creates a fresh first line: the turn's
binder, or a row a workflow or cron result lands in the open tab. That line is
what a restart restores the chat from, so it carries the chat's own origin. A chat
with no origin still gets none, an app's chat still gets ``app``, and nothing
turns a missing origin into ``user``. The close hand-over drain is not a third
road: for a chat that saved before it refuses, as the full save does, and it
mints a first line only for a chat that never observed a file.

The OpenAI-compatible route minting a chat under a caller-named id declares the
origin the plain send declares for the same key.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_agent_selection_helpers import _finished, _turn_state
from chat_test_helpers import _make_state, drain_background_tasks
from test_openai_compat import _make_request, _make_slot
from test_openai_compat import _make_state as _openai_state

from kiro_crew.config import loader
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import chat_handlers, chat_runner, openai_compat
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
    restored_state, restored = _restored(home, monkeypatch, turn_state=True)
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "declared"),
    [("person", SlotOrigin.USER), ("cron", None), ("sandboxed", None)],
)
async def test_the_openai_route_declares_the_origin_the_plain_send_declares(caller, declared):
    """A person's mint is USER; a cron or a sandboxed process declares nothing, as before."""
    slot = _make_slot()
    state = _openai_state(slot)
    state._slots = {}
    request = _make_request(
        {
            "id": KEY,
            "model": "kiro",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": False,
        },
        state,
    )

    async def fake_run_chat(_state, _slot, _prompt, **_kwargs):
        slot._pending.append({"role": "assistant", "content": "hi"})
        slot._pending.append({"cls": "done"})
        slot.event.set()

    with (
        patch.object(openai_compat, "_run_chat", side_effect=fake_run_chat),
        patch(
            "kiro_crew.dashboard.handlers._shared_route_guards.cron_slot_creator",
            new=AsyncMock(return_value="cron:job-1" if caller == "cron" else ""),
        ),
        patch(
            "kiro_crew.dashboard.sandboxed_internal_caller.is_sandboxed_internal_caller",
            new=AsyncMock(return_value=caller == "sandboxed"),
        ),
    ):
        await openai_compat.api_completions(request)

    state.get_or_create_slot.assert_called_once()
    assert state.get_or_create_slot.call_args.args == (KEY,)
    assert state.get_or_create_slot.call_args.kwargs.get("origin") == declared
