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
            data = f"sa:t:{p.id}:{page}"  # by id: stays right if the plugin list changes
            rows.append([Button.inline(label, (data if len(data) <= 64
                                               else f"sa:p:{page}").encode())])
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
            case ["t", plugin_id, page] if _int(page) is not None:
                try:
                    known = {p.id for p in await self._plugins()}
                except SearchUnavailable:
                    known = set()
                if plugin_id in known:
                    await self.settings.toggle(plugin_id)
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
