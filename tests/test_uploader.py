import asyncio
import os

import pytest
from telethon import errors, types

from ttt import uploader
from ttt.uploader import PART_SIZE, UploadError, upload_file

_real_sleep = asyncio.sleep  # the fixture below speeds up the uploader's retry waits only


class FakeTelegram:
    def __init__(self, delay=0.0):
        self.parts = {}
        self.delay = delay
        self.in_flight = 0
        self.max_in_flight = 0
        self.failures = {}  # part index -> exceptions to raise first

    async def __call__(self, request):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await _real_sleep(self.delay)
            pending = self.failures.get(request.file_part)
            if pending:
                raise pending.pop(0)
            self.parts[request.file_part] = (type(request).__name__, request.bytes)
            return True
        finally:
            self.in_flight -= 1

    def joined(self):
        return b"".join(self.parts[i][1] for i in sorted(self.parts))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(uploader.asyncio, "sleep", lambda s: _real_sleep(0))


async def test_big_file_is_sent_in_parallel_parts(tmp_path):
    data = os.urandom(12 * 1024 * 1024 + 123)  # > 10 MB: "big file" methods
    path = tmp_path / "movie.mkv"
    path.write_bytes(data)
    tg = FakeTelegram(delay=0.01)
    seen = []

    async def progress(sent, total):
        seen.append((sent, total))

    result = await upload_file(tg, path, progress)
    assert isinstance(result, types.InputFileBig)
    assert result.parts == 25 and result.name == "movie.mkv"
    assert tg.joined() == data
    assert {kind for kind, _ in tg.parts.values()} == {"SaveBigFilePartRequest"}
    assert tg.max_in_flight == uploader.IN_FLIGHT  # parts really overlap
    assert seen[-1] == (len(data), len(data))
    assert [s for s, _ in seen] == sorted(s for s, _ in seen)


async def test_small_file_uses_small_methods(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"hello")
    tg = FakeTelegram()
    result = await upload_file(tg, path)
    assert isinstance(result, types.InputFile) and result.parts == 1
    assert tg.parts[0] == ("SaveFilePartRequest", b"hello")


async def test_flood_wait_and_errors_are_retried(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(os.urandom(3 * PART_SIZE))
    tg = FakeTelegram()
    tg.failures = {
        0: [errors.FloodWaitError(request=None, capture=1)] * 5,  # waits don't count
        1: [ConnectionError("reset"), ConnectionError("reset")],  # 2 failures, then OK
    }
    await upload_file(tg, path)
    assert tg.joined() == path.read_bytes()


async def test_gives_up_after_repeated_failures(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(os.urandom(2 * PART_SIZE))
    tg = FakeTelegram()
    tg.failures = {1: [ConnectionError("reset")] * uploader.PART_ATTEMPTS}
    with pytest.raises(UploadError):
        await upload_file(tg, path)


async def test_refuses_files_over_telegram_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(uploader, "MAX_PARTS", 2)
    path = tmp_path / "f.bin"
    path.write_bytes(os.urandom(3 * PART_SIZE))
    with pytest.raises(UploadError):
        await upload_file(FakeTelegram(), path)
