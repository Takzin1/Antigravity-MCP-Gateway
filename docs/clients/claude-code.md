# Claude Code

Official docs: https://code.claude.com/docs/en/mcp (checked 2026-12-07). Claude Code supports remote HTTP MCP
servers (`--transport http`, header-based auth) and local stdio servers; `.mcp.json` supports `${VAR}` expansion.

Status: gateway endpoint and stdio mode **Verified** with the official MCP Python SDK client
(tests `test_mcp_streamable_http_live`, `test_mcp_stdio_transport`). Running inside Claude Code: **Implemented-untested**.

## Option A: Streamable HTTP (gateway running as a service)

```bash
export AGMCP_TOKEN_CLAUDE='agmcp_...'          # from `agmcp new-token`
claude mcp add --transport http antigravity http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer ${AGMCP_TOKEN_CLAUDE}"
```

Project-scoped `.mcp.json` without committing the token:

```json
{
  "mcpServers": {
    "antigravity": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer ${AGMCP_TOKEN_CLAUDE}" }
    }
  }
}
```

## Option B: stdio (gateway started by Claude Code)

```bash
claude mcp add antigravity --env AGMCP_TOKEN=agmcp_... --env AGMCP_CONFIG=/path/gateway.toml \
  -- /path/to/.venv/bin/agmcp stdio
```

Note: in stdio mode the queue/workers live inside that process; tasks still queued when Claude Code stops the server are
re-enqueued on the next start, running ones are marked failed. Use Option A for long tasks.

## Usage

Ask Claude Code e.g. "Use antigravity_projects, then antigravity_submit a `fix` task for project demo: …, poll
antigravity_status and show me antigravity_diff." Review the diff and merge the `agmcp/<task_id>` branch yourself.
