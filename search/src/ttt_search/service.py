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
from .sandbox import RESOLVE_MAX_OUTPUT, run_plugin

log = logging.getLogger(__name__)

CATEGORIES = ("anime", "movies", "tv", "music", "games", "software", "books", "adult", "all")
MAX_QUERY = 200
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class QueryError(Exception):
    pass


def clean_query(text: str) -> str:
    """Strip control characters, collapse to single spaces, cap length; reject empty."""
    text = text.encode("utf-8", "ignore").decode("utf-8")  # drop lone surrogates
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
                 health_concurrency: int = 3, grace: float | None = 5.0, runner=run_plugin,
                 fetch: Callable[[str], Awaitable[bytes | None]] | None = None):
        self.plugins = {p.id: p for p in plugins}
        self.plugins_dir = Path(plugins_dir)
        self.timeout = timeout
        self.deadline = deadline
        self.max_results = max_results
        self.grace = grace
        self.runner = runner
        self.fetch = fetch
        self.health = {p.id: Health() for p in plugins}
        self.update_available = {p.id: False for p in plugins}
        self._health_task: asyncio.Task | None = None
        self._slots = asyncio.Semaphore(concurrency)
        # health checks get their own small pool so they never delay a user's search
        self._health_slots = asyncio.Semaphore(health_concurrency)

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

    async def _run(self, plugin: Plugin, args: list[str], slots=None, **limits):
        async with slots or self._slots:
            return await self.runner(self.plugins_dir / plugin.file, self.plugins_dir, args,
                                     self.timeout, **limits)

    async def _search_one(self, plugin: Plugin, category: str, quoted: str, slots=None):
        run = await self._run(plugin, ["search", plugin.id,
                                       "all" if category in ("all", "adult") else category,
                                       quoted], slots,
                        # stop paging plugins once they've printed more than can be shown
                        max_lines=self.max_results, grace=self.grace)
        results = [r for line in run.lines if (r := parse_line(line, plugin.id))]
        # results printed before a timeout or crash still count (paging plugins run long)
        ok = bool(results) or (not run.timed_out and run.returncode == 0)
        return results, ok, run

    async def search(self, category: str, query: str, disabled: set[str], adult: bool) -> dict:
        quoted = urllib.parse.quote(clean_query(query))
        plugins = self.select(category, disabled, adult)
        tasks = {asyncio.create_task(self._search_one(p, category, quoted)): p for p in plugins}
        groups, failed = [], 0
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=self.deadline)
            for task in pending:
                task.cancel()
                log.info("plugin %s: skipped, search deadline reached", tasks[task].id)
            failed += len(pending)
            for task in done:
                plugin = tasks[task]
                try:
                    results, ok, run = task.result()
                except Exception:
                    log.exception("plugin %s crashed", plugin.id)
                    failed += 1
                    continue
                groups.append(results)
                if not ok:
                    failed += 1
                    reason = "timed out" if run.timed_out else (
                        run.stderr.strip().splitlines() or [f"exit {run.returncode}"])[-1]
                    log.info("plugin %s failed: %s", plugin.id, reason[:200])
        merged = merge(groups, self.max_results)
        return {"results": [r.to_dict() for r in merged], "searched": len(plugins),
                "failed": failed}

    async def resolve(self, plugin_id: str, link: str) -> dict:
        plugin = self.plugins.get(plugin_id)
        if plugin is None or not plugin.download_torrent:
            raise KeyError(plugin_id)
        run = await self._run(plugin, ["resolve", plugin.id, link],
                              max_output=RESOLVE_MAX_OUTPUT)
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
            results, _, run = await self._search_one(plugin, "all", quoted, self._health_slots)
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

    def start_healthcheck(self) -> bool:
        """Start a background health check unless one is already running."""
        if self._health_task is not None and not self._health_task.done():
            return False
        self._health_task = asyncio.create_task(self.healthcheck())
        return True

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
