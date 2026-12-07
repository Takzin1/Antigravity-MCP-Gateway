"""Antigravity Python SDK adapter (`google-antigravity`, alpha 0.1.x).

Documented at https://antigravity.google/docs/sdk/overview/ . Installing and
importing google-antigravity 0.1.24 was verified here; running an agent needs a
model backend (GEMINI_API_KEY, Vertex/Agent Platform ADC, or a local model) and
was NOT exercised.

Safety defaults: workspaces=[task worktree] and the SDK's default
policy.confirm_run_command() with no handler, which denies shell execution.
"""

from __future__ import annotations

import asyncio
import importlib.util

from ..security.redact import sanitize
from .base import Adapter, Emit, HealthInfo, RunEvent, RunRequest, RunResult


class SdkAdapter(Adapter):
    name = "sdk"

    def __init__(self, model: str | None = None, max_output_chars: int = 100_000):
        self.model = model
        self.max_output_chars = max_output_chars

    async def health(self) -> HealthInfo:
        if importlib.util.find_spec("google.antigravity") is None:
            return HealthInfo(False, None, "google-antigravity not installed (pip install 'antigravity-mcp-gateway[sdk]')")
        from importlib.metadata import version

        return HealthInfo(True, version("google-antigravity"), "SDK importable; model backend credentials are checked when a task runs")

    async def run(self, req: RunRequest, emit: Emit, cancel: asyncio.Event) -> RunResult:
        try:
            from google.antigravity import Agent, LocalAgentConfig  # type: ignore
        except ImportError:
            return RunResult("failed", error="google-antigravity not installed")
        cfg_kwargs = {"workspaces": [str(req.cwd)], "env": req.env}
        if req.model or self.model:
            cfg_kwargs["model"] = req.model or self.model
        if req.conversation_id:
            cfg_kwargs["conversation_id"] = req.conversation_id

        async def _go() -> RunResult:
            async with Agent(LocalAgentConfig(**cfg_kwargs)) as agent:
                emit(RunEvent("runtime", "SDK agent started"))
                resp = await agent.chat(req.prompt)
                text = await resp.text()
                return RunResult("succeeded", sanitize(text, self.max_output_chars), conversation_id=getattr(agent, "conversation_id", None))

        task = asyncio.create_task(_go())
        cancel_wait = asyncio.create_task(cancel.wait())
        done, _ = await asyncio.wait({task, cancel_wait}, timeout=req.timeout_s, return_when=asyncio.FIRST_COMPLETED)
        cancel_wait.cancel()
        if task not in done:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001
                pass
            return RunResult("cancelled" if cancel.is_set() else "timed_out", error="cancelled" if cancel.is_set() else "timeout")
        try:
            return task.result()
        except Exception as e:  # noqa: BLE001
            msg = sanitize(f"{e.__class__.__name__}: {e}", 1000)
            if "api key" in msg.lower() or "credential" in msg.lower() or "auth" in msg.lower():
                return RunResult("auth_required", error=msg)
            return RunResult("failed", error=msg)
