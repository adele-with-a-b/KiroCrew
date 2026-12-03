"""The reader of an app's store of waiting asks: the change sign, and every way it is "no store".

A real SQLite file under ``tmp_path`` (``waiting_asks_helpers``); the reader's one
check runs on the test's own thread, so there is no timer and nothing to wait for.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from waiting_asks_helpers import CHATS_VIEW, WAITING_VIEW, Store

from kiro_crew.dashboard import waiting_asks_store
from kiro_crew.dashboard.waiting_asks_store import EMPTY, Runner, current

KEY = "dashboard:chat-1"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    made = Store(tmp_path)
    yield made
    made.close()


def _one_question(store: Store) -> None:
    store.chat(KEY, 100.0)
    store.ask(KEY, "Q1a", 90.0, line="[Q1a] Ship?", crew_mid="m-1")
    assert store.read()
    assert [row.label for row in current().chats[KEY].waiting] == ["Q1a"]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == waiting_asks_store.__name__ and record.levelno >= logging.WARNING
    ]


def test_the_two_views_are_read_into_one_record_per_chat(store: Store):
    store.chat(KEY, 100.0, quiet_at=50.0)
    store.chat("dashboard:idle", 10.0)
    store.ask(KEY, "Q2a", 95.0, crew_mid="m-2")
    store.ask(KEY, "Q1a", 90.0, line="[Q1a] Ship?", crew_mid="m-1", asks_owner=1)
    store.ask(KEY, "Q0a", 80.0, status="answered")
    store.ask(KEY, "not a label", 85.0)
    store.ask("dashboard:unknown", "Q9a", 85.0)  # no chat row: the store does not know it
    assert store.read()
    snapshot = current()
    assert (snapshot.app, snapshot.quiet_route) == ("asks-fixture", "quiet")
    assert set(snapshot.chats) == {KEY, "dashboard:idle"}
    chat = snapshot.chats[KEY]
    assert (chat.through_at, chat.quiet_at) == (100.0, 50.0)
    assert [(row.label, row.asked_at, row.crew_mid) for row in chat.waiting] == [
        ("Q1a", 90.0, "m-1"),
        ("Q2a", 95.0, "m-2"),
    ]
    assert [row.to_dispatcher for row in chat.waiting] == [True, False]
    assert chat.waiting_labels == {"Q1a", "Q2a"}
    assert chat.closed_labels == {"Q0a"}
    assert snapshot.chats["dashboard:idle"].waiting == ()


def test_a_label_asked_again_in_a_later_stretch_is_not_closed(store: Store):
    store.chat(KEY, 100.0)
    store.ask(KEY, "Q1a", 10.0, status="answered", epoch=1)
    store.ask(KEY, "Q1a", 90.0, epoch=2)
    assert store.read()
    chat = current().chats[KEY]
    assert chat.waiting_labels == {"Q1a"} and chat.closed_labels == frozenset()


def test_an_unchanged_data_version_reads_nothing(store: Store):
    _one_question(store)
    before = current()
    queries: list[str] = []
    real = store.reader._query

    def counting(sql: str) -> list[Any]:
        queries.append(sql)
        return real(sql)

    store.reader._query = counting  # type: ignore[method-assign]
    assert store.read() is False
    assert queries == ["PRAGMA data_version"]
    assert current() is before
    # A commit by another connection moves the sign, and both views are read again.
    store.ask(KEY, "Q1b", 91.0)
    assert store.read()
    assert len(queries) == 4
    assert len(current().chats[KEY].waiting) == 2


def test_no_read_is_left_open(store: Store):
    _one_question(store)
    assert store.reader._conn.in_transaction is False
    # A reader holding a read open would keep the writer from taking the file over.
    writer = sqlite3.connect(store.path, timeout=0)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("DELETE FROM questions")
        writer.commit()
    finally:
        writer.close()
    assert store.read()
    assert current().chats[KEY].waiting == ()


def test_a_rebuilt_file_is_opened_again(store: Store):
    _one_question(store)
    # The store is rebuilt beside the old file and renamed over it: a new inode,
    # while the reader's kept connection still holds the old one.
    old = store.path
    store.path = old.with_name("rebuilt.db")
    store.create()
    store.chat(KEY, 200.0)
    store.ask(KEY, "Q5a", 190.0)
    os.replace(store.path, old)
    store.path = old
    assert store.read()
    assert [row.label for row in current().chats[KEY].waiting] == ["Q5a"]


def test_a_missing_file_is_no_store_and_says_so_once(
    store: Store, caplog: pytest.LogCaptureFixture
):
    _one_question(store)
    os.remove(store.path)
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read()  # the snapshot emptied
        assert store.read() is False
        assert store.read() is False
    assert current() is EMPTY
    assert _warnings(caplog) == ["waiting asks: store file missing, newest-reply rule in force"]
    # The file comes back: it is read again.
    store.create()
    store.chat(KEY, 100.0)
    assert store.read()
    assert KEY in current().chats


def test_a_busy_store_keeps_the_last_copy_for_one_check_then_is_no_store(
    store: Store, caplog: pytest.LogCaptureFixture
):
    _one_question(store)
    good = current()
    store.ask(KEY, "Q1b", 91.0)  # the sign moves, so the next check reads the views
    real = store.reader._conn

    class Locked:
        in_transaction = False

        def execute(self, sql: str) -> Any:
            if sql.startswith("SELECT"):
                raise sqlite3.OperationalError("database is locked")
            return real.execute(sql)

        def close(self) -> None:
            real.close()

    store.reader._conn = Locked()
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read() is False
        assert current() is good
        assert store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == ["waiting asks: store still busy, newest-reply rule in force"]
    # Free again: the next check opens it afresh and reads both questions.
    assert store.read()
    assert len(current().chats[KEY].waiting) == 2


@pytest.mark.parametrize(
    "break_it",
    [
        f"DROP VIEW {WAITING_VIEW}",
        f"DROP VIEW {CHATS_VIEW}",
        f"DROP VIEW {CHATS_VIEW}; CREATE VIEW {CHATS_VIEW} AS SELECT key, through_at FROM chats",
    ],
)
def test_a_missing_view_or_column_is_no_store(
    store: Store, caplog: pytest.LogCaptureFixture, break_it: str
):
    _one_question(store)
    store.run_script(break_it)
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == [
        "waiting asks: store schema not readable (a view or column is missing), "
        "newest-reply rule in force"
    ]


def test_a_higher_declared_schema_is_no_store(store: Store, caplog: pytest.LogCaptureFixture):
    _one_question(store)
    store.declared = [store.declaration(schema=2)]
    store.reader.forget_declaration()
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read()
    assert current() is EMPTY
    assert "declared schema" in _warnings(caplog)[0]


def test_two_declaring_apps_read_none(store: Store, caplog: pytest.LogCaptureFixture):
    _one_question(store)
    store.declared = [store.declaration(), store.declaration(app="second-app")]
    store.reader.forget_declaration()
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == [
        "waiting asks: 2 apps declare a store, none is read, newest-reply rule in force"
    ]


def test_no_declaring_app_is_silent(store: Store, caplog: pytest.LogCaptureFixture):
    _one_question(store)
    store.declared = []
    store.reader.forget_declaration()
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read()
        assert store.read() is False
    assert current() is EMPTY
    assert caplog.records == []


def test_the_declaring_apps_are_read_again_only_after_a_minute(store: Store):
    _one_question(store)
    store.declared = []
    assert store.read() is False  # still the list read a moment ago
    store.now += waiting_asks_store.DECLARATION_TTL_SECS
    assert store.read()
    assert current() is EMPTY


def test_a_path_inside_the_data_home_is_refused(store: Store, caplog: pytest.LogCaptureFixture):
    inside = store.data_home / "store.db"
    store.path, outside = inside, store.path
    store.create()
    store.chat(KEY, 100.0)
    store.declared = [store.declaration()]
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == ["waiting asks: path refused, newest-reply rule in force"]
    # A link from outside the data home to a file inside it is refused the same way.
    os.remove(outside)
    os.symlink(inside, outside)
    store.path = outside
    store.declared = [store.declaration()]
    store.reader.forget_declaration()
    store.read()
    assert current() is EMPTY


def test_only_a_regular_file_is_opened(store: Store, caplog: pytest.LogCaptureFixture):
    os.remove(store.path)
    os.mkdir(store.path)
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == ["waiting asks: path refused, newest-reply rule in force"]


def test_a_store_past_the_row_bound_is_no_store(
    store: Store, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(waiting_asks_store, "MAX_ROWS", 2)
    store.chat(KEY, 100.0)
    for index in range(3):
        store.ask(KEY, f"Q{index}a", 90.0 + index)
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        store.read()
    assert current() is EMPTY
    assert _warnings(caplog) == ["waiting asks: store too large, newest-reply rule in force"]
    assert store.reader._conn is None


def test_the_log_names_no_key_and_no_line(store: Store, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.DEBUG, logger=waiting_asks_store.__name__):
        _one_question(store)
        os.remove(store.path)
        store.read()
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert text
    for private in (KEY, "Q1a", "Ship?", str(store.path), "asks-app"):
        assert private not in text


def test_a_changed_snapshot_pushes_the_slot_list(store: Store):
    pushed: list[str] = []

    async def drive() -> None:
        loop = asyncio.get_running_loop()
        runner = Runner(loop, lambda: pushed.append("push"), store.reader)
        try:
            store.chat(KEY, 100.0)
            store.ask(KEY, "Q1a", 90.0)
            # The owner thread hands the push to the loop before its own result,
            # so the push has run by the time this await returns.
            await loop.run_in_executor(runner._pool, runner._check)
            assert pushed == ["push"]
            # Nothing moved: no read, no push.
            await loop.run_in_executor(runner._pool, runner._check)
            assert pushed == ["push"]
        finally:
            await runner.stop()

    asyncio.run(drive())
    assert store.reader._conn is None
    assert current() is EMPTY


def _real_closes(store: Store) -> list[str]:
    """The thread of every close of an open connection of the reader."""
    threads: list[str] = []
    real_close = store.reader.close

    def close() -> None:
        if store.reader._conn is not None:
            threads.append(threading.current_thread().name)
        real_close()

    store.reader.close = close  # type: ignore[method-assign]
    return threads


async def _opened_on_the_owner(store: Store) -> Runner:
    loop = asyncio.get_running_loop()
    runner = Runner(loop, lambda: None, store.reader)
    store.chat(KEY, 100.0)
    store.ask(KEY, "Q1a", 90.0)
    await loop.run_in_executor(runner._pool, runner._check)
    assert current().chats
    return runner


def test_a_second_cleanup_queues_nothing_and_the_close_runs_once(store: Store):
    """The app's cleanup runs twice: a test server over an app that was already started."""
    closes = _real_closes(store)

    async def drive() -> None:
        app = {waiting_asks_store._APP_KEY: await _opened_on_the_owner(store)}
        await waiting_asks_store.cleanup(app)
        # The pool is shut down now; the second cleanup must give it nothing.
        await waiting_asks_store.cleanup(app)

    asyncio.run(drive())
    assert len(closes) == 1 and closes[0].startswith("waiting-asks")
    assert store.reader._conn is None
    assert current() is EMPTY


def test_a_cleanup_after_the_pool_is_gone_does_not_raise(store: Store):
    """The interpreter's exit shuts every pool down, before the app's cleanup or after."""
    _one_question(store)

    async def drive() -> None:
        runner = Runner(asyncio.get_running_loop(), lambda: None, store.reader)
        runner._pool.shutdown(wait=True)
        await waiting_asks_store.cleanup({waiting_asks_store._APP_KEY: runner})
        assert current() is EMPTY
        runner.poke()  # a press after the stop queues nothing either

    asyncio.run(drive())


def test_a_cancelled_cleanup_still_closes_on_the_owner_thread(store: Store):
    closes = _real_closes(store)
    check_running = threading.Event()

    async def drive() -> None:
        loop = asyncio.get_running_loop()
        runner = await _opened_on_the_owner(store)
        # A check still under way holds the owner thread, so the close queues behind it.
        runner._pool.submit(check_running.wait)
        stopping = asyncio.ensure_future(runner.stop())
        try:
            # One turn of the loop: the stop runs up to its wait on the close.
            turned = loop.create_future()
            loop.call_soon(turned.set_result, None)
            await turned
            stopping.cancel()
            # Once the cancelled stop has ended, all it cancels is cancelled.
            await asyncio.gather(stopping, return_exceptions=True)
        finally:
            check_running.set()
        # The owner thread runs every queued item before it ends.
        await asyncio.to_thread(runner._pool.shutdown, True)
        assert stopping.cancelled()
        assert len(closes) == 1 and closes[0].startswith("waiting-asks")
        # The cleanup run again finds the close done and reads "no store".
        await runner.stop()
        assert current() is EMPTY

    asyncio.run(drive())
    assert store.reader._conn is None
