"""Run one plugin call in a child process with strict limits."""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import shutil
import signal
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

MIB = 1024 * 1024
MAX_TORRENT = 5 * MIB
RESOLVE_MAX_OUTPUT = MAX_TORRENT * 4 // 3 + 4096  # base64 of a 5 MB .torrent
SUPPORT_FILES = ("novaprinter.py", "helpers.py", "helpers_upstream.py")


@dataclass(frozen=True)
class RunResult:
    lines: list[str]
    stderr: str
    returncode: int | None
    timed_out: bool
    truncated: bool


LIMITS = (
    (resource.RLIMIT_AS, 512 * MIB),
    (resource.RLIMIT_CPU, 20),
    (resource.RLIMIT_FSIZE, 16 * MIB),
    (resource.RLIMIT_NOFILE, 64),
)


def _limits() -> None:  # runs in the child between fork and exec
    try:  # under memory pressure the kernel kills a plugin, never the service
        with open("/proc/self/oom_score_adj", "w") as fh:
            fh.write("1000")
    except OSError:
        pass
    for kind, value in LIMITS:
        try:
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            # macOS refuses some limits (e.g. RLIMIT_AS); the container runs Linux, where
            # all of them apply. Tests on the developer's Mac still exercise everything else.
            pass


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


async def _drain(stream: asyncio.StreamReader, buffer: bytearray, limit: int) -> None:
    """Keep up to limit bytes and discard the rest, so a noisy writer never blocks."""
    while chunk := await stream.read(65536):
        if len(buffer) < limit:
            buffer += chunk[: limit - len(buffer)]


async def _pump(stream: asyncio.StreamReader, buffer: bytearray, limit: int,
                on_limit=None, max_lines: int | None = None, on_first_line=None) -> bool:
    """Append stream data to buffer (which survives a timeout).

    Returns True if the byte cap or the line cap was hit; on_limit() then stops the writer,
    which would otherwise block on a full pipe (or keep paging) until the timeout.
    """
    while chunk := await stream.read(65536):
        room = limit - len(buffer)
        if len(chunk) > room:
            buffer += chunk[:room]
            if on_limit is not None:
                on_limit()
            return True
        buffer += chunk
        if on_first_line is not None and b"\n" in buffer:
            on_first_line()
            on_first_line = None
        if max_lines is not None and buffer.count(b"\n") >= max_lines:
            if on_limit is not None:
                on_limit()
            return True
    return False


async def run_plugin(plugin_file: Path, support_dir: Path, args: list[str], timeout: float,
                     max_output: int = MIB, max_lines: int | None = None,
                     grace: float | None = None) -> RunResult:
    """grace: once the plugin prints its first line, stop it at most this many seconds
    later (keeping its output). Plugins that page slowly otherwise hold a search until
    the full timeout."""
    workdir = Path(tempfile.mkdtemp(prefix="plugin-"))
    try:
        shutil.copy2(plugin_file, workdir / plugin_file.name)
        for name in SUPPORT_FILES:
            if (support_dir / name).is_file():
                shutil.copy2(support_dir / name, workdir / name)
        (workdir / ".local" / "share").mkdir(parents=True)  # some plugins keep data here
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(workdir),
               "TMPDIR": str(workdir), "PYTHONDONTWRITEBYTECODE": "1",
               # glibc gives each thread a 64 MiB arena; without this a plugin could start
               # only ~9 threads under the address-space limit
               "MALLOC_ARENA_MAX": "1"}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "ttt_search.runner", *args,
            cwd=workdir, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            preexec_fn=_limits, start_new_session=True,
        )
        timed_out = truncated = False
        stdout, stderr = bytearray(), bytearray()  # keep what was printed even on timeout
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(timeout) as scope:
                def shorten() -> None:
                    if grace is not None:
                        when = loop.time() + grace
                        if scope.when() is None or when < scope.when():
                            scope.reschedule(when)

                truncated, _ = await asyncio.gather(
                    _pump(proc.stdout, stdout, max_output, lambda: _kill_group(proc), max_lines,
                          shorten),
                    _drain(proc.stderr, stderr, 64 * 1024))
                await proc.wait()
        except TimeoutError:
            timed_out = True
        finally:
            _kill_group(proc)  # also reaps anything the plugin started
            with contextlib.suppress(ProcessLookupError):
                await asyncio.wait_for(proc.wait(), 5)
        text = bytes(stdout).decode("utf-8", errors="replace")
        return RunResult(
            # "\n" only: names may contain U+2028 etc., which splitlines() would split on
            lines=[line for line in text.split("\n") if line.strip()],
            stderr=bytes(stderr).decode("utf-8", errors="replace")[-4000:],
            returncode=proc.returncode,
            timed_out=timed_out,
            truncated=truncated,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
