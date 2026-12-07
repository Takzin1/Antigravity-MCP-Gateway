import asyncio
import json
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from antigravity_gateway.app import create_app
from antigravity_gateway.mcp_server import build_mcp
from antigravity_gateway.service import GatewayService

from .conftest import TOKENS

TOOLS = {"antigravity_health", "antigravity_projects", "antigravity_submit", "antigravity_plan", "antigravity_status",
         "antigravity_result", "antigravity_test", "antigravity_diff", "antigravity_cancel"}


def err_code(result):
    """MCP SDK 2.3 renders ToolError text as 'Error executing tool <name>: <json>'."""
    assert result.is_error
    text = result.content[0].text
    return json.loads(text[text.index("{"):])["error"]["code"]


def sc(result):
    """structured content of a CallToolResult"""
    return result.structured_content


async def test_mcp_in_process_tools_and_schemas(cfg, monkeypatch):
    monkeypatch.setenv("AGMCP_TOKEN", TOKENS["claude-code"])
    svc = GatewayService(cfg)
    await svc.start()
    try:
        async with Client(build_mcp(svc)) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert set(tools) == TOOLS
            for t in tools.values():
                assert t.input_schema["type"] == "object"
                assert t.output_schema and t.output_schema["type"] == "object", t.name
                assert "Errors" in (t.description or "")
                assert "UNAUTHENTICATED" in t.meta["errors"]
            assert set(tools["antigravity_submit"].input_schema["required"]) == {"project_id", "prompt"}
            r = await c.call_tool("antigravity_submit", {"project_id": "demo", "prompt": "add docs"})
            tid = sc(r)["task"]["task_id"]
            for _ in range(200):
                st = sc(await c.call_tool("antigravity_status", {"task_id": tid}))["task"]
                if st["execution_status"] == "succeeded":
                    break
                await asyncio.sleep(0.05)
            assert st["execution_status"] == "succeeded"
            d = sc(await c.call_tool("antigravity_diff", {"task_id": tid}))
            assert d["files_changed"] == ["AGMCP_FAKE_CHANGE.md"]
            t = sc(await c.call_tool("antigravity_test", {"task_id": tid, "suite": "unit"}))
            assert t["passed"] is True
            bad = await c.call_tool("antigravity_submit", {"project_id": "other", "prompt": "x"})
            assert err_code(bad) == "PROJECT_NOT_ALLOWED"
            bad = await c.call_tool("antigravity_status", {"task_id": "nope"})
            assert err_code(bad) == "NOT_FOUND"
    finally:
        await svc.stop()


async def test_mcp_in_process_rejects_bad_token(cfg, monkeypatch):
    monkeypatch.setenv("AGMCP_TOKEN", "agmcp_not_a_valid_token_xxxxxxxxxxxx")
    svc = GatewayService(cfg)
    await svc.start()
    try:
        async with Client(build_mcp(svc)) as c:
            r = await c.call_tool("antigravity_health", {})
            assert err_code(r) == "UNAUTHENTICATED"
    finally:
        await svc.stop()


def test_rest_end_to_end(cfg):
    asgi, api, svc = create_app(cfg)
    H = {"Authorization": f"Bearer {TOKENS['claude-code']}"}
    with TestClient(asgi) as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/v1/health").status_code == 401
        h = c.get("/v1/health", headers=H).json()
        assert h["adapter"] == "fake" and h["runtime_available"] is True
        assert [p["project_id"] for p in c.get("/v1/projects", headers=H).json()["projects"]] == ["demo"]
        r = c.post("/v1/tasks", headers=H, json={"project_id": "demo", "prompt": "write docs"})
        assert r.status_code == 202
        tid = r.json()["task"]["task_id"]
        for _ in range(200):
            st = c.get(f"/v1/tasks/{tid}", headers=H).json()["task"]
            if st["execution_status"] == "succeeded":
                break
            time.sleep(0.05)
        assert st["execution_status"] == "succeeded"
        assert c.get(f"/v1/tasks/{tid}/diff", headers=H).json()["files_changed"] == ["AGMCP_FAKE_CHANGE.md"]
        assert c.post(f"/v1/tasks/{tid}/test", headers=H, params={"suite": "unit"}).json()["passed"] is True
        res = c.get(f"/v1/tasks/{tid}/result", headers=H).json()
        assert res["untrusted_output_notice"].startswith("UNTRUSTED")
        p = c.post("/v1/plans", headers=H, json={"project_id": "demo", "prompt": "plan"})
        assert p.json()["task"]["task_type"] == "plan"
        # HITL over REST
        pend = c.post("/v1/tasks", headers=H, json={"project_id": "demo", "prompt": "x", "destructive": True}).json()["task"]
        assert pend["execution_status"] == "pending_approval"
        r = c.post(f"/v1/tasks/{pend['task_id']}/approval", headers=H, json={"decision": "approve"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
        OP = {"Authorization": f"Bearer {TOKENS['operator']}"}
        r = c.post(f"/v1/tasks/{pend['task_id']}/approval", headers=OP, json={"decision": "reject", "comment": "no"})
        assert r.json()["execution_status"] == "rejected"
        assert c.get("/v1/audit", headers=OP).json()["chain_valid"] is True
        assert c.get("/v1/audit", headers=H).status_code == 403
        # error envelope
        r = c.post("/v1/tasks", headers=H, json={"project_id": "other", "prompt": "x"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "PROJECT_NOT_ALLOWED"
        r = c.post("/v1/tasks", headers=H, json={"project_id": "demo", "prompt": "x"}, )
        assert r.status_code == 202
        # caller chain header
        r = c.post("/v1/tasks", headers={**H, "X-Agmcp-Caller-Chain": "muse,grokbot,codex"}, json={"project_id": "demo", "prompt": "x"})
        assert r.json()["error"]["code"] == "RECURSION_LIMIT"
        # /mcp without token -> 401 before reaching MCP transport
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def live_server(cfg):
    port = _free_port()
    asgi, _, _ = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(asgi, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    th.join(10)


async def test_mcp_streamable_http_live(live_server):
    url = live_server + "/mcp"
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKENS['claude-code']}"}, timeout=30) as http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == TOOLS
            h = sc(await c.call_tool("antigravity_health", {}))
            assert h["agent_id"] == "claude-code"
            r = sc(await c.call_tool("antigravity_plan", {"project_id": "demo", "prompt": "plan a cache"}))
            tid = r["task"]["task_id"]
            for _ in range(200):
                st = sc(await c.call_tool("antigravity_status", {"task_id": tid}))["task"]
                if st["execution_status"] == "succeeded":
                    break
                await asyncio.sleep(0.05)
            res = sc(await c.call_tool("antigravity_result", {"task_id": tid}))
            assert "PLAN" in res["response"]
    # caller-chain header is honoured over MCP too
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKENS['claude-code']}", "X-Agmcp-Caller-Chain": "a,b,c"}, timeout=30) as http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            r = await c.call_tool("antigravity_submit", {"project_id": "demo", "prompt": "x"})
            assert err_code(r) == "RECURSION_LIMIT"
    # wrong token rejected at HTTP layer
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer agmcp_bad_token_xxxxxxxxxxxxxxxx"}, timeout=10) as http:
        r = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                            headers={"Accept": "application/json, text/event-stream"})
        assert r.status_code == 401


async def test_mcp_stdio_transport(cfg, tmp_path):
    """`agmcp stdio` with AGMCP_TOKEN in the server environment."""
    import os
    import sys
    from pathlib import Path

    from mcp import StdioServerParameters

    lines = [f'[server]\ndata_dir = "{cfg.server.data_dir}"\n[runtime]\nadapter = "fake"\n']
    for p in cfg.projects:
        lines.append(f'[[projects]]\nid = "{p.id}"\npath = "{p.path}"\n')
    for a in cfg.agents:
        lines.append(f'[[agents]]\nid = "{a.id}"\nkind = "{a.kind}"\ntoken_sha256 = "{a.token_sha256}"\n'
                     f'projects = {json.dumps(a.projects)}\nscopes = {json.dumps(a.scopes)}\n')
    (tmp_path / "g.toml").write_text("\n".join(lines))
    params = StdioServerParameters(command=str(Path(sys.executable).parent / "agmcp"),
                                   args=["stdio", "--config", str(tmp_path / "g.toml")],
                                   env={"AGMCP_TOKEN": TOKENS["claude-code"], "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")})
    async with Client(params) as c:
        assert {t.name for t in (await c.list_tools()).tools} == TOOLS
        h = (await c.call_tool("antigravity_health", {})).structured_content
        assert h["agent_id"] == "claude-code"
