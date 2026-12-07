"""``GET /api/crew-board/capacity``: this computer's room for the all-projects Board.

The page counts worker chats itself from the boards; this route answers the probe
behind ``resource_status``, the name a local story's ``runs_on`` carries, and the
seats: the worker chats open on this gateway and ``session.worker_chat_seats``, the
cap the operator set, or ``None``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew import resource_status
from kiro_crew.dashboard.handlers import crew_board_capacity as capacity
from kiro_crew.relay_client import lease

OWNER = "owner-subject"


def _plain_state() -> SimpleNamespace:
    """A gateway state with no open worker chat."""
    return SimpleNamespace(owner_id=OWNER, worker_slot_count=lambda: 0)


def _status(available_gb: float, posture: str, pressure_level: int | None = None):
    return resource_status.ResourceStatus(
        available_gb=available_gb,
        cpu_count=8,
        load_per_cpu=0.1,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=2.0,
        memory_pressure_level=pressure_level,
    )


async def _get(monkeypatch, status, *, user: str = OWNER, app: str = "", state=None):
    calls: list[int] = []

    def probe(cfg=None):
        calls.append(1)
        return status

    monkeypatch.setattr(resource_status, "probe", probe)
    monkeypatch.setattr(lease, "default_display_name", lambda: "this-computer")
    request = make_mocked_request(
        "GET",
        "/api/crew-board/capacity",
        app={"state": state if state is not None else _plain_state()},
    )
    request["user"] = user
    request["app"] = app
    response = await capacity.api_crew_board_capacity(request)
    return response, calls


@pytest.mark.asyncio
async def test_the_owner_reads_the_probe_and_this_computers_name(monkeypatch):
    response, calls = await _get(monkeypatch, _status(10.34, resource_status.POSTURE_AMPLE))
    assert response.status == 200
    assert json.loads(response.body.decode()) == {
        "name": "this-computer",
        "available_gb": 10.3,
        "posture": "ample",
        "tight_gb": 4.0,
        "critical_gb": 2.0,
        "pressure_held": False,
        "crews": [],
        "seat_cap": None,
        "seats_in_use": 0,
    }
    assert calls == [1]


class _State:
    """A gateway state the patrol's readings can be keyed by (weakly referenceable)."""

    owner_id = OWNER

    def worker_slot_count(self) -> int:
        return 0


class _Linked:
    """The crew manager and its registry in one: every crew is connected but *down*."""

    def __init__(self, names: dict[str, str], down: tuple[str, ...]) -> None:
        self.names, self.down = names, down

    def status(self, instance_id: str):
        value = "disconnected" if instance_id in self.down else "connected"
        return SimpleNamespace(state=SimpleNamespace(value=value))

    def list(self):
        return [SimpleNamespace(id=cid, name=name) for cid, name in self.names.items()]


def _linked(monkeypatch, readings, names=None, *, down=(), preview=True) -> _State:
    """A state whose patrol took *readings* (``{id: (word, read at)}``) of crews named
    by *names* (by id, else each id), at a clock of 1000, with the preview *preview*."""
    from kiro_crew.dashboard import patrol_seats
    from kiro_crew.dashboard.handlers import remote_placement as placement
    from kiro_crew.dashboard.remote_dispatch_headroom import RemoteDispatchSettings

    state = _State()
    state.instances_manager = state.instances_registry = _Linked(  # type: ignore[attr-defined]
        names or {cid: cid for cid in readings}, tuple(down)
    )
    monkeypatch.setattr(
        placement,
        "remote_dispatch_settings",
        lambda: RemoteDispatchSettings(enabled=preview, memory_gb=2.0, disk_gb=10.0),
    )
    monkeypatch.setattr(patrol_seats, "_clock", lambda: 1000.0)
    monkeypatch.setitem(patrol_seats._READINGS, state, dict(readings))
    return state


def test_a_crews_room_is_the_patrols_last_fresh_reading_by_its_runs_on_name(monkeypatch):
    from kiro_crew.dashboard import patrol_seats

    state = _linked(
        monkeypatch,
        {
            "inst-b": ("", 990.0),
            "inst-a": ("memory", 995.0),
            "inst-old": ("", 1000.0 - patrol_seats.ROOM_FRESH_SECS - 1),
        },
        {"inst-b": "demo-crew", "inst-a": "", "inst-old": "old-crew"},
    )
    assert capacity.crew_rooms(state) == [
        {"name": "demo-crew", "room": ""},
        {"name": "inst-a", "room": "memory"},
    ]
    # Read only: asking again starts no crew read and stores nothing.
    assert patrol_seats._REFRESHING.get(state) is None
    assert len(patrol_seats._READINGS[state]) == 3


def test_no_patrol_reading_names_no_crew(monkeypatch):
    state = _linked(monkeypatch, {}, {"inst-a": "demo-crew"})
    assert capacity.crew_rooms(state) == []
    assert capacity.crew_rooms(_State()) == []
    assert capacity.crew_rooms(SimpleNamespace(owner_id=OWNER)) == []


@pytest.mark.asyncio
async def test_a_crew_that_went_away_reads_unreachable_not_its_last_room(monkeypatch):
    """The patrol read room 4 minutes ago, then the crew's connection dropped."""
    state = _linked(monkeypatch, {"demo-crew": ("", 760.0)}, down=("demo-crew",))
    response, _calls = await _get(monkeypatch, _status(10.0, "ample"), state=state)
    assert json.loads(response.body.decode())["crews"] == [
        {"name": "demo-crew", "room": "unreachable"}
    ]


@pytest.mark.asyncio
async def test_the_preview_off_shows_no_crews_room(monkeypatch):
    state = _linked(monkeypatch, {"demo-crew": ("", 990.0)}, preview=False)
    response, _calls = await _get(monkeypatch, _status(10.0, "ample"), state=state)
    assert json.loads(response.body.decode())["crews"] == []


@pytest.mark.asyncio
async def test_the_board_and_the_patrol_say_the_same_word_for_each_crew(monkeypatch):
    """One state, both readers; the Board leaves out only what the patrol calls unknown."""
    from kiro_crew.dashboard import patrol_seats

    stale = 1000.0 - patrol_seats.ROOM_FRESH_SECS - 1
    state = _linked(
        monkeypatch,
        {
            "room": ("", 990.0),
            "short": ("memory", 995.0),
            "gone": ("", 990.0),
            "stale": ("", stale),
            "mute": (patrol_seats.UNREACHABLE, 990.0),
        },
        {cid: cid for cid in ("room", "short", "gone", "stale", "mute", "new", "gone-new")},
        down=("gone", "gone-new"),
    )
    refreshed: list[list[str]] = []
    monkeypatch.setattr(patrol_seats, "_refresh", lambda _s, _m, ids, *_a: refreshed.append(ids))
    patrol = await patrol_seats.crew_rooms(state)
    board = [(crew["name"], crew["room"]) for crew in capacity.crew_rooms(state)]
    assert (
        board
        == sorted((name, word) for name, word in patrol if word != patrol_seats.UNKNOWN)
        == [
            ("gone", "unreachable"),
            ("gone-new", "unreachable"),
            ("mute", "unreachable"),
            ("room", ""),
            ("short", "memory"),
        ]
    )
    # Only the patrol reads again, and only the crews that are connected.
    assert refreshed == [["room", "short", "stale", "mute", "new"]]


@pytest.mark.asyncio
async def test_unmeasured_memory_is_null_not_zero(monkeypatch):
    response, _calls = await _get(monkeypatch, _status(-1.0, resource_status.POSTURE_UNKNOWN))
    body = json.loads(response.body.decode())
    assert body["available_gb"] is None
    assert body["posture"] == "unknown"


def test_kernel_pressure_is_reported_beside_the_posture():
    from kiro_crew import platform_compat

    held = capacity.capacity_payload(
        _status(9.0, resource_status.POSTURE_AMPLE, platform_compat.MEMORY_PRESSURE_WARN), "x"
    )
    assert held["posture"] == "ample"
    assert held["pressure_held"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("user", "app"), [("someone-else", ""), (OWNER, "some-app")])
async def test_anyone_but_the_owner_is_refused_before_the_probe(monkeypatch, user, app):
    response, calls = await _get(
        monkeypatch, _status(10.0, resource_status.POSTURE_AMPLE), user=user, app=app
    )
    assert response.status in (401, 403)
    assert calls == []


@pytest.mark.asyncio
async def test_the_deferred_route_reaches_the_handler_on_cookie_auth(monkeypatch):
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
    from kiro_crew.dashboard.server_runtime import mcp_routes

    monkeypatch.setattr(resource_status, "probe", lambda cfg=None: _status(8.0, "ample"))
    monkeypatch.setattr(lease, "default_display_name", lambda: "this-computer")
    route = mcp_routes._deferred("crew_board_capacity", "api_crew_board_capacity")
    request = make_mocked_request(
        "GET", "/api/crew-board/capacity", app={"state": _plain_state()}
    )
    request["user"] = OWNER
    request["app"] = ""
    response = await route(request)
    assert response.status == 200
    assert json.loads(response.body.decode())["name"] == "this-computer"
    path = "/api/crew-board/capacity"
    assert not any(path == p or path.startswith(p + "/") for p in _STRICT_INTERNAL_API_PATHS)


# -- seats: the worker chats open here, and the cap the operator set ----------------


def _write_session(session: dict | None) -> None:
    """This test's data home holds *session* as its ``session`` section (none: no file)."""
    from kiro_crew.config.loader import _invalidate_config_cache, config_path

    path = config_path()
    if session is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"session": session}), encoding="utf-8")
    # Rewritten within one mtime tick of another test's write, so drop the cached parse.
    _invalidate_config_cache()


def _gateway_with_workers(tmp_path, workers: int):
    """A real gateway state holding *workers* chats another chat opened, plus the
    chats that are not worker chats: the person's own tab, the chat that opened the
    workers, and a chat a cron opened."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    state.owner_id = OWNER
    lead = state.get_or_create_slot("lead")
    state.get_or_create_slot("mine")
    state.get_or_create_slot("from-cron")._created_by = "cron:nightly"
    for i in range(workers):
        state.get_or_create_slot(f"worker-{i}")._created_by = f"dashboard:{lead.key}"
    return state


async def _seats(monkeypatch, state) -> tuple[object, object]:
    monkeypatch.setattr(capacity, "crew_rooms", lambda _state: [])
    response, _calls = await _get(monkeypatch, _status(10.0, "ample"), state=state)
    assert response.status == 200
    body = json.loads(response.body.decode())
    return body["seat_cap"], body["seats_in_use"]


@pytest.mark.asyncio
async def test_with_no_cap_set_the_route_sends_null_and_the_count(monkeypatch, tmp_path):
    _write_session(None)
    assert await _seats(monkeypatch, _gateway_with_workers(tmp_path, 3)) == (None, 3)


@pytest.mark.asyncio
async def test_under_the_cap_the_route_sends_the_cap_and_the_count(monkeypatch, tmp_path):
    _write_session({"worker_chat_seats": 4})
    assert await _seats(monkeypatch, _gateway_with_workers(tmp_path, 3)) == (4, 3)


@pytest.mark.asyncio
async def test_at_the_cap_the_count_equals_the_cap(monkeypatch, tmp_path):
    _write_session({"worker_chat_seats": 3})
    assert await _seats(monkeypatch, _gateway_with_workers(tmp_path, 3)) == (3, 3)


@pytest.mark.parametrize("stored", [0, -2, 501, "many", True, 16.5, None])
def test_a_cap_that_names_no_seat_count_reads_as_unset(stored):
    """Not clamped: a value outside 1-500 is not a number the operator chose."""
    _write_session({"worker_chat_seats": stored})
    assert capacity.seat_cap() is None


def test_a_set_cap_is_read_again_on_the_next_read():
    _write_session({"worker_chat_seats": 16})
    assert capacity.seat_cap() == 16
    _write_session({"worker_chat_seats": 500})
    assert capacity.seat_cap() == 500
