"""The installed-app rows ``GET /api/apps`` keeps between requests.

Building the rows reads every app's record and manifest, the owner's decisions
beside them, the store's caches and, for an app with an approved startup module,
every file under its ``ui/``. :func:`rows` keeps the last build and answers from
it while nothing the build read has changed.

**What "nothing changed" means.** While a build runs, every path its thread opens
is noted with the stat taken BEFORE the read, and every folder it lists, by path or
through a descriptor, with each entry's stat (an audit hook, idle outside a build). A later request stats the same
paths again and rebuilds on the first difference. So a reader added to the listing
tomorrow is watched with no change here. Of the folders the pinned walk opens on
its way to a ``ui/`` file, only ``/`` is opened by an absolute path: it is noted by
its own stat, never entry by entry. Each folder below it is opened by name beside
the one above and is not noted. The
folder of each opened path is noted by its entries' names and kinds, so a name a
reader only stats (``exists()``) that appears or goes later shows, and a write that
keeps every name, such as a rename over a file the build never read, does not.
Three things a stat of an opened path cannot see are named by the build itself:

* a file a reader only stats (the owner's disable mark): :func:`watch` notes a
  whole folder, each entry with its stat;
* a value kept in this process (the config, read through its own stat-keyed
  cache): :func:`depends_on` notes a callable and its answer;
* a change the gateway makes itself: its writers call :func:`clear`, so the next
  request rebuilds even where no stat moved.

Program files (the standard library, installed packages, this package) are not
watched: they change with an upgrade, which restarts the gateway.

**When the check runs.** Without a ``behind`` pool (:func:`rows`), the whole check
runs before the answer, as it always did. With one, a reader with kept rows waits
only for the parts that decide: the caller's key, the noted values and every path
noted under a folder the build watched ``pinned`` (the owner's decision records).
When those hold it is answered from the kept rows at once, and the rest of the check
runs behind the answer on that pool, at most one at a time. On a difference the
check rebuilds and swaps the rows under the same lock and generation rule as a
reader's build, so a :func:`clear` during it still wins. With no kept rows (the
first request, or after a clear) the reader builds them itself. A check or a build
that takes :data:`SLOW_WARN_MS` or longer logs one warning line.

shortcut: a change that leaves a watched path's size, inode, mode, modification
time and change time as they were is not seen until another watched path changes
or a writer clears. Two cases can do that: a write on a filesystem that keeps no
change time, and, on a filesystem whose stamps are coarse, two writes in place that
keep the size and fall in one tick, the first before the stat a build took and the
second after its read. Upgrade to content hashes if either matters.

**What the kept rows are not.** They are display rows. Nothing in the gateway that
decides what an app may do reads them: the static route checks each served file
against the startup approval itself, an install resolves its source itself, and an
app token is checked against the record on disk. One client does decide from a row:
the desktop shell serves a desktop capability only to an app whose row lists it as
approved, which is why the build pins the owner's records. The rows live in this
process only, as JSON text, so no caller can change another caller's copy.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import stat
import sys
import sysconfig
import threading
import time
from collections.abc import Callable, Hashable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: A build that noted more than this many paths and folder entries is not kept.
_MAX_WATCHED = 50_000
#: A check or a build that takes this long or longer logs one warning line.
SLOW_WARN_MS = 1000.0

_Rows = list[dict[str, Any]]
_Build = Callable[[], tuple[_Rows, bool]]
#: Runs a check later, off the reader's way: a pool's ``submit``.
_Behind = Callable[[Callable[[], None]], object]

_StatSig = tuple[int | None, ...] | None
_Listing = tuple[tuple[str, _StatSig], ...] | None
#: Each entry's name, whether it is a folder and whether it is a link; no stat.
_Names = tuple[tuple[str, bool, bool], ...] | None


@dataclass
class _Seen:
    """What one build read: stats taken before each read."""

    stats: dict[str, _StatSig] = field(default_factory=dict)
    #: folder -> (files only, each entry's name and stat).
    listings: dict[str, tuple[bool, _Listing]] = field(default_factory=dict)
    #: the folder of each opened path -> its entries' names and kinds.
    names: dict[str, _Names] = field(default_factory=dict)
    values: list[tuple[Callable[[], Any], Any]] = field(default_factory=list)
    #: folders watched ``pinned``, in both spellings (as given, and resolved).
    pinned: set[str] = field(default_factory=set)
    busy: bool = False
    failed: bool = False

    def size(self) -> int:
        listed = sum(len(rows or ()) for _, rows in self.listings.values())
        return len(self.stats) + listed + sum(len(rows or ()) for rows in self.names.values())

    def pinned_paths(self) -> frozenset[str]:
        """Every noted path at or under a pinned folder."""
        roots = tuple(self.pinned)
        noted = set(self.stats) | set(self.listings) | set(self.names)
        return frozenset(
            path
            for path in noted
            if any(path == root or path.startswith(root + os.sep) for root in roots)
        )


@dataclass(frozen=True)
class _Entry:
    key: Hashable
    text: str
    seen: _Seen
    #: The noted paths checked before every answer.
    pinned: frozenset[str] = frozenset()


_local = threading.local()
_lock = threading.Lock()
_build_lock = threading.Lock()
_generation = 0
_entry: _Entry | None = None
#: Why nothing is kept, for the slow-build line.
_empty_because = "nothing built yet"
#: A check is running behind an answer; never two at once.
_checking = False
#: How many checks were asked; names the last one.
_checks = 0
_last_check: Future[Any] | None = None
_hook_installed = False
_program_roots: tuple[str, ...] | None = None
_now = time.monotonic


def _fields(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _stat_sig(path: str) -> _StatSig:
    """The link's own stat, then its target's when it is a link; ``None`` when absent."""
    try:
        own = os.lstat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISLNK(own.st_mode):
        return _fields(own)
    try:
        return _fields(own) + _fields(os.stat(path))
    except (OSError, ValueError):
        return _fields(own) + (None,)


def _is_dir(sig: _StatSig) -> bool:
    mode = sig[-6] if sig is not None and sig[-1] is not None else None
    return mode is not None and stat.S_ISDIR(mode)


def _listing(path: str, files_only: bool) -> _Listing:
    try:
        with os.scandir(path) as entries:
            found = [(entry.name, _stat_sig(entry.path)) for entry in entries]
    except (OSError, ValueError):
        return None
    if files_only:
        found = [row for row in found if not _is_dir(row[1])]
    return tuple(sorted(found, key=lambda row: row[0]))


def _names(path: str) -> _Names:
    """Each entry of folder *path* by name and kind, with no stat; ``None`` when unlisted."""
    try:
        with os.scandir(path) as entries:
            found = [(e.name, e.is_dir(follow_symlinks=False), e.is_symlink()) for e in entries]
    except (OSError, ValueError):
        return None
    return tuple(sorted(found))


def _programs() -> tuple[str, ...]:
    global _program_roots
    if _program_roots is None:
        roots = {os.path.realpath(str(Path(__file__).parent.parent))}
        for name in ("stdlib", "platstdlib", "purelib", "platlib"):
            found = sysconfig.get_path(name)
            if found:
                roots.add(os.path.realpath(found))
        _program_roots = tuple(root + os.sep for root in sorted(roots))
    return _program_roots


def _note(
    seen: _Seen, raw: Any, *, files_only: bool = False, listing: bool = False, opened: bool = False
) -> None:
    """Note *raw* with its stat as it is now; with *listing*, each entry's stat too.

    With *opened* (a reader opened it), its folder's entry names are noted as well.
    """
    if seen.busy or (isinstance(raw, int) and not listing):
        return  # our own stats, or a descriptor opened again: noted when it was opened
    seen.busy = True
    try:
        if isinstance(raw, int):  # a folder listed through its descriptor
            from kiro_crew.pinned_fs import fd_real_path

            raw = fd_real_path(raw)
            if raw is None:
                seen.failed = True
                return
        path = os.fsdecode(raw)
        if not os.path.isabs(path):
            return  # opened beside a pinned folder: watched where the build lists it
        path = os.path.normpath(path)
        if path.startswith(_programs()):
            return
        if path not in seen.stats:
            seen.stats[path] = _stat_sig(path)
        parent = os.path.dirname(path)
        if opened and parent != path and parent not in seen.names:
            # A reader may only stat a sibling: a name that appears or goes shows.
            seen.names[parent] = _names(parent)
        if listing and path not in seen.listings:
            seen.listings[path] = (files_only, _listing(path, files_only))
    except Exception:  # noqa: BLE001 - an unreadable note means the build is not kept
        seen.failed = True
    finally:
        seen.busy = False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    seen = getattr(_local, "seen", None)
    if seen is None or event not in ("open", "os.listdir", "os.scandir"):
        return
    raw = args[0] if args else None
    if raw is not None:
        opened = event == "open"
        _note(seen, raw, listing=not opened, opened=opened)


def watch(path: Path, *, children: bool = False, pinned: bool = False) -> None:
    """During a build, note folder *path* with every entry's stat. Idle otherwise.

    With *children*, also note the files (not the folders) inside each folder in
    *path*: a file there edited in place shows, and a busy sub-folder does not.
    With *pinned*, every path noted at or under *path* is checked before each answer,
    never only behind it: for records that decide what an app may do.
    """
    seen = getattr(_local, "seen", None)
    if seen is None:
        return
    if pinned:
        seen.pinned.update({os.path.normpath(str(path)), os.path.realpath(str(path))})
    _note(seen, str(path), listing=True)
    if not children:
        return
    for name, sig in seen.listings.get(os.path.normpath(str(path)), (False, None))[1] or ():
        if _is_dir(sig):
            _note(seen, os.path.join(str(path), name), files_only=True, listing=True)


def depends_on(read: Callable[[], Any]) -> None:
    """During a build, note *read* and its answer now; the rows are kept while it holds."""
    seen = getattr(_local, "seen", None)
    if seen is not None:
        seen.values.append((read, read()))


def _value_changed(seen: _Seen) -> str | None:
    try:
        for read, value in seen.values:
            if read() != value:
                return getattr(read, "__name__", "a noted value")
    except Exception:  # noqa: BLE001 - a value that cannot be read is not unchanged
        return "a noted value that raised"
    return None


def _path_changed(seen: _Seen, wanted: Callable[[str], bool]) -> tuple[str | None, int]:
    """The first noted path *wanted* keeps that differs now, and how many were looked at."""
    looked = 0
    for path, sig in seen.stats.items():
        if wanted(path):
            looked += 1
            if _stat_sig(path) != sig:
                return path, looked
    for path, (files_only, rows) in seen.listings.items():
        if wanted(path):
            looked += 1 + len(rows or ())
            if _listing(path, files_only) != rows:
                return path, looked
    for path, names in seen.names.items():
        if wanted(path):
            looked += 1
            if _names(path) != names:
                return path, looked
    return None, looked


def _every_path(_path: str) -> bool:
    return True


def _warn_if_slow(what: str, started: float, paths: int, reason: str) -> None:
    took_ms = (_now() - started) * 1000.0
    if took_ms >= SLOW_WARN_MS:
        logger.warning("Slow app list %s took %dms over %d paths: %s", what, took_ms, paths, reason)


def _served(key: Hashable, build: _Build, behind: _Behind | None) -> tuple[_Rows | None, str]:
    """The caller's copy of the kept rows when they can be served, else why not.

    Without *behind* the whole check runs here. With it, only the key, the noted values
    and the pinned paths do, and the rest is asked of *behind* after the answer.
    """
    entry = _entry
    if entry is None:
        return None, _empty_because
    started = _now()
    looked = 0
    changed = "the caller's key" if entry.key != key else _value_changed(entry.seen)
    if changed is None:
        wanted = _every_path if behind is None else entry.pinned.__contains__
        changed, looked = _path_changed(entry.seen, wanted)
    _warn_if_slow("check before the answer", started, looked, changed or "nothing changed")
    if changed is not None:
        logger.debug("app list rebuilt: %s changed", changed)
        return None, changed
    if behind is not None:
        _check_behind(entry, key, build, behind)
    return json.loads(entry.text), ""


def _build(key: Hashable, build: _Build, generation: int, why: str) -> _Rows:
    """Build the rows; keep them unless :func:`clear` ran since *generation*.

    The caller holds ``_build_lock``.
    """
    global _entry, _empty_because, _hook_installed
    with _lock:
        if not _hook_installed:
            sys.addaudithook(_audit)
            _hook_installed = True
    started = _now()
    seen = _Seen()
    _local.seen = seen
    try:
        built, keep = build()
    finally:
        _local.seen = None
    text = json.dumps(built)
    _warn_if_slow("build", started, seen.size(), why)
    keep = keep and not seen.failed and seen.size() <= _MAX_WATCHED
    with _lock:
        if _generation == generation:
            _entry = _Entry(key, text, seen, seen.pinned_paths()) if keep else None
            if not keep:
                _empty_because = "the last build was not kept"
    return json.loads(text)


def _check_behind(entry: _Entry, key: Hashable, build: _Build, behind: _Behind) -> None:
    """Ask *behind* for the rest of *entry*'s check, unless a check is running."""
    global _checking, _checks, _last_check
    with _lock:
        if _checking:
            return
        _checking, _checks = True, _checks + 1
        mine, generation = _checks, _generation
    try:
        asked = behind(functools.partial(_check, entry, key, build, generation))
    except Exception:  # noqa: BLE001 - a pool shutting down: the next reader asks again
        logger.debug("app list check not started", exc_info=True)
        _finish()
        return
    with _lock:
        if _checks == mine:
            _last_check = asked if isinstance(asked, Future) else None


def _finish() -> None:
    global _checking
    with _lock:
        _checking = False


def _check(entry: _Entry, key: Hashable, build: _Build, generation: int) -> None:
    """The rest of *entry*'s check, behind an answer: on a difference, a rebuild.

    Whatever raises in it, the check or its build, is one warning and drops the rows,
    so the next reader builds them and meets the error itself.
    """
    global _entry, _empty_because
    try:
        started = _now()
        changed, looked = _path_changed(entry.seen, lambda path: path not in entry.pinned)
        _warn_if_slow("check behind the answer", started, looked, changed or "nothing changed")
        if changed is None:
            return
        logger.debug("app list rebuilt: %s changed", changed)
        with _build_lock:
            with _lock:
                if _generation != generation or _entry is not entry:
                    return  # cleared, or a reader built newer rows: theirs stand
            _build(key, build, generation, changed)
    except Exception:  # noqa: BLE001 - never silent, and the next reader builds
        logger.warning(
            "app list check behind an answer failed; its rows are dropped", exc_info=True
        )
        with _lock:
            if _generation == generation and _entry is entry:
                _entry = None
                _empty_because = "the last check behind an answer raised"
    finally:
        _finish()


def rows(key: Hashable, build: _Build, *, behind: _Behind | None = None) -> _Rows:
    """The caller's own copy of the kept rows, built first when they cannot be served.

    *build* returns the rows and whether they may be kept. *key* is everything the
    answer depends on that is not a file: a different key never shares rows.
    Blocking (stats, and the build): run it off the event loop. Two callers at once
    build once, and a build that :func:`clear` overtook is returned but not kept.

    With *behind* (a pool's ``submit``), a caller with kept rows waits only for the
    key, the noted values and the pinned paths; the rest of the check runs through
    *behind* after the answer (see the module's "When the check runs").
    """
    served, why = _served(key, build, behind)
    if served is not None:
        return served
    with _build_lock:
        served, why = _served(key, build, behind)
        if served is not None:
            return served
        with _lock:
            generation = _generation
        return _build(key, build, generation, why)


def last_check() -> Future[Any] | None:
    """The future *behind* gave for the check last asked, running or done.

    ``None`` before any, or when *behind* gave no future. For a test: a read answered
    from the kept rows returns before its check has run.
    """
    return _last_check


def clear() -> None:
    """Drop the kept rows. A build or a check already running keeps none."""
    global _empty_because, _entry, _generation
    with _lock:
        _generation += 1
        _entry = None
        _empty_because = "cleared"
