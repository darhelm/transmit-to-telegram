"""Validation of user-supplied torrent input and torrent contents.

Nothing here touches the network or libtorrent, so it is cheap to run on every
message and easy to unit-test.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

MAX_MAGNET_LEN = 8192
_MAX_DEPTH = 64

MAGNET_RE = re.compile(r"magnet:\?[^\s<>\"']+", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


class InvalidTorrent(Exception):
    """The input is not a usable torrent. ``code`` maps to an i18n key."""

    def __init__(self, code: str = "err_not_torrent", detail: str = ""):
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class TorrentSource:
    kind: str  # "magnet" or "torrent"
    info_hash: str  # lowercase hex; v1 when available, otherwise v2
    magnet: str | None = None
    data: bytes | None = None


# --- bencode ---------------------------------------------------------------


class _Decoder:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.info_span: tuple[int, int] | None = None

    def decode(self, depth: int = 0):
        if depth > _MAX_DEPTH:
            raise InvalidTorrent(detail="nesting too deep")
        data = self.data
        if self.pos >= len(data):
            raise InvalidTorrent(detail="unexpected end of data")
        c = data[self.pos : self.pos + 1]
        if c == b"i":
            end = data.index(b"e", self.pos)
            raw = data[self.pos + 1 : end]
            if not re.fullmatch(rb"0|-?[1-9]\d*", raw):
                raise InvalidTorrent(detail="bad integer")
            self.pos = end + 1
            return int(raw)
        if c == b"l":
            self.pos += 1
            items = []
            while data[self.pos : self.pos + 1] != b"e":
                items.append(self.decode(depth + 1))
            self.pos += 1
            return items
        if c == b"d":
            self.pos += 1
            result = {}
            while data[self.pos : self.pos + 1] != b"e":
                key = self.decode(depth + 1)
                if not isinstance(key, bytes):
                    raise InvalidTorrent(detail="dict key is not a string")
                start = self.pos
                result[key] = self.decode(depth + 1)
                if depth == 0 and key == b"info":
                    self.info_span = (start, self.pos)
            self.pos += 1
            return result
        if c.isdigit():
            colon = data.index(b":", self.pos)
            length = int(data[self.pos : colon])
            start = colon + 1
            if start + length > len(data):
                raise InvalidTorrent(detail="string overruns data")
            self.pos = start + length
            return data[start : self.pos]
        raise InvalidTorrent(detail=f"unexpected byte {c!r}")


def bdecode(data: bytes):
    decoder = _Decoder(data)
    try:
        value = decoder.decode()
    except (ValueError, IndexError):
        raise InvalidTorrent(detail="malformed bencode") from None
    if decoder.pos != len(data):
        raise InvalidTorrent(detail="trailing data")
    return value, decoder.info_span


# --- torrent files ---------------------------------------------------------


def parse_torrent_bytes(data: bytes, max_bytes: int) -> TorrentSource:
    if len(data) > max_bytes:
        raise InvalidTorrent("err_torrent_too_big")
    if not data.startswith(b"d"):
        raise InvalidTorrent()
    root, span = bdecode(data)
    info = root.get(b"info") if isinstance(root, dict) else None
    if not isinstance(info, dict) or span is None or not isinstance(info.get(b"name"), bytes):
        raise InvalidTorrent()
    has_v1 = isinstance(info.get(b"pieces"), bytes)
    has_v2 = isinstance(info.get(b"file tree"), dict)
    if not (has_v1 or has_v2):
        raise InvalidTorrent()
    raw_info = data[span[0] : span[1]]
    digest = hashlib.sha1(raw_info) if has_v1 else hashlib.sha256(raw_info)
    return TorrentSource(kind="torrent", info_hash=digest.hexdigest(), data=data)


# --- magnet links ----------------------------------------------------------


def parse_magnet(uri: str) -> TorrentSource:
    if len(uri) > MAX_MAGNET_LEN or not uri.lower().startswith("magnet:?"):
        raise InvalidTorrent()
    params = parse_qs(urlsplit(uri).query)
    for xt in params.get("xt", []):
        lower = xt.lower()
        if lower.startswith("urn:btih:"):
            value = xt[9:]
            if re.fullmatch(r"[0-9a-fA-F]{40}", value):
                return TorrentSource(kind="magnet", info_hash=value.lower(), magnet=uri)
            if re.fullmatch(r"[A-Za-z2-7]{32}", value):
                digest = base64.b32decode(value.upper())
                return TorrentSource(kind="magnet", info_hash=digest.hex(), magnet=uri)
        elif lower.startswith("urn:btmh:"):
            # multihash: 0x12 (sha2-256) 0x20 (32 bytes) + digest
            value = lower[9:]
            if re.fullmatch(r"1220[0-9a-f]{64}", value):
                return TorrentSource(kind="magnet", info_hash=value[4:], magnet=uri)
    raise InvalidTorrent()


def extract_link(text: str) -> tuple[str, str] | None:
    """Return ("magnet", uri) or ("url", url) for the first link in ``text``."""
    if match := MAGNET_RE.search(text):
        return "magnet", match.group(0)
    if match := URL_RE.search(text):
        return "url", match.group(0).rstrip(").,]")
    return None


# --- torrent contents ------------------------------------------------------


@dataclass(frozen=True)
class TorrentFile:
    path: str  # relative path inside the torrent, "/"-separated
    size: int
    pad: bool = False
    symlink: bool = False


def check_contents(files: list[TorrentFile], blocked_extensions: frozenset[str]) -> None:
    """Raise InvalidTorrent if the file list is unsafe to download or send."""
    real = [f for f in files if not f.pad]
    if not real:
        raise InvalidTorrent()
    for f in real:
        if f.symlink:
            raise InvalidTorrent("err_dangerous", f.path)
        parts = f.path.replace("\\", "/").split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise InvalidTorrent("err_dangerous", f.path)
        # Windows ignores trailing dots/spaces, so "evil.exe. " is still an .exe
        name = parts[-1].lower().rstrip(". ")
        if any(name.endswith(ext) for ext in blocked_extensions):
            raise InvalidTorrent("err_dangerous", f.path)
