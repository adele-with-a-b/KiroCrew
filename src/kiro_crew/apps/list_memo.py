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

shortcut: a change that leaves a watched path's size, inode, mode, modification
time and change time as they were is not seen until another watched path changes
or a writer clears. Two cases can do that: a write on a filesystem that keeps no
change time, and, on a filesystem whose stamps are coarse, two writes in place that
keep the size and fall in one tick, the first before the stat a build took and the
second after its read. Upgrade to content hashes if either matters.

**What the kept rows are not.** They are display rows. Nothing that decides what
an app may do reads them: the static route checks each served file against the
startup approval itself, an install resolves its source itself, and an app token
is checked against the record on disk. The rows live in this process only, as
JSON text, so no caller can change another caller's copy.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import sysconfig
import threading
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: A build that noted more than this many paths and folder entries is not kept.
_MAX_WATCHED = 50_000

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
    busy: bool = False
    failed: bool = False

    def size(self) -> int:
        listed = sum(len(rows or ()) for _, rows in self.listings.values())
        return len(self.stats) + listed + sum(len(rows or ()) for rows in self.names.values())


@dataclass(frozen=True)
class _Entry:
    key: Hashable
    text: str
    seen: _Seen


_local = threading.local()
_lock = threading.Lock()
_build_lock = threading.Lock()
_generation = 0
_entry: _Entry | None = None
_hook_installed = False
_program_roots: tuple[str, ...] | None = None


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


def watch(path: Path, *, children: bool = False) -> None:
    """During a build, note folder *path* with every entry's stat. Idle otherwise.

    With *children*, also note the files (not the folders) inside each folder in
    *path*: a file there edited in place shows, and a busy sub-folder does not.
    """
    seen = getattr(_local, "seen", None)
    if seen is None:
        return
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


def _changed(entry: _Entry, key: Hashable) -> str | None:
    """What differs from *entry*, or ``None`` while it can be served."""
    if entry.key != key:
        return "the caller's key"
    try:
        for read, value in entry.seen.values:
            if read() != value:
                return getattr(read, "__name__", "a noted value")
    except Exception:  # noqa: BLE001 - a value that cannot be read is not unchanged
        return "a noted value that raised"
    for path, sig in entry.seen.stats.items():
        if _stat_sig(path) != sig:
            return path
    for path, (files_only, rows) in entry.seen.listings.items():
        if _listing(path, files_only) != rows:
            return path
    for path, names in entry.seen.names.items():
        if _names(path) != names:
            return path
    return None


def _served(key: Hashable) -> list[dict[str, Any]] | None:
    entry = _entry
    if entry is None:
        return None
    changed = _changed(entry, key)
    if changed is None:
        return json.loads(entry.text)
    logger.debug("app list rebuilt: %s changed", changed)
    return None


def rows(
    key: Hashable, build: Callable[[], tuple[list[dict[str, Any]], bool]]
) -> list[dict[str, Any]]:
    """The caller's own copy of the kept rows, built first when they cannot be served.

    *build* returns the rows and whether they may be kept. *key* is everything the
    answer depends on that is not a file: a different key never shares rows.
    Blocking (stats, and the build): run it off the event loop. Two callers at once
    build once, and a build that :func:`clear` overtook is returned but not kept.
    """
    global _entry, _hook_installed
    served = _served(key)
    if served is not None:
        return served
    with _build_lock:
        served = _served(key)
        if served is not None:
            return served
        with _lock:
            if not _hook_installed:
                sys.addaudithook(_audit)
                _hook_installed = True
            generation = _generation
        seen = _Seen()
        _local.seen = seen
        try:
            built, keep = build()
        finally:
            _local.seen = None
        text = json.dumps(built)
        keep = keep and not seen.failed and seen.size() <= _MAX_WATCHED
        with _lock:
            if _generation == generation:
                _entry = _Entry(key, text, seen) if keep else None
        return json.loads(text)


def clear() -> None:
    """Drop the kept rows. A build already running returns its rows but keeps none."""
    global _entry, _generation
    with _lock:
        _generation += 1
        _entry = None
