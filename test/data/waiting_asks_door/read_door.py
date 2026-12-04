"""Read the store's door, read contract 1, as a second process: the recipe, in Python's standard
library (3.9 and later). The contract itself is the store's read contract, number 1.

    python3 read_door.py <store file>      one JSON line: {chat key: [its waiting questions]}, or null

The recipe: a read-only open (mode=ro) by a URI, a busy timeout, ONE short read transaction over both views,
the connection closed at once. No write of any kind, no checkpoint, no PRAGMA that sets anything, no
connection kept between reads, columns named (never SELECT *). Every value is untrusted free text.
"""

import json
import sqlite3
import sys
import urllib.request

CONTRACT = 1  # the "_v1" of the views' names
BUSY_MS = 2000  # as long as the store's own writers wait for each other

CHATS = "SELECT key, through_at, seen_at, quiet_at FROM door_chats_v1"
# Every question of a shown chat is in door_waiting_v1 whatever its status: a reader that wants the waiting
# ones says so. Its rows of a chat door_chats_v1 does not show (a terminal session's) are left out by the join.
WAITING = (
    "SELECT w.key, w.epoch, w.label, w.asked_at, w.line, w.reply_ts, w.crew_mid, w.crew_ts,"
    " w.turn_by_person, w.asks_owner"
    " FROM door_waiting_v1 w JOIN door_chats_v1 c ON c.key = w.key"
    " WHERE w.status = 'waiting' ORDER BY w.key, w.asked_at, w.epoch, w.label"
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
    """{chat key: {"through_at", "seen_at", "quiet_at", "waiting": [rows]}} for every chat door_chats_v1 shows,
    or None when the store gives no answer now (no file, busy past the timeout, no door of this number, not a
    database): the caller keeps its own rule of today for that read, and tries again at its next one.
    """
    try:
        con = sqlite3.connect(
            "file:%s?mode=ro" % urllib.request.pathname2url(path),
            uri=True,
            timeout=BUSY_MS / 1000.0,  # flake-ok: the store's busy wait, not a test wait
            isolation_level=None,
        )
    except sqlite3.Error:
        return None
    try:
        con.execute("BEGIN")  # one snapshot for both views; ended below, in this same call
        chats = con.execute(CHATS).fetchall()
        rows = con.execute(WAITING).fetchall()
        con.execute("COMMIT")
    except sqlite3.Error:
        return None
    finally:
        con.close()
    out = {
        key: {"through_at": through, "seen_at": seen, "quiet_at": quiet, "waiting": []}
        for key, through, seen, quiet in chats
    }
    for r in rows:
        out[r[0]]["waiting"].append(dict(zip(NAMES, r[1:])))
    return out


if __name__ == "__main__":
    print(json.dumps(read(sys.argv[1]), sort_keys=True))
