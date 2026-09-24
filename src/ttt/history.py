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
