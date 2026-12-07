"""Command line: serve (HTTP), stdio (MCP over stdio), hash-token, new-token, export-openapi."""

from __future__ import annotations

import argparse
import asyncio
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agmcp", description="Antigravity MCP Gateway")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="Run REST API + MCP Streamable HTTP server")
    s.add_argument("--config", help="TOML config (default $AGMCP_CONFIG)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    st = sub.add_parser("stdio", help="Run the MCP server over stdio (token from $AGMCP_TOKEN)")
    st.add_argument("--config")
    sub.add_parser("new-token", help="Generate a new agent token and print token + sha256")
    h = sub.add_parser("hash-token", help="Print sha256 of a token read from stdin")
    h.add_argument("--stdin", action="store_true", default=True)
    o = sub.add_parser("export-openapi", help="Write the OpenAPI spec as JSON")
    o.add_argument("--config")
    o.add_argument("--out", default="-")
    a = ap.parse_args(argv)

    if a.cmd == "new-token":
        from .security.auth import hash_token, new_token

        t = new_token()
        print(f"token:        {t}\ntoken_sha256: {hash_token(t)}")
        print("Store the token in the client's secret store; put only token_sha256 in the gateway config.", file=sys.stderr)
        return 0
    if a.cmd == "hash-token":
        from .security.auth import hash_token

        print(hash_token(sys.stdin.readline().strip()))
        return 0

    from .config import load_config

    cfg = load_config(getattr(a, "config", None))
    if a.cmd == "export-openapi":
        from .app import export_openapi

        txt = export_openapi(cfg)
        if a.out == "-":
            print(txt)
        else:
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(txt + "\n")
        return 0
    if a.cmd == "serve":
        import uvicorn

        from .app import create_app

        if a.host:
            cfg.server.host = a.host
        if a.port:
            cfg.server.port = a.port
        asgi, _, _ = create_app(cfg)
        uvicorn.run(asgi, host=cfg.server.host, port=cfg.server.port, log_level="info", proxy_headers=False)
        return 0
    if a.cmd == "stdio":
        from .mcp_server import build_mcp
        from .service import GatewayService

        async def run() -> None:
            svc = GatewayService(cfg)
            await svc.start()
            try:
                await build_mcp(svc).run_stdio_async()
            finally:
                await svc.stop()

        asyncio.run(run())
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
