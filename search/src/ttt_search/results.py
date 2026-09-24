"""Validation of plugin output (untrusted) and merging of results across plugins."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import asdict, dataclass

MAX_NAME = 300
MAX_LINK = 4096
MAX_URL = 1024
MAX_COUNT = 10_000_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SIZE = re.compile(r"^(?P<num>\d*\.?\d+) *(?P<unit>[a-z]+)?", re.IGNORECASE)
_BTIH = re.compile(r"xt=urn:btih:([0-9a-fA-F]{40}|[A-Za-z2-7]{32})")


@dataclass(frozen=True)
class Result:
    name: str
    size: int  # bytes, -1 when unknown
    seeds: int
    leech: int
    link: str  # magnet:? or http(s)://
    desc_link: str  # page on the origin site, or ""
    pub_date: int  # unix time, -1 when unknown
    engine_url: str
    plugin: str
    info_hash: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def btih(link: str) -> str | None:
    if not link.startswith("magnet:?"):
        return None
    match = _BTIH.search(link)
    if not match:
        return None
    value = match.group(1)
    if len(value) == 40:
        return value.lower()
    return base64.b32decode(value.upper()).hex()


def _size(value) -> int:
    if isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value if value >= 0 else -1
    if isinstance(value, float):
        return round(value) if value >= 0 else -1
    if isinstance(value, str):
        match = _SIZE.match(value.strip())
        if match:
            size = float(match.group("num"))
            unit = (match.group("unit") or "B")[0].upper()
            return round(size * 2 ** {"T": 40, "G": 30, "M": 20, "K": 10}.get(unit, 0))
    return -1


def _count(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return min(max(number, 0), MAX_COUNT)


def _url(value, limit: int) -> str:
    if isinstance(value, str) and value.startswith(("http://", "https://")) and len(value) <= limit:
        return _CONTROL.sub("", value)
    return ""


def parse_line(line: str, plugin: str) -> Result | None:
    """One JSON line printed by a plugin → Result, or None if unusable."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    link, name = data.get("link"), data.get("name")
    if not isinstance(link, str) or not isinstance(name, str) or len(link) > MAX_LINK:
        return None
    if not (link.startswith("magnet:?") or _url(link, MAX_LINK)):
        return None
    name = _CONTROL.sub("", name).strip()[:MAX_NAME]
    if not name:
        return None
    try:
        pub_date = int(data.get("pub_date", -1))
    except (TypeError, ValueError):
        pub_date = -1
    return Result(
        name=name,
        size=_size(data.get("size")),
        seeds=_count(data.get("seeds")),
        leech=_count(data.get("leech")),
        link=_CONTROL.sub("", link),
        desc_link=_url(data.get("desc_link"), MAX_URL),
        pub_date=pub_date if pub_date > 0 else -1,
        engine_url=_url(data.get("engine_url"), MAX_URL),
        plugin=plugin,
        info_hash=btih(link),
    )


def merge(groups: list[list[Result]], limit: int) -> list[Result]:
    """De-duplicate (same info hash, or same name + size), keep most seeded, sort, cap."""
    best: dict[tuple, Result] = {}
    for group in groups:
        for result in group:
            key = (("hash", result.info_hash) if result.info_hash
                   else ("name", result.name.casefold(), result.size))
            current = best.get(key)
            if current is None or result.seeds > current.seeds:
                best[key] = result
    ordered = sorted(best.values(), key=lambda r: (-r.seeds, r.name.casefold()))
    return ordered[:limit]
