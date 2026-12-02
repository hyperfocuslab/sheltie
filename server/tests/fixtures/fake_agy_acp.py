"""가짜 `agy acp`(1.5.22 실측 메시지 모양): stdio JSON-RPC, 한 줄에 메시지 하나.
FAKE_ACP_LOG(받은 메시지를 줄마다 JSON으로 덧붙임), FAKE_ACP_SID(session/new가 주는 id), FAKE_ACP_NO_LOAD(load 거절).
prompt 글로 동작을 고른다: "ask <tool> [always]"는 권한을 묻고 답을 기다린다, "slow"는 취소될 때까지 끈다,
그 밖은 답 한 줄 쓰고 end_turn."""
import json
import os
import sys
import threading

LOG = os.environ.get("FAKE_ACP_LOG")
SID = os.environ.get("FAKE_ACP_SID", "00000000-0000-4000-8000-000000000001")
out_lock = threading.Lock()
cancel = threading.Event()
waiters = {}


def log(rec):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(rec, pid=os.getpid()), ensure_ascii=False) + "\n")


def send(obj):
    with out_lock:
        sys.stdout.write(json.dumps(dict({"jsonrpc": "2.0"}, **obj), ensure_ascii=False) + "\n")
        sys.stdout.flush()


def turn(rid, params):
    text = params["prompt"][0]["text"]
    stop = "end_turn"
    if text.startswith("ask "):
        parts = text.split()
        tool = parts[1]
        opts = [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}]
        if "always" in parts:
            opts.append({"optionId": "allow_all", "name": "Allow this session", "kind": "allow_always"})
        opts.append({"optionId": "deny", "name": "Deny", "kind": "reject_once"})
        args = ({"CommandLine": "touch made.txt"} if tool == "run_command"
                else {"Path": "/w/hello.txt", "Content": "시험"})
        ev = threading.Event()
        waiters["perm"] = {"ev": ev}
        send({"id": "jetski-acp-front:2", "method": "session/request_permission", "params": {
            "sessionId": SID, "toolCall": {"sessionUpdate": "tool_call", "toolCallId": "call_1", "name": tool,
                                           "args": args, "status": "pending", "kind": "edit", "title": "File hello.txt",
                                           "rawInput": args}, "options": opts}})
        ev.wait(20)
        outcome = waiters["perm"].get("outcome")
        log({"event": "outcome", "outcome": outcome})
        if outcome and outcome.get("outcome") == "cancelled":
            stop = "cancelled"
    elif text == "slow":
        if cancel.wait(20):
            stop = "cancelled"
        cancel.clear()
    else:
        send({"method": "session/update", "params": {"sessionId": SID, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}})
    send({"id": rid, "result": {"stopReason": stop, "usage": {}}})


def main():
    log({"event": "start", "argv": sys.argv[1:], "cwd": os.getcwd()})
    for line in sys.stdin:
        if not line.strip():
            continue
        m = json.loads(line)
        log({"event": "in", "method": m.get("method"), "params": m.get("params"), "id": m.get("id")})
        meth = m.get("method")
        if meth == "initialize":
            send({"id": m["id"], "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
        elif meth == "session/new":
            send({"id": m["id"], "result": {"sessionId": SID}})
        elif meth in ("session/load", "session/resume"):
            if os.environ.get("FAKE_ACP_NO_LOAD"):
                send({"id": m["id"], "error": {"code": -32601, "message": "no load"}})
            else:
                send({"id": m["id"], "result": {}})
        elif meth == "session/prompt":
            threading.Thread(target=turn, args=(m["id"], m["params"]), daemon=True).start()
        elif meth == "session/cancel":
            cancel.set()
        elif meth is None and "perm" in waiters and m.get("id") == "jetski-acp-front:2":
            waiters["perm"]["outcome"] = (m.get("result") or {}).get("outcome")
            waiters["perm"]["ev"].set()


main()
