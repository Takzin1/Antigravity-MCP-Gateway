# Architecture

```mermaid
flowchart LR
    subgraph Clients
        CC[Claude Code<br/>MCP HTTP / stdio]
        CX[Codex<br/>MCP HTTP / stdio]
        MC[Muse Code<br/>MCP HTTP]
        GB[GrokBot<br/>MCP or REST]
        GPT[ChatGPT<br/>MCP via HTTPS/OAuth proxy*]
        MUSE[Meta Muse app<br/>REST / Issues bridge*]
        HUM[Human operator<br/>REST approvals]
    end

    subgraph Gateway["Antigravity MCP Gateway (one process)"]
        GATE[McpAuthGate<br/>401 before MCP]
        MCP[MCP server<br/>/mcp Streamable HTTP<br/>or stdio]
        REST[FastAPI REST<br/>/v1/* + OpenAPI]
        SVC[GatewayService<br/>authn/z · rate limit · budgets<br/>recursion limits · HITL policy · audit]
        Q[(Priority queue<br/>N workers)]
        LOCK[Per-project lock<br/>asyncio + fcntl]
        WT[WorktreeManager<br/>git worktree per task]
        AD{{Adapter interface}}
        CLI[CliAdapter<br/>agy -p --output-format stream-json]
        ACP[AcpAdapter<br/>agy acp JSON-RPC]
        SDK[SdkAdapter<br/>google-antigravity]
        FAKE[FakeAdapter<br/>tests]
        DB[(SQLite<br/>tasks · logs · audit hash-chain · budgets)]
    end

    AGY[[Antigravity runtime<br/>signed in by the user]]
    REPO[(Project repos<br/>main checkout untouched)]

    CC & CX & MC & GB & GPT --> GATE --> MCP --> SVC
    GB & MUSE & HUM --> REST --> SVC
    SVC --> DB
    SVC --> Q --> LOCK --> WT --> REPO
    Q --> AD
    AD --> CLI & ACP & SDK & FAKE
    CLI & ACP & SDK --> AGY
```

`*` = design only, not verified (see docs/clients).

## Request lifecycle

1. **Transport**: MCP Streamable HTTP (`POST/GET /mcp`), MCP stdio (`agmcp stdio`), or REST (`/v1/...`). All three call the same `GatewayService` methods with the same Pydantic models, so schemas and rules cannot drift.
2. **Authentication**: bearer token → SHA-256 → constant-time compare against configured hashes → `Principal` (agent id, kind `agent|human`, scopes, project allowlist, limits). `/mcp` requests without a valid token are rejected with HTTP 401 by `McpAuthGate` before reaching the MCP transport; each tool call re-authenticates and applies the rate limit.
3. **Authorization**: scope per tool (`tasks:submit`, `tasks:plan`, `tasks:read`, `tasks:test`, `tasks:diff`, `tasks:cancel`, …), project allowlist, task visibility (own tasks only unless `tasks:read_all`).
4. **Policy on submit**: prompt size limit → caller-chain / parent-task depth and cycle check → daily task/token budget and concurrency → session ownership (`conversation_id` must come from the same agent) → HITL scan (task type, `destructive` flag, destructive keywords, prompt-injection patterns).
5. **Queue**: tasks that need approval stay `pending_approval`; others go to an in-process priority queue (0 = highest). On restart, `queued` tasks are re-enqueued and `running` tasks are marked `failed` ("gateway restarted").
6. **Execution** (worker):
   * write task types (`implement, fix, refactor, test, docs, deploy`) take the **exclusive per-project lock**; read-only types (`plan, review`) do not;
   * `git worktree add -b agmcp/<task_id> <data>/worktrees/<project>/<task_id> <base commit>`;
   * the prompt is wrapped in the gateway policy + `<task_request>` data boundary;
   * the adapter runs Antigravity with `cwd` = worktree, a scrubbed environment and a timeout; events go to `task_logs` (sanitized);
   * plan/review runs: any file change is discarded (`git checkout -- . && git clean -fd`);
   * the worktree is committed (`git commit --no-verify`) so `antigravity_diff` is `base..head`; nothing is pushed or merged.
7. **Results**: `antigravity_status/result/diff/test` read from SQLite and the worktree. All model output is sanitized (ANSI/control chars stripped, secrets redacted, truncated) and labelled untrusted.

## Task record (all attributes required by the spec)

| Spec attribute | Field |
|---|---|
| Task ID | `task_id` (UUID4) |
| Requesting Agent | `requesting_agent` (+ `caller_chain`, `call_depth`, `parent_task_id`) |
| Project ID | `project_id` |
| Task Type | `task_type` (`implement, fix, refactor, test, docs, review, plan, deploy`) |
| Priority | `priority` 0-9 |
| Execution Status | `execution_status` (`pending_approval, queued, running, succeeded, failed, cancelled, timed_out, rejected`) |
| Approval Status | `approval_status` (`not_required, pending, approved, rejected`) + `approval_reasons` |
| Git Branch | `git_branch` = `agmcp/<task_id>`, `base_commit`, `head_commit` |
| Execution Logs | `task_logs` table, returned by `antigravity_result` (`log_tail`) |
| Resource Usage | `resource_usage{duration_seconds, input/output/thinking/cache_read/total_tokens, num_turns, peak_rss_kb}` |

`peak_rss_kb` samples `/proc/<pid>/status` of the runtime's main process once per second (Linux only, child processes not included).

## Adapter contract

```python
class Adapter:
    name: str
    async def health(self) -> HealthInfo                 # available, version, detail
    async def run(self, req: RunRequest, emit, cancel: asyncio.Event) -> RunResult
    # RunResult.status: succeeded | failed | cancelled | timed_out | auth_required
```

| Adapter | How it calls Antigravity | Cancel | Timeout | Session |
|---|---|---|---|---|
| `cli` (default) | `agy -p <prompt> --output-format stream-json --print-timeout <n>s --disable-slash-commands --mode plan|accept-edits [--sandbox] [--model] [--conversation]` | SIGINT to process group, SIGKILL after 10 s | `--print-timeout` + gateway wall clock (+60 s) | `--conversation <id>` |
| `acp` | `agy acp [--sandbox]`, `initialize` → `session/new` (or `session/load`) → `session/prompt`; gateway answers `session/request_permission` (read/search/think always; edit only for write tasks; everything else rejected); no fs/terminal client capabilities | `session/cancel` | gateway timer → `session/cancel` | `session/load` |
| `sdk` | `Agent(LocalAgentConfig(workspaces=[worktree], env=...))`, `agent.chat()` | asyncio task cancel | asyncio timer | `conversation_id` |
| `fake` | none | event | — | random id |

## Files

```
src/antigravity_gateway/
  app.py          ASGI app: FastAPI REST + mounted MCP Streamable HTTP + McpAuthGate
  mcp_server.py   the 9 MCP tools (schemas, annotations, error docs)
  service.py      orchestration, policy, queue, workers, approvals
  models.py       shared Pydantic models (tool inputs/outputs)
  errors.py       error catalogue (code → HTTP status, description)
  config.py       TOML config + env overrides
  db.py           SQLite store, hash-chained audit log
  gitops.py       worktrees, per-project locks
  security/       auth.py, ratelimit.py, redact.py, injection.py
  adapters/       base.py, cli.py, acp.py, sdk.py, fake.py, factory.py
```
