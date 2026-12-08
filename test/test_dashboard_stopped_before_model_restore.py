"""A request a Stop ended before the model read it reaches the chat's next turn, once.

The rig of ``test_dashboard_first_turn_cancel_restore``: ``_run_chat`` on a real
``SessionManager``, ``ConversationLog``, ``ContextBuilder``, history replay and stop
handlers, with only the ACP child scripted (``fake_provider``). Its ``cancel``
answers ``"no_turn"``, what a provider holding no turn answers, so a press made
while the turn is still being prepared finds nothing to cancel there, the press's
own tails end the turn, and the next prompt is the one a provider would read.

A turn is held where a real one waits: in fair admission (``turn_gate.admit_turn``),
in its session claim, or in its prompt hooks, each on an event the test releases.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import streams, web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state, await_successor, run_as_slot_task
from real_session_manager import fake_provider, real_sessions

from kiro_crew.acp.types import STOP_REASON_CANCELLED
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly.markers import _MULTIBYTE_TABLE
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_handlers import api_chat_slot_interrupt, stop_slot_turn
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.history import ConversationLog
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import await_until

#: Longer than the 2,000-character cut the cancelled-turn restore puts on a request.
REQUEST = "Draft the ZZUNREAD-42 release notes. " + " ".join(f"item-{i}" for i in range(400))
CARD = "Then file ZZUNREAD-43 for the follow-up. " + " ".join(f"part-{i}" for i in range(400))
#: The not-read header as the provider receives it: ``build_message`` folds the whole
#: prompt through ``_MULTIBYTE_TABLE``, so the em dash ``stopped_unread_preamble``
#: writes arrives as ``--``, as the cancelled-turn header's does.
NOT_READ = "[PREVIOUS REQUEST WAS STOPPED BEFORE YOU READ IT — context restore]".translate(
    _MULTIBYTE_TABLE
)
CANCELLED = "[PREVIOUS TURN WAS CANCELLED BY THE USER"


def _block(text: str) -> str:
    """How the not-read restore carries *text*: whole, then its separator or its closer."""
    return f"Stopped user request:\n{text}\n"


class _Hold:
    """One wait the next matching turn parks on until the test releases it."""

    def __init__(self) -> None:
        self.target: str | None = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    def arm(self, target: str) -> None:
        self.target = target

    def takes(self, text: object) -> bool:
        """Whether this call is the armed one; disarms on it."""
        if self.target is None or self.target not in str(text):
            return False
        self.target = None
        return True

    async def park(self) -> None:
        self.entered.set()
        await await_until(self.release, what="the held turn's release")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A dashboard chat whose provider records each prompt and holds no turn to cancel."""
    from kiro_crew.shared_crew import turn_gate

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.title_then_refresh", AsyncMock())
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.generate_session_summary", AsyncMock())
    log = ConversationLog(base_dir=tmp_path / "history")
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "memory"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
        conversation_log=log,
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.conversation_log = log
    hold = _Hold()

    async def _fire(event: str, context: Any, **_kwargs: Any) -> list[str]:
        if event == "UserPromptSubmit" and hold.takes(context):
            await hold.park()
        return []

    hook_store = MagicMock()
    hook_store.fire = AsyncMock(side_effect=_fire)
    state._hook_store = hook_store
    prompts: list[str] = []

    async def _answer(prompt, *_args, **_kwargs):
        prompts.append(str(prompt))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client = fake_provider()
    client.cancel = AsyncMock(return_value="no_turn")
    client.stream = _answer
    state.sessions = real_sessions(client)
    admit = turn_gate.admit_turn
    admission = _Hold()

    async def _admit(**kwargs: Any) -> Any:
        if admission.takes(kwargs.get("text", "")):
            await admission.park()
            return None
        return await admit(**kwargs)

    monkeypatch.setattr(turn_gate, "admit_turn", _admit)
    slot = state.get_or_create_slot("stopped-unread")
    yield SimpleNamespace(
        state=state,
        slot=slot,
        client=client,
        prompts=prompts,
        answer=_answer,
        admission=admission,
        hooks=hold,
    )
    admission.release.set()
    hold.release.set()


async def _ended(task: asyncio.Future) -> None:
    """Wait for *task* to end, a cancelled one included."""
    await await_until(asyncio.gather(task, return_exceptions=True), what="the stopped turn")


def _send(chat, text: str) -> asyncio.Task:
    """Send *text* the way the chat route does (the user row first) and start its turn."""
    chat.slot.append("user", text, "msg msg-u")
    task = asyncio.ensure_future(_run_chat(chat.state, chat.slot, text))
    chat.slot.task = task
    return task


async def _answered_turn(chat, text: str) -> str:
    """Run *text* to a normal answer and return the prompt the provider received."""
    before = len(chat.prompts)
    chat.slot.append("user", text, "msg msg-u")
    await run_as_slot_task(chat.slot, _run_chat(chat.state, chat.slot, text))
    await asyncio.gather(*chat.state._background_tasks)
    assert len(chat.prompts) == before + 1, "the turn must dispatch exactly one prompt"
    return chat.prompts[-1]


async def _warm(chat) -> None:
    """Answer one turn, so the next prompt carries no history replay."""
    await _answered_turn(chat, "an earlier question")
    key = effective_session_key(chat.slot)
    assert chat.state.sessions.first_turn_history_owed_pending(key) is False


async def _stopped_in_admission(chat, text: str = REQUEST) -> None:
    """Send *text* and Stop it while fair admission holds its turn."""
    before = len(chat.prompts)
    chat.admission.arm(text)
    task = _send(chat, text)
    await await_until(chat.admission.entered, what="the turn held in admission")
    await stop_slot_turn(chat.state, chat.slot)
    await _ended(task)
    assert len(chat.prompts) == before, "the stopped turn reached the provider"


def _interrupt_request(state: Any, slot_key: str, queue_id: str) -> web.Request:
    app = web.Application()
    app["state"] = state
    body = json.dumps({"queue_id": queue_id}).encode()
    payload = streams.StreamReader(MagicMock(), 2**16, loop=asyncio.get_running_loop())
    payload.feed_data(body)
    payload.feed_eof()
    return make_mocked_request(
        "POST",
        f"/api/chat/slots/{slot_key}/interrupt",
        headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        match_info={"slot": slot_key},
        app=app,
        payload=payload,
    )


def test_the_context_metering_counts_the_not_read_restore_as_the_stop_restore() -> None:
    """Its bytes are the ``cancelled_turn`` block's, not the request header's."""
    from kiro_crew.context_blocks import USER_LABEL, split_blocks

    restore = (
        f"{NOT_READ}\nThe user request below was stopped before it reached you.\n\n"
        "Stopped user request:\nan earlier request\n[END PREVIOUS REQUEST]\n\n"
    )
    prompt = restore + "[CURRENT USER REQUEST -- respond]\ncontinue"

    out = split_blocks(prompt, user_chars=len("continue"))

    assert "cancelled_turn" in out
    assert out[USER_LABEL] == len("continue")
    assert sum(out.values()) == len(prompt)


@pytest.mark.asyncio
async def test_a_request_stopped_while_preparing_reaches_the_next_prompt_whole_once(chat):
    assert len(REQUEST) > 2000
    await _warm(chat)
    await _stopped_in_admission(chat)

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(_block(REQUEST)) == 1, "the stopped request is not carried whole, once"
    assert prompt.count(NOT_READ) == 1
    assert f"User: {REQUEST}" not in prompt
    assert CANCELLED not in prompt, "the model never had the turn: it was not cancelled"


@pytest.mark.asyncio
async def test_the_turn_after_does_not_carry_the_stopped_request_again(chat):
    await _warm(chat)
    await _stopped_in_admission(chat)
    carried = await _answered_turn(chat, "next")
    assert _block(REQUEST) in carried

    prompt = await _answered_turn(chat, "and after that")

    assert NOT_READ not in prompt
    assert _block(REQUEST) not in prompt


@pytest.mark.asyncio
async def test_send_now_while_a_turn_prepares_carries_the_stopped_request(chat):
    await _warm(chat)
    chat.admission.arm(REQUEST)
    task = _send(chat, REQUEST)
    await await_until(chat.admission.entered, what="the turn held in admission")
    before = len(chat.prompts)
    chosen = chat.slot.queue_append("the chosen card")

    await api_chat_slot_interrupt(_interrupt_request(chat.state, chat.slot.key, chosen))
    await _ended(task)
    await await_successor(chat.slot, task)
    await asyncio.gather(*chat.state._background_tasks)

    assert len(chat.prompts) == before + 1, "only the promoted card's turn reached the provider"
    prompt = chat.prompts[-1]
    assert "the chosen card" in prompt
    assert prompt.count(_block(REQUEST)) == 1


@pytest.mark.asyncio
async def test_a_stop_after_the_provider_had_the_turn_keeps_the_cancelled_restore(chat):
    """Green at base: an acked Stop restores the turn as cancelled, never as unread.

    ``test_a_warm_stop_still_restores_the_stopped_turn`` pins the restore itself.
    """
    await _warm(chat)
    chat.client.cancel.return_value = "acked"

    async def _stopped(_prompt, *_args, **_kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Starting the notes")
        await stop_slot_turn(chat.state, chat.slot)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)

    chat.client.stream = _stopped
    chat.slot.append("user", REQUEST, "msg msg-u")
    await run_as_slot_task(chat.slot, _run_chat(chat.state, chat.slot, REQUEST))
    await asyncio.gather(*chat.state._background_tasks)
    chat.client.stream = chat.answer
    key = effective_session_key(chat.slot)
    assert chat.state.sessions._sessions[key].prev_turn_cancelled is True

    prompt = await _answered_turn(chat, "next")

    assert CANCELLED in prompt
    assert NOT_READ not in prompt


@pytest.mark.asyncio
async def test_a_cancelled_turn_then_an_unread_request_are_each_restored_once(chat):
    """The cancelled restore names the turn the provider had, not the unread request after it."""
    earlier = "Outline the ZZUNREAD-41 plan"
    await _warm(chat)
    chat.client.cancel.return_value = "acked"

    async def _stopped(_prompt, *_args, **_kwargs):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Starting the outline")
        await stop_slot_turn(chat.state, chat.slot)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)

    chat.client.stream = _stopped
    chat.slot.append("user", earlier, "msg msg-u")
    await run_as_slot_task(chat.slot, _run_chat(chat.state, chat.slot, earlier))
    await asyncio.gather(*chat.state._background_tasks)
    chat.client.stream = chat.answer
    chat.client.cancel.return_value = "no_turn"
    await _stopped_in_admission(chat)

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(f"Cancelled user request:\n{earlier}") == 1
    assert prompt.count(_block(REQUEST)) == 1
    assert "Cancelled user request:\nDraft the ZZUNREAD-42" not in prompt
    assert prompt.index(CANCELLED) < prompt.index(NOT_READ), "oldest first"


@pytest.mark.asyncio
async def test_a_cold_start_replay_that_holds_the_request_gets_no_second_copy(chat):
    """Green at base: a fresh chat's first prompt replays its transcript, request included."""
    await _stopped_in_admission(chat)

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(f"\nUser: {REQUEST}") == 1
    assert _block(REQUEST) not in prompt
    assert NOT_READ not in prompt


@pytest.mark.asyncio
async def test_a_send_stopped_in_the_admission_wait_is_carried(chat, monkeypatch):
    """The wait runs before the send's runner, so the press ends it as a person's cancel."""
    from kiro_crew.shared_crew import admission_entry

    await _warm(chat)
    waiting = asyncio.ensure_future(asyncio.Event().wait())
    cancelled: list[str] = []

    async def _cancel_waiting_send(slot_key: str) -> bool:
        cancelled.append(slot_key)
        waiting.cancel()
        return True

    monkeypatch.setattr(admission_entry, "cancel_waiting_send", _cancel_waiting_send)
    chat.slot.append("user", REQUEST, "msg msg-u")
    chat.slot.task = waiting

    await stop_slot_turn(chat.state, chat.slot)
    await _ended(waiting)
    assert cancelled == [chat.slot.key]

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(_block(REQUEST)) == 1


@pytest.mark.asyncio
async def test_a_queued_card_stopped_in_its_preparation_is_carried(chat):
    await _warm(chat)
    chat.slot.queue_append(CARD)
    chat.admission.arm(CARD)
    first = _send(chat, "first")
    await await_until(chat.admission.entered, what="the drained card held in admission")
    card_turn = chat.slot.task
    assert card_turn is not first, "the card runs as the first turn's successor"
    answered = len(chat.prompts)

    await stop_slot_turn(chat.state, chat.slot)
    await _ended(card_turn)
    await _ended(first)
    assert len(chat.prompts) == answered, "the stopped card reached the provider"

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(_block(CARD)) == 1


@pytest.mark.asyncio
async def test_a_turn_the_dispatch_gate_refuses_for_a_stop_is_carried(chat, monkeypatch):
    """A Stop on the session (a linked channel's) while the turn claims it."""
    await _warm(chat)
    sessions = chat.state.sessions
    claim = sessions.get_or_create
    held = _Hold()
    held.arm("the next claim")

    async def _claim(*args: Any, **kwargs: Any) -> Any:
        if held.takes("the next claim"):
            await held.park()
        return await claim(*args, **kwargs)

    monkeypatch.setattr(sessions, "get_or_create", _claim)
    before = len(chat.prompts)
    task = _send(chat, REQUEST)
    key = effective_session_key(chat.slot)
    try:
        await await_until(held.entered, what="the turn held in its session claim")
        outcome = await sessions.stop_turn(key, preserve_queue=True)
    finally:
        held.release.set()
    assert outcome == "idle", "the provider held no turn to cancel"
    await _ended(task)
    assert len(chat.prompts) == before, "the gate let the stopped turn through"

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(_block(REQUEST)) == 1


@pytest.mark.asyncio
async def test_a_turn_stopped_after_taking_the_carry_gives_it_back(chat):
    """The second request's turn took the first and was stopped before its stream."""
    await _warm(chat)
    await _stopped_in_admission(chat, REQUEST)
    before = len(chat.prompts)
    chat.hooks.arm(CARD)
    task = _send(chat, CARD)
    try:
        await await_until(chat.hooks.entered, what="the turn held in its prompt hooks")
        await chat.state.sessions.stop_turn(effective_session_key(chat.slot), preserve_queue=True)
    finally:
        chat.hooks.release.set()
    await _ended(task)
    assert len(chat.prompts) == before, "the gate let the stopped turn through"

    prompt = await _answered_turn(chat, "next")

    assert prompt.count(NOT_READ) == 1
    assert prompt.count(_block(REQUEST)) == 1
    assert prompt.count(_block(CARD)) == 1
    assert prompt.index(_block(REQUEST)) < prompt.index(_block(CARD)), "oldest first"


_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
_CARRIER = "kiro_crew.dashboard.unread_requests"


def _imported_modules(rel: Path, tree: ast.AST) -> set[str]:
    """The dotted names *tree* imports, relative imports resolved from *rel*'s package."""
    package = ["kiro_crew", *rel.parent.parts]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def _names_used(tree: ast.AST) -> set[str]:
    """Every identifier, attribute, definition, imported name and string constant in *tree*."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.alias):
            found.add(node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def test_the_not_read_restore_is_wired_into_the_dashboard_prompt_build_only() -> None:
    """Where this fix ends: the dashboard chat, not the messaging-channel pipelines.

    The restore is dashboard-only. The stopped request rides
    ``_ChatSlot._unread_requests``, a field only the dashboard's chat slot has, and
    the one chain that fills and spends it is the dashboard's: the Stop handler
    (``dashboard/chat_api/turn_stop.py``), the dispatch gate's refusal
    (``dashboard/chat_turn/turn_dispatch_gates.py``), the prompt build
    (``dashboard/chat_turn/prompt_assembly.py``) and the turn's exit
    (``dashboard/chat_turn/queue_cycle.py``), all through
    ``dashboard/unread_requests.py``, the only caller of
    ``replay.stopped_unread_preamble``. A Stop a linked channel presses on a
    dashboard turn is covered, through that dispatch gate; a turn the channel
    pipeline runs itself is not.

    The channel pipelines end a turn before the provider at their own sites, and
    this fix does not cover them: ``messaging/dispatch.py`` (a Stop while the
    session is re-projected, about line 1086; a Stop before a replay, about line
    1282), ``messaging/driver.py`` (a Stop during the UserPromptSubmit hook, about
    line 1040) and ``slack/handler_runtime/turn.py`` (cancelled before the LLM call,
    about line 914; stopped before a compaction replay, about line 924; stopped
    during the hook, about line 936). Each keeps its own transcript writer (an
    abandoned channel turn persists no exchange, ``messaging/dispatch.py`` about
    lines 1294-1299) and its own restore (``messaging/turn_bracket.py``,
    ``arm_cancelled_turn``, armed only on an acked or timed-out cancel), so carrying
    a stopped request there needs its own carrier, a separate change.

    This test pins where the fix ends. It is not a claim that a channel keeps the
    request: a channel request stopped before the model read it is still not
    carried. Wiring a channel to the carrier changes these sets, on purpose.
    """
    importers: set[str] = set()
    preamble_users: set[str] = set()
    slot_field_users: set[str] = set()
    for path in sorted(_SRC.rglob("*.py")):
        rel = path.relative_to(_SRC)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _CARRIER in _imported_modules(rel, tree):
            importers.add(rel.as_posix())
        names = _names_used(tree)
        if "stopped_unread_preamble" in names:
            preamble_users.add(rel.as_posix())
        if "_unread_requests" in names:
            slot_field_users.add(rel.as_posix())

    assert importers == {
        "dashboard/chat_api/turn_stop.py",
        "dashboard/chat_turn/prompt_assembly.py",
        "dashboard/chat_turn/queue_cycle.py",
        "dashboard/chat_turn/turn_dispatch_gates.py",
    }
    assert preamble_users == {"context_assembly/replay.py", "dashboard/unread_requests.py"}
    assert slot_field_users, "the slot field the carrier rides is gone"
    assert all(rel.startswith("dashboard/") for rel in slot_field_users), slot_field_users
