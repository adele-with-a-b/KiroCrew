"""``GET /api/apps`` answers from memory while nothing it read has changed.

The rows the list keeps (``apps.list_memo``) are checked from four sides: a second
request reads no file and runs on the list's own pool; a reader with kept rows is
answered from them at once while the rest of their check runs behind the answer;
every kind of change gives a new row (a gateway writer's and the owner's records on
the next request; a hand edit or a write by another process once the check behind
an answer has seen it); and the answer's bytes are the ones a fresh build gives,
for the owner and for every other caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import os
import shutil
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from app_manager_helpers import app_home_fixture  # noqa: F401 -- requested by name
from app_manager_helpers import _make_app_source
from dashboard_owner_helpers import NoConfiguredOwner

from kiro_crew.apps import list_memo, official_catalog, protected_app_state
from kiro_crew.apps import routes as app_routes
from kiro_crew.apps import startup_modules
from kiro_crew.apps.manager import (
    INSTALLED_META_FILENAME,
    app_dir,
    disable_app,
    enable_app,
    install_app,
    uninstall_app,
)
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import conditional_get
from kiro_crew.shared_crew.contracts import SSM_REQUEST_KEY
from kiro_crew.testing.wait import default_timeout


@pytest.fixture(autouse=True)
def _cold_memo() -> Iterator[None]:
    list_memo.clear()
    yield
    pending = list_memo.last_check()
    if pending is not None:
        pending.result(default_timeout())
    list_memo.clear()


@pytest.fixture(autouse=True)
def _owner_is_named(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's dashboard is the request whose user is ``owner``."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: request.get("user") == "owner",
    )


# --- which files a request opens ---------------------------------------------

_OPENED: list[str] | None = None
#: The list's own pool (``executors.apps_list_executor``) names its threads so.
_LIST_THREADS = "mc-appslist"


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if (
        _OPENED is not None
        and event == "open"
        and isinstance(args[0], (str, bytes, os.PathLike))
        and threading.current_thread().name.startswith(_LIST_THREADS)
    ):
        _OPENED.append(os.path.realpath(os.fsdecode(args[0])))


sys.addaudithook(_audit)  # idle outside ``_opened_under``; a hook cannot be removed


@contextlib.contextmanager
def _opened_under(root: Path) -> Iterator[list[str]]:
    """Every file under *root* the list's own threads opened inside the block.

    Another thread of the test process may write under the data home meanwhile;
    what it opens is not the list's.
    """
    global _OPENED
    seen: list[str] = []
    found: list[str] = []
    _OPENED = seen
    try:
        yield found
    finally:
        _OPENED = None
        prefix = os.path.realpath(root) + os.sep
        found.extend(path for path in seen if path.startswith(prefix))


# --- helpers -----------------------------------------------------------------


def _install(tmp_path: Path, name: str, **manifest: Any) -> None:
    result = install_app(_make_app_source(tmp_path, name=name, **manifest))
    assert result.ok, result.error
    enabled = enable_app(name)
    assert enabled.ok, enabled.error


def _request(user: str = "guest", method: str = "GET", path: str = "/api/apps", **kw: Any):
    app = web.Application()
    app["state"] = NoConfiguredOwner()
    request = make_mocked_request(method, path, app=app, **kw)
    request["user"] = user
    request["app"] = ""
    return request


async def _settled() -> None:
    """Wait for the check the last read asked behind its answer, if one is running.

    A read answered from the kept rows returns before the rest of its check has run,
    so a test's next step never races that check. A blocking wait, not one through
    the loop: the check needs nothing from the loop, and a wake through the loop's
    socket can run the test's teardown before the pool's thread is idle again.
    """
    pending = list_memo.last_check()
    if pending is not None:
        pending.result(default_timeout())


async def _get(user: str = "guest") -> bytes:
    """One read's answer, once the check its answer asked behind it has run."""
    response = await app_routes.handle_list_apps(_request(user))
    assert response.status == 200
    await _settled()
    return response.body


async def _rows(user: str = "guest") -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in json.loads(await _get(user))}


async def _rows_once_checked(user: str = "guest") -> dict[str, dict[str, Any]]:
    """The rows of the read after the check behind an answer has seen a change.

    A change made outside the gateway to anything but the owner's records is found
    by the check that runs behind an answer: the read right after the change is
    still answered from the kept rows, and ``_get`` waits for its check.
    """
    await _get(user)
    return await _rows(user)


def _fresh_answer(*, owner: bool) -> bytes:
    """The bytes the handler sent before it kept anything: read, stamp, serialize."""
    rows = app_routes._listed_apps_with_trust()
    startup_modules.stamp_startup(rows, owner=owner)
    return web.json_response(rows).body


def _count_builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The thread name of every walk of the apps folder, from here on.

    One build is made first and dropped: a module the build imports lazily writes
    its bytecode on first import, under ``sys.pycache_prefix`` when one is set,
    and that file is a change the next request sees.
    """
    app_routes._memo_app_rows()
    list_memo.clear()
    walks: list[str] = []
    real = app_routes.list_apps

    def walk() -> list[dict[str, Any]]:
        walks.append(threading.current_thread().name)
        return real()

    monkeypatch.setattr(app_routes, "list_apps", walk)
    return walks


async def _assert_kept(walks: list[str], user: str = "guest") -> None:
    """The next request is answered from the kept rows: nothing is built."""
    built = len(walks)
    await _get(user)
    assert len(walks) == built, "the rows were not kept, so the change below proves nothing"


def _record(name: str) -> Path:
    return app_dir(name) / INSTALLED_META_FILENAME


def _set_version(name: str, version: str) -> None:
    """Edit *name*'s record by hand, as an editor or another process does."""
    record = json.loads(_record(name).read_text(encoding="utf-8"))
    record["version"] = version
    _record(name).write_text(json.dumps(record), encoding="utf-8")


@contextlib.contextmanager
def _check_held_at(monkeypatch: pytest.MonkeyPatch, path: Path) -> Iterator[threading.Event]:
    """Hold every check's stat of *path* until the block ends.

    Yields the event a check sets when it reaches *path*. A build's own stats are
    never held, so a reader that builds does not wait here.
    """
    reached, release = threading.Event(), threading.Event()
    target = os.path.realpath(path)
    real = list_memo._stat_sig

    def stat_sig(where: str) -> Any:
        if getattr(list_memo._local, "seen", None) is None and os.path.realpath(where) == target:
            reached.set()
            assert release.wait(default_timeout()), "the held check was never released"
        return real(where)

    monkeypatch.setattr(list_memo, "_stat_sig", stat_sig)
    try:
        yield reached
    finally:
        release.set()


async def _answered_at_once(user: str = "guest") -> web.Response:
    """A read's answer, which must come while a check behind an earlier one is held."""
    task = asyncio.ensure_future(app_routes.handle_list_apps(_request(user)))
    done, _pending = await asyncio.wait({task}, timeout=default_timeout())
    if task not in done:
        task.cancel()
    assert task in done, "the reader waited for the check of its kept rows"
    return task.result()


def _approve_startup(tmp_path: Path, name: str) -> Path:
    _install(
        tmp_path, name, ui={"entry": "page.mjs", "startup": "startup.mjs"}, iconPath="ui/x.svg"
    )
    ui = app_dir(name) / "ui"
    ui.mkdir()
    (ui / "startup.mjs").write_bytes(b"export default () => null\n")
    assert startup_modules.set_approval(name, True)["state"] == "admitted"
    return ui


@pytest.fixture(name="no_confinement")
def no_confinement_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.agent_confinement_evidence", lambda: None)


# --- a second request ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_second_get_opens_no_file_and_fetches_nothing(app_home, tmp_path, monkeypatch):
    _install(tmp_path, "alpha")
    _install(tmp_path, "beta")
    fetches: list[object] = []

    def refuse(request: object) -> None:
        fetches.append(request)
        raise OSError("offline")

    monkeypatch.setattr(official_catalog, "_open_catalog", refuse)
    walks = _count_builds(monkeypatch)

    with _opened_under(app_home) as first_opened:
        first = await _get()
    with _opened_under(app_home) as second_opened:
        second = await _get()

    assert str(_record("alpha").resolve()) in first_opened, "the first request read no record"
    assert len(walks) == 1, "the second request built the rows again"
    assert second_opened == []
    assert second == first
    assert fetches == []


@pytest.mark.asyncio
async def test_the_list_runs_on_its_own_pool_not_the_default_one(app_home, tmp_path, monkeypatch):
    # Large enough to be compressed, and asked for compressed: both of the
    # list's hops (the build and the gzip) must stay off the default executor.
    rows = [
        {"name": f"app-{n:02d}", "enabled": True, "description": "listed " * 40} for n in range(40)
    ]
    monkeypatch.setattr(app_routes, "list_apps", lambda: [dict(row) for row in rows])
    monkeypatch.setattr(app_routes, "list_app_processes", lambda: [])
    walks = _count_builds(monkeypatch)
    pool = ThreadPoolExecutor(max_workers=1)
    asyncio.get_running_loop().set_default_executor(pool)
    release, started = threading.Event(), threading.Event()
    pool.submit(lambda: (started.set(), release.wait()))
    assert started.wait(default_timeout())
    try:
        task = asyncio.ensure_future(_list(**{"Accept-Encoding": "gzip"}))
        done, _pending = await asyncio.wait({task}, timeout=default_timeout())
        if task not in done:
            task.cancel()
        assert task in done, "the list is still queued behind the default executor"
    finally:
        release.set()
    assert [name.rsplit("_", 1)[0] for name in walks] == ["mc-appslist"]
    response = task.result()
    assert response.headers["Content-Encoding"] == "gzip"
    assert len(gzip.decompress(response.body)) >= conditional_get.GZIP_MIN_BYTES


# --- the check behind the answer -------------------------------------------------


@pytest.mark.asyncio
async def test_a_reader_is_answered_from_the_kept_rows_while_their_check_is_held(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    walks = _count_builds(monkeypatch)
    first = (await app_routes.handle_list_apps(_request())).body

    with _check_held_at(monkeypatch, _record("alpha")) as reached:
        answer = await _answered_at_once()
        assert reached.wait(default_timeout()), "no check ran behind the answer"
    await _settled()

    assert answer.body == first
    assert len(walks) == 1


@pytest.mark.asyncio
async def test_a_change_the_held_check_finds_is_in_the_read_after_it(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    walks = _count_builds(monkeypatch)
    before = await _rows()
    _set_version("alpha", "9.9.9")

    with _check_held_at(monkeypatch, _record("alpha")) as reached:
        stale = json.loads((await _answered_at_once()).body)
        assert reached.wait(default_timeout()), "no check ran behind the answer"
        assert len(walks) == 1, "the change was built before its check was released"
    await _settled()
    after = await _rows()

    assert before["alpha"]["version"] == "1.0.0"
    assert [row["version"] for row in stale] == ["1.0.0"]
    assert after["alpha"]["version"] == "9.9.9"
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_the_check_behind_the_answer_runs_on_the_lists_own_pool(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    walks = _count_builds(monkeypatch)
    await _get()
    _set_version("alpha", "9.9.9")
    pool = ThreadPoolExecutor(max_workers=1)
    asyncio.get_running_loop().set_default_executor(pool)
    release, started = threading.Event(), threading.Event()
    pool.submit(lambda: (started.set(), release.wait()))
    assert started.wait(default_timeout())
    try:
        task = asyncio.ensure_future(_rows_once_checked())
        done, _pending = await asyncio.wait({task}, timeout=default_timeout())
        if task not in done:
            task.cancel()
        assert task in done, "the check behind the answer is queued behind the default executor"
    finally:
        release.set()

    assert task.result()["alpha"]["version"] == "9.9.9"
    assert [name.rsplit("_", 1)[0] for name in walks] == ["mc-appslist", "mc-appslist"]


def _revoke_startup(tmp_path: Path) -> Callable[[dict[str, dict[str, Any]]], bool]:
    startup_modules.set_approval("ghost", False)
    return lambda rows: rows["ghost"]["startup"]["state"] == "needs-approval"


def _mark_disabled(tmp_path: Path) -> Callable[[dict[str, dict[str, Any]]], bool]:
    protected_app_state.set_owner_disabled("alpha", True)
    return lambda rows: rows["alpha"]["enabled"] is False


def _drop_grants(tmp_path: Path) -> Callable[[dict[str, dict[str, Any]]], bool]:
    protected_app_state.grants_path("alpha").unlink()
    return lambda rows: True  # what the row says depends on the app: the build count shows it


#: The owner's records the desktop shell or the page decides from, each written
#: as another process writes it (no clear): name -> the write, which returns how
#: the next answer shows it.
_DECISIONS: dict[str, Callable[[Path], Callable[[dict[str, dict[str, Any]]], bool]]] = {
    "the owner's disable mark": _mark_disabled,
    "a startup approval revoked": _revoke_startup,
    "the grants record removed": _drop_grants,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", sorted(_DECISIONS))
async def test_the_owners_records_show_on_the_very_next_read(
    app_home, tmp_path, no_confinement, monkeypatch, decision: str
):
    """They decide what an app may do, so they are checked before every answer.

    The rest of the check is held: the reader is answered without it.
    """
    _install(tmp_path, "alpha")
    _approve_startup(tmp_path, "ghost")
    walks = _count_builds(monkeypatch)
    before = await _rows("owner")
    assert before["alpha"]["enabled"] is True
    assert before["ghost"]["startup"]["state"] == "admitted"
    monkeypatch.setattr(list_memo, "clear", lambda: None)  # that process clears its own
    shows = _DECISIONS[decision](tmp_path)

    with _check_held_at(monkeypatch, _record("alpha")):
        answer = await _answered_at_once("owner")
    await _settled()

    assert shows({row["name"]: row for row in json.loads(answer.body)})
    assert len(walks) == 2, "the very next read was answered from the kept rows"


def test_with_no_kept_rows_the_reader_builds_them_itself() -> None:
    builds: list[int] = []
    asked: list[object] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        return [{"build": len(builds)}], True

    with ThreadPoolExecutor(max_workers=1) as pool:

        def behind(check: Callable[[], None]) -> object:
            asked.append(check)
            return pool.submit(check)

        assert list_memo.rows("key", build, behind=behind) == [{"build": 1}]
        list_memo.clear()
        assert list_memo.rows("key", build, behind=behind) == [{"build": 2}]
        assert asked == [], "a read with no kept rows asked for a check"

        assert list_memo.rows("key", build, behind=behind) == [{"build": 2}]
        pending = list_memo.last_check()
        assert pending is not None
        pending.result(default_timeout())

    assert len(asked) == 1
    assert builds == [1, 1]


def test_at_most_one_check_runs_behind_the_answers(tmp_path, monkeypatch) -> None:
    watched = tmp_path / "watched.json"
    watched.write_text("1", encoding="utf-8")
    asked: list[object] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        return [{"read": watched.read_text(encoding="utf-8")}], True

    with ThreadPoolExecutor(max_workers=2) as pool:

        def behind(check: Callable[[], None]) -> object:
            asked.append(check)
            return pool.submit(check)

        list_memo.rows("key", build, behind=behind)
        with _check_held_at(monkeypatch, watched) as reached:
            list_memo.rows("key", build, behind=behind)
            assert reached.wait(default_timeout())
            list_memo.rows("key", build, behind=behind)
            list_memo.rows("key", build, behind=behind)
            assert len(asked) == 1, "a second check started while one was running"
        pending = list_memo.last_check()
        assert pending is not None
        pending.result(default_timeout())
        list_memo.rows("key", build, behind=behind)
        again = list_memo.last_check()
        assert again is not None and again is not pending
        again.result(default_timeout())

    assert len(asked) == 2


@pytest.mark.parametrize("when", ["during the check", "during its build"])
def test_a_clear_behind_the_answer_wins(tmp_path, monkeypatch, when: str) -> None:
    watched = tmp_path / "watched.json"
    watched.write_text("1", encoding="utf-8")
    builds: list[str] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(watched.read_text(encoding="utf-8"))
        if when == "during its build" and len(builds) == 2:
            list_memo.clear()  # a writer landed while the check's build was reading
        return [{"read": builds[-1]}], True

    with ThreadPoolExecutor(max_workers=1) as pool:
        assert list_memo.rows("key", build, behind=pool.submit) == [{"read": "1"}]
        watched.write_text("22", encoding="utf-8")
        with _check_held_at(monkeypatch, watched) as reached:
            assert list_memo.rows("key", build, behind=pool.submit) == [{"read": "1"}]
            assert reached.wait(default_timeout())
            if when == "during the check":
                list_memo.clear()
        pending = list_memo.last_check()
        assert pending is not None
        pending.result(default_timeout())

    assert list_memo._entry is None, "the check behind the answer kept rows a clear dropped"
    assert builds == (["1"] if when == "during the check" else ["1", "22"])
    assert list_memo.rows("key", build) == [{"read": "22"}]


def test_a_build_behind_the_answer_that_raises_drops_the_rows_and_warns(tmp_path, caplog) -> None:
    """The next reader builds the rows itself and meets the error, as a reader always did."""
    import logging

    watched = tmp_path / "watched.json"
    watched.write_text("1", encoding="utf-8")
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        read = watched.read_text(encoding="utf-8")
        if len(builds) > 1:
            raise OSError("the build broke")
        return [{"read": read}], True

    caplog.set_level(logging.WARNING, logger=list_memo.logger.name)
    with ThreadPoolExecutor(max_workers=1) as pool:
        list_memo.rows("key", build, behind=pool.submit)
        watched.write_text("22", encoding="utf-8")
        assert list_memo.rows("key", build, behind=pool.submit) == [{"read": "1"}]
        pending = list_memo.last_check()
        assert pending is not None
        pending.result(default_timeout())

    assert list_memo._entry is None, "rows a failed check could not rebuild are still served"
    warned = [record for record in caplog.records if record.levelname == "WARNING"]
    assert [record.getMessage() for record in warned] == [
        "app list check behind an answer failed; its rows are dropped"
    ]
    assert warned[0].exc_info is not None and str(warned[0].exc_info[1]) == "the build broke"
    with pytest.raises(OSError, match="the build broke"):
        list_memo.rows("key", build)
    assert len(builds) == 3


def test_a_slow_check_or_build_logs_one_warning_line(tmp_path, monkeypatch, caplog) -> None:
    """Shaped like the slow hook fire line: which it was, how long, over how many paths, why."""
    import logging

    watched = tmp_path / "watched.json"
    watched.write_text("1", encoding="utf-8")
    clock = iter(range(0, 1_000_000, 1500))  # each reading is 1.5 s after the one before
    monkeypatch.setattr(list_memo, "_now", lambda: next(clock) / 1000)

    def build() -> tuple[list[dict[str, Any]], bool]:
        return [{"read": watched.read_text(encoding="utf-8")}], True

    caplog.set_level(logging.WARNING, logger=list_memo.logger.name)
    with ThreadPoolExecutor(max_workers=1) as pool:
        list_memo.rows("key", build, behind=pool.submit)
        kept = list_memo._entry
        assert kept is not None
        watched.write_text("22", encoding="utf-8")
        list_memo.rows("key", build, behind=pool.submit)
        pending = list_memo.last_check()
        assert pending is not None
        pending.result(default_timeout())

    noted = kept.seen.size()
    changed = os.path.normpath(str(watched))
    assert [record.getMessage() for record in caplog.records] == [
        f"Slow app list build took 1500ms over {noted} paths: cleared",
        "Slow app list check before the answer took 1500ms over 0 paths: nothing changed",
        f"Slow app list check behind the answer took 1500ms over 1 paths: {changed}",
        f"Slow app list build took 1500ms over {noted} paths: {changed}",
    ]
    assert {record.levelname for record in caplog.records} == {"WARNING"}


# --- every change gives a new row ----------------------------------------------


@pytest.mark.asyncio
async def test_a_hand_edit_of_one_record_gives_a_new_row(app_home, tmp_path, monkeypatch):
    _install(tmp_path, "alpha")
    _install(tmp_path, "beta")
    walks = _count_builds(monkeypatch)
    before = await _rows()
    await _assert_kept(walks)
    _set_version("alpha", "9.9.9")

    after = await _rows_once_checked()

    assert len(walks) == 2
    assert before["alpha"]["version"] == "1.0.0"
    assert after["alpha"]["version"] == "9.9.9"
    assert after["beta"] == before["beta"]


@pytest.mark.asyncio
async def test_a_record_written_by_another_process_shows(app_home, tmp_path, monkeypatch):
    """The command line writes the record with no call into the gateway.

    A disable writes the owner's mark before the record, and the mark is checked
    before every answer: the very next read shows it.
    """
    _install(tmp_path, "alpha")
    walks = _count_builds(monkeypatch)
    assert (await _rows())["alpha"]["enabled"] is True
    await _assert_kept(walks)
    monkeypatch.setattr(list_memo, "clear", lambda: None)  # that process clears its own

    assert disable_app("alpha").ok

    assert (await _rows())["alpha"]["enabled"] is False
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_a_disable_through_the_route_shows_with_no_stat_change(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    assert (await _rows())["alpha"]["enabled"] is True
    # No stat ever differs again: only a writer's clear can bring a new row.
    monkeypatch.setattr(list_memo, "_stat_sig", lambda path: None)
    monkeypatch.setattr(list_memo, "_listing", lambda path, files_only: None)
    monkeypatch.setattr(list_memo, "_names", lambda path: None)
    kept = list_memo._entry
    assert kept is not None
    for path in kept.seen.stats:
        kept.seen.stats[path] = None
    for path, (files_only, _rows_then) in list(kept.seen.listings.items()):
        kept.seen.listings[path] = (files_only, None)
    for path in kept.seen.names:
        kept.seen.names[path] = None
    assert (await _rows())["alpha"]["enabled"] is True, "the frozen rows are not served"

    async def no_teardown(name: str, info: dict[str, Any], **_kw: Any) -> SimpleNamespace:
        return SimpleNamespace(
            warnings=[], failures=[], bot_stop_failures=[], bot_stop_errored=False
        )

    monkeypatch.setattr(app_routes, "teardown_app_runtime", no_teardown)
    monkeypatch.setattr(
        app_routes, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: None)
    )
    request = _request("owner", "POST", "/api/apps/alpha/disable", match_info={"name": "alpha"})
    response = await app_routes.handle_disable_app(request)
    assert response.status == 200, response.body

    assert (await _rows())["alpha"]["enabled"] is False


@pytest.mark.asyncio
async def test_the_owners_disable_mark_alone_shows(app_home, tmp_path, monkeypatch):
    """The mark is read with a stat only, so its folder is watched entry by entry.

    It is one of the owner's records, checked before every answer: the very next
    read shows it.
    """
    _install(tmp_path, "alpha")
    walks = _count_builds(monkeypatch)
    assert (await _rows())["alpha"]["enabled"] is True
    await _assert_kept(walks)
    monkeypatch.setattr(list_memo, "clear", lambda: None)

    protected_app_state.set_owner_disabled("alpha", True)

    assert (await _rows())["alpha"]["enabled"] is False
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_an_uninstall_drops_the_rows(app_home, tmp_path):
    _install(tmp_path, "alpha")
    _install(tmp_path, "beta")
    assert set(await _rows()) == {"alpha", "beta"}

    assert uninstall_app("beta").ok

    assert set(await _rows()) == {"alpha"}
    kept = list_memo._entry
    assert kept is not None and "beta" not in {row["name"] for row in json.loads(kept.text)}


@pytest.mark.asyncio
async def test_a_startup_approval_and_its_revoke_show(
    app_home, tmp_path, no_confinement, monkeypatch
):
    _approve_startup(tmp_path, "ghost")
    walks = _count_builds(monkeypatch)
    assert (await _rows("owner"))["ghost"]["startup"]["state"] == "admitted"
    await _assert_kept(walks, "owner")

    startup_modules.set_approval("ghost", False)
    assert (await _rows("owner"))["ghost"]["startup"]["state"] == "needs-approval"
    await _assert_kept(walks, "owner")

    startup_modules.set_approval("ghost", True)
    assert (await _rows("owner"))["ghost"]["startup"]["state"] == "admitted"
    assert len(walks) == 3


@pytest.mark.asyncio
async def test_a_changed_ui_byte_withdraws_admission(
    app_home, tmp_path, no_confinement, monkeypatch
):
    ui = _approve_startup(tmp_path, "ghost")
    walks = _count_builds(monkeypatch)
    assert (await _rows("owner"))["ghost"]["startup"]["state"] == "admitted"
    await _assert_kept(walks, "owner")

    (ui / "startup.mjs").write_bytes(b"export default () => 0000\n")

    # Until the check behind an answer sees the byte, the static route refuses it.
    assert (await _rows_once_checked("owner"))["ghost"]["startup"]["state"] == "needs-approval"
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_a_startup_approval_lists_no_folder_above_the_data_home(
    app_home, tmp_path, no_confinement
):
    """Hashing opens ``/`` and each folder down to ``ui/`` as path anchors.

    Only ``/`` is opened by an absolute path, and it is noted by its own stat; only
    a folder the build lists is watched entry by entry, so a new temp file or device
    elsewhere on the disk keeps the rows.
    """
    _approve_startup(tmp_path, "ghost")
    await _get("owner")
    kept = list_memo._entry
    assert kept is not None

    listed = set(kept.seen.listings)
    assert os.path.normpath(str(app_dir("ghost") / "ui")) in listed
    home = os.path.normpath(str(app_home))
    assert {path for path in listed if os.path.commonpath([path, home]) != home} == set()


@pytest.mark.asyncio
async def test_an_old_registry_install_is_built_on_every_request(app_home, tmp_path, monkeypatch):
    """Its trust repository comes from the catalog, whose answer ages on its own."""
    _install(tmp_path, "alpha")
    record = json.loads(_record("alpha").read_text(encoding="utf-8"))
    record["source"], record["sourceUrl"] = "registry:alpha", ""
    _record("alpha").write_text(json.dumps(record), encoding="utf-8")
    lookups: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.apps.registry_pipeline.catalog.get_registry_app",
        lambda name: lookups.append(name),
    )

    await _get()
    await _get()

    assert lookups == ["alpha", "alpha"]
    assert list_memo._entry is None


# --- what is watched -------------------------------------------------------------


def _replace(path: Path, text: str) -> None:
    """Write *path* by rename, as another process's atomic write does."""
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_name(path.name + ".writing")
    spare.write_text(text, encoding="utf-8")
    os.replace(spare, path)


def _registry(monkeypatch: pytest.MonkeyPatch) -> Path:
    """One configured registry; the path of its index cache."""
    from kiro_crew.apps import update_status
    from kiro_crew.apps.registry_pipeline import caches

    reg = SimpleNamespace(name="extra", repo="https://example.invalid/extra.git", branch="")
    monkeypatch.setattr(update_status, "_effective_registries", lambda: [reg])
    return caches._external_registry_cache_path(caches._external_registry_cache_identity(reg))


def _agent_app(tmp_path: Path) -> None:
    """An app whose command names its own agent, so the list lists its ``agents/``."""
    src = _make_app_source(tmp_path, name="helper", agents=["agents/analyst.json"])
    (src / "agents").mkdir()
    (src / "agents" / "analyst.json").write_text('{"name": "analyst"}', encoding="utf-8")
    assert install_app(src).ok
    manifest_path = app_dir("helper") / "app.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["contributes"] = {"commands": [{"id": "ask", "title": "Ask", "agent": "analyst"}]}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def _linked_alpha(tmp_path: Path) -> None:
    real = app_dir("alpha")
    first, second = tmp_path / "alpha-first", tmp_path / "alpha-second"
    real.rename(first)
    shutil.copytree(first, second)
    real.symlink_to(first, target_is_directory=True)


def _point_alpha_elsewhere(tmp_path: Path) -> None:
    spare = app_dir("alpha").with_name("alpha.linking")
    spare.symlink_to(tmp_path / "alpha-second", target_is_directory=True)
    os.replace(spare, app_dir("alpha"))


def _hold_grants(ctx: dict[str, Any]) -> None:
    path = protected_app_state.grants_path("alpha")
    ctx["grants"] = path.read_text(encoding="utf-8")
    path.unlink()


def _no_approval_yet(tmp_path: Path) -> None:
    _approve_startup(tmp_path, "ghost")
    startup_modules.set_approval("ghost", False)


#: Each row of the spec's staleness table that a gateway writer's clear does not
#: already cover: the change is made with ``clear`` switched off, as another
#: process makes it. name -> (setup before the first request, the change).
_CHANGES: dict[str, tuple[Callable[..., None], Callable[..., None]]] = {
    "a new app folder": (lambda t, m, c: None, lambda t, m, c: _install(t, "beta")),
    "a removed app": (
        lambda t, m, c: _install(t, "beta"),
        lambda t, m, c: uninstall_app("beta"),
    ),
    "installed.json replaced by rename": (
        lambda t, m, c: None,
        lambda t, m, c: _replace(_record("alpha"), _record("alpha").read_text() + " "),
    ),
    "app.json changed in place": (
        lambda t, m, c: None,
        lambda t, m, c: (app_dir("alpha") / "app.json").write_text("{}", encoding="utf-8"),
    ),
    "a grants record that appears": (
        lambda t, m, c: _hold_grants(c),
        lambda t, m, c: _replace(protected_app_state.grants_path("alpha"), c["grants"]),
    ),
    "a startup approval that appears": (
        lambda t, m, c: _no_approval_yet(t),
        lambda t, m, c: startup_modules.set_approval("ghost", True),
    ),
    "a dev-mode file that appears": (
        lambda t, m, c: None,
        lambda t, m, c: _replace(app_dir("alpha").parent / ".dev-grants.json", "{}"),
    ),
    "the catalog cache replaced": (
        lambda t, m, c: _replace(official_catalog._cache_path(), "{}"),
        lambda t, m, c: _replace(official_catalog._cache_path(), '{"entries": []}'),
    ),
    "a registry cache replaced": (
        lambda t, m, c: _replace(_registry(m), "[]"),
        lambda t, m, c: _replace(_registry(m), '[{"name": "alpha", "version": "2.0.0"}]'),
    ),
    "an agent spec added": (
        lambda t, m, c: _agent_app(t),
        lambda t, m, c: _replace(app_dir("helper") / "agents" / "another.json", "{}"),
    ),
    "the config changed": (
        lambda t, m, c: None,
        lambda t, m, c: _replace(
            config_dir() / "config.json",
            json.dumps({"agent": {"apps_allow_third_party": True}}, indent=4),
        ),
    ),
    "a linked app folder pointed elsewhere": (
        lambda t, m, c: _linked_alpha(t),
        lambda t, m, c: _point_alpha_elsewhere(t),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", sorted(_CHANGES))
async def test_a_change_made_outside_the_gateway_gives_a_new_build(
    app_home, tmp_path, monkeypatch, no_confinement, change: str
):
    if change == "a linked app folder pointed elsewhere" and not hasattr(os, "symlink"):
        pytest.skip("no symbolic links here")
    setup, make = _CHANGES[change]
    ctx: dict[str, Any] = {}
    _install(tmp_path, "alpha")
    setup(tmp_path, monkeypatch, ctx)
    walks = _count_builds(monkeypatch)
    await _get("owner")
    await _assert_kept(walks, "owner")
    monkeypatch.setattr(list_memo, "clear", lambda: None)

    make(tmp_path, monkeypatch, ctx)
    await _get("owner")

    assert len(walks) == 2, f"{change}: the kept rows were served"


# A list built while a cache file was missing never opened it, and its folder is
# one nothing else in the build opens: only the cache writer's clear can show it.


@pytest.mark.asyncio
async def test_a_catalog_cache_written_where_none_was_gives_a_new_build(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    official_catalog._cache_path().parent.mkdir(parents=True, exist_ok=True)
    assert not official_catalog._cache_path().exists()
    walks = _count_builds(monkeypatch)
    await _get()
    await _assert_kept(walks)

    official_catalog._write_cache({"apps": [{"name": "alpha", "version": "2.0.0"}]})
    await _get()

    assert len(walks) == 2, "the kept rows were served past the catalog cache's first write"


@pytest.mark.asyncio
async def test_a_catalog_cache_written_after_forget_cache_gives_a_new_build(
    app_home, tmp_path, monkeypatch
):
    _install(tmp_path, "alpha")
    official_catalog._write_cache({"apps": []})
    walks = _count_builds(monkeypatch)
    await _get()
    official_catalog.forget_cache()
    await _get()
    assert len(walks) == 2, "the removed cache file was not seen"
    await _assert_kept(walks)

    official_catalog._write_cache({"apps": [{"name": "alpha", "version": "2.0.0"}]})
    await _get()

    assert len(walks) == 3, "the kept rows were served past the write after the refresh"


@pytest.mark.asyncio
async def test_a_registry_cache_written_where_none_was_gives_a_new_build(
    app_home, tmp_path, monkeypatch
):
    from kiro_crew.apps import update_status
    from kiro_crew.apps.registry_pipeline import caches

    _install(tmp_path, "alpha")
    path = _registry(monkeypatch)
    path.parent.mkdir(parents=True, exist_ok=True)
    assert not path.exists()
    walks = _count_builds(monkeypatch)
    await _get()
    await _assert_kept(walks)

    identity = caches._external_registry_cache_identity(update_status._effective_registries()[0])
    caches._write_external_registry_cache(identity, [{"name": "alpha", "version": "2.0.0"}])
    await _get()

    assert path.is_file()
    assert len(walks) == 2, "the kept rows were served past the registry cache's first write"


@pytest.mark.asyncio
async def test_a_changed_byte_in_the_protected_copy_withdraws_admission(
    app_home, tmp_path, no_confinement, monkeypatch
):
    from kiro_crew.apps import protected_app_ui

    monkeypatch.setattr(protected_app_ui, "enabled", lambda: True)
    src = _make_app_source(
        tmp_path, name="ghost", ui={"entry": "page.mjs", "startup": "startup.mjs"}
    )
    (src / "ui").mkdir()
    (src / "ui" / "startup.mjs").write_bytes(b"export default () => null\n")
    _install_source = install_app(src)
    assert _install_source.ok, _install_source.error
    assert enable_app("ghost").ok
    assert startup_modules.set_approval("ghost", True)["state"] == "admitted"
    copy = protected_app_ui.copy_root("ghost")
    assert (copy / "startup.mjs").is_file()
    walks = _count_builds(monkeypatch)
    assert (await _rows("owner"))["ghost"]["startup"]["state"] == "admitted"
    await _assert_kept(walks, "owner")

    (copy / "startup.mjs").write_bytes(b"export default () => 0000\n")

    # The copy holds ui/ bytes, not a decision: seen by the check behind an answer.
    assert (await _rows_once_checked("owner"))["ghost"]["startup"]["state"] == "needs-approval"
    assert len(walks) == 2


@pytest.mark.asyncio
async def test_a_rename_over_a_file_the_list_never_read_keeps_the_rows(
    app_home, tmp_path, monkeypatch
):
    """The data home's own writers (the instance registry, a pid file, tips state)
    rename over their files beside ``apps/``; none of them is a file the list read."""
    _install(tmp_path, "alpha")
    beside = app_home / "writer-state.json"
    _replace(beside, "{}")
    walks = _count_builds(monkeypatch)
    await _get()

    _replace(beside, '{"written": "again"}')
    await _get()

    assert len(walks) == 1, "a write the list never read dropped the rows"


@pytest.mark.skipif(
    os.open not in os.supports_dir_fd or not hasattr(os, "O_DIRECTORY"),
    reason="no open relative to a folder descriptor here",
)
def test_a_new_entry_below_a_folder_only_opened_keeps_the_rows(tmp_path) -> None:
    """Opened as a path anchor, as the pinned walk opens ``/``: never listed."""
    anchor = tmp_path / "anchor"
    (anchor / "sub").mkdir(parents=True)
    (anchor / "sub" / "file").write_text("1", encoding="utf-8")
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        top = os.open(anchor, os.O_RDONLY | os.O_DIRECTORY)
        try:
            sub = os.open("sub", os.O_RDONLY | os.O_DIRECTORY, dir_fd=top)
            try:
                with os.fdopen(os.open("file", os.O_RDONLY, dir_fd=sub), "rb") as fh:
                    data = fh.read()
            finally:
                os.close(sub)
        finally:
            os.close(top)
        return [{"data": data.decode()}], True

    list_memo.rows("key", build)
    (anchor / "sub" / "new-temp-file").write_text("", encoding="utf-8")
    list_memo.rows("key", build)

    assert builds == [1], "an entry under a folder the build only opened dropped the rows"


def test_a_file_a_reader_only_checked_for_appears(tmp_path) -> None:
    """Why the folder of an opened path is noted: a stat raises no audit event."""
    (tmp_path / "present.json").write_text("1", encoding="utf-8")
    absent = tmp_path / "absent.json"
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        found = [(tmp_path / "present.json").read_text(encoding="utf-8"), absent.exists()]
        return [{"found": found}], True

    list_memo.rows("key", build)
    list_memo.rows("key", build)
    assert builds == [1]
    absent.write_text("1", encoding="utf-8")

    assert list_memo.rows("key", build) == [{"found": ["1", True]}]
    assert builds == [1, 1]


def test_a_folder_listed_through_its_descriptor_is_watched_entry_by_entry(tmp_path) -> None:
    if os.scandir not in os.supports_fd or not hasattr(os, "O_DIRECTORY"):
        pytest.skip("no listing through a folder descriptor here")
    (tmp_path / "a").write_text("1", encoding="utf-8")
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with os.scandir(fd) as entries:
                names = sorted(entry.name for entry in entries)
        finally:
            os.close(fd)
        return [{"names": names}], True

    list_memo.rows("key", build)
    (tmp_path / "a").write_text("22", encoding="utf-8")  # the folder's own stat holds

    assert list_memo.rows("key", build) == [{"names": ["a"]}]
    assert builds == [1, 1]


# --- the answer ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_answer_is_a_fresh_builds_bytes_for_each_caller(
    app_home, tmp_path, no_confinement
):
    _install(tmp_path, "alpha")
    _approve_startup(tmp_path, "ghost")
    fresh_owner, fresh_guest = _fresh_answer(owner=True), _fresh_answer(owner=False)
    assert fresh_owner != fresh_guest, "the two callers' answers do not differ here"

    built = await _get("owner")
    # One kept copy now answers both callers, in either order.
    answers = [await _get("guest"), await _get("owner"), await _get("guest")]

    assert built == fresh_owner
    assert answers == [fresh_guest, fresh_owner, fresh_guest]
    assert json.loads(fresh_guest)[1]["startup"] == {
        "entry": "startup.mjs",
        "state": "denied",
        "reason": "only the owner's dashboard runs it",
    }


# --- the answer's validator (dashboard.conditional_get) ---------------------------


async def _list(user: str = "guest", **headers: str) -> web.Response:
    response = await app_routes.handle_list_apps(_request(user, headers=headers))
    await _settled()
    return response


@pytest.mark.asyncio
async def test_a_read_that_sends_the_answers_validator_gets_not_modified_and_no_body(
    app_home, tmp_path
):
    _install(tmp_path, "alpha")
    first = await _list()
    tag = first.headers["ETag"]

    again = await _list(**{"If-None-Match": tag})

    assert again.status == 304
    assert not again.body
    assert again.headers["ETag"] == tag


@pytest.mark.asyncio
async def test_a_changed_list_answers_whole_with_a_new_validator(app_home, tmp_path, monkeypatch):
    _install(tmp_path, "alpha")
    _install(tmp_path, "beta")
    tag = (await _list()).headers["ETag"]
    assert disable_app("beta").ok

    changed = await _list(**{"If-None-Match": tag})

    assert changed.status == 200
    assert changed.headers["ETag"] != tag
    rows = {row["name"]: row["enabled"] for row in json.loads(changed.body)}
    assert rows == {"alpha": True, "beta": False}

    # A backend's live status is not in the kept rows, and still moves the validator.
    proc = {"app_name": "alpha", "running": True, "port": 0, "healthy": True, "pid": 1}
    monkeypatch.setattr(app_routes, "list_app_processes", lambda: [proc])
    running = await _list()
    monkeypatch.setattr(app_routes, "list_app_processes", lambda: [{**proc, "running": False}])

    exited = await _list(**{"If-None-Match": running.headers["ETag"]})

    assert exited.status == 200
    assert exited.headers["ETag"] != running.headers["ETag"]
    status = {row["name"]: row.get("backend_status") for row in json.loads(exited.body)}
    assert status["alpha"]["running"] is False


@pytest.mark.asyncio
async def test_a_read_with_no_validator_gets_the_whole_answer_carrying_one(app_home, tmp_path):
    _install(tmp_path, "alpha")

    response = await _list()

    assert response.status == 200
    assert response.body == _fresh_answer(owner=False)
    assert response.headers["ETag"].startswith('W/"')


@pytest.mark.asyncio
async def test_the_answer_is_compressed_when_asked_and_plain_when_not(app_home, monkeypatch):
    rows = [
        {"name": f"app-{n:02d}", "enabled": True, "description": "listed " * 40} for n in range(40)
    ]
    monkeypatch.setattr(app_routes, "list_apps", lambda: [dict(row) for row in rows])
    monkeypatch.setattr(app_routes, "list_app_processes", lambda: [])

    plain = await _list()
    packed = await _list(**{"Accept-Encoding": "gzip"})

    assert len(plain.body) >= conditional_get.GZIP_MIN_BYTES, "too small to be compressed"
    assert "Content-Encoding" not in plain.headers
    assert packed.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(packed.body) == plain.body
    assert packed.headers["ETag"] == plain.headers["ETag"], "one tag over the uncompressed body"
    assert "Accept-Encoding" in packed.headers["Vary"]


@pytest.mark.asyncio
async def test_two_callers_who_see_different_lists_never_share_a_validator(
    app_home, tmp_path, no_confinement
):
    _approve_startup(tmp_path, "ghost")
    owner = await _list("owner")
    guest = await _list("guest")
    assert owner.body != guest.body, "the two callers' answers do not differ here"
    assert owner.headers["ETag"] != guest.headers["ETag"]

    # Each one's validator gets the other the other's own whole answer.
    crossed = await _list("guest", **{"If-None-Match": owner.headers["ETag"]})
    assert (crossed.status, crossed.body) == (200, guest.body)
    back = await _list("owner", **{"If-None-Match": guest.headers["ETag"]})
    assert (back.status, back.body) == (200, owner.body)

    # A caller the route cuts to nothing (the SSM listener, not an invite guest).
    cut_request = _request("owner", headers={"If-None-Match": owner.headers["ETag"]})
    cut_request[SSM_REQUEST_KEY] = True
    cut = await app_routes.handle_list_apps(cut_request)
    assert (cut.status, json.loads(cut.body)) == (200, [])
    assert cut.headers["ETag"] != owner.headers["ETag"]


@pytest.mark.asyncio
async def test_the_list_may_be_kept_and_revalidated_and_other_api_routes_stay_no_store(
    app_home, tmp_path
):
    from kiro_crew.dashboard.server import _apply_security_headers

    _install(tmp_path, "alpha")
    app = web.Application()
    app["state"] = SimpleNamespace(instances_manager=None)
    listed = await _list()
    other = web.json_response({"ok": True})

    _apply_security_headers(listed, app, "/api/apps")
    _apply_security_headers(other, app, "/api/status")

    assert listed.headers["Cache-Control"] == "private, no-cache"
    assert other.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"


@pytest.mark.asyncio
async def test_a_callers_copy_is_its_own(app_home, tmp_path):
    _install(tmp_path, "alpha")
    first = await _get()
    kept = list_memo._entry
    assert kept is not None

    def not_built() -> tuple[list[dict[str, Any]], bool]:
        raise AssertionError("the kept rows were not served")

    mine = list_memo.rows(kept.key, not_built)
    mine[0]["name"] = "changed by a caller"

    assert await _get() == first


@pytest.mark.asyncio
async def test_an_install_still_fetches_the_catalog(app_home, tmp_path, monkeypatch):
    _install(tmp_path, "alpha")
    await _get()
    await _get()
    fetched: list[str] = []
    monkeypatch.setattr(official_catalog, "fetch_document", lambda url: fetched.append(url))

    with pytest.raises(official_catalog.CatalogUnavailable):
        official_catalog.inventory_for_install("alpha")

    assert len(fetched) == 1


# --- the memo itself -------------------------------------------------------------


def test_two_callers_at_once_build_once() -> None:
    second_asked, builds = threading.Event(), []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        assert second_asked.wait(default_timeout())
        return [{"name": "alpha"}], True

    def second() -> list[dict[str, Any]]:
        second_asked.set()
        return list_memo.rows("key", build)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(list_memo.rows, "key", build)
        other = pool.submit(second)
        answers = [first.result(default_timeout()), other.result(default_timeout())]

    assert answers == [[{"name": "alpha"}], [{"name": "alpha"}]]
    assert builds == [1]


def test_a_clear_during_a_build_is_not_overwritten() -> None:
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(len(builds))
        if len(builds) == 1:
            list_memo.clear()  # a writer landed while this build was reading
        return [{"build": builds[-1]}], True

    assert list_memo.rows("key", build) == [{"build": 0}]
    assert list_memo._entry is None
    assert list_memo.rows("key", build) == [{"build": 1}]
    assert list_memo.rows("key", build) == [{"build": 1}]
    assert builds == [0, 1]


def test_a_build_that_says_not_to_keep_is_not_kept() -> None:
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        return [], False

    list_memo.rows("key", build)
    list_memo.rows("key", build)

    assert builds == [1, 1]


def test_another_key_never_shares_rows() -> None:
    assert list_memo.rows("one", lambda: ([{"key": "one"}], True)) == [{"key": "one"}]
    assert list_memo.rows("two", lambda: ([{"key": "two"}], True)) == [{"key": "two"}]


@pytest.mark.parametrize(
    "change",
    ["edit", "create", "remove", "sibling"],
)
def test_whatever_a_build_opened_is_watched(tmp_path, change: str) -> None:
    """A reader the listing gains later is watched with no change to the memo."""
    present, absent = tmp_path / "present.json", tmp_path / "absent.json"
    present.write_text("1", encoding="utf-8")
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        found = [present.read_text(encoding="utf-8")]
        with contextlib.suppress(FileNotFoundError):
            found.append(absent.read_text(encoding="utf-8"))
        return [{"found": found}], True

    list_memo.rows("key", build)
    list_memo.rows("key", build)
    assert builds == [1], "an unchanged folder was read again"

    if change == "edit":
        present.write_text("22", encoding="utf-8")
    elif change == "create":
        absent.write_text("1", encoding="utf-8")
    elif change == "remove":
        present.unlink()
        present.write_text("1", encoding="utf-8")
    else:
        (tmp_path / "new-sibling").write_text("", encoding="utf-8")
    list_memo.rows("key", build)

    assert builds == [1, 1]


def test_a_folder_a_build_listed_is_watched_entry_by_entry(tmp_path) -> None:
    (tmp_path / "a").write_text("1", encoding="utf-8")
    builds: list[int] = []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        return [{"names": sorted(os.listdir(tmp_path))}], True

    list_memo.rows("key", build)
    (tmp_path / "a").write_text("22", encoding="utf-8")  # the folder's own stat holds

    assert list_memo.rows("key", build) == [{"names": ["a"]}]
    assert builds == [1, 1]


def test_a_noted_value_is_asked_again(tmp_path) -> None:
    value, builds = ["one"], []

    def build() -> tuple[list[dict[str, Any]], bool]:
        builds.append(1)
        list_memo.depends_on(lambda: value[0])
        return [], True

    list_memo.rows("key", build)
    list_memo.rows("key", build)
    value[0] = "two"
    list_memo.rows("key", build)

    assert builds == [1, 1]


def test_the_rows_are_kept_in_this_process_only(app_home, tmp_path) -> None:
    """Nothing is written: the kept rows cannot be reached from a file."""
    _install(tmp_path, "alpha")
    before = sorted(str(path) for path in app_home.rglob("*"))

    list_memo.rows("key", lambda: ([{"name": "alpha"}], True))

    assert sorted(str(path) for path in app_home.rglob("*")) == before
