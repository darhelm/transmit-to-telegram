"""Entry point: python -m ttt_search"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import aiohttp
from aiohttp import web

from .api import make_app
from .manifest import load_manifest
from .service import SearchService

log = logging.getLogger("ttt_search")


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


MAX_PLUGIN_BYTES = 5 * 1024 * 1024


async def _fetch(url: str) -> bytes | None:
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.get(url) as resp:
        if resp.status != 200:
            return None
        body = bytearray()
        async for chunk in resp.content.iter_chunked(65536):
            body += chunk
            if len(body) > MAX_PLUGIN_BYTES:
                return None
        return bytes(body)


async def _periodic(service: SearchService, hours: float) -> None:
    await asyncio.sleep(30)  # let the container settle first
    while True:
        await service.healthcheck()
        await service.check_updates()
        await asyncio.sleep(hours * 3600)


async def main() -> None:
    plugins_dir = Path(os.environ.get("SEARCH_PLUGINS_DIR", "/app/plugins"))
    plugins = load_manifest(plugins_dir)
    log.info("loaded %s pinned plugins", len(plugins))
    service = SearchService(
        plugins, plugins_dir,
        timeout=_num("SEARCH_PLUGIN_TIMEOUT_SEC", 15),
        deadline=_num("SEARCH_DEADLINE_SEC", 20),
        concurrency=int(_num("SEARCH_CONCURRENCY", 10)),
        max_results=int(_num("SEARCH_MAX_RESULTS", 100)),
        grace=_num("SEARCH_RESULT_GRACE_SEC", 5),
        fetch=_fetch,
    )
    periodic = asyncio.create_task(_periodic(service, _num("SEARCH_HEALTHCHECK_HOURS", 24)))
    runner = web.AppRunner(make_app(service), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(_num("SEARCH_PORT", 8080))).start()
    try:
        await asyncio.Event().wait()
    finally:
        periodic.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(main())
