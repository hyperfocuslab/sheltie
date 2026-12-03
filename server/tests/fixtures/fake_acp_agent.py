"""가짜 ACP 어댑터(claude-agent-acp 0.114.0·codex-acp 2.13.0 실측 메시지 모양): stdio JSON-RPC, 한 줄에 메시지 하나.
환경: FAKE_ACP_LOG(받은 메시지를 줄마다 JSON으로 덧붙임), FAKE_ACP_SID(session/new가 주는 id),
FAKE_ACP_MODE(session/new·load가 알리는 currentModeId), FAKE_ACP_NO_SET_MODE(set_mode 거절),
FAKE_ACP_GRANDCHILD(시작 때 SIGTERM을 무시하는 손자 프로세스를 띄우고 pid를 로그에 남김, "session"이면 손자가
자기 프로세스 그룹).
prompt 글로 동작을 고른다: "ask <Write|Bash> [always]"는 Claude 모양 권한 요청, "ask-codex"는 Codex 파일 변경 권한
요청(답을 기다린다), "late"는 권한을 묻고 답을 기다리지 않고 턴을 끝낸다, "slow"는 취소될 때까지 끈다, "fail"은 오류 응답,
"die"는 손자를 남긴 채 바로 끝난다, 그 밖은 usage_update와 답 한 줄을 쓰고 end_turn.
FAKE_ACP_STYLE(copilot·opencode·qwen·gemini·cursor)이면 CLI 자체 ACP(2026-12-03 실측 jsonl) 모양: session/new의
modes·configOptions, "perm"은 그 에이전트의 권한 요청 선택지(optionId)로 묻는다. opencode는 fs/write_text_file 요청,
qwen은 craft/drainMidTurnQueue 요청과 qwen/notify 알림을 먼저 보낸다(우리 답은 event "reply"로 남김).
FAKE_ACP_ALLOW_ALL(copilot allow_all 현재 값), FAKE_ACP_NO_SET_CONFIG(set_config_option 거절), FAKE_ACP_SIZE(usage size),
FAKE_ACP_DIE_ONCE(파일 경로: 처음 한 번은 initialize 전에 끝남), FAKE_ACP_CONFIG(스타일 없는 Claude 모양에 모델·노력
configOptions를 더함). grok 스타일(실측 1.0.100): initialize authMethods(FAKE_ACP_AUTH_METHODS, 쉼표), authenticate
전 session/new·load는 -32000 Authentication required, modes 없음, configOptions model·reasoning_effort, "perm"은
_x.ai/ 알림·요청(id 있음)을 먼저 보낸다. argv가 "inspect"면 grok inspect --json 흉내(inspect()). session/set_mode·set_config_option으로 바꾼 값은 이 프로세스 안에서 기억해 다음 응답에 싣는다
(set_config_option 응답은 실측처럼 전체 configOptions)."""
import json
import os
import signal
import subprocess
import sys
import threading

LOG = os.environ.get("FAKE_ACP_LOG")
SID = os.environ.get("FAKE_ACP_SID", "dbc10b8b-8d2b-4d49-9cb7-28819538b821")
ENV_KEYS = ("CLAUDE_CODE_EXECUTABLE", "CODEX_PATH", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
            "CODEX_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_APPLICATION_CREDENTIALS", "CURSOR_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "DASHSCOPE_API_KEY",
            "OPENROUTER_API_KEY", "AWS_BEARER_TOKEN_BEDROCK", "OPENCODE_CONFIG_CONTENT", "GITHUB_TOKEN",
            "XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "GROK_API_KEY", "_GROK_CLAUDE_MARKER_OVERRIDE",
            "GROK_REMEMBER_TOOL_APPROVALS")
STYLE = os.environ.get("FAKE_ACP_STYLE")
COPILOT_MODE = "https://agentclientprotocol.com/protocol/session-modes#"
STYLE_MODE = {"copilot": COPILOT_MODE + "agent", "qwen": "auto", "gemini": "default", "cursor": "agent"}
STYLE_OPTS = {
    "copilot": [{"optionId": "allow_once", "kind": "allow_once", "name": "Allow once"},
                {"optionId": "allow_always", "kind": "allow_always", "name": "Always allow"},
                {"optionId": "reject_once", "kind": "reject_once", "name": "Deny"}],
    "opencode": [{"optionId": "once", "kind": "allow_once", "name": "Allow once"},
                 {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
                 {"optionId": "reject", "kind": "reject_once", "name": "Reject"}],
    "qwen": [{"optionId": "proceed_once", "name": "Allow", "kind": "allow_once"},
             {"optionId": "proceed_once_and_switch_to_default",
              "name": "Switch to Default Mode and allow once (recommended)", "kind": "allow_once"},
             {"optionId": "cancel", "name": "Reject", "kind": "reject_once"}],
}
# grok 1.0.100 셸 명령(GROK_REMEMBER_TOOL_APPROVALS=false라 영구 "Always allow"·"reject-always"가 없다)
STYLE_OPTS["grok"] = [{"optionId": "allow-once", "name": "Yes, proceed", "kind": "allow_once"},
                      {"optionId": "reject-once", "name": "No, and tell Grok what to do differently",
                       "kind": "reject_once"}]
STYLE_OPTS["gemini"] = STYLE_OPTS["cursor"] = [
    {"optionId": "proceed_once", "name": "Allow", "kind": "allow_once"},
    {"optionId": "proceed_always", "name": "Allow always", "kind": "allow_always"},
    {"optionId": "cancel", "name": "Reject", "kind": "reject_once"}]
nreq = [0]
out_lock = threading.Lock()
cancel = threading.Event()
waiters = {}
nperm = [0]
chosen = {}  # set_mode("$mode")·set_config_option(configId)으로 바꾼 값
authed = [False]


def log(rec):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(rec, pid=os.getpid()), ensure_ascii=False) + "\n")


def send(obj):
    with out_lock:
        sys.stdout.write(json.dumps(dict({"jsonrpc": "2.0"}, **obj), ensure_ascii=False) + "\n")
        sys.stdout.flush()


def cur(cid, default):
    return chosen.get(cid, default)


def config_options():
    m = cur("$mode", os.environ.get("FAKE_ACP_MODE") or STYLE_MODE.get(STYLE))
    if STYLE == "copilot":  # 실측 1.0.114: modes 셋과 같은 mode 설정, allow_all
        return [{"type": "select", "id": "mode", "category": "mode", "currentValue": cur("mode", m),
                 "options": [{"value": COPILOT_MODE + k, "name": k.title()} for k in ("agent", "plan", "autopilot")]},
                {"type": "select", "id": "allow_all", "name": "Allow all", "category": "permissions",
                 "currentValue": cur("allow_all", os.environ.get("FAKE_ACP_ALLOW_ALL", "off")),
                 "options": [{"value": "off"}, {"value": "auto"}, {"value": "on"}]}]
    if STYLE == "grok":
        return [{"id": "model", "name": "Model", "category": "model", "type": "select",
                 "currentValue": cur("model", "grok-4.7"),
                 "options": [{"value": "grok-4.7", "name": "Grok 4.7"}, {"value": "grok-4.7-build-fast", "name": "Grok 4.7 Fast"},
                             {"value": "grok-4.6", "name": "Grok 4.6"}, {"value": "grok-4.5", "name": "Grok 4.5"}]},
                {"id": "reasoning_effort", "name": "Reasoning Effort", "category": "thought_level", "type": "select",
                 "currentValue": cur("reasoning_effort", "high"),
                 "options": [{"value": v, "name": n} for v, n in (("xhigh", "Extra High"), ("high", "High"),
                                                                    ("medium", "Medium"), ("low", "Low"))]}]
    if STYLE == "opencode":
        return [{"id": "model", "category": "model", "type": "select", "currentValue": cur("model", "opencode/big-pickle"),
                 "options": [{"value": "opencode/big-pickle", "name": "OpenCode/Big Pickle"},
                             {"value": "opencode/flint-40b-free", "name": "OpenCode/Flint 40B Free"}]},
                {"id": "mode", "category": "mode", "type": "select", "currentValue": cur("mode", "build"),
                 "options": [{"value": "build", "name": "build"}, {"value": "plan", "name": "plan"}]}]
    if not STYLE and os.environ.get("FAKE_ACP_CONFIG"):  # claude-agent-acp 모양(model default의 description이 실제 모델)
        return [{"id": "model", "name": "Model", "category": "model", "type": "select", "currentValue": cur("model", "default"),
                 "options": [{"value": "default", "name": "Default (recommended)", "description": "Opus 5.5"},
                             {"value": "sonnet", "name": "Sonnet"}, {"value": "haiku", "name": "Haiku"}]},
                {"id": "effort", "name": "Effort", "category": "thought_level", "type": "select",
                 "currentValue": cur("effort", "high"),
                 "options": [{"value": v, "name": v.title()} for v in ("low", "medium", "high", "xhigh", "max")]}]
    return None


def modes():
    m = cur("$mode", os.environ.get("FAKE_ACP_MODE") or STYLE_MODE.get(STYLE))
    avail = [{"id": m}]
    if STYLE == "copilot":
        avail = [{"id": COPILOT_MODE + k, "name": k.title()} for k in ("agent", "plan", "autopilot")]
    elif not STYLE and os.environ.get("FAKE_ACP_CONFIG"):
        avail = [{"id": k, "name": n} for k, n in (("default", "Manual"), ("acceptEdits", "Accept Edits"),
                                                   ("plan", "Plan"), ("bypassPermissions", "Bypass Permissions"))]
    out = {"modes": {"currentModeId": m, "availableModes": avail}} if m else {}
    if config_options() is not None:
        out["configOptions"] = config_options()
    if STYLE == "grok":
        out["models"] = {"currentModelId": cur("model", "grok-4.7"),
                         "availableModels": [{"modelId": "grok-4.7", "name": "Grok 4.7"}]}
    if STYLE == "cursor":
        out["models"] = {"currentModelId": "grok-4.7[fast=true]",
                         "availableModels": [{"modelId": "grok-4.7[fast=true]", "name": "grok-4.7"}]}
    return out


def side_request(method, params):
    """에이전트가 우리에게 보내는 다른 요청(우리 답은 event reply로 남긴다)."""
    nreq[0] += 1
    rid = "side-%d" % nreq[0]
    waiters[rid] = {"ev": threading.Event(), "side": method}
    send({"id": rid, "method": method, "params": params})
    waiters[rid]["ev"].wait(5)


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
    if text == "perm" and STYLE:
        if STYLE == "qwen":
            send({"method": "qwen/notify/session/last-user-prompt", "params": {"v": 1, "sessionId": SID}})
            side_request("craft/drainMidTurnQueue", {"sessionId": SID, "todoStopGuardWatchQueuedPrompt": True})
        tc = {"toolCallId": "call_W2ff9i2VukcUPZtRtQsJfdat", "title": "printf 'ok' > hello.txt", "kind": "execute",
              "status": "pending", "locations": [], "rawInput": {"command": "printf 'ok' > hello.txt"}}
        if STYLE == "grok":  # 실측: 권한 요청 전 _x.ai 알림들과 id 있는 _x.ai 요청(답이 method not found여도 턴이 간다)
            tid_ = "call-af27ee0e-1bd9-4dca-8b3f-c8f722bcba0f-0"
            send({"method": "_x.ai/session_notification", "params": {"sessionId": SID, "update": {
                "sessionUpdate": "pending_interaction", "tool_call_id": tid_, "kind": "permission"}}})
            side_request("_x.ai/mcp/servers_updated", {"mcpServers": []})
            tc = {"toolCallId": tid_, "kind": "execute", "title": "Execute `printf 'ok' > hello.txt`",
                  "rawInput": {"variant": "Bash", "command": "printf 'ok' > hello.txt", "description": "Write ok",
                               "is_background": False},
                  "_meta": {"x.ai/tool": {"version": 1, "name": "run_terminal_command", "kind": "execute",
                                          "label": "Run Command", "read_only": False}}}
        prid, ev = ask(tc, STYLE_OPTS[STYLE])
        ev.wait(20)
        outcome = waiters[prid].get("outcome")
        log({"event": "outcome", "outcome": outcome})
        if outcome and outcome.get("outcome") == "cancelled":
            stop = "cancelled"
        elif outcome and STYLE == "opencode":
            side_request("fs/write_text_file", {"sessionId": SID, "path": "/w/hello.txt", "content": "ok"})
    elif text.startswith("ask"):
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
            "sessionUpdate": "usage_update", "used": 1234, "size": int(os.environ.get("FAKE_ACP_SIZE", "1000000")),
            "_meta": {"_claude/model": "claude-fake-1"}}}})
        send({"method": "session/update", "params": {"sessionId": SID, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}}})
    send({"id": rid, "result": {"stopReason": stop}})


def inspect():
    """grok inspect --json 흉내: FAKE_GROK_INSPECT(JSON 글, 기본은 규칙 없는 통과 모양), FAKE_GROK_INSPECT_FAIL(끝 코드 1)."""
    log({"event": "inspect", "argv": sys.argv[1:], "cwd": os.getcwd(),
         "env": {k: os.environ.get(k) for k in ENV_KEYS}})
    if os.environ.get("FAKE_GROK_INSPECT_FAIL"):
        sys.stderr.write("inspect failed\n")
        sys.exit(1)
    sys.stdout.write(os.environ.get("FAKE_GROK_INSPECT") or json.dumps({
        "grokVersion": "1.0.100", "permissions": {"sources": [], "loaded": 0}, "configSources": {"layers": []}}))
    sys.exit(0)


def main():
    if sys.argv[1:2] == ["inspect"]:
        inspect()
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
            once = os.environ.get("FAKE_ACP_DIE_ONCE")  # 이 파일이 없으면 만들고 응답 없이 끝난다(시작 중 끊김 흉내)
            if once and not os.path.exists(once):
                open(once, "w").close()
                os._exit(1)
            init = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
            if STYLE == "grok":
                init["authMethods"] = [{"id": x, "name": x} for x in
                                       os.environ.get("FAKE_ACP_AUTH_METHODS", "cached_token,grok.com").split(",") if x]
            send({"id": m["id"], "result": init})
        elif meth == "authenticate":
            authed[0] = True
            send({"id": m["id"], "result": {"_meta": {"subscription_tier": "supergrok_lite"}}})
        elif meth in ("session/new", "session/load", "session/resume") and STYLE == "grok" and not authed[0]:
            send({"id": m["id"], "error": {"code": -32000, "message": "Authentication required"}})
        elif meth == "session/new":
            send({"id": m["id"], "result": dict({"sessionId": SID}, **modes())})
        elif meth in ("session/load", "session/resume"):
            if STYLE and meth == "session/load":  # 지난 대화를 다시 보낸다(응답 전에)
                send({"method": "session/update", "params": {"sessionId": SID, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "replayed"}}}})
            send({"id": m["id"], "result": modes()})
        elif meth == "session/set_config_option":
            if os.environ.get("FAKE_ACP_NO_SET_CONFIG"):
                send({"id": m["id"], "error": {"code": -32602, "message": "Invalid params"}})
            else:
                chosen[m["params"]["configId"]] = m["params"]["value"]
                send({"id": m["id"], "result": {"configOptions": config_options() or []}})
        elif meth == "session/set_mode":
            if os.environ.get("FAKE_ACP_NO_SET_MODE"):
                send({"id": m["id"], "error": {"code": -32602, "message": "Invalid params"}})
            else:
                chosen["$mode"] = m["params"]["modeId"]
                send({"id": m["id"], "result": {}})
        elif meth == "session/prompt":
            threading.Thread(target=turn, args=(m["id"], m["params"]), daemon=True).start()
        elif meth == "session/cancel":
            cancel.set()
        elif meth is None and m.get("id") in waiters:
            w = waiters[m["id"]]
            if w.get("side"):
                log({"event": "reply", "method": w["side"], "error": m.get("error"), "result": m.get("result")})
            w["outcome"] = (m.get("result") or {}).get("outcome")
            w["ev"].set()


main()
