"""Which model answered a chat's request when it was passed on to another one.

A program between a chat's backend and the model service may pass a request the
chat's model could not answer to another model, and write each hand-over to a
routing record: a JSON-lines file, one row per event. Crew reads it only when
``dashboard.routing_record`` names it (off by default; no default path) and only
the rows it needs:

- ``kind``: ``reroute`` or ``sticky`` is a hand-over (a hop); ``route_refused``
  or ``route_error`` says the model it names could not answer either (an
  ending). Every other kind is passed over.
- ``session``: the first eight characters of the backend session id.
- ``to_model``: the model the request was handed to, or the one that failed.
- ``ts``: ``%Y-%m-%dT%H:%M:%S%z``, with or without a fraction of a second.
- ``phase``: a row with ``after_content`` was written after the answer began
  and is passed over.

The answer for a conversation is its newest hop that no later ending of the same
model used up, among the rows of the last hour (:data:`ROUTING_RECORD_SHOWN_SECS`).
The slot keeps it for that hour (``model_answered_by``) and the footer of the turn
it was handed over in names it. The model's name is untrusted text: only a short,
printable string is kept, and it is shown, never handed to a model.

Each turn's end reads only the bytes written since the last read, at most
:data:`READ_CAP_BYTES` (the newest), whole lines only. A record moved aside to
``<path>.1`` is finished from the kept offset before the new one is read from its
start; a record cut short is read again from its start. Never raises into a turn.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import stat
import time
from dataclasses import dataclass
from typing import Any

from kiro_crew.bounded_read import bounded_read_fd

logger = logging.getLogger(__name__)

ROUTING_RECORD_SHOWN_SECS = 3600
SESSION_PREFIX_LEN = 8
READ_CAP_BYTES = 512 * 1024
MAX_MODEL_NAME_LEN = 256
_MAX_ROWS_PER_SESSION = 256
_MAX_SESSIONS = 1024
_HOP_KINDS = frozenset({"reroute", "sticky"})
_END_KINDS = frozenset({"route_refused", "route_error"})
# A line naming none of the kinds read is skipped before it is parsed.
_KIND_MARKS = (b"reroute", b"sticky", b"route_refused", b"route_error")
_TS_FORMATS = ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z")
_ROTATED_SUFFIX = ".1"

# The one clock this module reads; a test patches this binding.
_wall = time.time


@dataclass(frozen=True)
class _Row:
    hop: bool
    model: str  # pairs a hop with an ending
    name: str  # the name shown, or "" when it is unfit to show
    ts: int


def _shown_name(value: Any) -> str:
    """*value* as a name fit to show, or ``""``."""
    if not isinstance(value, str):
        return ""
    name = value.strip()
    if not name or len(name) > MAX_MODEL_NAME_LEN or not name.isprintable():
        return ""
    return name


def _parse_ts(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    for fmt in _TS_FORMATS:
        try:
            return int(datetime.datetime.strptime(value, fmt).timestamp())
        except ValueError:
            continue
    return None


def _parse(line: bytes) -> tuple[str, _Row] | None:
    """One line of the record as ``(session, row)``, or ``None`` when it is passed over."""
    if not any(mark in line for mark in _KIND_MARKS):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    kind = obj.get("kind")
    if not isinstance(kind, str) or (kind not in _HOP_KINDS and kind not in _END_KINDS):
        return None
    session = obj.get("session")
    if not isinstance(session, str) or len(session) != SESSION_PREFIX_LEN:
        return None
    if obj.get("phase") == "after_content":
        return None
    ts = _parse_ts(obj.get("ts"))
    if ts is None:
        return None
    raw = obj.get("to_model")
    model = raw if isinstance(raw, str) else repr(raw)
    return session, _Row(kind in _HOP_KINDS, model, _shown_name(raw), ts)


class RoutingRecordReader:
    """The rows of the last hour of one record, read a little at a time."""

    def __init__(self) -> None:
        self._reset("")

    def _reset(self, path: str) -> None:
        self._path = path
        self._key: tuple[int, int] | None = None  # (device, inode) of the file read
        self._offset = 0
        self._carry = b""  # a last line not yet whole
        self._rows: dict[str, list[_Row]] = {}

    def read_new(self, path: str, now: float) -> None:
        """Read what was written to *path* since the last call."""
        if path != self._path:
            self._reset(path)
        if self._key is not None:
            try:
                st = os.stat(path)
                moved = (st.st_dev, st.st_ino) != self._key
            except OSError:
                moved = True
            if moved:
                # Finish the file read so far where the writer moved it, if it is there.
                self._take(path + _ROTATED_SUFFIX, self._key, self._offset)
                self._key, self._offset, self._carry = None, 0, b""
        self._take(path, self._key, self._offset, first=self._key is None)
        self._prune(now)

    def _take(
        self, path: str, expect: tuple[int, int] | None, start: int, first: bool = False
    ) -> None:
        """Read *path* from *start* to its end, at most the cap; keep the rows.

        A line that cannot be read as a row is passed over, and the offset still
        moves past it, so the rows after it are read and it is never read again.
        """
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            return
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return
            key = (st.st_dev, st.st_ino)
            if expect is not None and key != expect:
                return
            size = st.st_size
            if not first and size < start:
                start, self._carry = 0, b""  # cut short: read it again
            aligned = True
            if first:
                start = 0
            if size - start > READ_CAP_BYTES:
                # Too much since the last read: keep the newest bytes, whole lines.
                start, aligned, self._carry = size - READ_CAP_BYTES, False, b""
            if start > 0 and not aligned:
                # Read one byte before: the line it ends tells whether *start* is a line start.
                os.lseek(fd, start - 1, os.SEEK_SET)
                data = bounded_read_fd(fd, size - start + 1)
                data = data[data.find(b"\n") + 1 :] if b"\n" in data else b""
            else:
                os.lseek(fd, start, os.SEEK_SET)
                data = self._carry + bounded_read_fd(fd, size - start)
            cut = data.rfind(b"\n")
            whole, self._carry = (data[: cut + 1], data[cut + 1 :]) if cut >= 0 else (b"", data)
            for line in whole.splitlines():
                try:
                    parsed = _parse(line)
                except Exception:  # noqa: BLE001 - one bad line is passed over, never re-read
                    continue
                if parsed is not None:
                    self._rows.setdefault(parsed[0], []).append(parsed[1])
            self._key, self._offset = key, size
        finally:
            os.close(fd)

    def _prune(self, now: float) -> None:
        for session in list(self._rows):
            rows = [r for r in self._rows[session] if now - r.ts < ROUTING_RECORD_SHOWN_SECS]
            if rows:
                self._rows[session] = rows[-_MAX_ROWS_PER_SESSION:]
            else:
                del self._rows[session]
        if len(self._rows) > _MAX_SESSIONS:
            newest = sorted(self._rows, key=lambda s: self._rows[s][-1].ts)
            for session in newest[: len(self._rows) - _MAX_SESSIONS]:
                del self._rows[session]

    def answered_by(self, session: str, now: float) -> tuple[str, int] | None:
        """The model that last answered a request of *session*, and when it was handed over."""
        endings: dict[str, int] = {}
        for row in reversed(self._rows.get(session, ())):
            if now - row.ts >= ROUTING_RECORD_SHOWN_SECS:
                break
            if not row.hop:
                endings[row.model] = endings.get(row.model, 0) + 1
            elif endings.get(row.model, 0):
                endings[row.model] -= 1
            else:
                return (row.name, row.ts) if row.name else None
        return None


_READER = RoutingRecordReader()


def _record_path() -> str:
    """The record's absolute path from the setting, or ``""`` (off)."""
    from kiro_crew.config import live

    cfg = live.snapshot()
    raw = getattr(getattr(cfg, "dashboard", None), "routing_record", "")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    path = os.path.expanduser(raw.strip())
    return path if os.path.isabs(path) else ""


def _stamp(state: Any, slot: Any, name: str, at: float) -> None:
    """Keep *name* and *at* on the slot; push the slot list only when they changed."""
    if (getattr(slot, "_answered_by_model", ""), getattr(slot, "_answered_by_at", 0.0)) == (
        name,
        at,
    ):
        return
    slot._answered_by_model, slot._answered_by_at = name, at
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        push()


def note_turn_answer(state: Any, slot: Any, client: Any, *, turn_started_at: float) -> str:
    """Read the record at a turn's end; return the model that answered this turn, or ``""``.

    The slot keeps the conversation's latest answer from another model for the hour,
    whichever turn it was handed over in; the return value names it only when it was
    handed over in this turn (from *turn_started_at*, in whole seconds). Never raises.
    """
    try:
        path = _record_path()
        if not path:
            _stamp(state, slot, "", 0.0)
            return ""
        # Imported here: the dashboard's boot path must not load the crew-log package.
        from kiro_crew.crew_log.emit_state import session_id_of

        session = session_id_of(client)
        if not session:
            return ""
        now = _wall()
        _READER.read_new(path, now)
        found = _READER.answered_by(session[:SESSION_PREFIX_LEN], now)
        name, at = (found[0], float(found[1])) if found else ("", 0.0)
        _stamp(state, slot, name, at)
        return name if name and at >= int(turn_started_at) else ""
    except Exception:  # noqa: BLE001 - a turn's end must not fail on the record
        logger.warning("routing record: read failed", exc_info=True)
        return ""


def answered_by_projection(slot: Any, now: float | None = None) -> dict[str, Any] | None:
    """``{"model", "at"}`` while the slot's answer from another model is under an hour old."""
    name = getattr(slot, "_answered_by_model", "")
    at = getattr(slot, "_answered_by_at", 0.0)
    if not isinstance(name, str) or not name or not at:
        return None
    if (_wall() if now is None else now) - at >= ROUTING_RECORD_SHOWN_SECS:
        return None
    return {"model": name, "at": at}
