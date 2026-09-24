"""Job lifecycle with a fake Telegram client and a fake torrent engine."""

import asyncio
import sys
import types
import zipfile
from dataclasses import replace
from itertools import count
from pathlib import Path

import pytest

# jobs.py imports the real engine module; the fake engine below replaces its behavior,
# so a placeholder is enough where libtorrent isn't installed.
try:
    import libtorrent  # noqa: F401
except ImportError:
    sys.modules["libtorrent"] = types.ModuleType("libtorrent")

from ttt import jobs as jobs_mod  # noqa: E402
from ttt.cleanup import Cleaner  # noqa: E402
from ttt.config import load_config  # noqa: E402
from ttt.db import Database  # noqa: E402
from ttt.jobs import JobManager, JobState  # noqa: E402
from ttt.storage import Storage, disk_usage_of  # noqa: E402
from ttt.torrent.engine import DownloadStatus, TorrentMeta  # noqa: E402
from ttt.torrent.validate import TorrentFile, parse_magnet  # noqa: E402

HASH_A = "a" * 40
HASH_B = "b" * 40
KB = 1024


class Msg:
    def __init__(self, msg_id, media=None):
        self.id = msg_id
        self.media = media


class FakeClient:
    def __init__(self):
        self._ids = count(1000)
        self.texts: dict[int, str] = {}
        self.files: list[tuple[int, str]] = []
        self.deleted: list[int] = []
        self.fail_uploads = 0

    async def send_message(self, chat_id, text, **kwargs):
        msg = Msg(next(self._ids))
        self.texts[msg.id] = text
        return msg

    async def edit_message(self, chat_id, msg_id, text, **kwargs):
        self.texts[msg_id] = text

    async def delete_messages(self, chat_id, ids):
        self.deleted.extend(ids)

    async def send_file(self, chat_id, file, force_document=True, progress_callback=None):
        if self.fail_uploads:
            self.fail_uploads -= 1
            raise ConnectionError("network down")
        name = file if isinstance(file, str) else f"ref:{file.name}"
        if isinstance(file, str):
            data = Path(file).read_bytes()
            self.files.append((chat_id, name, data))
            if progress_callback:
                await progress_callback(len(data), len(data))
        else:
            self.files.append((chat_id, name, b""))
        return Msg(next(self._ids), media=types.SimpleNamespace(
            document=types.SimpleNamespace(name=name.rsplit("/", 1)[-1])))


class FakeEngine:
    def __init__(self, files):
        self.files = files
        self.failures_left = 0
        self.starts = 0
        self.hold = False  # keep reporting "in progress" until cleared
        self.found_existing: list[bool] = []  # per start: was data already on disk?

    async def probe(self, source, scratch, timeout):
        return TorrentMeta(info_hash=source.info_hash, name="Show", files=self.files,
                           seeds=5, peers=2)

    async def start(self, meta, save_path):
        self.starts += 1
        self.found_existing.append(all((save_path / f.path).exists() for f in meta.files))
        for f in meta.files:
            path = save_path / f.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes([65 + len(f.path) % 26]) * f.size)
        return object()

    def status(self, handle):
        total = sum(f.size for f in self.files)
        if self.failures_left:
            self.failures_left -= 1
            return DownloadStatus(0, total, 0.0, 0, 0, False, "connection reset")
        if self.hold:
            return DownloadStatus(total // 2, total, 500.0, 5, 2, False, None)
        return DownloadStatus(total, total, 1000.0, 5, 2, True, None)

    def remove(self, handle):
        pass


@pytest.fixture
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs_mod, "RETRY_BACKOFF", 0.0)
    cfg = replace(
        load_config({"BOT_TOKEN": "t", "ADMIN_ID": "1", "API_ID": "2", "API_HASH": "h",
                     "DATA_DIR": str(tmp_path)}),
        part_size=64 * KB, safety_margin=0,
    )
    cfg.downloads_dir.mkdir(parents=True)
    db = Database(cfg.db_path)
    await db.open()
    client = FakeClient()
    engine = FakeEngine([TorrentFile("Show/ep1.mkv", 10 * KB)])
    disk = {"free": 10**9}
    storage = Storage(db, cfg.downloads_dir, 0, disk_free=lambda p: disk["free"])
    cleaner = Cleaner(db, client, cfg.downloads_dir)
    manager = JobManager(cfg, db, client, engine, storage, cleaner)
    ns = types.SimpleNamespace(cfg=cfg, db=db, client=client, engine=engine, storage=storage,
                               cleaner=cleaner, jobs=manager, disk=disk)
    yield ns
    for job in list(manager.jobs.values()):
        if job.task and not job.task.done():
            job.task.cancel()
    await db.close()


async def submit(env, user_id, info_hash=HASH_A):
    source = parse_magnet(f"magnet:?xt=urn:btih:{info_hash}")

    async def get_source():
        return source

    await env.jobs.submit(user_id, user_id, "en", 1, get_source)
    return env.jobs.by_user.get(user_id)


async def until(predicate, timeout=5.0):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout)


async def run_to_end(env, job, confirm=True):
    await until(lambda: job.state == JobState.AWAITING)
    if confirm:
        assert env.jobs.confirm(job.id, job.user_id)
    else:
        assert env.jobs.cancel(job.id, job.user_id)
    await asyncio.wait_for(job.task, 5)


async def expire_cleanup(env, job):
    """Pretend the job's cleanup delays (messages and files) have passed."""
    await env.cleaner.schedule(job.grp, -1)
    await env.cleaner.schedule(job.files_grp, -1)
    await env.cleaner.tick()


async def test_single_file_is_sent_as_is_then_cleaned_up(env):
    job = await submit(env, 10)
    await run_to_end(env, job)
    assert job.state == JobState.DONE
    assert [name.rsplit("/", 1)[-1] for _, name, _ in env.client.files] == ["ep1.mkv"]
    assert "Done!" in env.client.texts[job.status_msg]
    assert env.storage.held_by(job.id) > 0 and HASH_A in env.jobs.sent
    assert not env.jobs.user_busy(10)

    await expire_cleanup(env, job)
    assert env.storage.held_by(job.id) == 0
    assert HASH_A not in env.jobs.sent
    assert list(env.cfg.downloads_dir.iterdir()) == []
    assert job.status_msg in env.client.deleted


async def test_declined_job_sends_nothing(env):
    job = await submit(env, 10)
    await run_to_end(env, job, confirm=False)
    assert job.state == JobState.CANCELLED
    assert env.client.files == [] and env.engine.starts == 0


async def test_one_job_per_user(env):
    job = await submit(env, 10)
    assert await submit(env, 10, HASH_B) is job  # second one refused
    assert "already have a download" in list(env.client.texts.values())[-1]
    await run_to_end(env, job, confirm=False)


async def test_broken_download_is_retried(env):
    env.engine.failures_left = 2
    job = await submit(env, 10)
    await run_to_end(env, job)
    assert job.state == JobState.DONE and env.engine.starts == 3


async def test_download_gives_up_after_three_retries_and_queue_moves_on(env):
    env.engine.failures_left = 100
    job = await submit(env, 10)
    await run_to_end(env, job)
    assert job.state == JobState.FAILED and env.engine.starts == 4
    assert "failed after 3 retries" in env.client.texts[job.status_msg]
    assert env.client.files == []


async def test_upload_is_retried(env):
    env.client.fail_uploads = 2
    job = await submit(env, 10)
    await run_to_end(env, job)
    assert job.state == JobState.DONE and len(env.client.files) == 1


async def test_large_download_is_split_and_joins_back(env, tmp_path):
    env.engine.files = [TorrentFile("Show/ep1.mkv", 100 * KB), TorrentFile("Show/ep2.mkv", 60 * KB)]
    job = await submit(env, 10)
    await run_to_end(env, job)
    names = [name.rsplit("/", 1)[-1] for _, name, _ in env.client.files]
    assert names == ["Show_part01.zip", "Show_part02.zip", "Show_part03.zip"]
    assert any("split into 3 parts" in text for text in env.client.texts.values())

    joined = tmp_path / "joined.zip"
    joined.write_bytes(b"".join(data for _, _, data in env.client.files))
    with zipfile.ZipFile(joined) as zf:
        assert zf.namelist() == ["Show/ep1.mkv", "Show/ep2.mkv"]
        assert len(zf.read("Show/ep1.mkv")) == 100 * KB


async def test_queue_when_space_is_short(env):
    # A 15 KB disk that fills up as files are written: room for one 10 KB job at a time.
    env.storage._disk_free = lambda p: 15 * KB - disk_usage_of(p)
    first = await submit(env, 10, HASH_A)
    second = await submit(env, 20, HASH_B)
    await run_to_end(env, first)
    await until(lambda: second.state == JobState.AWAITING)
    env.jobs.confirm(second.id, 20)
    await until(lambda: second.queue_msg is not None)
    assert second.state == JobState.QUEUED
    assert "waiting in line" in env.client.texts[second.queue_msg]
    assert "people" not in env.client.texts[second.queue_msg]

    await expire_cleanup(env, first)  # first job's files deleted -> space frees up
    await asyncio.wait_for(second.task, 5)
    assert second.state == JobState.DONE
    assert second.queue_msg is None  # deleted once the file was sent


async def test_too_large_for_server_is_refused(env):
    env.disk["free"] = 5 * KB
    job = await submit(env, 10)
    await asyncio.wait_for(job.task, 5)
    assert job.state == JobState.FAILED
    assert "can't be downloaded" in env.client.texts[job.status_msg]


async def test_same_torrent_within_window_is_resent(env):
    job = await submit(env, 10)
    await run_to_end(env, job)
    uploads = len(env.client.files)
    await submit(env, 20, HASH_A)  # someone else, same torrent
    assert len(env.client.files) == uploads + 1
    assert env.client.files[-1][1].startswith("ref:")  # by reference, no re-upload
    assert HASH_A in env.jobs.sent


async def cancel_mid_download(env, user_id):
    env.engine.hold = True
    job = await submit(env, user_id)
    await until(lambda: job.state == JobState.AWAITING)
    env.jobs.confirm(job.id, user_id)
    await until(lambda: job.state == JobState.DOWNLOADING and env.engine.starts == 1)
    await asyncio.sleep(0.05)
    assert env.jobs.cancel(job.id, user_id)
    await asyncio.wait_for(job.task, 5)
    env.engine.hold = False
    return job


async def test_cancelled_download_is_kept_then_deleted(env):
    job = await cancel_mid_download(env, 10)
    save = env.cfg.downloads_dir / str(job.id)
    assert job.state == JobState.CANCELLED
    assert "stays on the server" in env.client.texts[job.status_msg]
    assert HASH_A in env.jobs.kept

    # the messages go after the normal delay, the files don't
    await env.cleaner.schedule(job.grp, -1)
    await env.cleaner.tick()
    assert job.status_msg in env.client.deleted
    assert save.exists() and env.storage.held_by(job.id) > 0

    # nobody asked again: files deleted, space freed
    await env.cleaner.schedule(job.files_grp, -1)
    await env.cleaner.tick()
    assert not save.exists()
    assert env.storage.held_by(job.id) == 0 and HASH_A not in env.jobs.kept


async def test_requesting_again_continues_the_cancelled_download(env):
    old = await cancel_mid_download(env, 10)
    old_save = env.cfg.downloads_dir / str(old.id)
    new = await submit(env, 20)  # someone else, same torrent
    await run_to_end(env, new)

    assert new.state == JobState.DONE
    assert env.engine.found_existing == [False, True]  # second start found the data
    assert not old_save.exists()
    assert env.storage.held_by(old.id) == 0
    assert HASH_A not in env.jobs.kept
    assert await env.db.group_exists(old.files_grp) is False


async def test_declining_the_new_request_restarts_the_keep_timer(env):
    old = await cancel_mid_download(env, 10)
    kept = env.jobs.kept[HASH_A]
    new = await submit(env, 20)
    assert kept.expires_at is None  # claimed while the new job is pending
    await run_to_end(env, new, confirm=False)
    assert kept.expires_at is not None and env.jobs.kept[HASH_A] is kept
    assert (env.cfg.downloads_dir / str(old.id)).exists()
    assert "stays on the server" in env.client.texts[new.status_msg]
