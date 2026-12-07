"""Git worktree isolation and per-project exclusive locks.

Only fixed git argv templates are executed (never a shell, never agent-supplied
commands). Each task gets its own worktree on branch ``agmcp/<task_id>`` created
from the project's base branch; the main checkout is never modified.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import re
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from .errors import GatewayError

_GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "Antigravity MCP Gateway",
    "GIT_AUTHOR_EMAIL": "gateway@localhost",
    "GIT_COMMITTER_NAME": "Antigravity MCP Gateway",
    "GIT_COMMITTER_EMAIL": "gateway@localhost",
}
_TASK_ID = re.compile(r"^[a-z0-9-]{8,64}$")


def _git(args: list[str], cwd: str | Path, timeout: int = 120) -> str:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL")}
    env.update(_GIT_ENV)
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise GatewayError("INTERNAL", f"git {args[0]} failed", {"stderr": p.stderr[-2000:]})
    return p.stdout


class WorktreeManager:
    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir).resolve() / "worktrees"
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, project_id: str, task_id: str) -> Path:
        if not _TASK_ID.match(task_id):
            raise GatewayError("INVALID_ARGUMENT", "bad task id")
        return self.root / project_id / task_id

    def create(self, repo: str | Path, base_branch: str, project_id: str, task_id: str) -> tuple[Path, str, str]:
        repo = Path(repo).resolve()
        if not (repo / ".git").exists():
            raise GatewayError("INVALID_ARGUMENT", f"project path is not a git repository: {repo}")
        branch = f"agmcp/{task_id}"
        base = _git(["rev-parse", "--verify", f"{base_branch}^{{commit}}"], repo).strip()
        wt = self.path_for(project_id, task_id)
        wt.parent.mkdir(parents=True, exist_ok=True)
        _git(["worktree", "add", "-b", branch, str(wt), base], repo)
        return wt, branch, base

    def commit_all(self, wt: Path, message: str) -> str:
        _git(["add", "-A"], wt)
        status = _git(["status", "--porcelain"], wt)
        if status.strip():
            _git(["commit", "--no-verify", "-q", "-m", message], wt)
        return _git(["rev-parse", "HEAD"], wt).strip()

    def diff(self, wt: Path, base: str) -> tuple[str, list[str]]:
        files = [f for f in _git(["diff", "--name-only", base, "HEAD"], wt).splitlines() if f]
        return _git(["diff", "--no-color", "--no-ext-diff", base, "HEAD"], wt), files

    def remove(self, repo: str | Path, wt: Path) -> None:
        try:
            _git(["worktree", "remove", "--force", str(wt)], repo)
        except GatewayError:
            pass


class ProjectLocks:
    """Exclusive per-project lock for write tasks.

    asyncio.Lock serializes inside one gateway process; an fcntl lock file
    serializes across processes sharing the same data_dir (e.g. two replicas).
    """

    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir).resolve() / "locks"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}

    def is_locked(self, project_id: str) -> bool:
        lk = self._locks.get(project_id)
        return bool(lk and lk.locked())

    @asynccontextmanager
    async def hold(self, project_id: str) -> AsyncIterator[None]:
        lk = self._locks.setdefault(project_id, asyncio.Lock())
        async with lk:
            fd = os.open(self.dir / f"{project_id}.lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        await asyncio.sleep(0.2)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
