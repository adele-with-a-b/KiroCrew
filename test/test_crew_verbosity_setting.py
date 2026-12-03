"""The per-Bot ``verbosity`` field: the Bot's own reply style.

``""`` is Inherited: the Bot follows ``dashboard.verbosity``. Otherwise it is one of
that setting's levels. Owner-set only. These tests pin what the field rests on, in
the same shape as ``test_crew_worker_conducts_setting``:

* it defaults to Inherited and round-trips through the real config load and save,
* a record without the key, and junk in the hand-editable file, read as Inherited,
  never as a level (a bad value must not mean "no reply-style rules"),
* the API refuses an unknown level before any write, stores a retired level as
  what it now means, clears with ``""``, refuses a caller who is not the owner, and
  the roster row carries the value.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections import VERBOSITY_LEVELS, coerce_member_verbosity

_OWNER_CHECK = "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request"


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    _floor_monkeypatch.setattr(_OWNER_CHECK, lambda request: True)


def _write_raw(name: str, value: object, *, drop: bool = False) -> None:
    """Put *value* under ``agents.<name>.verbosity`` in config.json as a hand edit would."""
    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if drop:
        data["agents"][name].pop("verbosity", None)
    else:
        data["agents"][name]["verbosity"] = value
    path.write_text(json.dumps(data), encoding="utf-8")


def _seed(name: str, **fields: object) -> None:
    cfg = KiroCrewConfig.load()
    cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="kirocrew", **fields)
    cfg.save()


class TestConfigField:
    def test_defaults_to_inherited(self):
        assert KiroCrewAgentConfig(kiro_agent="x").verbosity == ""

    @pytest.mark.parametrize("level", VERBOSITY_LEVELS)
    def test_each_level_round_trips_through_save_and_load(self, level):
        _seed("lead", verbosity=level)
        _seed("plain")
        again = KiroCrewConfig.load()
        assert again.agents["lead"].verbosity == level
        assert again.agents["plain"].verbosity == ""

    def test_a_record_without_the_key_is_inherited(self):
        """Every Bot that exists today has no key; none of them changes."""
        _seed("old")
        _write_raw("old", None, drop=True)
        assert KiroCrewConfig.load().agents["old"].verbosity == ""

    @pytest.mark.parametrize(
        "junk", ["loud", "Concise", " concise", 3, True, None, ["concise"], {}]
    )
    def test_junk_in_config_reads_as_inherited(self, junk):
        """config.json is hand-editable: junk must read as Inherited, never as a level."""
        _seed("weird")
        _write_raw("weird", junk)
        assert KiroCrewConfig.load().agents["weird"].verbosity == ""

    def test_the_retired_level_loads_and_saves_as_answer_only(self):
        _seed("legacy")
        _write_raw("legacy", "ultra")
        cfg = KiroCrewConfig.load()
        assert cfg.agents["legacy"].verbosity == "answer_only"
        cfg.save()
        data = json.loads((config_dir() / "config.json").read_text(encoding="utf-8"))
        assert data["agents"]["legacy"]["verbosity"] == "answer_only"

    def test_the_coercer_keeps_exactly_the_levels(self):
        assert {coerce_member_verbosity(level) for level in VERBOSITY_LEVELS} == set(
            VERBOSITY_LEVELS
        )
        assert coerce_member_verbosity("") == ""


def _crud_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

    app = web.Application()
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    return app


@pytest.fixture()
def seeded_agent():
    cfg = KiroCrewConfig.load()
    cfg.agents["existing"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", workspace="default", memory_store="default"
    )
    cfg.save()
    return "existing"


class TestUpdateEndpoint:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", VERBOSITY_LEVELS)
    async def test_a_level_is_stored(self, seeded_agent, level):
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": level})
            assert resp.status == 200
        assert KiroCrewConfig.load().agents[seeded_agent].verbosity == level

    @pytest.mark.asyncio
    async def test_empty_clears_a_pick_back_to_inherited(self, seeded_agent):
        async with TestClient(TestServer(_crud_app())) as client:
            await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": "concise"})
            assert KiroCrewConfig.load().agents[seeded_agent].verbosity == "concise"
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": ""})
            assert resp.status == 200
        assert KiroCrewConfig.load().agents[seeded_agent].verbosity == ""

    @pytest.mark.asyncio
    async def test_the_retired_level_is_stored_as_what_it_now_means(self, seeded_agent):
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": "ultra"})
            assert resp.status == 200
        assert KiroCrewConfig.load().agents[seeded_agent].verbosity == "answer_only"

    @pytest.mark.asyncio
    async def test_other_updates_leave_the_pick_alone(self, seeded_agent):
        async with TestClient(TestServer(_crud_app())) as client:
            await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": "concise"})
            await client.put(f"/api/agents/{seeded_agent}", json={"starred": True})
        stored = KiroCrewConfig.load().agents[seeded_agent]
        assert stored.verbosity == "concise"
        assert stored.starred is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("junk", ["loud", "inherit", 3, None, ["concise"], {"level": 1}])
    async def test_an_unknown_level_is_refused_and_writes_nothing(self, seeded_agent, junk):
        """The check runs before any write: the other field in the body is not saved."""
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded_agent}",
                json={"workspace": "other", "verbosity": junk},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_verbosity"
        stored = KiroCrewConfig.load().agents[seeded_agent]
        assert stored.verbosity == ""
        assert stored.workspace == "default"

    @pytest.mark.asyncio
    async def test_a_caller_who_is_not_the_owner_is_refused(self, seeded_agent, _floor_monkeypatch):
        _floor_monkeypatch.setattr(_OWNER_CHECK, lambda request: False)
        async with TestClient(TestServer(_crud_app())) as client:
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"verbosity": "concise"})
            assert resp.status == 403
        assert KiroCrewConfig.load().agents[seeded_agent].verbosity == ""


def _members_app(state) -> web.Application:
    from kiro_crew.dashboard.handlers.members import api_members

    @web.middleware
    async def _auth(request: web.Request, handler):
        request.setdefault("app", "")
        request.setdefault("user", "local-app")
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = state
    app.router.add_get("/api/members", api_members)
    return app


class TestRosterCarriesThePick:
    @pytest.mark.asyncio
    async def test_roster_rows_carry_the_pick(self, tmp_path):
        stale = KiroCrewAgentConfig(kiro_agent="stale")
        # A record built in memory outside the loader: the row still ships a level.
        object.__setattr__(stale, "verbosity", "free text")
        fake = SimpleNamespace(
            agents={
                "lead": KiroCrewAgentConfig(kiro_agent="lead", verbosity="concise"),
                "plain": KiroCrewAgentConfig(kiro_agent="plain"),
                "stale": stale,
            },
            default_agent="plain",
            memory_stores={},
            degraded_sections=frozenset(),
        )
        state = _make_state(tmp_path)
        with patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=fake):
            async with TestClient(TestServer(_members_app(state))) as client:
                resp = await client.get("/api/members")
                assert resp.status == 200
                rows = {r["name"]: r for r in (await resp.json())["members"]}
        assert rows["lead"]["verbosity"] == "concise"
        assert rows["plain"]["verbosity"] == ""
        assert rows["stale"]["verbosity"] == ""
