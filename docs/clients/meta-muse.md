# Meta Muse

Two different Meta products matter here (checked 2026-12-07):

* **Muse Code** (terminal coding agent) supports MCP directly: `mcp_servers` block in its settings file, transport
  `stdio` or `streamable_http` (`url`, `headers`), `${VAR}` interpolation, `/mcp` to list tools.
  Source: https://dev.meta.ai/docs/muse-code/extending
* **Meta Muse app** (consumer agent): no documented user-facing MCP server configuration; it integrates through Muse
  Connectors and Custom Connectors (which Muse writes against a service's API). Source (third-party summary citing Meta's
  Help Center, verified 2026-09-26): https://www.aiagentslibrary.com/blog/meta-muse-mcp/ . Its VM runs in Meta's cloud, so it
  cannot reach a gateway bound to your localhost.

## Muse Code: direct MCP (Implemented-untested)

`~/.config/muse/settings.json` (merge into your existing file):

```json
{
  "mcp_servers": {
    "antigravity": {
      "transport": "streamable_http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer ${AGMCP_TOKEN_MUSE}" },
      "mode": "optional"
    }
  }
}
```

## Muse app: REST through a Custom Connector (design, not verified)

Requirements: the gateway must be reachable from the internet over HTTPS (reverse proxy with TLS, IP allowlisting if
possible). Give Muse a dedicated token with minimal scopes, e.g. `["health:read","projects:read","tasks:plan","tasks:read","tasks:diff"]`
(plan-only), and point it at `docs/openapi.json`. Write access for the Muse app should go through the
[GitHub Issues bridge](github-issues-bridge.md) so each request is human-approved.
