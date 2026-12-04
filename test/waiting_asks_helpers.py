"""A made-up store of waiting asks on disk, and the reader pointed at it.

The file has the two views an app's store offers the gateway
(``dashboard/waiting_asks_store.py``), over two plain tables a test writes with
its own short-lived connections. :meth:`Store.read` is one check of the reader,
run on the test's own thread: no timer, no owner thread, no clock.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from kiro_crew.dashboard import needs_you, waiting_asks_store
from kiro_crew.dashboard.waiting_asks_store import Declared, StoreReader

CHATS_VIEW = "door_chats_v1"
WAITING_VIEW = "door_waiting_v1"
QUIET_ROUTE = "quiet"
APP = "asks-fixture"

_SCHEMA = f"""
CREATE TABLE chats (key TEXT PRIMARY KEY, through_at REAL, seen_at REAL, quiet_at REAL);
CREATE TABLE questions (
    key TEXT, label TEXT, epoch INTEGER, status TEXT, asked_at REAL, expires_at REAL,
    line TEXT, crew_mid TEXT, crew_ts TEXT, reply_ts TEXT, turn_by_person INTEGER,
    asks_owner INTEGER
);
CREATE VIEW {CHATS_VIEW} AS SELECT key, through_at, seen_at, quiet_at FROM chats;
CREATE VIEW {WAITING_VIEW} AS SELECT key, label, epoch, status, asked_at, expires_at, line,
    crew_mid, crew_ts, reply_ts, turn_by_person, asks_owner FROM questions;
"""


class Store:
    """One store file under *root*, and a reader that finds it declared by one app."""

    def __init__(self, root: Path) -> None:
        folder = root / "asks-app"
        folder.mkdir()
        self.path = folder / "store.db"
        self.data_home = root / "crew-home"
        self.data_home.mkdir()
        self.declared: list[Declared] = [self.declaration()]
        self.now = 0.0
        self.reader = StoreReader(
            declared=lambda: list(self.declared),
            data_home=lambda: str(self.data_home),
            monotonic=lambda: self.now,
        )
        self.create()

    def declaration(self, **changes: Any) -> Declared:
        base = Declared(APP, str(self.path), 1, CHATS_VIEW, WAITING_VIEW, QUIET_ROUTE)
        return base._replace(**changes)

    def create(self) -> None:
        self.run_script(_SCHEMA)

    def run_script(self, script: str) -> None:
        conn = sqlite3.connect(self.path)
        try:
            conn.executescript(script)
            conn.commit()
        finally:
            conn.close()

    def run(self, sql: str, *args: Any) -> None:
        conn = sqlite3.connect(self.path)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def chat(
        self,
        key: str,
        through_at: float | None,
        quiet_at: float | None = None,
        *,
        seen_at: float | None = None,
    ) -> None:
        """The chat's row; its writer's ``seen_at`` is *through_at* unless one is given."""
        self.run(
            "INSERT OR REPLACE INTO chats (key, through_at, seen_at, quiet_at) VALUES (?, ?, ?, ?)",
            key,
            through_at,
            through_at if seen_at is None else seen_at,
            quiet_at,
        )

    def ask(
        self,
        key: str,
        label: str,
        asked_at: float | None,
        *,
        status: str = "waiting",
        epoch: int = 1,
        line: str | None = None,
        crew_mid: str | None = None,
        expires_at: float | None = None,
        asks_owner: int | None = 0,
    ) -> None:
        self.run(
            "INSERT INTO questions (key, label, epoch, status, asked_at, expires_at, line, "
            "crew_mid, turn_by_person, asks_owner) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            key,
            label,
            epoch,
            status,
            asked_at,
            expires_at,
            f"[{label}] Is {label} right?" if line is None else line,
            crew_mid,
            asks_owner,
        )

    def set_status(self, key: str, label: str, status: str) -> None:
        self.run("UPDATE questions SET status = ? WHERE key = ? AND label = ?", status, key, label)

    def read(self) -> bool:
        """One check of the reader; whether the snapshot changed."""
        return self.reader.check_once()

    def close(self) -> None:
        self.reader.close()
        waiting_asks_store._publish(waiting_asks_store.EMPTY)
        waiting_asks_store._trust_again()
        needs_you._behind.clear()
