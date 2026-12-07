"""Gateway configuration (TOML file + environment overrides).

Secrets are never stored in the config file in plaintext: agent tokens are
stored as SHA-256 hashes (``token_sha256``). The plaintext token is only known
to the agent that presents it.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")

ALL_SCOPES = {
    "health:read",
    "projects:read",
    "tasks:submit",
    "tasks:plan",
    "tasks:read",
    "tasks:read_all",
    "tasks:test",
    "tasks:diff",
    "tasks:cancel",
    "approvals:decide",
    "audit:read",
}

DEFAULT_AGENT_SCOPES = [
    "health:read",
    "projects:read",
    "tasks:submit",
    "tasks:plan",
    "tasks:read",
    "tasks:test",
    "tasks:diff",
    "tasks:cancel",
]


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: str = "./data"
    # Host header values accepted by the MCP transport (DNS-rebinding protection).
    allowed_hosts: list[str] = Field(default_factory=lambda: ["127.0.0.1:*", "localhost:*"])
    allowed_origins: list[str] = Field(default_factory=list)
    audit_jsonl: bool = True


class RuntimeConfig(BaseModel):
    adapter: Literal["cli", "acp", "sdk", "fake"] = "cli"
    agy_path: str = "agy"
    default_timeout_s: int = 1800
    max_parallel_tasks: int = 2
    # The gateway refuses to pass --dangerously-skip-permissions unless this is true.
    allow_dangerously_skip_permissions: bool = False
    sandbox: bool = True
    # agy --mode for write tasks (plan/review tasks always use "plan"). Valid in agy 1.5.25: accept-edits, auto, plan.
    edit_mode: Literal["accept-edits", "auto"] = "accept-edits"
    model: str | None = None
    # Environment variable names passed through to the Antigravity runtime.
    # Everything else (including AGMCP_* gateway secrets) is stripped.
    env_passthrough: list[str] = Field(
        default_factory=lambda: ["PATH", "HOME", "LANG", "LC_ALL", "TERM", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "GEMINI_API_KEY"]
    )
    fake_delay_s: float = 0.2


class LimitsConfig(BaseModel):
    max_call_depth: int = 2
    max_prompt_chars: int = 20_000
    max_output_chars: int = 100_000
    max_log_lines_returned: int = 500
    test_timeout_s: int = 900


class ApprovalConfig(BaseModel):
    require_for_task_types: list[str] = Field(default_factory=lambda: ["deploy"])
    require_on_destructive_keywords: bool = True
    require_on_injection_suspect: bool = True


class ProjectConfig(BaseModel):
    id: str
    path: str
    base_branch: str = "main"
    allow_deploy: bool = False
    # Fixed command templates (argv lists). Agents pick a suite name, never a command.
    test_commands: dict[str, list[str]] = Field(default_factory=dict)
    description: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"invalid project id {v!r}")
        return v

    @field_validator("test_commands")
    @classmethod
    def _tc(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for name, argv in v.items():
            if not ID_RE.match(name):
                raise ValueError(f"invalid test suite name {name!r}")
            if not argv or not all(isinstance(a, str) and a for a in argv):
                raise ValueError(f"test command {name!r} must be a non-empty argv list")
        return v


class AgentConfig(BaseModel):
    id: str
    kind: Literal["agent", "human"] = "agent"
    token_sha256: str
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_AGENT_SCOPES))
    projects: list[str] = Field(default_factory=list)  # ["*"] = all configured projects
    rate_limit_per_minute: int = 60
    max_tasks_per_day: int = 50
    max_concurrent_tasks: int = 2
    max_tokens_per_day: int = 5_000_000
    max_task_timeout_s: int = 3600
    description: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError(f"invalid agent id {v!r}")
        return v

    @field_validator("token_sha256")
    @classmethod
    def _hash(cls, v: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", v):
            raise ValueError("token_sha256 must be a 64-char lowercase hex SHA-256 digest")
        return v

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: list[str]) -> list[str]:
        bad = set(v) - ALL_SCOPES
        if bad:
            raise ValueError(f"unknown scopes: {sorted(bad)}")
        return v

    @model_validator(mode="after")
    def _human_only(self) -> "AgentConfig":
        if "approvals:decide" in self.scopes and self.kind != "human":
            raise ValueError(f"agent {self.id!r}: approvals:decide may only be granted to kind='human'")
        return self


class GatewayConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    approval: ApprovalConfig = Field(default_factory=ApprovalConfig)
    projects: list[ProjectConfig] = Field(default_factory=list)
    agents: list[AgentConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique(self) -> "GatewayConfig":
        for label, items in (("project", self.projects), ("agent", self.agents)):
            ids = [i.id for i in items]
            if len(ids) != len(set(ids)):
                raise ValueError(f"duplicate {label} ids")
        hashes = [a.token_sha256 for a in self.agents]
        if len(hashes) != len(set(hashes)):
            raise ValueError("two agents share the same token")
        known = {p.id for p in self.projects}
        for a in self.agents:
            for p in a.projects:
                if p != "*" and p not in known:
                    raise ValueError(f"agent {a.id!r} references unknown project {p!r}")
        return self

    def project(self, project_id: str) -> ProjectConfig | None:
        return next((p for p in self.projects if p.id == project_id), None)

    def agent(self, agent_id: str) -> AgentConfig | None:
        return next((a for a in self.agents if a.id == agent_id), None)


def load_config(path: str | os.PathLike[str] | None = None) -> GatewayConfig:
    """Load config from ``path`` or ``$AGMCP_CONFIG``; apply env overrides."""
    path = path or os.environ.get("AGMCP_CONFIG")
    data: dict = {}
    if path:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    cfg = GatewayConfig.model_validate(data)
    if v := os.environ.get("AGMCP_HOST"):
        cfg.server.host = v
    if v := os.environ.get("AGMCP_PORT"):
        cfg.server.port = int(v)
    if v := os.environ.get("AGMCP_DATA_DIR"):
        cfg.server.data_dir = v
    if v := os.environ.get("AGMCP_ADAPTER"):
        cfg.runtime.adapter = v  # type: ignore[assignment]
    if v := os.environ.get("AGMCP_AGY_PATH"):
        cfg.runtime.agy_path = v
    if v := os.environ.get("AGMCP_ALLOWED_HOSTS"):
        cfg.server.allowed_hosts = [h.strip() for h in v.split(",") if h.strip()]
    Path(cfg.server.data_dir).mkdir(parents=True, exist_ok=True)
    return cfg
