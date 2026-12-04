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
from types import SimpleNamespace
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
    # A commit by another connection moves the sign, and both views are read again,
    # inside one read transaction.
    store.ask(KEY, "Q1b", 91.0)
    assert store.read()
    assert queries[1] == "PRAGMA data_version"
    assert [sql.split()[0] for sql in queries[2:]] == ["BEGIN", "SELECT", "SELECT", "COMMIT"]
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


class _Recorded:
    """A real connection whose every statement is written down, in order."""

    def __init__(self, conn: sqlite3.Connection, seen: list[str]) -> None:
        self._conn = conn
        self._seen = seen

    def execute(self, sql: str, *args: Any) -> Any:
        self._seen.append(sql)
        return self._conn.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


class _Rows:
    """The rows of a query already run to its end, as a cursor hands them over."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchmany(self, size: int) -> list[Any]:
        return self._rows[:size]

    def close(self) -> None:
        pass


class _WriteAfterFirstView(_Recorded):
    """Runs *write* once, as another process would, right after the first view's rows are in."""

    def __init__(self, conn: sqlite3.Connection, write: Any) -> None:
        super().__init__(conn, [])
        self._write = write

    def execute(self, sql: str, *args: Any) -> Any:
        cursor = super().execute(sql, *args)
        if self._write is None or not sql.startswith("SELECT"):
            return cursor
        rows = cursor.fetchall()
        cursor.close()
        write, self._write = self._write, None
        write()
        return _Rows(rows)


def test_the_reader_waits_as_long_as_the_writers_and_runs_no_pragma_but_data_version(
    store: Store,
):
    opened: list[dict[str, Any]] = []
    statements: list[str] = []
    connections: list[sqlite3.Connection] = []

    def connect(*args: Any, **kwargs: Any) -> _Recorded:
        opened.append(kwargs)
        connections.append(sqlite3.connect(*args, **kwargs))
        return _Recorded(connections[-1], statements)

    store.reader._connect = connect
    _one_question(store)
    store.ask(KEY, "Q1b", 91.0)
    assert store.read()
    assert store.read() is False
    # The store's writers wait 2000 ms for each other; the reader waits as long.
    assert [kwargs["timeout"] for kwargs in opened] == [2.0]
    # Read back by the test, not by the reader: the connect's timeout is the busy wait.
    assert connections[0].execute("PRAGMA busy_timeout").fetchone() == (2000,)
    pragmas = {sql for sql in statements if sql.lstrip().upper().startswith("PRAGMA")}
    assert pragmas == {"PRAGMA data_version"}


def test_both_views_are_read_in_one_snapshot(store: Store):
    store.run_script("PRAGMA journal_mode=WAL;")  # the store's own journal
    store.chat(KEY, 100.0)
    store.ask(KEY, "Q1a", 90.0)

    def answer_and_read_on() -> None:
        store.set_status(KEY, "Q1a", "answered")
        store.chat(KEY, 200.0)

    def connect(*args: Any, **kwargs: Any) -> _WriteAfterFirstView:
        return _WriteAfterFirstView(sqlite3.connect(*args, **kwargs), answer_and_read_on)

    store.reader._connect = connect
    assert store.read()
    chat = current().chats[KEY]
    # Both views as they stood before the write, never the old chat row beside the new
    # question rows.
    assert (chat.through_at, [row.label for row in chat.waiting]) == (100.0, ["Q1a"])
    # The write moved the sign: the next check reads both views as they stand now.
    assert store.read()
    chat = current().chats[KEY]
    assert (chat.through_at, chat.waiting, chat.closed_labels) == (200.0, (), {"Q1a"})


# Each view's query, once a transaction is open; a failed BEGIN opens none, so it is not a case.
@pytest.mark.parametrize("fails", ["SELECT key, through_at", "SELECT key, label"])
def test_a_failed_view_read_leaves_no_transaction_open(store: Store, fails: str):
    _one_question(store)
    store.ask(KEY, "Q1b", 91.0)  # the sign moves, so the next check reads the views
    real = store.reader._conn

    class LockedAt:
        def execute(self, sql: str) -> Any:
            if sql.startswith(fails):
                raise sqlite3.OperationalError("database is locked")
            return real.execute(sql)

        def close(self) -> None:
            real.close()

    store.reader._conn = LockedAt()
    assert store.read() is False  # busy once: the last good copy stays
    assert real.in_transaction is False


def test_every_check_stats_the_path_before_any_query(store: Store):
    calls: list[str] = []
    real_stat, real_open, real_query = store.reader._stat, store.reader._open, store.reader._query

    def stat(path: str) -> tuple[int, int]:
        calls.append("stat")
        return real_stat(path)

    def open_(path: str) -> None:
        calls.append("open")
        real_open(path)

    def query(sql: str) -> list[Any]:
        calls.append("query")
        return real_query(sql)

    store.reader._stat = stat  # type: ignore[method-assign]
    store.reader._open = open_  # type: ignore[method-assign]
    store.reader._query = query  # type: ignore[method-assign]
    checks: list[list[str]] = []

    def check() -> None:
        calls.clear()
        store.read()
        checks.append(list(calls))

    store.chat(KEY, 100.0)
    check()  # the first open
    check()  # nothing moved
    old = store.path
    store.path = old.with_name("rebuilt.db")
    store.create()
    os.replace(store.path, old)
    store.path = old
    check()  # a new inode: opened again before any query
    for calls_of_one in checks:
        assert calls_of_one[0] == "stat" and calls_of_one.count("stat") == 1
    assert checks[0][1] == "open" and checks[2][1] == "open"
    assert "open" not in checks[1]


def test_the_owner_thread_checks_again_about_every_second(store: Store):
    later: list[float] = []

    class Loop:
        def call_later(self, delay: float, callback: Any) -> Any:
            later.append(delay)
            return SimpleNamespace(cancel=lambda: None)

    runner = Runner(Loop(), lambda: None, store.reader)
    pokes: list[int] = []
    runner.poke = lambda: pokes.append(1)  # type: ignore[method-assign]
    try:
        runner.start()
        runner._tick()
    finally:
        runner._pool.shutdown(wait=True)
    # So a handle on a replaced file lives at most about one second.
    assert waiting_asks_store.CHECK_EVERY_SECS <= 1.0
    assert later == [waiting_asks_store.CHECK_EVERY_SECS] * 2 and pokes == [1, 1]


class _RefusedAtQuery:
    """A connection that opened, whose first query is refused as the open of a resting store."""

    def execute(self, sql: str) -> Any:
        raise sqlite3.OperationalError("unable to open database file")

    def close(self) -> None:
        pass


@pytest.mark.parametrize("where", ["connect", "first query"])
def test_a_refused_open_is_no_store_never_no_questions(
    store: Store, caplog: pytest.LogCaptureFixture, where: str
):
    store.chat(KEY, 100.0)
    store.ask(KEY, "Q1a", 90.0)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        if where == "connect":
            raise sqlite3.OperationalError("unable to open database file")
        return _RefusedAtQuery()

    store.reader._connect = refuse
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read() is False
        assert store.read() is False
    # No answer: every chat keeps the newest-reply rule, and no chat reads as asking nothing.
    assert current() is EMPTY
    assert _warnings(caplog) == [
        "waiting asks: store does not open (OperationalError), newest-reply rule in force"
    ]
    store.reader._connect = None
    assert store.read()
    assert [row.label for row in current().chats[KEY].waiting] == ["Q1a"]


def test_a_reference_marked_as_a_question_is_read(store: Store):
    store.chat(KEY, 100.0)
    store.ask(KEY, "R3", 90.0, line="[R3] The release plan.")
    store.ask(KEY, "R4", 80.0, status="answered")
    assert store.read()
    chat = current().chats[KEY]
    assert [(row.label, row.line) for row in chat.waiting] == [("R3", "[R3] The release plan.")]
    assert chat.closed_labels == {"R4"}


def test_the_writers_own_time_is_read_beside_the_transcripts(store: Store):
    store.chat(KEY, 100.0, seen_at=103.0)
    assert store.read()
    chat = current().chats[KEY]
    assert (chat.through_at, chat.seen_at) == (100.0, 103.0)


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


def test_a_store_being_made_is_no_store_and_is_read_once_its_views_land(
    store: Store, caplog: pytest.LogCaptureFixture
):
    # The store's writer makes the file before it commits the schema and the views.
    os.remove(store.path)
    store.path.write_bytes(b"")
    with caplog.at_level(logging.INFO, logger=waiting_asks_store.__name__):
        assert store.read() is False
        assert current() is EMPTY
        # Nothing is kept from that answer: the next check asks again and reads.
        store.create()
        store.chat(KEY, 100.0)
        store.ask(KEY, "Q1a", 90.0)
        assert store.read()
    assert [row.label for row in current().chats[KEY].waiting] == ["Q1a"]
    assert _warnings(caplog) == [
        "waiting asks: store schema not readable (a view or column is missing), "
        "newest-reply rule in force"
    ]


class _SameSign(_Recorded):
    """A connection whose change sign never moves: two connections' first values can agree."""

    def execute(self, sql: str, *args: Any) -> Any:
        if sql == "PRAGMA data_version":
            return self._conn.execute("SELECT 7")
        return super().execute(sql, *args)


def test_a_reopened_file_is_read_once_whatever_its_change_sign(store: Store):
    store.reader._connect = lambda *args, **kwargs: _SameSign(sqlite3.connect(*args, **kwargs), [])
    _one_question(store)
    assert store.read() is False  # the same sign on the same connection: nothing read
    # A new inode: the sign is void across the reopen, so the new file is read once.
    old = store.path
    store.path = old.with_name("rebuilt.db")
    store.create()
    store.chat(KEY, 200.0)
    store.ask(KEY, "Q5a", 190.0)
    os.replace(store.path, old)
    store.path = old
    assert store.read()
    assert [row.label for row in current().chats[KEY].waiting] == ["Q5a"]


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
