"""Thin asyncio-friendly wrapper around an in-process libtorrent session."""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import libtorrent as lt

from .validate import InvalidTorrent, TorrentFile, TorrentSource

log = logging.getLogger(__name__)

POLL = 0.5


class MetadataTimeout(Exception):
    pass


@dataclass
class TorrentMeta:
    info_hash: str
    name: str
    files: list[TorrentFile]
    seeds: int
    peers: int
    _atp: object = field(repr=False, default=None)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)


@dataclass(frozen=True)
class DownloadStatus:
    done: int
    total: int
    rate: float
    seeds: int
    peers: int
    finished: bool
    error: str | None


def _hash_of(ti) -> str:
    hashes = ti.info_hashes()
    return str(hashes.v1) if hashes.has_v1() else str(hashes.v2)


def _flag(flags, bit) -> bool:
    try:
        return bool(int(flags) & int(bit))
    except TypeError:
        return bool(flags & bit)


def _files_of(ti) -> list[TorrentFile]:
    fs = ti.files()
    pad_bit = lt.file_storage.flag_pad_file
    link_bit = lt.file_storage.flag_symlink
    return [
        TorrentFile(
            path=fs.file_path(i).replace("\\", "/"),
            size=fs.file_size(i),
            pad=_flag(fs.file_flags(i), pad_bit),
            symlink=_flag(fs.file_flags(i), link_bit),
        )
        for i in range(fs.num_files())
    ]


def _swarm(st) -> tuple[int, int]:
    seeds = max(st.num_complete, st.list_seeds, st.num_seeds)
    peers = max(st.num_incomplete, st.list_peers - st.list_seeds, st.num_peers - st.num_seeds)
    return max(seeds, 0), max(peers, 0)


class Engine:
    def __init__(self, port: int):
        self._ses = lt.session({
            "listen_interfaces": f"0.0.0.0:{port}",
            "enable_dht": True,
            # Don't touch the host's router or LAN.
            "enable_upnp": False,
            "enable_natpmp": False,
            "enable_lsd": False,
            "alert_mask": 0,
            # We manage concurrency ourselves.
            "active_downloads": 1000,
            "active_seeds": 1000,
            "active_limit": 2000,
        })

    async def _add(self, atp):
        atp.flags &= ~lt.torrent_flags.auto_managed
        atp.flags &= ~lt.torrent_flags.paused
        # remove_torrent() is asynchronous, so the same torrent (from a probe or an
        # earlier attempt) may still be leaving the session. Retry briefly.
        for attempt in range(20):
            try:
                return self._ses.add_torrent(atp)
            except RuntimeError:
                if attempt == 19:
                    raise
                await asyncio.sleep(0.5)

    async def probe(self, source: TorrentSource, scratch: Path, timeout: float,
                    peer_wait: float = 8.0) -> TorrentMeta:
        """Fetch metadata and swarm size without downloading any content."""
        if source.kind == "torrent":
            try:
                ti = lt.torrent_info(lt.bdecode(source.data))
            except (RuntimeError, TypeError, ValueError):
                raise InvalidTorrent() from None
            atp = lt.add_torrent_params()
            atp.ti = ti
        else:
            try:
                atp = lt.parse_magnet_uri(source.magnet)
            except (RuntimeError, TypeError, ValueError):
                raise InvalidTorrent() from None
        trackers = list(atp.trackers)

        scratch.mkdir(parents=True, exist_ok=True)
        atp.save_path = str(scratch)
        atp.flags |= lt.torrent_flags.upload_mode  # never writes payload
        handle = await self._add(atp)
        try:
            deadline = time.monotonic() + timeout
            while not handle.status().has_metadata:
                if time.monotonic() > deadline:
                    raise MetadataTimeout()
                await asyncio.sleep(POLL)
            ti = lt.torrent_info(handle.torrent_file())

            seeds = peers = 0
            end = time.monotonic() + peer_wait
            while time.monotonic() < end:
                seeds, peers = _swarm(handle.status())
                await asyncio.sleep(1.0)
        finally:
            self._ses.remove_torrent(handle)
            shutil.rmtree(scratch, ignore_errors=True)

        real = lt.add_torrent_params()
        real.ti = ti
        real.trackers = trackers
        return TorrentMeta(
            info_hash=_hash_of(ti),
            name=ti.name(),
            files=_files_of(ti),
            seeds=seeds,
            peers=peers,
            _atp=real,
        )

    async def start(self, meta: TorrentMeta, save_path: Path):
        """Add the torrent for real. Existing data in save_path is checked and resumed."""
        save_path.mkdir(parents=True, exist_ok=True)
        atp = lt.add_torrent_params()
        atp.ti = meta._atp.ti
        atp.trackers = meta._atp.trackers
        atp.save_path = str(save_path)
        return await self._add(atp)

    def status(self, handle) -> DownloadStatus:
        st = handle.status()
        seeds, peers = _swarm(st)
        error = st.errc.message() if st.errc.value() != 0 else None
        finished = st.is_finished or st.is_seeding
        return DownloadStatus(
            done=st.total_wanted_done,
            total=st.total_wanted,
            rate=float(st.download_payload_rate),
            seeds=seeds,
            peers=peers,
            finished=bool(finished),
            error=error,
        )

    def remove(self, handle) -> None:
        """Stop the torrent (and any seeding). Files on disk are left alone."""
        try:
            if handle.is_valid():
                self._ses.remove_torrent(handle)
        except RuntimeError:
            log.warning("remove_torrent failed", exc_info=True)
