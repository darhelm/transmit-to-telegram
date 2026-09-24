"""HTTP API used by the bot (internal Docker network only)."""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from .service import CATEGORIES, QueryError, SearchService

log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
MAX_LINK = 4096


def _bad(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def _json(request: web.Request):
    raw = await request.read()  # client_max_size already enforces MAX_BODY (413)
    try:
        return json.loads(raw)
    except ValueError:
        return None


def make_app(service: SearchService) -> web.Application:
    app = web.Application(client_max_size=MAX_BODY)
    background: set[asyncio.Task] = set()

    async def health(_request):
        return web.json_response({"ok": True, "plugins": len(service.plugins)})

    async def plugins(_request):
        return web.json_response({"plugins": service.status()})

    async def search(request):
        body = await _json(request)
        if not isinstance(body, dict):
            return _bad("body must be a JSON object")
        category, query = body.get("category"), body.get("query")
        disabled, adult = body.get("disabled", []), body.get("adult")
        if category not in CATEGORIES:
            return _bad("unknown category")
        if not isinstance(query, str):
            return _bad("query must be a string")
        if not isinstance(disabled, list) or not all(isinstance(d, str) for d in disabled):
            return _bad("disabled must be a list of plugin ids")
        if not isinstance(adult, bool):
            return _bad("adult must be true or false")
        try:
            return web.json_response(await service.search(category, query, set(disabled), adult))
        except QueryError:
            return _bad("empty query")

    async def resolve(request):
        body = await _json(request)
        if not isinstance(body, dict):
            return _bad("body must be a JSON object")
        plugin, link = body.get("plugin"), body.get("link")
        if not isinstance(plugin, str) or not isinstance(link, str) or len(link) > MAX_LINK \
                or not link.startswith(("magnet:?", "http://", "https://")):
            return _bad("plugin and an http(s)/magnet link are required")
        try:
            return web.json_response(await service.resolve(plugin, link))
        except KeyError:
            return _bad("unknown plugin or it can't resolve links", 404)

    async def healthcheck(_request):
        task = asyncio.create_task(service.healthcheck())
        background.add(task)
        task.add_done_callback(background.discard)
        return web.json_response({"started": True}, status=202)

    app.router.add_get("/health", health)
    app.router.add_get("/plugins", plugins)
    app.router.add_post("/search", search)
    app.router.add_post("/resolve", resolve)
    app.router.add_post("/healthcheck", healthcheck)
    return app
