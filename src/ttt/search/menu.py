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
        """True while a typed name should start a search: after picking a category, and
        after results are shown (typing again searches again in the same category)."""
        session = self.store.current(user_id)
        return session is not None and session.state in ("query", "results")

    def active(self, user_id: int) -> bool:
        return self.store.current(user_id) is not None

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
            # no site searched (all failing or turned off), or every searched site failed
            unavailable = not hits and (searched == 0 or failed == searched)
        if self.store.get(session.user_id, session.id) is not session:
            return  # replaced or cancelled while searching
        session.hits, session.page, session.state = hits, 0, "results"
        if unavailable:
            view = views.unavailable(session.id, lang)
        elif not hits:
            view = views.nothing_found(session.id, lang, session.query)
        else:
            view = views.results(session.id, lang, session.category, session.query, hits, 0)
        try:
            await self._show(session, *view)
        except Exception:
            log.exception("could not show search results")
            session.hits = []
            await self._show(session, *views.unavailable(session.id, lang))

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
