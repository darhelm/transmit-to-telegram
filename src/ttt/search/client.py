"""Client for the search container's API. Everything it returns is re-validated here."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

MAX_QUERY = 200
MAX_NAME = 300
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class QueryError(Exception):
    pass


class SearchUnavailable(Exception):
    pass


def clean_query(text: str) -> str:
    cleaned = " ".join(_CONTROL.sub(" ", text).split())[:MAX_QUERY].strip()
    if not cleaned:
        raise QueryError("empty query")
    return cleaned


@dataclass(frozen=True)
class Hit:
    name: str
    size: int
    seeds: int
    leech: int
    link: str
    desc_link: str
    pub_date: int
    engine_url: str
    plugin: str
    info_hash: str | None


@dataclass(frozen=True)
class PluginInfo:
    id: str
    name: str
    site: str
    categories: tuple[str, ...]
    adult: bool
    status: str
    checked_at: float
    error: str
    update_available: bool


def _http_url(value) -> str:
    return value if isinstance(value, str) and value.startswith(("http://", "https://")) \
        and len(value) <= 1024 else ""


def _hit(raw) -> Hit | None:
    if not isinstance(raw, dict):
        return None
    name, link = raw.get("name"), raw.get("link")
    if not isinstance(name, str) or not name.strip() or not isinstance(link, str):
        return None
    if not (link.startswith("magnet:?") or _http_url(link)):
        return None
    try:
        size, seeds, leech = int(raw.get("size", -1)), int(raw.get("seeds", 0)), \
            int(raw.get("leech", 0))
        pub_date = int(raw.get("pub_date", -1))
    except (TypeError, ValueError):
        return None
    info_hash = raw.get("info_hash")
    return Hit(
        name=_CONTROL.sub("", name).strip()[:MAX_NAME], size=size, seeds=max(seeds, 0),
        leech=max(leech, 0), link=link, desc_link=_http_url(raw.get("desc_link")),
        pub_date=pub_date, engine_url=_http_url(raw.get("engine_url")),
        plugin=str(raw.get("plugin", ""))[:64],
        info_hash=info_hash if isinstance(info_hash, str) else None,
    )


class SearchClient:
    def __init__(self, base_url: str, timeout: float = 35.0, transport=None):
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport

    async def _call(self, method: str, path: str, body=None) -> tuple[int, object]:
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport, trust_env=False) as http:
                resp = await http.request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise SearchUnavailable(str(exc)) from exc
        if resp.status_code >= 500:
            raise SearchUnavailable(f"HTTP {resp.status_code}")
        try:
            return resp.status_code, resp.json()
        except ValueError as exc:
            raise SearchUnavailable("bad JSON") from exc

    async def search(self, category: str, query: str, disabled: set[str],
                     adult: bool) -> tuple[list[Hit], int, int]:
        status, data = await self._call("POST", "/search", {
            "category": category, "query": query, "disabled": sorted(disabled),
            "adult": adult})
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        try:
            hits = [h for raw in data.get("results", []) if (h := _hit(raw))]
            return hits, int(data.get("searched", 0)), int(data.get("failed", 0))
        except (TypeError, ValueError) as exc:
            raise SearchUnavailable("malformed response") from exc

    async def plugins(self) -> list[PluginInfo]:
        status, data = await self._call("GET", "/plugins")
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        out = []
        for raw in data.get("plugins", []):
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                continue
            out.append(PluginInfo(
                id=raw["id"], name=str(raw.get("name", raw["id"]))[:100],
                site=_http_url(raw.get("site")),
                categories=tuple(str(c) for c in raw.get("categories", [])),
                adult=bool(raw.get("adult")), status=str(raw.get("status", "unknown")),
                checked_at=float(raw.get("checked_at") or 0), error=str(raw.get("error", ""))[:300],
                update_available=bool(raw.get("update_available")),
            ))
        return out

    async def resolve(self, plugin: str, link: str) -> dict:
        status, data = await self._call("POST", "/resolve", {"plugin": plugin, "link": link})
        if status in (400, 404):
            raise LookupError(plugin)
        if status != 200 or not isinstance(data, dict):
            raise SearchUnavailable(f"HTTP {status}")
        return data

    async def healthcheck(self) -> None:
        await self._call("POST", "/healthcheck")
