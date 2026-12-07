# Antigravity MCP Gateway

English | [日本語](README.md)

A standalone MCP + REST gateway that lets external AI agents (Meta Muse, ChatGPT, Codex, GrokBot, Claude Code, …) use
Google Antigravity as a shared development execution agent. It talks to Antigravity only through its official interfaces
(CLI headless mode, Agent Client Protocol, Python SDK) and lets agents submit, manage and verify tasks in one place.

> **Status convention**: every feature is marked **Verified** (tested here), **Implemented-untested**, or **Not available**.
> Evidence: [docs/verification.md](docs/verification.md).

## Current status (2026-12-07)

| Item | Status |
|---|---|
| MCP server (Streamable HTTP / stdio), 9 tools | **Verified** (live server + tool calls with the Fake adapter) |
| REST API + OpenAPI 3.1 ([docs/openapi.json](docs/openapi.json)) | **Verified** |
| SQLite, task attributes, git worktree isolation, per-project exclusive lock | **Verified** |
| Token auth, scopes, project allowlist, rate limit, budgets, recursion limits, audit log, human-in-the-loop | **Verified** |
| Real Antigravity CLI (agy 1.5.25) | launch, flag acceptance and **not-signed-in detection Verified**; real task execution **not verified** (needs Google sign-in) |
| ACP (`agy acp`) | `initialize` handshake **Verified live**; sessions **not verified** |
| SDK (`google-antigravity` 0.1.24) | install + missing-credential handling **Verified**; real run **not verified** (needs API key) |
| Docker / docker-compose | **Not verified** (no Docker on the build machine; CI builds and smoke-tests the image) |
| OAuth 2.1 | **Not available** (static bearer tokens only) |
| Approval-gated GitHub Issues bridge | **Design only** ([docs/clients/github-issues-bridge.md](docs/clients/github-issues-bridge.md)) |

## How it works

```
AI client ──MCP(/mcp) or REST(/v1)──> Gateway ──(CLI | ACP | SDK)──> Antigravity
                                 │
          authn/z · budgets · approvals · audit / one git worktree per task (branch agmcp/<task_id>)
```

* Tasks run in a **git worktree**; the main checkout is never modified. Results stay on `agmcp/<task_id>`; the gateway never pushes or merges.
* Write tasks on the same project are serialized by an exclusive lock (plan/review run in parallel).
* Deploys, destructive requests and suspected prompt injections wait for **human approval**.

Architecture: [docs/architecture.md](docs/architecture.md) · Security: [docs/security.md](docs/security.md) · Research on Antigravity's official interfaces: [docs/research.md](docs/research.md)

## MCP tools

`antigravity_health`, `antigravity_projects`, `antigravity_submit`, `antigravity_plan`, `antigravity_status`,
`antigravity_result`, `antigravity_test`, `antigravity_diff`, `antigravity_cancel` — each with input/output JSON schemas
and documented error codes (`UNAUTHENTICATED, FORBIDDEN, PROJECT_NOT_ALLOWED, NOT_FOUND, INVALID_ARGUMENT, INVALID_STATE,
RATE_LIMITED, BUDGET_EXCEEDED, RECURSION_LIMIT, APPROVAL_REQUIRED, RUNTIME_UNAVAILABLE, TIMEOUT, INTERNAL`).

## Quick start

```bash
git clone https://github.com/Takzin1/Antigravity-MCP-Gateway && cd Antigravity-MCP-Gateway
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"            # add ",sdk" for the SDK adapter
python -m pytest -q                # 36 passed, 2 skipped (real-agy tests need AGMCP_REAL_AGY=1)
agmcp new-token                    # one per client; only token_sha256 goes into the config
cp examples/gateway.example.toml gateway.toml
agmcp serve --config gateway.toml  # http://127.0.0.1:8765/mcp and /v1
```

Try it without Antigravity: `[runtime] adapter = "fake"` or `python scripts/smoke_live.py`.

### For real Antigravity runs

1. `curl -fsSL https://antigravity.google/cli/install.sh | bash`
2. Sign in **once interactively** (`agy` in a terminal, or `agy acp --login`). The gateway never touches these credentials. For the SDK adapter set `GEMINI_API_KEY` (or Vertex ADC).
3. `python scripts/real_agy_probe.py cli` should report `status=succeeded`.

### Docker (not verified)

```bash
cp examples/gateway.example.toml gateway.toml && mkdir -p repos
docker compose build && docker compose run --rm gateway agy   # sign in once inside the container
docker compose up -d
```

## Client guides

[docs/clients/](docs/clients/README.md): Claude Code, Codex, GrokBot, Meta Muse, ChatGPT, GitHub Issues bridge.

## License

Apache-2.0
