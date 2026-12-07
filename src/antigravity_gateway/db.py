"""SQLite persistence: tasks, task logs, tamper-evident audit log, budget counters."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  requesting_agent TEXT NOT NULL,
  project_id TEXT NOT NULL,
  task_type TEXT NOT NULL,
  priority INTEGER NOT NULL,
  prompt TEXT NOT NULL,
  status TEXT NOT NULL,
  approval_status TEXT NOT NULL,
  approval_reasons TEXT NOT NULL DEFAULT '[]',
  approved_by TEXT,
  git_branch TEXT,
  base_commit TEXT,
  head_commit TEXT,
  worktree_path TEXT,
  adapter TEXT NOT NULL,
  conversation_id TEXT,
  parent_task_id TEXT,
  call_depth INTEGER NOT NULL DEFAULT 0,
  caller_chain TEXT NOT NULL DEFAULT '[]',
  flags TEXT NOT NULL DEFAULT '[]',
  timeout_s INTEGER NOT NULL,
  response TEXT,
  structured_output TEXT,
  usage TEXT NOT NULL DEFAULT '{}',
  error_code TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS tasks_agent ON tasks(requesting_agent, created_at);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status);
CREATE TABLE IF NOT EXISTS task_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL,
  ts TEXT NOT NULL,
  level TEXT NOT NULL,
  kind TEXT NOT NULL,
  message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS task_logs_task ON task_logs(task_id, id);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  project_id TEXT,
  task_id TEXT,
  outcome TEXT NOT NULL,
  detail TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget (
  agent TEXT NOT NULL,
  day TEXT NOT NULL,
  tasks INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (agent, day)
);
"""

JSON_FIELDS = {"approval_reasons", "caller_chain", "flags", "usage", "structured_output"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- tasks ----------
    def insert_task(self, row: dict[str, Any]) -> None:
        row = {k: (json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS else v) for k, v in row.items()}
        cols = ",".join(row)
        qs = ",".join("?" for _ in row)
        with self._lock:
            self._conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({qs})", list(row.values()))

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        sets = ",".join(f"{k}=?" for k in fields)
        vals = [json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS else v for k, v in fields.items()]
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {sets} WHERE id=?", [*vals, task_id])

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self._decode(r) if r else None

    def list_tasks(self, *, status: str | None = None, agent: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM tasks WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if agent:
            q += " AND requesting_agent=?"
            args.append(agent)
        q += " ORDER BY created_at DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [self._decode(r) for r in rows]

    def count_active(self, agent: str) -> int:
        with self._lock:
            r = self._conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE requesting_agent=? AND status IN ('queued','running','pending_approval')",
                (agent,),
            ).fetchone()
        return int(r[0])

    @staticmethod
    def _decode(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        for k in JSON_FIELDS:
            if d.get(k) is not None:
                d[k] = json.loads(d[k])
        return d

    # ---------- logs ----------
    def add_log(self, task_id: str, level: str, kind: str, message: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO task_logs (task_id, ts, level, kind, message) VALUES (?,?,?,?,?)",
                (task_id, now_iso(), level, kind, message),
            )

    def tail_logs(self, task_id: str, n: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, level, kind, message FROM task_logs WHERE task_id=? ORDER BY id DESC LIMIT ?",
                (task_id, n),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---------- audit (hash chained) ----------
    def audit(self, actor: str, action: str, outcome: str, *, project_id: str | None = None,
              task_id: str | None = None, detail: dict[str, Any] | None = None) -> dict[str, Any]:
        detail_s = json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)
        with self._lock:
            last = self._conn.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
            prev = last[0] if last else "0" * 64
            ts = now_iso()
            payload = json.dumps([ts, actor, action, project_id, task_id, outcome, detail_s, prev], ensure_ascii=False)
            h = hashlib.sha256(payload.encode()).hexdigest()
            self._conn.execute(
                "INSERT INTO audit (ts, actor, action, project_id, task_id, outcome, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?)",
                (ts, actor, action, project_id, task_id, outcome, detail_s, prev, h),
            )
        return {"ts": ts, "actor": actor, "action": action, "project_id": project_id, "task_id": task_id,
                "outcome": outcome, "detail": detail or {}, "prev_hash": prev, "hash": h}

    def audit_entries(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in reversed(rows):
            d = dict(r)
            d["detail"] = json.loads(d["detail"])
            out.append(d)
        return out

    def verify_audit_chain(self) -> tuple[bool, int]:
        """Recompute the hash chain. Returns (ok, entries_checked)."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM audit ORDER BY id").fetchall()
        prev = "0" * 64
        for r in rows:
            payload = json.dumps([r["ts"], r["actor"], r["action"], r["project_id"], r["task_id"], r["outcome"], r["detail"], prev], ensure_ascii=False)
            if r["prev_hash"] != prev or hashlib.sha256(payload.encode()).hexdigest() != r["hash"]:
                return False, len(rows)
            prev = r["hash"]
        return True, len(rows)

    # ---------- budgets ----------
    def budget_get(self, agent: str) -> dict[str, int]:
        with self._lock:
            r = self._conn.execute("SELECT tasks, tokens FROM budget WHERE agent=? AND day=?", (agent, today())).fetchone()
        return {"tasks": r[0], "tokens": r[1]} if r else {"tasks": 0, "tokens": 0}

    def budget_add(self, agent: str, *, tasks: int = 0, tokens: int = 0) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO budget (agent, day, tasks, tokens) VALUES (?,?,?,?) "
                "ON CONFLICT(agent, day) DO UPDATE SET tasks=tasks+excluded.tasks, tokens=tokens+excluded.tokens",
                (agent, today(), tasks, tokens),
            )
