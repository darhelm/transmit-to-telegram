# Phase 1 — Download History Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every download a user starts is recorded in a private, auto-pruned history they can browse and re-download from with one tap; "too large" messages stop revealing the server's storage size.

**Architecture:** SQL lives in `db.py` (so the existing SQL-injection guard test covers it). A small `History` service records jobs and maps job endings to outcomes; `JobManager` calls it at three points (job created, metadata known, job finished). A `HistoryMenu` class renders pages and handles `h:` callbacks, always scoping lookups by the caller's user id, and re-downloads by calling the existing `JobManager.submit`.

**Tech Stack:** Python 3.12, Telethon 1.45, aiosqlite, pytest + pytest-asyncio, ruff.

**Spec:** `docs/superpowers/specs/2026-09-24-torrent-search-design.md` (§2 History row, §6 History, §8 "Changes to existing behavior"). Search history (the "Searches" view) is built in phase 3, together with search.

## Global Constraints

- History is **only visible to the user it belongs to**; every read/write by entry id is scoped by `user_id`.
- Keep the newest **50** download entries per user (`HISTORY_DOWNLOADS`, default 50), delete entries older than **30 days** (`HISTORY_DAYS`, default 30) with a daily purge.
- Banning or removing a user deletes their history.
- Re-download goes through `JobManager.submit` unchanged (1-minute re-send and 5-minute resume keep working).
- "Too large" messages never mention the server's storage size.
- Every new string exists in **both** `en.json` and `fa.json` with identical placeholders.
- All SQL uses bound parameters; f-strings in `db.py` may only interpolate `cols`, `marks`, `column` (enforced by `tests/test_sql_injection.py`).
- Conventional Commits; no `Co-Authored-By` / "Generated with" lines.
- `ruff check src tests` and `pytest` must pass after every task. Run them with the scratch venv or `make test`.
- Do **not** push or deploy; the user decides when.

## Review Focus

1. **Hostile torrent names** (HTML tags, 5,000 characters, RTL/Persian, `None` before metadata) in the list and card must render escaped and truncated, never break the message → tests in Task 4.
2. **Crafted callback data** (another user's entry id, non-numeric ids, unknown actions) must show "entry no longer exists" or be ignored, never leak or crash → tests in Task 4.
3. **Re-download of a stored `.torrent` whose bytes no longer validate** must end in the normal "not a torrent" message, not an exception → test in Task 2 (`source_of`) and Task 4 (callback path).
4. **Re-download while the user already has a job running** must show the existing "you already have a download" message → test in Task 4 (submit receives the call; `JobManager` already handles busy — covered by `test_one_job_per_user`).
5. **A job ending at any point** (checking fails, declined, confirm timeout, too large, download failed, upload failed, cancelled mid-download) must leave the entry with the right outcome, never `running` → tests in Task 3.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/ttt/config.py` (modify) | `history_downloads`, `history_days` settings |
| `src/ttt/db.py` (modify) | `history_downloads` table, `DownloadEntry`, all history SQL |
| `src/ttt/history.py` (create) | `History` service: record/describe/finish/purge; `outcome_for`; `source_of` |
| `src/ttt/jobs.py` (modify) | call `History` at job create / after metadata / at finish; too-large message without sizes |
| `src/ttt/history_menu.py` (create) | Telegram views + `h:` callbacks, re-download via `JobManager.submit` |
| `src/ttt/bot.py` (modify) | 🕘 History button + `/history`, route `h:` callbacks, clear history on ban/remove |
| `src/ttt/__main__.py` (modify) | wire `History`, `HistoryMenu`, daily purge task |
| `src/ttt/i18n/en.json`, `fa.json` (modify) | new strings; `err_too_large` reworded |
| `.env.example`, `README.md` (modify) | document history settings and feature |
| `tests/test_history_db.py` (create) | DB layer |
| `tests/test_history.py` (create) | service |
| `tests/test_history_menu.py` (create) | views + callbacks |
| `tests/test_jobs.py`, `tests/test_sql_injection.py`, `tests/test_config.py` (modify) | integration, injection, config |

---

### Task 1: History storage (config + database)

**Files:**
- Modify: `src/ttt/config.py` (dataclass fields after `cancelled_keep`; `load_config` after `cancelled_keep=`)
- Modify: `src/ttt/db.py` (append to `SCHEMA`; new dataclass after `CleanupRow`; new methods at end of class; `delete_user`)
- Create: `tests/test_history_db.py`
- Modify: `tests/test_config.py`, `tests/test_sql_injection.py`

**Interfaces:**
- Produces:
  - `Config.history_downloads: int`, `Config.history_days: int`
  - `db.DownloadEntry(id: int, user_id: int, created_at: int, job_id: int | None, name: str | None, size: int | None, info_hash: str, source_kind: str, source_text: str | None, source_blob: bytes | None, outcome: str)`
  - `Database.add_download(user_id: int, job_id: int, info_hash: str, source_kind: str, source_text: str | None, source_blob: bytes | None, keep: int) -> int`
  - `Database.describe_download(entry_id: int, name: str, size: int) -> None`
  - `Database.set_download_outcome(entry_id: int, outcome: str) -> None`
  - `Database.list_downloads(user_id: int, offset: int, limit: int) -> list[DownloadEntry]` (newest first, `source_blob` is `None` in list results)
  - `Database.count_downloads(user_id: int) -> int`
  - `Database.get_download(user_id: int, entry_id: int) -> DownloadEntry | None` (scoped to user)
  - `Database.clear_history(user_id: int) -> None`
  - `Database.purge_history(before: int) -> int` (deletes entries with `created_at < before`, returns count)

- [ ] **Step 1: Write the failing tests**

`tests/test_history_db.py`:

```python
import time

import pytest

from ttt.db import AUTHORIZED, Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


async def add(db, user_id, n=1, keep=50, blob=None):
    ids = []
    for i in range(n):
        ids.append(await db.add_download(user_id, 100 + i, f"{i:040x}", "magnet",
                                         f"magnet:?xt=urn:btih:{i:040x}", blob, keep))
    return ids


async def test_add_describe_outcome_and_get(db):
    (entry_id,) = await add(db, 7)
    await db.describe_download(entry_id, "Show S01", 1234)
    await db.set_download_outcome(entry_id, "sent")
    entry = await db.get_download(7, entry_id)
    assert (entry.name, entry.size, entry.outcome, entry.job_id) == ("Show S01", 1234, "sent", 100)
    assert entry.source_kind == "magnet" and entry.source_text.startswith("magnet:")


async def test_new_entries_start_running(db):
    (entry_id,) = await add(db, 7)
    assert (await db.get_download(7, entry_id)).outcome == "running"


async def test_entries_are_scoped_to_their_user(db):
    (mine,) = await add(db, 7)
    await add(db, 8)
    assert await db.get_download(8, mine) is None
    assert [e.id for e in await db.list_downloads(8, 0, 10)] != [mine]
    assert await db.count_downloads(7) == 1


async def test_list_is_newest_first_and_omits_blobs(db):
    ids = await add(db, 7, n=3, blob=b"d4:infoe")
    listed = await db.list_downloads(7, 0, 10)
    assert [e.id for e in listed] == list(reversed(ids))
    assert all(e.source_blob is None for e in listed)
    assert (await db.get_download(7, ids[0])).source_blob == b"d4:infoe"


async def test_keeps_only_newest_n_per_user(db):
    ids = await add(db, 7, n=5, keep=3)
    await add(db, 8, n=2, keep=3)
    assert [e.id for e in await db.list_downloads(7, 0, 10)] == list(reversed(ids[-3:]))
    assert await db.count_downloads(8) == 2


async def test_purge_by_age(db):
    old, new = await add(db, 7, n=2)
    await db.conn.execute("UPDATE history_downloads SET created_at = 0 WHERE id = ?", (old,))
    await db.conn.commit()
    assert await db.purge_history(int(time.time()) - 60) == 1
    assert [e.id for e in await db.list_downloads(7, 0, 10)] == [new]


async def test_clear_and_user_removal(db):
    await add(db, 7, n=2)
    await add(db, 8)
    await db.clear_history(7)
    assert await db.count_downloads(7) == 0 and await db.count_downloads(8) == 1
    await db.set_status(8, AUTHORIZED)
    await db.delete_user(8)
    assert await db.count_downloads(8) == 0
```

Append to `tests/test_config.py`:

```python
def test_history_defaults_and_limits():
    cfg = load_config(BASE)
    assert (cfg.history_downloads, cfg.history_days) == (50, 30)
    with pytest.raises(ConfigError):
        load_config({**BASE, "HISTORY_DAYS": "0"})
```

In `tests/test_sql_injection.py`, inside `test_hostile_text_is_stored_verbatim`, add before `user = await db.get_user(42)`:

```python
    entry = await db.add_download(42, job, "ab" * 20, "magnet", payload, payload.encode(), 50)
    await db.describe_download(entry, payload, 1)
```

and after the `get_setting` assertion:

```python
    stored = await db.get_download(42, entry)
    assert (stored.name, stored.source_text, stored.source_blob) == (
        payload, payload, payload.encode())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_history_db.py tests/test_config.py tests/test_sql_injection.py -q`
Expected: FAIL — `AttributeError: 'Database' object has no attribute 'add_download'` and `AttributeError: 'Config' object has no attribute 'history_downloads'`.

- [ ] **Step 3: Implement**

`src/ttt/config.py` — add fields after `cancelled_keep: float`:

```python
    history_downloads: int
    history_days: int
```

and in `load_config` after the `cancelled_keep=` line:

```python
        history_downloads=_int(env, "HISTORY_DOWNLOADS", 50, lo=1, hi=1000),
        history_days=_int(env, "HISTORY_DAYS", 30, lo=1, hi=3650),
```

`src/ttt/db.py` — append to the end of `SCHEMA` (before the closing `"""`):

```sql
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
```

Add after the `CleanupRow` dataclass:

```python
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


_ENTRY_COLS = ("id, user_id, created_at, job_id, name, size, info_hash, source_kind, "
               "source_text, {blob}, outcome")
```

Change `delete_user` to:

```python
    async def delete_user(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))
        await self._write("DELETE FROM users WHERE id = ?", (user_id,))
```

Append these methods to `Database`:

```python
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

    async def clear_history(self, user_id: int) -> None:
        await self._write("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))

    async def purge_history(self, before: int) -> int:
        cur = await self._write("DELETE FROM history_downloads WHERE created_at < ?", (before,))
        return cur.rowcount
```

(`_ENTRY_COLS.format(...)` only ever receives the two literals above — no user data — and isn't an f-string, so the guard test's rules still hold.)

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass, `All checks passed!`

- [ ] **Step 5: Commit**

```bash
git add src/ttt/config.py src/ttt/db.py tests/test_history_db.py tests/test_config.py tests/test_sql_injection.py
git commit -m "feat(history): store per-user download history in sqlite"
```

---

### Task 2: History service

**Files:**
- Create: `src/ttt/history.py`
- Create: `tests/test_history.py`

**Interfaces:**
- Consumes: Task 1 `Database` methods and `DownloadEntry`; `ttt.torrent.validate.TorrentSource`, `parse_magnet`, `parse_torrent_bytes`, `InvalidTorrent`.
- Produces:
  - constants `RUNNING="running"`, `SENT="sent"`, `FAILED="failed"`, `CANCELLED="cancelled"`, `TOO_LARGE="too_large"`, `OUTCOMES=(RUNNING, SENT, FAILED, CANCELLED, TOO_LARGE)`
  - `outcome_for(state: str, key: str) -> str` — `state` is a `JobState` value string
  - `source_of(entry: DownloadEntry, max_bytes: int) -> TorrentSource` (raises `InvalidTorrent`)
  - `class History(db: Database, keep: int, days: int)` with
    `async record(user_id: int, job_id: int, source: TorrentSource) -> int`,
    `async describe(entry_id: int | None, name: str, size: int) -> None`,
    `async finish(entry_id: int | None, outcome: str) -> None`,
    `async purge(now: float | None = None) -> int`,
    `async run_purger(every: float = 24 * 3600) -> None`

- [ ] **Step 1: Write the failing tests**

`tests/test_history.py`:

```python
import time

import pytest

from ttt.db import Database
from ttt.history import (
    CANCELLED,
    FAILED,
    SENT,
    TOO_LARGE,
    History,
    outcome_for,
    source_of,
)
from ttt.torrent.validate import InvalidTorrent, parse_magnet, parse_torrent_bytes

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    await database.open()
    yield database
    await database.close()


@pytest.mark.parametrize("state,key,expected", [
    ("done", "", SENT),
    ("cancelled", "cancelled", CANCELLED),
    ("cancelled", "confirm_expired", CANCELLED),
    ("failed", "err_too_large", TOO_LARGE),
    ("failed", "err_too_large_now", TOO_LARGE),
    ("failed", "download_failed", FAILED),
    ("failed", "err_internal", FAILED),
])
def test_outcome_for(state, key, expected):
    assert outcome_for(state, key) == expected


async def test_record_magnet_and_rebuild(db):
    history = History(db, keep=50, days=30)
    source = parse_magnet(f"magnet:?xt=urn:btih:{HASH}&dn=x")
    entry_id = await history.record(7, 1, source)
    await history.describe(entry_id, "X", 10)
    await history.finish(entry_id, SENT)
    entry = await db.get_download(7, entry_id)
    assert (entry.name, entry.outcome) == ("X", SENT)
    assert source_of(entry, 5_000_000) == source


async def test_record_torrent_file_and_rebuild(db, make_torrent):
    data, _ = make_torrent()
    source = parse_torrent_bytes(data, 5_000_000)
    history = History(db, keep=50, days=30)
    entry_id = await history.record(7, 1, source)
    rebuilt = source_of(await db.get_download(7, entry_id), 5_000_000)
    assert rebuilt.info_hash == source.info_hash and rebuilt.data == data


async def test_corrupt_stored_torrent_is_rejected(db):
    await db.add_download(7, 1, "ab" * 20, "torrent", None, b"not a torrent", 50)
    (entry,) = await db.list_downloads(7, 0, 1)
    with pytest.raises(InvalidTorrent):
        source_of(await db.get_download(7, entry.id), 5_000_000)


async def test_none_entry_ids_are_ignored(db):
    history = History(db, keep=50, days=30)
    await history.describe(None, "x", 1)
    await history.finish(None, SENT)  # no error


async def test_purge_uses_days(db):
    history = History(db, keep=50, days=30)
    entry_id = await history.record(7, 1, parse_magnet(f"magnet:?xt=urn:btih:{HASH}"))
    assert await history.purge(now=time.time()) == 0
    assert await history.purge(now=time.time() + 31 * 86400) == 1
    assert await db.get_download(7, entry_id) is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_history.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt.history'`.

- [ ] **Step 3: Implement `src/ttt/history.py`**

```python
"""Per-user download history: what was started, how it ended, how to start it again."""

from __future__ import annotations

import asyncio
import logging
import time

from .db import Database, DownloadEntry
from .torrent.validate import InvalidTorrent, TorrentSource, parse_magnet, parse_torrent_bytes

log = logging.getLogger(__name__)

RUNNING = "running"
SENT = "sent"
FAILED = "failed"
CANCELLED = "cancelled"
TOO_LARGE = "too_large"
OUTCOMES = (RUNNING, SENT, FAILED, CANCELLED, TOO_LARGE)

_TOO_LARGE_KEYS = {"err_too_large", "err_too_large_now"}


def outcome_for(state: str, key: str) -> str:
    """Map how a job ended (JobState value + message key) to a history outcome."""
    if state == "done":
        return SENT
    if state == "cancelled":
        return CANCELLED
    return TOO_LARGE if key in _TOO_LARGE_KEYS else FAILED


def source_of(entry: DownloadEntry, max_bytes: int) -> TorrentSource:
    """Rebuild (and re-validate) the torrent source stored in a history entry."""
    if entry.source_kind == "magnet" and entry.source_text:
        return parse_magnet(entry.source_text)
    if entry.source_kind == "torrent" and entry.source_blob:
        return parse_torrent_bytes(entry.source_blob, max_bytes)
    raise InvalidTorrent()


class History:
    def __init__(self, db: Database, keep: int, days: int):
        self._db = db
        self._keep = keep
        self._days = days

    async def record(self, user_id: int, job_id: int, source: TorrentSource) -> int:
        return await self._db.add_download(
            user_id, job_id, source.info_hash, source.kind,
            source.magnet if source.kind == "magnet" else None,
            source.data if source.kind == "torrent" else None,
            self._keep,
        )

    async def describe(self, entry_id: int | None, name: str, size: int) -> None:
        if entry_id is not None:
            await self._db.describe_download(entry_id, name, size)

    async def finish(self, entry_id: int | None, outcome: str) -> None:
        if entry_id is not None:
            await self._db.set_download_outcome(entry_id, outcome)

    async def purge(self, now: float | None = None) -> int:
        cutoff = (time.time() if now is None else now) - self._days * 86400
        return await self._db.purge_history(int(cutoff))

    async def run_purger(self, every: float = 24 * 3600) -> None:
        while True:
            try:
                removed = await self.purge()
                if removed:
                    log.info("deleted %s history entries older than %s days",
                             removed, self._days)
            except Exception:
                log.exception("history purge failed")
            await asyncio.sleep(every)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/history.py tests/test_history.py
git commit -m "feat(history): add history service with outcomes and re-download sources"
```

---

### Task 3: Record jobs in history; stop revealing storage size

**Files:**
- Modify: `src/ttt/jobs.py` — imports; `Job` dataclass; `JobManager.__init__`; `submit` (right after `job.task = asyncio.create_task(...)` is set up — see step 3); `_check` (after `await self.db.update_job(job.id, name=meta.name, ...)`); `_finish` (first lines); the `raise JobError("err_too_large", ...)` in `_check`
- Modify: `src/ttt/i18n/en.json`, `src/ttt/i18n/fa.json` — `err_too_large`
- Modify: `tests/test_jobs.py`

**Interfaces:**
- Consumes: Task 2 `History`, `outcome_for`.
- Produces: `JobManager(cfg, db, client, engine, storage, cleaner, history: History | None = None)`; `Job.history_id: int | None`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_jobs.py`, change the `env` fixture to build a `History` and pass it in. Replace:

```python
    manager = JobManager(cfg, db, client, engine, storage, cleaner)
```

with:

```python
    history = History(db, keep=50, days=30)
    manager = JobManager(cfg, db, client, engine, storage, cleaner, history=history)
```

add `from ttt.history import History  # noqa: E402` to the imports, and add a helper plus tests at the end of the file:

```python
async def outcomes(env, user_id):
    return [e.outcome for e in await env.db.list_downloads(user_id, 0, 50)]


async def test_history_records_sent_job_with_name_and_size(env):
    job = await submit(env, 10)
    await run_to_end(env, job)
    (entry,) = await env.db.list_downloads(10, 0, 50)
    assert (entry.outcome, entry.name, entry.size, entry.job_id) == ("sent", "Show", 10 * KB, job.id)
    assert entry.source_text == f"magnet:?xt=urn:btih:{HASH_A}"


async def test_history_outcomes_for_every_ending(env):
    declined = await submit(env, 10, HASH_A)
    await run_to_end(env, declined, confirm=False)
    assert await outcomes(env, 10) == ["cancelled"]

    env.engine.failures_left = 100
    broken = await submit(env, 20, HASH_B)
    await run_to_end(env, broken)
    assert await outcomes(env, 20) == ["failed"]
    env.engine.failures_left = 0

    env.disk["free"] = 5 * KB
    big = await submit(env, 30, "c" * 40)
    await asyncio.wait_for(big.task, 5)
    assert await outcomes(env, 30) == ["too_large"]


async def test_history_marks_cancelled_mid_download(env):
    await cancel_mid_download(env, 10)
    assert await outcomes(env, 10) == ["cancelled"]


async def test_resend_within_window_adds_no_entry(env):
    job = await submit(env, 10)
    await run_to_end(env, job)
    await submit(env, 10, HASH_A)
    assert await outcomes(env, 10) == ["sent"]
```

Replace the body of `test_too_large_for_server_is_refused` with:

```python
async def test_too_large_for_server_is_refused(env):
    env.disk["free"] = 5 * KB
    job = await submit(env, 10)
    await asyncio.wait_for(job.task, 5)
    assert job.state == JobState.FAILED
    text = env.client.texts[job.status_msg]
    assert "too large to download on this server" in text
    assert "KB" not in text and "MB" not in text  # no sizes revealed
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_jobs.py -q`
Expected: FAIL — `TypeError: JobManager.__init__() got an unexpected keyword argument 'history'`.

- [ ] **Step 3: Implement**

`src/ttt/jobs.py`:

Add to imports:

```python
from .history import History, outcome_for
```

Add to `Job` (after `has_files: bool = False`):

```python
    history_id: int | None = None  # this job's download-history entry
```

Change the constructor signature and store it:

```python
    def __init__(self, cfg: Config, db: Database, client: TelegramClient, engine: Engine,
                 storage: Storage, cleaner: Cleaner, history: History | None = None):
```

```python
        self.history = history
```

In `submit`, replace the last line

```python
        job.task = asyncio.create_task(self._lifecycle(job), name=f"job-{job.id}")
```

with:

```python
        if self.history is not None:
            try:
                job.history_id = await self.history.record(user_id, job.id, source)
            except Exception:
                log.exception("could not record job %s in history", job.id)
        job.task = asyncio.create_task(self._lifecycle(job), name=f"job-{job.id}")
```

In `_check`, replace

```python
            raise JobError("err_too_large", need=fmt.size(job.need),
                           capacity=fmt.size(snap.capacity))
```

with:

```python
            raise JobError("err_too_large")
```

and right after `await self.db.update_job(job.id, name=meta.name, total_bytes=payload, state=JobState.AWAITING.value)` add:

```python
        if self.history is not None:
            await self.history.describe(job.history_id, meta.name, payload)
```

In `_finish`, insert as the first lines of the method body (before `job.state = state`), so the outcome uses the original message key:

```python
        if self.history is not None:
            try:
                await self.history.finish(job.history_id, outcome_for(state.value, key))
            except Exception:
                log.exception("could not record the outcome of job %s", job.id)
```

`src/ttt/i18n/en.json` — set:

```json
  "err_too_large": "❌ This torrent is too large to download on this server.",
```

`src/ttt/i18n/fa.json` — set:

```json
  "err_too_large": "❌ این تورنت برای دانلود روی این سرور خیلی بزرگ است.",
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass (the i18n placeholder-parity test also passes: neither string has placeholders now).

- [ ] **Step 5: Commit**

```bash
git add src/ttt/jobs.py src/ttt/i18n/en.json src/ttt/i18n/fa.json tests/test_jobs.py
git commit -m "feat(history): record every job and its outcome; hide storage size when too large"
```

---

### Task 4: History menu (views and callbacks)

**Files:**
- Create: `src/ttt/history_menu.py`
- Modify: `src/ttt/i18n/en.json`, `src/ttt/i18n/fa.json` (new keys, below)
- Create: `tests/test_history_menu.py`

**Interfaces:**
- Consumes: Task 1 `Database.list_downloads/count_downloads/get_download/clear_history`, `DownloadEntry`; Task 2 `source_of`, outcome constants; `JobManager.submit(user_id, chat_id, lang, msg_id, get_source)`; `ttt.db.User`.
- Produces:
  - `PER_PAGE = 10`
  - `render_list(entries: list[DownloadEntry], total: int, page: int, lang: str | None) -> tuple[str, list]`
  - `render_entry(entry: DownloadEntry, page: int, lang: str | None) -> tuple[str, list]`
  - `class HistoryMenu(db: Database, client, jobs, max_torrent_bytes: int)` with
    `async open(chat_id: int, user: User) -> None` and
    `async on_callback(event, user: User) -> None` (handles data starting with `h:`)
  - Callback data: `h:p:<page>` list page · `h:e:<entry>:<page>` entry card · `h:a:<entry>` download again · `h:c:<page>` ask to clear · `h:cy` clear · `h:x` close.

New i18n keys — `en.json`:

```json
  "btn_history": "🕘 History",
  "history_title": "🕘 <b>Your downloads</b> · page {page}/{pages}",
  "history_empty": "🕘 You haven't downloaded anything yet.",
  "history_entry": "📦 <b>{name}</b>\nSize: {size}\nDate: {date}\nResult: {outcome}",
  "outcome_running": "⏳ in progress",
  "outcome_sent": "✅ sent",
  "outcome_failed": "❌ failed",
  "outcome_cancelled": "🚫 cancelled",
  "outcome_too_large": "📦 too large",
  "btn_again": "🔁 Download again",
  "btn_clear_history": "🗑 Clear history",
  "confirm_clear": "Delete your whole download history? This can't be undone.",
  "btn_yes_clear": "🗑 Yes, clear it",
  "btn_keep": "Keep it",
  "history_cleared": "🗑 Your download history was cleared.",
  "btn_close": "✖ Close",
  "history_missing": "That entry no longer exists.",
  "again_anchor": "🔁 {name}",
```

`fa.json`:

```json
  "btn_history": "🕘 تاریخچه",
  "history_title": "🕘 <b>دانلودهای شما</b> · صفحه {page}/{pages}",
  "history_empty": "🕘 هنوز چیزی دانلود نکرده‌اید.",
  "history_entry": "📦 <b>{name}</b>\nحجم: {size}\nتاریخ: {date}\nنتیجه: {outcome}",
  "outcome_running": "⏳ در حال انجام",
  "outcome_sent": "✅ ارسال شد",
  "outcome_failed": "❌ ناموفق",
  "outcome_cancelled": "🚫 لغو شد",
  "outcome_too_large": "📦 خیلی بزرگ",
  "btn_again": "🔁 دانلود دوباره",
  "btn_clear_history": "🗑 پاک کردن تاریخچه",
  "confirm_clear": "کل تاریخچهٔ دانلودهایتان پاک شود؟ این کار برگشت‌پذیر نیست.",
  "btn_yes_clear": "🗑 بله، پاک شود",
  "btn_keep": "نگه دار",
  "history_cleared": "🗑 تاریخچهٔ دانلودهای شما پاک شد.",
  "btn_close": "✖ بستن",
  "history_missing": "این مورد دیگر وجود ندارد.",
  "again_anchor": "🔁 {name}",
```

(Add them anywhere inside the JSON objects; key order doesn't matter. The i18n tests check both files have the same keys and placeholders.)

- [ ] **Step 1: Write the failing tests**

`tests/test_history_menu.py`:

```python
import types

import pytest

from ttt.db import AUTHORIZED, Database, DownloadEntry, User
from ttt.history_menu import PER_PAGE, HistoryMenu, render_entry, render_list

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


def entry(i=1, name="Show", size=1024, outcome="sent", created_at=1_727_136_000):
    return DownloadEntry(i, 7, created_at, 1, name, size, HASH, "magnet",
                         f"magnet:?xt=urn:btih:{HASH}", None, outcome)


def labels(buttons):
    return [b.text for row in buttons for b in row]


def datas(buttons):
    return [b.data.decode() for row in buttons for b in row]


def test_list_page_numbers_and_navigation():
    entries = [entry(i) for i in range(1, PER_PAGE + 1)]
    text, buttons = render_list(entries, total=25, page=0, lang="en")
    assert "page 1/3" in text and text.count("Show") == PER_PAGE
    assert "h:e:1:0" in datas(buttons) and "h:p:1" in datas(buttons)
    assert "h:p:-1" not in datas(buttons)
    assert "h:c:0" in datas(buttons) and "h:x" in datas(buttons)


def test_empty_list():
    text, buttons = render_list([], total=0, page=0, lang="fa")
    assert "هنوز" in text and datas(buttons) == ["h:x"]


@pytest.mark.parametrize("name", ["<b>x</b><script>", "ن" * 5000, None])
def test_hostile_or_missing_names_are_escaped_and_short(name):
    text, _ = render_list([entry(name=name)], total=1, page=0, lang="en")
    assert "<script>" not in text and "<b>x</b>" not in text
    assert len(text) < 1000
    card, buttons = render_entry(entry(name=name, size=None, outcome="running"), 0, "en")
    assert "<script>" not in card and len(card) < 1500
    assert "h:a:1" in datas(buttons) and "h:p:0" in datas(buttons)


class FakeEvent:
    def __init__(self, data, chat_id=7):
        self.data = data.encode()
        self.chat_id = chat_id
        self.message_id = 500
        self.edits, self.answers, self.deleted = [], [], False

    async def edit(self, text, buttons=None, **kwargs):
        self.edits.append((text, buttons))

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))

    async def delete(self):
        self.deleted = True


class FakeClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return types.SimpleNamespace(id=900 + len(self.sent))


class FakeJobs:
    def __init__(self):
        self.calls = []

    async def submit(self, user_id, chat_id, lang, msg_id, get_source):
        self.calls.append((user_id, chat_id, lang, msg_id, get_source))


@pytest.fixture
async def menu(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    await db.set_status(7, AUTHORIZED)
    await db.set_status(8, AUTHORIZED)
    ns = types.SimpleNamespace(db=db, client=FakeClient(), jobs=FakeJobs())
    ns.menu = HistoryMenu(db, ns.client, ns.jobs, 5_000_000)
    ns.alice = User(7, "alice", "Alice", "en", AUTHORIZED)
    ns.bob = User(8, "bob", "Bob", "en", AUTHORIZED)
    yield ns
    await db.close()


async def add(ns, user_id, name="Show"):
    entry_id = await ns.db.add_download(user_id, 1, HASH, "magnet",
                                        f"magnet:?xt=urn:btih:{HASH}", None, 50)
    await ns.db.describe_download(entry_id, name, 1024)
    return entry_id


async def test_open_sends_first_page(menu):
    await add(menu, 7)
    await menu.menu.open(7, menu.alice)
    ((chat, text, kwargs),) = menu.client.sent
    assert chat == 7 and "page 1/1" in text and kwargs["buttons"]


async def test_download_again_submits_a_normal_job(menu):
    entry_id = await add(menu, 7)
    await menu.menu.on_callback(FakeEvent(f"h:a:{entry_id}"), menu.alice)
    ((user_id, chat_id, lang, msg_id, get_source),) = menu.jobs.calls
    assert (user_id, chat_id, lang) == (7, 7, "en")
    assert msg_id == 901  # the "🔁 Show" anchor message the bot just posted
    assert menu.client.sent[0][1] == "🔁 Show"
    assert (await get_source()).info_hash == HASH


async def test_other_users_entries_are_invisible(menu):
    entry_id = await add(menu, 7)
    for data in (f"h:e:{entry_id}:0", f"h:a:{entry_id}"):
        event = FakeEvent(data, chat_id=8)
        await menu.menu.on_callback(event, menu.bob)
        assert event.answers == [("That entry no longer exists.", True)]
        assert event.edits == []
    assert menu.jobs.calls == []


@pytest.mark.parametrize("data", ["h:e:abc:0", "h:a:", "h:zz", "h:p:x", "h:e:1"])
async def test_malformed_callbacks_are_ignored(menu, data):
    event = FakeEvent(data)
    await menu.menu.on_callback(event, menu.alice)
    assert menu.jobs.calls == [] and event.edits == []
    assert len(event.answers) == 1


async def test_clear_asks_first_then_clears_only_own(menu):
    await add(menu, 7)
    await add(menu, 8)
    ask = FakeEvent("h:c:0")
    await menu.menu.on_callback(ask, menu.alice)
    assert "can't be undone" in ask.edits[0][0]
    assert await menu.db.count_downloads(7) == 1
    await menu.menu.on_callback(FakeEvent("h:cy"), menu.alice)
    assert await menu.db.count_downloads(7) == 0 and await menu.db.count_downloads(8) == 1


async def test_close_deletes_the_message(menu):
    event = FakeEvent("h:x")
    await menu.menu.on_callback(event, menu.alice)
    assert event.deleted
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/test_history_menu.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt.history_menu'`.

- [ ] **Step 3: Implement `src/ttt/history_menu.py`** and add the i18n keys listed above to both JSON files.

```python
"""🕘 History: a user's own past downloads, with one-tap re-download."""

from __future__ import annotations

import logging
import time

from telethon import Button

from . import fmt
from .db import Database, DownloadEntry, User
from .history import source_of
from .i18n import t

log = logging.getLogger(__name__)

PER_PAGE = 10
NAME_IN_LIST = 60
NAME_IN_CARD = 300


def _name(entry: DownloadEntry, limit: int) -> str:
    name = entry.name or entry.info_hash[:16]
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    return fmt.esc(name)


def _date(entry: DownloadEntry) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(entry.created_at))


def _size(entry: DownloadEntry) -> str:
    return fmt.size(entry.size) if entry.size is not None else "—"


def _pages(total: int) -> int:
    return max(1, -(-total // PER_PAGE))


def render_list(entries: list[DownloadEntry], total: int, page: int,
                lang: str | None) -> tuple[str, list]:
    if total == 0:
        return t(lang, "history_empty"), [[Button.inline(t(lang, "btn_close"), b"h:x")]]
    pages = _pages(total)
    lines = [t(lang, "history_title", page=page + 1, pages=pages), ""]
    number_buttons = []
    for n, entry in enumerate(entries, start=1):
        outcome = t(lang, f"outcome_{entry.outcome}").split(" ", 1)[0]  # just the icon
        lines.append(f"{n}. {outcome} {_name(entry, NAME_IN_LIST)} · {_size(entry)} · "
                     f"{_date(entry)}")
        number_buttons.append(Button.inline(str(n), f"h:e:{entry.id}:{page}".encode()))
    buttons = [number_buttons[i:i + 5] for i in range(0, len(number_buttons), 5)]
    nav = []
    if page > 0:
        nav.append(Button.inline(t(lang, "btn_prev"), f"h:p:{page - 1}".encode()))
    if page < pages - 1:
        nav.append(Button.inline(t(lang, "btn_next"), f"h:p:{page + 1}".encode()))
    if nav:
        buttons.append(nav)
    buttons.append([Button.inline(t(lang, "btn_clear_history"), f"h:c:{page}".encode()),
                    Button.inline(t(lang, "btn_close"), b"h:x")])
    return "\n".join(lines), buttons


def render_entry(entry: DownloadEntry, page: int, lang: str | None) -> tuple[str, list]:
    text = t(lang, "history_entry", name=_name(entry, NAME_IN_CARD), size=_size(entry),
             date=_date(entry), outcome=t(lang, f"outcome_{entry.outcome}"))
    buttons = [[Button.inline(t(lang, "btn_again"), f"h:a:{entry.id}".encode())],
               [Button.inline(t(lang, "btn_back"), f"h:p:{page}".encode()),
                Button.inline(t(lang, "btn_close"), b"h:x")]]
    return text, buttons


def _int(value: str) -> int | None:
    return int(value) if value.isdigit() else None


class HistoryMenu:
    def __init__(self, db: Database, client, jobs, max_torrent_bytes: int):
        self._db = db
        self._client = client
        self._jobs = jobs
        self._max_bytes = max_torrent_bytes

    async def _page(self, user: User, page: int) -> tuple[str, list]:
        total = await self._db.count_downloads(user.id)
        page = min(max(page, 0), _pages(total) - 1)
        entries = await self._db.list_downloads(user.id, page * PER_PAGE, PER_PAGE)
        return render_list(entries, total, page, user.lang)

    async def open(self, chat_id: int, user: User) -> None:
        text, buttons = await self._page(user, 0)
        await self._client.send_message(chat_id, text, buttons=buttons, parse_mode="html")

    async def on_callback(self, event, user: User) -> None:
        parts = event.data.decode(errors="ignore").split(":")[1:]
        lang = user.lang
        match parts:
            case ["p", page] if _int(page) is not None:
                text, buttons = await self._page(user, _int(page))
                await event.edit(text, buttons=buttons, parse_mode="html")
            case ["e", entry_id, page] if _int(entry_id) is not None and _int(page) is not None:
                entry = await self._db.get_download(user.id, _int(entry_id))
                if entry is None:
                    await event.answer(t(lang, "history_missing"), alert=True)
                    return
                text, buttons = render_entry(entry, _int(page), lang)
                await event.edit(text, buttons=buttons, parse_mode="html")
            case ["a", entry_id] if _int(entry_id) is not None:
                entry = await self._db.get_download(user.id, _int(entry_id))
                if entry is None:
                    await event.answer(t(lang, "history_missing"), alert=True)
                    return
                await self._download_again(event.chat_id, user, entry)
            case ["c", page] if _int(page) is not None:
                buttons = [[Button.inline(t(lang, "btn_yes_clear"), b"h:cy"),
                            Button.inline(t(lang, "btn_keep"), f"h:p:{page}".encode())]]
                await event.edit(t(lang, "confirm_clear"), buttons=buttons)
            case ["cy"]:
                await self._db.clear_history(user.id)
                await event.edit(t(lang, "history_cleared"),
                                 buttons=[[Button.inline(t(lang, "btn_close"), b"h:x")]])
            case ["x"]:
                await event.delete()
            case _:
                pass  # stale or malformed button: ignore
        await event.answer()

    async def _download_again(self, chat_id: int, user: User, entry: DownloadEntry) -> None:
        anchor = await self._client.send_message(
            chat_id, t(user.lang, "again_anchor", name=entry.name or entry.info_hash[:16]))

        async def get_source():
            return source_of(entry, self._max_bytes)

        await self._jobs.submit(user.id, chat_id, user.lang or "en", anchor.id, get_source)
```

Note: `event.answer()` is called once at the end for every path except "missing" (which returns right after its alert), so each callback gets exactly one answer — the tests assert this.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass. If `test_download_again_submits_a_normal_job` fails on `menu.client.sent[0][1] == "🔁 Show"`, check that `again_anchor` is exactly `"🔁 {name}"` in `en.json`.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/history_menu.py src/ttt/i18n/en.json src/ttt/i18n/fa.json tests/test_history_menu.py
git commit -m "feat(history): add history menu with re-download and clear"
```

---

### Task 5: Wire history into the bot, docs

**Files:**
- Modify: `src/ttt/bot.py` — imports; `Bot.__init__` signature; `_main_keyboard`; `_on_message` (before the `admin and await self._admin_message(...)` line); `_on_callback` (new `elif` before the `adm:` branch); `_apply` (`ban` branch)
- Modify: `src/ttt/__main__.py`
- Modify: `.env.example`, `README.md`
- Verification: the full suite, an import smoke check, `make test`, and a manual checklist for after deploy

**Interfaces:**
- Consumes: Task 2 `History`, Task 4 `HistoryMenu`.
- Produces: `Bot(cfg, db, client, jobs, storage, history_menu: HistoryMenu)`.

- [ ] **Step 1: Implement the bot wiring**

`src/ttt/bot.py`:

Add to imports:

```python
from .history_menu import HistoryMenu
```

Replace `Bot.__init__` with:

```python
    def __init__(self, cfg: Config, db: Database, client: TelegramClient,
                 jobs: JobManager, storage: Storage, history_menu: HistoryMenu):
        self.cfg = cfg
        self.db = db
        self.client = client
        self.jobs = jobs
        self.storage = storage
        self.history_menu = history_menu
        self._admin_input: str | None = None  # "allow" | "ban" | "limit"
```

In `_main_keyboard`, replace the first row with:

```python
        rows = [[Button.text(t(lang, "btn_send"), resize=True, persistent=True),
                 Button.text(t(lang, "btn_history")),
                 Button.text(t(lang, "btn_lang"))]]
```

In `_on_message`, add right before `if admin and await self._admin_message(event, user, text, command):`:

```python
            if command == "/history" or text in variants("btn_history"):
                await self.history_menu.open(event.chat_id, user)
                return
```

In `_on_callback`, add a branch before `elif data.startswith("adm:") and self.is_admin(user.id):`:

```python
            elif data.startswith("h:"):
                await self.history_menu.on_callback(event, user)
```

In `_apply`, in the `ban` branch after `await self.db.set_status(target.id, BANNED, ...)`:

```python
            await self.db.clear_history(target.id)
```

(`remove` already clears history because `Database.delete_user` now deletes it — Task 1.)

`src/ttt/__main__.py`:

Add imports:

```python
from .history import History
from .history_menu import HistoryMenu
```

Replace the `jobs = JobManager(...)` and `Bot(...).register()` lines with:

```python
    history = History(db, cfg.history_downloads, cfg.history_days)
    jobs = JobManager(cfg, db, client, engine, storage, cleaner, history=history)
    history_menu = HistoryMenu(db, client, jobs, cfg.max_torrent_file_bytes)
    Bot(cfg, db, client, jobs, storage, history_menu).register()
```

and add to the `background` list:

```python
        asyncio.create_task(history.run_purger(), name="history-purge"),
```

- [ ] **Step 2: Document**

`.env.example` — add after the `CANCELLED_KEEP_SEC` block:

```
# Download history kept per user (newest entries), and maximum age in days
HISTORY_DOWNLOADS=50
HISTORY_DAYS=30
```

`README.md` — under "Using the bot", after the paragraph that starts "Each user can run one download at a time.", add:

```markdown
**🕘 History** lists your own past downloads (newest first) with how each ended — sent, failed, cancelled or too large. Tap one and **🔁 Download again** to retry it; it goes through the normal check and confirmation. Only you can see your history. The bot keeps your last 50 downloads for up to 30 days (`HISTORY_DOWNLOADS`, `HISTORY_DAYS`), and **🗑 Clear history** deletes it. Banning or removing a user deletes theirs.
```

and add to the Configuration table:

```markdown
| `HISTORY_DOWNLOADS` / `HISTORY_DAYS` | 50 / 30 | Download history kept per user, and for how long |
```

- [ ] **Step 3: Verify**

Run: `pytest -q && ruff check src tests`
Expected: all pass.

Run an import smoke check (catches wiring typos the unit tests don't import):

```bash
PYTHONPATH=src python -c "import ttt.__main__, ttt.bot, ttt.history_menu; print('ok')"
```

Expected: `ok` (with the libtorrent stub on the path when running outside Docker, as used earlier: `PYTHONPATH=src:<scratchpad>/stub`).

Run: `make test` (Docker, real libtorrent)
Expected: `All checks passed!` and all tests pass.

- [ ] **Step 4: Commit**

```bash
git add src/ttt/bot.py src/ttt/__main__.py .env.example README.md
git commit -m "feat(history): add 🕘 History button and daily purge"
```

- [ ] **Step 5: Manual check after the user approves a deploy** (not part of this plan's automation — deploy only when told)

1. `/start` → keyboard shows 📥 Send torrent · 🕘 History · 🌐 Language.
2. Send a small magnet, download it → 🕘 History shows it as ✅ with name and size.
3. Tap it → card → 🔁 Download again → normal check/confirm flow starts (or instant re-send within a minute).
4. Switch to فارسی → History texts are Persian.
5. 🗑 Clear history → confirm → list is empty.
