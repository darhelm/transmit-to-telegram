"""Faster uploads: keep several file parts in flight on the bot's connection.

Telethon's own upload_file() sends one 512 KiB part and waits for Telegram to
confirm it before sending the next, which caps uploads at roughly one part per
round trip + server processing time (~7 MB/s here). Telegram accepts the parts
of a file in any order, so sending up to IN_FLIGHT at once over the same
connection nearly doubles throughput without extra connections or private APIs.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
from collections.abc import Awaitable, Callable
from pathlib import Path

from telethon import TelegramClient, errors, types
from telethon.tl.functions.upload import SaveBigFilePartRequest, SaveFilePartRequest

log = logging.getLogger(__name__)

PART_SIZE = 512 * 1024  # Telegram's maximum part size
BIG_FILE = 10 * 1024 * 1024  # larger files must use the "big file" methods
IN_FLIGHT = 8
PART_ATTEMPTS = 3
MAX_PARTS = 4000  # Telegram's limit: 4000 x 512 KiB = 2000 MiB

Progress = Callable[[int, int], Awaitable[None]]


class UploadError(Exception):
    pass


async def upload_file(client: TelegramClient, path: Path, progress: Progress | None = None,
                      in_flight: int = IN_FLIGHT):
    """Upload path's content and return an InputFile/InputFileBig for send_file()."""
    size = path.stat().st_size
    parts = max(1, -(-size // PART_SIZE))
    if parts > MAX_PARTS:
        raise UploadError(f"{path.name} is too large for Telegram ({size} bytes)")
    is_big = size > BIG_FILE
    file_id = random.getrandbits(63)
    next_part = iter(range(parts))
    sent = 0
    lock = asyncio.Lock()

    fd = os.open(path, os.O_RDONLY)
    try:
        async def save(index: int) -> None:
            data = await asyncio.to_thread(os.pread, fd, PART_SIZE, index * PART_SIZE)
            if is_big:
                request = SaveBigFilePartRequest(file_id, index, parts, data)
            else:
                request = SaveFilePartRequest(file_id, index, data)
            failures = 0
            while True:
                try:
                    if not await client(request):
                        raise UploadError(f"Telegram rejected part {index} of {path.name}")
                    return
                except errors.FloodWaitError as exc:
                    # Rate limited: wait as asked; doesn't count as a failed attempt.
                    await asyncio.sleep(exc.seconds + 1)
                except (errors.RPCError, OSError, ConnectionError, TimeoutError) as exc:
                    failures += 1
                    if failures >= PART_ATTEMPTS:
                        raise UploadError(f"part {index} of {path.name}: {exc!r}") from exc
                    log.warning("part %s of %s failed (%r), retrying", index, path.name, exc)
                    await asyncio.sleep(failures)

        async def worker() -> None:
            nonlocal sent
            for index in next_part:
                await save(index)
                async with lock:
                    sent += min(PART_SIZE, size - index * PART_SIZE)
                    if progress is not None:
                        await progress(sent, size)

        workers = [asyncio.create_task(worker()) for _ in range(min(in_flight, parts))]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
    finally:
        os.close(fd)

    if is_big:
        return types.InputFileBig(file_id, parts, path.name)
    return types.InputFile(file_id, parts, path.name, md5_checksum="")
