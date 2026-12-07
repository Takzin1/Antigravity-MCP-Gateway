"""Bearer-token authentication and per-agent authorization."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from ..config import AgentConfig, GatewayConfig
from ..errors import GatewayError


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return "agmcp_" + secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Principal:
    agent: AgentConfig

    @property
    def id(self) -> str:
        return self.agent.id

    @property
    def is_human(self) -> bool:
        return self.agent.kind == "human"

    def require(self, scope: str) -> None:
        if scope not in self.agent.scopes:
            raise GatewayError("FORBIDDEN", f"agent '{self.id}' lacks scope '{scope}'")

    def can_use_project(self, project_id: str) -> bool:
        return "*" in self.agent.projects or project_id in self.agent.projects


def parse_bearer(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return None
    return parts[1].strip()


def authenticate(cfg: GatewayConfig, token: str | None) -> Principal:
    if not token:
        raise GatewayError("UNAUTHENTICATED", "missing bearer token")
    digest = hash_token(token)
    match: AgentConfig | None = None
    # Constant-time comparison against every configured hash (no early exit).
    for a in cfg.agents:
        if hmac.compare_digest(a.token_sha256, digest):
            match = a
    if match is None:
        raise GatewayError("UNAUTHENTICATED", "invalid bearer token")
    return Principal(match)
