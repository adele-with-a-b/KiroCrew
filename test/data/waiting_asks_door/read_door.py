"""Read the store's door, read contract 1, as a second process: the recipe, in Python's standard
library (3.9 and later). The contract itself is the store's read contract, number 1.

    python3 read_door.py <store file>      one JSON line: {"state": "read", "chats": {...}},
                                           {"state": "could not open"} or {"state": "other contract", "doors": [...]}

The recipe: a read-only open (mode=ro) by a URI, a busy timeout, ONE short read transaction that checks the
door's number and reads both views, the connection closed at once. No write of any kind, no checkpoint, no
PRAGMA at all, no connection kept between reads (the contract's one exception, ONE kept connection under its
four conditions, is not this recipe), columns named (never SELECT *). Every value is untrusted free text.
Run it on a SQLite that opens a store at rest, as the store's own command's Python (/opt/homebrew/bin/python3)
does: macOS's own SQLite (/usr/bin/python3) refuses this open when no -wal and -shm sit beside the file.
"""

import json
import sqlite3
import sys
import urllib.request

CONTRACT = 1  # the number this reader was written for: the "_v1" of the views' names
BUSY_MS = 2000  # as long as the store's own writers wait for each other

# The three results. They never mean the same: only READ says what the store holds.
READ = "read"  # the store answered: {chat key: ...}; {} = it shows no chat
COULD_NOT_OPEN = (
    "could not open"  # no answer now: no file, the open refused, busy past the timeout, not a
)
# database, or a file with no door view at all (a store being made)
OTHER_CONTRACT = (
    "other contract"  # the file has door views, but not both of CONTRACT: nothing of it read now
)
# Neither latches: a reader asks again at its next read, whatever the last one gave.

VIEWS = ("door_chats_v%d" % CONTRACT, "door_waiting_v%d" % CONTRACT)
# The one read outside the two views: the names of the file's views, to check the door's number first.
DOORS = "SELECT name FROM sqlite_master WHERE type = 'view' AND name LIKE 'door\\_%' ESCAPE '\\'"  # wokeignore:rule=master
CHATS = "SELECT key, through_at, seen_at, quiet_at FROM %s" % VIEWS[0]
# Every question of a shown chat is in door_waiting_v1 whatever its status: a reader that wants the waiting
# ones says so. Its rows of a chat door_chats_v1 does not show (a terminal session's) are left out by the join.
WAITING = (
    "SELECT w.key, w.epoch, w.label, w.asked_at, w.line, w.reply_ts, w.crew_mid, w.crew_ts,"
    " w.turn_by_person, w.asks_owner"
    " FROM %s w JOIN %s c ON c.key = w.key"
    " WHERE w.status = 'waiting' ORDER BY w.key, w.asked_at, w.epoch, w.label"
    % (VIEWS[1], VIEWS[0])
)
NAMES = (
    "epoch",
    "label",
    "asked_at",
    "line",
    "reply_ts",
    "crew_mid",
    "crew_ts",
    "turn_by_person",
    "asks_owner",
)


def read(path):
    """(READ, {chat key: {"through_at", "seen_at", "quiet_at", "waiting": [rows]}}) for every chat
    door_chats_v1 shows; (COULD_NOT_OPEN, None): the store gives no answer now, the caller keeps its own rule
    of today for that read and tries again at its next one, also for a file with no door view at all (the
    writer makes the file first and commits its schema after: a store being made, or made again);
    (OTHER_CONTRACT, [the door views the file has]): door views, but not both of this reader's number, so
    nothing of the file is read at this read. Neither result is kept: the next read asks again."""
    try:
        con = sqlite3.connect(
            "file:%s?mode=ro" % urllib.request.pathname2url(path),
            uri=True,
            timeout=BUSY_MS / 1000.0,  # flake-ok: the store's busy wait, not a test wait
            isolation_level=None,
        )
    except sqlite3.Error:
        return COULD_NOT_OPEN, None
    try:
        con.execute(
            "BEGIN"
        )  # one snapshot for the check and both views; ended below, in this same call
        doors = sorted(name for (name,) in con.execute(DOORS))
        if not set(VIEWS) <= set(doors):
            con.execute("COMMIT")
            return (OTHER_CONTRACT, doors) if doors else (COULD_NOT_OPEN, None)
        chats = con.execute(CHATS).fetchall()
        rows = con.execute(WAITING).fetchall()
        con.execute("COMMIT")
    except sqlite3.Error:
        return COULD_NOT_OPEN, None
    finally:
        con.close()
    out = {
        key: {"through_at": through, "seen_at": seen, "quiet_at": quiet, "waiting": []}
        for key, through, seen, quiet in chats
    }
    for r in rows:
        out[r[0]]["waiting"].append(dict(zip(NAMES, r[1:])))
    return READ, out


if __name__ == "__main__":
    state, value = read(sys.argv[1])
    out = {"state": state}
    if state == READ:
        out["chats"] = value
    elif state == OTHER_CONTRACT:
        out["doors"] = value
    print(json.dumps(out, sort_keys=True))
