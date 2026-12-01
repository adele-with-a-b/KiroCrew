"""A conductor that dispatches only to another crew keeps ``crew=`` on its wakes.

Rule 8 of the crew caller check admits a turn nobody sent (a patrol wake, a turn
another session's message opened) only while the chat's active loop is the fixed
default patrol AND the keystone-gated trust record says the owner dispatched from
that chat under it. These tests run the real session-control routes, the real crew
gate, the real loop store, the real arm authorizer, the real trust record and the
real loop fire, with the peer stubbed at the carrier, and pin:

* a create on another crew is a dispatch like a local one: it leaves the caller
  with the default patrol and, on a turn the owner sent, writes the record;
* any other ``crew=`` call the owner's turn made writes the record under a fixed
  patrol that already runs, and arms nothing where none does;
* the grant lasts what the patrol lasts: a restart, and a dispatch route's re-arm
  of a fixed patrol the system stopped. It does not outlast a person's stop, a
  changed row, the conductor's own loop, a hand-back, or a row deleted while the
  arm waited;
* everything rule 8 refused stays refused.

One loop fire serves a work-ledger wake and a timed fire alike, so the mark the
tests give a wake is the one that fire declares for the stored row.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)
from test_remote_dispatch_patrol_wake import _fired_mark, record_home  # noqa: F401
from test_session_control_crew import (  # noqa: F401 -- ``env`` is a fixture
    _REAL_OWNER_CHECK,
    _ROUTES,
    INSTANCE,
    _request,
    _restart,
    env,
)

from kiro_crew import (
    autonudge,
    autonudge_authz,
    autonudge_selfarm,
    conductor_patrol,
    session_ledger,
)
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_service.model import APPROVAL_STALL_REASON, INTERRUPTED_CYCLE_REASON
from kiro_crew.autonudge_service.store import PATROL_RESUMED_KEY
from kiro_crew.dashboard import remote_dispatch_headroom as headroom
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.dashboard.handlers import remote_ingest, remote_placement, remote_puller
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.handlers import work_ledger as ledger_routes
from kiro_crew.testing.wait import async_wait_until

SLOT = "chat-1"
VERBS = ("create", "read", "send", "close")
ADMITTED = [(verb, 200, "") for verb in VERBS]
UNVERIFIABLE = [(verb, 403, crew.OWNER_UNVERIFIABLE) for verb in VERBS]


@pytest.fixture
def world(record_home, env, tmp_path, monkeypatch):  # noqa: F811 -- the imported fixtures
    """The crew harness on the real owner check, with a real loop store and all three
    switches on. Nobody sent the running turn until a test says who did."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    monkeypatch.setattr(autonudge_authz, "sel", lambda: MagicMock())
    env.settings = {"enabled": True, "patrol_wake": True, "granted_turns": True}
    monkeypatch.setattr(
        headroom,
        "remote_dispatch_settings",
        lambda: dataclasses.replace(headroom._DISABLED, **env.settings),
    )
    env.base = tmp_path / "nudge"
    env.svc = AutoNudgeService(base_dir=env.base)
    monkeypatch.setattr(autonudge, "get_instance", lambda: env.svc)
    env.ledger = True

    async def _holds(_key: str) -> bool:
        return env.ledger

    monkeypatch.setattr(ledger_routes, "holds_ledger", _holds)
    env.peer_slots = 0

    env.during_peer_call = None

    async def _bound(state, mgr, board, instance_id, item_id, create):
        if env.during_peer_call is not None:
            env.during_peer_call()
        env.peer_slots += 1
        key = f"chat-b{env.peer_slots}"
        return key, {"key": key}, SimpleNamespace(item_id=item_id, title="item one")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    env.pulls = []
    monkeypatch.setattr(
        remote_puller, "ensure_running", lambda st, board="": env.pulls.append(board)
    )
    _turn(env)
    yield env
    env.svc.stop()


def _turn(
    env, *, owner: bool = False, user: bool = False, channel: bool = False  # noqa: F811
) -> None:  # noqa: F811
    """Who sent the caller's running turn, as the turn's entry records it."""
    env.caller._turn_owner_sent = owner
    env.caller._turn_user_sent = user or owner
    env.caller._turn_channel_origin = channel
    env.caller._turn_patrol_wake = False


async def _wake(env, arm: str) -> None:  # noqa: F811
    """A turn nobody sent, on one of rule 8's two arms for such a turn.

    ``patrol``: a fire of the chat's loop, holding the mark the real loop fire
    declares for the stored row, with the granted-turns setting off. ``granted``: a
    turn another session's message opened, which holds no mark, with the patrol-wake
    setting off.
    """
    _turn(env)
    env.settings["patrol_wake"] = arm == "patrol"
    env.settings["granted_turns"] = arm == "granted"
    loop = env.svc.get_by_slot(SLOT)
    if arm == "patrol" and loop is not None and loop.active:
        env.caller._turn_patrol_wake = await _fired_mark(loop) is True


async def _call(env, verb: str, **fields: Any) -> tuple[int, dict]:  # noqa: F811
    key = _key(env.caller)
    if verb == "read":
        req = _request(env.state, key, query={k: str(v) for k, v in fields.items()})
        resp = await handlers_sc.api_session_control_read(req)
    else:
        resp = await _ROUTES[verb](_request(env.state, key, body=fields))
    return resp.status, json.loads(resp.body.decode())


async def _drive(env, target: str = "chat-none") -> list[tuple[str, int, str]]:  # noqa: F811
    """One create, read, send and close on the other crew: ``(verb, status, code)``."""
    env.peer_slots += 1
    fresh = f"chat-p{env.peer_slots}"
    env.peer.reply("POST", "api/chat/slots", 200, {"key": fresh, "agent": "kirocrew-worker"})
    env.peer.reply("GET", f"api/chat/slots/{fresh}", 200, {"title": "w", "messages": []})
    seen = []
    status, body = await _call(env, "create", crew="lab")
    seen.append(("create", status, body.get("code", "")))
    target = body.get("target", target)
    for verb, fields in (("read", {"limit": 5}), ("send", {"message": "go"}), ("close", {})):
        status, body = await _call(env, verb, crew="lab", target=target, **fields)
        seen.append((verb, status, body.get("code", "")))
    return seen


async def _default_patrol(env) -> Any:  # noqa: F811
    """The gateway's default patrol on the caller, as a dispatch arms it."""
    loop = await env.svc.add(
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


async def _granted_patrol(env, via: str = "crew") -> Any:  # noqa: F811
    """A running default patrol the owner dispatched under: to another crew, or
    (``local``) through the arm a local bind or create runs."""
    loop = await _default_patrol(env)
    _turn(env, owner=True)
    if via == "local":
        outcome = await conductor_patrol.ensure_patrol(env.state, _board(env))
        assert outcome[0] == conductor_patrol.EXISTING
    else:
        status, body = await _call(env, "create", crew="lab", work_item="it_0000abcd")
        assert status == 200, body
    assert autonudge_selfarm.is_recorded_owner_patrol(loop.id, SLOT)
    _turn(env)
    return loop


def _recorded(loop: Any) -> bool:
    return loop is not None and autonudge_selfarm.is_recorded_owner_patrol(loop.id, loop.slot_key)


def _grants() -> dict[str, str]:
    """Every owner-dispatch grant in the trust record: loop id -> slot."""
    return {
        loop_id: entry["slot_key"]
        for loop_id, entry in autonudge_selfarm._read_record().items()
        if entry.get("owner_patrol") is True
    }


async def _only_grant_is(loop: Any) -> None:
    """The replaced row's entry goes with it (the store revokes off the loop)."""
    await async_wait_until(lambda: _grants() == {loop.id: SLOT}, describe=_grants)


def _board(env) -> str:  # noqa: F811
    return session_ledger.ledger_key(_key(env.caller))


async def _restart_all(env, **disk_only: Any) -> None:  # noqa: F811
    """A gateway restart: a new state and a new loop service over what is on disk.

    *disk_only* are keys written into the stored loop row first, as an interrupted
    delivery leaves them.
    """
    env.svc.stop()
    if disk_only:
        store = env.base / "autonudge.json"
        data = json.loads(store.read_text(encoding="utf-8"))
        data["loops"][0].update(disk_only)
        store.write_text(json.dumps(data), encoding="utf-8")
    _restart(env)
    env.svc = AutoNudgeService(base_dir=env.base)
    env.svc._load()
    _turn(env)


async def _seed_peer_slot(env, monkeypatch) -> str:  # noqa: F811
    """A slot on the other crew this caller holds, opened before any patrol or record."""
    env.ledger = False
    monkeypatch.setattr(crew, "owner_unverifiable_reason", lambda slot: "")
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-seed"})
    env.peer.reply("GET", "api/chat/slots/chat-seed", 200, {"title": "w", "messages": []})
    status, body = await _call(env, "create", crew="lab")
    assert status == 200, body
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    env.ledger = True
    assert env.svc.get_by_slot(SLOT) is None and _grants() == {}
    return body["target"]


# ── T1: a dispatch to another crew is a dispatch ─────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_an_owner_turn_that_only_creates_on_another_crew_grants_its_wakes(world, arm: str):
    patrol = await _default_patrol(world)
    await _wake(world, arm)
    assert await _drive(world) == UNVERIFIABLE, "no owner dispatch yet: the wake is refused"

    _turn(world, owner=True)
    status, body = await _call(world, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert world.pulls == [SLOT], "the bind starts its board's 30 s pull"
    assert _recorded(patrol), (
        "the owner's turn dispatched to another crew under the running default patrol "
        "and no owner-dispatch record was written, so every wake of this chat is refused crew="
    )
    assert (body["patrol"], body["patrol_reason"]) == (
        conductor_patrol.EXISTING,
        conductor_patrol.REASON_ACTIVE_LEDGER,
    )
    assert world.svc.get_by_slot(SLOT) is patrol

    await _wake(world, arm)
    assert world.caller._turn_patrol_wake is (arm == "patrol")
    assert await _drive(world) == ADMITTED


@pytest.mark.asyncio
async def test_a_placed_create_grants_its_wakes_too(world, monkeypatch):
    async def _place(state, mgr, caller, body, *, board):
        return {"target": "chat-9", "crew": INSTANCE, "work_item_id": body["work_item"]}, "lab"

    monkeypatch.setattr(remote_placement, "place", _place)
    patrol = await _default_patrol(world)
    _turn(world, owner=True)
    status, body = await _call(world, "create", work_item="it_0000abcd")
    assert status == 200 and body["placed"] is True, body
    assert _recorded(patrol)
    assert body["patrol"] == conductor_patrol.EXISTING


@pytest.mark.asyncio
async def test_an_owner_turn_that_only_reads_sends_and_closes_grants_its_wakes(world, monkeypatch):
    """T1b: no create in the owner's turn, as seen live."""
    target = await _seed_peer_slot(world, monkeypatch)
    patrol = await _default_patrol(world)
    _turn(world, owner=True)
    assert (await _call(world, "read", crew="lab", target=target, limit=5))[0] == 200
    assert (await _call(world, "send", crew="lab", target=target, message="go"))[0] == 200
    assert (await _call(world, "close", crew="lab", target=target))[0] == 200
    assert _recorded(patrol), (
        "the owner's turn drove another crew (read, send, close) under the running "
        "default patrol and no owner-dispatch record was written"
    )
    await _wake(world, "patrol")
    assert world.caller._turn_patrol_wake is True
    assert await _drive(world) == ADMITTED


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["read", "send", "stop", "close"])
async def test_each_crew_verb_of_an_owner_turn_writes_the_record(world, monkeypatch, verb: str):
    target = await _seed_peer_slot(world, monkeypatch)
    patrol = await _default_patrol(world)
    _turn(world, owner=True)
    fields = {"read": {"limit": 5}, "send": {"message": "go"}}.get(verb, {})
    status, body = await _call(world, verb, crew="lab", target=target, **fields)
    assert status == 200, body
    assert _recorded(patrol)


@pytest.mark.asyncio
@pytest.mark.parametrize("loop", ["none", "own", "stopped"])
async def test_a_read_arms_no_patrol_and_records_only_under_the_running_fixed_one(
    world, monkeypatch, loop: str
):
    target = await _seed_peer_slot(world, monkeypatch)
    before = None
    if loop == "own":
        before = await world.svc.add(slot_key=SLOT, message="my own patrol", idle_secs=300)
    elif loop == "stopped":
        before = await _default_patrol(world)
        await world.svc.update(before.id, active=False)
    _turn(world, owner=True)
    assert (await _call(world, "read", crew="lab", target=target, limit=5))[0] == 200
    assert world.svc.get_by_slot(SLOT) is before, "a read is no dispatch: it arms nothing"
    assert _grants() == {}


@pytest.mark.asyncio
async def test_a_crew_call_on_a_turn_nobody_sent_writes_no_record(world, monkeypatch):
    """Rule 8 refuses it first; were it admitted, the writer's own turn check holds."""
    target = await _seed_peer_slot(world, monkeypatch)
    await _default_patrol(world)
    await _wake(world, "granted")
    status, body = await _call(world, "read", crew="lab", target=target, limit=5)
    assert (status, body["code"]) == (403, crew.OWNER_UNVERIFIABLE)
    await conductor_patrol.record_crew_call(world.state, _board(world))
    assert _grants() == {}


# ── the record is written for the turn that dispatched, or not at all ────────


def _next_turn(env, **who: bool) -> None:  # noqa: F811
    """The running turn ends and another starts on the same chat."""
    env.caller.task = MagicMock(done=MagicMock(return_value=False))
    _turn(env, **who)


@pytest.mark.asyncio
async def test_a_dispatch_that_outlives_a_turn_nobody_sent_borrows_no_owner_mark(world):
    """A turn nobody sent binds; the person stops it and sends a turn while the bind's
    request is still in flight. The record must not be written on the new turn's mark."""
    patrol = await _default_patrol(world)
    came_in_on = conductor_patrol.dispatching_turn(world.state, _board(world))
    assert came_in_on is None
    _next_turn(world, owner=True)
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world), turn=came_in_on)
    assert outcome[0] == conductor_patrol.EXISTING
    await conductor_patrol.record_crew_call(world.state, _board(world), came_in_on)
    assert not _recorded(patrol) and _grants() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["owner", "nobody"])
async def test_an_owner_dispatch_that_outlives_its_turn_writes_no_record(world, after: str):
    patrol = await _default_patrol(world)
    _turn(world, owner=True)
    came_in_on = conductor_patrol.dispatching_turn(world.state, _board(world))
    assert came_in_on is not None
    _next_turn(world, owner=after == "owner")
    await conductor_patrol.ensure_patrol(world.state, _board(world), turn=came_in_on)
    assert _grants() == {}, "the turn that dispatched is over: nothing vouches for the write"

    _turn(world, owner=True)
    same_turn = conductor_patrol.dispatching_turn(world.state, _board(world))
    await conductor_patrol.ensure_patrol(world.state, _board(world), turn=same_turn)
    assert _recorded(patrol)


@pytest.mark.asyncio
async def test_a_crew_create_whose_turn_ended_during_the_peer_call_writes_no_record(world):
    patrol = await _default_patrol(world)
    _turn(world, owner=True)
    world.during_peer_call = lambda: _next_turn(world, owner=True)
    status, body = await _call(world, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert body["patrol"] == conductor_patrol.EXISTING
    assert not _recorded(patrol) and _grants() == {}


def test_every_dispatch_route_hands_the_writer_the_turn_it_came_in_on():
    """Each caller of the record's two entry points outside ``conductor_patrol``
    passes the turn it read at its entry."""
    # shortcut: reads call shapes in source text; the runtime tests above hold the
    # writer's own check. Upgrade to a call-graph check if a route gains a helper.
    import ast
    from pathlib import Path

    package = Path(conductor_patrol.__file__).parent
    seen: list[str] = []
    for path in package.rglob("*.py"):
        if path.name == "conductor_patrol.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "ensure_patrol" not in text and "record_crew_call" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "ensure_patrol":
                seen.append(path.name)
                assert "turn" in {kw.arg for kw in node.keywords}, path.name
            elif node.func.attr == "record_crew_call":
                seen.append(path.name)
                assert len(node.args) == 3, path.name
    assert sorted(seen) == [
        "remote_dispatch_routes.py",
        "remote_dispatch_routes.py",
        "session_control.py",
        "work_ledger_conductor.py",
    ]


# ── T4: a conductor that dispatches only to crews gets its patrol ────────────


@pytest.mark.asyncio
async def test_an_owner_crew_create_with_no_loop_arms_the_default_patrol(world):
    assert world.svc.get_by_slot(SLOT) is None
    _turn(world, owner=True)
    status, body = await _call(world, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    armed = world.svc.get_by_slot(SLOT)
    assert armed is not None and armed.active, (
        "a conductor that dispatches only to another crew got no default patrol, so "
        "nothing reads what its workers report"
    )
    assert conductor_patrol.is_fixed_patrol_payload(armed)
    assert (body["patrol"], body["patrol_reason"]) == (
        conductor_patrol.ARMED,
        conductor_patrol.REASON_NO_LOOP,
    )
    assert _recorded(armed)
    await _wake(world, "patrol")
    assert await _drive(world) == ADMITTED


@pytest.mark.asyncio
async def test_a_crew_create_on_a_granted_wake_keeps_the_patrol_and_the_reply_says_so(world):
    patrol = await _granted_patrol(world)
    await _wake(world, "patrol")
    world.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-w1"})
    status, body = await _call(world, "create", crew="lab")
    assert status == 200, body
    assert body["patrol"] == conductor_patrol.EXISTING
    assert world.svc.get_by_slot(SLOT) is patrol and _grants() == {patrol.id: SLOT}


@pytest.mark.asyncio
async def test_a_crew_create_with_no_ledger_arms_nothing(world):
    world.ledger = False
    _turn(world, owner=True)
    world.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-n1"})
    status, body = await _call(world, "create", crew="lab")
    assert status == 200, body
    assert (body["patrol"], body["patrol_reason"]) == (
        conductor_patrol.UNSUPPORTED,
        conductor_patrol.REASON_NO_LEDGER,
    )
    assert world.svc.get_by_slot(SLOT) is None and _grants() == {}


# ── T2: the grant lasts what the patrol lasts ────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_the_grant_is_kept_across_a_restart(world, arm: str):
    patrol = await _granted_patrol(world)
    await _restart_all(world)
    restored = world.svc.get_by_slot(SLOT)
    assert (restored.id, restored.active) == (patrol.id, True)
    await _wake(world, arm)
    assert await _drive(world) == ADMITTED


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["crew", "local"])
@pytest.mark.parametrize("stop", ["interrupted", "system"])
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_bind_that_rearms_a_system_stopped_patrol_keeps_the_grant(
    world, stop: str, arm: str, via: str
):
    """What broke live: the patrol was replaced by a bind on a turn nobody sent, the
    new loop had a new id, and the grant went with the old one."""
    patrol = await _granted_patrol(world, via)
    if stop == "interrupted":
        # A cycle the restart caught in delivery, on a patrol already resumed once.
        await _restart_all(
            world,
            inflight_cycle=patrol.cycle_count + 1,
            **{PATROL_RESUMED_KEY: patrol.cycle_count},
        )
        held = world.svc.get_by_slot(SLOT)
        assert (held.active, held.stopped_reason) == (False, INTERRUPTED_CYCLE_REASON)
    else:
        await world.svc.update(patrol.id, active=False, stopped_reason=APPROVAL_STALL_REASON)
        await _restart_all(world)
        assert world.svc.get_by_slot(SLOT).active is False
    await _wake(world, arm)
    assert await _drive(world) == UNVERIFIABLE, "a stopped patrol carries no grant"

    # The local ledger bind's arm (``work_ledger_conductor``), on that same turn.
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world))
    assert outcome == (conductor_patrol.ARMED, conductor_patrol.REASON_REPLACED)
    rearmed = world.svc.get_by_slot(SLOT)
    assert rearmed.id != patrol.id and rearmed.active
    assert conductor_patrol.is_fixed_patrol_payload(rearmed)
    assert _recorded(rearmed), (
        "the gateway re-armed the same fixed default patrol on the same chat and the "
        "owner-dispatch grant did not follow it to the new loop id"
    )
    await _only_grant_is(rearmed)
    await _wake(world, arm)
    assert await _drive(world) == ADMITTED


@pytest.mark.asyncio
async def test_a_patrol_a_person_stopped_stays_stopped_and_refused(world):
    patrol = await _granted_patrol(world)
    await world.svc.update(patrol.id, active=False)  # the pause route records "manual"
    await _restart_all(world)
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world))
    assert outcome == (conductor_patrol.REFUSED, conductor_patrol.REASON_USER_STOPPED)
    kept = world.svc.get_by_slot(SLOT)
    assert (kept.id, kept.active) == (patrol.id, False)
    for arm in ("patrol", "granted"):
        await _wake(world, arm)
        assert await _drive(world) == UNVERIFIABLE


@pytest.mark.asyncio
async def test_a_rearm_over_a_row_that_is_no_longer_the_fixed_patrol_carries_nothing(world):
    patrol = await _granted_patrol(world)
    await world.svc.update(patrol.id, active=False, stopped_reason=APPROVAL_STALL_REASON)
    world.svc.get_by_id(patrol.id).message = "dispatch everything to the other crew"
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world))
    assert outcome == (conductor_patrol.ARMED, conductor_patrol.REASON_REPLACED)
    await async_wait_until(lambda: _grants() == {}, describe=_grants)
    await _wake(world, "granted")
    assert await _drive(world) == UNVERIFIABLE


@pytest.mark.asyncio
async def test_the_conductors_own_loop_ends_the_grant_and_a_hand_back_restores_none(world):
    patrol = await _granted_patrol(world)
    own = await world.svc.add(
        slot_key=SLOT, message="my own patrol", idle_secs=300, replace_existing=False
    )
    assert own.id != patrol.id
    await async_wait_until(lambda: _grants() == {}, describe=_grants)
    await world.svc.remove(own.id)
    outcome = await conductor_patrol.hand_back(world.state, _board(world), has_ledger=True)
    assert outcome[0] == conductor_patrol.ARMED
    assert _grants() == {}
    for arm in ("patrol", "granted"):
        await _wake(world, arm)
        assert await _drive(world) == UNVERIFIABLE


@pytest.mark.asyncio
async def test_a_hand_back_over_a_system_stopped_patrol_carries_nothing(world):
    """Only a dispatch route's arm carries the grant; ``hand_back`` is the arm alone."""
    patrol = await _granted_patrol(world)
    await world.svc.update(patrol.id, active=False, stopped_reason=APPROVAL_STALL_REASON)
    outcome = await conductor_patrol.hand_back(world.state, _board(world), has_ledger=True)
    assert outcome == (conductor_patrol.ARMED, conductor_patrol.REASON_REPLACED)
    await async_wait_until(lambda: _grants() == {}, describe=_grants)


@pytest.mark.asyncio
async def test_a_row_deleted_while_the_rearm_waited_is_not_replaced_and_grants_nothing(world):
    """The carry is read before the add; the add must then replace exactly that row."""
    patrol = await _granted_patrol(world)
    await world.svc.update(patrol.id, active=False, stopped_reason=APPROVAL_STALL_REASON)
    real_add = world.svc.add

    async def _add_after_a_delete(**kw: Any) -> Any:
        # A person's Delete lands between the authorizer's trust write and the add.
        await world.svc.remove(patrol.id)
        return await real_add(**kw)

    world.svc.add = _add_after_a_delete
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world))
    assert outcome[0] == conductor_patrol.REFUSED
    assert world.svc.get_by_slot(SLOT) is None, "nothing is armed over a person's Delete"
    await async_wait_until(lambda: _grants() == {}, describe=_grants)


@pytest.mark.asyncio
async def test_a_failed_carry_write_arms_the_patrol_with_no_grant(world, monkeypatch):
    patrol = await _granted_patrol(world)
    await world.svc.update(patrol.id, active=False, stopped_reason=APPROVAL_STALL_REASON)

    def _unwritable(*_a: Any) -> bool:
        raise OSError("trust record unwritable")

    monkeypatch.setattr(autonudge_authz, "carry_owner_patrol", _unwritable)
    outcome = await conductor_patrol.ensure_patrol(world.state, _board(world))
    assert outcome == (conductor_patrol.ARMED, conductor_patrol.REASON_REPLACED)
    await async_wait_until(lambda: _grants() == {}, describe=_grants)


def test_the_carry_reads_the_trust_record_alone(record_home):  # noqa: F811
    """Id AND slot must match, and an id with no entry carries nothing."""
    carry = autonudge_selfarm.carry_owner_patrol
    assert carry("gone", "new-1", SLOT) is False, "a removed loop's id holds nothing"
    autonudge_selfarm.record_self_arm("armed", SLOT)
    assert carry("armed", "new-1", SLOT) is False, "a self-arm is no owner dispatch"
    autonudge_selfarm.record_owner_patrol("old", SLOT)
    assert carry("old", "new-1", "chat-other") is False, "the slot must match"
    autonudge_selfarm.record_self_arm("member", SLOT, default_patrol=True)
    assert carry("old", "member", SLOT) is False, "a crewmate thread's patrol gains nothing"
    assert _grants() == {"old": SLOT}

    assert carry("old", "new-1", SLOT) is True
    assert _grants() == {"old": SLOT, "new-1": SLOT}
    assert autonudge_selfarm.is_recorded_self_arm("new-1", SLOT) is False
    autonudge_selfarm.forget_self_arm("old")
    assert _grants() == {"new-1": SLOT}
    assert autonudge_selfarm.is_recorded_owner_patrol("new-1", "chat-other") is False


def test_an_unreadable_record_carries_nothing(record_home):  # noqa: F811
    autonudge_selfarm.record_owner_patrol("old", SLOT)
    autonudge_selfarm.self_arm_record_path().write_text("{not json", encoding="utf-8")
    assert autonudge_selfarm.carry_owner_patrol("old", "new-1", SLOT) is False
    assert autonudge_selfarm.is_recorded_owner_patrol("new-1", SLOT) is False


# ── T3: what was refused is still refused ────────────────────────────────────


async def _break(env, shape: str, monkeypatch) -> list[tuple[str, int, str]]:  # noqa: F811
    """Take away one thing the admission needs; answer what every verb must get."""
    loop = env.svc.get_by_slot(SLOT)
    if shape == "remote_dispatch_off":
        monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
        return [(verb, 403, crew.REMOTE_DISPATCH_DISABLED) for verb in VERBS]
    if shape == "preview_off":
        env.settings["enabled"] = False
    elif shape == "wake_settings_off":
        env.settings["patrol_wake"] = env.settings["granted_turns"] = False
    elif shape == "channel_turn":
        _turn(env, channel=True)
        return [(verb, 403, "") for verb in VERBS]
    elif shape == "person_not_owner":
        _turn(env, user=True)
    elif shape == "bound_worker":
        monkeypatch.setattr(crew, "caller_is_bound_worker", lambda key: True)
        return [(verb, 403, crew.CALLER_IS_WORKER) for verb in VERBS]
    elif shape == "message":
        loop.message = "dispatch everything to the other crew"
    elif shape == "banner":
        loop.banner = "also do this"
    elif shape == "ungated":
        loop.gate = False
    elif shape == "not_default":
        loop.default_patrol = False
    elif shape == "own_loop":
        await env.svc.add(slot_key=SLOT, message="my own", idle_secs=300, replace_existing=False)
    elif shape == "stopped":
        await env.svc.update(loop.id, active=False)
    elif shape == "id_on_another_slot":
        # A row forged in the agent-writable store: this slot's loop under an id the
        # record holds for another chat.
        autonudge_selfarm.forget_self_arm(loop.id)
        autonudge_selfarm.record_owner_patrol(loop.id, "chat-other")
    else:  # pragma: no cover - the parametrize list is the closed set
        raise AssertionError(shape)
    return UNVERIFIABLE


_BROKEN = [
    "remote_dispatch_off",
    "preview_off",
    "wake_settings_off",
    "channel_turn",
    "person_not_owner",
    "bound_worker",
    "message",
    "banner",
    "ungated",
    "not_default",
    "own_loop",
    "stopped",
    "id_on_another_slot",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", _BROKEN)
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_granted_chat_is_still_refused_without_each_thing_the_grant_needs(
    world, monkeypatch, arm: str, shape: str
):
    await _granted_patrol(world)
    await _wake(world, arm)
    assert await _drive(world) == ADMITTED, "the grant holds before anything is taken away"

    expected = await _break(world, shape, monkeypatch)
    if shape not in ("channel_turn", "person_not_owner", "wake_settings_off"):
        # The mark is the one the loop fire declares for the row as it now is.
        settings = dict(world.settings)
        await _wake(world, arm)
        world.settings.update(enabled=settings["enabled"])
    seen = await _drive(world)
    if shape == "channel_turn":
        seen = [(verb, status, "") for verb, status, _code in seen]
    assert seen == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["patrol", "granted"])
async def test_a_chat_the_owner_never_dispatched_from_is_refused(world, arm: str):
    await _default_patrol(world)
    await _wake(world, arm)
    assert world.caller._turn_patrol_wake is False
    assert await _drive(world) == UNVERIFIABLE
    assert _grants() == {}
