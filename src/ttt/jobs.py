"""Job lifecycle: check → confirm → (queue) → download → package/upload → cleanup.

Rules:
- one job per user at a time; different users run in parallel
- a job starts only when its space can be reserved and a download slot is free,
  otherwise it waits in the queue (first-fit, with starvation protection)
- a broken download is retried MAX_RETRIES times, then the user is told and the
  queue moves on
- every message and file of a job is deleted ``cleanup_delay`` after it ends;
  sending the same torrent again within that window re-sends it and restarts the timer
- a cancelled download's files stay ``cancelled_keep`` instead; sending the same
  torrent again within that time continues from them
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import math
import mimetypes
import os
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from telethon import Button, TelegramClient, errors, types

from . import fmt
from .cleanup import Cleaner
from .config import Config
from .db import Database
from .history import History, outcome_for
from .i18n import t
from .packager import SourceFile, package, part_digits, remove_tree, safe_base_name
from .scheduling import Busy, Planned, Queued, estimate_start, pick_startable
from .storage import (
    MODE_RAW,
    MODE_SPLIT,
    Storage,
    decide_mode,
    disk_usage_of,
    last_modified,
    payload_size,
    required_bytes,
    zip_overhead,
)
from .torrent.engine import Engine, MetadataTimeout, TorrentMeta
from .torrent.validate import InvalidTorrent, TorrentSource, check_contents
from .uploader import UploadError, upload_file

log = logging.getLogger(__name__)

MAX_RETRIES = 3
UPLOAD_ATTEMPTS = 3
RETRY_BACKOFF = 5.0  # seconds, multiplied by the attempt number
EDIT_EVERY = 5.0
QUEUE_TICK = 30.0
SWEEP_EVERY = 60.0
STARVATION_AFTER = 30 * 60.0
PAUSED = 24 * 3600.0  # "don't delete yet" while a re-send is in progress


class JobState(StrEnum):
    CHECKING = "checking"
    AWAITING = "awaiting"  # waiting for the user to confirm
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    UPLOADING = "uploading"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


RUNNING = (JobState.DOWNLOADING, JobState.UPLOADING)
ENDED = (JobState.DONE, JobState.FAILED, JobState.CANCELLED)


class DownloadBroken(Exception):
    pass


class JobError(Exception):
    """Ends a job with a user-facing message."""

    def __init__(self, key: str, **kwargs):
        super().__init__(key)
        self.key = key
        self.kwargs = kwargs


class JobCancelled(Exception):
    pass


@dataclass(eq=False)
class Job:
    id: int
    user_id: int
    chat_id: int
    lang: str
    source: TorrentSource
    status_msg: int
    state: JobState = JobState.CHECKING
    meta: TorrentMeta | None = None
    mode: str = ""
    need: int = 0
    summary: str = ""
    queue_msg: int | None = None
    queued_at: float = 0.0
    decided: asyncio.Event = field(default_factory=asyncio.Event)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    confirmed: bool = False
    cancelled: bool = False
    error: JobError | None = None  # set when removed from the queue for a reason
    task: asyncio.Task | None = None
    upload: concurrent.futures.Future | None = None
    # progress, for ETAs
    done_bytes: int = 0
    rate: float = 0.0
    upload_left: int = 0  # bytes still to upload for the whole job
    upload_total: int = 0  # expected bytes to upload (file, zip or all parts)
    uploaded: int = 0  # bytes of files/parts already fully uploaded
    upload_started: float = 0.0
    down_bps: float = 0.0
    up_bps: float = 0.0
    cleanup_at: float | None = None  # when its files get deleted
    resume: Kept | None = None  # a cancelled download of the same torrent to continue
    has_files: bool = False  # its download folder exists and is tracked for cleanup
    history_id: int | None = None  # this job's download-history entry
    too_large_buttons: list | None = None  # extra buttons for the too-large message

    @property
    def grp(self) -> str:
        """Chat messages (and scratch files) of the job."""
        return f"job:{self.id}"

    @property
    def files_grp(self) -> str:
        """The downloaded files; may outlive the messages when cancelled."""
        return files_grp(self.id)


def files_grp(job_id: int) -> str:
    return f"files:{job_id}"


@dataclass(eq=False)
class Sent:
    """Files already uploaded for a torrent, kept until its cleanup runs."""

    job: Job
    documents: list
    parts: int
    busy: bool = False


@dataclass(eq=False)
class Kept:
    """A cancelled download's files, kept for a while in case it's requested again."""

    job_id: int
    save: Path
    expires_at: float | None  # None while a new job has claimed it


@dataclass(frozen=True)
class Target:
    """Where files go: the original chat, or whoever asked for a re-send."""

    chat_id: int
    lang: str
    status_msg: int
    grp: str


class JobManager:
    def __init__(self, cfg: Config, db: Database, client: TelegramClient, engine: Engine,
                 storage: Storage, cleaner: Cleaner, history: History | None = None):
        self.cfg = cfg
        self.db = db
        self.client = client
        self.engine = engine
        self.storage = storage
        self.cleaner = cleaner
        self.history = history
        self.jobs: dict[int, Job] = {}  # every job until its cleanup has run
        self.by_user: dict[int, Job] = {}  # users' unfinished jobs
        self.by_hash: dict[str, Job] = {}  # torrents being processed
        self.queue: list[Job] = []
        self.sent: dict[str, Sent] = {}
        self.kept: dict[str, Kept] = {}
        self._lock = asyncio.Lock()
        cleaner.on_group_done(self._on_group_done)

    # --- helpers ------------------------------------------------------------

    async def _speeds(self) -> tuple[float, float]:
        down, up = await self.db.average_speeds()
        return down or self.cfg.default_down_bps, up or self.cfg.default_up_bps

    async def _edit(self, chat_id: int, msg_id: int, text: str, buttons=None) -> None:
        try:
            await self.client.edit_message(chat_id, msg_id, text, buttons=buttons,
                                           parse_mode="html", link_preview=False)
        except errors.MessageNotModifiedError:
            pass
        except Exception:
            log.debug("edit failed", exc_info=True)

    async def _send(self, chat_id: int, text: str, **kwargs):
        return await self.client.send_message(chat_id, text, parse_mode="html",
                                              link_preview=False, **kwargs)

    async def ephemeral(self, chat_id: int, msg_ids: list[int]) -> None:
        """Delete these messages after the usual delay."""
        await self.cleaner.track(f"eph:{uuid.uuid4().hex}", chat_id, msg_ids,
                                 delay=self.cfg.cleanup_delay)

    def _cancel_buttons(self, job: Job):
        return [[Button.inline(t(job.lang, "btn_cancel"), f"job:x:{job.id}".encode())]]

    def _upload_total(self, job: Job) -> int:
        """Bytes that will be uploaded: the file itself, or the zip (in one or more parts)."""
        assert job.meta is not None
        payload = payload_size(job.meta.files)
        return payload if job.mode == MODE_RAW else payload + zip_overhead(job.meta.files)

    def _estimated_parts(self, job: Job) -> int:
        assert job.meta is not None
        total = payload_size(job.meta.files) + zip_overhead(job.meta.files)
        return max(1, math.ceil(total / self.cfg.part_size))

    # --- entry points used by the bot ---------------------------------------

    def user_busy(self, user_id: int) -> bool:
        return user_id in self.by_user

    async def submit(self, user_id: int, chat_id: int, lang: str, msg_id: int,
                     get_source: Callable[[], Awaitable[TorrentSource]],
                     too_large_buttons: list | None = None,
                     extra_msgs: Iterable[int] = ()) -> None:
        """extra_msgs: messages that belong to this request (e.g. the "Send torrent" tap
        and prompt). They leave their own timer and are cleaned up with the request."""
        extra = list(extra_msgs)
        for extra_id in extra:
            await self.cleaner.forget(chat_id, extra_id)
        if self.user_busy(user_id):
            reply = await self._send(chat_id, t(lang, "err_busy_user"), reply_to=msg_id)
            await self.ephemeral(chat_id, [msg_id, reply.id, *extra])
            return

        status = await self._send(chat_id, t(lang, "checking"), reply_to=msg_id)
        try:
            source = await get_source()
        except InvalidTorrent as exc:
            await self._edit(chat_id, status.id, t(lang, exc.code, detail=fmt.esc(exc)))
            await self.ephemeral(chat_id, [msg_id, status.id, *extra])
            return

        sent = self.sent.get(source.info_hash)
        if sent is not None and not sent.busy:
            target = Target(chat_id, lang, status.id, sent.job.grp)
            await self._resend(sent, target, msg_id, extra)
            return

        async with self._lock:
            busy_key = None
            if self.user_busy(user_id):
                busy_key = "err_busy_user"
            elif source.info_hash in self.by_hash or sent is not None:
                busy_key = "err_busy_torrent"
            if busy_key is None:
                job_id = await self.db.create_job(user_id, chat_id, source.info_hash,
                                                  JobState.CHECKING.value)
                job = Job(job_id, user_id, chat_id, lang, source, status.id)
                job.too_large_buttons = too_large_buttons
                self.jobs[job.id] = job
                self.by_user[user_id] = job
                self.by_hash[source.info_hash] = job
                kept = self.kept.get(source.info_hash)
                if kept is not None and kept.expires_at is not None:
                    kept.expires_at = None  # claimed: don't delete while this job runs
                    job.resume = kept
        if busy_key is not None:
            await self._edit(chat_id, status.id, t(lang, busy_key))
            await self.ephemeral(chat_id, [msg_id, status.id, *extra])
            return
        if job.resume is not None:
            await self.cleaner.schedule(files_grp(job.resume.job_id), PAUSED)
        await self.cleaner.track(job.grp, chat_id, [msg_id, status.id, *extra])
        if self.history is not None:
            try:
                job.history_id = await self.history.record(user_id, job.id, source)
            except Exception:
                log.exception("could not record job %s in history", job.id)
        job.task = asyncio.create_task(self._lifecycle(job), name=f"job-{job.id}")

    def confirm(self, job_id: int, user_id: int) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.user_id != user_id or job.state != JobState.AWAITING:
            return False
        job.confirmed = True
        job.decided.set()
        return True

    def cancel(self, job_id: int, user_id: int | None) -> bool:
        job = self.jobs.get(job_id)
        if job is None or (user_id is not None and job.user_id != user_id):
            return False
        return self._cancel(job)

    def cancel_user(self, user_id: int) -> bool:
        job = self.by_user.get(user_id)
        return self._cancel(job) if job else False

    def _cancel(self, job: Job) -> bool:
        if job.state in ENDED or job.cancelled:
            return False
        job.cancelled = True
        if job.state == JobState.AWAITING:
            job.decided.set()
        elif job.state == JobState.QUEUED:
            job.started.set()
        else:  # checking, downloading, uploading
            if job.upload is not None:
                job.upload.cancel()
            if job.task is not None:
                job.task.cancel()
        return True

    # --- lifecycle ----------------------------------------------------------

    async def _lifecycle(self, job: Job) -> None:
        end_state, key, kwargs = JobState.FAILED, "err_internal", {}
        shutting_down = False
        try:
            await self._check(job)
            await self._await_decision(job)
            await self._enqueue(job)
            await job.started.wait()
            if job.error is not None:
                raise job.error
            if job.cancelled:
                raise JobCancelled
            await self._run(job)
            end_state, key = JobState.DONE, ""
        except (asyncio.CancelledError, JobCancelled):
            if not job.cancelled:
                shutting_down = True  # recover() handles it on the next start
                raise
            end_state, key = JobState.CANCELLED, "cancelled"
        except JobError as exc:
            end_state = JobState.CANCELLED if exc.key == "confirm_expired" else JobState.FAILED
            key, kwargs = exc.key, exc.kwargs
        except Exception:
            log.exception("job %s failed", job.id)
        finally:
            if not shutting_down:
                await self._finish(job, end_state, key, kwargs)

    async def _check(self, job: Job) -> None:
        scratch = self.cfg.downloads_dir / ".probe" / str(job.id)
        try:
            meta = await self.engine.probe(job.source, scratch, self.cfg.metadata_timeout)
            check_contents(meta.files, self.cfg.blocked_extensions)
        except MetadataTimeout:
            raise JobError("err_metadata_timeout") from None
        except InvalidTorrent as exc:
            raise JobError(exc.code, detail=fmt.esc(exc)) from None

        job.meta = meta
        job.mode = decide_mode(meta.files, self.cfg.part_size)
        job.need = required_bytes(meta.files, self.cfg.part_size)
        snap = await self.storage.snapshot()
        if job.need > snap.capacity:
            raise JobError("err_too_large")

        down_bps, up_bps = await self._speeds()
        payload = payload_size(meta.files)
        if job.mode == MODE_SPLIT:
            delivery = t(job.lang, "delivery_split", n=self._estimated_parts(job),
                         part=fmt.size(self.cfg.part_size))
        else:
            delivery = t(job.lang, f"delivery_{job.mode}")
        await self.db.update_job(job.id, name=meta.name, total_bytes=payload,
                                 state=JobState.AWAITING.value)
        if self.history is not None:
            await self.history.describe(job.history_id, meta.name, payload)
        job.summary = t(job.lang, "summary", name=fmt.esc(meta.name), size=fmt.size(payload),
                        files=sum(1 for f in meta.files if not f.pad), seeds=meta.seeds,
                        peers=meta.peers, eta=fmt.duration(meta.total_size / down_bps, job.lang),
                        up_eta=fmt.duration(self._upload_total(job) / up_bps, job.lang),
                        delivery=delivery)
        buttons = [[Button.inline(t(job.lang, "btn_confirm"), f"job:ok:{job.id}".encode()),
                    Button.inline(t(job.lang, "btn_cancel"), f"job:x:{job.id}".encode())]]
        job.state = JobState.AWAITING
        await self._edit(job.chat_id, job.status_msg, job.summary, buttons)

    async def _await_decision(self, job: Job) -> None:
        try:
            await asyncio.wait_for(job.decided.wait(), self.cfg.confirm_timeout)
        except TimeoutError:
            raise JobError("confirm_expired") from None
        if job.cancelled or not job.confirmed:
            raise JobCancelled
        # Drop the buttons, keep the summary visible.
        await self._edit(job.chat_id, job.status_msg, job.summary)

    async def _enqueue(self, job: Job) -> None:
        job.state = JobState.QUEUED
        job.queued_at = time.time()
        await self.db.update_job(job.id, state=job.state.value)
        async with self._lock:
            self.queue.append(job)
        await self.pump()
        if job.state == JobState.QUEUED and not job.cancelled:
            msg = await self._send(job.chat_id, await self._queue_text(job),
                                   buttons=self._cancel_buttons(job))
            job.queue_msg = msg.id
            await self.cleaner.track(job.grp, job.chat_id, [msg.id])

    async def pump(self) -> None:
        """Start every queued job that fits right now."""
        async with self._lock:
            if not self.queue:
                return
            snap = await self.storage.snapshot()
            for job in list(self.queue):
                if job.cancelled:
                    self.queue.remove(job)
                    job.started.set()
                elif job.need > snap.capacity:  # admin lowered the limit
                    self.queue.remove(job)
                    job.error = JobError("err_too_large_now", need=fmt.size(job.need))
                    job.started.set()
            now = time.time()
            running = sum(1 for j in self.jobs.values() if j.state in RUNNING)
            items = [Queued(j.id, j.need, now - j.queued_at) for j in self.queue]
            by_id = {j.id: j for j in self.queue}
            for job_id in pick_startable(items, snap.available,
                                         self.cfg.max_active_downloads - running,
                                         STARVATION_AFTER):
                job = by_id[job_id]
                self.queue.remove(job)
                self.storage.reserve(job.id, job.need)
                job.state = JobState.DOWNLOADING
                job.started.set()

    async def _run(self, job: Job) -> None:
        assert job.meta is not None
        await self.db.update_job(job.id, state=JobState.DOWNLOADING.value)
        if job.queue_msg is not None:
            await self._edit(job.chat_id, job.queue_msg, t(job.lang, "queue_started"))
        save = self.cfg.downloads_dir / str(job.id)
        out = self.cfg.downloads_dir / f"{job.id}.out"
        if job.resume is not None:
            await self._take_over(job, save)
        await self.cleaner.track_path(job.files_grp, save)
        await self.cleaner.track_path(job.grp, out)  # zip parts: never worth keeping
        job.has_files = True

        await self._download(job, save)

        job.state = JobState.UPLOADING
        await self.db.update_job(job.id, state=job.state.value, down_bps=job.down_bps)
        target = Target(job.chat_id, job.lang, job.status_msg, job.grp)
        documents, parts = await self._deliver(job, save, out, target)

        if job.queue_msg is not None:  # the queue message goes once the file is sent
            try:
                await self.client.delete_messages(job.chat_id, [job.queue_msg])
            except Exception:
                log.debug("could not delete queue message", exc_info=True)
            await self.cleaner.forget(job.chat_id, job.queue_msg)
            job.queue_msg = None
        await self._announce_done(target, "done", parts, job)
        self.sent[job.source.info_hash] = Sent(job, documents, parts)

    async def _take_over(self, job: Job, save: Path) -> None:
        """Continue from a cancelled download of the same torrent."""
        kept, job.resume = job.resume, None
        if self.kept.get(job.source.info_hash) is kept:
            del self.kept[job.source.info_hash]
        await self.cleaner.drop(files_grp(kept.job_id))
        try:
            if kept.save.is_dir() and not save.exists():
                await asyncio.to_thread(os.rename, kept.save, save)
                log.info("job %s continues the download of job %s", job.id, kept.job_id)
        except OSError:
            log.warning("could not take over files of job %s", kept.job_id, exc_info=True)
        finally:
            if kept.save.exists():
                await asyncio.to_thread(remove_tree, kept.save, self.cfg.downloads_dir)
            self.storage.release(kept.job_id)

    async def _release_claim(self, job: Job) -> None:
        """The job ended before using the kept files: give them their time back."""
        kept, job.resume = job.resume, None
        if kept is None or self.kept.get(job.source.info_hash) is not kept:
            return
        kept.expires_at = time.time() + self.cfg.cancelled_keep
        await self.cleaner.schedule(files_grp(kept.job_id), self.cfg.cancelled_keep)

    # --- downloading --------------------------------------------------------

    async def _download(self, job: Job, save: Path) -> None:
        assert job.meta is not None
        await self._edit(job.chat_id, job.status_msg,
                         t(job.lang, "starting", name=fmt.esc(job.meta.name)),
                         self._cancel_buttons(job))
        started = time.monotonic()
        failures = 0
        while True:
            handle = None
            try:
                handle = await self.engine.start(job.meta, save)
                await self._watch(job, handle)
                break
            except (DownloadBroken, RuntimeError, OSError) as exc:
                failures += 1
                log.warning("job %s: download broke (%s), failure %s", job.id, exc, failures)
                if failures > MAX_RETRIES:
                    raise JobError("download_failed", max=MAX_RETRIES) from exc
                reason = str(exc) if isinstance(exc, DownloadBroken) else type(exc).__name__
                await self._edit(job.chat_id, job.status_msg,
                                 t(job.lang, "retrying", reason=fmt.esc(reason),
                                   n=failures, max=MAX_RETRIES),
                                 self._cancel_buttons(job))
                await asyncio.sleep(RETRY_BACKOFF * failures)
            finally:
                if handle is not None:
                    self.engine.remove(handle)  # also means no seeding afterwards
        job.down_bps = job.meta.total_size / max(time.monotonic() - started, 1.0)

    async def _watch(self, job: Job, handle) -> None:
        """Poll until the download finishes. Raises DownloadBroken on error or stall."""
        assert job.meta is not None
        last_done, last_progress, last_edit = -1, time.monotonic(), 0.0
        while True:
            st = self.engine.status(handle)
            if st.error:
                raise DownloadBroken(st.error)
            now = time.monotonic()
            job.done_bytes, job.rate = st.done, st.rate
            if st.done > last_done:
                last_done, last_progress = st.done, now
            elif now - last_progress > self.cfg.stall_timeout:
                raise DownloadBroken(t(job.lang, "reason_stalled"))
            if st.finished and st.total > 0 and st.done >= st.total:
                return
            if now - last_edit >= EDIT_EVERY:
                last_edit = now
                frac = st.done / st.total if st.total else 0.0
                remaining = (st.total - st.done) / st.rate if st.rate > 0 else None
                text = t(job.lang, "downloading", name=fmt.esc(job.meta.name),
                         bar=fmt.bar(frac), pct=int(100 * frac),
                         done=fmt.size(st.done), total=fmt.size(st.total),
                         rate=fmt.size(st.rate), eta=fmt.duration(remaining, job.lang),
                         seeds=st.seeds, peers=st.peers)
                await self._edit(job.chat_id, job.status_msg, text, self._cancel_buttons(job))
            await asyncio.sleep(1.0)

    # --- delivering ---------------------------------------------------------

    def _source_files(self, job: Job, save: Path) -> list[SourceFile]:
        assert job.meta is not None
        root = save.resolve()
        files = []
        for f in job.meta.files:
            if f.pad:
                continue
            path = save / f.path
            if (os.path.islink(path) or not path.resolve().is_relative_to(root)
                    or not path.is_file()):
                raise JobError("download_failed", max=MAX_RETRIES)
            files.append(SourceFile(path, f.path))
        return files

    async def _deliver(self, job: Job, save: Path, out: Path, target: Target) -> tuple[list, int]:
        """Package and upload to target. Returns (documents, number of split parts)."""
        assert job.meta is not None
        files = self._source_files(job, save)
        loop = asyncio.get_running_loop()
        documents: list = []
        job.upload_total = self._upload_total(job)
        job.upload_left = job.upload_total
        job.uploaded = 0
        job.upload_started = time.monotonic()

        async def upload(path: Path) -> None:
            msg = await self._upload_file(job, target, path)
            await self.cleaner.track(target.grp, target.chat_id, [msg.id])
            if msg.media is not None:
                documents.append(msg.media.document)
            job.uploaded += path.stat().st_size

        def on_part(path: Path, _number: int, _is_last: bool) -> None:
            # Runs in the packaging thread: block it until this part is uploaded.
            job.upload = asyncio.run_coroutine_threadsafe(upload(path), loop)
            try:
                job.upload.result()
            finally:
                job.upload = None

        if job.mode != MODE_RAW:
            await self._edit(target.chat_id, target.status_msg, t(target.lang, "packing"),
                             self._cancel_buttons(job))
        try:
            await asyncio.to_thread(
                package, job.mode, files, out, job.meta.name, self.cfg.part_size, on_part,
                lambda: job.cancelled, part_digits(self._estimated_parts(job)),
            )
        except concurrent.futures.CancelledError:
            raise JobCancelled from None
        job.up_bps = job.uploaded / max(time.monotonic() - job.upload_started, 1.0)
        await self.db.update_job(job.id, up_bps=job.up_bps)
        return documents, (len(documents) if job.mode == MODE_SPLIT else 0)

    def _upload_text(self, job: Job, lang: str, file_name: str, sent_in_file: int) -> str:
        """Progress for the whole job (all parts), with speed and time left."""
        done = job.uploaded + sent_in_file
        total = max(job.upload_total, done)
        job.upload_left = total - done
        elapsed = time.monotonic() - job.upload_started
        rate = done / elapsed if elapsed > 0 else 0.0
        remaining = job.upload_left / rate if rate > 0 else None
        frac = done / total if total else 0.0
        return t(lang, "uploading", file=fmt.esc(file_name), bar=fmt.bar(frac),
                 pct=int(100 * frac), done=fmt.size(done), total=fmt.size(total),
                 rate=fmt.size(rate), eta=fmt.duration(remaining, lang))

    async def _upload_file(self, job: Job, target: Target, path: Path):
        last_edit = 0.0

        async def progress(sent: int, _total: int) -> None:
            nonlocal last_edit
            job.upload_left = max(job.upload_total - job.uploaded - sent, 0)
            now = time.monotonic()
            if now - last_edit < EDIT_EVERY:
                return
            last_edit = now
            text = self._upload_text(job, target.lang, path.name, sent)
            await self._edit(target.chat_id, target.status_msg, text, self._cancel_buttons(job))

        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            if job.cancelled:
                raise JobCancelled
            try:
                uploaded = await upload_file(self.client, path, progress)
                return await self.client.send_file(
                    target.chat_id, uploaded, force_document=True, mime_type=mime,
                    attributes=[types.DocumentAttributeFilename(path.name)],
                )
            except errors.FloodWaitError as exc:
                if attempt == UPLOAD_ATTEMPTS:
                    raise JobError("upload_failed") from exc
                await asyncio.sleep(exc.seconds + 1)
            except (UploadError, errors.RPCError, OSError, ConnectionError, TimeoutError) as exc:
                log.warning("upload of %s failed (attempt %s): %s", path.name, attempt, exc)
                if attempt == UPLOAD_ATTEMPTS:
                    raise JobError("upload_failed") from exc
                await asyncio.sleep(RETRY_BACKOFF * attempt)
        raise AssertionError("unreachable")

    async def _announce_done(self, target: Target, key: str, parts: int, job: Job) -> None:
        assert job.meta is not None
        delay = fmt.duration(self.cfg.cleanup_delay, target.lang)
        await self._edit(target.chat_id, target.status_msg, t(target.lang, key, delay=delay))
        if parts:
            base = fmt.esc(safe_base_name(job.meta.name))
            hint = await self._send(target.chat_id, t(target.lang, "join_hint", n=parts, base=base))
            await self.cleaner.track(target.grp, target.chat_id, [hint.id])

    # --- re-sending within the cleanup window --------------------------------

    async def _resend(self, sent: Sent, target: Target, request_msg: int,
                      extra: list[int] = ()) -> None:
        job = sent.job
        sent.busy = True
        await self.cleaner.schedule(job.grp, PAUSED)
        await self.cleaner.schedule(job.files_grp, PAUSED)
        await self.cleaner.track(job.grp, target.chat_id,
                                 [request_msg, target.status_msg, *extra])
        try:
            try:
                for document in sent.documents:
                    msg = await self.client.send_file(target.chat_id, document,
                                                      force_document=True)
                    await self.cleaner.track(job.grp, target.chat_id, [msg.id])
            except errors.RPCError:
                # e.g. an expired file reference: upload again from the files on disk
                log.info("re-send by reference failed, uploading again", exc_info=True)
                save = self.cfg.downloads_dir / str(job.id)
                out = self.cfg.downloads_dir / f"{job.id}.out"
                sent.documents, sent.parts = await self._deliver(job, save, out, target)
            await self._announce_done(target, "resent", sent.parts, job)
        except Exception:
            log.exception("re-send of job %s failed", job.id)
            await self._edit(target.chat_id, target.status_msg, t(target.lang, "upload_failed"))
        finally:
            sent.busy = False
            job.cleanup_at = time.time() + self.cfg.cleanup_delay
            await self.cleaner.schedule(job.grp, self.cfg.cleanup_delay)
            await self.cleaner.schedule(job.files_grp, self.cfg.cleanup_delay)

    # --- ending -------------------------------------------------------------

    async def _finish(self, job: Job, state: JobState, key: str, kwargs: dict) -> None:
        if self.history is not None:
            try:
                await self.history.finish(job.history_id, outcome_for(state.value, key))
            except Exception:
                log.exception("could not record the outcome of job %s", job.id)
        job.state = state
        async with self._lock:
            if job in self.queue:
                self.queue.remove(job)
            if self.by_user.get(job.user_id) is job:
                del self.by_user[job.user_id]
            if self.by_hash.get(job.source.info_hash) is job:
                del self.by_hash[job.source.info_hash]

        files_delay = self.cfg.cleanup_delay
        await self._release_claim(job)
        if state == JobState.CANCELLED and job.has_files:
            files_delay = self.cfg.cancelled_keep
            self.kept[job.source.info_hash] = Kept(
                job.id, self.cfg.downloads_dir / str(job.id), time.time() + files_delay)
        if state == JobState.CANCELLED and job.source.info_hash in self.kept:
            key, kwargs = "cancelled_kept", {
                "keep": fmt.duration(self.cfg.cancelled_keep, job.lang)}
        if key:
            buttons = (job.too_large_buttons
                       if key in ("err_too_large", "err_too_large_now") else None)
            await self._edit(job.chat_id, job.status_msg, t(job.lang, key, **kwargs), buttons)
        try:
            await self.db.update_job(job.id, state=state.value, finished_at=int(time.time()))
        except Exception:
            log.exception("could not record the end of job %s", job.id)
        job.cleanup_at = time.time() + files_delay
        await self.cleaner.schedule(job.grp, self.cfg.cleanup_delay)
        if job.has_files:
            await self.cleaner.schedule(job.files_grp, files_delay)
        await self.pump()

    async def _on_group_done(self, grp: str) -> None:
        if grp.startswith("files:"):  # a job's downloaded files are gone
            job_id = int(grp[6:])
            self.storage.release(job_id)
            for info_hash, kept in list(self.kept.items()):
                if kept.job_id == job_id:
                    del self.kept[info_hash]
            await self.pump()
            return
        if not grp.startswith("job:"):
            return
        job = self.jobs.get(int(grp[4:]))
        if job is None or job.state not in ENDED:
            return
        del self.jobs[job.id]
        sent = self.sent.get(job.source.info_hash)
        if sent is not None and sent.job is job:
            del self.sent[job.source.info_hash]
        await self.pump()

    # --- queue messages -----------------------------------------------------

    async def _queue_text(self, job: Job) -> str:
        eta = await self._queue_eta(job)
        if eta is None:
            return t(job.lang, "queued_unknown")
        return t(job.lang, "queued", eta=fmt.duration(max(eta, 60.0), job.lang))

    async def _queue_eta(self, job: Job) -> float | None:
        if job not in self.queue:
            return 0.0
        down_bps, up_bps = await self._speeds()
        now = time.time()
        running: list[Busy] = []
        for other in self.jobs.values():
            held = self.storage.held_by(other.id)
            if not held or other.meta is None:
                continue
            size = other.meta.total_size
            if other.state == JobState.DOWNLOADING:
                left = max(size - other.done_bytes, 0)
                active = left / (other.rate or down_bps) + size / up_bps
            elif other.state == JobState.UPLOADING:
                active = other.upload_left / up_bps
            else:  # finished, waiting for cleanup
                running.append(Busy(0.0, max((other.cleanup_at or now) - now, 0.0), held))
                continue
            running.append(Busy(active, active + self.cfg.cleanup_delay, held))
        for kept in self.kept.values():  # cancelled downloads waiting to be deleted
            held = self.storage.held_by(kept.job_id)
            if held and kept.job_id not in self.jobs and kept.expires_at is not None:
                running.append(Busy(0.0, max(kept.expires_at - now, 0.0), held))

        def plan(j: Job) -> Planned:
            size = j.meta.total_size if j.meta else 0
            active = size / down_bps + size / up_bps
            return Planned(j.need, active, active + self.cfg.cleanup_delay)

        index = self.queue.index(job)
        snap = await self.storage.snapshot()
        busy_slots = sum(1 for j in self.jobs.values() if j.state in RUNNING)
        return estimate_start(running, [plan(j) for j in self.queue[:index]], plan(job),
                              snap.available, self.cfg.max_active_downloads - busy_slots)

    async def run_queue_ticker(self) -> None:
        """Periodically start queued jobs (disk space changes) and refresh their ETAs."""
        while True:
            await asyncio.sleep(QUEUE_TICK)
            try:
                await self.pump()
                for job in list(self.queue):
                    if job.queue_msg is not None:
                        await self._edit(job.chat_id, job.queue_msg,
                                         await self._queue_text(job), self._cancel_buttons(job))
            except Exception:
                log.exception("queue tick failed")

    # --- startup ------------------------------------------------------------

    async def recover(self) -> None:
        """After a restart: fail interrupted jobs and sort out the files left on disk.

        An interrupted download whose files changed within ``cancelled_keep`` is kept
        like a cancelled one (sending the same torrent again continues it); everything
        else left over is deleted.
        """
        root = self.cfg.downloads_dir
        root.mkdir(parents=True, exist_ok=True)
        interrupted = await self.db.fail_unfinished_jobs()
        await self.db.fail_running_downloads([job_id for job_id, _, _ in interrupted])
        kept_jobs = await self._keep_recent_downloads({job_id for job_id, _, _ in interrupted})

        for job_id, user_id, chat_id in interrupted:
            user = await self.db.get_user(user_id)
            lang = user.lang if user else None
            if job_id in kept_jobs:
                text = t(lang, "restart_failed_kept",
                         keep=fmt.duration(self.cfg.cancelled_keep, lang))
            else:
                text = t(lang, "restart_failed")
            try:
                msg = await self._send(chat_id, text)
                await self.ephemeral(chat_id, [msg.id])
            except Exception:
                log.warning("could not tell user %s about job %s", user_id, job_id)
        await self.db.schedule_unscheduled(time.time() + self.cfg.cleanup_delay)

    async def _keep_recent_downloads(self, interrupted: set[int]) -> set[int]:
        root = self.cfg.downloads_dir
        now = time.time()
        kept_jobs: set[int] = set()
        for entry in root.iterdir():
            job_id = int(entry.name) if entry.name.isdigit() and entry.is_dir() else None
            age = now - await asyncio.to_thread(last_modified, entry)
            info_hash = await self.db.job_info_hash(job_id) if job_id in interrupted else None
            if info_hash and age < self.cfg.cancelled_keep and info_hash not in self.kept:
                left = self.cfg.cancelled_keep - age
                self.kept[info_hash] = Kept(job_id, entry, now + left)
                await self.cleaner.drop(files_grp(job_id))  # replace the unscheduled row
                await self.cleaner.track_path(files_grp(job_id), entry)
                await self.cleaner.schedule(files_grp(job_id), left)
                self.storage.reserve(job_id, await asyncio.to_thread(disk_usage_of, entry))
                kept_jobs.add(job_id)
                log.info("keeping interrupted download of job %s for %.0fs", job_id, left)
            else:  # finished, too old, half-made zip parts, probes, or unknown
                await asyncio.to_thread(remove_tree, entry, root)
        return kept_jobs

    async def sweep_orphans(self) -> list[Path]:
        """Delete download files nothing owns that haven't changed in ``cancelled_keep``.

        Files of any job still known to the bot (downloading, uploading, waiting for
        cleanup), kept cancelled downloads and scheduled deletions are never touched.
        """
        root = self.cfg.downloads_dir
        if not root.is_dir():
            return []
        owned = {str(job_id) for job_id in self.jobs} | {f"{job_id}.out" for job_id in self.jobs}
        owned |= {kept.save.name for kept in self.kept.values()}
        owned |= {Path(p).name for p in await self.db.cleanup_paths()}
        candidates = [e for e in root.iterdir() if e.name != ".probe"]
        probes = root / ".probe"
        if probes.is_dir():  # metadata probes: .probe/<job id>
            candidates += list(probes.iterdir())
        removed = []
        now = time.time()
        for entry in candidates:
            if entry.name in owned:
                continue
            if now - await asyncio.to_thread(last_modified, entry) < self.cfg.cancelled_keep:
                continue
            await asyncio.to_thread(remove_tree, entry, root)
            removed.append(entry)
            log.info("deleted leftover download files %s", entry.name)
        return removed

    async def run_orphan_sweeper(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_EVERY)
            try:
                await self.sweep_orphans()
            except Exception:
                log.exception("leftover file sweep failed")
