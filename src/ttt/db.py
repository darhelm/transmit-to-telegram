"""SQLite persistence (users, settings, job history, pending deletions)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,
    username    TEXT,
    first_name  TEXT,
    lang        TEXT,
    status      TEXT NOT NULL CHECK (status IN ('authorized', 'banned')),
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    chat_id      INTEGER NOT NULL,
    info_hash    TEXT NOT NULL,
    name         TEXT,
    total_bytes  INTEGER,
    state        TEXT NOT NULL,
    down_bps     REAL,
    up_bps       REAL,
    created_at   INTEGER NOT NULL,
    finished_at  INTEGER
);
-- delete_at NULL = registered but not scheduled yet (job still running)
CREATE TABLE IF NOT EXISTS cleanup (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    grp       TEXT NOT NULL,
    chat_id   INTEGER,
    msg_id    INTEGER,
    path      TEXT,
    delete_at REAL
);
CREATE INDEX IF NOT EXISTS cleanup_due ON cleanup (delete_at);
CREATE INDEX IF NOT EXISTS cleanup_grp ON cleanup (grp);
CREATE TABLE IF NOT EXISTS history_downloads (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    job_id      INTEGER,
    name        TEXT,
    size        INTEGER,
    info_hash   TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('magnet', 'torrent')),
    source_text TEXT,
    source_blob BLOB,
    outcome     TEXT NOT NULL DEFAULT 'running'
);
CREATE INDEX IF NOT EXISTS history_downloads_user ON history_downloads (user_id, id);
CREATE TABLE IF NOT EXISTS history_searches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    category   TEXT NOT NULL,
    query      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_searches_user ON history_searches (user_id, id);
"""

AUTHORIZED = "authorized"
BANNED = "banned"
ACTIVE_JOB_STATES = ("checking", "awaiting", "queued", "downloading", "uploading")


@dataclass(frozen=True)
class User:
    id: int
    username: str | None
    first_name: str | None
    lang: str | None
    status: str


@dataclass(frozen=True)
class CleanupRow:
    id: int
    grp: str
    chat_id: int | None
    msg_id: int | None
    path: str | None


@dataclass(frozen=True)
class DownloadEntry:
    id: int
    user_id: int
    created_at: int
    job_id: int | None
    name: str | None
    size: int | None
    info_hash: str
    source_kind: str
    source_text: str | None
    source_blob: bytes | None
    outcome: str


@dataclass(frozen=True)
class SearchEntry:
    id: int
    user_id: int
    created_at: int
    category: str
    query: str


_ENTRY_COLS = ("id, user_id, created_at, job_id, name, size, info_hash, source_kind, "
               "source_text, {blob}, outcome")


class Database:
    def __init__(self, path: Path):
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._path)
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "database not open"
        return self._conn

    async def _write(self, sql: str, params: tuple = ()) -> aiosqlite.Cursor:
        cur = await self.conn.execute(sql, params)
        await self.conn.commit()
        return cur

    # --- users ---

    async def get_user(self, user_id: int) -> User | None:
        async with self.conn.execute(
            "SELECT id, username, first_name, lang, status FROM users WHERE id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        return User(*row) if row else None

    async def set_status(self, user_id: int, status: str, username: str | None = None,
                         first_name: str | None = None) -> None:
        await self._write(
            """INSERT INTO users (id, username, first_name, status, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (id) DO UPDATE SET
                 status = excluded.status,
                 username = COALESCE(excluded.username, users.username),
                 first_name = COALESCE(excluded.first_name, users.first_name)""",
            (user_id, username, first_name, status, int(time.time())),
        )

    async def update_names(self, user_id: int, username: str | None,
                           first_name: str | None) -> None:
        await self._write(
            "UPDATE users SET username = ?, first_name = ? WHERE id = ?",
            (username, first_name, user_id),
        )

    async def set_lang(self, user_id: int, lang: str) -> None:
        await self._write("UPDATE users SET lang = ? WHERE id = ?", (lang, user_id))

    async def delete_user(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))
        await self.conn.execute("DELETE FROM history_searches WHERE user_id = ?", (user_id,))
        await self._write("DELETE FROM users WHERE id = ?", (user_id,))

    async def list_users(self, offset: int, limit: int) -> list[User]:
        async with self.conn.execute(
            """SELECT id, username, first_name, lang, status FROM users
               ORDER BY created_at DESC, id LIMIT ? OFFSET ?""",
            (limit, offset),
        ) as cur:
            return [User(*row) async for row in cur]

    async def count_users(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) FROM users") as cur:
            (count,) = await cur.fetchone()
        return count

    # --- settings ---

    async def get_setting(self, key: str) -> str | None:
        async with self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await self._write(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    async def delete_setting(self, key: str) -> None:
        await self._write("DELETE FROM settings WHERE key = ?", (key,))

    # --- jobs ---

    async def create_job(self, user_id: int, chat_id: int, info_hash: str, state: str) -> int:
        cur = await self._write(
            "INSERT INTO jobs (user_id, chat_id, info_hash, state, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, chat_id, info_hash, state, int(time.time())),
        )
        return cur.lastrowid

    async def update_job(self, job_id: int, **fields) -> None:
        allowed = {"name", "total_bytes", "state", "down_bps", "up_bps", "finished_at"}
        if not fields or not set(fields) <= allowed:
            raise ValueError(f"bad job fields: {fields}")
        # Column names come only from the allow-list above; values are bound parameters.
        cols = ", ".join(f"{column} = ?" for column in fields)
        await self._write(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))

    async def average_speeds(self, sample: int = 5) -> tuple[float | None, float | None]:
        async with self.conn.execute(
            """SELECT AVG(down_bps), AVG(up_bps) FROM (
                 SELECT down_bps, up_bps FROM jobs
                 WHERE state = 'done' AND down_bps > 0 AND up_bps > 0
                 ORDER BY id DESC LIMIT ?)""",
            (sample,),
        ) as cur:
            row = await cur.fetchone()
        return (row[0], row[1]) if row else (None, None)

    async def job_info_hash(self, job_id: int) -> str | None:
        async with self.conn.execute("SELECT info_hash FROM jobs WHERE id = ?", (job_id,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else None

    async def cleanup_paths(self) -> set[str]:
        """Paths still waiting in the delete schedule."""
        async with self.conn.execute("SELECT path FROM cleanup WHERE path IS NOT NULL") as cur:
            return {row[0] async for row in cur}

    async def fail_unfinished_jobs(self) -> list[tuple[int, int, int]]:
        """Mark jobs interrupted by a restart as failed. Returns (job_id, user_id, chat_id)."""
        marks = ",".join("?" * len(ACTIVE_JOB_STATES))
        async with self.conn.execute(
            f"SELECT id, user_id, chat_id FROM jobs WHERE state IN ({marks})", ACTIVE_JOB_STATES
        ) as cur:
            rows = [tuple(r) async for r in cur]
        await self._write(
            f"UPDATE jobs SET state = 'failed', finished_at = ? WHERE state IN ({marks})",
            (int(time.time()), *ACTIVE_JOB_STATES),
        )
        return rows

    # --- cleanup ---

    async def add_cleanup(self, grp: str, *, chat_id: int | None = None, msg_id: int | None = None,
                          path: str | None = None, delete_at: float | None = None) -> None:
        await self._write(
            "INSERT INTO cleanup (grp, chat_id, msg_id, path, delete_at) VALUES (?, ?, ?, ?, ?)",
            (grp, chat_id, msg_id, path, delete_at),
        )

    async def schedule_group(self, grp: str, delete_at: float) -> None:
        await self._write("UPDATE cleanup SET delete_at = ? WHERE grp = ?", (delete_at, grp))

    async def schedule_unscheduled(self, delete_at: float) -> None:
        await self._write("UPDATE cleanup SET delete_at = ? WHERE delete_at IS NULL", (delete_at,))

    async def due_cleanup(self, now: float) -> list[CleanupRow]:
        async with self.conn.execute(
            "SELECT id, grp, chat_id, msg_id, path FROM cleanup "
            "WHERE delete_at IS NOT NULL AND delete_at <= ?",
            (now,),
        ) as cur:
            return [CleanupRow(*row) async for row in cur]

    async def remove_cleanup(self, ids: list[int]) -> None:
        if ids:
            marks = ",".join("?" * len(ids))
            await self._write(f"DELETE FROM cleanup WHERE id IN ({marks})", tuple(ids))

    async def forget_message(self, chat_id: int, msg_id: int) -> None:
        await self._write(
            "DELETE FROM cleanup WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id)
        )

    async def drop_group(self, grp: str) -> None:
        await self._write("DELETE FROM cleanup WHERE grp = ?", (grp,))

    async def group_exists(self, grp: str) -> bool:
        async with self.conn.execute("SELECT 1 FROM cleanup WHERE grp = ? LIMIT 1", (grp,)) as cur:
            return await cur.fetchone() is not None

    # --- download history ---

    async def add_download(self, user_id: int, job_id: int, info_hash: str, source_kind: str,
                           source_text: str | None, source_blob: bytes | None,
                           keep: int) -> int:
        cur = await self.conn.execute(
            "INSERT INTO history_downloads (user_id, created_at, job_id, info_hash, "
            "source_kind, source_text, source_blob) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, int(time.time()), job_id, info_hash, source_kind, source_text,
             source_blob),
        )
        entry_id = cur.lastrowid
        await self._write(
            "DELETE FROM history_downloads WHERE user_id = ? AND id NOT IN ("
            "SELECT id FROM history_downloads WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, keep),
        )
        return entry_id

    async def describe_download(self, entry_id: int, name: str, size: int) -> None:
        await self._write("UPDATE history_downloads SET name = ?, size = ? WHERE id = ?",
                          (name, size, entry_id))

    async def set_download_outcome(self, entry_id: int, outcome: str) -> None:
        await self._write("UPDATE history_downloads SET outcome = ? WHERE id = ?",
                          (outcome, entry_id))

    async def list_downloads(self, user_id: int, offset: int, limit: int) -> list[DownloadEntry]:
        async with self.conn.execute(
            "SELECT " + _ENTRY_COLS.format(blob="NULL") + " FROM history_downloads "
            "WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        ) as cur:
            return [DownloadEntry(*row) async for row in cur]

    async def count_downloads(self, user_id: int) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM history_downloads WHERE user_id = ?", (user_id,)
        ) as cur:
            (count,) = await cur.fetchone()
        return count

    async def get_download(self, user_id: int, entry_id: int) -> DownloadEntry | None:
        async with self.conn.execute(
            "SELECT " + _ENTRY_COLS.format(blob="source_blob") + " FROM history_downloads "
            "WHERE id = ? AND user_id = ?",
            (entry_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        return DownloadEntry(*row) if row else None

    async def fail_running_downloads(self, job_ids: list[int]) -> None:
        """History entries of jobs interrupted by a restart can't be running any more."""
        if job_ids:
            marks = ",".join("?" * len(job_ids))
            await self._write(
                f"UPDATE history_downloads SET outcome = 'failed' "
                f"WHERE outcome = 'running' AND job_id IN ({marks})",
                tuple(job_ids),
            )

    async def clear_history(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM history_searches WHERE user_id = ?", (user_id,))
        await self._write("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))

    async def purge_history(self, before: int) -> int:
        searches = await self.conn.execute(
            "DELETE FROM history_searches WHERE created_at < ?", (before,))
        downloads = await self._write(
            "DELETE FROM history_downloads WHERE created_at < ?", (before,))
        return searches.rowcount + downloads.rowcount

    # --- search history ---

    async def add_search(self, user_id: int, category: str, query: str, keep: int) -> int:
        cur = await self.conn.execute(
            "INSERT INTO history_searches (user_id, created_at, category, query) "
            "VALUES (?, ?, ?, ?)",
            (user_id, int(time.time()), category, query),
        )
        entry_id = cur.lastrowid
        await self._write(
            "DELETE FROM history_searches WHERE user_id = ? AND id NOT IN ("
            "SELECT id FROM history_searches WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, keep),
        )
        return entry_id

    async def list_searches(self, user_id: int, offset: int, limit: int) -> list[SearchEntry]:
        async with self.conn.execute(
            "SELECT id, user_id, created_at, category, query FROM history_searches "
            "WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        ) as cur:
            return [SearchEntry(*row) async for row in cur]

    async def count_searches(self, user_id: int) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM history_searches WHERE user_id = ?", (user_id,)
        ) as cur:
            (count,) = await cur.fetchone()
        return count

    async def get_search(self, user_id: int, entry_id: int) -> SearchEntry | None:
        async with self.conn.execute(
            "SELECT id, user_id, created_at, category, query FROM history_searches "
            "WHERE id = ? AND user_id = ?",
            (entry_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        return SearchEntry(*row) if row else None
