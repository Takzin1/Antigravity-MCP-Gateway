#!/usr/bin/env python3
"""Run ONE task through the gateway with the real Antigravity CLI adapter (adapter=cli or acp)
and print the outcome. Without a signed-in CLI the expected outcome is
error_code=RUNTIME_UNAVAILABLE (auth required). Usage:

    python scripts/real_agy_probe.py [cli|acp]
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from antigravity_gateway.config import GatewayConfig  # noqa: E402
from antigravity_gateway.models import SubmitInput, TaskType  # noqa: E402
from antigravity_gateway.security.auth import hash_token  # noqa: E402
from antigravity_gateway.service import GatewayService  # noqa: E402


async def main(adapter: str) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="agmcp-real-"))
    repo = tmp / "demo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "p", "GIT_AUTHOR_EMAIL": "p@p", "GIT_COMMITTER_NAME": "p", "GIT_COMMITTER_EMAIL": "p@p"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, env=env)
    (repo / "README.md").write_text("demo\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True, env=env)
    cfg = GatewayConfig.model_validate({
        "server": {"data_dir": str(tmp / "data")},
        "runtime": {"adapter": adapter, "agy_path": "agy", "default_timeout_s": 120},
        "projects": [{"id": "demo", "path": str(repo)}],
        "agents": [{"id": "probe", "token_sha256": hash_token("agmcp_probe_token_for_local_check_only"), "projects": ["demo"]}],
    })
    svc = GatewayService(cfg)
    await svc.start()
    p = svc.authenticate("agmcp_probe_token_for_local_check_only", "probe")
    h = await svc.health(p)
    print(f"health: adapter={h.adapter} available={h.runtime_available} version={h.runtime_version} detail={h.runtime_detail}")
    out = await svc.submit(p, SubmitInput(project_id="demo", prompt="Summarize README.md in one sentence.", task_type=TaskType.plan))
    tid = out.task.task_id
    for _ in range(1800):
        t = (await svc.status(p, tid)).task
        if t.execution_status.value not in ("queued", "running"):
            break
        await asyncio.sleep(0.1)
    print(f"task {tid}: status={t.execution_status.value} error_code={t.error_code} error={t.error_message} "
          f"duration={t.resource_usage.duration_seconds}s")
    for line in (await svc.result(p, tid, 20)).logs:
        print(f"  log [{line.kind}] {line.message}")
    await svc.stop()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "cli"))
