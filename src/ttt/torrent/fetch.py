"""Download a .torrent file from an http(s) URL without exposing the internal network.

Every hop (the first URL and each redirect) must resolve only to public IP
addresses, so users can't make the bot request localhost, the LAN, or cloud
metadata endpoints.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from .validate import InvalidTorrent, TorrentSource, parse_torrent_bytes

MAX_REDIRECTS = 3
TIMEOUT = 15.0


async def _assert_public(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidTorrent("err_bad_url")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, port, type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError):
        raise InvalidTorrent("err_bad_url") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            raise InvalidTorrent("err_bad_url")


async def fetch_torrent(url: str, max_bytes: int) -> TorrentSource:
    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=TIMEOUT,
        headers={"User-Agent": "transmit-to-telegram/1.0"},
        trust_env=False,
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await _assert_public(url)
            try:
                async with client.stream("GET", url) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise InvalidTorrent("err_bad_url")
                        url = urljoin(url, location)
                        continue
                    if resp.status_code != 200:
                        raise InvalidTorrent("err_url_fetch")
                    declared = resp.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise InvalidTorrent("err_torrent_too_big")
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise InvalidTorrent("err_torrent_too_big")
                    return parse_torrent_bytes(bytes(body), max_bytes)
            except httpx.HTTPError:
                raise InvalidTorrent("err_url_fetch") from None
        raise InvalidTorrent("err_url_fetch")
