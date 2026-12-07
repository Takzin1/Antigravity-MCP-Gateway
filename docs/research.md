# Research: Google Antigravity official interfaces (checked 2026-12-07 JST)

All findings below were checked against Google's official documentation and, where
possible, against the real binary/package installed on the build machine
(Linux x86_64). "Live" means the behaviour was observed on this machine.

## Summary

| Interface (spec item) | Exists officially? | Exact name / command | Version checked | Live check here |
|---|---|---|---|---|
| CLI headless mode | Yes | `agy -p "<prompt>"` (aliases `--print`, `--prompt`) | agy **1.5.25** | Installed; flags accepted; runs stop at "Authentication required" (not signed in) |
| JSON output | Yes | `--output-format json` | 1.5.25 (added 1.1.8) | Error envelope observed: `{"conversation_id":"","status":"ERROR",...,"finished_reason":"error"}` |
| Stream JSON output | Yes | `--output-format stream-json` (NDJSON `init` / `step_update` / `result`) | 1.5.25 (added 1.1.8) | Parser tested against a stub that follows the documented format; not against a real signed-in run |
| Stream JSON input | Yes | `--input-format stream-json` (requires `--output-format stream-json`) | 1.5.25 | Not used by the gateway (documented alternative) |
| Agent Client Protocol (ACP) | Yes | `agy acp` (JSON-RPC over stdio, ACP protocol version 1) | 1.5.25 | `initialize` handshake **verified live**: `agentInfo={"name":"Antigravity ACP Server","version":"1.5.25"}`; `session/new` returns auth error `-32000` without sign-in |
| Antigravity SDK | Yes (alpha) | PyPI `google-antigravity` → `from google.antigravity import Agent, LocalAgentConfig` | **0.1.24** | Installed + imported; running an agent fails with "A Gemini API key is required" (no key on this machine) |
| Session management | Yes | CLI: `--conversation <id>` / `-c`; ACP: `session/new`, `session/load`, `session/resume`, `session/list`; SDK: `conversation_id`, `save_dir` | 1.5.25 / 0.1.24 | ACP capabilities advertised live: `loadSession`, `sessionCapabilities.{resume,close,load,list,fork}` |
| Timeouts | Yes | CLI `--print-timeout <dur>` (default `0s` = no limit) | 1.5.25 | Flag accepted |
| Cancellation | Yes | CLI: SIGINT → status `INTERRUPTED`; ACP: `session/cancel` notification | 1.5.25 | Exercised only against stubs |

## 1. Antigravity CLI (`agy`)

* Install (official, no Google login needed to install):
  `curl -fsSL https://antigravity.google/cli/install.sh | bash` → `~/.local/bin/agy`.
  The script downloads a per-platform manifest, verifies the SHA-512 checksum and runs `agy install`.
  Installed here: `agy --version` → `1.5.25`. Download page lists "Antigravity CLI v1.5.16" (the auto-updater served 1.5.25).
  Sources: https://antigravity.google/download/ , https://antigravity.google/docs/cli/getting-started ,
  https://github.com/google-antigravity/antigravity-cli
* Authentication: "The CLI authenticates via the system keyring, falling back to Google Sign-In if no active session exists."
  Headless mode "uses your cached credentials. Authenticate once with an interactive `agy` session first."
  Observed here: with no TTY, `agy -p` printed an OAuth URL to stderr and waited ~60 s, then exited with
  `{"status":"ERROR","error":"authentication failed or timed out"}`. The gateway therefore watches stderr for
  "Authentication required" and aborts the run immediately, reporting `RUNTIME_UNAVAILABLE`.
  The gateway never reads, copies or proxies these credentials.
* Headless mode doc: https://antigravity.google/docs/cli/headless/
  * Output formats `text|json|stream-json`; JSON envelope fields: `conversation_id, status, response, error,
    duration_seconds, num_turns, structured_output, json_schema, usage{input_tokens, output_tokens, thinking_tokens,
    cache_read_tokens, total_tokens}`.
  * Status values: `SUCCESS, ERROR, CANCELED, INTERRUPTED, INVALID, WAITING, RUNNING`.
  * stream-json: one `init` event, `step_update` events (`step_type` observed values `user_input, agent_response, tool,
    checkpoint`; `state` `ACTIVE|DONE`; `tool_info{name, parameters, output, error}`; `subagent_info`), one `result` event.
  * Permissions in headless mode: actions needing approval that cannot be obtained are **soft-denied** (run continues,
    exits 0, notice on stderr). `--dangerously-skip-permissions` approves everything (the gateway refuses to pass it unless
    `runtime.allow_dangerously_skip_permissions = true`). Since v1.5.7 `agy -p` defaults to `auto` mode when available;
    `--mode` pins it.
  * Exit codes: 0 on success, non-zero on failure.
  * Release note 1.1.8 (structured output, stream-json, `--json-schema`, `tool_info`):
    https://github.com/google-antigravity/antigravity-cli/releases/tag/1.1.8
* `agy --help` (1.5.25) flags relevant to the gateway, confirmed live:
  `-p/--print/--prompt`, `--output-format`, `--input-format`, `--json-schema`, `--print-timeout`, `--mode (accept-edits, auto, plan)`,
  `--sandbox`, `--model`, `--effort`, `--agent`, `--conversation/-r/--resume`, `--continue/-c`, `--disable-slash-commands`,
  `--settings`, `--add-dir`, `--dangerously-skip-permissions`.
  Unknown flags fail with `flags provided but not defined`; an unknown `--mode` value only prints a warning
  (`warning: unrecognized --mode value ...`) — the gateway validates `edit_mode` in its own config for that reason.

## 2. Agent Client Protocol (`agy acp`)

* Docs: https://antigravity.google/docs/cli/acp/ and https://antigravity.google/docs/ide/extensions/acp/
* "The server speaks ACP protocol version 1 over stdio and identifies itself as `Antigravity ACP Server`."
* Auth: reuses cached CLI credentials or `agy acp --login`; without credentials requests fail with
  `Authentication required` (code `-32000`). Auth methods advertised live: `oauth-personal`, `oauth-business`,
  `gemini-api-key` (reads `GEMINI_API_KEY`), `agent-platform` (ADC).
* Live `initialize` response (abridged): `protocolVersion: 1`, `agentCapabilities.loadSession: true`,
  `promptCapabilities{image:true, embeddedContext:true}`, `sessionCapabilities{resume, close, load, list, additionalDirectories, fork}`,
  `_meta.antigravity{tier, systemPrompt.append, autoReview}`.
* Protocol reference: https://agentclientprotocol.com ; Python SDK (not used; the gateway has a minimal JSON-RPC client):
  https://agentclientprotocol.github.io/python-sdk/

## 3. Antigravity SDK (`google-antigravity`)

* Docs: https://antigravity.google/docs/sdk/overview/ , https://antigravity.google/docs/sdk/quickstart/ ,
  https://antigravity.google/docs/sdk/reference/
* PyPI `google-antigravity` **0.1.24**, Python 3.10+, Apache-2.0, release status **Alpha (0.1.x)**; wheels bundle the
  `localharness` runtime. Needs a model backend: `GEMINI_API_KEY`, Gemini Enterprise Agent Platform (Vertex) or a local model.
* Defaults relevant to safety: `workspaces=[cwd]`, path operations restricted to workspaces, and
  `policy.confirm_run_command()` which, without a handler, **denies shell execution**.
* Verified here: install + import, `LocalAgentConfig` signature (fields incl. `workspaces`, `env`, `policies`,
  `conversation_id`, `budget_config`, `model`). Running an agent: not verified (no API key on this machine).
* Note: Google also documents a managed "Gemini API Antigravity Agent" REST/gRPC endpoint; it is out of scope here.

## 4. MCP SDK and dependencies (verified versions)

| Package | Version pinned/tested | Notes |
|---|---|---|
| `mcp` (official MCP Python SDK) | 2.3.0 | v2 renamed `FastMCP` → `mcp.server.mcpserver.MCPServer`; Streamable HTTP via `streamable_http_app()` |
| `fastapi` | 0.165.2 | |
| `uvicorn` | 0.55.0 | |
| `pydantic` | 2.14.4 | |
| `starlette` | 1.10.0 (transitive) | |
| `pytest` / `pytest-asyncio` | 9.2.0 / 1.5.0 | |
| Python | 3.11.18 and 3.13.5 tested locally | CI matrix 3.11 / 3.12 / 3.13 (3.12 only in CI) |

## 5. Client MCP support (for docs/clients)

| Client | Direct MCP? | Source |
|---|---|---|
| Claude Code | Yes: `claude mcp add --transport http <name> <url> --header "Authorization: Bearer …"`; `.mcp.json` with `${VAR}` expansion; stdio too | https://code.claude.com/docs/en/mcp |
| Codex (CLI/IDE) | Yes: `[mcp_servers.<name>]` in `~/.codex/config.toml` with `url` + `bearer_token_env_var`; stdio via `command` | https://developers.openai.com/codex/mcp |
| ChatGPT | Yes, custom MCP servers as plugins; needs a **public HTTPS** endpoint (or Secure MCP Tunnel); auth options OAuth or none (no static bearer header option documented) | https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt , https://developers.openai.com/api/docs/guides/custom-mcp-server |
| Meta Muse (consumer app) | No documented MCP server setup; uses Muse Connectors / Custom Connectors | https://www.aiagentslibrary.com/blog/meta-muse-mcp/ (third-party summary, verified 2026-09-26) |
| Meta Muse Code (CLI) | Yes: `mcp_servers` in settings with `transport: "streamable_http"`, `url`, `headers`, `${VAR}` interpolation | https://dev.meta.ai/docs/muse-code/extending |
| GrokBot (this assistant) | Can register a remote MCP URL with headers or a local stdio command through its connector tools (`AddMcpServer`); also has a shell on the gateway host, so REST via curl works | Grok Bot's own tool documentation; REST path verified on this machine |
