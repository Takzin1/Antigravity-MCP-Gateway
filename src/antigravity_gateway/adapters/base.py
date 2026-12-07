"""Adapter interface: the gateway talks to Antigravity only through this contract.

Implementations: CliAdapter (official `agy -p` headless mode, primary),
AcpAdapter (`agy acp`, Agent Client Protocol v1 over stdio), SdkAdapter
(`google-antigravity` Python SDK), FakeAdapter (deterministic, tests only).
"""

from __future__ import annotations

import abc
import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

RunStatus = Literal["succeeded", "failed", "cancelled", "timed_out", "auth_required"]
Mode = Literal["plan", "review", "edit"]


@dataclass
class RunRequest:
    task_id: str
    prompt: str
    cwd: Path
    mode: Mode
    timeout_s: int
    env: dict[str, str]
    model: str | None = None
    conversation_id: str | None = None


@dataclass
class RunEvent:
    kind: str
    message: str
    level: str = "info"


@dataclass
class RunResult:
    status: RunStatus
    response: str = ""
    structured_output: Any | None = None
    conversation_id: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class HealthInfo:
    available: bool
    version: str | None
    detail: str


Emit = Callable[[RunEvent], None]


class Adapter(abc.ABC):
    name: str = "base"

    @abc.abstractmethod
    async def health(self) -> HealthInfo: ...

    @abc.abstractmethod
    async def run(self, req: RunRequest, emit: Emit, cancel: asyncio.Event) -> RunResult:
        """Run one task. Must return (not raise) on timeout/cancel/auth failure."""
