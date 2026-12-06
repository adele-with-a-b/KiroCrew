"""A restore starts its chats one at a time, and loses none of them.

After a boot every chat that starts a session starts its harness and MCP servers
cold, and most of those starts are a conductor's ``session_send`` to an idle
worker. So while the restore is open every start that would bring up a session
cold takes its turn on one process pacer (``kiro_crew.boot_restore``):

* the loops due at boot, conductors' first, about ten seconds apart on a calm host;
* a loop whose first countdown ends during the restore, at the back;
* a peer's message (a send, a broadcast row) to an idle chat with no live session:
  held in the chat's queue, under the queue's own rules, and started at the chat's
  turn, once;
* a memory consolidation pass, and each chat the boot's resume continues.

A message the person types never waits. The restore ends a grace after the boot's
own entries have gone (each chat the resume names counts from then), at the loop
service's start when there are none, and 900 seconds after it opened whatever is
left. An entry still queued then keeps the host's gaps until the 900 seconds; past
them the rest go two seconds apart.

Every test runs the real start, delivery or pass. The pacer's clock is a fake one
whose every sleep advances it, set as the pacer's default so the service's own
pacer gets it; the host readings are injected. No test sleeps to wait for
anything: each waits on the state it reads, under the lost-run bound.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, drain_background_tasks
from conductor_wake_helpers import _isolated_home  # noqa: F401
from test_acp_tool_identity import _stub_state
from test_chat_resume_all import _drain as _drain_resume
from test_chat_resume_all import dispatched  # noqa: F401
from test_chat_resume_all import _interrupted, _record
from test_history_consolidation_pass_gate import KEYS as CONSOLIDATION_KEYS
from test_history_consolidation_pass_gate import _consolidator

from kiro_crew import boot_restore
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service import boot_pacer, firing
from kiro_crew.autonudge_service.boot_pacer import BootPacer
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import boot_hold
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: The calm gap, the restore's bound, its grace and the drain gap after it, as the
#: design names them. Literals, so a change to the module's values shows here.
GAP = 10.0
BOUND = 900.0
GRACE = 60.0
DRAIN = 2.0
LONGEST_HOLD = 300.0
LOADED_GAP = 60.0
#: A calm host: a fifth of a CPU's worth of load per CPU.
CALM_LOAD = 0.2
#: A loaded host: nine CPUs' worth of load per CPU.
BUSY_LOAD = 9.0
#: The entry no one waits on, which holds everything queued behind it.
BLOCKER = "blocker"


class _Clock:
    """The pacer's clock and its sleep: a sleep advances the clock and yields once.

    ``hold`` set to an unset event stops time: every sleep waits for it before the
    clock moves. A pacer waiter's fake second costs one loop turn, so without it a
    test's own awaits (a thread hop inside a send) decide how much fake time passes
    between two of its steps.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.hold: asyncio.Event | None = None

    def __call__(self) -> float:
        return self.now

    async def sleep(self, secs: float) -> None:
        if self.hold is not None:
            await asyncio.wait_for(self.hold.wait(), FALLBACK_TIMEOUT_SECS)
        self.now += secs
        await asyncio.sleep(0)


def _reading(value):
    async def _read():
        return value

    return _read


@pytest.fixture
def restore(monkeypatch, tmp_path):
    """The restore's own settings, a calm host, and the fake clock every pacer takes.

    The suite's conftest ends every restore at its first second; these tests are
    about it, so the bound is the real one again.
    """
    clock = _Clock()
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    monkeypatch.setitem(BootPacer.__init__.__kwdefaults__, "clock", clock)
    monkeypatch.setitem(BootPacer.__init__.__kwdefaults__, "sleep", clock.sleep)
    monkeypatch.setattr(
        boot_pacer, "BOOT_RESTORE_BOUND_SECS", BOUND, raising=False
    )  # flake-ok: the restore's bound is the subject here, set back to its real value
    monkeypatch.setattr(boot_pacer, "read_host_posture", _reading("ample"))
    monkeypatch.setattr(boot_pacer, "read_host_load", _reading(CALM_LOAD), raising=False)
    return SimpleNamespace(clock=clock, base=tmp_path / "autonudge")


async def _started_service(base) -> AutoNudgeService:
    """The gateway's loop service, started: it queues the loops due at boot."""
    svc = AutoNudgeService(base_dir=base)
    await svc.start()
    return svc


def _opened_restore() -> BootPacer:
    """The process's restore as the gateway opens it, before the loop service starts."""
    boot_restore.pacer().open_restore()
    return boot_restore.pacer()


def _queued(pacer: BootPacer, prefix: str) -> list[str]:
    return [entry for entry in pacer._order if entry.startswith(prefix)]


# ── the loops due at boot ──────────────────────────────────────────────────


async def _persist_boot(base, *, workers: int, conductors: int) -> None:
    """Loops as a gateway leaves them: *workers* plain loops, then *conductors* patrols.

    Every worker loop is overdue, and each fired last at its own instant, worker
    ``n`` at ``1000 + n``. The conductors' patrols watch their work ledger, so a
    boot replays them at once. Workers first in the store, so the boot's own
    order is not the order a restore must take.
    """
    first = AutoNudgeService(base_dir=base)
    await first.start()
    for n in range(workers):
        await first.add(f"chat-worker-{n}", "carry on", idle_secs=600)
    for n in range(conductors):
        await first.add(
            f"chat-conductor-{n}", "patrol the fleet", idle_secs=3600, watch="work-ledger"
        )
    first.stop()
    path = base / "autonudge.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for loop in raw["loops"]:
        if loop["slot_key"].startswith("chat-worker-"):
            n = int(loop["slot_key"].rsplit("-", 1)[1])
            loop["next_due_ts"] = 1.0  # long past: due at boot
            loop["last_fire_ts"] = 1000.0 + n
    path.write_text(json.dumps(raw), encoding="utf-8")


def _record_ticks(monkeypatch, svc: AutoNudgeService, clock: _Clock) -> list[tuple[str, float]]:
    """Each tick that starts, with the pacer's clock at its start; no countdown waits."""
    fired: list[tuple[str, float]] = []

    async def _countdown(_svc, _loop, _secs: float) -> None:
        return None

    async def _tick(loop) -> None:
        fired.append((loop.slot_key, clock.now))

    monkeypatch.setattr(firing, "sleep_until_cycle", _countdown)
    svc._run_timer_callback = _tick  # type: ignore[method-assign]
    return fired


@pytest.mark.asyncio
async def test_a_restore_of_twelve_chats_starts_them_ten_seconds_apart_conductors_first(
    restore, monkeypatch
):
    """Twelve loops due at boot start one gap apart, never together.

    Conductors go first: each can dispatch workers. Then the rest, the loop that
    fired last first.
    """
    await _persist_boot(restore.base, workers=9, conductors=3)
    svc = AutoNudgeService(base_dir=restore.base)
    fired = _record_ticks(monkeypatch, svc, restore.clock)
    await svc.start()
    try:
        await async_wait_until(lambda: len(fired) == 12, describe=lambda: fired)
    finally:
        svc.stop()
    times = [at for _, at in fired]
    assert times == [n * GAP for n in range(12)], "one start per gap, the first at once"
    conductors = [f"chat-conductor-{n}" for n in range(3)]
    workers = [f"chat-worker-{n}" for n in reversed(range(9))]
    assert [slot for slot, _ in fired] == conductors + workers


@pytest.mark.asyncio
async def test_a_late_first_wake_queues_behind_the_restore_and_keeps_its_loop(restore, monkeypatch):
    """A loop not due at boot whose countdown ends during the restore starts a
    session too: it takes its turn at the back. A person's turn that cancels it
    while it waits leaves the loop armed, and it still fires, once."""
    first = await _started_service(restore.base)
    await first.add("chat-late", "carry on", idle_secs=3600)
    first.stop()

    countdown_over = asyncio.Event()
    fired: list[str] = []

    async def _countdown(_svc, _loop, _secs: float) -> None:
        await countdown_over.wait()

    async def _tick(loop) -> None:
        fired.append(loop.slot_key)

    monkeypatch.setattr(firing, "sleep_until_cycle", _countdown)
    # The boot's own work still waits (a resumed chat's turn): the restore stays open.
    _opened_restore().queue([BLOCKER], boot=True)
    svc = AutoNudgeService(base_dir=restore.base)
    svc._run_timer_callback = _tick  # type: ignore[method-assign]
    await svc.start()
    try:
        (late,) = svc._loops.values()
        assert not svc._boot_pacer.queued(late.id), "precondition: not due at boot"
        countdown_over.set()
        await async_wait_until(lambda: fired or svc._boot_pacer.queued(late.id))
        assert fired == [], "the late wake did not start beside the restore's queue"
        # A person types to the chat: the turn cancels the waiting tick.
        svc.notify_user_input(late.slot_key)
        assert not svc._boot_pacer.queued(late.id), "a cancelled wait leaves the queue"
        svc.notify_turn_complete(late.slot_key)
        assert late.id in svc._timers and late.active, "the loop is armed again"
        await async_wait_until(lambda: svc._boot_pacer.queued(late.id))
        assert fired == []
        svc._boot_pacer.forget(BLOCKER)
        await async_wait_until(lambda: fired)
    finally:
        svc.stop()
    assert fired == ["chat-late"]


# ── a peer's message to a cold chat ─────────────────────────────────────────


def _cold_chats(tmp_path, monkeypatch, workers: int):
    """A dashboard whose chats are idle with no live session, and what each turn runs.

    The registry is the stub state's mock, whose ``has_session`` answers no live
    session. Turns run through the real ``_run_chat`` on a stub model, which
    records each prompt. ``starts`` is each turn's start as ``(slot, prompt,
    clock)``, taken where the turn is created, so no await stands between a
    release and its record.
    """
    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    config = KiroCrewConfig()
    config.dashboard.merge_queued_messages = False
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *a, **k: config)
    state = _stub_state(tmp_path)
    caller = state.get_or_create_slot("chat-conductor")
    caller._titled = True
    chats = []
    for n in range(workers):
        chat = state.get_or_create_slot(f"chat-w{n}")
        chat._titled = True
        chat._created_by = caller.key
        chats.append(chat)
    turns: list[str] = []

    async def _stream(message):
        turns.append(message)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    provider = MagicMock()
    provider.stream = _stream
    provider.stream_command = _stream
    provider.context_usage_pct = MagicMock(return_value=1.0)
    provider.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    return state, caller, chats, turns


def _record_starts(monkeypatch, clock: _Clock) -> list[tuple[str, str, float]]:
    real = cr._run_chat
    starts: list[tuple[str, str, float]] = []

    def _starting(state, slot, prompt, *args, **kwargs):
        starts.append((slot.key, prompt, clock.now))
        return real(state, slot, prompt, *args, **kwargs)

    monkeypatch.setattr(cr, "_run_chat", _starting)
    return starts


async def _turns_end(chats) -> None:
    """Every turn the chats run, including those their queues start, has ended.

    Under the lost-run bound: a turn that never ends fails the test by name.
    """

    async def _all() -> None:
        while any(c.task is not None and not c.task.done() for c in chats):
            for chat in chats:
                if chat.task is not None and not chat.task.done():
                    await asyncio.shield(chat.task)

    await asyncio.wait_for(_all(), FALLBACK_TIMEOUT_SECS)


async def _send(state, caller, chat, message: str) -> dict:
    """Another chat's ``session_send``: the real route's delivery."""
    return await sc.send_to_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=chat.key,
        message=message,
        steer=False,
    )


@pytest.mark.asyncio
async def test_a_broadcast_to_idle_chats_during_the_restore_starts_them_spaced_and_loses_none(
    restore, tmp_path, monkeypatch
):
    """A conductor's broadcast to six idle workers starts six cold sessions: one per
    gap, each with the note, once."""
    state, caller, chats, turns = _cold_chats(tmp_path, monkeypatch, workers=6)
    starts = _record_starts(monkeypatch, restore.clock)
    _opened_restore()
    await sc.broadcast_to_targets(
        state,
        caller_session_key=slot_history_key(caller),
        message="main moved to a1",
        mode="queue",
        all_created=True,
    )
    await async_wait_until(lambda: len(starts) >= len(chats), describe=lambda: starts)
    await _turns_end(chats)
    await drain_background_tasks(state)
    times = sorted(at for _, _, at in starts)
    assert times == [n * GAP for n in range(len(chats))], "one cold start per gap"
    assert sorted(slot for slot, _, _ in starts) == sorted(c.key for c in chats), "each once"
    assert all("main moved to a1" in prompt for _, prompt, _ in starts)
    assert len(turns) == len(chats), "every start ran its turn"
    assert all(chat._queue == [] for chat in chats), "nothing left behind"


@pytest.mark.asyncio
async def test_a_held_send_is_delivered_exactly_once_at_its_turn(restore, tmp_path, monkeypatch):
    """The note waits in the chat's queue until the chat's turn; then it runs, once,
    and no later drain runs it again."""
    state, caller, (chat,), turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    starts = _record_starts(monkeypatch, restore.clock)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    out = await _send(state, caller, chat, "look at test_x")
    assert starts == [], f"the send started the cold chat at once ({out})"
    assert ["look at test_x" in e["content"] for e in chat._queue] == [True]
    await async_wait_until(lambda: _queued(pacer, "chat:"), describe=lambda: pacer._order)
    assert _queued(pacer, "chat:") == [f"chat:{chat.key}"], "the chat waits its turn"
    pacer.forget(BLOCKER)
    await async_wait_until(lambda: starts, describe=lambda: pacer._order)
    await _turns_end([chat])
    await drain_background_tasks(state)
    # A drain after the release finds nothing to run again.
    assert await cr._start_next_queued_turn(state, chat) is False
    assert [slot for slot, _, _ in starts] == [chat.key]
    assert len(turns) == 1 and "look at test_x" in turns[0]
    assert chat._queue == []


@pytest.mark.asyncio
async def test_a_typed_message_goes_ahead_of_the_held_note(restore, tmp_path, monkeypatch):
    """The person types to a chat whose note is held for the restore: their message
    runs now, alone; the note runs after it, once."""
    state, caller, (chat,), turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    await _send(state, caller, chat, "a worker's note")
    async with TestClient(TestServer(_make_app(state))) as http:
        resp = await http.post("/api/chat?ws=1", json={"message": "Q1a Go.", "slot": chat.key})
        assert resp.status == 200, await resp.text()
    await async_wait_until(lambda: turns)
    await _turns_end([chat])
    pacer.forget(BLOCKER)
    await drain_background_tasks(state)
    await _turns_end([chat])
    assert len(turns) == 2, turns
    typed, note = turns
    assert "Q1a Go." in typed and "a worker's note" not in typed, "the typed message ran first"
    assert "a worker's note" in note and "Q1a Go." not in note
    assert chat._queue == []


@pytest.mark.asyncio
async def test_the_restore_bound_releases_the_rest_even_on_a_host_that_stays_critical(
    restore, tmp_path, monkeypatch
):
    """The host reads critical and loaded throughout. Before the bound each start
    waits the longest hold; at 900 seconds the readings stop counting and every
    start left, the held note's too, goes two seconds apart."""
    monkeypatch.setattr(boot_pacer, "read_host_posture", _reading("critical"))
    monkeypatch.setattr(boot_pacer, "read_host_load", _reading(9.0), raising=False)
    await _persist_boot(restore.base, workers=4, conductors=0)
    state, caller, (chat,), turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    starts = _record_starts(monkeypatch, restore.clock)
    svc = AutoNudgeService(base_dir=restore.base)
    fired = _record_ticks(monkeypatch, svc, restore.clock)
    await svc.start()
    try:
        await _send(state, caller, chat, "look at test_x")
        await async_wait_until(lambda: len(fired) == 4 and starts, describe=lambda: (fired, starts))
        await _turns_end([chat])
        await drain_background_tasks(state)
    finally:
        svc.stop()
    loop_times = [at for _, at in fired]
    assert loop_times[:2] == [LONGEST_HOLD, 2 * LONGEST_HOLD], "held while before the bound"
    last = BOUND + 5 * DRAIN
    assert max(loop_times) <= last, f"past the bound the loops still waited: {loop_times}"
    ((slot, _, note_at),) = starts
    assert slot == chat.key
    assert BOUND <= note_at <= last, "the held note waited for its turn, and no longer"
    assert len(turns) == 1


# ── the other starts the restore paces ─────────────────────────────────────


@pytest.mark.asyncio
async def test_a_consolidation_pass_waits_for_the_restore(restore, tmp_path):
    """A pass starts a session of its own: it waits behind the chats' starts."""
    pacer = _opened_restore()
    consolidator = _consolidator(tmp_path)
    called: list[str] = []

    async def _llm(_prompt: str, session_key: str = "", **_kw) -> dict:
        called.append(session_key)
        return {"history_entry": "e"}

    pacer.queue([BLOCKER])
    consolidator._call_llm = _llm  # type: ignore[method-assign]
    task = asyncio.ensure_future(consolidator._consolidate(CONSOLIDATION_KEYS[0]))
    await async_wait_until(lambda: called or _queued(pacer, "consolidation:") or task.done())
    assert called == [], "the pass started its model during the restore"
    pacer.forget(BLOCKER)
    await async_wait_until(lambda: task.done())
    task.result()
    assert len(called) == 1


@pytest.mark.asyncio
async def test_the_boot_resume_takes_each_chats_turn_before_it_starts(
    restore, tmp_path, monkeypatch, dispatched  # noqa: F811
):
    """The chats a planned restart cut are continued at their turn on the restore's
    pacer, not all at once."""
    from kiro_crew.dashboard import restart_resume

    state = _stub_state(tmp_path)
    names = ["cut-a", "cut-b", "cut-c"]
    for name in names:
        _interrupted(state.get_or_create_slot(name))
    _record(monkeypatch, tmp_path, names)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    await restart_resume.resume_after_restart(state)
    await async_wait_until(
        lambda: dispatched.started.await_count or len(_queued(pacer, "resume:")) == len(names)
    )
    assert dispatched.started.await_count == 0, "the resume started chats during the restore"
    pacer.forget(BLOCKER)
    await _drain_resume(state)
    assert dispatched.started.await_count == len(names)
    assert _queued(pacer, "resume:") == []


def _cut_chats(state, monkeypatch, tmp_path, count: int) -> list[str]:
    """*count* interrupted chats, recorded as a planned restart records them."""
    names = [f"cut-{n}" for n in range(count)]
    for name in names:
        _interrupted(state.get_or_create_slot(name))
    _record(monkeypatch, tmp_path, names)
    return names


def _turns_taken(monkeypatch, pacer: BootPacer, clock: _Clock) -> list[tuple[str, float]]:
    """Each turn *pacer* releases through ``take_turn``, with the clock at its release."""
    taken: list[tuple[str, float]] = []
    real = pacer.take_turn

    async def _take(entry_id: str, **kw) -> None:
        await real(entry_id, **kw)
        taken.append((entry_id, clock.now))

    monkeypatch.setattr(pacer, "take_turn", _take)
    return taken


@pytest.mark.asyncio
async def test_a_resumed_chat_waiting_for_a_permit_keeps_the_restore_open(
    restore, tmp_path, monkeypatch, dispatched  # noqa: F811
):
    """Six chats to resume, four permits. While the first four run, the last two
    wait for a permit, not yet on the pacer: they keep the restore open past the
    grace, and it ends only a grace after the sixth took its turn."""
    from kiro_crew.dashboard import chat_handlers, restart_resume
    from kiro_crew.dashboard.chat_resume_all import RESUME_ALL_MAX_RUNNING

    state = _stub_state(tmp_path)
    names = _cut_chats(state, monkeypatch, tmp_path, 6)
    turns: dict[str, asyncio.Future] = {}
    loop = asyncio.get_running_loop()

    async def _dispatch(_state, slot) -> bool:
        # As the queue drain does: the turn runs as the slot's own task, until ended.
        slot._queue.clear()
        turns[slot.key] = loop.create_future()
        slot.task = asyncio.ensure_future(turns[slot.key])
        return True

    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", _dispatch)
    pacer = _opened_restore()
    taken = _turns_taken(monkeypatch, pacer, restore.clock)
    await restart_resume.resume_after_restart(state)
    await async_wait_until(lambda: len(turns) == RESUME_ALL_MAX_RUNNING, describe=lambda: taken)
    # The loop service starts with no loop due while the first four run.
    pacer.boot_queued()
    restore.clock.now += GRACE
    assert pacer.restoring(), "the restore ended with two resumed chats waiting for a permit"
    for name in names[:2]:
        turns[name].set_result(None)
    await async_wait_until(lambda: len(turns) == len(names), describe=lambda: taken)
    assert taken == [
        (f"resume:{name}", at) for name, at in zip(names, (0.0, GAP, 2 * GAP, 3 * GAP, 90.0, 100.0))
    ]
    assert pacer.restoring(), "open through the grace after the sixth took its turn"
    restore.clock.now += GRACE
    assert not pacer.restoring()
    for turn in turns.values():
        if not turn.done():
            turn.set_result(None)
    await _drain_resume(state)


@pytest.mark.asyncio
async def test_the_loop_service_starting_before_the_first_resume_turn_keeps_the_restore_open(
    restore, tmp_path, monkeypatch, dispatched  # noqa: F811
):
    """The resume names its chats, and the loop service says it queued the loops
    due at boot (none) before the first of them reached the pacer. The named chats
    count already, so the restore stays open and each takes its turn."""
    from kiro_crew.dashboard import restart_resume

    state = _stub_state(tmp_path)
    names = _cut_chats(state, monkeypatch, tmp_path, 3)
    pacer = _opened_restore()
    taken = _turns_taken(monkeypatch, pacer, restore.clock)
    await restart_resume.resume_after_restart(state)
    pacer.boot_queued()
    assert pacer.restoring(), "the restore ended before the resumed chats took their turns"
    await _drain_resume(state)
    assert taken == [(f"resume:{name}", n * GAP) for n, name in enumerate(names)]
    assert dispatched.started.await_count == len(names)


@pytest.mark.asyncio
@pytest.mark.parametrize("leaves", ["refused", "cancelled"])
async def test_a_resumed_chat_that_leaves_before_its_turn_no_longer_holds_the_restore(
    leaves, restore, tmp_path, monkeypatch, dispatched  # noqa: F811
):
    """Memory preparation fails, or the run is cancelled, while the named chats wait
    before their turn: each leaves the restore's count, so it ends a grace later."""
    from kiro_crew.dashboard import chat_resume_all, restart_resume

    entered: list[str] = []

    async def _memory(_state) -> None:
        entered.append("memory")
        if leaves == "refused":
            raise RuntimeError("memory preparation failed")
        await asyncio.Event().wait()

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", _memory)
    state = _stub_state(tmp_path)
    names = _cut_chats(state, monkeypatch, tmp_path, 2)
    pacer = _opened_restore()
    await restart_resume.resume_after_restart(state)
    pacer.boot_queued()
    await async_wait_until(lambda: len(entered) == len(names), describe=lambda: entered)
    if leaves == "cancelled":
        state._resume_all_run[0].cancel()
    await _drain_resume(state)
    assert pacer.restoring(), "open through the grace after the last one left"
    restore.clock.now += GRACE
    assert not pacer.restoring(), "a chat that left before its turn still holds the restore"
    assert dispatched.started.await_count == 0


# ── a held note keeps the queue's rules ────────────────────────────────────


async def _broadcast(state, caller, message: str) -> dict:
    """A conductor's queued broadcast to every chat it created; its one row."""
    out = await sc.broadcast_to_targets(
        state,
        caller_session_key=slot_history_key(caller),
        message=message,
        mode="queue",
        all_created=True,
    )
    (row,) = out["results"]
    return row


@pytest.mark.asyncio
async def test_a_second_broadcast_to_a_held_chat_replaces_the_first_unread_one(
    restore, tmp_path, monkeypatch
):
    """A held note waits, so a conductor's newer broadcast takes the older unread
    one's place there, as on a busy chat, instead of stacking a second turn."""
    state, caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    rows = [await _broadcast(state, caller, text) for text in ("main at a1", "main at b2")]
    contents = [entry["content"] for entry in chat._queue]
    assert len(contents) == 1, f"the held broadcasts stacked: {contents}"
    assert "main at b2" in contents[0] and "This replaces 1 earlier unread" in contents[0]
    assert rows[1].get("replaced") == 1 and rows[1].get("heldForRestore") is True, rows
    chat._queue.clear()
    pacer.forget(BLOCKER)
    await drain_background_tasks(state)


@pytest.mark.asyncio
async def test_a_held_chat_refuses_the_send_past_the_live_queue_cap(restore, tmp_path, monkeypatch):
    """Sends to one held chat queue up to the live cap; the next is refused
    ``queue_full``, as on a busy chat, not told it was queued."""
    state, caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    for n in range(MAX_LIVE_QUEUE_ENTRIES):
        assert (await _send(state, caller, chat, f"note {n}"))["started"] is False
    with pytest.raises(sc.SessionControlError) as refused:
        await _send(state, caller, chat, f"note {MAX_LIVE_QUEUE_ENTRIES}")
    assert refused.value.code == "queue_full"
    assert len(chat._queue) == MAX_LIVE_QUEUE_ENTRIES
    chat._queue.clear()
    pacer.forget(BLOCKER)
    await drain_background_tasks(state)


@pytest.mark.asyncio
async def test_a_send_to_a_chat_its_crews_pause_holds_too_is_not_told_held_for_restore(
    restore, tmp_path, monkeypatch
):
    """A paused crew's chat starts when its pause ends, not at its restore turn, so
    its sender is not told it starts at its turn in the restore."""
    from kiro_crew import crew_pause

    state, caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: slot is chat)
    pacer = _opened_restore()
    pacer.queue([BLOCKER])
    out = await _send(state, caller, chat, "look at test_x")
    assert out["started"] is False and "heldForRestore" not in out, out
    chat._queue.clear()
    pacer.forget(BLOCKER)
    await drain_background_tasks(state)


# ── no wait without a waiter, and none past the bound ──────────────────────


@pytest.mark.asyncio
async def test_a_held_chats_turn_is_queued_only_by_the_release_that_waits_on_it(
    restore, tmp_path, monkeypatch
):
    """A release cancelled before it ran (a shutdown) leaves no turn on the pacer
    that nothing would ever release, holding every chat behind it."""
    state, _caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    pacer = _opened_restore()
    before = set(state._background_tasks)
    boot_hold.release_at_turn(state, chat)
    (release,) = set(state._background_tasks) - before
    release.cancel()
    await asyncio.gather(release, return_exceptions=True)
    assert not pacer.queued(boot_hold.entry_id(chat)), "a turn no one waits on holds the queue"


# ── the restore ends when its work is done ─────────────────────────────────


@pytest.mark.asyncio
async def test_a_boot_with_nothing_to_restore_holds_no_message(restore, tmp_path, monkeypatch):
    """No loop is due at boot: the restore ends as the loop service starts, so a
    send at once starts the idle chat as on any other day."""
    state, caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    starts = _record_starts(monkeypatch, restore.clock)
    _opened_restore()
    svc = await _started_service(restore.base)
    try:
        out = await _send(state, caller, chat, "look at test_x")
        assert out["started"] is True, f"held with nothing to restore: {out}"
        await _turns_end([chat])
        await drain_background_tasks(state)
    finally:
        svc.stop()
    assert [slot for slot, _, _ in starts] == [chat.key]
    assert "heldForRestore" not in out


@pytest.mark.asyncio
async def test_a_send_once_the_boot_drained_and_the_grace_passed_is_not_held(
    restore, tmp_path, monkeypatch
):
    """The loops due at boot have all started and the grace after the last one is
    over: the restore has ended, so a send starts the idle chat at once."""
    await _persist_boot(restore.base, workers=2, conductors=0)
    state, caller, (chat,), _turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    _record_starts(monkeypatch, restore.clock)
    svc = AutoNudgeService(base_dir=restore.base)
    fired = _record_ticks(monkeypatch, svc, restore.clock)
    _opened_restore()
    await svc.start()
    try:
        await async_wait_until(lambda: len(fired) == 2, describe=lambda: fired)
        assert svc._boot_pacer.restoring(), "open through the grace after the last boot entry"
        restore.clock.now += GRACE
        out = await _send(state, caller, chat, "look at test_x")
        assert out["started"] is True, f"held after the restore's work was done: {out}"
        await _turns_end([chat])
        await drain_background_tasks(state)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_held_chats_still_queued_when_the_restore_ends_early_keep_the_load_gap(
    restore, tmp_path, monkeypatch
):
    """The loop due at boot starts and the grace after it passes, so the restore
    ends early with two held chats still queued. The host is loaded: they still
    start one load gap apart, since the early end stops new holds, not the pacing."""
    monkeypatch.setattr(boot_pacer, "read_host_load", _reading(BUSY_LOAD), raising=False)
    await _persist_boot(restore.base, workers=1, conductors=0)
    state, caller, chats, _turns = _cold_chats(tmp_path, monkeypatch, workers=2)
    starts = _record_starts(monkeypatch, restore.clock)
    svc = AutoNudgeService(base_dir=restore.base)
    fired = _record_ticks(monkeypatch, svc, restore.clock)
    _opened_restore()
    # Time stands still until both chats are held: the first held chat's waiter
    # would otherwise run the clock past the grace while the second send awaits.
    restore.clock.hold = asyncio.Event()
    await svc.start()
    try:
        for chat in chats:
            assert (await _send(state, caller, chat, "look at test_x"))["started"] is False
        restore.clock.hold.set()
        await async_wait_until(lambda: len(starts) == len(chats), describe=lambda: starts)
        ended = not svc._boot_pacer.restoring()
        await _turns_end(chats)
        await drain_background_tasks(state)
    finally:
        svc.stop()
    assert [at for _, at in fired] == [0.0]
    assert ended, "the restore ended early, a grace after the boot's one loop"
    times = sorted(at for _, _, at in starts)
    assert times == [LOADED_GAP, 2 * LOADED_GAP], "the held chats kept the load gap"


# ── the restore opens before the dashboard serves ──────────────────────────


@pytest.mark.asyncio
async def test_a_send_before_the_loop_service_starts_is_held_and_its_sender_told(
    restore, tmp_path, monkeypatch
):
    """The gateway opens the restore before the dashboard serves, so a note to an
    idle worker before the loop service starts is held too, once, and the sender
    is told it is held for the restore, not that the worker is busy."""
    state, caller, (chat,), turns = _cold_chats(tmp_path, monkeypatch, workers=1)
    starts = _record_starts(monkeypatch, restore.clock)
    boot_restore.open_restore()
    boot_restore.pacer().queue([BLOCKER])
    out = await _send(state, caller, chat, "look at test_x")
    assert starts == [] and out["started"] is False, out
    assert out.get("heldForRestore") is True, out
    boot_restore.pacer().forget(BLOCKER)
    await async_wait_until(lambda: starts, describe=lambda: boot_restore.pacer().waiting())
    await _turns_end([chat])
    await drain_background_tasks(state)
    assert len(turns) == 1 and "look at test_x" in turns[0]


def test_the_senders_reply_says_a_held_note_starts_at_its_turn():
    """The words the sending model reads: held for the restore, not mid-turn."""
    from kiro_crew.mcp_dashboard import TABLE
    from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
    from kiro_crew.mcp_tools.table import Caller, ToolContext

    held = {"ok": True, "target": "chat-w0", "started": False, "steered": False}
    held["heldForRestore"] = True
    caller = Caller.strict("dashboard:chat-1-100")
    dash = InMemoryDashboardClient({"POST /api/session-control/send": held})
    sent = TABLE.call(
        "session_send", {"target": "chat-w0", "message": "look"}, ToolContext(dash, caller)
    )
    assert "at its turn" in sent and "mid-turn" not in sent, sent
    board = {"ok": True, "mode": "queue", "requested": 1, "delivered": 1, "results": [held]}
    dash = InMemoryDashboardClient({"POST /api/session-control/broadcast": board})
    rows = TABLE.call(
        "session_broadcast", {"message": "look", "all": True}, ToolContext(dash, caller)
    )
    assert "at its turn in the restore" in rows and "until its turn ends" not in rows, rows
