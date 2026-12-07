"""Task orchestration: validation, policy, queueing, execution, approvals.

Both the MCP tools and the REST API call ``GatewayService`` methods, so every
entry point enforces the same authentication, authorization, rate limit,
budget, recursion and approval rules, and writes the same audit records.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import __version__
from .adapters import Adapter, RunEvent, RunRequest, make_adapter
from .config import GatewayConfig
from .db import Store, now_iso
from .errors import GatewayError
from .gitops import ProjectLocks, WorktreeManager
from .models import (
    READ_ONLY_TYPES,
    TERMINAL,
    ApprovalStatus,
    CancelOutput,
    DiffOutput,
    ExecStatus,
    HealthOutput,
    LogEntry,
    ProjectInfo,
    ProjectsOutput,
    ResourceUsage,
    ResultOutput,
    StatusOutput,
    SubmitInput,
    SubmitOutput,
    TaskType,
    TaskView,
    TestOutput,
)
from .security.auth import Principal, authenticate
from .security.injection import build_prompt, scan
from .security.ratelimit import RateLimiter
from .security.redact import redact, sanitize

log = logging.getLogger("agmcp")


class GatewayService:
    def __init__(self, cfg: GatewayConfig, adapter: Adapter | None = None):
        self.cfg = cfg
        data = Path(cfg.server.data_dir).resolve()
        data.mkdir(parents=True, exist_ok=True)
        self.store = Store(data / "gateway.db")
        self.audit_file = data / "audit.jsonl" if cfg.server.audit_jsonl else None
        self.adapter = adapter or make_adapter(cfg)
        self.worktrees = WorktreeManager(data)
        self.locks = ProjectLocks(data)
        self.ratelimiter = RateLimiter()
        self._queue: asyncio.PriorityQueue[tuple[int, float, str]] | None = None
        self._workers: list[asyncio.Task] = []
        self._cancel: dict[str, asyncio.Event] = {}
        self._running: set[str] = set()
        self._started = False
        self._stopping = False

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stopping = False
        self._queue = asyncio.PriorityQueue()
        # Crash recovery: anything left running by a previous process is failed, queued work is re-enqueued.
        for t in self.store.list_tasks(status="running", limit=10_000):
            self.store.update_task(t["id"], status="failed", error_code="INTERNAL",
                                   error_message="gateway restarted while task was running", finished_at=now_iso())
        for t in self.store.list_tasks(status="queued", limit=10_000):
            self._enqueue(t)
        for i in range(max(1, self.cfg.runtime.max_parallel_tasks)):
            self._workers.append(asyncio.create_task(self._worker(i)))

    async def stop(self) -> None:
        # A cancellation can be swallowed by asyncio.wait_for inside a runtime adapter when the
        # inner await completes at the same moment, so workers also check the _stopping flag.
        self._stopping = True
        for ev in list(self._cancel.values()):
            ev.set()
        for w in self._workers:
            w.cancel()
        if self._workers:
            _, pending = await asyncio.wait(self._workers, timeout=15)
            for w in pending:
                w.cancel()
            if pending:
                await asyncio.wait(pending, timeout=5)
        self._workers.clear()
        self._started = False

    # ------------------------------------------------------------ auth helpers
    def authenticate(self, token: str | None, action: str) -> Principal:
        try:
            p = authenticate(self.cfg, token)
        except GatewayError as e:
            self._audit("anonymous", action, "denied", detail={"code": e.code})
            raise
        try:
            self.ratelimiter.check(p.id, p.agent.rate_limit_per_minute)
        except GatewayError as e:
            self._audit(p.id, action, "denied", detail={"code": e.code})
            raise
        return p

    def _audit(self, actor: str, action: str, outcome: str, **kw: Any) -> None:
        if "detail" in kw and kw["detail"]:
            kw["detail"] = json.loads(redact(json.dumps(kw["detail"], ensure_ascii=False)))
        entry = self.store.audit(actor, action, outcome, **kw)
        if self.audit_file:
            with open(self.audit_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _project_for(self, p: Principal, project_id: str):
        proj = self.cfg.project(project_id)
        if proj is None or not p.can_use_project(project_id):
            raise GatewayError("PROJECT_NOT_ALLOWED", f"project '{project_id}' is not available to agent '{p.id}'")
        return proj

    def _task_for(self, p: Principal, task_id: str) -> dict[str, Any]:
        t = self.store.get_task(task_id)
        if t is None:
            raise GatewayError("NOT_FOUND", f"task '{task_id}' not found")
        if t["requesting_agent"] != p.id and "tasks:read_all" not in p.agent.scopes:
            raise GatewayError("NOT_FOUND", f"task '{task_id}' not found")
        if not p.can_use_project(t["project_id"]) and "tasks:read_all" not in p.agent.scopes:
            raise GatewayError("NOT_FOUND", f"task '{task_id}' not found")
        return t

    @staticmethod
    def view(t: dict[str, Any]) -> TaskView:
        usage = ResourceUsage(**{k: v for k, v in (t.get("usage") or {}).items() if k in ResourceUsage.model_fields})
        return TaskView(
            task_id=t["id"], requesting_agent=t["requesting_agent"], project_id=t["project_id"],
            task_type=t["task_type"], priority=t["priority"], execution_status=t["status"],
            approval_status=t["approval_status"], approval_reasons=t.get("approval_reasons") or [],
            git_branch=t.get("git_branch"), base_commit=t.get("base_commit"), head_commit=t.get("head_commit"),
            adapter=t["adapter"], conversation_id=t.get("conversation_id"), parent_task_id=t.get("parent_task_id"),
            call_depth=t.get("call_depth", 0), caller_chain=t.get("caller_chain") or [], flags=t.get("flags") or [],
            resource_usage=usage, error_code=t.get("error_code"), error_message=t.get("error_message"),
            created_at=t["created_at"], started_at=t.get("started_at"), finished_at=t.get("finished_at"),
        )

    # ------------------------------------------------------------ tools
    async def health(self, p: Principal) -> HealthOutput:
        p.require("health:read")
        h = await self.adapter.health()
        self._audit(p.id, "health", "ok")
        return HealthOutput(
            gateway_version=__version__, adapter=self.adapter.name, runtime_available=h.available,
            runtime_version=h.version, runtime_detail=h.detail, agent_id=p.id,
            queue_depth=self._queue.qsize() if self._queue else 0, running=len(self._running),
        )

    async def projects(self, p: Principal) -> ProjectsOutput:
        p.require("projects:read")
        out = [
            ProjectInfo(project_id=pr.id, description=pr.description, base_branch=pr.base_branch,
                        test_suites=sorted(pr.test_commands), allow_deploy=pr.allow_deploy)
            for pr in self.cfg.projects if p.can_use_project(pr.id)
        ]
        self._audit(p.id, "projects", "ok")
        return ProjectsOutput(projects=out)

    async def submit(self, p: Principal, inp: SubmitInput, *, header_chain: list[str] | None = None,
                     action: str = "submit") -> SubmitOutput:
        p.require("tasks:plan" if inp.task_type == TaskType.plan else "tasks:submit")
        try:
            return self._submit(p, inp, header_chain or [], action)
        except GatewayError as e:
            self._audit(p.id, action, "denied", project_id=inp.project_id, detail={"code": e.code, "message": e.message})
            raise

    def _submit(self, p: Principal, inp: SubmitInput, header_chain: list[str], action: str) -> SubmitOutput:
        cfg = self.cfg
        proj = self._project_for(p, inp.project_id)
        if len(inp.prompt) > cfg.limits.max_prompt_chars:
            raise GatewayError("INVALID_ARGUMENT", f"prompt exceeds {cfg.limits.max_prompt_chars} chars")

        # --- recursion / caller-chain limits
        chain = [c for c in (header_chain + inp.caller_chain) if c]
        depth = len(chain)
        if inp.parent_task_id:
            parent = self.store.get_task(inp.parent_task_id)
            if parent is None:
                raise GatewayError("INVALID_ARGUMENT", "parent_task_id not found")
            chain = (parent.get("caller_chain") or []) + [parent["requesting_agent"]] + chain
            depth = max(depth, parent.get("call_depth", 0) + 1)
        if p.id in chain:
            raise GatewayError("RECURSION_LIMIT", f"cycle: agent '{p.id}' already in caller chain {chain}")
        if depth > cfg.limits.max_call_depth:
            raise GatewayError("RECURSION_LIMIT", f"call depth {depth} exceeds max {cfg.limits.max_call_depth}")

        # --- budgets
        a = p.agent
        used = self.store.budget_get(p.id)
        if used["tasks"] >= a.max_tasks_per_day:
            raise GatewayError("BUDGET_EXCEEDED", f"daily task budget {a.max_tasks_per_day} reached")
        if used["tokens"] >= a.max_tokens_per_day:
            raise GatewayError("BUDGET_EXCEEDED", f"daily token budget {a.max_tokens_per_day} reached")
        if self.store.count_active(p.id) >= a.max_concurrent_tasks:
            raise GatewayError("BUDGET_EXCEEDED", f"max concurrent tasks {a.max_concurrent_tasks} reached")
        timeout = min(inp.timeout_s or cfg.runtime.default_timeout_s, a.max_task_timeout_s)

        # --- session resume must belong to the same agent
        if inp.conversation_id:
            own = [t for t in self.store.list_tasks(agent=p.id, limit=1000) if t.get("conversation_id") == inp.conversation_id]
            if not own:
                raise GatewayError("FORBIDDEN", "conversation_id does not belong to a task of this agent")

        # --- human-in-the-loop policy
        flags = scan(inp.prompt)
        reasons: list[str] = []
        if inp.task_type == TaskType.deploy:
            if not proj.allow_deploy:
                raise GatewayError("FORBIDDEN", f"project '{proj.id}' does not allow deploy tasks")
        if inp.task_type.value in cfg.approval.require_for_task_types:
            reasons.append(f"task_type '{inp.task_type.value}' requires approval")
        if inp.destructive:
            flags.append("declared_destructive")
            reasons.append("caller declared the task destructive")
        if cfg.approval.require_on_destructive_keywords and "destructive_intent" in flags:
            reasons.append("destructive intent detected in prompt")
        if cfg.approval.require_on_injection_suspect and "injection_suspect" in flags:
            reasons.append("possible prompt injection detected in prompt")
        needs_approval = bool(reasons)

        task_id = str(uuid.uuid4())
        row = {
            "id": task_id, "requesting_agent": p.id, "project_id": proj.id, "task_type": inp.task_type.value,
            "priority": inp.priority, "prompt": inp.prompt,
            "status": (ExecStatus.pending_approval if needs_approval else ExecStatus.queued).value,
            "approval_status": (ApprovalStatus.pending if needs_approval else ApprovalStatus.not_required).value,
            "approval_reasons": reasons, "adapter": self.adapter.name, "conversation_id": inp.conversation_id,
            "parent_task_id": inp.parent_task_id, "call_depth": depth, "caller_chain": chain, "flags": sorted(set(flags)),
            "timeout_s": timeout, "usage": {}, "created_at": now_iso(),
        }
        self.store.insert_task(row)
        self.store.budget_add(p.id, tasks=1)
        self.store.add_log(task_id, "info", "gateway", f"submitted by {p.id} type={inp.task_type.value} priority={inp.priority}")
        self._audit(p.id, action, "accepted", project_id=proj.id, task_id=task_id,
                    detail={"task_type": inp.task_type.value, "needs_approval": needs_approval, "flags": row["flags"], "depth": depth})
        if needs_approval:
            msg = "Task is waiting for human approval: " + "; ".join(reasons)
        else:
            self._enqueue(self.store.get_task(task_id))
            msg = "Task queued."
        return SubmitOutput(task=self.view(self.store.get_task(task_id)), message=msg)

    async def status(self, p: Principal, task_id: str) -> StatusOutput:
        p.require("tasks:read")
        t = self._task_for(p, task_id)
        self._audit(p.id, "status", "ok", project_id=t["project_id"], task_id=task_id)
        return StatusOutput(task=self.view(t))

    async def result(self, p: Principal, task_id: str, log_tail: int = 100) -> ResultOutput:
        p.require("tasks:read")
        t = self._task_for(p, task_id)
        n = min(log_tail, self.cfg.limits.max_log_lines_returned)
        logs = [LogEntry(**r) for r in self.store.tail_logs(task_id, n)] if n else []
        self._audit(p.id, "result", "ok", project_id=t["project_id"], task_id=task_id)
        return ResultOutput(task=self.view(t), response=t.get("response"), structured_output=t.get("structured_output"), logs=logs)

    async def cancel(self, p: Principal, task_id: str, reason: str = "") -> CancelOutput:
        p.require("tasks:cancel")
        t = self._task_for(p, task_id)
        if t["requesting_agent"] != p.id and not p.is_human:
            raise GatewayError("FORBIDDEN", "only the requesting agent or a human operator can cancel this task")
        st = ExecStatus(t["status"])
        if st in TERMINAL:
            raise GatewayError("INVALID_STATE", f"task already {st.value}")
        if st in (ExecStatus.queued, ExecStatus.pending_approval):
            self.store.update_task(task_id, status=ExecStatus.cancelled.value, finished_at=now_iso(),
                                   error_code=None, error_message=f"cancelled by {p.id}: {reason}"[:500])
            msg = "Task cancelled before execution."
        else:
            ev = self._cancel.get(task_id)
            if ev:
                ev.set()
            msg = "Cancellation requested; the runtime is being interrupted."
        self.store.add_log(task_id, "info", "gateway", f"cancel requested by {p.id}: {sanitize(reason, 500)}")
        self._audit(p.id, "cancel", "ok", project_id=t["project_id"], task_id=task_id, detail={"reason": reason})
        return CancelOutput(task=self.view(self.store.get_task(task_id)), message=msg)

    async def diff(self, p: Principal, task_id: str, max_chars: int = 50_000) -> DiffOutput:
        p.require("tasks:diff")
        t = self._task_for(p, task_id)
        if not t.get("worktree_path") or not t.get("base_commit"):
            raise GatewayError("INVALID_STATE", "task has no worktree yet")
        wt = Path(t["worktree_path"])
        if not wt.exists():
            raise GatewayError("INVALID_STATE", "worktree was removed")
        text, files = await asyncio.to_thread(self.worktrees.diff, wt, t["base_commit"])
        clean = sanitize(text, 10**9)
        truncated = len(clean) > max_chars
        self._audit(p.id, "diff", "ok", project_id=t["project_id"], task_id=task_id)
        return DiffOutput(task_id=task_id, git_branch=t.get("git_branch"), base_commit=t["base_commit"],
                          head_commit=t.get("head_commit"), files_changed=files,
                          diff=clean[:max_chars], truncated=truncated)

    async def run_tests(self, p: Principal, task_id: str, suite: str) -> TestOutput:
        p.require("tasks:test")
        t = self._task_for(p, task_id)
        proj = self._project_for(p, t["project_id"])
        argv = proj.test_commands.get(suite)
        if argv is None:
            raise GatewayError("INVALID_ARGUMENT", f"unknown test suite '{suite}'", {"available": sorted(proj.test_commands)})
        if ExecStatus(t["status"]) in (ExecStatus.running, ExecStatus.queued, ExecStatus.pending_approval):
            raise GatewayError("INVALID_STATE", "task is not finished yet")
        if not t.get("worktree_path") or not Path(t["worktree_path"]).exists():
            raise GatewayError("INVALID_STATE", "task has no worktree")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL")}
        env["AGMCP_TASK_ID"] = task_id
        start = time.monotonic()
        self._audit(p.id, "test", "started", project_id=proj.id, task_id=task_id, detail={"suite": suite, "argv": argv})
        async with self.locks.hold(f"test-{proj.id}-{task_id}"):
            def _run() -> tuple[int | None, str, bool]:
                try:
                    r = subprocess.run(argv, cwd=t["worktree_path"], env=env, capture_output=True, text=True,
                                       timeout=self.cfg.limits.test_timeout_s, stdin=subprocess.DEVNULL)
                    return r.returncode, (r.stdout + r.stderr), False
                except subprocess.TimeoutExpired as e:
                    out = (e.stdout or "") if isinstance(e.stdout, str) else (e.stdout or b"").decode(errors="replace")
                    return None, out, True
                except FileNotFoundError:
                    return 127, f"command not found: {argv[0]}", False
            code, out, timed_out = await asyncio.to_thread(_run)
        dur = round(time.monotonic() - start, 3)
        passed = code == 0 and not timed_out
        self.store.add_log(task_id, "info" if passed else "warn", "test", f"suite={suite} exit={code} timed_out={timed_out} {dur}s")
        self._audit(p.id, "test", "passed" if passed else "failed", project_id=proj.id, task_id=task_id,
                    detail={"suite": suite, "exit_code": code})
        return TestOutput(task_id=task_id, suite=suite, command=argv, exit_code=code, passed=passed,
                          timed_out=timed_out, duration_seconds=dur, output=sanitize(out, self.cfg.limits.max_output_chars))

    async def decide(self, p: Principal, task_id: str, decision: str, comment: str = "") -> TaskView:
        p.require("approvals:decide")
        if not p.is_human:
            raise GatewayError("FORBIDDEN", "approvals can only be decided by a human operator")
        t = self.store.get_task(task_id)
        if t is None:
            raise GatewayError("NOT_FOUND", "task not found")
        if t["approval_status"] != ApprovalStatus.pending.value or t["status"] != ExecStatus.pending_approval.value:
            raise GatewayError("INVALID_STATE", "task is not waiting for approval")
        if t["requesting_agent"] == p.id:
            raise GatewayError("FORBIDDEN", "a principal cannot approve its own task")
        if decision == "approve":
            self.store.update_task(task_id, approval_status=ApprovalStatus.approved.value, approved_by=p.id,
                                   status=ExecStatus.queued.value)
            self._enqueue(self.store.get_task(task_id))
        else:
            self.store.update_task(task_id, approval_status=ApprovalStatus.rejected.value, approved_by=p.id,
                                   status=ExecStatus.rejected.value, finished_at=now_iso(),
                                   error_message=f"rejected by {p.id}: {comment}"[:500])
        self.store.add_log(task_id, "info", "approval", f"{decision} by {p.id}: {sanitize(comment, 500)}")
        self._audit(p.id, f"approval.{decision}", "ok", project_id=t["project_id"], task_id=task_id, detail={"comment": comment})
        return self.view(self.store.get_task(task_id))

    async def list_tasks(self, p: Principal, status: str | None = None, limit: int = 50) -> list[TaskView]:
        p.require("tasks:read")
        agent = None if "tasks:read_all" in p.agent.scopes else p.id
        return [self.view(t) for t in self.store.list_tasks(status=status, agent=agent, limit=min(limit, 500))]

    async def audit_log(self, p: Principal, limit: int = 200) -> dict[str, Any]:
        p.require("audit:read")
        ok, n = self.store.verify_audit_chain()
        return {"chain_valid": ok, "entries_checked": n, "entries": self.store.audit_entries(min(limit, 1000))}

    # ------------------------------------------------------------ execution
    def _enqueue(self, t: dict[str, Any] | None) -> None:
        if t is None or self._queue is None:
            return
        self._queue.put_nowait((t["priority"], time.monotonic(), t["id"]))

    async def _worker(self, idx: int) -> None:
        assert self._queue is not None
        while not self._stopping:
            _, _, task_id = await self._queue.get()
            try:
                await self._execute(task_id)
            except asyncio.CancelledError:
                raise
            except GatewayError as e:
                self.store.update_task(task_id, status=ExecStatus.failed.value, error_code=e.code,
                                       error_message=e.message, finished_at=now_iso())
                self.store.add_log(task_id, "error", "gateway", f"{e.code}: {e.message}")
            except Exception:  # noqa: BLE001
                log.exception("task %s crashed", task_id)
                self.store.update_task(task_id, status=ExecStatus.failed.value, error_code="INTERNAL",
                                       error_message="internal gateway error", finished_at=now_iso())
            finally:
                self._queue.task_done()

    def _runtime_env(self) -> dict[str, str]:
        allowed = set(self.cfg.runtime.env_passthrough)
        return {k: v for k, v in os.environ.items() if k in allowed and not k.startswith("AGMCP_")}

    async def _execute(self, task_id: str) -> None:
        t = self.store.get_task(task_id)
        if t is None or t["status"] != ExecStatus.queued.value:
            return
        proj = self.cfg.project(t["project_id"])
        if proj is None:
            self.store.update_task(task_id, status=ExecStatus.failed.value, error_code="PROJECT_NOT_ALLOWED",
                                   error_message="project removed from config", finished_at=now_iso())
            return
        ttype = TaskType(t["task_type"])
        read_only = ttype in READ_ONLY_TYPES
        cancel = asyncio.Event()
        self._cancel[task_id] = cancel

        def emit(ev: RunEvent) -> None:
            self.store.add_log(task_id, ev.level, ev.kind, sanitize(ev.message, 4000))

        lock_cm = self.locks.hold(proj.id) if not read_only else _null_cm()
        if not read_only and self.locks.is_locked(proj.id):
            emit(RunEvent("gateway", f"waiting for exclusive lock on project '{proj.id}'"))
        try:
            async with lock_cm:
                t = self.store.get_task(task_id)
                if t is None or t["status"] != ExecStatus.queued.value:
                    return
                wt, branch, base = await asyncio.to_thread(self.worktrees.create, proj.path, proj.base_branch, proj.id, task_id)
                self.store.update_task(task_id, status=ExecStatus.running.value, started_at=now_iso(),
                                       worktree_path=str(wt), git_branch=branch, base_commit=base)
                self._running.add(task_id)
                emit(RunEvent("gateway", f"worktree {wt} on branch {branch} from {base[:12]}"))
                mode = "plan" if ttype == TaskType.plan else "review" if ttype == TaskType.review else "edit"
                prompt = build_prompt(task_id=task_id, agent_id=t["requesting_agent"], task_type=ttype.value,
                                      project_id=proj.id, request=t["prompt"], mode=mode)
                req = RunRequest(task_id=task_id, prompt=prompt, cwd=wt, mode=mode, timeout_s=t["timeout_s"],
                                 env=self._runtime_env(), model=self.cfg.runtime.model, conversation_id=t.get("conversation_id"))
                started = time.monotonic()
                res = await self.adapter.run(req, emit, cancel)
                usage = dict(res.usage)
                usage["duration_seconds"] = round(time.monotonic() - started, 3)
                if read_only:
                    # Discard any accidental file changes from plan/review runs.
                    await asyncio.to_thread(_git_reset, wt)
                head = await asyncio.to_thread(self.worktrees.commit_all, wt, f"agmcp: {ttype.value} task {task_id}")
                status_map = {"succeeded": ExecStatus.succeeded, "failed": ExecStatus.failed,
                              "cancelled": ExecStatus.cancelled, "timed_out": ExecStatus.timed_out,
                              "auth_required": ExecStatus.failed}
                code = {"failed": "INTERNAL", "timed_out": "TIMEOUT", "auth_required": "RUNTIME_UNAVAILABLE"}.get(res.status)
                if res.status == "failed":
                    code = "RUNTIME_UNAVAILABLE" if res.error and "not installed" in res.error else "INTERNAL"
                self.store.update_task(
                    task_id, status=status_map[res.status].value, head_commit=head, response=res.response or None,
                    structured_output=res.structured_output, conversation_id=res.conversation_id or t.get("conversation_id"),
                    usage=usage, error_code=code, error_message=res.error, finished_at=now_iso(),
                )
                self.store.budget_add(t["requesting_agent"], tokens=int(usage.get("total_tokens") or 0))
                emit(RunEvent("gateway", f"finished status={res.status} head={head[:12]}"))
                self._audit("gateway", "execute", res.status, project_id=proj.id, task_id=task_id,
                            detail={"usage": usage, "head": head})
        finally:
            self._running.discard(task_id)
            self._cancel.pop(task_id, None)


class _null_cm:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


def _git_reset(wt: Path) -> None:
    subprocess.run(["git", "checkout", "--", "."], cwd=wt, capture_output=True, timeout=60)
    subprocess.run(["git", "clean", "-fdq"], cwd=wt, capture_output=True, timeout=60)
