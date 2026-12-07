# Antigravity MCP Gateway

[English](README.en.md) | 日本語

Meta Muse、ChatGPT、Codex、GrokBot、Claude Code などの外部 AI エージェントから、Google Antigravity を共通の開発実行エージェントとして使うための独立した MCP / REST ゲートウェイです。Antigravity の公式インターフェース（CLI ヘッドレスモード、ACP、SDK）だけを使い、タスクの投入・管理・検証を一か所で行います。

> **状態表示のルール**: このリポジトリでは各機能を **Verified**（ここでテスト済み）、**Implemented-untested**（実装済み・未検証）、**Not available**（未実装）で区別します。詳細は [docs/verification.md](docs/verification.md)。

## 現在の状態（2026-12-07）

| 項目 | 状態 |
|---|---|
| MCP サーバー（Streamable HTTP / stdio）、9 ツール | **Verified**（Fake アダプターで実サーバー起動・ツール呼び出し） |
| REST API + OpenAPI 3.1（[docs/openapi.json](docs/openapi.json)） | **Verified** |
| SQLite、タスク属性、Git worktree 分離、プロジェクト排他ロック | **Verified** |
| トークン認証、権限スコープ、許可プロジェクト、レート制限、予算、再帰上限、監査ログ、Human-in-the-Loop | **Verified** |
| 実際の Antigravity CLI（agy 1.5.25）との接続 | 起動・フラグ受理・**未サインイン検出まで Verified**。実タスク実行は**未検証**（Google サインインが必要） |
| ACP（`agy acp`） | `initialize` ハンドシェイク **Verified（実機）**。セッション実行は**未検証** |
| SDK（`google-antigravity` 0.1.24） | インストール・認証不足時のエラー処理 **Verified**。実行は**未検証**（API キーが必要） |
| Docker / docker-compose | **未検証**（このマシンに Docker がないため。CI でビルドとスモークテストを実行する設定済み） |
| OAuth 2.1 | **Not available**（静的トークン認証のみ） |
| GitHub Issues 承認制ブリッジ | **設計のみ**（[docs/clients/github-issues-bridge.md](docs/clients/github-issues-bridge.md)） |

## 仕組み

```
AI クライアント ──MCP(/mcp) or REST(/v1)──> Gateway ──(CLI | ACP | SDK)──> Antigravity
                                        │
                     認証・権限・予算・承認・監査 / タスクごとの git worktree（ブランチ agmcp/<task_id>）
```

* タスクは対象リポジトリの **worktree** で実行され、元のチェックアウトは変更されません。結果はブランチ `agmcp/<task_id>` に残り、ゲートウェイは push も merge もしません。
* 同じプロジェクトへの書き込みタスクは排他ロックで直列化されます（plan / review は並列可）。
* deploy、破壊的な指示、プロンプトインジェクションの疑いがあるタスクは、**人間の承認**があるまで実行されません。

構成図: [docs/architecture.md](docs/architecture.md) ／ セキュリティ設計: [docs/security.md](docs/security.md) ／ 調査結果（Antigravity 公式 IF）: [docs/research.md](docs/research.md)

## MCP ツール

| ツール | 内容 |
|---|---|
| `antigravity_health` | ゲートウェイ／ランタイムの状態 |
| `antigravity_projects` | 使えるプロジェクトとテストスイート名 |
| `antigravity_submit` | 開発タスクを投入（implement / fix / refactor / test / docs / review / plan / deploy） |
| `antigravity_plan` | 読み取り専用の計画タスク |
| `antigravity_status` | タスクの状態（実行・承認・ブランチ・使用量） |
| `antigravity_result` | 応答（サニタイズ済み・非信頼データ）とログ |
| `antigravity_test` | 事前登録したテストコマンドを worktree で実行 |
| `antigravity_diff` | ベースからの差分 |
| `antigravity_cancel` | キャンセル（実行中は SIGINT → SIGKILL） |

各ツールは入力・出力スキーマとエラー定義（`UNAUTHENTICATED`, `FORBIDDEN`, `PROJECT_NOT_ALLOWED`, `NOT_FOUND`, `INVALID_ARGUMENT`, `INVALID_STATE`, `RATE_LIMITED`, `BUDGET_EXCEEDED`, `RECURSION_LIMIT`, `APPROVAL_REQUIRED`, `RUNTIME_UNAVAILABLE`, `TIMEOUT`, `INTERNAL`）を持ちます。

## クイックスタート（ローカル）

```bash
git clone https://github.com/Takzin1/Antigravity-MCP-Gateway && cd Antigravity-MCP-Gateway
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"            # SDK アダプターも使うなら ".[dev,sdk]"
python -m pytest -q                # 36 passed, 2 skipped（実 agy テストは AGMCP_REAL_AGY=1 で有効）

agmcp new-token                    # クライアントごとに発行。設定には token_sha256 だけを書く
cp examples/gateway.example.toml gateway.toml   # projects と agents を編集
agmcp serve --config gateway.toml  # http://127.0.0.1:8765/mcp と /v1
```

Antigravity を使わずに動作確認するなら `[runtime] adapter = "fake"`、または `python scripts/smoke_live.py`。

### 実際の Antigravity で使うために必要なこと

1. Antigravity CLI をインストール: `curl -fsSL https://antigravity.google/cli/install.sh | bash`
2. **一度だけ対話的にサインイン**: ターミナルで `agy` を起動（または `agy acp --login`）し、ブラウザで Google ログイン。ゲートウェイは認証情報を一切扱いません。SDK アダプターを使う場合は `GEMINI_API_KEY` などを設定。
3. `python scripts/real_agy_probe.py cli` が `status=succeeded` になれば実ランタイム接続完了。

### Docker（未検証）

```bash
cp examples/gateway.example.toml gateway.toml && mkdir -p repos
docker compose build && docker compose run --rm gateway agy   # コンテナ内で一度サインイン
docker compose up -d
```

## REST API

`GET /healthz`、`GET /v1/health`、`GET /v1/projects`、`POST /v1/tasks`、`POST /v1/plans`、`GET /v1/tasks`、`GET /v1/tasks/{id}`、`GET /v1/tasks/{id}/result`、`GET /v1/tasks/{id}/diff`、`POST /v1/tasks/{id}/test?suite=`、`POST /v1/tasks/{id}/cancel`、`POST /v1/tasks/{id}/approval`（人間のみ）、`GET /v1/audit`。仕様は [docs/openapi.json](docs/openapi.json)。

## 各 AI への接続

[docs/clients/](docs/clients/README.md): [Claude Code](docs/clients/claude-code.md) ・ [Codex](docs/clients/codex.md) ・ [GrokBot](docs/clients/grokbot.md) ・ [Meta Muse](docs/clients/meta-muse.md) ・ [ChatGPT](docs/clients/chatgpt.md) ・ [GitHub Issues ブリッジ](docs/clients/github-issues-bridge.md)

## ライセンス

Apache-2.0
