# ChatGPT

Official docs (checked 2026-12-07): ChatGPT can add a **custom MCP server as a plugin** from Plugins → "+" → "Add custom
MCP server". It requires a public HTTPS endpoint (or a Secure MCP Tunnel); supported transports SSE and streaming HTTP;
authentication options are **OAuth** or **no authentication**.
Sources: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt ,
https://developers.openai.com/api/docs/guides/custom-mcp-server , https://developers.openai.com/plugins/build/auth

Status: **Not available** as a direct connection today, because the gateway implements static bearer tokens, not the
OAuth 2.1 MCP authorization flow ChatGPT expects, and "no authentication" must not be used for this gateway.

## Option 1 (design): OAuth-capable front proxy

```
ChatGPT ──HTTPS+OAuth──> OAuth proxy (resource server, IdP of your choice)
                              │ validates access token, maps user → gateway agent "chatgpt"
                              └─HTTP──> gateway /mcp  (Authorization: Bearer <chatgpt agent token>)
```

The proxy must publish `/.well-known/oauth-protected-resource` and an authorization server with refresh tokens
(`offline_access`). Alternatively implement MCP SDK 2.3 resource-server mode (`token_verifier`) in the gateway — future work.
Grant the `chatgpt` agent minimal scopes (plan/read/diff) unless writes are explicitly wanted.

## Option 2 (design): approval-gated GitHub Issues

Ask ChatGPT (with its GitHub connector) to open an issue in the control repo using the template in
[github-issues-bridge.md](github-issues-bridge.md); a human approves by label; the bridge submits it to the gateway.
