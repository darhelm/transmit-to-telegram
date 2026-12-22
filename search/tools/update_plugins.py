"""Vendor and update pinned qBittorrent search plugins.

  python search/tools/update_plugins.py --init   # first vendoring from the wiki (public sites)
  python search/tools/update_plugins.py --fetch  # download the plugins the repo doesn't bundle
  python search/tools/update_plugins.py          # re-check pinned plugins, show diffs, confirm

Nothing here runs plugin code. Standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent))
import scan  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
WIKI_RAW = ("https://raw.githubusercontent.com/wiki/qbittorrent/search-plugins/"
            "Unofficial-search-plugins.mediawiki")
HELPERS_URL = ("https://raw.githubusercontent.com/qbittorrent/qBittorrent/master/"
               "src/searchengine/nova3/helpers.py")
ADULT_HOSTS = {"sukebei.nyaa.si", "myporn.club", "xxxclub.to"}
PUBLIC = "Plugins for Public Sites"
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


@dataclass(frozen=True)
class WikiRow:
    name: str
    source_url: str
    updated: date | None
    section: str


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "transmit-to-telegram"})
    with urllib.request.urlopen(request, timeout=30) as resp:
        return resp.read(5 * 1024 * 1024)


def _date(cell: str) -> date | None:
    match = re.search(r"(\d{1,2})/([A-Za-z]{3})(?:<br>|\s)*(\d{4})", cell)
    if not match or match.group(2).title() not in MONTHS:
        return None
    try:
        return date(int(match.group(3)), MONTHS[match.group(2).title()], int(match.group(1)))
    except ValueError:
        return None


def parse_wiki(text: str) -> list[WikiRow]:
    rows, section, cells = [], "", []

    def flush():
        joined = "\n".join(cells)
        source = re.search(r"\[(https?://[^\s\]]+\.py)", joined)
        # the name cell may start with a [[favicon]] image; the site link comes last
        links = re.findall(r"\[https?://[^\s\]\[]+ ([^\]\[]+)\]", cells[0]) if cells else []
        if source:
            updated = next((d for c in cells if (d := _date(c))), None)
            rows.append(WikiRow(links[-1].strip() if links else "?", source.group(1),
                                updated, section))

    for line in text.splitlines():
        heading = re.match(r"==\s*(.+?)\s*==", line)
        if heading:
            section = heading.group(1)
        elif line.startswith("|-") or line.startswith("|}"):
            if cells:
                flush()
            cells = []
        elif line.startswith("|") and not line.startswith("|class"):
            cells.append(line[1:].strip())
    if cells:
        flush()
    return rows


def pick_per_site(rows: list[WikiRow], hosts: dict[str, str]) -> list[WikiRow]:
    best: dict[str, WikiRow] = {}
    for row in rows:
        host = hosts.get(row.source_url)
        if not host:
            continue
        current = best.get(host)
        if current is None or (row.updated or date.min) > (current.updated or date.min):
            best[host] = row
    return list(best.values())


_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def safe_line(text: str) -> str:
    """Show control characters (escape sequences, \\r, ...) instead of letting them
    rewrite the terminal and hide lines of a diff."""
    return _UNSAFE.sub(lambda m: f"\\x{ord(m.group()):02x}", text)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _entry(report: scan.ScanReport, source_url: str, body: bytes, name: str) -> dict:
    pid = report.classes[0]
    host = _host(report.site)
    return {
        "id": pid, "file": f"{pid}.py", "name": name, "site": report.site,
        "source": source_url, "sha256": hashlib.sha256(body).hexdigest(),
        "categories": report.categories, "adult": host in ADULT_HOSTS,
        "download_torrent": report.download_torrent, "test_query": "2024",
    }


def _matches(path: Path, sha256: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha256


def _fetch_one(entry: dict) -> str | None:
    """Download one plugin; returns what went wrong, or None. Only the reviewed version
    (its sha256 is in the manifest) is ever written."""
    try:
        body = fetch(entry.get("pinned") or entry["source"])
    except Exception as exc:  # noqa: BLE001
        return f"download failed ({exc})"
    if hashlib.sha256(body).hexdigest() != entry["sha256"]:
        return "the author changed it; review it with `make plugins-update`"
    path = PLUGINS / entry["file"]
    path.write_bytes(body)
    path.chmod(0o644)  # the search container reads it as another user
    return None


def fetch_unbundled() -> int:
    """Get the plugins that have no license, so the repo can't include them. A plugin that
    can't be downloaded is skipped: the search service runs without it."""
    manifest = json.loads((PLUGINS / "manifest.json").read_text())
    missing = [e for e in manifest["plugins"] if not e.get("bundled", True)
               and not _matches(PLUGINS / e["file"], e["sha256"])]
    if not missing:
        return 0
    print(f"Downloading {len(missing)} search plugins from their authors...")
    with ThreadPoolExecutor(8) as pool:
        problems = list(pool.map(_fetch_one, missing))
    for entry, problem in zip(missing, problems, strict=True):
        if problem:
            print(f"SKIP {entry['id']}: {problem}")
    print(f"Downloaded {problems.count(None)} of {len(missing)}.")
    return 0


def init() -> int:
    rows = [r for r in parse_wiki(fetch(WIKI_RAW).decode()) if r.section == PUBLIC]
    fetched, hosts = {}, {}
    for row in rows:
        try:
            body = fetch(row.source_url)
        except Exception as exc:  # noqa: BLE001
            print(f"SKIP {row.name}: download failed ({exc})")
            continue
        report = scan.scan_source(body)
        if report.hard:
            print(f"SKIP {row.name}: " + "; ".join(report.hard))
            continue
        fetched[row.source_url] = (row, body, report)
        hosts[row.source_url] = _host(report.site)
    chosen = pick_per_site([v[0] for v in fetched.values()], hosts)
    PLUGINS.mkdir(parents=True, exist_ok=True)
    manifest_path = PLUGINS / "manifest.json"
    known = json.loads(manifest_path.read_text())["plugins"] if manifest_path.is_file() else []
    bundled = {e["id"] for e in known if e.get("bundled", True)}
    entries, seen_ids = [], set()
    for row in chosen:
        _, body, report = fetched[row.source_url]
        entry = _entry(report, row.source_url, body, row.name)
        if entry["id"] in seen_ids:
            print(f"SKIP {row.name}: duplicate plugin id {entry['id']}")
            continue
        seen_ids.add(entry["id"])
        if entry["id"] not in bundled:
            entry["bundled"] = False
        (PLUGINS / entry["file"]).write_bytes(body)
        entries.append(entry)
        notes = f" (notes: {'; '.join(report.notes)})" if report.notes else ""
        print(f"ADD  {row.name} -> {entry['file']}{notes}")
    # helpers.py (ours) re-exports this unmodified upstream copy with compatibility names
    (PLUGINS / "helpers_upstream.py").write_bytes(fetch(HELPERS_URL))
    entries.sort(key=lambda e: e["id"])
    manifest_path.write_text(json.dumps({"plugins": entries}, indent=2) + "\n")
    print(f"\nVendored {len(entries)} plugins into {PLUGINS}")
    print("List every plugin with \"bundled\": false in .gitignore. To bundle one, check its "
          "license first and add it to THIRD_PARTY_NOTICES.md.")
    return 0


def update() -> int:
    manifest_path = PLUGINS / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    changed = False
    for entry in manifest["plugins"]:
        try:
            body = fetch(entry["source"])
        except Exception as exc:  # noqa: BLE001
            print(f"{entry['id']}: could not fetch ({exc})")
            continue
        digest = hashlib.sha256(body).hexdigest()
        if digest == entry["sha256"]:
            continue
        report = scan.scan_source(body)
        path = PLUGINS / entry["file"]
        old = path.read_text(errors="replace").split("\n") if path.is_file() else []
        new = body.decode("utf-8", errors="replace").split("\n")
        print("\n".join(safe_line(line) for line in difflib.unified_diff(
            old, new, entry["file"], entry["file"] + " (new)", lineterm="")))
        if report.hard:
            print(f"BLOCKED {entry['id']}: " + "; ".join(report.hard))
            continue
        if report.notes:
            print("notes: " + "; ".join(report.notes))
        if input(f"Accept the new version of {entry['id']}? [y/N] ").strip().lower() != "y":
            continue
        new_entry = _entry(report, entry["source"], body, entry["name"])
        if new_entry["id"] != entry["id"]:
            print(f"BLOCKED {entry['id']}: its class was renamed to {new_entry['id']}")
            continue
        (PLUGINS / entry["file"]).write_bytes(body)
        entry.update({k: new_entry[k] for k in ("sha256", "categories", "download_torrent")})
        entry.pop("pinned", None)  # it points at the old version
        changed = True
    if changed:
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        print("Updated manifest.json. Review, run the tests, and commit.")
    else:
        print("No accepted changes.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help="vendor plugins from the wiki")
    mode.add_argument("--fetch", action="store_true", help="download the unbundled plugins")
    args = parser.parse_args()
    sys.exit(init() if args.init else fetch_unbundled() if args.fetch else update())
