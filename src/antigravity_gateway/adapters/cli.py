"""Official Antigravity CLI headless adapter (`agy -p ... --output-format stream-json`).

Documented at https://antigravity.google/docs/cli/headless/ . Flags used here were
checked against `agy --help` of agy 1.5.25 on 2026-12-07. A real run requires the
CLI to be signed in (cached credentials); the gateway never handles those
credentials itself.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any

from ..security.redact import sanitize
from ._proc import sample_rss, terminate_group
from .base import Adapter, Emit, HealthInfo, RunEvent, RunRequest, RunResult

STATUS_MAP = {
    "SUCCESS": "succeeded",
    "CANCELED": "cancelled",
    "INTERRUPTED": "cancelled",
    "ERROR": "failed",
    "INVALID": "failed",
    "WAITING": "failed",
    "RUNNING": "failed",
}
AUTH_MARKERS = ("authentication required", "please visit the url to log in", "authentication failed")


# Read-only shell commands allowed in plan/review runs. Headless agy cannot prompt, so without these allow-rules
# its first `ls`/`cat` is auto-denied and the run ends with an EMPTY response (observed with agy 1.5.25).
# Passed with --settings, which agy documents as "for this session only, never saved". Plan mode itself
# still blocks anything that modifies the workspace (verified: `ls && touch x` / `touch y` were not run).
READ_ONLY_ALLOW = ["command(ls)", "command(cat)", "command(git status)", "command(git log)", "command(git diff)"]
_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")


def plan_artifact(conversation_id: str | None, home: str | None, limit: int = 100_000) -> str | None:
    """In plan mode agy writes its plan to <home>/.gemini/antigravity-cli/brain/<conversation>/implementation_plan.md
    and only links it in the response. Read that one file (conversation id is validated) so callers get the plan."""
    if not conversation_id or not home or not _UUID.match(conversation_id):
        return None
    f = Path(home) / ".gemini" / "antigravity-cli" / "brain" / conversation_id / "implementation_plan.md"
    try:
        return f.read_text(errors="replace")[:limit] if f.is_file() else None
    except OSError:
        return None


def build_argv(agy: str, req: RunRequest, *, sandbox: bool, edit_mode: str, skip_permissions: bool) -> list[str]:
    # Do NOT pass --disable-slash-commands: in agy 1.5.25 it makes `--mode plan` a no-op
    # ("warning: --mode plan has no effect while slash command expansion is disabled").
    # Slash-command injection is avoided instead by never letting the prompt start with "/".
    prompt = req.prompt
    if prompt.lstrip().startswith("/"):
        prompt = "[Antigravity MCP Gateway task]\n" + prompt
    argv = [agy, "-p", prompt, "--output-format", "stream-json",
            "--print-timeout", f"{int(req.timeout_s)}s"]
    argv += ["--mode", "plan" if req.mode in ("plan", "review") else edit_mode]
    if req.mode in ("plan", "review"):
        argv += ["--settings", json.dumps({"permissions": {"allow": READ_ONLY_ALLOW}})]
    if sandbox:
        argv.append("--sandbox")
    if req.model:
        argv += ["--model", req.model]
    if req.conversation_id:
        argv += ["--conversation", req.conversation_id]
    if skip_permissions:
        argv.append("--dangerously-skip-permissions")
    return argv


def summarize_step(su: dict[str, Any]) -> str:
    st = su.get("step_type", "?")
    parts = [f"step {su.get('step_index', '?')} {st} {su.get('state', '')}".strip()]
    ti = su.get("tool_info") or {}
    if ti.get("name") or su.get("tool_name"):
        parts.append(f"tool={ti.get('name') or su.get('tool_name')}")
        params = ti.get("parameters")
        if params:
            parts.append("params=" + json.dumps(params, ensure_ascii=False)[:300])
        if ti.get("error"):
            parts.append("error=" + json.dumps(ti["error"], ensure_ascii=False)[:300])
    if su.get("subagent_info"):
        parts.append("subagents=" + str(len(su["subagent_info"].get("subagents", []))))
    return " ".join(parts)


class CliAdapter(Adapter):
    name = "cli"

    def __init__(self, agy_path: str = "agy", *, sandbox: bool = True, edit_mode: str = "accept-edits",
                 skip_permissions: bool = False, max_output_chars: int = 100_000):
        self.agy_path = agy_path
        self.sandbox = sandbox
        self.edit_mode = edit_mode
        self.skip_permissions = skip_permissions
        self.max_output_chars = max_output_chars

    def _resolve(self) -> str | None:
        return shutil.which(self.agy_path)

    async def health(self) -> HealthInfo:
        exe = self._resolve()
        if not exe:
            return HealthInfo(False, None, f"'{self.agy_path}' not found on PATH; install Antigravity CLI")
        try:
            p = await asyncio.create_subprocess_exec(exe, "--version", stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(), timeout=20)
        except (OSError, asyncio.TimeoutError) as e:
            return HealthInfo(False, None, f"agy --version failed: {e.__class__.__name__}")
        ver = out.decode(errors="replace").strip() or None
        return HealthInfo(p.returncode == 0, ver,
                          "binary present; sign-in state is only known when a task runs (auth errors are reported as RUNTIME_UNAVAILABLE)")

    async def run(self, req: RunRequest, emit: Emit, cancel: asyncio.Event) -> RunResult:
        exe = self._resolve()
        if not exe:
            return RunResult("failed", error="agy not installed")
        argv = build_argv(exe, req, sandbox=self.sandbox, edit_mode=self.edit_mode, skip_permissions=self.skip_permissions)
        emit(RunEvent("runtime", f"starting agy (mode={argv[argv.index('--mode') + 1]}, sandbox={self.sandbox})"))
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(req.cwd), env=req.env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
            limit=16 * 1024 * 1024,
        )
        usage: dict[str, Any] = {}
        stop = asyncio.Event()
        sampler = asyncio.create_task(sample_rss(proc.pid, usage, stop))
        state: dict[str, Any] = {"result": None, "text": [], "conv": None, "auth": False}

        async def read_stdout() -> None:
            assert proc.stdout
            async for raw in proc.stdout:
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    emit(RunEvent("stdout", sanitize(line, 2000), "warn"))
                    continue
                kind = ev.get("event")
                if kind == "init":
                    state["conv"] = ev.get("conversation_id")
                    init = ev.get("init", {})
                    emit(RunEvent("init", f"conversation={state['conv']} permission_mode={init.get('permission_mode')} tools={len(init.get('tools', []))}"))
                elif kind == "step_update":
                    su = ev.get("step_update", {})
                    if su.get("text_delta"):
                        state["text"].append(su["text_delta"])
                    if su.get("state") == "DONE" or su.get("step_type") == "tool":
                        emit(RunEvent("step", sanitize(summarize_step(su), 2000)))
                elif kind == "result":
                    state["result"] = ev.get("result", {})

        async def read_stderr() -> None:
            assert proc.stderr
            async for raw in proc.stderr:
                line = raw.decode(errors="replace").rstrip()
                if not line:
                    continue
                if any(m in line.lower() for m in AUTH_MARKERS):
                    state["auth"] = True
                    emit(RunEvent("auth", "Antigravity CLI is not signed in (authentication required)", "error"))
                    await terminate_group(proc, 2)
                    return
                # Never echo OAuth URLs or codes into logs.
                if "accounts.google.com" in line or "oauth" in line.lower():
                    continue
                emit(RunEvent("stderr", sanitize(line, 2000), "warn"))

        readers = asyncio.gather(read_stdout(), read_stderr())
        cancel_wait = asyncio.create_task(cancel.wait())
        outcome = "done"
        try:
            done, _ = await asyncio.wait({readers, cancel_wait}, timeout=req.timeout_s + 60,
                                         return_when=asyncio.FIRST_COMPLETED)
            if cancel_wait in done and not readers.done():
                outcome = "cancelled"
                emit(RunEvent("runtime", "cancellation requested: sending SIGINT"))
                await terminate_group(proc)
            elif not done:
                outcome = "timeout"
                emit(RunEvent("runtime", "gateway wall-clock timeout: terminating agy", "error"))
                await terminate_group(proc)
            try:
                await asyncio.wait_for(readers, timeout=15)
            except (asyncio.TimeoutError, Exception):
                pass
            await proc.wait()
        finally:
            cancel_wait.cancel()
            stop.set()
            await sampler

        if state["auth"]:
            return RunResult("auth_required", error="Antigravity CLI requires sign-in", usage=usage)
        res = state["result"] or {}
        u = res.get("usage") or {}
        usage.update({k: u.get(k, 0) for k in ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")})
        usage["num_turns"] = res.get("num_turns", 0)
        response = sanitize(res.get("response") or "".join(state["text"]), self.max_output_chars)
        conv = res.get("conversation_id") or state["conv"]
        if req.mode in ("plan", "review"):
            art = plan_artifact(conv, req.env.get("HOME"))
            if art:
                response = sanitize((response + "\n\n--- implementation_plan.md (written by agy in plan mode) ---\n" + art).strip(),
                                    self.max_output_chars)
        if outcome == "cancelled":
            return RunResult("cancelled", response, conversation_id=conv, usage=usage, error="cancelled")
        if outcome == "timeout" or res.get("finished_reason") == "print_timeout":
            return RunResult("timed_out", response, conversation_id=conv, usage=usage, error="timeout")
        if not res:
            return RunResult("failed", response, conversation_id=conv, usage=usage,
                             error=f"agy exited with code {proc.returncode} without a result event")
        status = STATUS_MAP.get(res.get("status", ""), "failed")
        err = sanitize(res.get("error") or "", 2000) or None
        return RunResult(status, response, res.get("structured_output"), conv, usage, err)  # type: ignore[arg-type]
