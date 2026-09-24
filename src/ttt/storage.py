"""Storage accounting: how much a job needs and whether it fits right now."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .db import Database
from .torrent.validate import TorrentFile

MODE_RAW = "raw"  # single file, sent as-is
MODE_ZIP = "zip"  # several files, one name.zip
MODE_SPLIT = "split"  # one zip cut into name_partN.zip

LIMIT_KEY = "storage_limit_bytes"


def zip_overhead(files: Iterable[TorrentFile]) -> int:
    """Generous upper bound on zip headers + central directory size."""
    return 1024 * 1024 + sum(256 + 2 * len(f.path.encode()) for f in files if not f.pad)


def payload_size(files: Iterable[TorrentFile]) -> int:
    return sum(f.size for f in files if not f.pad)


def decide_mode(files: list[TorrentFile], part_size: int) -> str:
    real = [f for f in files if not f.pad]
    total = payload_size(real)
    if len(real) == 1 and total <= part_size:
        return MODE_RAW
    if total + zip_overhead(real) <= part_size:
        return MODE_ZIP
    return MODE_SPLIT


def required_bytes(files: list[TorrentFile], part_size: int) -> int:
    """Peak disk usage for a job: the download plus whatever packaging needs."""
    total = sum(f.size for f in files)  # pad files may be written to disk too
    mode = decide_mode(files, part_size)
    if mode == MODE_RAW:
        return total
    if mode == MODE_ZIP:
        return 2 * total + zip_overhead(files)
    return total + part_size  # parts are made, uploaded and deleted one by one


def capacity(limit: int | None, disk_free: int, used: int, margin: int) -> int:
    """Largest job that could ever run, once everything else has been cleaned up."""
    by_disk = disk_free + used - margin
    return max(0, by_disk if limit is None else min(limit, by_disk))


def available(limit: int | None, disk_free: int, used: int, reserved: int, margin: int) -> int:
    """Space a new job can reserve right now."""
    unwritten = max(0, reserved - used)  # reserved but not on disk yet
    by_disk = disk_free - unwritten - margin
    free = by_disk if limit is None else min(limit - reserved, by_disk)
    return max(0, free)


def disk_usage_of(root: Path) -> int:
    """Bytes actually allocated under root (sparse-aware)."""
    total = 0
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            total += st.st_blocks * 512
    return total


def last_modified(root: Path) -> float:
    """Newest modification time of root or anything under it (0 if it's gone)."""
    try:
        newest = os.lstat(root).st_mtime
    except OSError:
        return 0.0
    for dirpath, dirs, names in os.walk(root):
        for name in dirs + names:
            try:
                newest = max(newest, os.lstat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
    return newest


@dataclass(frozen=True)
class Snapshot:
    limit: int | None
    disk_free: int
    used: int
    reserved: int
    capacity: int
    available: int


class Storage:
    def __init__(
        self,
        db: Database,
        root: Path,
        margin: int,
        disk_free: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
    ):
        self._db = db
        self._root = root
        self._margin = margin
        self._disk_free = disk_free
        self._reservations: dict[int, int] = {}

    async def get_limit(self) -> int | None:
        value = await self._db.get_setting(LIMIT_KEY)
        return int(value) if value else None

    async def set_limit(self, limit: int | None) -> None:
        if limit is None:
            await self._db.delete_setting(LIMIT_KEY)
        else:
            await self._db.set_setting(LIMIT_KEY, str(int(limit)))

    @property
    def reserved(self) -> int:
        return sum(self._reservations.values())

    def reserve(self, job_id: int, amount: int) -> None:
        self._reservations[job_id] = amount

    def held_by(self, job_id: int) -> int:
        return self._reservations.get(job_id, 0)

    def release(self, job_id: int) -> None:
        self._reservations.pop(job_id, None)

    async def snapshot(self) -> Snapshot:
        limit = await self.get_limit()
        used = await asyncio.to_thread(disk_usage_of, self._root)
        free = self._disk_free(self._root)
        reserved = self.reserved
        return Snapshot(
            limit=limit,
            disk_free=free,
            used=used,
            reserved=reserved,
            capacity=capacity(limit, free, used, self._margin),
            available=available(limit, free, used, reserved, self._margin),
        )
