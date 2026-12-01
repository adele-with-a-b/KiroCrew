"""A crew session the hub retired and then closed answers for itself (wave 8).

When a crew stays away past the retire timeout, the hub retires the item's
binding and drops the slot from the opener's dispatch record; once the crew is
back, the hub closes that slot and the history entry reads ``destroyed``. Drives
the real ``/api/session-control/*`` handlers over the stub peer
``test_session_control_crew`` uses, with the history written by the real store.
Pinned here:

* ``close`` of a destroyed slot on the caller's own board answers closed and
  destroyed, and sends nothing to the crew;
* ``send``, ``read`` and ``stop`` on it answer ``crew_target_destroyed``, with no
  peer call;
* the same slot key on another crew, the entry on another caller's board, and a
  dirty board are refused ``crew_target_not_dispatched`` as before;
* a ``retired`` slot still closes through its crew and refuses the rest
  ``crew_target_retired``.
"""

from __future__ import annotations

from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_session_control_crew import INSTANCE, _call, env  # noqa: F401 -- ``env`` is a fixture

from kiro_crew import session_ledger, work_ledger
from kiro_crew.dashboard.handlers import remote_ingest

SLOT = "chat-77"

#: The refusal a slot this caller's board does not hold gets, as before.
NOT_DISPATCHED = (
    403,
    "crew_target_not_dispatched",
    "this session holds no record of opening that crew session with "
    "session_create(crew=) on that crew, and your work ledger shows no open item "
    "bound to it there; open a crew session you will keep driving with work_item=",
)

_VERBS = (("send", {"message": "again"}), ("read", {"limit": 5}), ("stop", {}))


def _history(board: str, state: str, crew: str = INSTANCE) -> None:
    """An item on *board* whose history holds :data:`SLOT` on *crew* as *state*.

    Written through the store calls the hub's ingest makes: bind, retire, destroy.
    """
    work_ledger.ensure_conductor(board, goal="ship it")
    created = work_ledger.apply_conductor_action(
        board, "create", title="t", acceptance={"kind": "human_approval"}
    )
    item_id = created["item"].item_id
    pair = {"worker_session_key": SLOT, "worker_instance_id": crew}
    work_ledger.apply_remote_bind(board, item_id, **pair)
    work_ledger.apply_remote_retire(board, item_id, reason="crew_unreachable", **pair)
    if state == "destroyed":
        work_ledger.apply_remote_destroy(board, item_id, **pair)


def _board(env) -> str:  # noqa: F811 -- shadows the imported fixture name
    return session_ledger.ledger_key(_key(env.caller))


def _refusal(status: int, body: dict) -> tuple[int, str, str]:
    return status, body["code"], body["error"]


def test_a_destroyed_slot_closes_from_its_entry_with_no_crew_call(env):  # noqa: F811
    _history(_board(env), "destroyed")

    status, body = _call(env, "close", crew="lab", target=SLOT)

    assert status == 200, body
    assert body == {
        "target": SLOT,
        "crew": INSTANCE,
        "closed": True,
        "destroyed": True,
        "crew_name": "lab",
    }
    assert env.peer.calls == []


def test_send_read_and_stop_on_a_destroyed_slot_say_the_hub_closed_it(env):  # noqa: F811
    _history(_board(env), "destroyed")
    for verb, fields in _VERBS:
        status, body = _call(env, verb, crew="lab", target=SLOT, **fields)
        assert _refusal(status, body) == (
            403,
            "crew_target_destroyed",
            "that crew session's binding was retired and this hub closed it",
        ), verb
    assert env.peer.calls == []


def test_the_same_slot_key_on_another_crew_is_refused_as_before(env):  # noqa: F811
    _history(_board(env), "destroyed", crew="inst-b")
    for verb, fields in (("close", {}), *_VERBS):
        status, body = _call(env, verb, crew="lab", target=SLOT, **fields)
        assert _refusal(status, body) == NOT_DISPATCHED, verb
    assert env.peer.calls == []


def test_a_destroyed_entry_on_another_callers_board_is_refused_as_before(env):  # noqa: F811
    other = _slot(env.state, "chat-2")
    _history(session_ledger.ledger_key(_key(other)), "destroyed")
    for verb, fields in (("close", {}), *_VERBS):
        status, body = _call(env, verb, crew="lab", target=SLOT, **fields)
        assert _refusal(status, body) == NOT_DISPATCHED, verb
    assert env.peer.calls == []


def test_a_destroyed_slot_on_a_dirty_board_is_refused_as_before(env, monkeypatch):  # noqa: F811
    _history(_board(env), "destroyed")

    async def _dirty(*_a, **_k):
        return object()

    monkeypatch.setattr(remote_ingest, "_refuse_if_dirty", _dirty)
    for verb, fields in (("close", {}), *_VERBS):
        status, body = _call(env, verb, crew="lab", target=SLOT, **fields)
        assert _refusal(status, body) == NOT_DISPATCHED, verb
    assert env.peer.calls == []


def test_a_retired_slot_still_closes_through_its_crew(env):  # noqa: F811
    _history(_board(env), "retired")
    for verb, fields in _VERBS:
        status, body = _call(env, verb, crew="lab", target=SLOT, **fields)
        assert (status, body["code"]) == (403, "crew_target_retired"), verb
    assert env.peer.calls == []

    status, body = _call(env, "close", crew="lab", target=SLOT)

    assert (status, body["closed"]) == (200, True), body
    assert [(c["method"], c["path"]) for c in env.peer.calls] == [
        ("DELETE", f"api/chat/slots/{SLOT}")
    ]
