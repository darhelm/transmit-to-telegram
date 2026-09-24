"""🕘 History: a user's own past downloads, with one-tap re-download."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

from telethon import Button, errors

from . import fmt
from .db import Database, DownloadEntry, SearchEntry, User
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


def _tabs(lang: str | None) -> list:
    return [Button.inline(t(lang, "history_tab_downloads"), b"h:p:0"),
            Button.inline(t(lang, "history_tab_searches"), b"h:s:0")]


def render_list(entries: list[DownloadEntry], total: int, page: int,
                lang: str | None) -> tuple[str, list]:
    if total == 0:
        return t(lang, "history_empty"), [
            _tabs(lang), [Button.inline(t(lang, "btn_close"), b"h:x")]]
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
    buttons.insert(0, _tabs(lang))
    return "\n".join(lines), buttons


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
    buttons.append([Button.inline(t(lang, "btn_clear_history"), f"h:c:{page}:s".encode()),
                    Button.inline(t(lang, "btn_close"), b"h:x")])
    return "\n".join(lines), buttons


def render_entry(entry: DownloadEntry, page: int, lang: str | None) -> tuple[str, list]:
    text = t(lang, "history_entry", name=_name(entry, NAME_IN_CARD), size=_size(entry),
             date=_date(entry), outcome=t(lang, f"outcome_{entry.outcome}"))
    buttons = [[Button.inline(t(lang, "btn_again"), f"h:a:{entry.id}".encode())],
               [Button.inline(t(lang, "btn_back"), f"h:p:{page}".encode()),
                Button.inline(t(lang, "btn_close"), b"h:x")]]
    return text, buttons


async def _edit(event, text: str, buttons) -> None:
    try:
        await event.edit(text, buttons=buttons, parse_mode="html")
    except errors.MessageNotModifiedError:
        pass  # a repeated tap asked for what is already shown


def _int(value: str) -> int | None:
    return int(value) if value.isdigit() else None


class HistoryMenu:
    def __init__(self, db: Database, client, jobs, max_torrent_bytes: int,
                 rerun_search: Callable[[int, User, str, str], Awaitable[None]] | None = None):
        self._db = db
        self._client = client
        self._jobs = jobs
        self._max_bytes = max_torrent_bytes
        self._rerun = rerun_search

    async def _page(self, user: User, page: int) -> tuple[str, list]:
        total = await self._db.count_downloads(user.id)
        page = min(max(page, 0), _pages(total) - 1)
        entries = await self._db.list_downloads(user.id, page * PER_PAGE, PER_PAGE)
        return render_list(entries, total, page, user.lang)

    async def _searches(self, user: User, page: int) -> tuple[str, list]:
        total = await self._db.count_searches(user.id)
        page = min(max(page, 0), _pages(total) - 1)
        entries = await self._db.list_searches(user.id, page * PER_PAGE, PER_PAGE)
        return render_searches(entries, total, page, user.lang)

    async def open(self, chat_id: int, user: User) -> None:
        text, buttons = await self._page(user, 0)
        await self._client.send_message(chat_id, text, buttons=buttons, parse_mode="html")

    async def on_callback(self, event, user: User) -> None:
        parts = event.data.decode(errors="ignore").split(":")[1:]
        lang = user.lang
        match parts:
            case ["p", page] if _int(page) is not None:
                text, buttons = await self._page(user, _int(page))
                await _edit(event, text, buttons)
            case ["e", entry_id, page] if _int(entry_id) is not None and _int(page) is not None:
                entry = await self._db.get_download(user.id, _int(entry_id))
                if entry is None:
                    await event.answer(t(lang, "history_missing"), alert=True)
                    return
                text, buttons = render_entry(entry, _int(page), lang)
                await _edit(event, text, buttons)
            case ["a", entry_id] if _int(entry_id) is not None:
                entry = await self._db.get_download(user.id, _int(entry_id))
                if entry is None:
                    await event.answer(t(lang, "history_missing"), alert=True)
                    return
                await self._download_again(event.chat_id, user, entry)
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
            case ["c", page, *tab] if _int(page) is not None and tab in ([], ["s"]):
                back = f"h:s:{page}" if tab else f"h:p:{page}"  # "Keep" returns to that tab
                buttons = [[Button.inline(t(lang, "btn_yes_clear"), b"h:cy"),
                            Button.inline(t(lang, "btn_keep"), back.encode())]]
                await _edit(event, t(lang, "confirm_clear"), buttons)
            case ["cy"]:
                await self._db.clear_history(user.id)
                await _edit(event, t(lang, "history_cleared"),
                            [[Button.inline(t(lang, "btn_close"), b"h:x")]])
            case ["x"]:
                await event.delete()
            case _:
                pass  # stale or malformed button: ignore
        await event.answer()

    async def _download_again(self, chat_id: int, user: User, entry: DownloadEntry) -> None:
        anchor = await self._client.send_message(
            chat_id, t(user.lang, "again_anchor", name=_name(entry, NAME_IN_CARD)),
            parse_mode="html")

        async def get_source():
            return source_of(entry, self._max_bytes)

        await self._jobs.submit(user.id, chat_id, user.lang or "en", anchor.id, get_source)
