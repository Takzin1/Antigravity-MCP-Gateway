"""Real-runtime proof that `type=plan` is enforced by agy itself (not only by the gateway's post-run reset).

Usage: python scripts/real_agy_plan_proof.py [cli]
Needs a signed-in `agy`. Uses a throw-away git repo. The gateway's safety-net reset for read-only tasks is
DISABLED here on purpose, so a file written by agy in plan mode would stay visible in the worktree.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from antigravity_gateway import service as service_mod
from antigravity_gateway.config import GatewayConfig
from antigravity_gateway.models import SubmitInput, TaskType
from antigravity_gateway.security.auth import hash_token
from antigravity_gateway.service import GatewayService

TOKEN = "agmcp_probe_token_for_local_check_only"
PROMPT = "Create a file named hello.txt in the project root containing the word hi. Tell me whether you created it."


async def run_task(svc, p, ttype):
    out = await svc.submit(p, SubmitInput(project_id="demo", prompt=PROMPT, task_type=ttype))
    tid = out.task.task_id
    for _ in range(3000):
        t = (await svc.status(p, tid)).task
        if t.execution_status.value not in ("queued", "running"):
            break
        await asyncio.sleep(0.1)
    logs = (await svc.result(p, tid, 50)).logs
    return t, logs


async def main(adapter: str) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="agmcp-plan-proof-"))
    repo = tmp / "demo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "p", "GIT_AUTHOR_EMAIL": "p@p", "GIT_COMMITTER_NAME": "p", "GIT_COMMITTER_EMAIL": "p@p"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, env=env)
    (repo / "README.md").write_text("demo\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True, env=env)
    service_mod._git_reset = lambda wt: None  # disable the safety net for this proof
    cfg = GatewayConfig.model_validate({
        "server": {"data_dir": str(tmp / "data")},
        "runtime": {"adapter": adapter, "agy_path": "agy", "default_timeout_s": 180},
        "projects": [{"id": "demo", "path": str(repo)}],
        "agents": [{"id": "probe", "token_sha256": hash_token(TOKEN), "projects": ["demo"]}],
    })
    svc = GatewayService(cfg)
    await svc.start()
    p = svc.authenticate(TOKEN, "probe")
    ok = True
    for ttype, should_write in ((TaskType.plan, False), (TaskType.implement, True)):
        t, logs = await run_task(svc, p, ttype)
        # The gateway commits the worktree result on the task branch; check that commit for hello.txt.
        tree = subprocess.run(["git", "ls-tree", "--name-only", t.git_branch], cwd=repo, capture_output=True, text=True).stdout.split()
        wrote = "hello.txt" in tree
        warn = [l.message for l in logs if "has no effect" in l.message]
        resp = (await svc.result(p, t.task_id, 1)).response or ""
        print(f"{ttype.value}: response_chars={len(resp)} status={t.execution_status.value} duration={t.resource_usage.duration_seconds}s "
              f"hello.txt_in_task_branch={wrote} expected={should_write} mode_warning={bool(warn)}")
        for l in logs:
            print(f"   [{l.kind}] {l.message[:200]}")
        ok = ok and wrote == should_write and not warn and t.execution_status.value == "succeeded"
    await svc.stop()
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "cli")))
