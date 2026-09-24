import hashlib

import pytest


def bencode(value) -> bytes:
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, list):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted((k.encode() if isinstance(k, str) else k, v) for k, v in value.items())
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise TypeError(value)


@pytest.fixture
def make_torrent():
    def _make(files=None, name="demo"):
        info = {"name": name, "piece length": 16384, "pieces": b"\x00" * 20}
        if files is None:
            info["length"] = 1000
        else:
            info["files"] = [{"length": size, "path": path.split("/")} for path, size in files]
        data = bencode({"announce": "http://tracker.example/announce", "info": info})
        return data, hashlib.sha1(bencode(info)).hexdigest()

    return _make
