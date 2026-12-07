"""ASGI application: REST API (FastAPI) + MCP Streamable HTTP endpoint at /mcp."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.transport_security import TransportSecuritySettings

from . import __version__
from .config import GatewayConfig
from .errors import ERROR_CODES, GatewayError
from .mcp_server import CHAIN_HEADER, build_mcp
from .models import (
    ApprovalInput,
    CancelInput,
    CancelOutput,
    DiffOutput,
    HealthOutput,
    PlanInput,
    ProjectsOutput,
    ResultOutput,
    StatusOutput,
    SubmitInput,
    SubmitOutput,
    TaskType,
    TaskView,
    TestOutput,
)
from .security.auth import Principal, authenticate, parse_bearer
from .service import GatewayService

bearer = HTTPBearer(auto_error=False, description="Per-agent gateway token (agmcp_...)")


class McpAuthGate:
    """Pure-ASGI gate in front of /mcp: rejects requests without a valid token (401)
    before they reach the MCP transport. Tools re-authenticate and apply rate limits."""

    def __init__(self, app, cfg: GatewayConfig):
        self.app = app
        self.cfg = cfg

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            try:
                authenticate(self.cfg, parse_bearer(headers.get("authorization")))
            except GatewayError as e:
                body = e.to_json().encode()
                await send({"type": "http.response.start", "status": 401, "headers": [
                    (b"content-type", b"application/json"), (b"www-authenticate", b'Bearer realm="agmcp"'),
                    (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def create_app(cfg: GatewayConfig, service: GatewayService | None = None):
    service = service or GatewayService(cfg)
    mcp = build_mcp(service)
    tsec = TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=cfg.server.allowed_hosts,
                                     allowed_origins=cfg.server.allowed_origins)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=tsec, host=cfg.server.host)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await service.start()
        async with mcp.session_manager.run():
            yield
        await service.stop()

    api = FastAPI(
        title="Antigravity MCP Gateway",
        version=__version__,
        description=("REST API mirroring the MCP tools. Authenticate with `Authorization: Bearer <agent token>`. "
                     "Errors use `{error:{code,message,details}}`; codes: " + ", ".join(ERROR_CODES)),
        lifespan=lifespan,
    )
    api.state.service = service

    @api.exception_handler(GatewayError)
    async def _gw_err(_: Request, e: GatewayError):
        headers = {"WWW-Authenticate": 'Bearer realm="agmcp"'} if e.code == "UNAUTHENTICATED" else None
        if e.code == "RATE_LIMITED" and "retry_after_s" in e.details:
            headers = {"Retry-After": str(int(e.details["retry_after_s"]) + 1)}
        return JSONResponse(e.to_dict(), status_code=e.http_status, headers=headers)

    def principal_dep(action: str):
        def dep(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
            return service.authenticate(creds.credentials if creds else None, action)
        return dep

    def chain_dep(x_agmcp_caller_chain: str | None = Header(default=None, alias=CHAIN_HEADER)) -> list[str]:
        return [c.strip() for c in (x_agmcp_caller_chain or "").split(",") if c.strip()]

    err_responses: dict[int | str, dict[str, Any]] = {
        s: {"description": "; ".join(c for c, (st, _) in ERROR_CODES.items() if st == s)} for s in sorted({v[0] for v in ERROR_CODES.values()})
    }

    @api.get("/healthz", tags=["meta"], summary="Liveness (no auth, no details)")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/v1/health", response_model=HealthOutput, tags=["tools"], responses=err_responses)
    async def health(p: Principal = Depends(principal_dep("health"))):
        return await service.health(p)

    @api.get("/v1/projects", response_model=ProjectsOutput, tags=["tools"], responses=err_responses)
    async def projects(p: Principal = Depends(principal_dep("projects"))):
        return await service.projects(p)

    @api.post("/v1/tasks", response_model=SubmitOutput, status_code=202, tags=["tools"], responses=err_responses,
              summary="antigravity_submit")
    async def submit(body: SubmitInput, p: Principal = Depends(principal_dep("submit")), chain: list[str] = Depends(chain_dep)):
        return await service.submit(p, body, header_chain=chain)

    @api.post("/v1/plans", response_model=SubmitOutput, status_code=202, tags=["tools"], responses=err_responses,
              summary="antigravity_plan")
    async def plan(body: PlanInput, p: Principal = Depends(principal_dep("plan")), chain: list[str] = Depends(chain_dep)):
        return await service.submit(p, SubmitInput(**body.model_dump(), task_type=TaskType.plan), header_chain=chain, action="plan")

    @api.get("/v1/tasks", response_model=list[TaskView], tags=["tasks"], responses=err_responses)
    async def list_tasks(status: str | None = None, limit: int = Query(50, ge=1, le=500),
                         p: Principal = Depends(principal_dep("list"))):
        return await service.list_tasks(p, status, limit)

    @api.get("/v1/tasks/{task_id}", response_model=StatusOutput, tags=["tools"], responses=err_responses,
             summary="antigravity_status")
    async def status(task_id: str, p: Principal = Depends(principal_dep("status"))):
        return await service.status(p, task_id)

    @api.get("/v1/tasks/{task_id}/result", response_model=ResultOutput, tags=["tools"], responses=err_responses,
             summary="antigravity_result")
    async def result(task_id: str, log_tail: int = Query(100, ge=0, le=5000), p: Principal = Depends(principal_dep("result"))):
        return await service.result(p, task_id, log_tail)

    @api.get("/v1/tasks/{task_id}/diff", response_model=DiffOutput, tags=["tools"], responses=err_responses,
             summary="antigravity_diff")
    async def diff(task_id: str, max_chars: int = Query(50_000, ge=100, le=1_000_000), p: Principal = Depends(principal_dep("diff"))):
        return await service.diff(p, task_id, max_chars)

    @api.post("/v1/tasks/{task_id}/test", response_model=TestOutput, tags=["tools"], responses=err_responses,
              summary="antigravity_test")
    async def test(task_id: str, suite: str = Query(...), p: Principal = Depends(principal_dep("test"))):
        return await service.run_tests(p, task_id, suite)

    @api.post("/v1/tasks/{task_id}/cancel", response_model=CancelOutput, tags=["tools"], responses=err_responses,
              summary="antigravity_cancel")
    async def cancel(task_id: str, body: CancelInput | None = None, p: Principal = Depends(principal_dep("cancel"))):
        return await service.cancel(p, task_id, body.reason if body else "")

    @api.post("/v1/tasks/{task_id}/approval", response_model=TaskView, tags=["human-in-the-loop"], responses=err_responses,
              summary="Approve or reject a pending task (human principals only)")
    async def approval(task_id: str, body: ApprovalInput, p: Principal = Depends(principal_dep("approval"))):
        return await service.decide(p, task_id, body.decision, body.comment)

    @api.get("/v1/audit", tags=["human-in-the-loop"], responses=err_responses, summary="Audit log + hash-chain check")
    async def audit(limit: int = Query(200, ge=1, le=1000), p: Principal = Depends(principal_dep("audit"))):
        return await service.audit_log(p, limit)

    # MCP Streamable HTTP endpoint (mounted last so REST routes take precedence).
    api.mount("/", mcp_app)
    return McpAuthGate(api, cfg), api, service


def export_openapi(cfg: GatewayConfig) -> str:
    _, api, _ = create_app(cfg)
    return json.dumps(api.openapi(), indent=2, ensure_ascii=False)
