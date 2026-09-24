# Phase 3 — Search Menus, Search History, Plugin Admin & Alerts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Users search from inside the bot (category → query → paginated results → details card → download through the existing pipeline), searches are kept in 🕘 History, and the admin manages search sites and is alerted when one breaks, recovers, or has an update.

**Architecture:** A `ttt.search` package in the bot: `client.py` (httpx client for the phase 2 service; re-validates everything it receives), `session.py` (in-memory per-user sessions with idle expiry), `views.py` (pure `(text, buttons)` renderers), `menu.py` (Telegram flow; downloads call `JobManager.submit` with a source that resolves magnet / service-resolved / SSRF-safe fetched `.torrent`), `settings.py` (admin settings in SQLite), `admin.py` (🔌 Search sites panel), `alerts.py` (state-diff notifier). Search history lives next to download history in SQLite and in the 🕘 History menu.

**Tech Stack:** Python 3.12, Telethon 1.45, httpx 0.28.1, aiosqlite, pytest.

**Spec:** `docs/superpowers/specs/2026-09-24-torrent-search-design.md` (§2, §4.4, §5, §6 Searches, §7, §8, §9, §10, §11).

## Global Constraints

- Sending a magnet / `.torrent` link / `.torrent` file keeps working unchanged; search is an extra option.
- Categories: Anime, Movies, TV, Music, Games, Software, Books, Adult (only when the admin setting is on; default **on**), 🤷 Not sure (all sites; includes adult sites when Adult is on).
- 10 results per page; numbered buttons 1–10; page row; **🔎 Search again** and **✖ Cancel** on results.
- Details card: name, size, seeders/leechers, date, site, **link to the torrent's page on the origin site** when present; **⬇️ Download** · **⬅️ Back to results** · **✖ Cancel**.
- Too large (reported size before download, or the exact check in the pipeline): "❌ This torrent is too large to download on this server." — **never the storage size** — with **⬅️ Back to results** and **🏠 Main menu**.
- ✖ Cancel / 🏠 Main menu end the session and delete its messages; sessions expire after **10 min** idle (`SEARCH_SESSION_MIN`) and their messages are deleted.
- Search text: cut to **200** characters, control characters removed, empty rejected; stored only via bound parameters (the SQL guard test covers `db.py`); sent to the service as JSON, never through a shell.
- Search history: only visible to its user; newest **20** per user (`HISTORY_SEARCHES`), older than **30 days** purged (same `HISTORY_DAYS`); cleared with the download history; deleted on ban/remove.
- Admin alerts: one message per poll listing each change — ⚠️ stopped working, ✅ works again, 🆕 update available — polled every 30 min; no alerts on the very first poll; state kept in SQLite so a restart doesn't repeat alerts.
- Every new string exists in `en.json` and `fa.json` with the same placeholders.
- Everything from Telegram callback data is untrusted: session ids, indexes, pages and categories are validated; stale buttons say the search expired.
- Conventional Commits; no `Co-Authored-By`. Don't push or deploy until all phases are done.
- `ruff check src tests` + `pytest` green after every task (bot project).

## Review Focus

1. **Result names with HTML/Markdown, RTL text, or 1,000+ characters** must render escaped and short in the results page, card and download anchor, and never push a message past Telegram's 4096-character limit → tests in Task 2.
2. **Stale or forged callback data** (old session id, index past the end, page 999, category "adult" while Adult is off, another user's session) must be rejected without crashing → tests in Task 3.
3. **A plugin link that resolves to junk** (HTML page, invalid base64, not a torrent) must end in the normal "not a torrent" message → tests in Task 3.
4. **The search service being down or slow** must show "Search isn't available right now" and leave the rest of the bot working → tests in Tasks 1 and 3.
5. **A user typing a new query or tapping 🔎 Search while a previous search is running or a download is active** must not corrupt either; one session per user, and the job pipeline's own "you already have a download" still applies → tests in Task 3.

---

## File Structure

| File | Responsibility |
|---|---|
| `src/ttt/config.py` (modify) | `search_url`, `search_session_min`, `history_searches` |
| `src/ttt/db.py` (modify) | `history_searches` table, `SearchEntry`, search-history SQL; clear/purge/delete include searches |
| `src/ttt/search/__init__.py` | package marker |
| `src/ttt/search/client.py` | `SearchClient`, `Hit`, `PluginInfo`, `SearchUnavailable`, `clean_query`, `QueryError` |
| `src/ttt/search/session.py` | `SearchSession`, `SessionStore` |
| `src/ttt/search/views.py` | pure renderers for every menu state |
| `src/ttt/search/settings.py` | `SearchSettings` (disabled plugins, adult flag, alert states) |
| `src/ttt/search/menu.py` | `SearchMenu` (flow, download handoff, expiry loop) |
| `src/ttt/search/admin.py` | `SearchAdmin` (🔌 Search sites) |
| `src/ttt/search/alerts.py` | `changes()`, `render()`, `Alerts` |
| `src/ttt/jobs.py` (modify) | `submit(..., too_large_buttons=None)` |
| `src/ttt/history_menu.py` (modify) | Downloads/Searches tabs, re-run a search |
| `src/ttt/bot.py`, `src/ttt/__main__.py` (modify) | keyboard, routing, wiring, background tasks |
| `src/ttt/i18n/en.json`, `fa.json` (modify) | strings |
| `.env.example`, `README.md` (modify) | docs |
| `tests/test_search_*.py`, `tests/test_history_*.py`, `tests/test_jobs.py`, `tests/test_sql_injection.py`, `tests/test_bot_history.py` | tests |

---

### Task 1: Config, search history storage, search client

**Files:**
- Modify: `src/ttt/config.py`, `src/ttt/db.py`
- Create: `src/ttt/search/__init__.py`, `src/ttt/search/client.py`
- Create: `tests/test_search_client.py`, `tests/test_search_history_db.py`
- Modify: `tests/test_config.py`, `tests/test_sql_injection.py`

**Interfaces:**
- Produces:
  - `Config.search_url: str`, `Config.search_session_min: int`, `Config.history_searches: int`
  - `db.SearchEntry(id: int, user_id: int, created_at: int, category: str, query: str)`
  - `Database.add_search(user_id: int, category: str, query: str, keep: int) -> int`
  - `Database.list_searches(user_id: int, offset: int, limit: int) -> list[SearchEntry]` (newest first)
  - `Database.count_searches(user_id: int) -> int`
  - `Database.get_search(user_id: int, entry_id: int) -> SearchEntry | None`
  - `Database.clear_history`, `purge_history`, `delete_user` now also cover `history_searches`
  - `client.MAX_QUERY = 200`, `client.QueryError`, `client.clean_query(text: str) -> str`
  - `client.Hit(name, size, seeds, leech, link, desc_link, pub_date, engine_url, plugin, info_hash)` (frozen)
  - `client.PluginInfo(id, name, site, categories: tuple, adult, status, checked_at, error, update_available)` (frozen)
  - `client.SearchUnavailable(Exception)`
  - `client.SearchClient(base_url: str, timeout: float = 35.0, transport=None)` with
    `async search(category, query, disabled: set[str], adult: bool) -> tuple[list[Hit], int, int]` (hits, searched, failed),
    `async plugins() -> list[PluginInfo]`,
    `async resolve(plugin: str, link: str) -> dict` (raises `LookupError` on 400/404),
    `async healthcheck() -> None`

- [ ] **Step 1: Write the failing tests**

`tests/test_search_client.py`:

```python
import json

import httpx
import pytest

from ttt.search.client import (
    QueryError,
    SearchClient,
    SearchUnavailable,
    clean_query,
)

HIT = {"name": "Frieren 01", "size": 1024, "seeds": 5, "leech": 1,
       "link": "magnet:?xt=urn:btih:" + "a" * 40, "desc_link": "https://nyaa.si/view/1",
       "pub_date": 1700000000, "engine_url": "https://nyaa.si", "plugin": "nyaasi",
       "info_hash": "a" * 40}


def client(handler):
    return SearchClient("http://search:8080", transport=httpx.MockTransport(handler))


async def test_search_posts_json_and_parses_hits():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [HIT], "searched": 3, "failed": 1})

    hits, searched, failed = await client(handler).search("anime", "frieren", {"x"}, True)
    assert seen["body"] == {"category": "anime", "query": "frieren", "disabled": ["x"],
                            "adult": True}
    assert (hits[0].name, hits[0].plugin, searched, failed) == ("Frieren 01", "nyaasi", 3, 1)


@pytest.mark.parametrize("bad", [
    {**HIT, "link": "javascript:alert(1)"}, {**HIT, "name": ""}, {**HIT, "name": None},
    {**HIT, "seeds": "many"}, "not a dict",
])
async def test_bad_hits_are_dropped(bad):
    def handler(request):
        return httpx.Response(200, json={"results": [bad, HIT], "searched": 1, "failed": 0})

    hits, _, _ = await client(handler).search("all", "x", set(), False)
    assert [h.name for h in hits] == ["Frieren 01"]


async def test_unsafe_desc_link_is_blanked():
    def handler(request):
        return httpx.Response(200, json={"results": [{**HIT, "desc_link": "javascript:x"}],
                                         "searched": 1, "failed": 0})

    (hit,), _, _ = await client(handler).search("all", "x", set(), False)
    assert hit.desc_link == ""


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(500, json={"error": "boom"}),
    lambda r: httpx.Response(200, content=b"not json"),
    lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)),
])
async def test_service_problems_raise_unavailable(handler):
    with pytest.raises(SearchUnavailable):
        await client(handler).search("all", "x", set(), False)


async def test_plugins_and_resolve():
    def handler(request):
        if request.url.path == "/plugins":
            return httpx.Response(200, json={"plugins": [{
                "id": "nyaasi", "name": "Nyaa", "site": "https://nyaa.si", "categories": ["all"],
                "adult": False, "status": "healthy", "checked_at": 1.0, "error": "",
                "update_available": False}]})
        body = json.loads(request.content)
        if body["plugin"] == "nope":
            return httpx.Response(404, json={"error": "unknown"})
        return httpx.Response(200, json={"magnet": "magnet:?xt=urn:btih:" + "b" * 40})

    c = client(handler)
    (info,) = await c.plugins()
    assert (info.id, info.status, info.categories) == ("nyaasi", "healthy", ("all",))
    assert (await c.resolve("nyaasi", "https://nyaa.si/1"))["magnet"].startswith("magnet:")
    with pytest.raises(LookupError):
        await c.resolve("nope", "https://x/1")


@pytest.mark.parametrize("raw,expected", [
    ("  frieren  ", "frieren"), ("a\x00b\nc", "a b c"), ("x" * 500, "x" * 200),
    ("'); DROP TABLE users; --", "'); DROP TABLE users; --"),
])
def test_clean_query(raw, expected):
    assert clean_query(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00\n"])
def test_empty_query_rejected(raw):
    with pytest.raises(QueryError):
        clean_query(raw)
```

`tests/test_search_history_db.py`:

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


async def test_add_list_get_scoped(db):
    a = await db.add_search(7, "anime", "frieren", 20)
    await db.add_search(8, "all", "ubuntu", 20)
    (entry,) = await db.list_searches(7, 0, 10)
    assert (entry.id, entry.category, entry.query) == (a, "anime", "frieren")
    assert await db.get_search(8, a) is None and await db.count_searches(7) == 1


async def test_keep_newest_n(db):
    ids = [await db.add_search(7, "all", f"q{i}", 3) for i in range(5)]
    assert [e.id for e in await db.list_searches(7, 0, 10)] == list(reversed(ids[-3:]))


async def test_clear_purge_and_user_removal_include_searches(db):
    old = await db.add_search(7, "all", "old", 20)
    await db.add_search(7, "all", "new", 20)
    await db.conn.execute("UPDATE history_searches SET created_at = 0 WHERE id = ?", (old,))
    await db.conn.commit()
    assert await db.purge_history(int(time.time()) - 60) == 1
    await db.clear_history(7)
    assert await db.count_searches(7) == 0
    await db.add_search(8, "all", "x", 20)
    await db.set_status(8, AUTHORIZED)
    await db.delete_user(8)
    assert await db.count_searches(8) == 0
```

Append to `tests/test_config.py`:

```python
def test_search_defaults():
    cfg = load_config(BASE)
    assert (cfg.search_url, cfg.search_session_min, cfg.history_searches) == (
        "http://search:8080", 10, 20)
    with pytest.raises(ConfigError):
        load_config({**BASE, "SEARCH_URL": "file:///etc/passwd"})
```

In `tests/test_sql_injection.py`, inside `test_hostile_text_is_stored_verbatim`, add before `user = await db.get_user(42)`:

```python
    search = await db.add_search(42, "all", payload, 20)
```

and after the `stored = ...` assertion block:

```python
    assert (await db.get_search(42, search)).query == payload
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest -q tests/test_search_client.py tests/test_search_history_db.py tests/test_config.py tests/test_sql_injection.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt.search'` and `AttributeError: ... 'add_search'` / `'search_url'`.

- [ ] **Step 3: Implement**

`src/ttt/config.py` — fields after `history_days: int`:

```python
    search_url: str
    search_session_min: int
    history_searches: int
```

In `load_config`, before `return Config(`:

```python
    search_url = env.get("SEARCH_URL", "http://search:8080").strip().rstrip("/")
    if not search_url.startswith(("http://", "https://")):
        raise ConfigError("SEARCH_URL must be an http(s) URL")
```

and after the `history_days=` line:

```python
        search_url=search_url,
        search_session_min=_int(env, "SEARCH_SESSION_MIN", 10, lo=1, hi=24 * 60),
        history_searches=_int(env, "HISTORY_SEARCHES", 20, lo=1, hi=500),
```

`src/ttt/db.py` — append to `SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS history_searches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    category   TEXT NOT NULL,
    query      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_searches_user ON history_searches (user_id, id);
```

Add after `DownloadEntry`:

```python
@dataclass(frozen=True)
class SearchEntry:
    id: int
    user_id: int
    created_at: int
    category: str
    query: str
```

Change `delete_user`, `clear_history`, `purge_history`:

```python
    async def delete_user(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))
        await self.conn.execute("DELETE FROM history_searches WHERE user_id = ?", (user_id,))
        await self._write("DELETE FROM users WHERE id = ?", (user_id,))
```

```python
    async def clear_history(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM history_searches WHERE user_id = ?", (user_id,))
        await self._write("DELETE FROM history_downloads WHERE user_id = ?", (user_id,))

    async def purge_history(self, before: int) -> int:
        searches = await self.conn.execute(
            "DELETE FROM history_searches WHERE created_at < ?", (before,))
        downloads = await self._write(
            "DELETE FROM history_downloads WHERE created_at < ?", (before,))
        return searches.rowcount + downloads.rowcount
```

Append methods:

```python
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
```

`src/ttt/search/__init__.py`:

```python
"""In-bot torrent search (talks to the separate search container)."""
```

`src/ttt/search/client.py`:

```python
"""Client for the search container's API. Everything it returns is re-validated here."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

MAX_QUERY = 200
MAX_NAME = 300
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class QueryError(Exception):
    pass


class SearchUnavailable(Exception):
    pass


def clean_query(text: str) -> str:
    cleaned = " ".join(_CONTROL.sub(" ", text).split())[:MAX_QUERY].strip()
    if not cleaned:
        raise QueryError("empty query")
    return cleaned


@dataclass(frozen=True)
class Hit:
    name: str
    size: int
    seeds: int
    leech: int
    link: str
    desc_link: str
    pub_date: int
    engine_url: str
    plugin: str
    info_hash: str | None


@dataclass(frozen=True)
class PluginInfo:
    id: str
    name: str
    site: str
    categories: tuple[str, ...]
    adult: bool
    status: str
    checked_at: float
    error: str
    update_available: bool


def _http_url(value) -> str:
    return value if isinstance(value, str) and value.startswith(("http://", "https://")) \
        and len(value) <= 1024 else ""


def _hit(raw) -> Hit | None:
    if not isinstance(raw, dict):
        return None
    name, link = raw.get("name"), raw.get("link")
    if not isinstance(name, str) or not name.strip() or not isinstance(link, str):
        return None
    if not (link.startswith("magnet:?") or _http_url(link)):
        return None
    try:
        size, seeds, leech = int(raw.get("size", -1)), int(raw.get("seeds", 0)), \
            int(raw.get("leech", 0))
        pub_date = int(raw.get("pub_date", -1))
    except (TypeError, ValueError):
        return None
    info_hash = raw.get("info_hash")
    return Hit(
        name=_CONTROL.sub("", name).strip()[:MAX_NAME], size=size, seeds=max(seeds, 0),
        leech=max(leech, 0), link=link, desc_link=_http_url(raw.get("desc_link")),
        pub_date=pub_date, engine_url=_http_url(raw.get("engine_url")),
        plugin=str(raw.get("plugin", ""))[:64],
        info_hash=info_hash if isinstance(info_hash, str) else None,
    )


class SearchClient:
    def __init__(self, base_url: str, timeout: float = 35.0, transport=None):
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    async def _call(self, method: str, path: str, body=None) -> tuple[int, object]:
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport, trust_env=False) as http:
                resp = await http.request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise SearchUnavailable(str(exc)) from exc
        if resp.status_code >= 500:
            raise SearchUnavailable(f"HTTP {resp.status_code}")
        try:
            return resp.status_code, resp.json()
        except ValueError as exc:
            raise SearchUnavailable("bad JSON") from exc

    async def search(self, category: str, query: str, disabled: set[str],
                     adult: bool) -> tuple[list[Hit], int, int]:
        status, data = await self._call("POST", "/search", {
            "category": category, "query": query, "disabled": sorted(disabled),
            "adult": adult})
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        hits = [h for raw in data.get("results", []) if (h := _hit(raw))]
        return hits, int(data.get("searched", 0)), int(data.get("failed", 0))

    async def plugins(self) -> list[PluginInfo]:
        status, data = await self._call("GET", "/plugins")
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        out = []
        for raw in data.get("plugins", []):
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                continue
            out.append(PluginInfo(
                id=raw["id"], name=str(raw.get("name", raw["id"]))[:100],
                site=_http_url(raw.get("site")),
                categories=tuple(str(c) for c in raw.get("categories", [])),
                adult=bool(raw.get("adult")), status=str(raw.get("status", "unknown")),
                checked_at=float(raw.get("checked_at") or 0), error=str(raw.get("error", ""))[:300],
                update_available=bool(raw.get("update_available")),
            ))
        return out

    async def resolve(self, plugin: str, link: str) -> dict:
        status, data = await self._call("POST", "/resolve", {"plugin": plugin, "link": link})
        if status in (400, 404):
            raise LookupError(plugin)
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        return data

    async def healthcheck(self) -> None:
        await self._call("POST", "/healthcheck")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/config.py src/ttt/db.py src/ttt/search tests/test_search_client.py tests/test_search_history_db.py tests/test_config.py tests/test_sql_injection.py
git commit -m "feat(search): add search client, search history storage and settings"
```

---

### Task 2: Sessions and views

**Files:**
- Create: `src/ttt/search/session.py`, `src/ttt/search/views.py`
- Modify: `src/ttt/i18n/en.json`, `src/ttt/i18n/fa.json`
- Create: `tests/test_search_views.py`

**Interfaces:**
- Consumes: Task 1 `Hit`.
- Produces:
  - `session.SearchSession` fields: `id: str, user_id: int, chat_id: int, lang: str | None, category: str | None, query: str | None, state: str, hits: list[Hit], page: int, msg_id: int | None, extra_msgs: list[int], touched: float`; method `touch()`
    - `state` ∈ `"category" | "query" | "searching" | "results"`
  - `session.SessionStore(ttl: float)` with `new(user_id, chat_id, lang) -> tuple[SearchSession, SearchSession | None]` (new, replaced), `current(user_id)`, `get(user_id, sid)`, `end(user_id)`, `expired(now: float) -> list[SearchSession]`
  - `views.PER_PAGE = 10`, `views.CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books")`
  - `views.short(name: str, limit: int) -> str` (escaped)
  - `views.site_of(hit: Hit) -> str`
  - `views.page_numbers(page: int, pages: int) -> list[int | None]`
  - `views.category_menu(sid, lang, adult_enabled)`, `views.ask_query(sid, lang, category)`, `views.searching(lang, query)`, `views.results(sid, lang, category, query, hits, page)`, `views.card(sid, lang, hit, index)`, `views.too_large(sid, lang)`, `views.too_large_buttons(sid, lang)`, `views.nothing_found(sid, lang, query)`, `views.unavailable(sid, lang)`, `views.expired(lang)` — each returns `(text, buttons)` except `too_large_buttons` (buttons only)
  - Callback data: `s:<sid>:cat:<category>` · `s:<sid>:p:<page>` · `s:<sid>:o:<index>` · `s:<sid>:d:<index>` · `s:<sid>:b` · `s:<sid>:again` · `s:<sid>:x` · `s:<sid>:home` · `s:new`

New i18n keys — `en.json`:

```json
  "btn_search": "🔎 Search",
  "btn_search_sites": "🔌 Search sites",
  "search_pick_category": "🔎 What are you looking for? Pick a category, or \"Not sure\" to search every site.",
  "cat_anime": "🎌 Anime",
  "cat_movies": "🎬 Movies",
  "cat_tv": "📺 TV",
  "cat_music": "🎵 Music",
  "cat_games": "🎮 Games",
  "cat_software": "💻 Software",
  "cat_books": "📚 Books",
  "cat_adult": "🔞 Adult",
  "cat_all": "🤷 Not sure (all sites)",
  "search_ask_query": "{category}\nWhat should I search for? Send the name.",
  "search_empty": "Send some text to search for.",
  "search_running": "🔎 Searching for <b>{query}</b>… this can take up to 20 seconds.",
  "search_results_title": "🔎 <b>{query}</b> · {category} · {count} results · page {page}/{pages}",
  "search_nothing": "Nothing found for <b>{query}</b>.",
  "search_unavailable": "Search isn't available right now. Try again later, or send a torrent directly.",
  "search_expired": "This search has expired.",
  "search_card": "📦 <b>{name}</b>\nSize: {size}\nSeeds: {seeds} · Leechers: {leech}\nUploaded: {date}\nSite: {site}\n{page}",
  "search_open_page": "Open the page on {site}",
  "btn_download": "⬇️ Download",
  "btn_back_results": "⬅️ Back to results",
  "btn_main_menu": "🏠 Main menu",
  "btn_search_again": "🔎 Search again",
  "btn_categories": "⬅️ Categories",
  "search_download_anchor": "⬇️ {name}",
```

`fa.json`:

```json
  "btn_search": "🔎 جستجو",
  "btn_search_sites": "🔌 سایت‌های جستجو",
  "search_pick_category": "🔎 دنبال چه هستید؟ یک دسته را انتخاب کنید، یا «مطمئن نیستم» را بزنید تا همهٔ سایت‌ها جستجو شوند.",
  "cat_anime": "🎌 انیمه",
  "cat_movies": "🎬 فیلم",
  "cat_tv": "📺 سریال",
  "cat_music": "🎵 موسیقی",
  "cat_games": "🎮 بازی",
  "cat_software": "💻 نرم‌افزار",
  "cat_books": "📚 کتاب",
  "cat_adult": "🔞 بزرگسالان",
  "cat_all": "🤷 مطمئن نیستم (همهٔ سایت‌ها)",
  "search_ask_query": "{category}\nچه چیزی جستجو شود؟ اسمش را بفرستید.",
  "search_empty": "متنی برای جستجو بفرستید.",
  "search_running": "🔎 در حال جستجوی <b>{query}</b>… ممکن است تا ۲۰ ثانیه طول بکشد.",
  "search_results_title": "🔎 <b>{query}</b> · {category} · {count} نتیجه · صفحه {page}/{pages}",
  "search_nothing": "برای <b>{query}</b> چیزی پیدا نشد.",
  "search_unavailable": "جستجو الان در دسترس نیست. بعداً دوباره امتحان کنید یا تورنت را مستقیم بفرستید.",
  "search_expired": "این جستجو منقضی شده است.",
  "search_card": "📦 <b>{name}</b>\nحجم: {size}\nسید: {seeds} · لیچر: {leech}\nتاریخ انتشار: {date}\nسایت: {site}\n{page}",
  "search_open_page": "باز کردن صفحه در {site}",
  "btn_download": "⬇️ دانلود",
  "btn_back_results": "⬅️ بازگشت به نتایج",
  "btn_main_menu": "🏠 منوی اصلی",
  "btn_search_again": "🔎 جستجوی دوباره",
  "btn_categories": "⬅️ دسته‌ها",
  "search_download_anchor": "⬇️ {name}",
```

- [ ] **Step 1: Write the failing tests**

`tests/test_search_views.py`:

```python
import pytest

from ttt.search import views
from ttt.search.client import Hit
from ttt.search.session import SessionStore


def hit(i=0, name="Frieren 01", size=1024, desc="https://nyaa.si/view/1"):
    return Hit(name, size, 10 - i, 1, "magnet:?xt=urn:btih:" + f"{i:040x}", desc, 1700000000,
               "https://nyaa.si", "nyaasi", f"{i:040x}")


def datas(buttons):
    return [b.type.data.decode() for row in buttons for b in row]


def texts(buttons):
    return [b.text for row in buttons for b in row]


def test_store_one_session_per_user_and_expiry():
    store = SessionStore(ttl=600)
    first, replaced = store.new(7, 7, "en")
    assert replaced is None
    second, replaced = store.new(7, 7, "en")
    assert replaced is first and store.current(7) is second
    assert store.get(7, first.id) is None and store.get(7, second.id) is second
    assert store.get(8, second.id) is None  # another user's session id
    second.touched -= 601
    assert store.expired(now=second.touched + 601 + 1) == [second]
    assert store.current(7) is None


def test_category_menu_hides_adult_when_off():
    _, on = views.category_menu("abc", "en", adult_enabled=True)
    _, off = views.category_menu("abc", "en", adult_enabled=False)
    assert "s:abc:cat:adult" in datas(on) and "s:abc:cat:adult" not in datas(off)
    assert "s:abc:cat:all" in datas(off) and "s:abc:x" in datas(off)


def test_results_page_numbers_and_nav():
    hits = [hit(i) for i in range(25)]
    text, buttons = views.results("abc", "en", "anime", "frieren", hits, page=1)
    assert "page 2/3" in text and "11. " in text and "20. " in text and "21. " not in text
    d = datas(buttons)
    assert "s:abc:o:10" in d and "s:abc:o:19" in d and "s:abc:o:20" not in d
    assert {"s:abc:p:0", "s:abc:p:2", "s:abc:again", "s:abc:x"} <= set(d)
    assert all(len(x.encode()) <= 64 for x in d)


@pytest.mark.parametrize("page,pages,expected", [
    (0, 1, [0]), (0, 3, [0, 1, 2]), (0, 10, [0, 1, None, 9]), (5, 10, [0, None, 4, 5, 6, None, 9]),
    (9, 10, [0, None, 8, 9]),
])
def test_page_numbers(page, pages, expected):
    assert views.page_numbers(page, pages) == expected


@pytest.mark.parametrize("name", ["<b>bold</b> [x](https://evil.example)", "ن" * 3000,
                                  "a‮b"])
def test_hostile_names_escaped_and_short(name):
    hits = [hit(i, name=name) for i in range(10)]
    text, _ = views.results("abc", "fa", "all", name, hits, 0)
    assert "<b>bold</b>" not in text and len(text) < 4096
    card, buttons = views.card("abc", "en", hit(0, name=name), 0)
    assert "<b>bold</b>" not in card and len(card) < 4096
    assert datas(buttons) == ["s:abc:d:0", "s:abc:b", "s:abc:x"]


def test_card_links_only_http_pages():
    text, _ = views.card("abc", "en", hit(0, desc='https://nyaa.si/view/1?a="x"'), 0)
    assert 'href="https://nyaa.si/view/1?a=&quot;x&quot;"' in text
    text, _ = views.card("abc", "en", hit(0, desc=""), 0)
    assert "href" not in text


def test_too_large_never_mentions_sizes():
    text, buttons = views.too_large("abc", "en")
    assert "too large" in text and "GB" not in text and "MB" not in text
    assert datas(buttons) == ["s:abc:b", "s:abc:home"]
    assert texts(views.too_large_buttons("abc", "fa")) == ["⬅️ بازگشت به نتایج", "🏠 منوی اصلی"]


def test_expired_offers_a_new_search():
    _, buttons = views.expired("en")
    assert datas(buttons) == ["s:new"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest -q tests/test_search_views.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt.search.views'`.

- [ ] **Step 3: Implement** (and add the i18n keys above to both JSON files)

`src/ttt/search/session.py`:

```python
"""In-memory search sessions: one per user, forgotten after an idle timeout."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

from .client import Hit


@dataclass(eq=False)
class SearchSession:
    id: str
    user_id: int
    chat_id: int
    lang: str | None
    category: str | None = None
    query: str | None = None
    state: str = "category"  # category | query | searching | results
    hits: list[Hit] = field(default_factory=list)
    page: int = 0
    msg_id: int | None = None  # the menu message, edited in place
    extra_msgs: list[int] = field(default_factory=list)  # user's query etc., deleted at the end
    touched: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.touched = time.time()


class SessionStore:
    def __init__(self, ttl: float):
        self._ttl = ttl
        self._by_user: dict[int, SearchSession] = {}

    def new(self, user_id: int, chat_id: int, lang: str | None):
        replaced = self._by_user.get(user_id)
        session = SearchSession(secrets.token_hex(4), user_id, chat_id, lang)
        self._by_user[user_id] = session
        return session, replaced

    def current(self, user_id: int) -> SearchSession | None:
        return self._by_user.get(user_id)

    def get(self, user_id: int, sid: str) -> SearchSession | None:
        session = self._by_user.get(user_id)
        return session if session is not None and session.id == sid else None

    def end(self, user_id: int) -> SearchSession | None:
        return self._by_user.pop(user_id, None)

    def expired(self, now: float) -> list[SearchSession]:
        gone = [s for s in self._by_user.values() if now - s.touched > self._ttl]
        for session in gone:
            del self._by_user[session.user_id]
        return gone
```

`src/ttt/search/views.py`:

```python
"""Search menus rendered as (text, buttons). Pure: no Telegram calls."""

from __future__ import annotations

import html
import time
from urllib.parse import urlsplit

from telethon import Button

from .. import fmt
from ..i18n import t
from .client import Hit

PER_PAGE = 10
CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books")
NAME_IN_LIST = 70
NAME_IN_CARD = 300
_BIDI = dict.fromkeys(map(ord, "‪‫‬‭‮⁦⁧⁨⁩"))


def _cb(sid: str, *parts) -> bytes:
    return ":".join(("s", sid, *map(str, parts))).encode()


def short(name: str, limit: int) -> str:
    name = name.translate(_BIDI)
    if len(name) > limit:
        name = name[: limit - 1] + "…"
    return fmt.esc(name)


def site_of(hit: Hit) -> str:
    host = urlsplit(hit.engine_url or hit.desc_link).hostname or hit.plugin
    return fmt.esc(host.removeprefix("www."))


def _pages(count: int) -> int:
    return max(1, -(-count // PER_PAGE))


def page_numbers(page: int, pages: int) -> list[int | None]:
    """Page buttons: all when few; otherwise first, last and neighbours with gaps (None)."""
    if pages <= 7:
        return list(range(pages))
    wanted = sorted({0, pages - 1, page - 1, page, page + 1} & set(range(pages)))
    out: list[int | None] = []
    for n in wanted:
        if out and n - out[-1] > 1:
            out.append(None)
        out.append(n)
    return out


def category_menu(sid: str, lang, adult_enabled: bool):
    names = [*CATEGORIES, "adult"] if adult_enabled else list(CATEGORIES)
    buttons = [Button.inline(t(lang, f"cat_{c}"), _cb(sid, "cat", c)) for c in names]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([Button.inline(t(lang, "cat_all"), _cb(sid, "cat", "all"))])
    rows.append([Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))])
    return t(lang, "search_pick_category"), rows


def ask_query(sid: str, lang, category: str):
    return (t(lang, "search_ask_query", category=t(lang, f"cat_{category}")),
            [[Button.inline(t(lang, "btn_categories"), _cb(sid, "again")),
              Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]])


def searching(lang, query: str):
    return t(lang, "search_running", query=short(query, 60)), None


def results(sid: str, lang, category: str, query: str, hits: list[Hit], page: int):
    pages = _pages(len(hits))
    page = min(max(page, 0), pages - 1)
    start = page * PER_PAGE
    lines = [t(lang, "search_results_title", query=short(query, 60),
               category=t(lang, f"cat_{category}"), count=len(hits), page=page + 1,
               pages=pages), ""]
    numbers = []
    for index, h in enumerate(hits[start:start + PER_PAGE], start=start):
        size = fmt.size(h.size) if h.size >= 0 else "?"
        lines.append(f"{index + 1}. {short(h.name, NAME_IN_LIST)}\n"
                     f"      {size} · 🌱 {h.seeds} · {site_of(h)}")
        numbers.append(Button.inline(str(index + 1), _cb(sid, "o", index)))
    rows = [numbers[i:i + 5] for i in range(0, len(numbers), 5)]
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(Button.inline("«", _cb(sid, "p", page - 1)))
        for n in page_numbers(page, pages):
            if n is None:
                continue
            label = f"·{n + 1}·" if n == page else str(n + 1)
            nav.append(Button.inline(label, _cb(sid, "p", n)))
        if page < pages - 1:
            nav.append(Button.inline("»", _cb(sid, "p", page + 1)))
        rows.append(nav)
    rows.append([Button.inline(t(lang, "btn_search_again"), _cb(sid, "again")),
                 Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))])
    return "\n".join(lines), rows


def _date(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts > 0 else "—"


def card(sid: str, lang, hit: Hit, index: int):
    site = site_of(hit)
    page = (f'<a href="{html.escape(hit.desc_link, quote=True)}">'
            f'{t(lang, "search_open_page", site=site)}</a>') if hit.desc_link else ""
    text = t(lang, "search_card", name=short(hit.name, NAME_IN_CARD),
             size=fmt.size(hit.size) if hit.size >= 0 else "?", seeds=hit.seeds,
             leech=hit.leech, date=_date(hit.pub_date), site=site, page=page)
    return text, [[Button.inline(t(lang, "btn_download"), _cb(sid, "d", index))],
                  [Button.inline(t(lang, "btn_back_results"), _cb(sid, "b")),
                   Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]]


def too_large_buttons(sid: str, lang):
    return [[Button.inline(t(lang, "btn_back_results"), _cb(sid, "b"))],
            [Button.inline(t(lang, "btn_main_menu"), _cb(sid, "home"))]]


def too_large(sid: str, lang):
    return t(lang, "err_too_large"), too_large_buttons(sid, lang)


def _retry(sid: str, lang):
    return [[Button.inline(t(lang, "btn_search_again"), _cb(sid, "again")),
             Button.inline(t(lang, "btn_cancel"), _cb(sid, "x"))]]


def nothing_found(sid: str, lang, query: str):
    return t(lang, "search_nothing", query=short(query, 60)), _retry(sid, lang)


def unavailable(sid: str, lang):
    return t(lang, "search_unavailable"), _retry(sid, lang)


def expired(lang):
    return t(lang, "search_expired"), [[Button.inline(t(lang, "btn_search_again"), b"s:new")]]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass (the i18n parity test covers the new keys).

- [ ] **Step 5: Commit**

```bash
git add src/ttt/search/session.py src/ttt/search/views.py src/ttt/i18n/en.json src/ttt/i18n/fa.json tests/test_search_views.py
git commit -m "feat(search): add search sessions and menu views"
```

---

### Task 3: Search menu flow and download handoff

**Files:**
- Create: `src/ttt/search/settings.py`, `src/ttt/search/menu.py`, `tests/test_search_menu.py`
- Modify: `src/ttt/jobs.py` (`submit` signature, `Job` field, `_finish` edit)
- Modify: `tests/test_jobs.py`

**Interfaces:**
- Consumes: Tasks 1–2; `JobManager.submit`; `Storage.snapshot().capacity`; `parse_magnet`, `parse_torrent_bytes`, `fetch_torrent`, `InvalidTorrent`.
- Produces:
  - `JobManager.submit(user_id, chat_id, lang, msg_id, get_source, too_large_buttons=None)`; `Job.too_large_buttons`
  - `settings.SearchSettings(db)`: `async disabled() -> set[str]`, `async toggle(plugin_id) -> bool`, `async adult() -> bool` (default True), `async set_adult(on: bool)`, `async states() -> dict`, `async save_states(states: dict)`
  - `menu.SearchMenu(db, client, search, jobs, storage, store, settings, *, history_keep: int, max_torrent_bytes: int, fetch=fetch_torrent)` with
    `awaiting_query(user_id) -> bool`, `async open(chat_id, user)`, `async on_query(event, user, text)`, `async start_search(chat_id, user, category, query)`, `async on_callback(event, user)`, `async end(user_id)`, `async expire_loop(every: float = 30.0)`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_jobs.py`:

```python
async def test_too_large_job_can_carry_extra_buttons(env):
    env.disk["free"] = 5 * KB
    source = parse_magnet(f"magnet:?xt=urn:btih:{HASH_A}")

    async def get_source():
        return source

    marker = [["back-to-results"]]
    await env.jobs.submit(10, 10, "en", 1, get_source, too_large_buttons=marker)
    job = env.jobs.by_user[10]
    await asyncio.wait_for(job.task, 5)
    assert env.client.buttons[job.status_msg] == marker
```

and change `FakeClient.edit_message` in the same file to remember buttons:

```python
    async def edit_message(self, chat_id, msg_id, text, **kwargs):
        self.texts[msg_id] = text
        self.buttons[msg_id] = kwargs.get("buttons")
```

(add `self.buttons: dict[int, object] = {}` to `FakeClient.__init__`).

`tests/test_search_menu.py`:

```python
import base64
import types

import pytest

from ttt.db import AUTHORIZED, Database, User
from ttt.search import views
from ttt.search.client import Hit, SearchUnavailable
from ttt.search.menu import SearchMenu
from ttt.search.session import SessionStore
from ttt.search.settings import SearchSettings
from ttt.torrent.validate import InvalidTorrent

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


def hit(i=0, link=MAGNET, size=1024, plugin="nyaasi"):
    return Hit(f"Show {i}", size, 5, 1, link, "https://nyaa.si/view/1", 1700000000,
               "https://nyaa.si", plugin, None)


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.deleted = [], {}, []
        self._next = 100

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.sent.append((self._next, text, kw.get("buttons")))
        return types.SimpleNamespace(id=self._next)

    async def edit_message(self, chat_id, msg_id, text, **kw):
        self.edits[msg_id] = (text, kw.get("buttons"))

    async def delete_messages(self, chat_id, ids):
        self.deleted.extend(ids)


class FakeSearch:
    def __init__(self, hits=None, fail=False, resolve=None):
        self.hits, self.fail, self.resolved = hits or [], fail, resolve
        self.calls = []

    async def search(self, category, query, disabled, adult):
        self.calls.append((category, query, disabled, adult))
        if self.fail:
            raise SearchUnavailable("down")
        return self.hits, 3, 0

    async def resolve(self, plugin, link):
        if self.resolved is None:
            raise LookupError(plugin)
        return self.resolved


class FakeJobs:
    def __init__(self):
        self.calls = []

    async def submit(self, user_id, chat_id, lang, msg_id, get_source, too_large_buttons=None):
        self.calls.append(types.SimpleNamespace(user_id=user_id, msg_id=msg_id,
                                                get_source=get_source,
                                                buttons=too_large_buttons))


class FakeStorage:
    def __init__(self, capacity=10**12):
        self.capacity = capacity

    async def snapshot(self):
        return types.SimpleNamespace(capacity=self.capacity)


class Event:
    def __init__(self, data, chat_id=7, event_id=1):
        self.data = data.encode() if isinstance(data, str) else data
        self.chat_id, self.id = chat_id, event_id
        self.answers, self.edits = [], []

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))

    async def edit(self, text, buttons=None, **kw):
        self.edits.append((text, buttons))

    async def respond(self, text, **kw):
        return types.SimpleNamespace(id=999)


@pytest.fixture
async def env(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    await db.set_status(7, AUTHORIZED)
    ns = types.SimpleNamespace(db=db, tg=FakeTelegram(), search=FakeSearch([hit(i) for i in range(12)]),
                               jobs=FakeJobs(), storage=FakeStorage(), store=SessionStore(600),
                               settings=SearchSettings(db), fetched=[])

    async def fetch(url, max_bytes):
        ns.fetched.append(url)
        raise InvalidTorrent()

    ns.menu = SearchMenu(db, ns.tg, ns.search, ns.jobs, ns.storage, ns.store, ns.settings,
                         history_keep=20, max_torrent_bytes=5_000_000, fetch=fetch)
    ns.user = User(7, "alice", "Alice", "en", AUTHORIZED)
    yield ns
    await db.close()


def cb(env, action):
    return Event(f"s:{env.store.current(7).id}:{action}")


async def to_results(env, category="anime", query="frieren"):
    await env.menu.open(7, env.user)
    await env.menu.on_callback(cb(env, f"cat:{category}"), env.user)
    assert env.menu.awaiting_query(7)
    await env.menu.on_query(Event(b"", event_id=50), env.user, query)
    return env.store.current(7)


async def test_full_flow_records_history_and_shows_results(env):
    session = await to_results(env)
    assert env.search.calls == [("anime", "frieren", set(), True)]
    text, _ = env.tg.edits[session.msg_id]
    assert "page 1/2" in text and not env.menu.awaiting_query(7)
    (entry,) = await env.db.list_searches(7, 0, 10)
    assert (entry.category, entry.query) == ("anime", "frieren")


async def test_query_is_cleaned_before_search_and_storage(env):
    await to_results(env, query="  a\x00b  " + "x" * 500)
    (_, query, _, _), = env.search.calls
    assert query.startswith("a b") and len(query) == 200


async def test_paging_opening_and_back(env):
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "p:1"), env.user)
    assert "page 2/2" in env.tg.edits[session.msg_id][0]
    await env.menu.on_callback(cb(env, "o:11"), env.user)
    assert "Show 11" in env.tg.edits[session.msg_id][0]
    await env.menu.on_callback(cb(env, "b"), env.user)
    assert "page 2/2" in env.tg.edits[session.msg_id][0]


async def test_download_magnet_hands_off_to_jobs(env):
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    (call,) = env.jobs.calls
    assert call.user_id == 7 and env.tg.sent[-1][1] == "⬇️ Show 0"
    assert (await call.get_source()).kind == "magnet"
    assert [b.type.data for row in call.buttons for b in row][0].endswith(b":b")


async def test_download_via_plugin_resolve_torrent_bytes(env, make_torrent):
    data, info_hash = make_torrent()
    env.search.hits = [hit(0, link="https://site.example/t/1")]
    env.search.resolved = {"torrent_b64": base64.b64encode(data).decode()}
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    assert (await env.jobs.calls[0].get_source()).info_hash == info_hash


async def test_resolve_junk_ends_as_not_a_torrent(env):
    env.search.hits = [hit(0, link="https://site.example/t/1")]
    env.search.resolved = {"torrent_b64": "%%% not base64"}
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    with pytest.raises(InvalidTorrent):
        await env.jobs.calls[0].get_source()


async def test_unresolvable_plugin_falls_back_to_safe_fetch(env):
    env.search.hits = [hit(0, link="https://site.example/t/1.torrent")]
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    with pytest.raises(InvalidTorrent):
        await env.jobs.calls[0].get_source()
    assert env.fetched == ["https://site.example/t/1.torrent"]


async def test_reported_size_too_large_is_refused_before_download(env):
    env.storage.capacity = 100
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    text, buttons = env.tg.edits[session.msg_id]
    assert "too large" in text and env.jobs.calls == []
    assert [b.type.data.decode().rsplit(":", 1)[1] for row in buttons for b in row] == [
        "b", "home"]


async def test_unknown_reported_size_goes_to_the_exact_check(env):
    env.storage.capacity = 100
    env.search.hits = [hit(0, size=-1)]
    await to_results(env)
    await env.menu.on_callback(cb(env, "d:0"), env.user)
    assert len(env.jobs.calls) == 1


async def test_service_down(env):
    env.search.fail = True
    session = await to_results(env)
    assert "isn't available" in env.tg.edits[session.msg_id][0]


async def test_nothing_found(env):
    env.search.hits = []
    session = await to_results(env)
    assert "Nothing found" in env.tg.edits[session.msg_id][0]


@pytest.mark.parametrize("action", ["o:12", "o:-1", "o:x", "d:99", "p:abc", "cat:nope", "zz", ""])
async def test_forged_actions_are_ignored(env, action):
    session = await to_results(env)
    before = dict(env.tg.edits)
    event = cb(env, action)
    await env.menu.on_callback(event, env.user)
    assert env.tg.edits == before and env.jobs.calls == []
    assert len(event.answers) == 1 and env.store.current(7) is session


async def test_adult_category_rejected_when_off(env):
    await env.settings.set_adult(False)
    await env.menu.open(7, env.user)
    await env.menu.on_callback(cb(env, "cat:adult"), env.user)
    assert not env.menu.awaiting_query(7)


async def test_stale_session_buttons_say_expired(env):
    await env.menu.open(7, env.user)
    old = env.store.current(7).id
    await env.menu.open(7, env.user)  # replaces the first session
    event = Event(f"s:{old}:cat:anime")
    await env.menu.on_callback(event, env.user)
    assert event.edits and "expired" in event.edits[0][0]


async def test_cancel_and_main_menu_end_session_and_delete_messages(env):
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "x"), env.user)
    assert env.store.current(7) is None
    assert session.msg_id in env.tg.deleted and 50 in env.tg.deleted  # the user's query too
    session = await to_results(env)
    await env.menu.on_callback(cb(env, "home"), env.user)
    assert env.store.current(7) is None and session.msg_id in env.tg.deleted


async def test_new_search_replaces_and_cleans_the_old_one(env):
    first = await to_results(env)
    await env.menu.open(7, env.user)
    assert first.msg_id in env.tg.deleted and env.store.current(7) is not first


async def test_expiry_deletes_messages(env):
    session = await to_results(env)
    session.touched -= 10_000
    await env.menu.expire_once()
    assert session.msg_id in env.tg.deleted and env.store.current(7) is None


async def test_rerun_from_history(env):
    await env.menu.start_search(7, env.user, "movies", "dune")
    assert env.search.calls == [("movies", "dune", set(), True)]


def test_views_used_by_menu_exist():
    assert callable(views.results) and callable(views.too_large_buttons)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest -q tests/test_search_menu.py tests/test_jobs.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt.search.menu'` and `TypeError: ... unexpected keyword argument 'too_large_buttons'`.

- [ ] **Step 3: Implement**

`src/ttt/jobs.py`:
- `Job` gains `too_large_buttons: list | None = None`.
- `submit(self, user_id, chat_id, lang, msg_id, get_source, too_large_buttons=None)`; after `job = Job(...)` add `job.too_large_buttons = too_large_buttons`.
- In `_finish`, replace `await self._edit(job.chat_id, job.status_msg, t(job.lang, key, **kwargs))` with:

```python
            buttons = (job.too_large_buttons
                       if key in ("err_too_large", "err_too_large_now") else None)
            await self._edit(job.chat_id, job.status_msg, t(job.lang, key, **kwargs), buttons)
```

`src/ttt/search/settings.py`:

```python
"""Admin-controlled search settings, stored in SQLite."""

from __future__ import annotations

import json

from ..db import Database

DISABLED_KEY = "search_disabled_plugins"
ADULT_KEY = "search_adult_enabled"
STATES_KEY = "search_plugin_states"


class SearchSettings:
    def __init__(self, db: Database):
        self._db = db

    async def _json(self, key: str, default):
        raw = await self._db.get_setting(key)
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    async def disabled(self) -> set[str]:
        value = await self._json(DISABLED_KEY, [])
        return {str(v) for v in value} if isinstance(value, list) else set()

    async def toggle(self, plugin_id: str) -> bool:
        disabled = await self.disabled()
        disabled ^= {plugin_id}
        await self._db.set_setting(DISABLED_KEY, json.dumps(sorted(disabled)))
        return plugin_id in disabled

    async def adult(self) -> bool:
        return await self._db.get_setting(ADULT_KEY) != "0"  # on unless turned off

    async def set_adult(self, on: bool) -> None:
        await self._db.set_setting(ADULT_KEY, "1" if on else "0")

    async def states(self) -> dict:
        value = await self._json(STATES_KEY, {})
        return value if isinstance(value, dict) else {}

    async def save_states(self, states: dict) -> None:
        await self._db.set_setting(STATES_KEY, json.dumps(states))
```

`src/ttt/search/menu.py`:

```python
"""🔎 Search: category → query → results → card → download (existing pipeline)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import time

from telethon import errors

from ..db import Database, User
from ..i18n import t
from ..torrent.fetch import fetch_torrent
from ..torrent.validate import InvalidTorrent, TorrentSource, parse_magnet, parse_torrent_bytes
from . import views
from .client import Hit, QueryError, SearchUnavailable, clean_query
from .session import SearchSession, SessionStore
from .settings import SearchSettings

log = logging.getLogger(__name__)
CATEGORY_CHOICES = (*views.CATEGORIES, "adult", "all")


def _index(value: str, size: int) -> int | None:
    return int(value) if value.isdecimal() and value.isascii() and int(value) < size else None


class SearchMenu:
    def __init__(self, db: Database, client, search, jobs, storage, store: SessionStore,
                 settings: SearchSettings, *, history_keep: int, max_torrent_bytes: int,
                 fetch=fetch_torrent):
        self.db = db
        self.client = client
        self.search = search
        self.jobs = jobs
        self.storage = storage
        self.store = store
        self.settings = settings
        self.history_keep = history_keep
        self.max_bytes = max_torrent_bytes
        self.fetch = fetch

    # --- messages ---------------------------------------------------------

    async def _show(self, session: SearchSession, text: str, buttons) -> None:
        try:
            await self.client.edit_message(session.chat_id, session.msg_id, text,
                                           buttons=buttons, parse_mode="html",
                                           link_preview=False)
        except errors.MessageNotModifiedError:
            pass

    async def _delete(self, session: SearchSession) -> None:
        ids = [i for i in (session.msg_id, *session.extra_msgs) if i is not None]
        if ids:
            try:
                await self.client.delete_messages(session.chat_id, ids)
            except Exception:
                log.debug("could not delete search messages", exc_info=True)

    async def end(self, user_id: int) -> None:
        session = self.store.end(user_id)
        if session is not None:
            await self._delete(session)

    # --- entry points -----------------------------------------------------

    def awaiting_query(self, user_id: int) -> bool:
        session = self.store.current(user_id)
        return session is not None and session.state == "query"

    async def _new(self, chat_id: int, user: User) -> SearchSession:
        session, replaced = self.store.new(user.id, chat_id, user.lang)
        if replaced is not None:
            await self._delete(replaced)
        return session

    async def open(self, chat_id: int, user: User) -> None:
        session = await self._new(chat_id, user)
        text, buttons = views.category_menu(session.id, user.lang, await self.settings.adult())
        msg = await self.client.send_message(chat_id, text, buttons=buttons, parse_mode="html")
        session.msg_id = msg.id

    async def on_query(self, event, user: User, text: str) -> None:
        session = self.store.current(user.id)
        if session is None:
            return
        session.extra_msgs.append(event.id)
        session.touch()
        try:
            session.query = clean_query(text)
        except QueryError:
            reply = await event.respond(t(user.lang, "search_empty"))
            session.extra_msgs.append(reply.id)
            return
        await self._run(session)

    async def start_search(self, chat_id: int, user: User, category: str, query: str) -> None:
        session = await self._new(chat_id, user)
        session.category = category if category in CATEGORY_CHOICES else "all"
        session.query = clean_query(query)
        text, _ = views.searching(user.lang, session.query)
        msg = await self.client.send_message(chat_id, text, parse_mode="html")
        session.msg_id = msg.id
        await self._run(session)

    async def _run(self, session: SearchSession) -> None:
        lang = session.lang
        session.state = "searching"
        await self._show(session, *views.searching(lang, session.query))
        await self.db.add_search(session.user_id, session.category, session.query,
                                 self.history_keep)
        try:
            hits, searched, failed = await self.search.search(
                session.category, session.query, await self.settings.disabled(),
                await self.settings.adult())
        except SearchUnavailable:
            hits, searched, failed = [], 0, 0
            unavailable = True
        else:
            unavailable = bool(searched) and failed == searched and not hits
        if self.store.get(session.user_id, session.id) is not session:
            return  # replaced or cancelled while searching
        session.hits, session.page, session.state = hits, 0, "results"
        if unavailable:
            await self._show(session, *views.unavailable(session.id, lang))
        elif not hits:
            await self._show(session, *views.nothing_found(session.id, lang, session.query))
        else:
            await self._show(session, *views.results(session.id, lang, session.category,
                                                     session.query, hits, 0))

    # --- callbacks ----------------------------------------------------------

    async def on_callback(self, event, user: User) -> None:
        parts = event.data.decode(errors="ignore").split(":")
        if parts[1:] == ["new"]:
            await event.answer()
            await self.open(event.chat_id, user)
            return
        session = self.store.get(user.id, parts[1]) if len(parts) >= 3 else None
        if session is None:
            if len(parts) >= 3:
                text, buttons = views.expired(user.lang)
                try:
                    await event.edit(text, buttons=buttons)
                except Exception:
                    log.debug("could not mark search expired", exc_info=True)
            await event.answer()
            return
        session.touch()
        lang = session.lang
        action, args = parts[2], parts[3:]
        match action, args:
            case "cat", [category] if category in CATEGORY_CHOICES and (
                    category != "adult" or await self.settings.adult()):
                session.category, session.state = category, "query"
                await self._show(session, *views.ask_query(session.id, lang, category))
            case "p", [page] if session.hits and _index(page, 10_000) is not None:
                session.page = int(page)
                await self._show(session, *views.results(session.id, lang, session.category,
                                                         session.query, session.hits,
                                                         session.page))
            case "o", [index] if (i := _index(index, len(session.hits))) is not None:
                await self._show(session, *views.card(session.id, lang, session.hits[i], i))
            case "d", [index] if (i := _index(index, len(session.hits))) is not None:
                await self._download(session, user, session.hits[i])
            case "b", [] if session.hits:
                await self._show(session, *views.results(session.id, lang, session.category,
                                                         session.query, session.hits,
                                                         session.page))
            case "again", []:
                session.category, session.query, session.state = None, None, "category"
                await self._show(session, *views.category_menu(session.id, lang,
                                                               await self.settings.adult()))
            case ("x" | "home"), []:
                await self.end(user.id)
            case _:
                pass  # forged or stale button
        await event.answer()

    # --- downloading --------------------------------------------------------

    async def _download(self, session: SearchSession, user: User, hit: Hit) -> None:
        lang = session.lang
        snap = await self.storage.snapshot()
        if hit.size > 0 and hit.size > snap.capacity:
            await self._show(session, *views.too_large(session.id, lang))
            return
        anchor = await self.client.send_message(
            session.chat_id, t(lang, "search_download_anchor",
                               name=views.short(hit.name, views.NAME_IN_CARD)),
            parse_mode="html")

        async def get_source() -> TorrentSource:
            return await self._source(hit)

        await self.jobs.submit(user.id, session.chat_id, lang or "en", anchor.id, get_source,
                               too_large_buttons=views.too_large_buttons(session.id, lang))

    async def _source(self, hit: Hit) -> TorrentSource:
        if hit.link.startswith("magnet:?"):
            return parse_magnet(hit.link)
        try:
            resolved = await self.search.resolve(hit.plugin, hit.link)
        except (LookupError, SearchUnavailable):
            resolved = {}
        if isinstance(resolved.get("magnet"), str):
            return parse_magnet(resolved["magnet"])
        if isinstance(resolved.get("torrent_b64"), str):
            try:
                data = base64.b64decode(resolved["torrent_b64"], validate=True)
            except (binascii.Error, ValueError):
                raise InvalidTorrent() from None
            return parse_torrent_bytes(data, self.max_bytes)
        return await self.fetch(hit.link, self.max_bytes)  # SSRF-safe direct .torrent fetch

    # --- expiry -------------------------------------------------------------

    async def expire_once(self) -> None:
        for session in self.store.expired(time.time()):
            await self._delete(session)

    async def expire_loop(self, every: float = 30.0) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                await self.expire_once()
            except Exception:
                log.exception("search session expiry failed")
```

Note: `SessionStore.expired()` compares `now - touched > ttl`; tests set `touched` back 10,000 s with a 600 s ttl.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest -q && ruff check src tests`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/jobs.py src/ttt/search/settings.py src/ttt/search/menu.py tests/test_search_menu.py tests/test_jobs.py
git commit -m "feat(search): add search menu flow with download handoff"
```

---

### Task 4: Search history in 🕘 History

**Files:**
- Modify: `src/ttt/history_menu.py`, `src/ttt/i18n/en.json`, `src/ttt/i18n/fa.json`
- Modify: `tests/test_history_menu.py`

**Interfaces:**
- Consumes: Task 1 `list_searches/count_searches/get_search`; Task 3 `SearchMenu.start_search`.
- Produces: `HistoryMenu(db, client, jobs, max_torrent_bytes, rerun_search=None)` where `rerun_search: Callable[[int, User, str, str], Awaitable[None]]`; `render_searches(entries, total, page, lang)`; callback data `h:s:<page>` (searches list), `h:q:<id>` (run again). Both lists show a tab row `[📥 Downloads] [🔎 Searches]`.

New i18n keys — `en.json`:

```json
  "history_tab_downloads": "📥 Downloads",
  "history_tab_searches": "🔎 Searches",
  "history_searches_title": "🕘 <b>Your searches</b> · page {page}/{pages}\nTap one to search again.",
  "history_searches_empty": "🕘 You haven't searched for anything yet.",
```

`fa.json`:

```json
  "history_tab_downloads": "📥 دانلودها",
  "history_tab_searches": "🔎 جستجوها",
  "history_searches_title": "🕘 <b>جستجوهای شما</b> · صفحه {page}/{pages}\nبرای جستجوی دوباره روی هر کدام بزنید.",
  "history_searches_empty": "🕘 هنوز چیزی جستجو نکرده‌اید.",
```

- [ ] **Step 1: Write the failing tests** — append to `tests/test_history_menu.py`:

```python
from ttt.history_menu import render_searches  # noqa: E402
from ttt.db import SearchEntry  # noqa: E402


def test_tabs_on_both_lists():
    _, dl = render_list([entry(1)], total=1, page=0, lang="en")
    _, se = render_searches([SearchEntry(3, 7, 1_727_136_000, "anime", "frieren")], 1, 0, "en")
    for buttons in (dl, se):
        assert {"h:p:0", "h:s:0"} <= set(datas(buttons))
    assert "h:q:3" in datas(se)


@pytest.mark.parametrize("query", ["<script>x</script>", "ف" * 500])
def test_search_list_escapes_and_truncates(query):
    text, _ = render_searches([SearchEntry(3, 7, 1_727_136_000, "all", query)], 1, 0, "en")
    assert "<script>" not in text and len(text) < 1500


async def test_search_again_from_history(menu):
    reran = []

    async def rerun(chat_id, user, category, query):
        reran.append((chat_id, user.id, category, query))

    menu.menu = HistoryMenu(menu.db, menu.client, menu.jobs, 5_000_000, rerun_search=rerun)
    mine = await menu.db.add_search(7, "anime", "frieren", 20)
    theirs = await menu.db.add_search(8, "all", "secret", 20)
    await menu.menu.on_callback(FakeEvent(f"h:q:{mine}"), menu.alice)
    assert reran == [(7, 7, "anime", "frieren")]
    event = FakeEvent(f"h:q:{theirs}")
    await menu.menu.on_callback(event, menu.alice)
    assert reran == [(7, 7, "anime", "frieren")] and event.answers[0][1] is True
```

(`HistoryMenu`, `datas`, `entry`, `FakeEvent`, `render_list` are already defined/imported in this file.)

- [ ] **Step 2: Run to verify failure**

Run: `pytest -q tests/test_history_menu.py`
Expected: FAIL — `ImportError: cannot import name 'render_searches'`.

- [ ] **Step 3: Implement** (and add the i18n keys)

In `src/ttt/history_menu.py`:
- add `from collections.abc import Awaitable, Callable` and `from .db import SearchEntry`
- add a tab-row helper and use it as the **first row** of both `render_list` (non-empty case) and `render_searches`:

```python
def _tabs(lang: str | None) -> list:
    return [Button.inline(t(lang, "history_tab_downloads"), b"h:p:0"),
            Button.inline(t(lang, "history_tab_searches"), b"h:s:0")]
```

  In `render_list`, change the empty case to `return t(lang, "history_empty"), [_tabs(lang), [Button.inline(t(lang, "btn_close"), b"h:x")]]` and insert `buttons.insert(0, _tabs(lang))` before the return of the non-empty case. **Update `test_empty_list`** in the same file to `assert "هنوز" in text and datas(buttons) == ["h:p:0", "h:s:0", "h:x"]`.

- add:

```python
def render_searches(entries: list[SearchEntry], total: int, page: int,
                    lang: str | None) -> tuple[str, list]:
    if total == 0:
        return t(lang, "history_searches_empty"), [
            _tabs(lang), [Button.inline(t(lang, "btn_close"), b"h:x")]]
    pages = _pages(total)
    lines = [t(lang, "history_searches_title", page=page + 1, pages=pages), ""]
    numbers = []
    for n, entry in enumerate(entries, start=1):
        query = entry.query if len(entry.query) <= NAME_IN_LIST else \
            entry.query[: NAME_IN_LIST - 1] + "…"
        category = t(lang, f"cat_{entry.category}").split(" ", 1)[0]  # just the icon
        lines.append(f"{n}. {category} {fmt.esc(query)} · "
                     f"{time.strftime('%Y-%m-%d', time.gmtime(entry.created_at))}")
        numbers.append(Button.inline(str(n), f"h:q:{entry.id}".encode()))
    buttons = [_tabs(lang)] + [numbers[i:i + 5] for i in range(0, len(numbers), 5)]
    nav = []
    if page > 0:
        nav.append(Button.inline(t(lang, "btn_prev"), f"h:s:{page - 1}".encode()))
    if page < pages - 1:
        nav.append(Button.inline(t(lang, "btn_next"), f"h:s:{page + 1}".encode()))
    if nav:
        buttons.append(nav)
    buttons.append([Button.inline(t(lang, "btn_clear_history"), f"h:c:{page}".encode()),
                    Button.inline(t(lang, "btn_close"), b"h:x")])
    return "\n".join(lines), buttons
```

- `HistoryMenu.__init__` gains `rerun_search: Callable[[int, User, str, str], Awaitable[None]] | None = None` stored as `self._rerun`.
- add a page helper and two cases in `on_callback` before `case ["c", page]`:

```python
    async def _searches(self, user: User, page: int) -> tuple[str, list]:
        total = await self._db.count_searches(user.id)
        page = min(max(page, 0), _pages(total) - 1)
        entries = await self._db.list_searches(user.id, page * PER_PAGE, PER_PAGE)
        return render_searches(entries, total, page, user.lang)
```

```python
            case ["s", page] if _int(page) is not None:
                text, buttons = await self._searches(user, _int(page))
                await _edit(event, text, buttons)
            case ["q", entry_id] if _int(entry_id) is not None:
                entry = await self._db.get_search(user.id, _int(entry_id))
                if entry is None or self._rerun is None:
                    await event.answer(t(lang, "history_missing"), alert=True)
                    return
                await event.answer()
                await self._rerun(event.chat_id, user, entry.category, entry.query)
                return
```

- [ ] **Step 4: Run to verify pass** — `pytest -q && ruff check src tests` → all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/history_menu.py src/ttt/i18n/en.json src/ttt/i18n/fa.json tests/test_history_menu.py
git commit -m "feat(history): add searches tab with search-again"
```

---

### Task 5: 🔌 Search sites admin panel and plugin alerts

**Files:**
- Create: `src/ttt/search/admin.py`, `src/ttt/search/alerts.py`, `tests/test_search_admin.py`
- Modify: `src/ttt/i18n/en.json`, `src/ttt/i18n/fa.json`

**Interfaces:**
- Consumes: Task 1 `SearchClient.plugins/healthcheck`, `PluginInfo`, `SearchUnavailable`; Task 3 `SearchSettings`.
- Produces:
  - `admin.SearchAdmin(client, search, settings)` with `async open(chat_id, lang)`, `async on_callback(event, lang)`; callback data `sa:p:<page>`, `sa:t:<index>:<page>`, `sa:adult:<page>`, `sa:check:<page>`, `sa:x`
  - `alerts.changes(old: dict, plugins: list[PluginInfo]) -> tuple[list[tuple[str, PluginInfo]], dict]` with events `"failing" | "recovered" | "update"`
  - `alerts.render(events, lang) -> str`
  - `alerts.Alerts(search, settings, notify: Callable[[str], Awaitable[None]], admin_lang: Callable[[], Awaitable[str | None]])` with `async poll()`, `async run(every: float = 1800)`

New i18n keys — `en.json`:

```json
  "sa_title": "🔌 <b>Search sites</b> · page {page}/{pages}\n✅ working: {healthy} · ⚠️ failing: {failing} · ⛔ off: {off} · ❔ not checked yet: {unknown}\nTap a site to turn it off or on. 🆕 means an update is available (run make plugins-update on the server).",
  "sa_adult_on": "🔞 Adult: on",
  "sa_adult_off": "🔞 Adult: off",
  "sa_check": "🔄 Re-check now",
  "sa_check_started": "Checking every site now. This takes a few minutes.",
  "alert_title": "🔌 <b>Search sites changed</b>",
  "alert_failing": "⚠️ {site} stopped working ({error})",
  "alert_recovered": "✅ {site} works again",
  "alert_update": "🆕 Update available for {site}. Review it on the server with: make plugins-update",
```

`fa.json`:

```json
  "sa_title": "🔌 <b>سایت‌های جستجو</b> · صفحه {page}/{pages}\n✅ فعال: {healthy} · ⚠️ خراب: {failing} · ⛔ خاموش: {off} · ❔ هنوز بررسی نشده: {unknown}\nبرای خاموش یا روشن کردن هر سایت روی آن بزنید. 🆕 یعنی نسخهٔ جدید موجود است (روی سرور make plugins-update را اجرا کنید).",
  "sa_adult_on": "🔞 بزرگسالان: روشن",
  "sa_adult_off": "🔞 بزرگسالان: خاموش",
  "sa_check": "🔄 بررسی دوباره",
  "sa_check_started": "همهٔ سایت‌ها در حال بررسی هستند. چند دقیقه طول می‌کشد.",
  "alert_title": "🔌 <b>تغییر در سایت‌های جستجو</b>",
  "alert_failing": "⚠️ {site} از کار افتاد ({error})",
  "alert_recovered": "✅ {site} دوباره کار می‌کند",
  "alert_update": "🆕 نسخهٔ جدید برای {site} موجود است. روی سرور با این دستور بررسی کنید: make plugins-update",
```

- [ ] **Step 1: Write the failing tests**

`tests/test_search_admin.py`:

```python
import types

import pytest

from ttt.db import Database
from ttt.search.admin import SearchAdmin
from ttt.search.alerts import Alerts, changes, render
from ttt.search.client import PluginInfo, SearchUnavailable
from ttt.search.settings import SearchSettings


def info(pid, status="healthy", update=False, error=""):
    return PluginInfo(pid, pid.title(), f"https://{pid}.example", ("all",), False, status, 1.0,
                      error, update)


def test_first_poll_is_silent():
    events, state = changes({}, [info("a"), info("b", "failing")])
    assert events == [] and state["b"]["status"] == "failing"


def test_transitions():
    old = {"a": {"status": "healthy", "update": False},
           "b": {"status": "failing", "update": False},
           "c": {"status": "healthy", "update": False}}
    events, _ = changes(old, [info("a", "failing", error="timed out"), info("b"),
                              info("c", update=True)])
    assert [(kind, p.id) for kind, p in events] == [
        ("failing", "a"), ("recovered", "b"), ("update", "c")]


def test_unknown_after_service_restart_keeps_old_state():
    old = {"a": {"status": "failing", "update": True}}
    events, state = changes(old, [info("a", "unknown")])
    assert events == [] and state["a"] == {"status": "failing", "update": True}
    events, _ = changes(state, [info("a", "failing", update=True)])
    assert events == []  # no repeat alerts


def test_render_escapes_and_translates():
    text = render([("failing", info("a", error="<b>boom</b>"))], "fa")
    assert "&lt;b&gt;" in text and "از کار افتاد" in text


@pytest.fixture
async def env(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    await db.open()
    yield types.SimpleNamespace(db=db, settings=SearchSettings(db))
    await db.close()


class FakeSearch:
    def __init__(self, plugins, fail=False):
        self.list, self.fail, self.checked = plugins, fail, 0

    async def plugins(self):
        if self.fail:
            raise SearchUnavailable("down")
        return self.list

    async def healthcheck(self):
        self.checked += 1


async def test_alerts_poll_notifies_once_per_change(env):
    sent = []

    async def notify(text):
        sent.append(text)

    async def lang():
        return "en"

    search = FakeSearch([info("a")])
    alerts = Alerts(search, env.settings, notify, lang)
    await alerts.poll()  # first poll: silent
    search.list = [info("a", "failing", error="timed out")]
    await alerts.poll()
    await alerts.poll()  # unchanged: silent
    assert len(sent) == 1 and "stopped working" in sent[0]
    search.fail = True
    await alerts.poll()  # service down: no crash, no alert
    assert len(sent) == 1


class Tg:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((text, kw.get("buttons")))


class Ev:
    def __init__(self, data):
        self.data, self.chat_id = data.encode(), 1
        self.edits, self.answers = [], []

    async def edit(self, text, buttons=None, **kw):
        self.edits.append((text, buttons))

    async def answer(self, text=None, alert=False):
        self.answers.append((text, alert))


def datas(buttons):
    return [b.type.data.decode() for row in buttons for b in row]


async def test_admin_panel_toggle_adult_and_recheck(env):
    search = FakeSearch([info("nyaa"), info("tpb", "failing"), info("zzz", update=True)])
    tg = Tg()
    admin = SearchAdmin(tg, search, env.settings)
    await admin.open(1, "en")
    text, buttons = tg.sent[0]
    assert "working: 2" in text or "working: 1" in text
    assert "sa:t:0:0" in datas(buttons) and "sa:adult:0" in datas(buttons)
    await admin.on_callback(Ev("sa:t:1:0"), "en")  # sorted by name: Nyaa, Tpb, Zzz
    assert await env.settings.disabled() == {"tpb"}
    await admin.on_callback(Ev("sa:adult:0"), "en")
    assert await env.settings.adult() is False
    event = Ev("sa:check:0")
    await admin.on_callback(event, "en")
    assert search.checked == 1 and event.answers[0][1] is True


@pytest.mark.parametrize("data", ["sa:t:99:0", "sa:t:x:0", "sa:p:x", "sa:nope"])
async def test_admin_forged_callbacks_ignored(env, data):
    admin = SearchAdmin(Tg(), FakeSearch([info("a")]), env.settings)
    await admin.on_callback(Ev(data), "en")
    assert await env.settings.disabled() == set()


async def test_admin_panel_when_service_down(env):
    tg = Tg()
    await SearchAdmin(tg, FakeSearch([], fail=True), env.settings).open(1, "en")
    assert "isn't available" in tg.sent[0][0]
```

- [ ] **Step 2: Run to verify failure** — `pytest -q tests/test_search_admin.py` → `ModuleNotFoundError: No module named 'ttt.search.admin'`.

- [ ] **Step 3: Implement** (and add the i18n keys)

`src/ttt/search/alerts.py`:

```python
"""Tell the admin when a search site breaks, recovers, or has an update."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from .. import fmt
from ..i18n import t
from .client import PluginInfo, SearchUnavailable
from .settings import SearchSettings

log = logging.getLogger(__name__)


def changes(old: dict, plugins: list[PluginInfo]) -> tuple[list[tuple[str, PluginInfo]], dict]:
    new: dict = {}
    for p in plugins:
        before = old.get(p.id, {})
        if p.status == "unknown" and before:  # the search service restarted: keep what we knew
            new[p.id] = dict(before)
        else:
            new[p.id] = {"status": p.status, "update": p.update_available}
    if not old:
        return [], new  # first poll: remember, don't alert
    events = []
    for p in plugins:
        before, now = old.get(p.id, {}), new[p.id]
        if before.get("status") == "healthy" and now["status"] == "failing":
            events.append(("failing", p))
        elif before.get("status") == "failing" and now["status"] == "healthy":
            events.append(("recovered", p))
        if now["update"] and not before.get("update"):
            events.append(("update", p))
    return events, new


def render(events: list[tuple[str, PluginInfo]], lang: str | None) -> str:
    lines = [t(lang, "alert_title")]
    for kind, p in events:
        site = fmt.esc(p.name)
        if kind == "failing":
            error = (p.error.strip().splitlines() or ["?"])[-1][:120]
            lines.append(t(lang, "alert_failing", site=site, error=fmt.esc(error)))
        else:
            lines.append(t(lang, f"alert_{kind}", site=site))
    return "\n".join(lines)


class Alerts:
    def __init__(self, search, settings: SearchSettings,
                 notify: Callable[[str], Awaitable[None]],
                 admin_lang: Callable[[], Awaitable[str | None]]):
        self.search = search
        self.settings = settings
        self.notify = notify
        self.admin_lang = admin_lang

    async def poll(self) -> None:
        try:
            plugins = await self.search.plugins()
        except SearchUnavailable:
            return
        events, state = changes(await self.settings.states(), plugins)
        await self.settings.save_states(state)
        if events:
            await self.notify(render(events, await self.admin_lang()))

    async def run(self, every: float = 1800) -> None:
        while True:
            try:
                await self.poll()
            except Exception:
                log.exception("search alert poll failed")
            await asyncio.sleep(every)
```

`src/ttt/search/admin.py`:

```python
"""🔌 Search sites: health overview, per-site on/off, Adult category, re-check."""

from __future__ import annotations

from telethon import Button, errors

from ..i18n import t
from .client import SearchUnavailable
from .settings import SearchSettings

PER_PAGE = 10


def _int(value: str) -> int | None:
    return int(value) if value.isdecimal() and value.isascii() and len(value) < 6 else None


class SearchAdmin:
    def __init__(self, client, search, settings: SearchSettings):
        self.client = client
        self.search = search
        self.settings = settings

    async def _plugins(self):
        return sorted(await self.search.plugins(), key=lambda p: p.name.casefold())

    async def _view(self, lang, page: int):
        try:
            plugins = await self._plugins()
        except SearchUnavailable:
            return t(lang, "search_unavailable"), [[Button.inline(t(lang, "btn_close"), b"sa:x")]]
        disabled = await self.settings.disabled()
        adult = await self.settings.adult()
        pages = max(1, -(-len(plugins) // PER_PAGE))
        page = min(max(page, 0), pages - 1)
        counts = {"healthy": 0, "failing": 0, "unknown": 0}
        for p in plugins:
            if p.id not in disabled:
                counts[p.status if p.status in counts else "unknown"] += 1
        text = t(lang, "sa_title", page=page + 1, pages=pages, healthy=counts["healthy"],
                 failing=counts["failing"], off=len(disabled & {p.id for p in plugins}),
                 unknown=counts["unknown"])
        rows = []
        for index in range(page * PER_PAGE, min(len(plugins), (page + 1) * PER_PAGE)):
            p = plugins[index]
            icon = "⛔" if p.id in disabled else {"healthy": "✅", "failing": "⚠️"}.get(
                p.status, "❔")
            label = f"{icon} {p.name[:40]}" + (" 🆕" if p.update_available else "")
            rows.append([Button.inline(label, f"sa:t:{index}:{page}".encode())])
        nav = []
        if page > 0:
            nav.append(Button.inline(t(lang, "btn_prev"), f"sa:p:{page - 1}".encode()))
        if page < pages - 1:
            nav.append(Button.inline(t(lang, "btn_next"), f"sa:p:{page + 1}".encode()))
        if nav:
            rows.append(nav)
        rows.append([Button.inline(t(lang, "sa_adult_on" if adult else "sa_adult_off"),
                                   f"sa:adult:{page}".encode()),
                     Button.inline(t(lang, "sa_check"), f"sa:check:{page}".encode())])
        rows.append([Button.inline(t(lang, "btn_close"), b"sa:x")])
        return text, rows

    async def open(self, chat_id: int, lang) -> None:
        text, buttons = await self._view(lang, 0)
        await self.client.send_message(chat_id, text, buttons=buttons, parse_mode="html")

    async def _refresh(self, event, lang, page: int) -> None:
        text, buttons = await self._view(lang, page)
        try:
            await event.edit(text, buttons=buttons, parse_mode="html")
        except errors.MessageNotModifiedError:
            pass

    async def on_callback(self, event, lang) -> None:
        parts = event.data.decode(errors="ignore").split(":")[1:]
        match parts:
            case ["p", page] if _int(page) is not None:
                await self._refresh(event, lang, _int(page))
            case ["t", index, page] if _int(index) is not None and _int(page) is not None:
                try:
                    plugins = await self._plugins()
                except SearchUnavailable:
                    plugins = []
                if _int(index) < len(plugins):
                    await self.settings.toggle(plugins[_int(index)].id)
                    await self._refresh(event, lang, _int(page))
            case ["adult", page] if _int(page) is not None:
                await self.settings.set_adult(not await self.settings.adult())
                await self._refresh(event, lang, _int(page))
            case ["check", page] if _int(page) is not None:
                try:
                    await self.search.healthcheck()
                except SearchUnavailable:
                    await event.answer(t(lang, "search_unavailable"), alert=True)
                    return
                await event.answer(t(lang, "sa_check_started"), alert=True)
                return
            case ["x"]:
                try:
                    await event.delete()
                except Exception:
                    pass
            case _:
                pass
        await event.answer()
```

- [ ] **Step 4: Run to verify pass** — `pytest -q && ruff check src tests` → all pass.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/search/admin.py src/ttt/search/alerts.py src/ttt/i18n/en.json src/ttt/i18n/fa.json tests/test_search_admin.py
git commit -m "feat(search): add search sites admin panel and plugin alerts"
```

---

### Task 6: Wire search into the bot; docs; verification

**Files:**
- Modify: `src/ttt/bot.py`, `src/ttt/__main__.py`, `.env.example`, `README.md`, `docker-compose.yml`
- Modify: `tests/test_bot_history.py` (rename concept: bot wiring tests) — add search wiring tests

**Interfaces:**
- Consumes: everything above.
- Produces: `Bot(cfg, db, client, jobs, storage, history_menu, search_menu=None, search_admin=None)`.

- [ ] **Step 1: Write the failing tests** — append to `tests/test_bot_history.py`:

```python
class FakeSearchMenu:
    def __init__(self):
        self.opened, self.callbacks, self.queries, self.ended = [], [], [], []
        self.waiting = False

    def awaiting_query(self, user_id):
        return self.waiting

    async def open(self, chat_id, user):
        self.opened.append(user.id)

    async def on_query(self, event, user, text):
        self.queries.append(text)

    async def on_callback(self, event, user):
        self.callbacks.append(event.data)

    async def end(self, user_id):
        self.ended.append(user_id)


class FakeSearchAdmin:
    def __init__(self):
        self.callbacks = []

    async def open(self, chat_id, lang):
        pass

    async def on_callback(self, event, lang):
        self.callbacks.append(event.data)


@pytest.fixture
async def sbot(bot):
    bot.bot.search_menu = FakeSearchMenu()
    bot.bot.search_admin = FakeSearchAdmin()
    return bot


def test_keyboard_has_search_and_admin_sites(sbot):
    user_rows = texts(sbot.bot._main_keyboard("en", admin=False))
    admin_rows = texts(sbot.bot._main_keyboard("en", admin=True))
    assert "🔎 Search" in user_rows and "🔌 Search sites" not in user_rows
    assert "🔌 Search sites" in admin_rows


async def test_search_callbacks_are_routed(sbot):
    await sbot.bot._on_callback(FakeCallback("s:abc:p:1", 7))
    assert sbot.bot.search_menu.callbacks == [b"s:abc:p:1"]
    await sbot.bot._on_callback(FakeCallback("sa:p:0", 7))  # not admin: ignored
    assert sbot.bot.search_admin.callbacks == []
    await sbot.db.set_status(1, AUTHORIZED)
    await sbot.bot._on_callback(FakeCallback("sa:p:0", 1))
    assert sbot.bot.search_admin.callbacks == [b"sa:p:0"]
```

- [ ] **Step 2: Run to verify failure** — `pytest -q tests/test_bot_history.py` → FAIL (`"🔎 Search" not in ...`).

- [ ] **Step 3: Implement**

`src/ttt/bot.py`:
- `__init__` gains `search_menu=None, search_admin=None`, stored as `self.search_menu`, `self.search_admin`.
- `_main_keyboard` rows become:

```python
        rows = [[Button.text(t(lang, "btn_send"), resize=True, persistent=True),
                 Button.text(t(lang, "btn_search"))],
                [Button.text(t(lang, "btn_history")), Button.text(t(lang, "btn_lang"))]]
        if admin:
            rows.append([Button.text(t(lang, "btn_users")), Button.text(t(lang, "btn_storage"))])
            rows.append([Button.text(t(lang, "btn_search_sites")), Button(...picker as before...)])
```

  (keep the existing picker `Button(types.KeyboardButton(...))` expression, now in the same row as `btn_search_sites`).
- In `_on_message`, after the `/history` branch:

```python
            if self.search_menu is not None:
                if command == "/search" or text in variants("btn_search"):
                    await self.search_menu.open(event.chat_id, user)
                    return
                if (self.search_menu.awaiting_query(user.id) and not command
                        and event.message.document is None and extract_link(text) is None):
                    await self.search_menu.on_query(event, user, text)
                    return
```

- In `_admin_message`, near the `/users` branch:

```python
        if self.search_admin is not None and (command == "/sites"
                                              or text in variants("btn_search_sites")):
            await self.search_admin.open(event.chat_id, lang)
            return True
```

- In `_cancel`, at the start: `if self.search_menu is not None: await self.search_menu.end(user.id)`.
- In `_on_callback`, before the `adm:` branch:

```python
            elif data.startswith("s:") and self.search_menu is not None:
                await self.search_menu.on_callback(event, user)
            elif data.startswith("sa:") and self.is_admin(user.id) \
                    and self.search_admin is not None:
                await self.search_admin.on_callback(event, lang)
```

`src/ttt/__main__.py` — after `history = History(...)` / `jobs = JobManager(...)`:

```python
    search_client = SearchClient(cfg.search_url)
    search_settings = SearchSettings(db)
    search_menu = SearchMenu(db, client, search_client, jobs, storage,
                             SessionStore(cfg.search_session_min * 60), search_settings,
                             history_keep=cfg.history_searches,
                             max_torrent_bytes=cfg.max_torrent_file_bytes)
    search_admin = SearchAdmin(client, search_client, search_settings)
    history_menu = HistoryMenu(db, client, jobs, cfg.max_torrent_file_bytes,
                               rerun_search=search_menu.start_search)
    Bot(cfg, db, client, jobs, storage, history_menu, search_menu, search_admin).register()

    async def notify_admin(text: str) -> None:
        await client.send_message(cfg.admin_id, text, parse_mode="html")

    async def admin_lang():
        admin = await db.get_user(cfg.admin_id)
        return admin.lang if admin else None

    alerts = Alerts(search_client, search_settings, notify_admin, admin_lang)
```

(remove the old `history_menu = ...` and `Bot(...)` lines), imports:

```python
from .search.admin import SearchAdmin
from .search.alerts import Alerts
from .search.client import SearchClient
from .search.menu import SearchMenu
from .search.session import SessionStore
from .search.settings import SearchSettings
```

and add to `background`:

```python
        asyncio.create_task(search_menu.expire_loop(), name="search-expiry"),
        asyncio.create_task(alerts.run(), name="search-alerts"),
```

`docker-compose.yml` — bot service: add `depends_on: [search]`.

`.env.example` — add to the behavior section:

```
# Search: where the bot reaches the search container, and how long an idle search stays open
SEARCH_URL=http://search:8080
SEARCH_SESSION_MIN=10
# Search history kept per user
HISTORY_SEARCHES=20
```

`README.md` — under "Using the bot", after the History paragraph:

```markdown
**🔎 Search** finds torrents without leaving Telegram: pick a category (or 🤷 Not sure to search every site), send a name, and browse the results 10 per page. Tap a number for details — size, seeders, date, site, and a link to the page on the site — then **⬇️ Download** to get it through the usual check, confirm and send steps. If something is too large for the server, the bot says so and offers to go back to the results. ✖ Cancel or 🏠 Main menu closes the search; an untouched search closes itself after 10 minutes. Your searches are listed in 🕘 History → 🔎 Searches, where one tap searches again.

The admin's **🔌 Search sites** shows which sites work (✅), are failing (⚠️) or are turned off (⛔), lets you turn any site off or on, switch the 🔞 Adult category (on by default), and re-check all sites now. The bot also messages the admin when a site stops working, starts working again, or has an update waiting for `make plugins-update`.
```

- [ ] **Step 4: Verify**

Run: `pytest -q && ruff check src tests`; import smoke: `PYTHONPATH=src:<scratchpad>/stub python -c "import ttt.__main__; print('ok')"`; `make test`.
Expected: all pass; `ok`; both Docker suites pass.

Local end-to-end (Docker, no Telegram): `docker compose build` then run the search container as in phase 2's smoke test and, from a Python shell in the bot image on the same network, call `SearchClient("http://search:8080").search("anime", "frieren", set(), True)` — expected hits within ~15 s.

- [ ] **Step 5: Commit**

```bash
git add src/ttt/bot.py src/ttt/__main__.py .env.example README.md docker-compose.yml tests/test_bot_history.py
git commit -m "feat(search): add 🔎 Search and 🔌 Search sites to the bot"
```
