"""Child-process entry point. Runs ONE plugin call inside the sandbox.

Usage (argv, never a shell):
  python -I -m ttt_search.runner search  <module> <category> <url-quoted query>
  python -I -m ttt_search.runner resolve <module> <link>

The working directory is a fresh temp dir holding a copy of the plugin, novaprinter.py
and helpers.py.
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import io
import json
import os
import sys

MAX_TORRENT = 5 * 1024 * 1024


def _load(module_name: str):
    sys.path.insert(0, os.getcwd())
    module = importlib.import_module(module_name)
    return getattr(module, module_name)()


def _search(module_name: str, category: str, query: str) -> None:
    # novaprinter writes results straight to fd 1; anything a plugin print()s goes to stderr
    sys.stdout = sys.stderr
    engine = _load(module_name)
    categories = getattr(engine, "supported_categories", None)
    if categories is None:
        if category == "all":
            engine.search(query)
    elif category in categories:
        engine.search(query, category)


def _emit(obj: dict) -> None:
    print(json.dumps(obj), flush=True)


def _resolve(module_name: str, link: str) -> None:
    engine = _load(module_name)
    if not hasattr(engine, "download_torrent"):
        _emit({"error": "plugin has no download_torrent"})
        return
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        engine.download_torrent(link)
    printed = [line for line in captured.getvalue().splitlines() if line.strip()]
    if not printed:
        _emit({"error": "plugin printed nothing"})
        return
    first = printed[-1].split(" ", 1)[0]
    if first.startswith("magnet:?"):
        _emit({"magnet": first})
        return
    path = os.path.realpath(first)
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_TORRENT:
        _emit({"error": "plugin did not produce a usable file"})
        return
    with open(path, "rb") as fh:
        _emit({"torrent_b64": base64.b64encode(fh.read()).decode()})


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[0] == "search":
        _search(argv[1], argv[2], argv[3])
        return 0
    if len(argv) == 3 and argv[0] == "resolve":
        _resolve(argv[1], argv[2])
        return 0
    print("bad arguments", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
