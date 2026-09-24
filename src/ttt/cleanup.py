"""Deletes chat messages and server files once their timer runs out.

Everything to delete is stored in SQLite first, so deletions still happen after
a crash or restart.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from telethon import TelegramClient

from .db import Database
from .packager import remove_tree

log = logging.getLogger(__name__)

TICK = 3.0


class Cleaner:
    def __init__(self, db: Database, client: TelegramClient, root: Path):
        self._db = db
        self._client = client
        self._root = root
        self._on_group_done: list[Callable[[str], Awaitable[None]]] = []

    def on_group_done(self, callback: Callable[[str], Awaitable[None]]) -> None:
        self._on_group_done.append(callback)

    async def track(self, grp: str, chat_id: int, msg_ids: Iterable[int],
                    delay: float | None = None) -> None:
        """Register messages. delay=None keeps them until schedule() is called."""
        at = None if delay is None else time.time() + delay
        for msg_id in msg_ids:
            await self._db.add_cleanup(grp, chat_id=chat_id, msg_id=msg_id, delete_at=at)

    async def track_path(self, grp: str, path: Path) -> None:
        await self._db.add_cleanup(grp, path=str(path))

    async def schedule(self, grp: str, delay: float) -> None:
        """Start (or restart) the countdown for everything in the group."""
        await self._db.schedule_group(grp, time.time() + delay)

    async def forget(self, chat_id: int, msg_id: int) -> None:
        await self._db.forget_message(chat_id, msg_id)

    async def drop(self, grp: str) -> None:
        """Forget a group without deleting anything (its files were taken over)."""
        await self._db.drop_group(grp)

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("cleanup tick failed")
            await asyncio.sleep(TICK)

    async def tick(self) -> None:
        rows = await self._db.due_cleanup(time.time())
        if not rows:
            return
        by_chat: dict[int, list[int]] = defaultdict(list)
        for row in rows:
            if row.msg_id is not None and row.chat_id is not None:
                by_chat[row.chat_id].append(row.msg_id)
            if row.path:
                try:
                    await asyncio.to_thread(remove_tree, Path(row.path), self._root)
                except Exception:
                    log.exception("could not delete %s", row.path)
        for chat_id, msg_ids in by_chat.items():
            try:
                await self._client.delete_messages(chat_id, msg_ids)
            except Exception:
                # Already deleted, too old, or chat gone: nothing more we can do.
                log.warning("could not delete messages in %s", chat_id, exc_info=True)
        await self._db.remove_cleanup([r.id for r in rows])

        for grp in {r.grp for r in rows}:
            if not await self._db.group_exists(grp):
                for callback in self._on_group_done:
                    try:
                        await callback(grp)
                    except Exception:
                        log.exception("group-done callback failed for %s", grp)
