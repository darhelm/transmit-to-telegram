"""Pinned plugins: manifest.json entries whose file matches the recorded sha256."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


@dataclass(frozen=True)
class Plugin:
    id: str  # module name == class name
    file: str
    name: str
    site: str
    source: str
    sha256: str
    categories: tuple[str, ...]
    adult: bool
    download_torrent: bool
    test_query: str


def load_manifest(plugins_dir: Path) -> list[Plugin]:
    data = json.loads((Path(plugins_dir) / "manifest.json").read_text(encoding="utf-8"))
    plugins = []
    for raw in data.get("plugins", []):
        pid, file = raw.get("id", ""), raw.get("file", "")
        if not _ID.fullmatch(pid) or file != f"{pid}.py":
            log.warning("skipping plugin with a bad id/file: %r", file)
            continue
        path = Path(plugins_dir) / file
        if not path.is_file():
            log.warning("skipping %s: file missing", file)
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != raw.get("sha256"):
            log.error("skipping %s: sha256 mismatch (pinned %s, found %s)",
                      file, raw.get("sha256"), digest)
            continue
        plugins.append(Plugin(
            id=pid, file=file, name=str(raw.get("name", pid)), site=str(raw.get("site", "")),
            source=str(raw.get("source", "")), sha256=digest,
            categories=tuple(raw.get("categories", ["all"])), adult=bool(raw.get("adult")),
            download_torrent=bool(raw.get("download_torrent")),
            test_query=str(raw.get("test_query", "2024")),
        ))
    return plugins
