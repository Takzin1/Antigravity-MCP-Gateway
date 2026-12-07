"""Gateway error catalogue. Every tool / REST error maps to exactly one code."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# code -> (http status, description)
ERROR_CODES: dict[str, tuple[int, str]] = {
    "UNAUTHENTICATED": (401, "Missing or invalid bearer token."),
    "FORBIDDEN": (403, "The agent lacks the required scope or the action is not allowed for this agent."),
    "PROJECT_NOT_ALLOWED": (403, "The project is not configured or not in the agent's allowlist."),
    "NOT_FOUND": (404, "Task (or other resource) does not exist or is not visible to this agent."),
    "INVALID_ARGUMENT": (422, "Input failed validation (schema, size limit, unknown test suite, ...)."),
    "INVALID_STATE": (409, "The task is not in a state that allows this operation."),
    "RATE_LIMITED": (429, "Per-agent request rate limit exceeded. Retry after `retry_after_s`."),
    "BUDGET_EXCEEDED": (429, "Per-agent daily task/token budget or concurrency limit exceeded."),
    "RECURSION_LIMIT": (409, "Caller chain too deep or contains a cycle."),
    "APPROVAL_REQUIRED": (409, "The operation needs a human approval first."),
    "RUNTIME_UNAVAILABLE": (503, "The Antigravity runtime is not installed, not signed in, or failed to start."),
    "TIMEOUT": (504, "The operation exceeded its time limit."),
    "INTERNAL": (500, "Unexpected gateway error (details are in the server log, not returned)."),
}


@dataclass
class GatewayError(Exception):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.code not in ERROR_CODES:
            raise ValueError(f"unknown error code {self.code}")
        super().__init__(f"{self.code}: {self.message}")

    @property
    def http_status(self) -> int:
        return ERROR_CODES[self.code][0]

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)
