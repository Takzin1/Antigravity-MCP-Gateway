import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from antigravity_gateway.adapters.acp import AcpAdapter, choose_permission
from antigravity_gateway.adapters.base import RunRequest
from antigravity_gateway.adapters.cli import CliAdapter, build_argv

STUB = str(Path(__file__).parent / "fixtures" / "stub_agy.py")


def req(tmp_path, prompt, mode="edit", timeout=60):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    env["STUB_ARGV_FILE"] = str(tmp_path / "argv.json")
    return RunRequest("t-1", prompt, tmp_path, mode, timeout, env)


def test_build_argv_documented_flags(tmp_path):
    r = req(tmp_path, "do it", mode="plan")
    r.model, r.conversation_id = "gemini-x", "conv-1"
    argv = build_argv("agy", r, sandbox=True, edit_mode="accept-edits", skip_permissions=False)
    assert argv[:3] == ["agy", "-p", "do it"]
    for flag in ("--output-format", "--print-timeout", "--sandbox", "--model", "--conversation"):
        assert flag in argv
    assert argv[argv.index("--mode") + 1] == "plan"
    assert "--dangerously-skip-permissions" not in argv
    # --disable-slash-commands would turn --mode plan into a no-op in agy 1.5.25
    assert "--disable-slash-commands" not in argv
    r.mode = "edit"
    a2 = build_argv("agy", r, sandbox=False, edit_mode="accept-edits", skip_permissions=False)
    assert a2[a2.index("--mode") + 1] == "accept-edits" and "--sandbox" not in a2


def test_build_argv_never_starts_prompt_with_slash(tmp_path):
    for prompt in ("/plan do x", "  /compact", "/help"):
        argv = build_argv("agy", req(tmp_path, prompt), sandbox=True, edit_mode="accept-edits", skip_permissions=False)
        assert not argv[2].lstrip().startswith("/") and prompt in argv[2]


async def test_cli_adapter_parses_stream_json(tmp_path):
    ev = []
    res = await CliAdapter(STUB).run(req(tmp_path, "hello"), ev.append, asyncio.Event())
    assert res.status == "succeeded"
    assert res.conversation_id == "c3b66b04-872b-4fbe-a3a4-058a026ef20a"
    assert res.usage["total_tokens"] == 16 and res.usage["cache_read_tokens"] == 2
    assert "ghp_" not in res.response and "[REDACTED]" in res.response  # output redaction
    assert any("tool=write_to_file" in e.message for e in ev)
    assert (tmp_path / "x.txt").exists()


async def test_cli_adapter_error_status(tmp_path):
    res = await CliAdapter(STUB).run(req(tmp_path, "STUB_ERROR"), lambda e: None, asyncio.Event())
    assert res.status == "failed" and res.error == "boom"


async def test_cli_adapter_auth_detection(tmp_path):
    res = await asyncio.wait_for(CliAdapter(STUB).run(req(tmp_path, "STUB_AUTH"), lambda e: None, asyncio.Event()), 20)
    assert res.status == "auth_required"


async def test_cli_adapter_cancel_sends_sigint(tmp_path):
    cancel = asyncio.Event()
    task = asyncio.create_task(CliAdapter(STUB).run(req(tmp_path, "STUB_SLOW"), lambda e: None, cancel))
    await asyncio.sleep(1.0)
    cancel.set()
    res = await asyncio.wait_for(task, 20)
    assert res.status == "cancelled"


async def test_cli_adapter_missing_binary(tmp_path):
    a = CliAdapter("/nonexistent/agy")
    assert (await a.health()).available is False
    assert (await a.run(req(tmp_path, "x"), lambda e: None, asyncio.Event())).status == "failed"


def test_acp_permission_policy():
    opts = [{"optionId": "y", "kind": "allow_once"}, {"optionId": "n", "kind": "reject_once"}]
    assert choose_permission("edit", {"toolCall": {"kind": "edit"}, "options": opts})["outcome"]["optionId"] == "y"
    assert choose_permission("edit", {"toolCall": {"kind": "execute"}, "options": opts})["outcome"]["optionId"] == "n"
    assert choose_permission("plan", {"toolCall": {"kind": "edit"}, "options": opts})["outcome"]["optionId"] == "n"
    assert choose_permission("plan", {"toolCall": {"kind": "fetch"}, "options": opts})["outcome"]["optionId"] == "n"
    assert choose_permission("edit", {"toolCall": {"kind": "edit"}, "options": []})["outcome"]["outcome"] == "cancelled"


async def test_acp_adapter_against_stub(tmp_path):
    a = AcpAdapter(STUB, sandbox=False)
    h = await a.health()
    assert h.available
    res = await a.run(req(tmp_path, "go"), lambda e: None, asyncio.Event())
    assert res.status == "succeeded" and res.response == "done: edit=y execute=n"
    cancel = asyncio.Event()
    t = asyncio.create_task(a.run(req(tmp_path, "ACP_SLOW"), lambda e: None, cancel))
    await asyncio.sleep(1.0)
    cancel.set()
    assert (await asyncio.wait_for(t, 20)).status == "cancelled"


REAL = shutil.which("agy")


@pytest.mark.skipif(not REAL or os.environ.get("AGMCP_REAL_AGY") != "1", reason="real agy not requested (set AGMCP_REAL_AGY=1)")
async def test_real_agy_flags_accepted_and_auth_reported(tmp_path):
    """Against the real Antigravity CLI: our argv must parse (no 'flags provided but not defined' /
    'unrecognized'), and an unsigned-in CLI must be reported as auth_required, not hang."""
    ev = []
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    r = RunRequest("t-real", "Say hi", tmp_path, "plan", 60, env)
    res = await asyncio.wait_for(CliAdapter(REAL).run(r, ev.append, asyncio.Event()), 90)
    msgs = " ".join(e.message for e in ev)
    assert "not defined" not in msgs and "unrecognized" not in msgs
    if res.status == "auth_required":
        pytest.skip("real agy is installed but not signed in (expected on CI); flags accepted")
    assert res.status == "succeeded"


@pytest.mark.skipif(not REAL or os.environ.get("AGMCP_REAL_AGY") != "1", reason="real agy not requested")
async def test_real_agy_acp_initialize():
    h = await AcpAdapter(REAL).health()
    assert h.available and "protocolVersion=1" in h.detail


def test_plan_mode_allows_only_readonly_commands_via_session_settings(tmp_path):
    import json as _json
    r = req(tmp_path, "x", mode="plan")
    argv = build_argv("agy", r, sandbox=True, edit_mode="accept-edits", skip_permissions=False)
    cfg = _json.loads(argv[argv.index("--settings") + 1])
    allow = cfg["permissions"]["allow"]
    assert "command(ls)" in allow and not any(w in a for a in allow for w in ("rm", "touch", "sh", "curl", "git push"))
    r.mode = "edit"
    assert "--settings" not in build_argv("agy", r, sandbox=True, edit_mode="accept-edits", skip_permissions=False)


def test_plan_artifact_reads_only_valid_conversation_ids(tmp_path):
    from antigravity_gateway.adapters.cli import plan_artifact
    cid = "11111111-2222-3333-4444-555555555555"
    d = tmp_path / ".gemini" / "antigravity-cli" / "brain" / cid
    d.mkdir(parents=True)
    (d / "implementation_plan.md").write_text("PLAN")
    assert plan_artifact(cid, str(tmp_path)) == "PLAN"
    assert plan_artifact("../../etc/passwd", str(tmp_path)) is None
    assert plan_artifact(None, str(tmp_path)) is None
