from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from antigravity_gateway.config import GatewayConfig
from antigravity_gateway.security.auth import hash_token

TOKENS = {
    "claude-code": "agmcp_test_claude_code_token_0123456789",
    "codex": "agmcp_test_codex_token_0123456789abcdef",
    "reader": "agmcp_test_reader_token_0123456789abcdef",
    "operator": "agmcp_test_operator_token_0123456789abc",
}


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True, env=env)
    (path / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (path / "test_app.py").write_text("from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True, env=env)
    return path


def make_cfg(tmp_path: Path, **runtime) -> GatewayConfig:
    repo = make_repo(tmp_path / "repo")
    other = make_repo(tmp_path / "other")
    import sys

    return GatewayConfig.model_validate({
        "server": {"data_dir": str(tmp_path / "data"), "audit_jsonl": True},
        "runtime": {"adapter": "fake", "fake_delay_s": 0.1, "max_parallel_tasks": 2, **runtime},
        "limits": {"max_call_depth": 2, "max_prompt_chars": 5000},
        "projects": [
            {"id": "demo", "path": str(repo), "base_branch": "main", "description": "demo repo",
             "test_commands": {"unit": [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                               "fail": [sys.executable, "-c", "import sys; sys.exit(3)"]}},
            {"id": "other", "path": str(other), "base_branch": "main"},
        ],
        "agents": [
            {"id": "claude-code", "token_sha256": hash_token(TOKENS["claude-code"]), "projects": ["demo"],
             "rate_limit_per_minute": 1000, "max_concurrent_tasks": 3, "max_tasks_per_day": 20},
            {"id": "codex", "token_sha256": hash_token(TOKENS["codex"]), "projects": ["demo", "other"],
             "rate_limit_per_minute": 3, "max_tasks_per_day": 2, "max_concurrent_tasks": 5},
            {"id": "reader", "token_sha256": hash_token(TOKENS["reader"]), "projects": ["demo"],
             "scopes": ["health:read", "projects:read", "tasks:read"]},
            {"id": "operator", "kind": "human", "token_sha256": hash_token(TOKENS["operator"]), "projects": ["*"],
             "scopes": ["health:read", "projects:read", "tasks:read", "tasks:read_all", "tasks:cancel", "approvals:decide", "audit:read"],
             "rate_limit_per_minute": 1000},
        ],
    })


@pytest.fixture
def cfg(tmp_path):
    return make_cfg(tmp_path)
