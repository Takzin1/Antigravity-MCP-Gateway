"""Agent Client Protocol (ACP v1) adapter: drives `agy acp` over stdio JSON-RPC.

Documented at https://antigravity.google/docs/cli/acp/ and
https://antigravity.google/docs/ide/extensions/acp/ . The `initialize` handshake
was verified live against agy 1.5.25 (protocolVersion 1, "Antigravity ACP Server").
session/new, session/prompt, permission handling and session/cancel follow the
ACP v1 specification (https://agentclientprotocol.com) but could NOT be exercised
here because they require a signed-in Antigravity account.

Permission policy: the gateway acts as the ACP client and answers every
`session/request_permission` itself. It never advertises fs/terminal client
capabilities, so the agent cannot use the gateway process as a file or shell proxy.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from typing import Any

from ..security.redact import sanitize
from ._proc import sample_rss, terminate_group
from .base import Adapter, Emit, HealthInfo, RunEvent, RunRequest, RunResult

PROTOCOL_VERSION = 1
CLIENT_INFO = {"name": "antigravity-mcp-gateway", "version": "0.1.0"}
READ_KINDS = {"read", "search", "think"}  # "fetch" (network) is denied
EDIT_KINDS = READ_KINDS | {"edit"}


class AcpError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class JsonRpcPeer:
    def __init__(self, proc: asyncio.subprocess.Process, on_request, on_notification):
        self.proc = proc
        self._next = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._on_request = on_request
        self._on_notification = on_notification
        self._reader = asyncio.create_task(self._read_loop())

    async def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any], timeout: float | None = None) -> Any:
        self._next += 1
        rid = self._next
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return await asyncio.wait_for(fut, timeout)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _read_loop(self) -> None:
        assert self.proc.stdout
        async for raw in self.proc.stdout:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
                fut = self._pending.pop(msg["id"], None)
                if fut and not fut.done():
                    if "error" in msg:
                        e = msg["error"] or {}
                        fut.set_exception(AcpError(e.get("code", -1), e.get("message", "")))
                    else:
                        fut.set_result(msg["result"])
            elif "method" in msg and "id" in msg:
                try:
                    result = await self._on_request(msg["method"], msg.get("params") or {})
                    await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
                except AcpError as e:
                    await self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.code, "message": e.message}})
            elif "method" in msg:
                await self._on_notification(msg["method"], msg.get("params") or {})
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(AcpError(-32099, "agent process closed the connection"))

    async def close(self) -> None:
        self._reader.cancel()


def choose_permission(mode: str, params: dict[str, Any]) -> dict[str, Any]:
    tool = params.get("toolCall") or {}
    kind = tool.get("kind") or "other"
    allowed = EDIT_KINDS if mode == "edit" else READ_KINDS
    want = "allow_once" if kind in allowed else "reject_once"
    for opt in params.get("options") or []:
        if opt.get("kind") == want:
            return {"outcome": {"outcome": "selected", "optionId": opt["optionId"]}}
    # No matching option: deny by cancelling the permission request.
    return {"outcome": {"outcome": "cancelled"}}


async def acp_initialize(agy: str, env: dict[str, str] | None = None, timeout: float = 20) -> dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(agy, "acp", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, env=env, start_new_session=True)

    async def no_req(m, p):
        raise AcpError(-32601, "method not supported by gateway client")

    async def no_note(m, p):
        return None

    peer = JsonRpcPeer(proc, no_req, no_note)
    try:
        return await peer.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": CLIENT_INFO,
        }, timeout)
    finally:
        await peer.close()
        await terminate_group(proc, 3)


class AcpAdapter(Adapter):
    name = "acp"

    def __init__(self, agy_path: str = "agy", *, sandbox: bool = True, max_output_chars: int = 100_000):
        self.agy_path = agy_path
        self.sandbox = sandbox
        self.max_output_chars = max_output_chars

    async def health(self) -> HealthInfo:
        exe = shutil.which(self.agy_path)
        if not exe:
            return HealthInfo(False, None, f"'{self.agy_path}' not found on PATH")
        try:
            r = await acp_initialize(exe)
        except Exception as e:  # noqa: BLE001
            return HealthInfo(False, None, f"ACP initialize failed: {e.__class__.__name__}")
        info = r.get("agentInfo", {})
        return HealthInfo(True, info.get("version"),
                          f"ACP protocolVersion={r.get('protocolVersion')} agent='{info.get('name')}'; sign-in state unknown until a session starts")

    async def run(self, req: RunRequest, emit: Emit, cancel: asyncio.Event) -> RunResult:
        exe = shutil.which(self.agy_path)
        if not exe:
            return RunResult("failed", error="agy not installed")
        argv = [exe, "acp"] + (["--sandbox"] if self.sandbox else [])
        proc = await asyncio.create_subprocess_exec(*argv, cwd=str(req.cwd), env=req.env, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                    start_new_session=True, limit=16 * 1024 * 1024)
        usage: dict[str, Any] = {}
        stop = asyncio.Event()
        sampler = asyncio.create_task(sample_rss(proc.pid, usage, stop))
        chunks: list[str] = []

        async def on_request(method: str, params: dict[str, Any]) -> Any:
            if method == "session/request_permission":
                decision = choose_permission(req.mode, params)
                tool = params.get("toolCall") or {}
                emit(RunEvent("permission", f"{tool.get('kind', 'other')} '{sanitize(str(tool.get('title', '')), 200)}' -> {decision['outcome'].get('optionId', 'cancelled')}"))
                return decision
            raise AcpError(-32601, f"{method} not supported by gateway client")

        async def on_notification(method: str, params: dict[str, Any]) -> None:
            if method != "session/update":
                return
            up = params.get("update") or {}
            kind = up.get("sessionUpdate")
            if kind == "agent_message_chunk":
                c = up.get("content") or {}
                if c.get("type") == "text":
                    chunks.append(c.get("text", ""))
            elif kind in ("tool_call", "tool_call_update"):
                emit(RunEvent("step", sanitize(f"{kind} {up.get('kind', '')} {up.get('status', '')} {up.get('title', '')}", 500)))
            elif kind == "plan":
                emit(RunEvent("plan", sanitize(json.dumps(up.get("entries", []), ensure_ascii=False), 2000)))

        peer = JsonRpcPeer(proc, on_request, on_notification)
        session_id: str | None = None
        try:
            init = await peer.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                "clientInfo": CLIENT_INFO,
            }, 30)
            emit(RunEvent("init", f"ACP agent {init.get('agentInfo', {}).get('version')} protocol={init.get('protocolVersion')}"))
            if req.conversation_id and init.get("agentCapabilities", {}).get("loadSession"):
                await peer.request("session/load", {"sessionId": req.conversation_id, "cwd": str(req.cwd), "mcpServers": []}, 60)
                session_id = req.conversation_id
            else:
                r = await peer.request("session/new", {"cwd": str(req.cwd), "mcpServers": []}, 60)
                session_id = r["sessionId"]
            prompt_task = asyncio.create_task(peer.request(
                "session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": req.prompt}]}))
            cancel_wait = asyncio.create_task(cancel.wait())
            done, _ = await asyncio.wait({prompt_task, cancel_wait}, timeout=req.timeout_s, return_when=asyncio.FIRST_COMPLETED)
            cancel_wait.cancel()
            timed_out = not done
            if cancel_wait in done or timed_out:
                await peer.notify("session/cancel", {"sessionId": session_id})
                try:
                    await asyncio.wait_for(prompt_task, 15)
                except Exception:  # noqa: BLE001
                    pass
                text = sanitize("".join(chunks), self.max_output_chars)
                return RunResult("timed_out" if timed_out else "cancelled", text, conversation_id=session_id, usage=usage,
                                 error="timeout" if timed_out else "cancelled")
            result = prompt_task.result()
            stop_reason = result.get("stopReason")
            text = sanitize("".join(chunks), self.max_output_chars)
            status = "succeeded" if stop_reason in ("end_turn", "max_tokens", "max_turn_requests") else (
                "cancelled" if stop_reason == "cancelled" else "failed")
            return RunResult(status, text, conversation_id=session_id, usage=usage,  # type: ignore[arg-type]
                             error=None if status == "succeeded" else f"stopReason={stop_reason}")
        except AcpError as e:
            if e.code == -32000 or "auth" in e.message.lower():
                return RunResult("auth_required", error="Antigravity requires sign-in (ACP -32000)", usage=usage)
            return RunResult("failed", error=sanitize(str(e), 1000), conversation_id=session_id, usage=usage)
        except asyncio.TimeoutError:
            return RunResult("timed_out", error="ACP handshake timed out", usage=usage)
        finally:
            await peer.close()
            await terminate_group(proc, 5)
            stop.set()
            await sampler
