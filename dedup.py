"""SQLite-backed dedup store so entries are only posted once.

The key is the entry guid alone: a feed that moves to a new URL keeps its
history, instead of reposting everything under the new feed_url.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

DB_PATH = "state.db"

_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posted (
    guid      TEXT NOT NULL PRIMARY KEY,
    feed_url  TEXT NOT NULL,
    posted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posted_feed ON posted (feed_url);
"""

# Databases written before the key change used PRIMARY KEY (guid, feed_url).
# Rebuild once, keeping the first marker per guid.
_MIGRATE = """
ALTER TABLE posted RENAME TO posted_old;
CREATE TABLE posted (
    guid      TEXT NOT NULL PRIMARY KEY,
    feed_url  TEXT NOT NULL,
    posted_at TEXT NOT NULL
);
INSERT OR IGNORE INTO posted (guid, feed_url, posted_at)
    SELECT guid, feed_url, posted_at FROM posted_old;
DROP TABLE posted_old;
CREATE INDEX IF NOT EXISTS idx_posted_feed ON posted (feed_url);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def _db(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = sqlite3.connect(db_path or DB_PATH)
        try:
            conn.executescript(_SCHEMA)
            _migrate(conn)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    cols = conn.execute("PRAGMA table_info(posted)").fetchall()
    pk = [row[1] for row in sorted(cols, key=lambda r: r[5]) if row[5]]
    if pk != ["guid"]:
        conn.executescript(_MIGRATE)


def posted_guids(db_path: str | None = None) -> set[str]:
    """All guids already recorded, in one query."""
    with _db(db_path) as conn:
        return {row[0] for row in conn.execute("SELECT guid FROM posted")}


def mark_posted(guid: str, feed_url: str, db_path: str | None = None) -> None:
    with _db(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO posted (guid, feed_url, posted_at) VALUES (?, ?, ?)",
            (guid, feed_url, _now()),
        )


def mark_posted_many(items: list[tuple[str, str]], db_path: str | None = None) -> None:
    with _db(db_path) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO posted (guid, feed_url, posted_at) VALUES (?, ?, ?)",
            [(guid, feed_url, _now()) for guid, feed_url in items],
        )


def count(db_path: str | None = None) -> int:
    with _db(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM posted").fetchone()[0]


def prune(db_path: str | None = None, keep_days: int = 365) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()
    with _db(db_path) as conn:
        cur = conn.execute("DELETE FROM posted WHERE posted_at < ?", (cutoff,))
        return cur.rowcount


def count_for_feed(feed_url: str, db_path: str | None = None) -> int:
    with _db(db_path) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM posted WHERE feed_url = ?", (feed_url,)
        ).fetchone()[0]


def oldest_date(db_path: str | None = None) -> str | None:
    with _db(db_path) as conn:
        return conn.execute("SELECT MIN(posted_at) FROM posted").fetchone()[0]
