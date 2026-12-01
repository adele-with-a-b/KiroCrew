"""A chat's Trust or Read carried once from the store an earlier build wrote.

An earlier build of this fork kept a chat's approval mode across a restart in
``<data home>/kept-trust/``: unsigned files in a directory that build sealed in the
agent sandbox. This build keeps them in ``kept_grants`` (signed, hidden from the
sandbox) and never opens the old directory, so the one start that changes the build
would drop every mode the person had picked, without a word.

This module carries them across that one start, and only then:

* :func:`gate` runs once per process image, in every process of this build before
  it starts its first agent: the gateway once it holds the single-instance lock
  (with or without the dashboard), each agent-bearing command, and every agent
  session spawn. On a data home whose store has held nothing yet it writes the mark
  ``kept-grants/carried`` first and moves the old directory inside the hidden store
  with one rename. On any other data home this build has started before: an old
  directory found then is removed unread and audited, and the not-carried note is
  owed.
* :func:`take` runs in the dashboard's start, off the event loop, before the
  open-tab restore starts any agent. It honours both stop marks and reads the old
  records inside the store, once: the directory is renamed before the read, and one
  a start that died left under that name is removed unread, with the note.
* :func:`resolve` runs after the open-tab restore. It hands each carried chat to
  ``chat_trust_restart.restore_or_report``, whose checks, audit and notes then run
  unchanged.
* :func:`settle` runs after that restore has returned. It retires the old directory
  once the signed record holds the carried chats, and writes one audit line.
* :func:`report_yolo` posts one note when the old build's auto-approve grant was
  still live. The grant itself is never carried.

What comes back is never more than the person had picked and the old build would
itself have restored. Only a chat's own Trust or Read comes back, and only on the
chat that held it. A crew-member trust a card gave, a posture a worker took from its
creator, a crewmate's chat, a chat that shares its session, a chat whose workers
would be raised past what the old record held, and every entry read while the policy
ceiling is not final get the turned-off notice instead, whose button lets the person
turn the mode on again. Any error restores nothing and posts :data:`FAILED_TITLE`.

The old records carry no signature, so the old directory's seal was their only
guard. This build does not seal that directory, which is why it is moved out of an
agent's reach before this build starts its first agent, and read once from there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import stat
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew import kept_grants, platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir
from kiro_crew.bounded_read import bounded_read_fd
from kiro_crew.config.loader import config_dir

logger = logging.getLogger(__name__)

#: The directory the earlier build kept its records in, under the data home.
OLD_LEAF = "kept-trust"
#: Written inside the hidden store before anything is read. Its presence means the
#: one carry this data home gets has been used.
MARK_FILE = "carried"
#: The old directory's name once it is inside the hidden store, not yet read.
CARRY_LEAF = "carry-old"
#: Its name from the moment a start begins to read it until the carry is settled. One
#: found by a later start was left by a start that died: it is removed unread.
READ_LEAF = "carry-read"
#: Inside the store: a start owes the person the not-carried note.
NOTE_FILE = "carry-note"

_OLD_CHATS = "chats.json"
_OLD_YOLO = "yolo.json"
_OLD_STOP = "owner-stop"
_OLD_CHATS_VERSION = 2
_MODES = ("trust", "trust_reads")
#: The auto-approve sources a start arms again itself; never owed a note.
_REARMED_SOURCES = ("config", "cli")
_MAX_RECORD_BYTES = 256 * 1024
#: Group- or world-writable: another account could have written the record.
_OTHERS_WRITE = stat.S_IWGRP | stat.S_IWOTH

FAILED_TITLE = "Approval modes were not carried over the update"
FAILED_BODY = (
    "Kiro Crew was updated and could not carry over the approval modes your chats "
    "held, so every chat asks for approval again. Turn Trust or Read back on in the "
    "chats where you still want it."
)
YOLO_TITLE = "Auto-approve was turned off by the update"
YOLO_BODY = (
    "Auto-approve was on when Kiro Crew was updated and is off now. "
    "Turn it on again if you still want it."
)


@dataclass(frozen=True)
class OldEntry:
    """One chat of the old record. *plain*: its own pick, not a card's or a creator's."""

    key: str
    mode: str
    plain: bool


@dataclass(frozen=True)
class Carry:
    """What :func:`take` found: the old chats, a live old grant, or a failure."""

    entries: tuple[OldEntry, ...] = ()
    yolo: bool = False
    failed: bool = False
    #: Something of the carry is still inside the store for :func:`settle` to retire.
    moved: bool = False


_lock = threading.Lock()
_taken: Carry | None = None
#: Whether :func:`gate` ran in this process image.
_gated = False
#: Whether this process owes the not-carried note (also kept as :data:`NOTE_FILE`).
_note_owed = False
#: What :func:`resolve` handed on, for :func:`settle`: the counts, the kept entries
#: and whether the carry failed.
_resolved: tuple[Counter[str], tuple[Any, ...], bool] | None = None


def _audit(operation: str, outcome: str, resources: str) -> None:
    """One SEL event. Never raises."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway:kept_trust_carry",
            operation=operation,
            outcome=outcome,
            resources=resources,
        )
    except Exception:
        logger.warning("SEL audit failed for %s", operation, exc_info=True)


def _discard(path: Path) -> None:
    """Remove *path* and what it holds, following no link. Never raises."""
    try:
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        logger.warning("kept trust carry: could not remove %s", path, exc_info=True)


def _mine_alone(info: os.stat_result) -> bool:
    """Whether *info* names something this account owns and no other account can write."""
    uid = platform_compat.effective_uid()
    return uid is not None and info.st_uid == uid and not info.st_mode & _OTHERS_WRITE


def _read_owned(path: Path) -> str | None:
    """The text of the regular file at *path*, or ``None`` when it is not one to trust.

    Opened by descriptor, non-blocking and following no link, and read only when it
    is a regular file under the bound that this account owns and no other can write.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        if path.is_symlink():
            return None
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_RECORD_BYTES:
            return None
        # A second name for the file could still be written from outside the store.
        if not _mine_alone(info) or info.st_nlink != 1:
            return None
        return bounded_read_fd(fd, _MAX_RECORD_BYTES + 1).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _read_chats(path: Path) -> tuple[OldEntry, ...] | None:
    """The old chats record's entries: ``()`` when there is none, ``None`` when refused.

    The old build's own reader rules: its one version, the first entry per key, the
    two known modes. An entry is plain only when the record says outright that the
    mode was neither a card's nor inherited.
    """
    if not (path.is_symlink() or path.exists()):
        return ()
    text = _read_owned(path)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != _OLD_CHATS_VERSION:
        return None
    chats = data.get("chats")
    if not isinstance(chats, list):
        return None
    entries: dict[str, OldEntry] = {}
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        key, mode = chat.get("key"), chat.get("mode")
        if not (isinstance(key, str) and key and mode in _MODES) or key in entries:
            continue
        plain = chat.get("card_scoped") is False and chat.get("inherited") is False
        entries[key] = OldEntry(key, mode, plain)
    return tuple(entries.values())


def _yolo_was_live(path: Path) -> bool:
    """Whether the old record names an ad-hoc auto-approve grant that had not ended."""
    text = _read_owned(path)
    if text is None:
        return False
    try:
        record = json.loads(text)
        if not isinstance(record, dict):
            return False
        source = record.get("source")
        if not isinstance(source, str) or not source or source in _REARMED_SOURCES:
            return False
        if record.get("permanent") is True:
            return True
        return float(record.get("expires_at") or 0.0) > time.time()
    except (ValueError, TypeError):
        return False


def _present(path: Path) -> bool:
    return path.is_symlink() or path.exists()


def _owe_note(store: Path | None, reason: str, *leftovers: Path) -> None:
    """Remove *leftovers* unread and owe the person the not-carried note.

    The note is owed through :data:`NOTE_FILE` inside the store, so a start with no
    dashboard hands it to the next one that has it, and in this process as well, for
    a store that cannot be written.
    """
    global _note_owed
    for path in leftovers:
        _discard(path)
    _note_owed = True
    if store is not None:
        try:
            (store / NOTE_FILE).touch(mode=0o600)
        except OSError:
            logger.warning("kept trust carry: could not record the owed note", exc_info=True)
    _audit("kept_trust_carry:failed", "denied", f"reason:{reason}")


def _write_mark(store: Path) -> bool:
    """Write the mark and make it durable. Returns whether it is durable.

    A mark that could not be written whole is still left as an empty file when the
    disk takes one: its presence alone is what a later start reads.
    """
    mark = store / MARK_FILE
    try:
        atomic_write(mark, json.dumps({"version": 1}), mode=0o600, fsync=True)
        # Not best effort: the one shot rests on this mark surviving a power loss.
        fsync_dir(store)
        return True
    except Exception:
        logger.warning("kept trust carry: could not write the mark", exc_info=True)
    try:
        os.close(os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600))
    except OSError:
        logger.warning("kept trust carry: no mark could be left", exc_info=True)
    return False


def _locked(store: Path) -> int | None:
    """An exclusive lock on *store*, so two starts at once take their turns. Best effort."""
    try:
        import fcntl

        fd = os.open(store, os.O_RDONLY)
    except (ImportError, OSError):
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        pass
    return fd


def _gate() -> None:
    old = config_dir() / OLD_LEAF
    store = kept_grants._ensure_dir()
    if store is None:
        # No store to mark or to move into: nothing an earlier build left is read.
        if _present(old):
            _owe_note(None, "no_store", old)
        return
    lock = _locked(store)
    try:
        _gate_locked(store, old)
    finally:
        if lock is not None:
            os.close(lock)


def _gate_locked(store: Path, old: Path) -> None:
    inside, reading = store / CARRY_LEAF, store / READ_LEAF
    stopped = _present(store / kept_grants.USER_STOP_FILE)
    held = set(os.listdir(store)) - {kept_grants.USER_STOP_FILE}
    if held:
        # This build has started on this data home before, so the old directory
        # has been open to its agents: nothing found there now is the person's.
        if _present(old):
            _audit("kept_trust_carry:removed_unread", "disabled", "reason:already_started")
            _owe_note(store, "old_store_after_first_start", old)
        if stopped and (_present(inside) or _present(reading)):
            # A stop the person chose ended the modes a start had moved in unread.
            _discard(inside)
            _discard(reading)
            _audit("kept_trust_carry:cleared", "disabled", "reason:user_stop")
        return
    # The first start of this build here. The mark first, durable before anything
    # else: there is no second try.
    if not _write_mark(store):
        if _present(old):
            _owe_note(store, "mark_not_written", old)
        return
    if not _present(old):
        return
    info = os.lstat(old)
    if not stat.S_ISDIR(info.st_mode) or not _mine_alone(info):
        _owe_note(store, "old_store_not_mine", old)
        return
    # Inside the hidden store from here on: no agent can reach it.
    os.rename(old, inside)
    moved = os.lstat(inside)
    if (
        not stat.S_ISDIR(moved.st_mode)
        or not _mine_alone(moved)
        or (moved.st_dev, moved.st_ino) != (info.st_dev, info.st_ino)
    ):
        # What was moved is not the directory that was checked.
        _owe_note(store, "old_store_swapped", inside, old)
        return
    fsync_dir(store, best_effort=True)
    if stopped or _present(inside / _OLD_STOP):
        # The person stopped Kiro Crew on purpose: that ended the modes, as it did.
        _discard(inside)
        _audit("kept_trust_carry:cleared", "disabled", "reason:user_stop")


def gate() -> None:
    """Mark this data home and move the earlier build's directory out of reach.

    Every process of this build runs it before it starts its first agent: the
    gateway once it holds the single-instance lock, each agent-bearing command, and
    every agent session spawn. Once per process image. MAY BLOCK. Never raises: an
    error removes the old directory unread and owes the not-carried note.
    """
    global _gated
    with _lock:
        if _gated:
            return
        _gated = True
        try:
            _gate()
        except Exception:
            logger.warning("kept trust carry: the gate failed", exc_info=True)
            store = kept_grants.kept_dir()
            _owe_note(
                store if store.is_dir() and not store.is_symlink() else None,
                "error",
                config_dir() / OLD_LEAF,
                store / CARRY_LEAF,
            )


def _take() -> Carry:
    store = kept_grants.kept_dir()
    if store.is_symlink() or not store.is_dir():
        return Carry(failed=_note_owed)
    inside, reading = store / CARRY_LEAF, store / READ_LEAF
    owed = _note_owed or _present(store / NOTE_FILE)
    if _present(reading):
        # A start died after it began to read: what it read is not read again.
        _discard(reading)
        _audit("kept_trust_carry:failed", "denied", "reason:interrupted")
        owed = True
    if not _present(inside):
        return Carry(failed=owed, moved=owed)
    # The one read. Renamed first, so a start that dies from here on is seen.
    os.rename(inside, reading)
    fsync_dir(store, best_effort=True)
    if kept_grants.boot_verdict() == kept_grants.VERDICT_USER_STOP or _present(reading / _OLD_STOP):
        # The person stopped Kiro Crew on purpose: that ended the modes, as it did.
        _discard(reading)
        _audit("kept_trust_carry:cleared", "disabled", "reason:user_stop")
        return Carry(failed=owed, moved=owed)
    yolo = _yolo_was_live(reading / _OLD_YOLO)
    entries = _read_chats(reading / _OLD_CHATS)
    if entries is None:
        _audit("kept_trust_carry:failed", "denied", "reason:record_refused")
        return Carry(yolo=yolo, failed=True, moved=True)
    return Carry(entries=entries, yolo=yolo, failed=owed, moved=True)


def take() -> Carry:
    """The earlier build's kept modes, read once from inside the store.

    MAY BLOCK: call it off the event loop, before the open-tab restore starts an
    agent. Runs :func:`gate` first. Never raises: an error restores nothing and
    reads as a failure.
    """
    global _taken
    gate()
    with _lock:
        if _taken is None:
            try:
                _taken = _take()
            except Exception:
                logger.warning("kept trust carry: the carry failed", exc_info=True)
                store = kept_grants.kept_dir()
                _discard(store / CARRY_LEAF)
                _discard(store / READ_LEAF)
                _audit("kept_trust_carry:failed", "denied", "reason:error")
                _taken = Carry(failed=True, moved=True)
        return _taken


def _crewmate_keys(slots: list[Any]) -> set[str]:
    """The keys of *slots* a crewmate owns, or whose owner cannot be read. MAY BLOCK."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
    from kiro_crew.execution_context import read_session_execution

    config = KiroCrewConfig.load()
    keys: set[str] = set()
    for slot in slots:
        try:
            if crewmate_name_for(config, read_session_execution(slot_history_key(slot))):
                keys.add(slot.key)
        except Exception:  # noqa: BLE001 - an unreadable owner is a doubt
            keys.add(slot.key)
    return keys


def _raises_unrecorded_worker(state: Any, slot: Any, entry: OldEntry, old: dict[str, str]) -> bool:
    """Whether restoring *entry* could hand its mode to a worker the old record did not show.

    The restore hands a kept mode down to the chat's inheriting workers. A worker
    below it that does not hold the mode, and that the old record did not list with
    it, would then hold more than it did. Counts every recorded edge, so it errs
    toward the notice.
    """
    from kiro_crew.dashboard.approval_inheritance import is_profile_worker
    from kiro_crew.dashboard.chat_trust_restart import _covers, _held_mode

    by_creator: dict[str, list[Any]] = {}
    for other in list(state._slots.values()):
        creator = str(getattr(other, "_created_by", "") or "")
        if creator and other is not slot:
            by_creator.setdefault(creator, []).append(other)
    seen: set[int] = set()
    frontier = [str(slot.key)]
    while frontier:
        for child in by_creator.get(frontier.pop(), []):
            if id(child) in seen or is_profile_worker(child):
                continue
            seen.add(id(child))
            if not getattr(child, "_posture_inherited", False):
                continue
            if not (
                _covers(_held_mode(child), entry.mode)
                or _covers(old.get(child.key, ""), entry.mode)
            ):
                return True
            frontier.append(str(child.key))
    return False


async def _sort(state: Any, held: tuple[Any, ...], carry: Carry) -> tuple[list[Any], Counter[str]]:
    """Each old entry as the new restore's entry: kept, notice only, or nothing."""
    from kiro_crew.approval_mode_policy import ensure_resolved, verdict_pending
    from kiro_crew.dashboard.chat_trust_restart import HeldMode, _held_mode, _session_of

    # A final policy answer first, off the loop: a ceiling still installing reads as
    # a deny, and an entry sorted under one that never settles is notice only.
    await asyncio.to_thread(ensure_resolved)
    ceiling_final = not verdict_pending()
    known = {h.key for h in held}
    old_modes = {e.key: e.mode for e in carry.entries}
    live: list[tuple[OldEntry, Any]] = []
    counts: Counter[str] = Counter()
    for entry in carry.entries:
        slot = state.get_slot(entry.key)
        if entry.key in known:
            counts["skipped:already_recorded"] += 1
        elif slot is None:
            counts["skipped:not_reopened"] += 1
        elif getattr(slot, "_app", ""):
            counts["skipped:app_chat"] += 1
        elif getattr(slot, "memory_mode", "persistent") != "persistent":
            counts["skipped:not_persistent"] += 1
        elif _held_mode(slot) or getattr(slot, "_trust_scope", ""):
            # Something already gave this chat a posture; a carry never replaces one.
            counts["skipped:holds_a_posture"] += 1
        else:
            live.append((entry, slot))
    crewmates = await asyncio.to_thread(_crewmate_keys, [slot for _, slot in live])
    sessions = Counter(_session_of(s) for s in list(state._slots.values()))
    out: list[Any] = []
    for entry, slot in live:
        session = _session_of(slot)
        if not entry.plain:
            doubt = "card_or_inherited"
        elif not ceiling_final:
            doubt = "ceiling_not_final"
        elif entry.key in crewmates:
            doubt = "crewmate_chat"
        elif not session or sessions[session] != 1:
            doubt = "shared_session"
        elif _raises_unrecorded_worker(state, slot, entry, old_modes):
            doubt = "unrecorded_worker"
        else:
            doubt = ""
        if doubt:
            counts[f"notice_only:{doubt}"] += 1
            out.append(HeldMode(entry.key, entry.mode))
        else:
            counts["carried"] += 1
            out.append(HeldMode(entry.key, entry.mode, session, True))
    return out, counts


def _retire(counts: Counter[str], outcome: str) -> None:
    """Remove the old directory for good and write the carry's one audit line."""
    store = kept_grants.kept_dir()
    _discard(store / READ_LEAF)
    _discard(store / NOTE_FILE)
    carried = counts.pop("carried", 0)
    notice = sum(n for k, n in counts.items() if k.startswith("notice_only:"))
    skipped = sum(n for k, n in counts.items() if k.startswith("skipped:"))
    reasons = ", ".join(f"{k}:{n}" for k, n in sorted(counts.items()))
    summary = f"carried:{carried}, notice_only:{notice}, skipped:{skipped}"
    _audit("kept_trust_carry:imported", outcome, f"{summary}, {reasons}" if reasons else summary)


async def resolve(state: Any, held: tuple[Any, ...], carry: Carry) -> tuple[Any, ...]:
    """*held* plus the carried chats, for ``chat_trust_restart.restore_or_report``.

    Run on the loop after the open-tab restore. An error while sorting turns every
    entry into notice only. Hands the entries on once. The old directory stays in
    the store until :func:`settle`. Never raises.
    """
    global _taken, _resolved
    if not (carry.entries or carry.failed or carry.yolo or carry.moved):
        return held
    extra: list[Any] = []
    counts: Counter[str] = Counter()
    failed = carry.failed
    try:
        try:
            extra, counts = await _sort(state, held, carry)
        except Exception:
            logger.warning("kept trust carry: could not sort the old entries", exc_info=True)
            from kiro_crew.dashboard.chat_trust_restart import HeldMode

            known = {h.key for h in held}
            extra = [HeldMode(e.key, e.mode) for e in carry.entries if e.key not in known]
            counts = Counter({"notice_only:error": len(extra)})
            failed = True
        if failed:
            state.notify("safety", FAILED_TITLE, FAILED_BODY)
        with _lock:
            _taken = Carry()
            _resolved = (counts, tuple(e for e in extra if e.keep), failed)
    except Exception:
        logger.warning("kept trust carry: could not finish the carry", exc_info=True)
    return held + tuple(extra)


def _recorded(state: Any, kept: tuple[Any, ...]) -> bool:
    """Whether the signed record holds every chat of *kept* that has its mode back. MAY BLOCK."""
    from kiro_crew.dashboard import chat_trust_restart

    back = {
        e.key: e.mode
        for e in kept
        if (slot := state.get_slot(e.key)) is not None
        and chat_trust_restart._held_mode(slot) == e.mode
    }
    if not back:
        return True
    chat_trust_restart.record(state)
    body = kept_grants.read_record(kept_grants.CHATS_RECORD, chat_trust_restart._RECORD_KIND)
    chats = body.get("chats") if isinstance(body, dict) else None
    written = {
        c.get("key"): c.get("mode") for c in chats or [] if isinstance(c, dict) and c.get("keep")
    }
    return all(written.get(key) == mode for key, mode in back.items())


async def settle(state: Any) -> None:
    """Retire the old directory, once the restore has returned and its record is written.

    Run after ``chat_trust_restart.restore_or_report``. The old directory leaves the
    store only when the signed record holds every carried chat that got its mode
    back. Until then it stays, so a start that dies first, or a record that could
    not be written, has the next start post the not-carried note. Never raises.
    """
    global _resolved
    with _lock:
        resolved, _resolved = _resolved, None
    if resolved is None:
        return
    counts, kept, failed = resolved
    try:
        if not await asyncio.to_thread(_recorded, state, kept):
            _audit("kept_trust_carry:not_retired", "denied", "reason:record_not_written")
            return
        await asyncio.to_thread(_retire, counts, "denied" if failed else "recorded")
    except Exception:
        logger.warning("kept trust carry: could not settle the carry", exc_info=True)


async def report_yolo(state: Any) -> None:
    """One note when the earlier build's auto-approve grant was live. Grants nothing.

    Withheld while auto-approve is on now (a declared grant this start armed again).
    Never raises.
    """
    try:
        from kiro_crew.safety_override import safety_override

        carry = await asyncio.to_thread(take)
        if carry.yolo and not safety_override().is_active():
            state.notify("safety", YOLO_TITLE, YOLO_BODY)
    except Exception:
        logger.warning("kept trust carry: could not report the old grant", exc_info=True)


def _reset_for_tests() -> None:
    """Forget what this process did, so the next call is a new process image's."""
    global _taken, _gated, _note_owed, _resolved
    with _lock:
        _taken = None
        _gated = False
        _note_owed = False
        _resolved = None
