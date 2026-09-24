# Replacement for qBittorrent's novaprinter used by transmit-to-telegram's search sandbox.
# Prints each result as one JSON object per line; the service validates everything.
# anySizeToBytes follows qBittorrent's implementation (nova3/novaprinter.py, BSD-style license,
# Copyright qBittorrent project), kept for plugins that import it.

import json
import math
import re
from typing import NotRequired, TypedDict

# Newer plugins annotate their results with this type (as in qBittorrent's novaprinter).
SearchResults = TypedDict("SearchResults", {
    "link": str, "name": str, "size": "float | int | str", "seeds": int, "leech": int,
    "engine_url": str, "desc_link": NotRequired[str], "pub_date": NotRequired[int],
})

_sizeUnitRegex = re.compile(r"^(?P<size>\d*\.?\d+) *(?P<unit>[a-z]+)?", re.IGNORECASE)


def anySizeToBytes(size_string):
    if isinstance(size_string, int):
        return size_string
    if isinstance(size_string, float):
        return round(size_string)
    match = _sizeUnitRegex.match(str(size_string).strip())
    if match is None:
        return -1
    size = float(match.group("size"))
    unit = match.group("unit")
    if unit is not None:
        size *= 2 ** {"T": 40, "G": 30, "M": 20, "K": 10}.get(unit[0].upper(), 0)
    return round(size)


def prettyPrinter(dictionary):
    out = {}
    for key in ("link", "name", "size", "seeds", "leech", "engine_url", "desc_link", "pub_date"):
        value = dictionary.get(key)
        if isinstance(value, float) and not math.isfinite(value):
            continue  # NaN/inf aren't valid JSON
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            out[key] = value
    if "size" in out:
        out["size"] = anySizeToBytes(out["size"])
    with open(1, "w", encoding="utf-8", closefd=False) as stdout:
        print(json.dumps(out, ensure_ascii=False, allow_nan=False), file=stdout, flush=True)
