"""가짜 ACP 어댑터(claude-agent-acp 0.114.0·codex-acp 2.13.0 실측 메시지 모양): stdio JSON-RPC, 한 줄에 메시지 하나.
환경: FAKE_ACP_LOG(받은 메시지를 줄마다 JSON으로 덧붙임), FAKE_ACP_SID(session/new가 주는 id),
FAKE_ACP_MODE(session/new·load가 알리는 currentModeId), FAKE_ACP_NO_SET_MODE(set_mode 거절),
FAKE_ACP_GRANDCHILD(시작 때 SIGTERM을 무시하는 손자 프로세스를 띄우고 pid를 로그에 남김, "session"이면 손자가
자기 프로세스 그룹).
prompt 글로 동작을 고른다: "ask <Write|Bash> [always]"는 Claude 모양 권한 요청, "ask-codex"는 Codex 파일 변경 권한
요청(답을 기다린다), "late"는 권한을 묻고 답을 기다리지 않고 턴을 끝낸다, "slow"는 취소될 때까지 끈다, "fail"은 오류 응답,
"die"는 손자를 남긴 채 바로 끝난다, 그 밖은 usage_update와 답 한 줄을 쓰고 end_turn."""
import json
import os
import signal
import subprocess
import sys
import threading

LOG = os.environ.get("FAKE_ACP_LOG")
SID = os.environ.get("FAKE_ACP_SID", "dbc10b8b-8d2b-4d49-9cb7-28819538b821")
ENV_KEYS = ("CLAUDE_CODE_EXECUTABLE", "CODEX_PATH", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
            "CODEX_API_KEY")
out_lock = threading.Lock()
cancel = threading.Event()
waiters = {}
nperm = [0]


def log(rec):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(rec, pid=os.getpid()), ensure_ascii=False) + "\n")


def send(obj):
    with out_lock:
        sys.stdout.write(json.dumps(dict({"jsonrpc": "2.0"}, **obj), ensure_ascii=False) + "\n")
        sys.stdout.flush()


def modes():
    m = os.environ.get("FAKE_ACP_MODE")
    return {"modes": {"currentModeId": m, "availableModes": [{"id": m}]}} if m else {}


def ask(tc, opts):
    nperm[0] += 1
    rid = "perm-%d" % nperm[0]
    ev = threading.Event()
    waiters[rid] = {"ev": ev}
    send({"id": rid, "method": "session/request_permission",
          "params": {"sessionId": SID, "toolCall": tc, "options": opts}})
    return rid, ev


def claude_opts(always):
    opts = [{"optionId": "allow-once", "name": "Yes", "kind": "allow_once"}]
    if always:
        opts.append({"optionId": "allow-with-updates", "name": "Yes, allow all edits during this session",
                     "kind": "allow_always"})
    opts.append({"optionId": "reject", "name": "No", "kind": "reject_once"})
    return opts


def turn(rid, params):
    text = params["prompt"][0]["text"]
    stop = "end_turn"
    if text.startswith("ask"):
        parts = text.split()
        if parts[0] == "ask-codex":
            tc = {"toolCallId": "call_1", "title": "Edit files", "kind": "edit", "status": "pending",
                  "locations": [{"path": "/w/hello.txt"}]}
            opts = [{"optionId": "allow_once", "name": "Yes, proceed", "kind": "allow_once"},
                    {"optionId": "allow_for_session", "name": "Yes, and don't ask again for these files",
                     "kind": "allow_always"},
                    {"optionId": "cancel", "name": "No, and tell Codex what to do differently",
                     "kind": "reject_once"}]
        else:
            tool = parts[1]
            raw = ({"command": "touch made.txt", "description": "Make a file"} if tool == "Bash"
                   else {"file_path": "/w/hello.txt", "content": "hi\n"})
            tc = {"toolCallId": "toolu_1", "name": tool, "status": "pending", "rawInput": raw,
                  "title": "Write hello.txt" if tool == "Write" else "touch made.txt",
                  "kind": "edit" if tool == "Write" else "execute"}
            opts = claude_opts("always" in parts)
        prid, ev = ask(tc, opts)
        ev.wait(20)
        outcome = waiters[prid].get("outcome")
        log({"event": "outcome", "outcome": outcome})
        if outcome and outcome.get("outcome") == "cancelled":
            stop = "cancelled"
    elif text == "late":
        ask({"toolCallId": "toolu_2", "name": "Bash", "status": "pending", "rawInput": {"command": "ls"},
             "title": "ls", "kind": "execute"}, claude_opts(False))
        threading.Event().wait(0.3)
    elif text == "slow":
        if cancel.wait(20):
            stop = "cancelled"
        cancel.clear()
    elif text == "die":
        log({"event": "dying"})
        os._exit(0)
    elif text == "fail":  # codex-acp 사용 한도 응답 모양(바깥 Internal error, 사유는 data.message)
        send({"id": rid, "error": {"code": -32603, "message": "Internal error", "data": {
            "message": "You've hit your usage limit.", "codexErrorInfo": "usageLimitExceeded"}}})
        return
    else:
        send({"method": "session/update", "params": {"sessionId": SID, "update": {
            "sessionUpdate": "usage_update", "used": 1234, "size": 1000000,
            "_meta": {"_claude/model": "claude-fake-1"}}}})
        send({"method": "session/update", "params": {"sessionId": SID, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}})
    send({"id": rid, "result": {"stopReason": stop}})


def main():
    log({"event": "start", "argv": sys.argv[1:], "cwd": os.getcwd(),
         "env": {k: os.environ.get(k) for k in ENV_KEYS}})
    if os.environ.get("FAKE_ACP_GRANDCHILD"):
        # "session"이면 손자가 자기 세션·그룹을 만든다(Claude Code가 도구 명령을 zsh -c로 따로 띄우는 모양)
        gc = subprocess.Popen([sys.executable, "-c",
                               "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
                              start_new_session=os.environ.get("FAKE_ACP_GRANDCHILD") == "session",
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        log({"event": "grandchild", "gpid": gc.pid})
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    for line in sys.stdin:
        if not line.strip():
            continue
        m = json.loads(line)
        log({"event": "in", "method": m.get("method"), "params": m.get("params"), "id": m.get("id")})
        meth = m.get("method")
        if meth == "initialize":
            send({"id": m["id"], "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
        elif meth == "session/new":
            send({"id": m["id"], "result": dict({"sessionId": SID}, **modes())})
        elif meth in ("session/load", "session/resume"):
            send({"id": m["id"], "result": modes()})
        elif meth == "session/set_mode":
            if os.environ.get("FAKE_ACP_NO_SET_MODE"):
                send({"id": m["id"], "error": {"code": -32602, "message": "Invalid params"}})
            else:
                send({"id": m["id"], "result": {}})
        elif meth == "session/prompt":
            threading.Thread(target=turn, args=(m["id"], m["params"]), daemon=True).start()
        elif meth == "session/cancel":
            cancel.set()
        elif meth is None and m.get("id") in waiters:
            waiters[m["id"]]["outcome"] = (m.get("result") or {}).get("outcome")
            waiters[m["id"]]["ev"].set()


main()
