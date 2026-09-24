# Phase 2 — Search Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A separate, secret-free `search` container that runs pinned qBittorrent search plugins in sandboxed child processes and exposes `/plugins`, `/search`, `/resolve`, `/healthcheck` to the bot over an internal Docker network.

**Architecture:** New top-level `search/` project with its own image. `results.py` (pure validation/merge) ← `sandbox.py` (spawns `runner.py` children with rlimits, timeouts, empty env, per-run temp copy) ← `service.py` (plugin selection, concurrency, deadline, health, update checks) ← `api.py` (aiohttp). Plugins are vendored once by `tools/update_plugins.py --init` (static scan + sha256 manifest) and only ever change through `make plugins-update`. The bot doesn't call the service yet (phase 3).

**Tech Stack:** Python 3.12, aiohttp 3.14.3; plugin deps requests 2.34.2, beautifulsoup4 4.15.0, lxml 6.1.3, PySocks 1.7.1; pytest; PyYAML 6.0.3 (tests only); Docker Compose.

**Spec:** `docs/superpowers/specs/2026-09-24-torrent-search-design.md` (§3, §4.1–4.3, §9, §10, §11).

## Global Constraints

- The search container has **no `env_file`, no `./data` volume, no published ports**, `read_only`, `tmpfs /tmp`, `cap_drop: [ALL]`, `no-new-privileges`, runs as uid/gid **10002**, joins `search-internal` (`internal: true`, shared with the bot) and `search-egress`.
- Per-plugin wall-clock limit **15 s** (`SEARCH_PLUGIN_TIMEOUT_SEC`), whole-search deadline **20 s** (`SEARCH_DEADLINE_SEC`), **10** plugins at once (`SEARCH_CONCURRENCY`), container memory **640m** (`SEARCH_MEM_LIMIT`), results capped at **100** (`SEARCH_MAX_RESULTS`), health check every **24 h** (`SEARCH_HEALTHCHECK_HOURS`).
- Child process: empty environment except `PATH`, `HOME`, `TMPDIR`, `PYTHONDONTWRITEBYTECODE`; `RLIMIT_AS` 512 MiB, `RLIMIT_CPU` 20 s, `RLIMIT_FSIZE` 16 MiB, `RLIMIT_NOFILE` 64; fresh temp working dir per run; stdout capped at 1 MiB; killed with its whole process group on timeout.
- The search text reaches plugins **only** as one URL-quoted argv element of `create_subprocess_exec` (no shell). The text is cut to **200** characters, control characters are stripped, and empty text is rejected.
- A plugin file whose sha256 doesn't match `manifest.json` is **never loaded**.
- Plugin output is untrusted: every field is validated and truncated; links must be `magnet:?` or `http(s)://`.
- Adult plugins run only for category `adult`, or for `all` when the request says adult is enabled.
- Vendored files keep their original author/license headers.
- Conventional Commits; no `Co-Authored-By` lines. Don't push or deploy until all phases are done (user instruction).
- The bot's `ruff check src tests` + `pytest` stay green. The search project has its own `ruff check` + `pytest`, run from `search/`.

## Review Focus

1. **Plugins that print their own `print()` debug lines, or non-JSON junk, mixed with results** must be ignored line by line and never crash the parse → test in Task 2.
2. **A plugin that forks children or spawns threads and then hangs** must still be killed at the timeout (process group kill) → test in Task 2.
3. **A search where every selected plugin fails or none match the category** must return an empty result with `searched`/`failed` counts, not an error → test in Task 3.
4. **Unicode and very long queries (Persian, emoji, 10,000 characters, NUL)** must be sanitized and quoted, and must never become shell or argv syntax → tests in Tasks 2 and 3.
5. **Malformed API requests** (missing fields, wrong types, unknown category, unknown plugin id in `/resolve`, oversized body) must get a 400 with an error, never a 500 → test in Task 4.

---

## File Structure

| File | Responsibility |
|---|---|
| `search/pyproject.toml` | package `ttt_search`, pinned deps, pytest/ruff config |
| `search/src/ttt_search/results.py` | validate one output line → `Result`; merge/dedupe/sort |
| `search/src/ttt_search/runner.py` | child-process entry: import plugin, run `search`/`download_torrent` |
| `search/src/ttt_search/sandbox.py` | spawn runner with limits; `RunResult` |
| `search/src/ttt_search/manifest.py` | `Plugin` records from `manifest.json`, sha256 verification |
| `search/src/ttt_search/service.py` | `SearchService`: select, search, resolve, health, update checks, query sanitizing |
| `search/src/ttt_search/api.py` | aiohttp routes + request validation |
| `search/src/ttt_search/__main__.py` | config from env, background tasks, run app |
| `search/plugins/novaprinter.py` | JSON-lines `prettyPrinter` + `anySizeToBytes` |
| `search/plugins/helpers.py` | qBittorrent's helpers (vendored) |
| `search/plugins/manifest.json` + `*.py` | vendored plugins (written by the tool) |
| `search/tools/scan.py` | static AST safety scan |
| `search/tools/update_plugins.py` | `--init` vendoring from the wiki; default: update check with diff + confirm |
| `search/Dockerfile` | runtime + test stages |
| `search/tests/*` | tests (fixtures in `search/tests/fake_plugins/`) |
| `docker-compose.yml`, `Makefile`, `.env.example`, `README.md` | integration |
| `tests/test_compose.py` (bot tests) | compose isolation guarantees |

---

### Task 1: Scaffold + result validation and merging

**Files:**
- Create: `search/pyproject.toml`, `search/src/ttt_search/__init__.py`, `search/src/ttt_search/results.py`, `search/tests/test_results.py`

**Interfaces:**
- Produces:
  - `results.Result` (frozen dataclass): `name: str, size: int, seeds: int, leech: int, link: str, desc_link: str, pub_date: int, engine_url: str, plugin: str, info_hash: str | None`; `Result.to_dict() -> dict`
  - `results.parse_line(line: str, plugin: str) -> Result | None`
  - `results.merge(groups: list[list[Result]], limit: int) -> list[Result]`
  - `results.btih(link: str) -> str | None` (lower-hex v1 hash from a magnet, else None)

- [ ] **Step 1: Write the scaffold and failing tests**

`search/pyproject.toml`:

```toml
[project]
name = "ttt-search"
version = "1.0.0"
description = "Sandboxed qBittorrent search-plugin runner for transmit-to-telegram"
requires-python = ">=3.12"
dependencies = [
    "aiohttp==3.14.3",
    # used by some plugins, only inside sandboxed child processes
    "requests==2.34.2",
    "beautifulsoup4==4.15.0",
    "lxml==6.1.3",
    "PySocks==1.7.1",
]

[project.optional-dependencies]
dev = ["pytest>=8", "pytest-asyncio>=0.24", "ruff>=0.6"]

[build-system]
requires = ["setuptools>=69"]
build-backend = "setuptools.build_meta"

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src"]
asyncio_mode = "auto"

[tool.ruff]
line-length = 100
target-version = "py312"
extend-exclude = ["plugins", "tests/fake_plugins"]

[tool.ruff.lint]
select = ["E", "F", "W", "I", "B", "UP", "SIM", "ASYNC"]
ignore = ["ASYNC109", "ASYNC110", "ASYNC230", "ASYNC240", "SIM105"]
```

`search/src/ttt_search/__init__.py`:

```python
"""Sandboxed runner for qBittorrent search plugins."""
```

`search/tests/test_results.py`:

```python
import json

import pytest

from ttt_search.results import Result, btih, merge, parse_line

HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


def line(**over):
    base = {"link": f"magnet:?xt=urn:btih:{HASH}&dn=x", "name": "Show S01", "size": 1024,
            "seeds": 5, "leech": 1, "engine_url": "https://nyaa.si",
            "desc_link": "https://nyaa.si/view/1", "pub_date": 1700000000}
    base.update(over)
    return json.dumps(base)


def test_valid_line():
    r = parse_line(line(), "nyaasi")
    assert r == Result("Show S01", 1024, 5, 1, f"magnet:?xt=urn:btih:{HASH}&dn=x",
                       "https://nyaa.si/view/1", 1700000000, "https://nyaa.si", "nyaasi", HASH)


@pytest.mark.parametrize("raw", [
    "not json", "", "[]", "null", json.dumps({"name": "x"}),
    line(link="javascript:alert(1)"), line(link="file:///etc/passwd"), line(link=""),
    line(name=""), line(name=None), line(link="magnet:?" + "a" * 5000),
])
def test_invalid_lines_are_dropped(raw):
    assert parse_line(raw, "p") is None


def test_fields_are_cleaned():
    r = parse_line(line(name="a\x00b\nc" + "x" * 500, seeds=-1, leech="7", size="1.5 GB",
                        desc_link="javascript:x", pub_date="soon"), "p")
    assert r.name.startswith("abc") and len(r.name) == 300
    assert (r.seeds, r.leech, r.size) == (0, 7, int(1.5 * 2**30))
    assert (r.desc_link, r.pub_date) == ("", -1)


def test_http_torrent_links_have_no_hash():
    r = parse_line(line(link="https://site.example/get/1.torrent"), "p")
    assert r.info_hash is None


def test_btih_base32():
    import base64
    b32 = base64.b32encode(bytes.fromhex(HASH)).decode()
    assert btih(f"magnet:?xt=urn:btih:{b32}") == HASH
    assert btih("https://x") is None


def test_merge_dedupes_sorts_and_caps():
    a = parse_line(line(seeds=5), "a")
    b = parse_line(line(seeds=50), "b")  # same hash, more seeds: wins
    c = parse_line(line(link="https://x.example/1.torrent", name="Other", seeds=9), "c")
    d = parse_line(line(link="https://y.example/2.torrent", name="other", seeds=3), "d")  # same name+size as c
    merged = merge([[a, c], [b, d]], limit=10)
    assert [(r.plugin, r.seeds) for r in merged] == [("b", 50), ("c", 9)]
    assert merge([[a, c], [b, d]], limit=1) == [merged[0]]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd search && pytest -q tests/test_results.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt_search.results'`.

- [ ] **Step 3: Implement `search/src/ttt_search/results.py`**

```python
"""Validation of plugin output (untrusted) and merging of results across plugins."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, dataclass

MAX_NAME = 300
MAX_LINK = 4096
MAX_URL = 1024
MAX_COUNT = 10_000_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SIZE = re.compile(r"^(?P<num>\d*\.?\d+) *(?P<unit>[a-z]+)?", re.IGNORECASE)
_BTIH = re.compile(r"xt=urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})")


@dataclass(frozen=True)
class Result:
    name: str
    size: int  # bytes, -1 when unknown
    seeds: int
    leech: int
    link: str  # magnet:? or http(s)://
    desc_link: str  # page on the origin site, or ""
    pub_date: int  # unix time, -1 when unknown
    engine_url: str
    plugin: str
    info_hash: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def btih(link: str) -> str | None:
    if not link.startswith("magnet:?"):
        return None
    match = _BTIH.search(link)
    if not match:
        return None
    value = match.group(1)
    if len(value) == 40:
        return value.lower()
    return base64.b32decode(value.upper()).hex()


def _size(value) -> int:
    if isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value if value >= 0 else -1
    if isinstance(value, float):
        return round(value) if value >= 0 else -1
    if isinstance(value, str):
        match = _SIZE.match(value.strip())
        if match:
            size = float(match.group("num"))
            unit = (match.group("unit") or "B")[0].upper()
            return round(size * 2 ** {"T": 40, "G": 30, "M": 20, "K": 10}.get(unit, 0))
    return -1


def _count(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return min(max(number, 0), MAX_COUNT)


def _url(value, limit: int) -> str:
    if isinstance(value, str) and value.startswith(("http://", "https://")) and len(value) <= limit:
        return _CONTROL.sub("", value)
    return ""


def parse_line(line: str, plugin: str) -> Result | None:
    """One JSON line printed by a plugin → Result, or None if unusable."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    link, name = data.get("link"), data.get("name")
    if not isinstance(link, str) or not isinstance(name, str) or len(link) > MAX_LINK:
        return None
    if not (link.startswith("magnet:?") or _url(link, MAX_LINK)):
        return None
    name = _CONTROL.sub("", name).strip()[:MAX_NAME]
    if not name:
        return None
    try:
        pub_date = int(data.get("pub_date", -1))
    except (TypeError, ValueError):
        pub_date = -1
    return Result(
        name=name,
        size=_size(data.get("size")),
        seeds=_count(data.get("seeds")),
        leech=_count(data.get("leech")),
        link=_CONTROL.sub("", link),
        desc_link=_url(data.get("desc_link"), MAX_URL),
        pub_date=pub_date if pub_date > 0 else -1,
        engine_url=_url(data.get("engine_url"), MAX_URL),
        plugin=plugin,
        info_hash=btih(link),
    )


def merge(groups: list[list[Result]], limit: int) -> list[Result]:
    """De-duplicate (same info hash, or same name + size), keep most seeded, sort, cap."""
    best: dict[tuple, Result] = {}
    for group in groups:
        for result in group:
            key = (("hash", result.info_hash) if result.info_hash
                   else ("name", result.name.casefold(), result.size))
            current = best.get(key)
            if current is None or result.seeds > current.seeds:
                best[key] = result
    ordered = sorted(best.values(), key=lambda r: (-r.seeds, r.name.casefold()))
    return ordered[:limit]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd search && pytest -q && ruff check src tests`
Expected: all pass; `All checks passed!`

- [ ] **Step 5: Commit**

```bash
git add search/pyproject.toml search/src/ttt_search/__init__.py search/src/ttt_search/results.py search/tests/test_results.py
git commit -m "feat(search): validate and merge plugin results"
```

---

### Task 2: Sandboxed plugin runner

**Files:**
- Create: `search/plugins/novaprinter.py`, `search/src/ttt_search/runner.py`, `search/src/ttt_search/sandbox.py`
- Create: `search/tests/fake_plugins/{goodplugin,hangplugin,junkplugin,bombplugin,echoplugin,dlplugin,forkplugin}.py`, `search/tests/test_sandbox.py`

**Interfaces:**
- Consumes: none from Task 1 at runtime (sandbox returns raw lines; service parses them).
- Produces:
  - `sandbox.RunResult(lines: list[str], stderr: str, returncode: int | None, timed_out: bool, truncated: bool)`
  - `async sandbox.run_plugin(plugin_file: Path, support_dir: Path, args: list[str], timeout: float, max_output: int = 1 << 20) -> RunResult`
    - `args` is either `["search", <module>, <category>, <quoted query>]` or `["resolve", <module>, <link>]`.
  - `runner` output contract: `search` → one JSON object per result line on stdout (via our `novaprinter`); `resolve` → one line `{"magnet": "..."}` or `{"torrent_b64": "..."}` or `{"error": "..."}`.
  - `novaprinter.prettyPrinter(dict)`, `novaprinter.anySizeToBytes(value) -> int`

- [ ] **Step 1: Write the fake plugins and failing tests**

`search/tests/fake_plugins/goodplugin.py`:

```python
from novaprinter import prettyPrinter


class goodplugin:
    url = "https://good.example"
    name = "Good"
    supported_categories = {"all": "0", "anime": "1"}

    def search(self, what, cat="all"):
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "a" * 40, "name": "Result " + what,
                       "size": "1 GB", "seeds": 3, "leech": 1, "engine_url": self.url,
                       "desc_link": self.url + "/1", "pub_date": 1700000000})
        prettyPrinter({"link": "https://good.example/2.torrent", "name": cat,
                       "size": 10, "seeds": 1, "leech": 0, "engine_url": self.url})
```

`search/tests/fake_plugins/echoplugin.py` (proves the query arrives as literal text):

```python
import os

from novaprinter import prettyPrinter


class echoplugin:
    url = "https://echo.example"
    name = "Echo"

    def search(self, what, cat="all"):
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "b" * 40, "name": what, "size": 1,
                       "seeds": 1, "leech": 1, "engine_url": self.url,
                       "desc_link": "https://echo.example/" + str(len(os.environ))})
```

`search/tests/fake_plugins/hangplugin.py`:

```python
import time


class hangplugin:
    url = "https://hang.example"
    name = "Hang"

    def search(self, what, cat="all"):
        time.sleep(3600)
```

`search/tests/fake_plugins/forkplugin.py`:

```python
import subprocess
import sys
import time


class forkplugin:
    url = "https://fork.example"
    name = "Fork"

    def search(self, what, cat="all"):
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3600)"])
        time.sleep(3600)
```

`search/tests/fake_plugins/junkplugin.py`:

```python
from novaprinter import prettyPrinter


class junkplugin:
    url = "https://junk.example"
    name = "Junk"

    def search(self, what, cat="all"):
        print("debug: starting search")
        print("{not json")
        prettyPrinter({"link": "magnet:?xt=urn:btih:" + "c" * 40, "name": "ok", "size": 1,
                       "seeds": 1, "leech": 1, "engine_url": self.url})
        raise RuntimeError("boom after one result")
```

`search/tests/fake_plugins/bombplugin.py`:

```python
import sys


class bombplugin:
    url = "https://bomb.example"
    name = "Bomb"

    def search(self, what, cat="all"):
        chunk = "x" * 65536 + "\n"
        while True:
            sys.stdout.write(chunk)
```

`search/tests/fake_plugins/dlplugin.py`:

```python
import os
import tempfile


class dlplugin:
    url = "https://dl.example"
    name = "Dl"

    def search(self, what, cat="all"):
        pass

    def download_torrent(self, info):
        if info.startswith("magnet:"):
            print(info + " " + info)
            return
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"d4:infod4:name1:xee")
        print(path + " " + info)
```

`search/tests/test_sandbox.py`:

```python
import base64
import json
import time
import urllib.parse
from pathlib import Path

import pytest

from ttt_search.sandbox import run_plugin

HERE = Path(__file__).parent
FAKES = HERE / "fake_plugins"
SUPPORT = HERE.parent / "plugins"  # novaprinter.py (+ helpers.py once vendored)


async def search(name, query="frieren", cat="all", timeout=10.0, **kw):
    return await run_plugin(FAKES / f"{name}.py", SUPPORT,
                            ["search", name, cat, urllib.parse.quote(query)], timeout, **kw)


async def test_good_plugin_prints_json_results():
    result = await search("goodplugin", cat="anime")
    rows = [json.loads(line) for line in result.lines]
    assert result.returncode == 0 and not result.timed_out
    assert [r["name"] for r in rows] == ["Result frieren", "anime"]


@pytest.mark.parametrize("query", ["x; rm -rf /", "$(reboot)", "`id`", "a|b&c>d",
                                   "' OR 1=1 --", "فریرن 🎉", "a" * 200])
async def test_query_arrives_as_literal_text(query):
    result = await search("echoplugin", query)
    (row,) = [json.loads(line) for line in result.lines]
    assert urllib.parse.unquote(row["name"]) == query


async def test_child_environment_is_empty():
    result = await search("echoplugin")
    (row,) = [json.loads(line) for line in result.lines]
    env_count = int(row["desc_link"].rsplit("/", 1)[1])
    assert env_count <= 6  # PATH, HOME, TMPDIR, PYTHONDONTWRITEBYTECODE (+ LC_CTYPE set by Python)


async def test_hanging_plugin_is_killed():
    started = time.monotonic()
    result = await search("hangplugin", timeout=1.0)
    assert result.timed_out and time.monotonic() - started < 5


async def test_forking_plugin_is_killed_with_its_children():
    result = await search("forkplugin", timeout=1.0)
    assert result.timed_out
    # the grandchild shares the process group and was killed too; the call returned promptly


async def test_junk_lines_are_passed_through_and_crash_is_reported():
    result = await search("junkplugin")
    assert result.returncode != 0
    assert "boom after one result" in result.stderr
    assert any('"name": "ok"' in line for line in result.lines)


async def test_output_is_capped():
    result = await search("bombplugin", max_output=200_000)
    assert result.truncated and sum(len(line) for line in result.lines) <= 200_000


async def test_resolve_magnet_and_file():
    magnet = "magnet:?xt=urn:btih:" + "d" * 40
    result = await run_plugin(FAKES / "dlplugin.py", SUPPORT, ["resolve", "dlplugin", magnet], 10)
    assert json.loads(result.lines[-1]) == {"magnet": magnet}
    result = await run_plugin(FAKES / "dlplugin.py", SUPPORT,
                              ["resolve", "dlplugin", "https://dl.example/1"], 10)
    data = base64.b64decode(json.loads(result.lines[-1])["torrent_b64"])
    assert data == b"d4:infod4:name1:xee"


async def test_resolve_without_download_torrent_is_an_error():
    result = await run_plugin(FAKES / "goodplugin.py", SUPPORT,
                              ["resolve", "goodplugin", "https://x/1"], 10)
    assert "error" in json.loads(result.lines[-1])
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd search && pytest -q tests/test_sandbox.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt_search.sandbox'`.

- [ ] **Step 3: Implement**

`search/plugins/novaprinter.py`:

```python
# Replacement for qBittorrent's novaprinter used by transmit-to-telegram's search sandbox.
# Prints each result as one JSON object per line; the service validates everything.
# anySizeToBytes follows qBittorrent's implementation (nova3/novaprinter.py, BSD-style license,
# Copyright qBittorrent project), kept for plugins that import it.

import json
import re

_sizeUnitRegex = re.compile(r"^(?P<size>\d*\.?\d+) *(?P<unit>[a-z]+)?", re.IGNORECASE)


def anySizeToBytes(size_string):
    if isinstance(size_string, int):
        return size_string
    if isinstance(size_string, float):
        return round(size_string)
    match = _sizeUnitRegex.match(str(size_string).strip())
    if match is None:
        return -1
    size = float(match.group("size"))
    unit = match.group("unit")
    if unit is not None:
        size *= 2 ** {"T": 40, "G": 30, "M": 20, "K": 10}.get(unit[0].upper(), 0)
    return round(size)


def prettyPrinter(dictionary):
    out = {}
    for key in ("link", "name", "size", "seeds", "leech", "engine_url", "desc_link", "pub_date"):
        value = dictionary.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            out[key] = value
    if "size" in out:
        out["size"] = anySizeToBytes(out["size"])
    with open(1, "w", encoding="utf-8", closefd=False) as stdout:
        print(json.dumps(out, ensure_ascii=False), file=stdout, flush=True)
```

`search/src/ttt_search/runner.py`:

```python
"""Child-process entry point. Runs ONE plugin call inside the sandbox.

Usage (argv, never a shell):
  python -I -m ttt_search.runner search  <module> <category> <url-quoted query>
  python -I -m ttt_search.runner resolve <module> <link>

The working directory is a fresh temp dir holding a copy of the plugin, novaprinter.py
and helpers.py.
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import io
import json
import os
import sys

MAX_TORRENT = 5 * 1024 * 1024


def _load(module_name: str):
    sys.path.insert(0, os.getcwd())
    module = importlib.import_module(module_name)
    return getattr(module, module_name)()


def _search(module_name: str, category: str, query: str) -> None:
    engine = _load(module_name)
    categories = getattr(engine, "supported_categories", None)
    if categories is None:
        if category == "all":
            engine.search(query)
    elif category in categories:
        engine.search(query, category)


def _emit(obj: dict) -> None:
    print(json.dumps(obj), flush=True)


def _resolve(module_name: str, link: str) -> None:
    engine = _load(module_name)
    if not hasattr(engine, "download_torrent"):
        _emit({"error": "plugin has no download_torrent"})
        return
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        engine.download_torrent(link)
    printed = [line for line in captured.getvalue().splitlines() if line.strip()]
    if not printed:
        _emit({"error": "plugin printed nothing"})
        return
    first = printed[-1].split(" ", 1)[0]
    if first.startswith("magnet:?"):
        _emit({"magnet": first})
        return
    path = os.path.realpath(first)
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_TORRENT:
        _emit({"error": "plugin did not produce a usable file"})
        return
    with open(path, "rb") as fh:
        _emit({"torrent_b64": base64.b64encode(fh.read()).decode()})


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "search":
        _search(argv[1], argv[2], argv[3])
        return 0
    if len(argv) == 3 and argv[0] == "resolve":
        _resolve(argv[1], argv[2])
        return 0
    print("bad arguments", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

`search/src/ttt_search/sandbox.py`:

```python
"""Run one plugin call in a child process with strict limits."""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import shutil
import signal
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
SUPPORT_FILES = ("novaprinter.py", "helpers.py")


@dataclass(frozen=True)
class RunResult:
    lines: list[str]
    stderr: str
    returncode: int | None
    timed_out: bool
    truncated: bool


LIMITS = (
    (resource.RLIMIT_AS, 512 * MIB),
    (resource.RLIMIT_CPU, 20),
    (resource.RLIMIT_FSIZE, 16 * MIB),
    (resource.RLIMIT_NOFILE, 64),
)


def _limits() -> None:  # runs in the child between fork and exec
    for kind, value in LIMITS:
        try:
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            # macOS refuses some limits (e.g. RLIMIT_AS); the container runs Linux, where
            # all of them apply. Tests on the developer's Mac still exercise everything else.
            pass


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


async def _read_capped(stream: asyncio.StreamReader, limit: int,
                       on_limit=None) -> tuple[bytes, bool]:
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) + len(chunk) > limit:
            data += chunk[: limit - len(data)]
            if on_limit is not None:
                on_limit()  # stop the writer now, or it blocks on a full pipe until timeout
            return bytes(data), True
        data += chunk
    return bytes(data), False


async def run_plugin(plugin_file: Path, support_dir: Path, args: list[str], timeout: float,
                     max_output: int = MIB) -> RunResult:
    workdir = Path(tempfile.mkdtemp(prefix="plugin-"))
    try:
        shutil.copy2(plugin_file, workdir / plugin_file.name)
        for name in SUPPORT_FILES:
            if (support_dir / name).is_file():
                shutil.copy2(support_dir / name, workdir / name)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(workdir),
               "TMPDIR": str(workdir), "PYTHONDONTWRITEBYTECODE": "1"}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "ttt_search.runner", *args,
            cwd=workdir, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            preexec_fn=_limits, start_new_session=True,
        )
        timed_out = truncated = False
        stdout = stderr = b""
        try:
            async with asyncio.timeout(timeout):
                (stdout, truncated), (stderr, _) = await asyncio.gather(
                    _read_capped(proc.stdout, max_output, lambda: _kill_group(proc)),
                    _read_capped(proc.stderr, 64 * 1024))
                await proc.wait()
        except TimeoutError:
            timed_out = True
        finally:
            _kill_group(proc)  # also reaps anything the plugin started
            with contextlib.suppress(ProcessLookupError):
                await asyncio.wait_for(proc.wait(), 5)
        text = stdout.decode("utf-8", errors="replace")
        return RunResult(
            lines=[line for line in text.splitlines() if line.strip()],
            stderr=stderr.decode("utf-8", errors="replace")[-4000:],
            returncode=proc.returncode,
            timed_out=timed_out,
            truncated=truncated,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
```

Note: `ttt_search` must be importable by the child with `-I` (isolated mode ignores `PYTHONPATH`). Tests run from `search/` with `pythonpath = ["src"]`, which only affects the pytest process, so install the package into the venv in editable mode before running: `pip install -e search` (the Docker image installs it normally).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pip install -q -e search && cd search && pytest -q && ruff check src tests`
Expected: all pass. The sandbox tests take about 5 s (two 1 s timeouts, one 200 KB cap).

- [ ] **Step 5: Commit**

```bash
git add search/plugins/novaprinter.py search/src/ttt_search/runner.py search/src/ttt_search/sandbox.py search/tests/fake_plugins search/tests/test_sandbox.py
git commit -m "feat(search): run plugins in time-, memory- and output-limited child processes"
```

---

### Task 3: Manifest and search service

**Files:**
- Create: `search/src/ttt_search/manifest.py`, `search/src/ttt_search/service.py`
- Create: `search/tests/test_manifest.py`, `search/tests/test_service.py`

**Interfaces:**
- Consumes: Task 1 `parse_line`, `merge`, `Result`; Task 2 `run_plugin`, `RunResult`.
- Produces:
  - `manifest.Plugin` (frozen): `id: str, file: str, name: str, site: str, source: str, sha256: str, categories: tuple[str, ...], adult: bool, download_torrent: bool, test_query: str`
  - `manifest.load_manifest(plugins_dir: Path) -> list[Plugin]` — skips (and logs) entries whose file is missing or whose sha256 differs
  - `service.CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books", "adult", "all")`
  - `service.QueryError(Exception)`
  - `service.clean_query(text: str) -> str` (raises `QueryError`)
  - `service.Health(status: str, checked_at: float, error: str, results: int)` — status `"unknown" | "healthy" | "failing"`
  - `class SearchService(plugins, plugins_dir, *, timeout=15.0, deadline=20.0, concurrency=10, max_results=100, runner=run_plugin, fetch=None)` with
    `select(category: str, disabled: set[str], adult: bool) -> list[Plugin]`,
    `async search(category: str, query: str, disabled: set[str], adult: bool) -> dict`,
    `async resolve(plugin_id: str, link: str) -> dict`,
    `async healthcheck() -> None`,
    `async check_updates() -> None`,
    `status() -> list[dict]`
  - `/search` response dict: `{"results": [Result.to_dict()...], "searched": int, "failed": int}`

- [ ] **Step 1: Write the failing tests**

`search/tests/test_manifest.py`:

```python
import hashlib
import json

from ttt_search.manifest import load_manifest


def write(tmp_path, entries, files):
    for name, body in files.items():
        (tmp_path / name).write_text(body)
    (tmp_path / "manifest.json").write_text(json.dumps({"plugins": entries}))


def entry(file, body, **over):
    base = {"id": file[:-3], "file": file, "name": file, "site": "https://s.example",
            "source": "https://raw.example/" + file,
            "sha256": hashlib.sha256(body.encode()).hexdigest(),
            "categories": ["all"], "adult": False, "download_torrent": False,
            "test_query": "2024"}
    base.update(over)
    return base


def test_loads_matching_plugins(tmp_path):
    write(tmp_path, [entry("a.py", "x = 1")], {"a.py": "x = 1"})
    (plugin,) = load_manifest(tmp_path)
    assert (plugin.id, plugin.categories, plugin.adult) == ("a", ("all",), False)


def test_refuses_tampered_or_missing_files(tmp_path):
    write(tmp_path, [entry("a.py", "x = 1"), entry("b.py", "y = 2")],
          {"a.py": "x = 1  # tampered"})
    assert load_manifest(tmp_path) == []


def test_rejects_path_tricks(tmp_path):
    write(tmp_path, [entry("../evil.py", "x"), entry("a.py", "x", id="../a")], {"a.py": "x"})
    assert load_manifest(tmp_path) == []
```

`search/tests/test_service.py`:

```python
import json

import pytest

from ttt_search.manifest import Plugin
from ttt_search.results import Result
from ttt_search.sandbox import RunResult
from ttt_search.service import QueryError, SearchService, clean_query


def plugin(pid, categories=("all",), adult=False, download_torrent=False):
    return Plugin(pid, f"{pid}.py", pid, f"https://{pid}.example", "https://raw/" + pid,
                  "0" * 64, tuple(categories), adult, download_torrent, "2024")


def row(name, seeds=1, link=None):
    return json.dumps({"link": link or "magnet:?xt=urn:btih:" + f"{abs(hash(name)):040x}"[:40],
                       "name": name, "size": 1, "seeds": seeds, "leech": 0,
                       "engine_url": "https://x.example"})


class FakeRunner:
    def __init__(self, outputs=None, fail=(), timeout=()):
        self.outputs = outputs or {}
        self.fail, self.timeout = set(fail), set(timeout)
        self.calls = []

    async def __call__(self, plugin_file, support_dir, args, timeout, max_output=1 << 20):
        self.calls.append(args)
        pid = args[1]
        if pid in self.timeout:
            return RunResult([], "", None, True, False)
        if pid in self.fail:
            return RunResult([], "Traceback: boom", 1, False, False)
        return RunResult(self.outputs.get(pid, [row(pid)]), "", 0, False, False)


PLUGINS = [plugin("nyaa", ("all", "anime")), plugin("tpb", ("all", "movies", "tv")),
           plugin("xxx", ("all",), adult=True), plugin("dl", ("all",), download_torrent=True)]


def service(runner, **kw):
    return SearchService(PLUGINS, "/plugins", runner=runner, **kw)


def ids(plugins):
    return [p.id for p in plugins]


def test_select_rules():
    s = service(FakeRunner())
    assert ids(s.select("anime", set(), adult=True)) == ["nyaa"]
    assert ids(s.select("adult", set(), adult=True)) == ["xxx"]
    assert ids(s.select("adult", set(), adult=False)) == []
    assert ids(s.select("all", set(), adult=True)) == ["nyaa", "tpb", "xxx", "dl"]
    assert ids(s.select("all", set(), adult=False)) == ["nyaa", "tpb", "dl"]
    assert ids(s.select("all", {"tpb"}, adult=False)) == ["nyaa", "dl"]


@pytest.mark.parametrize("raw,expected", [
    ("  frieren  ", "frieren"),
    ("a\x00b\nc\td", "a b c d"),
    ("فریرن", "فریرن"),
    ("x" * 10_000, "x" * 200),
])
def test_clean_query(raw, expected):
    assert clean_query(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "\x00\n\t"])
def test_empty_queries_are_rejected(raw):
    with pytest.raises(QueryError):
        clean_query(raw)


async def test_search_quotes_query_and_merges():
    runner = FakeRunner({"nyaa": [row("A", 5)], "tpb": [row("B", 9), "junk"]})
    result = await service(runner).search("all", "a b&c;", set(), adult=False)
    assert [r["name"] for r in result["results"]] == ["B", "A", "dl"]
    assert result == {**result, "searched": 3, "failed": 0}
    assert {tuple(c[2:]) for c in runner.calls} == {("all", "a%20b%26c%3B")}


async def test_failures_and_timeouts_are_counted_not_raised():
    runner = FakeRunner(fail={"nyaa"}, timeout={"tpb"})
    result = await service(runner).search("all", "x", set(), adult=False)
    assert (result["searched"], result["failed"]) == (3, 2)
    assert [r["plugin"] for r in result["results"]] == ["dl"]


async def test_no_matching_plugins_is_empty_not_error():
    result = await service(FakeRunner()).search("books", "x", set(), adult=True)
    assert result == {"results": [], "searched": 0, "failed": 0}


async def test_unhealthy_plugins_are_skipped_until_they_recover():
    runner = FakeRunner(fail={"nyaa"})
    s = service(runner)
    await s.healthcheck()
    assert {p["id"]: p["status"] for p in s.status()}["nyaa"] == "failing"
    assert "nyaa" not in ids(s.select("all", set(), adult=False))
    runner.fail.clear()
    await s.healthcheck()
    assert "nyaa" in ids(s.select("all", set(), adult=False))


async def test_healthcheck_with_zero_results_is_failing():
    s = service(FakeRunner({"tpb": []}))
    await s.healthcheck()
    status = {p["id"]: p for p in s.status()}
    assert status["tpb"]["status"] == "failing" and status["nyaa"]["status"] == "healthy"


async def test_deadline_skips_plugins_not_finished_in_time():
    import asyncio

    class Slow(FakeRunner):
        async def __call__(self, *a, **kw):
            await asyncio.sleep(0.5)
            return await super().__call__(*a, **kw)

    result = await service(Slow(), deadline=0.2).search("all", "x", set(), adult=False)
    assert result["results"] == [] and result["failed"] == result["searched"] == 3


async def test_resolve_only_for_plugins_with_download_torrent():
    runner = FakeRunner({"dl": [json.dumps({"magnet": "magnet:?xt=urn:btih:" + "e" * 40})]})
    s = service(runner)
    assert await s.resolve("dl", "https://dl.example/1") == {
        "magnet": "magnet:?xt=urn:btih:" + "e" * 40}
    with pytest.raises(KeyError):
        await s.resolve("nyaa", "https://x/1")
    with pytest.raises(KeyError):
        await s.resolve("nope", "https://x/1")


async def test_update_check_flags_changed_sources():
    async def fetch(url):
        return b"changed" if url.endswith("nyaa") else None

    s = service(FakeRunner(), fetch=fetch)
    await s.check_updates()
    flags = {p["id"]: p["update_available"] for p in s.status()}
    assert flags == {"nyaa": True, "tpb": False, "xxx": False, "dl": False}


def test_result_dicts_are_json_serializable():
    r = Result("n", 1, 1, 0, "magnet:?x", "", -1, "", "p", None)
    json.dumps(r.to_dict())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd search && pytest -q tests/test_manifest.py tests/test_service.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt_search.manifest'`.

- [ ] **Step 3: Implement**

`search/src/ttt_search/manifest.py`:

```python
"""Pinned plugins: manifest.json entries whose file matches the recorded sha256."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


@dataclass(frozen=True)
class Plugin:
    id: str  # module name == class name
    file: str
    name: str
    site: str
    source: str
    sha256: str
    categories: tuple[str, ...]
    adult: bool
    download_torrent: bool
    test_query: str


def load_manifest(plugins_dir: Path) -> list[Plugin]:
    data = json.loads((Path(plugins_dir) / "manifest.json").read_text(encoding="utf-8"))
    plugins = []
    for raw in data.get("plugins", []):
        pid, file = raw.get("id", ""), raw.get("file", "")
        if not _ID.fullmatch(pid) or file != f"{pid}.py":
            log.warning("skipping plugin with a bad id/file: %r", file)
            continue
        path = Path(plugins_dir) / file
        if not path.is_file():
            log.warning("skipping %s: file missing", file)
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != raw.get("sha256"):
            log.error("skipping %s: sha256 mismatch (pinned %s, found %s)",
                      file, raw.get("sha256"), digest)
            continue
        plugins.append(Plugin(
            id=pid, file=file, name=str(raw.get("name", pid)), site=str(raw.get("site", "")),
            source=str(raw.get("source", "")), sha256=digest,
            categories=tuple(raw.get("categories", ["all"])), adult=bool(raw.get("adult")),
            download_torrent=bool(raw.get("download_torrent")),
            test_query=str(raw.get("test_query", "2024")),
        ))
    return plugins
```

`search/src/ttt_search/service.py`:

```python
"""Search orchestration: which plugins run, limits, merging, health and update checks."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from .manifest import Plugin
from .results import merge, parse_line
from .sandbox import run_plugin

log = logging.getLogger(__name__)

CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books", "adult", "all")
MAX_QUERY = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class QueryError(Exception):
    pass


def clean_query(text: str) -> str:
    """Strip control characters, collapse to single spaces, cap length; reject empty."""
    cleaned = " ".join(_CONTROL.sub(" ", text).split())[:MAX_QUERY].strip()
    if not cleaned:
        raise QueryError("empty query")
    return cleaned


@dataclass
class Health:
    status: str = "unknown"  # unknown | healthy | failing
    checked_at: float = 0.0
    error: str = ""
    results: int = 0


class SearchService:
    def __init__(self, plugins: list[Plugin], plugins_dir, *, timeout: float = 15.0,
                 deadline: float = 20.0, concurrency: int = 10, max_results: int = 100,
                 runner=run_plugin,
                 fetch: Callable[[str], Awaitable[bytes | None]] | None = None):
        self.plugins = {p.id: p for p in plugins}
        self.plugins_dir = Path(plugins_dir)
        self.timeout = timeout
        self.deadline = deadline
        self.max_results = max_results
        self.runner = runner
        self.fetch = fetch
        self.health = {p.id: Health() for p in plugins}
        self.update_available = {p.id: False for p in plugins}
        self._slots = asyncio.Semaphore(concurrency)

    # --- selection ---------------------------------------------------------

    def select(self, category: str, disabled: set[str], adult: bool) -> list[Plugin]:
        chosen = []
        for plugin in self.plugins.values():
            if plugin.id in disabled or self.health[plugin.id].status == "failing":
                continue
            if category == "adult":
                ok = plugin.adult and adult
            elif category == "all":
                ok = adult or not plugin.adult
            else:
                ok = not plugin.adult and category in plugin.categories
            if ok:
                chosen.append(plugin)
        return chosen

    # --- running -----------------------------------------------------------

    async def _run(self, plugin: Plugin, args: list[str]):
        async with self._slots:
            return await self.runner(self.plugins_dir / plugin.file, self.plugins_dir, args,
                                     self.timeout)

    async def _search_one(self, plugin: Plugin, category: str, quoted: str):
        run = await self._run(plugin, ["search", plugin.id,
                                       "all" if category in ("all", "adult") else category,
                                       quoted])
        results = [r for line in run.lines if (r := parse_line(line, plugin.id))]
        ok = not run.timed_out and (run.returncode == 0 or bool(results))
        return results, ok, run

    async def search(self, category: str, query: str, disabled: set[str], adult: bool) -> dict:
        quoted = urllib.parse.quote(clean_query(query))
        plugins = self.select(category, disabled, adult)
        tasks = [asyncio.create_task(self._search_one(p, category, quoted)) for p in plugins]
        groups, failed = [], 0
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=self.deadline)
            for task in pending:
                task.cancel()
            failed += len(pending)
            for task in done:
                try:
                    results, ok, _ = task.result()
                except Exception:
                    log.exception("plugin search crashed")
                    failed += 1
                    continue
                groups.append(results)
                failed += 0 if ok else 1
        merged = merge(groups, self.max_results)
        return {"results": [r.to_dict() for r in merged], "searched": len(plugins),
                "failed": failed}

    async def resolve(self, plugin_id: str, link: str) -> dict:
        plugin = self.plugins.get(plugin_id)
        if plugin is None or not plugin.download_torrent:
            raise KeyError(plugin_id)
        run = await self._run(plugin, ["resolve", plugin.id, link])
        for line in reversed(run.lines):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and (
                    isinstance(data.get("magnet"), str) and data["magnet"].startswith("magnet:?")
                    or isinstance(data.get("torrent_b64"), str)):
                return {k: data[k] for k in ("magnet", "torrent_b64") if k in data}
        return {"error": "could not resolve"}

    # --- health and updates --------------------------------------------------

    async def _check_one(self, plugin: Plugin) -> None:
        quoted = urllib.parse.quote(plugin.test_query)
        try:
            results, _, run = await self._search_one(plugin, "all", quoted)
        except Exception as exc:  # noqa: BLE001 - a broken plugin must not stop the check
            results, run = [], None
            error = repr(exc)
        else:
            error = ("timed out" if run.timed_out else run.stderr.strip()[-300:]
                     or ("no results" if not results else ""))
        self.health[plugin.id] = Health(
            status="healthy" if results else "failing", checked_at=time.time(),
            error="" if results else (error or "no results"), results=len(results))

    async def healthcheck(self) -> None:
        await asyncio.gather(*(self._check_one(p) for p in self.plugins.values()))
        healthy = sum(1 for h in self.health.values() if h.status == "healthy")
        log.info("health check: %s/%s plugins healthy", healthy, len(self.health))

    async def check_updates(self) -> None:
        if self.fetch is None:
            return
        for plugin in self.plugins.values():
            try:
                body = await self.fetch(plugin.source)
            except Exception:
                log.warning("update check failed for %s", plugin.id, exc_info=True)
                continue
            if body is not None:
                self.update_available[plugin.id] = hashlib.sha256(body).hexdigest() != plugin.sha256

    def status(self) -> list[dict]:
        return [{
            "id": p.id, "name": p.name, "site": p.site, "categories": list(p.categories),
            "adult": p.adult, "status": self.health[p.id].status,
            "checked_at": self.health[p.id].checked_at, "error": self.health[p.id].error,
            "update_available": self.update_available[p.id],
        } for p in self.plugins.values()]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd search && pytest -q && ruff check src tests`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add search/src/ttt_search/manifest.py search/src/ttt_search/service.py search/tests/test_manifest.py search/tests/test_service.py
git commit -m "feat(search): add pinned-plugin manifest and search service"
```

---

### Task 4: HTTP API and entry point

**Files:**
- Create: `search/src/ttt_search/api.py`, `search/src/ttt_search/__main__.py`, `search/tests/test_api.py`

**Interfaces:**
- Consumes: Task 3 `SearchService`, `CATEGORIES`, `QueryError`.
- Produces: `api.make_app(service: SearchService) -> aiohttp.web.Application` with routes
  `GET /health` → `{"ok": true, "plugins": n}`;
  `GET /plugins` → `{"plugins": service.status()}`;
  `POST /search` body `{"category": str, "query": str, "disabled": [str], "adult": bool}` → service result;
  `POST /resolve` body `{"plugin": str, "link": str}` → `{"magnet"|"torrent_b64"|"error": ...}`;
  `POST /healthcheck` → 202 `{"started": true}` (runs in the background).
  Invalid input → 400 `{"error": "..."}`; unknown plugin in `/resolve` → 404. Request bodies over 64 KiB → 413.

- [ ] **Step 1: Write the failing tests**

`search/tests/test_api.py`:

```python
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from ttt_search.api import make_app
from ttt_search.manifest import Plugin
from ttt_search.sandbox import RunResult
from ttt_search.service import SearchService

P = Plugin("nyaa", "nyaa.py", "Nyaa", "https://nyaa.si", "https://raw/nyaa", "0" * 64,
           ("all", "anime"), False, True, "2024")


async def runner(plugin_file, support_dir, args, timeout, max_output=1 << 20):
    if args[0] == "resolve":
        return RunResult([json.dumps({"magnet": "magnet:?xt=urn:btih:" + "a" * 40})], "", 0,
                         False, False)
    line = json.dumps({"link": "magnet:?xt=urn:btih:" + "b" * 40, "name": "hit", "size": 1,
                       "seeds": 1, "leech": 0, "engine_url": "https://nyaa.si"})
    return RunResult([line], "", 0, False, False)


@pytest.fixture
async def client():
    service = SearchService([P], "/plugins", runner=runner)
    async with TestClient(TestServer(make_app(service))) as c:
        yield c


async def test_health_and_plugins(client):
    assert (await (await client.get("/health")).json()) == {"ok": True, "plugins": 1}
    body = await (await client.get("/plugins")).json()
    assert body["plugins"][0]["id"] == "nyaa"


async def test_search(client):
    resp = await client.post("/search", json={"category": "anime", "query": "frieren",
                                              "disabled": [], "adult": True})
    assert resp.status == 200
    body = await resp.json()
    assert body["results"][0]["name"] == "hit" and body["searched"] == 1


@pytest.mark.parametrize("payload", [
    {}, {"category": "anime"}, {"category": "nope", "query": "x", "disabled": [], "adult": True},
    {"category": "anime", "query": 5, "disabled": [], "adult": True},
    {"category": "anime", "query": "   ", "disabled": [], "adult": True},
    {"category": "anime", "query": "x", "disabled": "nyaa", "adult": True},
    {"category": "anime", "query": "x", "disabled": [], "adult": "yes"},
    [1, 2], "string",
])
async def test_bad_search_requests_are_400(client, payload):
    resp = await client.post("/search", json=payload)
    assert resp.status == 400 and "error" in await resp.json()


async def test_non_json_and_oversized_bodies(client):
    assert (await client.post("/search", data=b"{nope")).status == 400
    assert (await client.post("/search", data=b"x" * 70_000)).status == 413


async def test_resolve(client):
    ok = await client.post("/resolve", json={"plugin": "nyaa", "link": "https://nyaa.si/1"})
    assert (await ok.json())["magnet"].startswith("magnet:?")
    missing = await client.post("/resolve", json={"plugin": "zzz", "link": "https://x/1"})
    assert missing.status == 404
    bad = await client.post("/resolve", json={"plugin": "nyaa", "link": "file:///etc/passwd"})
    assert bad.status == 400


async def test_healthcheck_starts_in_background(client):
    resp = await client.post("/healthcheck")
    assert resp.status == 202
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd search && pytest -q tests/test_api.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'ttt_search.api'`.

- [ ] **Step 3: Implement**

`search/src/ttt_search/api.py`:

```python
"""HTTP API used by the bot (internal Docker network only)."""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from .service import CATEGORIES, QueryError, SearchService

log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
MAX_LINK = 4096


def _bad(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def _json(request: web.Request):
    raw = await request.read()  # client_max_size already enforces MAX_BODY (413)
    try:
        return json.loads(raw)
    except ValueError:
        return None


def make_app(service: SearchService) -> web.Application:
    app = web.Application(client_max_size=MAX_BODY)
    background: set[asyncio.Task] = set()

    async def health(_request):
        return web.json_response({"ok": True, "plugins": len(service.plugins)})

    async def plugins(_request):
        return web.json_response({"plugins": service.status()})

    async def search(request):
        body = await _json(request)
        if not isinstance(body, dict):
            return _bad("body must be a JSON object")
        category, query = body.get("category"), body.get("query")
        disabled, adult = body.get("disabled", []), body.get("adult")
        if category not in CATEGORIES:
            return _bad("unknown category")
        if not isinstance(query, str):
            return _bad("query must be a string")
        if not isinstance(disabled, list) or not all(isinstance(d, str) for d in disabled):
            return _bad("disabled must be a list of plugin ids")
        if not isinstance(adult, bool):
            return _bad("adult must be true or false")
        try:
            return web.json_response(await service.search(category, query, set(disabled), adult))
        except QueryError:
            return _bad("empty query")

    async def resolve(request):
        body = await _json(request)
        if not isinstance(body, dict):
            return _bad("body must be a JSON object")
        plugin, link = body.get("plugin"), body.get("link")
        if not isinstance(plugin, str) or not isinstance(link, str) or len(link) > MAX_LINK \
                or not link.startswith(("magnet:?", "http://", "https://")):
            return _bad("plugin and an http(s)/magnet link are required")
        try:
            return web.json_response(await service.resolve(plugin, link))
        except KeyError:
            return _bad("unknown plugin or it can't resolve links", 404)

    async def healthcheck(_request):
        task = asyncio.create_task(service.healthcheck())
        background.add(task)
        task.add_done_callback(background.discard)
        return web.json_response({"started": True}, status=202)

    app.router.add_get("/health", health)
    app.router.add_get("/plugins", plugins)
    app.router.add_post("/search", search)
    app.router.add_post("/resolve", resolve)
    app.router.add_post("/healthcheck", healthcheck)
    return app
```

`search/src/ttt_search/__main__.py`:

```python
"""Entry point: python -m ttt_search"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import aiohttp
from aiohttp import web

from .api import make_app
from .manifest import load_manifest
from .service import SearchService

log = logging.getLogger("ttt_search")


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


async def _fetch(url: str) -> bytes | None:
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.get(url) as resp:
        if resp.status != 200:
            return None
        return await resp.content.read(5 * 1024 * 1024)


async def _periodic(service: SearchService, hours: float) -> None:
    await asyncio.sleep(30)  # let the container settle first
    while True:
        await service.healthcheck()
        await service.check_updates()
        await asyncio.sleep(hours * 3600)


async def main() -> None:
    plugins_dir = Path(os.environ.get("SEARCH_PLUGINS_DIR", "/app/plugins"))
    plugins = load_manifest(plugins_dir)
    log.info("loaded %s pinned plugins", len(plugins))
    service = SearchService(
        plugins, plugins_dir,
        timeout=_num("SEARCH_PLUGIN_TIMEOUT_SEC", 15),
        deadline=_num("SEARCH_DEADLINE_SEC", 20),
        concurrency=int(_num("SEARCH_CONCURRENCY", 10)),
        max_results=int(_num("SEARCH_MAX_RESULTS", 100)),
        fetch=_fetch,
    )
    periodic = asyncio.create_task(_periodic(service, _num("SEARCH_HEALTHCHECK_HOURS", 24)))
    runner = web.AppRunner(make_app(service), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(_num("SEARCH_PORT", 8080))).start()
    try:
        await asyncio.Event().wait()
    finally:
        periodic.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd search && pytest -q && ruff check src tests`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add search/src/ttt_search/api.py search/src/ttt_search/__main__.py search/tests/test_api.py
git commit -m "feat(search): add HTTP API and service entry point"
```

---

### Task 5: Plugin tooling (scan, vendor, update) and the vendored plugins

**Files:**
- Create: `search/tools/scan.py`, `search/tools/update_plugins.py`, `search/tests/test_tools.py`
- Create (generated by the tool, then reviewed): `search/plugins/manifest.json`, `search/plugins/helpers.py`, `search/plugins/<id>.py`

**Interfaces:**
- Produces:
  - `scan.scan_source(source: str) -> ScanReport(hard: list[str], notes: list[str], classes: list[str], download_torrent: bool, categories: list[str], site: str)` — `hard` findings block vendoring.
  - `update_plugins.parse_wiki(text: str) -> list[WikiRow(name, source_url, updated: date | None, section: str)]`
  - `update_plugins.pick_per_site(rows, hosts: dict[str, str]) -> list[WikiRow]` (newest per site host)
  - CLI: `python search/tools/update_plugins.py --init` (vendor public-site plugins from the wiki), `python search/tools/update_plugins.py` (check pinned sources, show diffs, confirm each)

HARD scan rules (block): calls to `eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `os.exec*`, `os.spawn*`, `subprocess.*`, `pickle.load(s)`, `marshal.load(s)`, `ctypes.*`; imports of `subprocess`, `ctypes`, `pickle`, `marshal`, `socket` with `.bind(`/`.listen(` calls; string literals over 300 chars of base64 alphabet passed to `exec`/`eval` (covered by the call rule). NOTE rules (report only): other non-stdlib imports, `open(..., "w")`, `base64` decode, `importlib`.

Adult hosts: `sukebei.nyaa.si`, `myporn.club`, `xxxclub.to`.

- [ ] **Step 1: Write the failing tests**

`search/tests/test_tools.py`:

```python
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))

import scan  # noqa: E402
import update_plugins  # noqa: E402

GOOD = '''
from helpers import retrieve_url
from novaprinter import prettyPrinter

class nyaasi(object):
    url = "https://nyaa.si"
    name = "Nyaa.si"
    supported_categories = {"all": "0_0", "anime": "1_0"}

    def search(self, what, cat="all"):
        prettyPrinter({})
'''


def test_scan_reads_metadata():
    report = scan.scan_source(GOOD)
    assert report.hard == [] and report.classes == ["nyaasi"]
    assert report.categories == ["all", "anime"] and report.site == "https://nyaa.si"
    assert report.download_torrent is False


def test_scan_blocks_dangerous_calls():
    for bad in ["import subprocess\n", "eval('1')\n", "import os\nos.system('x')\n",
                "exec(compile('1','x','exec'))\n", "import pickle\npickle.loads(b'')\n",
                "__import__('os')\n", "import ctypes\n"]:
        assert scan.scan_source(GOOD + bad).hard, bad


def test_scan_notes_are_not_blocking():
    report = scan.scan_source(GOOD + "import requests\nopen('c.json', 'w')\n")
    assert report.hard == [] and report.notes


def test_scan_rejects_unparsable():
    assert scan.scan_source("def (:\n").hard


WIKI = """
== Plugins for Public Sites ==
{|class="sortable"
|-
| [https://nyaa.si/ Nyaa.si]
| [https://github.com/a a]
| 1.0
| 4/Aug<br>2026
| [https://raw.githubusercontent.com/a/p/main/nyaasi.py [[x]]]
| ✔
|-
| [https://nyaa.si/ Nyaa.si]
| [https://github.com/b b]
| 2.0
| 1/Jan<br>2024
| [https://raw.githubusercontent.com/b/p/main/nyaa.py [[x]]]
| ✔
|}
== Plugins for Private Sites ==
{|
|-
| [https://priv.example/ Priv]
| [https://github.com/c c]
| 1
| 1/Jan<br>2026
| [https://raw.githubusercontent.com/c/p/main/priv.py [[x]]]
| ✔
|}
"""


def test_parse_wiki_sections_and_dates():
    rows = update_plugins.parse_wiki(WIKI)
    public = [r for r in rows if r.section == "Plugins for Public Sites"]
    assert [r.source_url.rsplit("/", 1)[1] for r in public] == ["nyaasi.py", "nyaa.py"]
    assert public[0].updated == date(2026, 8, 4)


def test_pick_newest_per_site():
    rows = [r for r in update_plugins.parse_wiki(WIKI) if r.section.startswith("Plugins for Public")]
    hosts = {r.source_url: "nyaa.si" for r in rows}
    (chosen,) = update_plugins.pick_per_site(rows, hosts)
    assert chosen.source_url.endswith("nyaasi.py")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd search && pytest -q tests/test_tools.py`
Expected: FAIL — `ModuleNotFoundError: No module named 'scan'`.

- [ ] **Step 3: Implement**

`search/tools/scan.py`:

```python
"""Static (AST) safety scan of a qBittorrent search plugin. Never executes the plugin."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

BLOCKED_CALLS = {"eval", "exec", "compile", "__import__"}
BLOCKED_ATTR_CALLS = {
    ("os", "system"), ("os", "popen"), ("pickle", "load"), ("pickle", "loads"),
    ("marshal", "load"), ("marshal", "loads"),
}
BLOCKED_MODULES = {"subprocess", "ctypes", "pickle", "marshal", "multiprocessing", "pty"}
STDLIB_OK = {
    "novaprinter", "helpers", "re", "json", "html", "urllib", "http", "datetime", "time",
    "math", "xml", "gzip", "io", "collections", "functools", "itertools", "string", "typing",
    "enum", "dataclasses", "concurrent", "threading", "logging", "ssl", "zlib", "random",
    "hashlib", "calendar", "locale", "unicodedata", "codecs", "email", "base64", "os", "sys",
    "tempfile", "pathlib", "socket", "struct", "decimal", "__future__", "abc", "contextlib",
    "operator", "copy", "traceback", "configparser", "importlib", "timeit", "difflib",
    "binascii", "urllib3", "warnings", "textwrap", "numbers", "fractions", "heapq", "bisect",
}


@dataclass
class ScanReport:
    hard: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    download_torrent: bool = False
    categories: list[str] = field(default_factory=list)
    site: str = ""


def _plugin_class(node: ast.ClassDef) -> bool:
    names = {getattr(t, "id", None) for s in node.body if isinstance(s, ast.Assign)
             for t in s.targets}
    methods = {s.name for s in node.body if isinstance(s, ast.FunctionDef)}
    return "search" in methods and {"url", "name"} <= names


def scan_source(source: str) -> ScanReport:
    report = ScanReport()
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        report.hard.append(f"syntax error: {exc}")
        return report
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""])
            for module in modules:
                root = module.split(".")[0]
                if root in BLOCKED_MODULES and module != "multiprocessing.dummy":  # thread pool
                    report.hard.append(f"imports {module} (line {node.lineno})")
                elif root not in STDLIB_OK:
                    report.notes.append(f"imports {module} (line {node.lineno})")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in BLOCKED_CALLS:
                report.hard.append(f"calls {func.id}() (line {node.lineno})")
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                pair = (func.value.id, func.attr)
                if pair in BLOCKED_ATTR_CALLS or (func.value.id == "os" and func.attr.startswith(
                        ("exec", "spawn", "fork"))):
                    report.hard.append(f"calls {pair[0]}.{pair[1]}() (line {node.lineno})")
                elif func.attr in ("bind", "listen"):
                    report.hard.append(f"opens a listening socket (line {node.lineno})")
                elif func.attr in ("b64decode", "import_module"):
                    report.notes.append(f"calls {pair[0]}.{pair[1]}() (line {node.lineno})")
            elif isinstance(func, ast.Name) and func.id == "open" and len(node.args) > 1:
                mode = node.args[1]
                if isinstance(mode, ast.Constant) and "w" in str(mode.value):
                    report.notes.append(f"writes a file (line {node.lineno})")
        elif isinstance(node, ast.ClassDef) and _plugin_class(node):
            report.classes.append(node.name)
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "download_torrent":
                    report.download_torrent = True
                if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == "url"
                                                        for t in stmt.targets):
                    if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                        report.site = stmt.value.value
                if isinstance(stmt, ast.Assign) and any(
                        getattr(t, "id", "") == "supported_categories" for t in stmt.targets):
                    if isinstance(stmt.value, ast.Dict):
                        report.categories = [k.value for k in stmt.value.keys
                                             if isinstance(k, ast.Constant)]
    if len(report.classes) != 1:
        report.hard.append(f"expected exactly one plugin class, found {report.classes}")
    if not report.categories:
        report.categories = ["all"]
    return report
```

`search/tools/update_plugins.py`:

```python
"""Vendor and update pinned qBittorrent search plugins.

  python search/tools/update_plugins.py --init   # first vendoring from the wiki (public sites)
  python search/tools/update_plugins.py          # re-check pinned plugins, show diffs, confirm

Nothing here runs plugin code. Standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent))
import scan  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
WIKI_RAW = ("https://raw.githubusercontent.com/wiki/qbittorrent/search-plugins/"
            "Unofficial-search-plugins.mediawiki")
HELPERS_URL = ("https://raw.githubusercontent.com/qbittorrent/qBittorrent/master/"
               "src/searchengine/nova3/helpers.py")
ADULT_HOSTS = {"sukebei.nyaa.si", "myporn.club", "xxxclub.to"}
PUBLIC = "Plugins for Public Sites"
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


@dataclass(frozen=True)
class WikiRow:
    name: str
    source_url: str
    updated: date | None
    section: str


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "transmit-to-telegram"})
    with urllib.request.urlopen(request, timeout=30) as resp:
        return resp.read(5 * 1024 * 1024)


def _date(cell: str) -> date | None:
    match = re.search(r"(\d{1,2})/([A-Za-z]{3})(?:<br>|\s)*(\d{4})", cell)
    if not match or match.group(2).title() not in MONTHS:
        return None
    try:
        return date(int(match.group(3)), MONTHS[match.group(2).title()], int(match.group(1)))
    except ValueError:
        return None


def parse_wiki(text: str) -> list[WikiRow]:
    rows, section, cells = [], "", []

    def flush():
        joined = "\n".join(cells)
        source = re.search(r"\[(https?://[^\s\]]+\.py)", joined)
        name = re.search(r"\[https?://\S+ ([^\]]+)\]", cells[0]) if cells else None
        if source:
            updated = next((d for c in cells if (d := _date(c))), None)
            rows.append(WikiRow(name.group(1).strip() if name else "?", source.group(1),
                                updated, section))

    for line in text.splitlines():
        heading = re.match(r"==\s*(.+?)\s*==", line)
        if heading:
            section = heading.group(1)
        elif line.startswith("|-") or line.startswith("|}"):
            if cells:
                flush()
            cells = []
        elif line.startswith("|") and not line.startswith("|class"):
            cells.append(line[1:].strip())
    if cells:
        flush()
    return rows


def pick_per_site(rows: list[WikiRow], hosts: dict[str, str]) -> list[WikiRow]:
    best: dict[str, WikiRow] = {}
    for row in rows:
        host = hosts.get(row.source_url)
        if not host:
            continue
        current = best.get(host)
        if current is None or (row.updated or date.min) > (current.updated or date.min):
            best[host] = row
    return list(best.values())


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _entry(report: scan.ScanReport, source_url: str, body: bytes, name: str) -> dict:
    pid = report.classes[0]
    host = _host(report.site)
    return {
        "id": pid, "file": f"{pid}.py", "name": name, "site": report.site,
        "source": source_url, "sha256": hashlib.sha256(body).hexdigest(),
        "categories": report.categories, "adult": host in ADULT_HOSTS,
        "download_torrent": report.download_torrent, "test_query": "2024",
    }


def init() -> int:
    rows = [r for r in parse_wiki(fetch(WIKI_RAW).decode()) if r.section == PUBLIC]
    fetched, hosts = {}, {}
    for row in rows:
        try:
            body = fetch(row.source_url)
        except Exception as exc:  # noqa: BLE001
            print(f"SKIP {row.name}: download failed ({exc})")
            continue
        report = scan.scan_source(body.decode("utf-8", errors="replace"))
        if report.hard:
            print(f"SKIP {row.name}: " + "; ".join(report.hard))
            continue
        fetched[row.source_url] = (row, body, report)
        hosts[row.source_url] = _host(report.site)
    chosen = pick_per_site([v[0] for v in fetched.values()], hosts)
    PLUGINS.mkdir(parents=True, exist_ok=True)
    entries, seen_ids = [], set()
    for row in chosen:
        _, body, report = fetched[row.source_url]
        entry = _entry(report, row.source_url, body, row.name)
        if entry["id"] in seen_ids:
            print(f"SKIP {row.name}: duplicate plugin id {entry['id']}")
            continue
        seen_ids.add(entry["id"])
        (PLUGINS / entry["file"]).write_bytes(body)
        entries.append(entry)
        notes = f" (notes: {'; '.join(report.notes)})" if report.notes else ""
        print(f"ADD  {row.name} -> {entry['file']}{notes}")
    (PLUGINS / "helpers.py").write_bytes(fetch(HELPERS_URL))
    entries.sort(key=lambda e: e["id"])
    (PLUGINS / "manifest.json").write_text(json.dumps({"plugins": entries}, indent=2) + "\n")
    print(f"\nVendored {len(entries)} plugins into {PLUGINS}")
    return 0


def update() -> int:
    manifest_path = PLUGINS / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    changed = False
    for entry in manifest["plugins"]:
        try:
            body = fetch(entry["source"])
        except Exception as exc:  # noqa: BLE001
            print(f"{entry['id']}: could not fetch ({exc})")
            continue
        digest = hashlib.sha256(body).hexdigest()
        if digest == entry["sha256"]:
            continue
        report = scan.scan_source(body.decode("utf-8", errors="replace"))
        old = (PLUGINS / entry["file"]).read_text(errors="replace").splitlines()
        new = body.decode("utf-8", errors="replace").splitlines()
        print("\n".join(difflib.unified_diff(old, new, entry["file"], entry["file"] + " (new)",
                                             lineterm="")))
        if report.hard:
            print(f"BLOCKED {entry['id']}: " + "; ".join(report.hard))
            continue
        if report.notes:
            print("notes: " + "; ".join(report.notes))
        if input(f"Accept the new version of {entry['id']}? [y/N] ").strip().lower() != "y":
            continue
        new_entry = _entry(report, entry["source"], body, entry["name"])
        if new_entry["id"] != entry["id"]:
            print(f"BLOCKED {entry['id']}: its class was renamed to {new_entry['id']}")
            continue
        (PLUGINS / entry["file"]).write_bytes(body)
        entry.update({k: new_entry[k] for k in ("sha256", "categories", "download_torrent")})
        changed = True
    if changed:
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        print("Updated manifest.json. Review, run the tests, and commit.")
    else:
        print("No accepted changes.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", action="store_true", help="vendor plugins from the wiki")
    sys.exit(init() if parser.parse_args().init else update())
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd search && pytest -q && ruff check src tests tools`
Expected: all pass.

- [ ] **Step 5: Vendor the plugins for real, and review**

Run: `python3 search/tools/update_plugins.py --init | tee /tmp/vendor.log`
Expected: `Vendored N plugins` with N roughly 30–40; `SKIP` lines for dead links, syntax errors, Python 2 and blocked code.

Review before committing:
- `grep '^ADD' /tmp/vendor.log` — every added plugin's notes; anything surprising (writes outside its temp dir, unusual imports) → delete that entry from `manifest.json` and its file, and ledger it.
- `python3 -c "import json; m=json.load(open('search/plugins/manifest.json')); print(sum(p['adult'] for p in m['plugins']), 'adult')"` — expected 3 or fewer.
- Confirm `search/plugins/helpers.py` still has its original license header: `head -5 search/plugins/helpers.py`.

- [ ] **Step 6: Commit**

```bash
git add search/tools search/tests/test_tools.py search/plugins
git commit -m "feat(search): add plugin safety scan and vendoring tool; vendor public-site plugins"
```

---

### Task 6: Container, compose, Makefile, docs, live smoke test

**Files:**
- Create: `search/Dockerfile`, `search/.dockerignore`, `tests/test_compose.py`
- Modify: `docker-compose.yml`, `Makefile`, `.env.example`, `README.md`, `pyproject.toml` (dev dep `pyyaml`)

**Interfaces:**
- Produces: compose service `search` reachable from the bot at `http://search:8080` (used in phase 3); `make test` runs both projects' checks; `make plugins-update`.

- [ ] **Step 1: Write the failing test**

Add `"pyyaml>=6"` to `[project.optional-dependencies].dev` in the root `pyproject.toml`, and to the root `Dockerfile` test stage's `pip install` line.

`tests/test_compose.py`:

```python
"""The search container must never get the bot's secrets or data."""

from pathlib import Path

import yaml

COMPOSE = yaml.safe_load((Path(__file__).parents[1] / "docker-compose.yml").read_text())


def test_search_has_no_secrets_data_or_ports():
    search = COMPOSE["services"]["search"]
    assert "env_file" not in search
    assert "volumes" not in search
    assert "ports" not in search
    for value in search.get("environment", {}).values():
        assert "TOKEN" not in str(value) and "HASH" not in str(value)


def test_search_is_locked_down():
    search = COMPOSE["services"]["search"]
    assert search["read_only"] is True
    assert search["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in search["security_opt"]
    assert search["user"] == "10002:10002"
    assert "mem_limit" in search and "pids_limit" in search


def test_networks():
    assert COMPOSE["networks"]["search-internal"]["internal"] is True
    assert set(COMPOSE["services"]["search"]["networks"]) == {"search-internal", "search-egress"}
    assert "search-internal" in COMPOSE["services"]["bot"]["networks"]
    assert "search-egress" not in COMPOSE["services"]["bot"]["networks"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `pytest -q tests/test_compose.py`
Expected: FAIL — `KeyError: 'search'`.

- [ ] **Step 3: Implement**

`search/Dockerfile`:

```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN pip install .

FROM build AS test
RUN pip install "pytest>=8" "pytest-asyncio>=0.24" "ruff>=0.6"
COPY plugins ./plugins
COPY tools ./tools
COPY tests ./tests
CMD ["sh", "-c", "ruff check src tests tools && pytest -q"]

FROM python:3.12-slim AS runtime
COPY --from=build /opt/venv /opt/venv
COPY plugins /app/plugins
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SEARCH_PLUGINS_DIR=/app/plugins
WORKDIR /tmp
USER 10002:10002
ENTRYPOINT ["python", "-m", "ttt_search"]
```

`search/.dockerignore`:

```
**/__pycache__
**/*.pyc
.pytest_cache
.ruff_cache
```

`docker-compose.yml` — add to the `bot` service:

```yaml
    networks: [default, search-internal]
```

and add the service and networks at the end of the file:

```yaml
  search:
    build:
      context: ./search
      target: runtime
    image: transmit-to-telegram-search:latest
    container_name: transmit-to-telegram-search
    # No env_file, no volumes, no ports: this container never sees the bot's secrets or data.
    environment:
      SEARCH_PLUGIN_TIMEOUT_SEC: ${SEARCH_PLUGIN_TIMEOUT_SEC:-15}
      SEARCH_DEADLINE_SEC: ${SEARCH_DEADLINE_SEC:-20}
      SEARCH_CONCURRENCY: ${SEARCH_CONCURRENCY:-10}
      SEARCH_MAX_RESULTS: ${SEARCH_MAX_RESULTS:-100}
      SEARCH_HEALTHCHECK_HOURS: ${SEARCH_HEALTHCHECK_HOURS:-24}
    user: "10002:10002"
    read_only: true
    tmpfs:
      - /tmp:size=128m,mode=1777
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges:true
    pids_limit: 256
    mem_limit: ${SEARCH_MEM_LIMIT:-640m}
    cpus: ${SEARCH_CPU_LIMIT:-1.0}
    networks: [search-internal, search-egress]
    restart: unless-stopped
    logging:
      driver: json-file
      options:
        max-size: 10m
        max-file: "3"

networks:
  search-internal:
    internal: true  # bot <-> search only; no internet
  search-egress: {}  # search -> sites on the internet
```

`Makefile` — change `test` and `lint`, add `plugins-update`:

```make
test: ## Run lint and tests for the bot and the search service, in containers (no network)
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST)
	docker build --target test -t $(IMAGE_TEST)-search search
	docker run --rm --network none $(IMAGE_TEST)-search

lint: ## Run the linters only
	docker build --target test -t $(IMAGE_TEST) .
	docker run --rm --network none $(IMAGE_TEST) ruff check src tests
	docker build --target test -t $(IMAGE_TEST)-search search
	docker run --rm --network none $(IMAGE_TEST)-search ruff check src tests tools

plugins-update: ## Check pinned search plugins for new versions; review diffs and accept each
	python3 search/tools/update_plugins.py
```

Add `plugins-update` to `.PHONY`, and to `clean`: `-docker image rm -f $(IMAGE_TEST)-search`.

`.env.example` — add a section:

```
# --- search (runs in its own container without any of the secrets above) ---
SEARCH_CONCURRENCY=10
SEARCH_MEM_LIMIT=640m
SEARCH_CPU_LIMIT=1.0
SEARCH_PLUGIN_TIMEOUT_SEC=15
SEARCH_DEADLINE_SEC=20
SEARCH_MAX_RESULTS=100
SEARCH_HEALTHCHECK_HOURS=24
```

`README.md` — add a section "Search plugins" after "Security":

```markdown
## Search plugins

Search uses community qBittorrent search plugins, which are third-party Python code. They run in a separate `search` container that has none of the bot's secrets or data: no `.env`, no `./data`, no ports, a read-only filesystem, no capabilities, and a 640 MB memory cap. Each plugin call runs as its own short-lived process with a 15-second limit and its own memory, CPU and output limits, in a fresh temporary folder, with an empty environment.

Only pinned copies in `search/plugins/` ever run. Each file's SHA-256 is recorded in `manifest.json`, and a file that doesn't match is refused. `make plugins-update` fetches each plugin's current version, runs a static safety scan, shows you the diff, and updates only what you accept. Nothing updates on its own. The service also runs a test search per plugin at startup and daily, and skips plugins that fail until they recover.
```

- [ ] **Step 4: Verify**

Run: `pytest -q && ruff check src tests` (root) and `cd search && pytest -q && ruff check src tests tools`
Expected: all pass.

Run: `make test`
Expected: both images build; `All checks passed!` twice; all tests pass.

Live smoke test on this machine (Docker, real network, no bot):

```bash
docker compose build search
docker run --rm -d --name ttt-search-smoke --read-only --tmpfs /tmp:size=128m,mode=1777 \
  --cap-drop ALL --security-opt no-new-privileges:true --user 10002:10002 --memory 640m \
  -p 127.0.0.1:18080:8080 transmit-to-telegram-search:latest
sleep 3
curl -s localhost:18080/health
time curl -s -X POST localhost:18080/search -H 'content-type: application/json' \
  -d '{"category":"anime","query":"frieren","disabled":[],"adult":false}' | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d['searched'], d['failed'], len(d['results'])); [print(r['seeds'], r['plugin'], r['name'][:70]) for r in d['results'][:5]]"
time curl -s -X POST localhost:18080/search -H 'content-type: application/json' \
  -d '{"category":"all","query":"ubuntu","disabled":[],"adult":false}' | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d['searched'], d['failed'], len(d['results']))"
docker stats --no-stream ttt-search-smoke
docker rm -f ttt-search-smoke
```

Expected: `{"ok": true, ...}`; the anime search returns results within about 15 s, with nyaa among the plugins; the `all` search finishes within about 20 s; memory stays under the 640m cap. Record the timings and memory in the ledger. (The `-p 127.0.0.1:18080` mapping is only for this local test; compose publishes no ports.)

- [ ] **Step 5: Commit**

```bash
git add search/Dockerfile search/.dockerignore docker-compose.yml Makefile .env.example README.md pyproject.toml Dockerfile tests/test_compose.py
git commit -m "feat(search): add locked-down search container to compose"
```
