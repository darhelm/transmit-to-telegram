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
SUPPORT_FILES = ("novaprinter.py", "helpers.py")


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


async def _read_capped(stream: asyncio.StreamReader, limit: int,
                       on_limit=None) -> tuple[bytes, bool]:
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) + len(chunk) > limit:
            data += chunk[: limit - len(data)]
            if on_limit is not None:
                on_limit()  # stop the writer now, or it blocks on a full pipe until timeout
            return bytes(data), True
        data += chunk
    return bytes(data), False


async def run_plugin(plugin_file: Path, support_dir: Path, args: list[str], timeout: float,
                     max_output: int = MIB) -> RunResult:
    workdir = Path(tempfile.mkdtemp(prefix="plugin-"))
    try:
        shutil.copy2(plugin_file, workdir / plugin_file.name)
        for name in SUPPORT_FILES:
            if (support_dir / name).is_file():
                shutil.copy2(support_dir / name, workdir / name)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(workdir),
               "TMPDIR": str(workdir), "PYTHONDONTWRITEBYTECODE": "1"}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-m", "ttt_search.runner", *args,
            cwd=workdir, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            preexec_fn=_limits, start_new_session=True,
        )
        timed_out = truncated = False
        stdout = stderr = b""
        try:
            async with asyncio.timeout(timeout):
                (stdout, truncated), (stderr, _) = await asyncio.gather(
                    _read_capped(proc.stdout, max_output, lambda: _kill_group(proc)),
                    _read_capped(proc.stderr, 64 * 1024))
                await proc.wait()
        except TimeoutError:
            timed_out = True
        finally:
            _kill_group(proc)  # also reaps anything the plugin started
            with contextlib.suppress(ProcessLookupError):
                await asyncio.wait_for(proc.wait(), 5)
        text = stdout.decode("utf-8", errors="replace")
        return RunResult(
            lines=[line for line in text.splitlines() if line.strip()],
            stderr=stderr.decode("utf-8", errors="replace")[-4000:],
            returncode=proc.returncode,
            timed_out=timed_out,
            truncated=truncated,
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
