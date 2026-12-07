# Codex (CLI / IDE)

Official docs: https://developers.openai.com/codex/mcp (checked 2026-12-07). Codex reads `[mcp_servers.<name>]` from
`~/.codex/config.toml` (or a trusted project's `.codex/config.toml`). Streamable HTTP servers use `url` and optional
`bearer_token_env_var`, `http_headers`, `env_http_headers`; stdio servers use `command`/`args`/`env`.

Status: gateway side **Verified** (MCP SDK client over HTTP and stdio). Inside Codex: **Implemented-untested**.

## Streamable HTTP

```toml
# ~/.codex/config.toml
[mcp_servers.antigravity]
url = "http://127.0.0.1:8765/mcp"
bearer_token_env_var = "AGMCP_TOKEN_CODEX"
```

```bash
export AGMCP_TOKEN_CODEX='agmcp_...'
codex      # then /mcp to confirm the 9 antigravity_* tools are listed
```

## stdio

```toml
[mcp_servers.antigravity]
command = "/path/to/.venv/bin/agmcp"
args = ["stdio", "--config", "/path/gateway.toml"]

[mcp_servers.antigravity.env]
AGMCP_TOKEN = "agmcp_..."    # keep this file private, or prefer the HTTP option with bearer_token_env_var
```

If Codex is itself running inside an agent pipeline, set `http_headers = { "X-Agmcp-Caller-Chain" = "outer-agent" }`
so the gateway's recursion limit sees the real depth.
