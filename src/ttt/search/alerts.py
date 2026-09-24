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
