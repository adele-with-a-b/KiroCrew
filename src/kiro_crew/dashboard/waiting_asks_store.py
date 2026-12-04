"""The reader of the one store of waiting asks an installed app names.

An app may declare ``contributes.waitingAsks`` (``apps/manifest_waiting_asks.py``):
a SQLite file it owns, with two views. The sidebar's ``needs_you`` counts a chat's
labelled questions from that store (``dashboard/needs_you.py``). This module only
READS it, and never on the frame path:

* one thread owns one kept read-only connection (:class:`Runner`); nothing else
  opens, reads or closes it;
* each check costs one ``stat`` of the file and one ``PRAGMA data_version``, the
  only PRAGMA it runs; a new device or inode opens the file again before any query;
  both views are read whole only when one of the two moved, in ONE read
  transaction so the two agree, every cursor is closed, and no read stays open, so
  the writer's write-ahead file can always be folded back;
* the result is an immutable :class:`Snapshot` swapped by one assignment; a row
  build reads it with :func:`current`, a plain attribute read;
* a changed snapshot pushes the slot list, since no timer redraws an idle chat.

Every failure is "no store": the snapshot is empty, every chat reads by the
newest-reply rule as before, and one log line says so when the state changes. The
log carries no key, label, question text or path. The gateway writes nothing to the
store and reads no table but the two views.

Core names no app here: the declaration is found by the field, never by an app id.
The state's server imports this module at boot, so the app manager and ``sqlite3``
are imported on first use (``no-new-work-on-gateway-boot-path``).
"""

from __future__ import annotations

import logging
import math
import os
import re
import stat
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: How often the owner thread looks at the store: at most once per sidebar window.
CHECK_EVERY_SECS = 1.0
#: How long the list of declaring apps is reused before the manifests are read again.
DECLARATION_TTL_SECS = 60.0
#: The schema numbers this reader reads.
SUPPORTED_SCHEMAS = (1,)
#: shortcut: a store past this many rows in a view is "no store"; raise it when a
#: real store nears it.
MAX_ROWS = 50_000
#: The most characters of an asking line kept in memory.
LINE_MAX = 2000
#: The longest ``crew_mid`` kept; a ``meta.mid`` is far shorter.
ROW_ID_MAX = 200
#: The store's own writers wait this long for each other; the reader waits as long.
BUSY_TIMEOUT_MS = 2000

STATUS_WAITING = "waiting"
STATUS_ANSWERED = "answered"
#: A question's label: ``Q1a``, or ``R3`` for a reference the person marked as a question.
_LABEL_RE = re.compile(r"Q\d{1,9}[a-z]|R\d{1,9}")
_APP_KEY = "waiting_asks_runner"


class WaitingRow(NamedTuple):
    """One waiting question of a chat."""

    label: str
    #: Epoch seconds of the reply that first asked it; ``None`` when unreadable.
    asked_at: float | None
    #: Epoch seconds at which it stops waiting; ``None`` for no end.
    expires_at: float | None
    #: The asking line from the label on, raw: the reader of it strips and redacts.
    line: str
    #: ``meta.mid`` of the asking reply's row, ``None`` when the store has none.
    crew_mid: str | None
    #: The question is addressed to the chat's dispatching session, not the person.
    to_dispatcher: bool


class ChatAsks(NamedTuple):
    """What the store holds for one chat it has read."""

    #: Epoch seconds of the newest reply the store has read; ``None`` when unreadable.
    through_at: float | None
    #: The ``shown_through`` of the person's last "Not now", kept by the app: the
    #: newest ``asked_at`` they had been shown when they pressed; ``None`` for never.
    quiet_at: float | None
    #: Oldest first; a row with no readable ``asked_at`` sorts last.
    waiting: tuple[WaitingRow, ...]
    #: Labels with a waiting record.
    waiting_labels: frozenset[str]
    #: Labels whose newest record is answered, withdrawn or set aside.
    closed_labels: frozenset[str]
    #: The closed labels whose newest record is answered.
    answered_labels: frozenset[str] = frozenset()
    #: Epoch seconds, by the store writer's own clock, of its last write for the
    #: chat; ``None`` when unreadable. A write, not a read of any one reply: it
    #: shows only that the store is alive for the chat (``needs_you.store_alive``).
    seen_at: float | None = None


class Snapshot(NamedTuple):
    """The store as last read. ``chats`` is empty for "no store"."""

    chats: Mapping[str, ChatAsks]
    #: The app that declares the store and its quiet route, ``""`` for no store.
    app: str = ""
    quiet_route: str = ""
    #: The declaration the store was read under, ``None`` for no store.
    declared: Declared | None = None


EMPTY = Snapshot({})
_snapshot: Snapshot = EMPTY

_NO_ECHO = "the app's quiet route does not echo shown_through, its store is not counted"
#: The declaration of an app whose quiet route took a press without echoing
#: ``shown_through`` (:func:`distrust`). Its store is "no store" until the
#: declaration is read again changed, or the gateway restarts.
_distrusted: Declared | None = None


def distrust(declared: Declared | None) -> None:
    """Stop counting the store read under *declared*, at once. Loop thread; no I/O.

    An app whose route ignores ``shown_through`` can hide a question the person
    never saw, so none of its questions is counted: every chat reads by the
    newest-reply rule. A check already under way may put its snapshot back for
    one more check; the next one empties it for good.
    """
    global _distrusted
    if declared is None or declared == _distrusted:
        return
    _distrusted = declared
    logger.warning("waiting asks: %s, newest-reply rule in force", _NO_ECHO)
    _publish(EMPTY)


def _trust_again() -> None:
    global _distrusted
    _distrusted = None


def current() -> Snapshot:
    """The snapshot a row build reads. No I/O."""
    return _snapshot


def _publish(snapshot: Snapshot) -> bool:
    """Swap the snapshot in; whether anything a row reads changed."""
    global _snapshot
    changed = snapshot != _snapshot
    _snapshot = snapshot
    return changed


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def build_chats(
    chat_rows: Sequence[Sequence[Any]], waiting_rows: Sequence[Sequence[Any]]
) -> dict[str, ChatAsks]:
    """The two views' rows as one record per chat. A malformed row is dropped.

    A question row whose key has no chat row is dropped too: the chats view is the
    list of chats the store knows.
    """
    known: dict[str, tuple[float | None, float | None, float | None]] = {}
    for key, through_at, seen_at, quiet_at in chat_rows:
        if isinstance(key, str) and key:
            known[key] = (_number(through_at), _number(quiet_at), _number(seen_at))
    waiting: dict[str, list[WaitingRow]] = {key: [] for key in known}
    #: key -> label -> ((epoch, asked_at), status) of that label's newest record.
    newest: dict[str, dict[str, tuple[tuple[float, float], str]]] = {key: {} for key in known}
    for key, label, epoch, status, asked_at, expires_at, line, crew_mid, asks_owner in waiting_rows:
        if key not in known or not isinstance(label, str) or not _LABEL_RE.fullmatch(label):
            continue
        asked = _number(asked_at)
        order = (_number(epoch) or 0.0, asked if asked is not None else math.inf)
        seen = newest[key].get(label)
        if seen is None or order >= seen[0]:
            newest[key][label] = (order, status if isinstance(status, str) else "")
        if status != STATUS_WAITING:
            continue
        mid = crew_mid if isinstance(crew_mid, str) and 0 < len(crew_mid) <= ROW_ID_MAX else None
        waiting[key].append(
            WaitingRow(
                label=label,
                asked_at=asked,
                expires_at=_number(expires_at),
                line=line[:LINE_MAX] if isinstance(line, str) else "",
                crew_mid=mid,
                to_dispatcher=asks_owner == 1 and not isinstance(asks_owner, bool),
            )
        )
    chats: dict[str, ChatAsks] = {}
    for key, (through_at, quiet_at, seen_at) in known.items():
        rows = sorted(
            waiting[key], key=lambda row: math.inf if row.asked_at is None else row.asked_at
        )
        chats[key] = ChatAsks(
            through_at=through_at,
            quiet_at=quiet_at,
            waiting=tuple(rows),
            waiting_labels=frozenset(row.label for row in rows),
            closed_labels=frozenset(
                label for label, (_, status) in newest[key].items() if status != STATUS_WAITING
            ),
            answered_labels=frozenset(
                label for label, (_, status) in newest[key].items() if status == STATUS_ANSWERED
            ),
            seen_at=seen_at,
        )
    return chats


class Declared(NamedTuple):
    """One enabled app's usable ``contributes.waitingAsks`` block."""

    app: str
    path: str
    schema: int
    chats: str
    waiting: str
    quiet_route: str


def declared_stores() -> list[Declared]:
    """Every enabled app's declared store. Reads manifests: owner thread only."""
    from kiro_crew.apps.manager import get_app_manifest, is_app_enabled, list_apps

    out: list[Declared] = []
    for row in list_apps():
        name = str(row.get("name") or "")
        if not name or not is_app_enabled(name):
            continue
        manifest = get_app_manifest(name)
        decl = manifest.contributes.waitingAsks.usable() if manifest is not None else None
        if decl is not None:
            out.append(
                Declared(name, decl.path, decl.schema, decl.chats, decl.waiting, decl.quiet_route)
            )
    return out


def _data_home() -> str:
    from kiro_crew.config.paths import config_dir

    return os.path.realpath(config_dir())


class _NoStore(Exception):
    """The store cannot be read as declared; the message is the log's reason."""


class _Busy(Exception):
    """The store was locked for this read."""


class StoreReader:
    """The store's one reader. Every method runs on the one thread that owns it."""

    def __init__(
        self,
        *,
        declared: Callable[[], list[Declared]] = declared_stores,
        data_home: Callable[[], str] = _data_home,
        monotonic: Callable[[], float] | None = None,
        connect: Callable[..., Any] | None = None,
    ) -> None:
        self._declared = declared
        self._data_home = data_home
        self._monotonic = monotonic
        self._connect = connect
        self._decls: list[Declared] | None = None
        self._decls_at = 0.0
        self._conn: Any = None
        self._file: tuple[int, int] | None = None
        self._version: Any = None
        self._views: tuple[str, str] | None = None
        self._busy_before = False
        self._reason: str | None = None

    # -- the one public step -------------------------------------------------

    def check_once(self) -> bool:
        """Look at the store once; whether the snapshot a row reads changed."""
        try:
            return self._check()
        except _Busy:
            if not self._busy_before:
                self._busy_before = True
                self._say("store busy, last good copy kept", logging.INFO)
                return False
            return self._no_store("store still busy")
        except _NoStore as exc:
            return self._no_store(str(exc))
        except Exception as exc:  # noqa: BLE001 - any fault is "no store", never a dead thread
            return self._no_store(f"store not readable ({type(exc).__name__})")

    def forget_declaration(self) -> None:
        """Read the declaring apps again at the next check."""
        self._decls = None

    def close(self) -> None:
        conn, self._conn = self._conn, None
        self._file = self._version = self._views = None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - a close fault leaves nothing to keep
                logger.debug("waiting asks: close failed", exc_info=True)

    # -- steps ----------------------------------------------------------------

    def _now(self) -> float:
        if self._monotonic is not None:
            return self._monotonic()
        import time

        return time.monotonic()

    def _declarations(self) -> list[Declared]:
        now = self._now()
        if self._decls is None or now - self._decls_at >= DECLARATION_TTL_SECS:
            self._decls = list(self._declared())
            self._decls_at = now
        return self._decls

    def _check(self) -> bool:
        decls = self._declarations()
        if not decls:
            # The default install: nothing to say.
            self.close()
            self._reason = None
            return _publish(EMPTY)
        if len(decls) > 1:
            raise _NoStore(f"{len(decls)} apps declare a store, none is read")
        decl = decls[0]
        if _distrusted is not None:
            if decl == _distrusted:
                # Said once, by :func:`distrust`.
                self.close()
                self._reason = _NO_ECHO
                return _publish(EMPTY)
            _trust_again()
        if decl.schema not in SUPPORTED_SCHEMAS:
            raise _NoStore("store schema not readable (declared schema)")
        path = self._regular_file(decl.path)
        file_id = self._stat(path)
        views = (decl.chats, decl.waiting)
        if self._conn is None or file_id != self._file or views != self._views:
            self.close()
            self._open(path)
            self._file, self._views = file_id, views
        version = self._query("PRAGMA data_version")[0][0]
        if version == self._version:
            self._busy_before = False
            return False
        chat_rows, waiting_rows = self._read_views(decl)
        chats = build_chats(chat_rows, waiting_rows)
        self._version = version
        self._busy_before = False
        self._say(f"store read, {len(chats)} chats", logging.INFO)
        return _publish(Snapshot(chats, decl.app, decl.quiet_route, decl))

    def _read_views(self, decl: Declared) -> tuple[list[Any], list[Any]]:
        """Both views in ONE read transaction: one snapshot, as one write of the store's is.

        A failed query rolls the transaction back before the error goes on, so no
        read stays open on the kept connection.
        """
        self._query("BEGIN")
        try:
            chat_rows = self._query(
                f'SELECT key, through_at, seen_at, quiet_at FROM "{decl.chats}"'
            )
            waiting_rows = self._query(
                "SELECT key, label, epoch, status, asked_at, expires_at, "
                f'substr(line, 1, {LINE_MAX}), crew_mid, asks_owner FROM "{decl.waiting}"'
            )
            self._query("COMMIT")
        except BaseException:
            self._roll_back()
            raise
        return chat_rows, waiting_rows

    def _roll_back(self) -> None:
        try:
            self._conn.execute("ROLLBACK").close()
        except Exception:  # noqa: BLE001 - no transaction left open, or the close ends it
            logger.debug("waiting asks: rollback failed", exc_info=True)

    def _regular_file(self, declared: str) -> str:
        """*declared* expanded and resolved; refused unless it is a regular file outside the data home."""
        path = os.path.realpath(os.path.expanduser(declared))
        home = self._data_home()
        if path == home or path.startswith(home.rstrip(os.sep) + os.sep):
            raise _NoStore("path refused")
        return path

    def _stat(self, path: str) -> tuple[int, int]:
        try:
            found = os.stat(path)
        except OSError:
            raise _NoStore("store file missing") from None
        # Checked on the resolved path: a FIFO or a device would hang the one thread.
        if not stat.S_ISREG(found.st_mode):
            raise _NoStore("path refused")
        return (found.st_dev, found.st_ino)

    def _open(self, path: str) -> None:
        import sqlite3

        connect = self._connect or sqlite3.connect
        try:
            # ``mode=ro`` and never ``immutable``: that would skip the write-ahead file.
            # ``timeout`` is the busy wait itself (it sets ``sqlite3_busy_timeout``), so
            # no PRAGMA sets it: ``PRAGMA data_version`` is the only one the reader runs.
            conn = connect(
                f"file:{quote(path)}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=BUSY_TIMEOUT_MS / 1000.0,
            )
        except sqlite3.Error as exc:
            raise _NoStore(f"store does not open ({type(exc).__name__})") from None
        self._conn = conn
        self._version = None

    def _query(self, sql: str) -> list[Any]:
        """Run *sql* and return its rows, leaving no read open."""
        import sqlite3

        cursor = None
        try:
            cursor = self._conn.execute(sql)
            rows = cursor.fetchmany(MAX_ROWS + 1)
        except sqlite3.OperationalError as exc:
            text = str(exc).lower()
            if "locked" in text or "busy" in text:
                raise _Busy from None
            if "no such" in text:
                raise _NoStore("store schema not readable (a view or column is missing)") from None
            raise _NoStore(f"store does not open ({type(exc).__name__})") from None
        except sqlite3.Error as exc:
            raise _NoStore(f"store does not open ({type(exc).__name__})") from None
        finally:
            if cursor is not None:
                cursor.close()
        if len(rows) > MAX_ROWS:
            raise _NoStore("store too large")
        return list(rows)

    def _no_store(self, reason: str) -> bool:
        self.close()
        self._busy_before = False
        self._say(f"{reason}, newest-reply rule in force", logging.WARNING)
        return _publish(EMPTY)

    def _say(self, reason: str, level: int) -> None:
        if reason != self._reason:
            self._reason = reason
            logger.log(level, "waiting asks: %s", reason)


class Runner:
    """The owner thread, its timer and the push after a change."""

    def __init__(self, loop: Any, push: Callable[[], None], reader: StoreReader | None = None):
        self._loop = loop
        self._push = push
        self.reader = reader or StoreReader()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="waiting-asks")
        self._lock = threading.Lock()
        self._queued = False
        self._handle: Any = None
        self._stopped = False
        #: The first :meth:`stop`'s close on the owner thread; ``None`` before it,
        #: or when the pool took no more work.
        self._closed: Any = None

    def start(self) -> None:
        self._tick()

    def _tick(self) -> None:
        if self._stopped:
            return
        self.poke()
        self._handle = self._loop.call_later(CHECK_EVERY_SECS, self._tick)

    def poke(self) -> None:
        """Queue one check now unless one already waits. Loop thread; never blocks."""
        with self._lock:
            if self._queued or self._stopped:
                return
            self._queued = True
        self._pool.submit(self._check)

    def _check(self) -> None:
        with self._lock:
            self._queued = False
        if self.reader.check_once() and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._push)

    async def stop(self) -> None:
        """Stop the timer, close the connection on its own thread, read "no store".

        Safe in any order of the app's cleanup. A second call (the cleanup run again)
        queues nothing and waits on the first call's close; a pool that takes no more
        work is given none. The close waits behind a check already queued, so that
        check ends first, and it is shielded: a cleanup cancelled while it waits does
        not drop it.
        """
        import asyncio

        if not self._stopped:
            self._stopped = True
            if self._handle is not None:
                self._handle.cancel()
            self._closed = self._close_on_owner()
        if self._closed is not None:
            await asyncio.shield(self._closed)
        _publish(EMPTY)

    def _close_on_owner(self) -> Any:
        """Queue the close on the owner thread and shut the pool; ``None`` if it took none."""
        try:
            # sqlite refuses a close from any thread but the one that opened it.
            closed = self._loop.run_in_executor(self._pool, self.reader.close)
        except RuntimeError:
            # The pool was shut down under the runner (the interpreter is exiting).
            # The connection only reads, so no write is owed; the exit closes it.
            logger.debug("waiting asks: pool already shut down, close left to the exit")
            closed = None
        self._pool.shutdown(wait=False)
        return closed


def runner_of(app: Any) -> Runner | None:
    """The running reader of *app*, ``None`` when none was started."""
    found = app.get(_APP_KEY) if hasattr(app, "get") else None
    return found if isinstance(found, Runner) else None


async def startup(app: Any) -> None:
    """``on_startup`` hook: start the reader's timer, awaiting nothing."""
    import asyncio

    state = app.get("state")
    if state is None:
        return

    def push() -> None:
        try:
            state.push_slots_update()
        except Exception:  # noqa: BLE001 - a failed push costs one redraw only
            logger.debug("waiting asks: slots push failed", exc_info=True)

    runner = Runner(asyncio.get_running_loop(), push)
    app[_APP_KEY] = runner
    runner.start()


async def cleanup(app: Any) -> None:
    """``on_cleanup`` hook: stop the timer and close the connection on its thread."""
    runner = runner_of(app)
    if runner is not None:
        await runner.stop()
