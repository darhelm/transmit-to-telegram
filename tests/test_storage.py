from ttt.storage import (
    MODE_RAW,
    MODE_SPLIT,
    MODE_ZIP,
    Storage,
    available,
    capacity,
    decide_mode,
    required_bytes,
)
from ttt.torrent.validate import TorrentFile

PART = 1000


def test_modes():
    assert decide_mode([TorrentFile("a.mkv", 900)], PART) == MODE_RAW
    assert decide_mode([TorrentFile("a.mkv", 1200)], PART) == MODE_SPLIT
    small = [TorrentFile("d/a", 10), TorrentFile("d/b", 10)]
    assert decide_mode(small, 10**7) == MODE_ZIP
    assert decide_mode(small, PART) == MODE_SPLIT  # zip overhead doesn't fit in 1000 bytes


def test_pad_files_do_not_count_as_files():
    files = [TorrentFile("a.mkv", 900), TorrentFile(".pad/1", 50, pad=True)]
    assert decide_mode(files, PART) == MODE_RAW


def test_required_bytes():
    assert required_bytes([TorrentFile("a.mkv", 900)], PART) == 900
    assert required_bytes([TorrentFile("a.mkv", 5000)], PART) == 5000 + PART
    files = [TorrentFile("d/a", 100), TorrentFile("d/b", 100)]
    assert required_bytes(files, 10**7) > 400  # download + zip copy + headers


def test_capacity_and_available():
    # 100 free on disk, 20 of ours on disk, margin 10
    assert capacity(None, 100, 20, 10) == 110
    assert capacity(50, 100, 20, 10) == 50
    # 30 reserved, 20 of it already written: 10 more will still be written
    assert available(None, 100, 20, 30, 10) == 80
    assert available(60, 100, 20, 30, 10) == 30
    assert available(20, 100, 20, 30, 10) == 0  # never negative


async def test_storage_snapshot(tmp_path):
    class FakeDb:
        def __init__(self):
            self.values = {}

        async def get_setting(self, key):
            return self.values.get(key)

        async def set_setting(self, key, value):
            self.values[key] = value

        async def delete_setting(self, key):
            self.values.pop(key, None)

    (tmp_path / "f").write_bytes(b"x" * 10_000)
    storage = Storage(FakeDb(), tmp_path, margin=0, disk_free=lambda p: 1_000_000)
    storage.reserve(1, 50_000)
    snap = await storage.snapshot()
    assert snap.limit is None and snap.reserved == 50_000 and snap.used >= 10_000
    await storage.set_limit(20_000)
    snap = await storage.snapshot()
    assert snap.capacity == 20_000 and snap.available == 0
    storage.release(1)
    await storage.set_limit(None)
    assert (await storage.snapshot()).reserved == 0
