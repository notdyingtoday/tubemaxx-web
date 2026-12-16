"""Cross-platform subprocess process-management helpers.

Media commands are started with a new process group (POSIX) or a new process
group plus no console window (Windows). Cancellation and timeouts terminate the
whole tree so FFmpeg children do not outlive a cancelled yt-dlp process.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess


def subprocess_creation_flags() -> int:
    """Flags used for every media subprocess on Windows."""
    if os.name != "nt":
        return 0
    return subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def subprocess_session_kwargs() -> dict[str, bool]:
    """Arguments that put a media subprocess in its own session on POSIX."""
    return {"start_new_session": True} if os.name != "nt" else {}


def subprocess_environment() -> dict[str, str]:
    """Force UTF-8 handling even when the host locale is not English."""
    return {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "NO_COLOR": "1",
    }


async def terminate_process_tree(process: asyncio.subprocess.Process) -> None:
    """Terminate a process and its children without using a shell."""
    if process.returncode is not None:
        return

    pid = process.pid
    try:
        if os.name == "nt":
            if pid is not None:
                with contextlib.suppress(OSError):
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/PID",
                        str(pid),
                        "/T",
                        "/F",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(killer.wait(), timeout=5)
        else:
            if pid is not None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(process.wait(), timeout=3)
                if process.returncode is None:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=3)
