"""Entry point: python -m ttt"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

from telethon import TelegramClient

from .bot import Bot
from .cleanup import Cleaner
from .config import ConfigError, load_config
from .db import AUTHORIZED, Database
from .history import History
from .history_menu import HistoryMenu
from .jobs import JobManager
from .storage import Storage
from .torrent.engine import Engine

log = logging.getLogger("ttt")


async def main() -> None:
    cfg = load_config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.downloads_dir.mkdir(parents=True, exist_ok=True)

    db = Database(cfg.db_path)
    await db.open()
    await db.set_status(cfg.admin_id, AUTHORIZED)

    client = TelegramClient(str(cfg.session_path), cfg.api_id, cfg.api_hash)
    await client.start(bot_token=cfg.bot_token)
    me = await client.get_me()
    log.info("logged in as @%s", me.username)

    engine = Engine(cfg.torrent_port)
    storage = Storage(db, cfg.downloads_dir, cfg.safety_margin)
    cleaner = Cleaner(db, client, cfg.downloads_dir)
    history = History(db, cfg.history_downloads, cfg.history_days)
    jobs = JobManager(cfg, db, client, engine, storage, cleaner, history=history)
    history_menu = HistoryMenu(db, client, jobs, cfg.max_torrent_file_bytes)
    Bot(cfg, db, client, jobs, storage, history_menu).register()

    await jobs.recover()
    background = [
        asyncio.create_task(cleaner.run(), name="cleanup"),
        asyncio.create_task(jobs.run_queue_ticker(), name="queue"),
        asyncio.create_task(jobs.run_orphan_sweeper(), name="sweeper"),
        asyncio.create_task(history.run_purger(), name="history-purge"),
    ]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    disconnected = asyncio.ensure_future(client.run_until_disconnected())
    await asyncio.wait([disconnected, asyncio.ensure_future(stop.wait())],
                       return_when=asyncio.FIRST_COMPLETED)
    log.info("shutting down")
    for task in background:
        task.cancel()
    for task in asyncio.all_tasks() - {asyncio.current_task(), disconnected}:
        if task.get_name().startswith("job-"):
            task.cancel()
    await client.disconnect()
    with contextlib.suppress(Exception):
        await db.close()


def run() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("telethon").setLevel(logging.WARNING)
    try:
        asyncio.run(main())
    except ConfigError as exc:
        log.error("configuration error: %s", exc)
        sys.exit(2)


if __name__ == "__main__":
    run()
