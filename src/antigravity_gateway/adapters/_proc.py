"""Subprocess helpers shared by the CLI and ACP adapters."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path


def read_rss_kb(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


async def sample_rss(pid: int, out: dict[str, int], stop: asyncio.Event) -> None:
    while not stop.is_set():
        out["peak_rss_kb"] = max(out.get("peak_rss_kb", 0), read_rss_kb(pid))
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass


async def terminate_group(proc: asyncio.subprocess.Process, grace_s: float = 10.0) -> None:
    """SIGINT the process group (agy reports INTERRUPTED), then SIGKILL after grace."""
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGINT)
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_s)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
