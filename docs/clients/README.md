# Client connection guides

| Client | Recommended path | Status |
|---|---|---|
| [Claude Code](claude-code.md) | Direct MCP (Streamable HTTP with bearer header, or stdio) | Gateway side **Verified** with the MCP Python SDK client; not tested from Claude Code itself |
| [Codex](codex.md) | Direct MCP (`[mcp_servers]` with `url` + `bearer_token_env_var`, or stdio) | Gateway side **Verified**; not tested from Codex itself |
| [GrokBot](grokbot.md) | REST via shell on the gateway host (verified) or MCP connector | REST **Verified** on this machine; MCP connector registration **Implemented-untested** |
| [Meta Muse](meta-muse.md) | Muse Code: direct MCP. Muse app: REST through a Custom Connector, or the Issues bridge | Muse Code **Implemented-untested**; Muse app **design only** |
| [ChatGPT](chatgpt.md) | Custom MCP plugin over public HTTPS + OAuth proxy; fallback: Issues bridge | **Design only / Not available** (gateway has no OAuth) |
| [GitHub Issues bridge](github-issues-bridge.md) | Approval-gated bridge for clients without MCP | **Design only (not implemented)** |

Common values used below:

* MCP endpoint: `http://127.0.0.1:8765/mcp` (Streamable HTTP). REST base: `http://127.0.0.1:8765/v1`. OpenAPI: `docs/openapi.json` or `GET /openapi.json`.
* Token: one per client from `agmcp new-token`; only `token_sha256` goes into `gateway.toml`.
* Optional header `X-Agmcp-Caller-Chain: <outer-agent>,<next-agent>` when a client is itself acting for another agent.
* Tool errors come back as `isError: true` with text `Error executing tool <name>: {"error":{"code":…}}` (MCP SDK 2.3 prefix).
