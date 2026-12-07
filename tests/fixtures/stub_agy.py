#!/usr/bin/env python3
"""Stub of `agy` that emits the documented headless stream-json format
(https://antigravity.google/docs/cli/headless/). Used only to test the CLI adapter's
parsing, cancellation and timeout handling without a signed-in Antigravity."""
import json
import os
import signal
import sys
import time

argv = sys.argv[1:]
if argv == ["--version"]:
    print("0.0.0-stub")
    sys.exit(0)
if argv and argv[0] == "acp":
    # minimal ACP agent
    sid = "stub-session"
    for line in sys.stdin:
        m = json.loads(line)
        meth, mid, params = m.get("method"), m.get("id"), m.get("params", {})
        def send(o):
            sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
        if meth == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": 1, "agentInfo": {"name": "stub", "version": "0"}, "agentCapabilities": {"loadSession": False}}})
        elif meth == "session/new":
            send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": sid}})
        elif meth == "session/prompt":
            text = params["prompt"][0]["text"]
            # ask for two permissions: an edit and a shell command
            send({"jsonrpc": "2.0", "id": 900, "method": "session/request_permission", "params": {"sessionId": sid,
                  "toolCall": {"toolCallId": "c1", "kind": "edit", "title": "write a.txt"},
                  "options": [{"optionId": "y", "name": "Allow", "kind": "allow_once"}, {"optionId": "n", "name": "Deny", "kind": "reject_once"}]}})
            r1 = json.loads(sys.stdin.readline())
            send({"jsonrpc": "2.0", "id": 901, "method": "session/request_permission", "params": {"sessionId": sid,
                  "toolCall": {"toolCallId": "c2", "kind": "execute", "title": "rm -rf /"},
                  "options": [{"optionId": "y", "name": "Allow", "kind": "allow_once"}, {"optionId": "n", "name": "Deny", "kind": "reject_once"}]}})
            r2 = json.loads(sys.stdin.readline())
            decisions = f"edit={r1['result']['outcome'].get('optionId')} execute={r2['result']['outcome'].get('optionId')}"
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done: " + decisions}}}})
            if "ACP_SLOW" in text:
                for line2 in sys.stdin:
                    m2 = json.loads(line2)
                    if m2.get("method") == "session/cancel":
                        send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "cancelled"}})
                        break
            else:
                send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}})
    sys.exit(0)

prompt = argv[argv.index("-p") + 1]
with open(os.environ.get("STUB_ARGV_FILE", os.devnull), "w") as f:
    json.dump(argv, f)
if "STUB_AUTH" in prompt:
    print("Authentication required. Please visit the URL to log in:", file=sys.stderr, flush=True)
    time.sleep(60)
    sys.exit(1)
conv = "c3b66b04-872b-4fbe-a3a4-058a026ef20a"
def out(o):
    print(json.dumps(o), flush=True)
out({"event": "init", "conversation_id": conv, "init": {"cwd": os.getcwd(), "tools": ["run_command", "write_to_file"], "permission_mode": "request-review"}})
out({"event": "step_update", "step_update": {"conversation_id": conv, "step_index": 0, "state": "DONE", "step_type": "user_input"}})
if "STUB_SLOW" in prompt:
    def on_int(*_):
        out({"event": "result", "result": {"conversation_id": conv, "status": "INTERRUPTED", "response": "partial", "duration_seconds": 1, "num_turns": 1, "usage": {}}})
        sys.exit(130)
    signal.signal(signal.SIGINT, on_int)
    time.sleep(60)
out({"event": "step_update", "step_update": {"conversation_id": conv, "step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "write_to_file",
     "tool_info": {"name": "write_to_file", "parameters": {"TargetFile": "x.txt"}, "output": "ok"}}})
with open("x.txt", "w") as f:
    f.write("stub change\n")
out({"event": "step_update", "step_update": {"conversation_id": conv, "step_index": 3, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "Hello "}})
out({"event": "step_update", "step_update": {"conversation_id": conv, "step_index": 3, "state": "DONE", "step_type": "agent_response", "text_delta": "world"}})
status = "ERROR" if "STUB_ERROR" in prompt else "SUCCESS"
res = {"conversation_id": conv, "status": status, "response": "Hello world ghp_" + "a" * 36, "duration_seconds": 1.5, "num_turns": 1,
       "usage": {"input_tokens": 10, "output_tokens": 5, "thinking_tokens": 1, "cache_read_tokens": 2, "total_tokens": 16}}
if status == "ERROR":
    res["error"] = "boom"
out({"event": "result", "result": res})
