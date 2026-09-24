"""Turn downloaded files into what gets uploaded: the file itself, one zip, or zip parts.

Zips are written without compression (media is already compressed, and this keeps
CPU use near zero). In split mode a single zip stream is cut into fixed-size
``name_partN.zip`` pieces. Each piece is handed to ``on_part`` (which uploads it)
and deleted before the next one is written, so disk usage stays at
download + one part.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .storage import MODE_RAW, MODE_SPLIT, MODE_ZIP

COPY_CHUNK = 1024 * 1024
MAX_BASE_LEN = 80


@dataclass(frozen=True)
class SourceFile:
    path: Path  # on disk
    arcname: str  # path inside the zip


class PackagingError(Exception):
    pass


# on_part(path, part_number, is_last) -> None; must finish uploading before returning.
PartCallback = Callable[[Path, int, bool], None]


def part_name(base: str, index: int, digits: int) -> str:
    # Zero-padded so "name_part*.zip" sorts correctly when joining (part02 < part10).
    return f"{base}_part{index:0{digits}d}.zip"


def part_digits(estimated_parts: int) -> int:
    return max(2, len(str(estimated_parts)))


def safe_base_name(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', "_", name).strip(" ._")
    return (name[:MAX_BASE_LEN].rstrip(" ._")) or "download"


class _PartWriter(io.RawIOBase):
    """Unseekable sink that rolls over to a new file every ``part_size`` bytes."""

    def __init__(self, out_dir: Path, base: str, part_size: int, on_part: PartCallback,
                 single_name: str | None, digits: int):
        super().__init__()
        self._digits = digits
        self._out_dir = out_dir
        self._base = base
        self._part_size = part_size
        self._on_part = on_part
        self._single_name = single_name  # zip mode: exactly one output file
        self._index = 0
        self._fh = None
        self._in_part = 0
        self._total = 0

    def _path(self, index: int) -> Path:
        if self._single_name:
            return self._out_dir / self._single_name
        return self._out_dir / part_name(self._base, index, self._digits)

    def _open_next(self) -> None:
        self._index += 1
        self._fh = open(self._path(self._index), "wb")  # noqa: SIM115
        self._in_part = 0

    def _finish_current(self, is_last: bool) -> None:
        assert self._fh is not None
        self._fh.close()
        self._fh = None
        path = self._path(self._index)
        self._on_part(path, self._index, is_last)
        path.unlink(missing_ok=True)

    def writable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._total

    def write(self, data) -> int:
        view = memoryview(data)
        written = 0
        while written < len(view):
            if self._fh is None:
                self._open_next()
            elif self._in_part == self._part_size:
                if self._single_name:
                    raise PackagingError("zip grew larger than one part")
                self._finish_current(is_last=False)
                self._open_next()
            take = min(len(view) - written, self._part_size - self._in_part)
            self._fh.write(view[written : written + take])
            self._in_part += take
            written += take
        self._total += written
        return written

    def finish(self) -> None:
        if self._fh is not None:
            self._finish_current(is_last=True)

    def abort(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            self._path(self._index).unlink(missing_ok=True)


def _write_zip(sink: _PartWriter, files: list[SourceFile],
               should_stop: Callable[[], bool]) -> None:
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        for src in files:
            zinfo = zipfile.ZipInfo.from_file(src.path, arcname=src.arcname)
            zinfo.compress_type = zipfile.ZIP_STORED
            with open(src.path, "rb") as fin, zf.open(zinfo, "w") as fout:
                while chunk := fin.read(COPY_CHUNK):
                    if should_stop():
                        raise PackagingError("cancelled")
                    fout.write(chunk)


def package(
    mode: str,
    files: list[SourceFile],
    out_dir: Path,
    name: str,
    part_size: int,
    on_part: PartCallback,
    should_stop: Callable[[], bool] = lambda: False,
    digits: int = 2,
) -> None:
    """Blocking. Call from a worker thread."""
    if mode == MODE_RAW:
        (src,) = files
        on_part(src.path, 1, True)
        return
    if mode not in (MODE_ZIP, MODE_SPLIT):
        raise ValueError(f"unknown mode {mode}")

    out_dir.mkdir(parents=True, exist_ok=True)
    base = safe_base_name(name)
    single = f"{base}.zip" if mode == MODE_ZIP else None
    sink = _PartWriter(out_dir, base, part_size, on_part, single, digits)
    try:
        _write_zip(sink, files, should_stop)
        sink.finish()
    except BaseException:
        sink.abort()
        raise


def remove_tree(path: Path, root: Path) -> None:
    """Delete path, refusing to touch anything outside root."""
    resolved = path.resolve()
    if resolved == root.resolve() or not resolved.is_relative_to(root.resolve()):
        raise PackagingError(f"refusing to delete {path}")
    if resolved.is_dir() and not resolved.is_symlink():
        shutil.rmtree(resolved, ignore_errors=True)
    elif os.path.lexists(resolved):
        resolved.unlink(missing_ok=True)
