"""Deterministic adapter for tests and local demos. Does not call Antigravity."""

from __future__ import annotations

import asyncio
import uuid

from .base import Adapter, Emit, HealthInfo, RunEvent, RunRequest, RunResult


class FakeAdapter(Adapter):
    name = "fake"

    def __init__(self, delay_s: float = 0.2):
        self.delay_s = delay_s

    async def health(self) -> HealthInfo:
        return HealthInfo(True, "fake-1.0", "fake adapter (no Antigravity runtime involved)")

    async def run(self, req: RunRequest, emit: Emit, cancel: asyncio.Event) -> RunResult:
        conv = req.conversation_id or str(uuid.uuid4())
        emit(RunEvent("init", f"conversation={conv} mode={req.mode}"))
        request = req.prompt.split("<task_request", 1)[-1]
        if "FAKE_SLOW" in request:
            delay = 30.0
        else:
            delay = self.delay_s
        try:
            await asyncio.wait_for(cancel.wait(), timeout=min(delay, req.timeout_s))
            return RunResult("cancelled", conversation_id=conv, error="cancelled")
        except asyncio.TimeoutError:
            if delay > req.timeout_s:
                return RunResult("timed_out", conversation_id=conv, error="timeout")
        if "FAKE_TIMEOUT" in request:
            return RunResult("timed_out", conversation_id=conv, error="timeout (simulated)")
        if "FAKE_FAIL" in request:
            return RunResult("failed", conversation_id=conv, error="fake failure requested")
        if "FAKE_AUTH" in request:
            return RunResult("auth_required", error="fake: sign-in required")
        if req.mode == "edit":
            (req.cwd / "AGMCP_FAKE_CHANGE.md").write_text(f"change for task {req.task_id}\n")
            emit(RunEvent("step", "step 1 tool DONE tool=write_to_file"))
            text = f"Created AGMCP_FAKE_CHANGE.md for task {req.task_id}."
        else:
            text = "PLAN:\n1. Inspect code\n2. Implement change\n3. Add tests"
        usage = {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5, "cache_read_tokens": 0, "total_tokens": 125, "num_turns": 1}
        return RunResult("succeeded", text, conversation_id=conv, usage=usage)
