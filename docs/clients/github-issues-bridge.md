# Approval-gated GitHub Issues bridge (design only, not implemented)

For clients that cannot speak MCP or hold a gateway token (Meta Muse app, ChatGPT without OAuth), requests travel as
GitHub issues in a private control repository and only run after a human approves them.

```mermaid
sequenceDiagram
    participant C as Client (Muse app / ChatGPT)
    participant GH as GitHub control repo (private)
    participant H as Human operator
    participant B as Bridge worker
    participant G as Gateway REST
    C->>GH: open issue (template: project, task_type, prompt) + label agmcp:request
    H->>GH: review, add label agmcp:approved (only repo maintainers can label)
    B->>GH: poll issues with agmcp:approved and not agmcp:submitted
    B->>B: verify labeler is in allowlist (GitHub API events), parse template
    B->>G: POST /v1/tasks (bridge token, X-Agmcp-Caller-Chain: github-issues,<client>)
    G-->>B: task_id
    B->>GH: comment task_id, label agmcp:submitted
    loop until terminal
        B->>G: GET /v1/tasks/{id}
    end
    B->>GH: comment status, files changed, test result (sanitized, truncated), label agmcp:done
```

Rules:

* The bridge token has only `tasks:submit`, `tasks:read`, `tasks:diff`, `tasks:test` on the projects that repo controls.
* The approval check reads the issue's label events and accepts `agmcp:approved` only from an allowlisted GitHub login;
  edits to the issue body after approval invalidate it (compare `updated_at` / body hash recorded at approval time).
* The issue body is untrusted text and goes to the gateway as `prompt` (the gateway's injection scan still applies; a
  flagged task additionally waits for gateway-side approval).
* Results posted back are sanitized and truncated; diffs are linked by branch name, not pasted.
* Implementation options: a scheduled GitHub Action that reaches the gateway through a tunnel, or a small poller next to
  the gateway (preferred: the gateway stays private).
