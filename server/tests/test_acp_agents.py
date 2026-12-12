"""Claude Code·Codex를 ACP 어댑터(claude-agent-acp·codex-acp)로: hc 없음/있음/acp_agents 분기, 권한 카드 승인·거절·
늦은 답, 취소, 이어 말하기·busy, 권한 우회 모드 바꾸기, 프로세스 그룹 종료, 어댑터 설치, 기록·맥락.
가짜 어댑터(fixtures/fake_acp_agent.py)를 실제 자식 프로세스로 띄운다."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_hook_backend as hb  # noqa: E402
from test_hook_backend import load, wait_for  # noqa: E402

hr = hb.hr
FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fake_acp_agent.py")
SID = "dbc10b8b-8d2b-4d49-9cb7-28819538b821"
TID = "h28819538b821"


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # 좀비(부모가 거두기 전)도 살아 있다고 나온다: ps로 상태를 본다
    st = os.popen("ps -o stat= -p %d" % pid).read().strip()
    return bool(st) and not st.startswith("Z")


class AcpAgentBase(hb.HookBase):
    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.bin, ignore_errors=True))
        self.work = os.path.join(self.home, "proj")
        os.makedirs(self.work, exist_ok=True)
        self.log = os.path.join(self.bin, "acp.log")
        env = mock.patch.dict(os.environ, {"FAKE_ACP_LOG": self.log, "FAKE_ACP_SID": SID,
                                           "ANTHROPIC_API_KEY": "sk-test", "ANTHROPIC_AUTH_TOKEN": "t",
                                           "OPENAI_API_KEY": "sk-o", "CODEX_API_KEY": "c"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.app.acp.shutdown)
        for name in ("claude", "codex"):
            self.script(name, "#!/bin/sh\nexit 0\n")  # 실제 CLI 자리(어댑터가 CLAUDE_CODE_EXECUTABLE·CODEX_PATH로 받는다)
        for name in ("claude-agent-acp", "codex-acp"):
            self.script(name, '#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, FAKE))
        self.app.agent_catalog = hr.AgentCatalog(self.app.home, path_env=self.bin, extra_dirs=())
        self.app.acp.acp_dir = os.path.join(self.bin, "acpdir")
        self.app.hc.hc_enabled = lambda: False  # 기본: hc 없는 PC

    def script(self, name, body):
        p = os.path.join(self.bin, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(p, 0o755)
        return p

    def entries(self, method=None, event=None):
        try:
            with open(self.log, encoding="utf-8") as f:
                recs = [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []
        if event is not None:
            return [r for r in recs if r.get("event") == event]
        return [r for r in recs if method is None or r.get("method") == method]

    def outcomes(self):
        return [r["outcome"] for r in self.entries(event="outcome")]

    def start(self, prompt, agent="claude"):
        code, res = self.req("POST", "/api/agents", {"agent": agent, "path": "proj", "prompt": prompt})
        self.assertEqual((code, res), (200, {"id": TID}))

    def done(self):
        wait_for(lambda: self.status(TID)["state"] == "done")
        wait_for(lambda: not self.app.acp.busy(TID))

    def term(self):
        return [t for t in self.req("GET", "/api/terminals")[1]["terminals"] if t["id"] == TID][0]

    def send(self, text):
        return self.req("POST", "/api/terminals/%s/send" % TID, {"text": text})


class AcpStartBranchTests(AcpAgentBase):
    def test_no_hc_starts_claude_over_acp_with_subscription_env(self):
        self.start("안녕")
        start = self.entries(event="start")[0]
        self.assertEqual(start["argv"], [])
        self.assertEqual(os.path.realpath(start["cwd"]), os.path.realpath(self.work))
        env = start["env"]
        self.assertEqual(env["CLAUDE_CODE_EXECUTABLE"], os.path.join(self.bin, "claude"))
        # 종량제 키는 자식 환경에 없다(구독 로그인)
        self.assertEqual((env["ANTHROPIC_API_KEY"], env["ANTHROPIC_AUTH_TOKEN"]), (None, None))
        self.assertEqual(self.entries("session/new")[0]["params"]["cwd"], os.path.realpath(self.work))
        wait_for(lambda: self.entries("session/prompt"))
        self.assertEqual(self.entries("session/prompt")[0]["params"],
                         {"sessionId": SID, "prompt": [{"type": "text", "text": "안녕"}]})
        self.done()
        t = self.term()
        self.assertEqual((t["agent_kind"], t["caps"]), ("claude", ["send"]))
        self.assertEqual(self.status(TID)["app"], "claude-code")
        self.assertEqual(self.hc.run_calls, [])
        wait_for(lambda: [p for p in self.pusher.payloads if p.get("state") == "done"])
        self.assertEqual(len([p for p in self.pusher.payloads if p.get("state") == "done"]), 1)

    def test_hc_present_keeps_hc_unless_acp_agents(self):
        self.app.hc.hc_enabled = lambda: True
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res), (200, {"id": "t99"}))
        self.assertEqual(self.entries(), [])
        self.app.cfg["acp_agents"] = ["claude", "bogus"]
        self.start("안녕")
        self.assertEqual(len(self.hc.run_calls), 1)
        self.done()

    def test_codex_acp_agents_env_and_mode(self):
        self.app.hc.hc_enabled = lambda: True
        self.app.cfg["acp_agents"] = ["codex"]
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": "agent-full-access"}):
            self.start("안녕", agent="codex")
        env = self.entries(event="start")[0]["env"]
        self.assertEqual(env["CODEX_PATH"], os.path.join(self.bin, "codex"))
        self.assertEqual((env["OPENAI_API_KEY"], env["CODEX_API_KEY"]), (None, None))
        self.assertEqual(self.entries("session/set_mode")[0]["params"], {"sessionId": SID, "modeId": "agent"})
        self.done()
        self.assertEqual((self.term()["agent_kind"], self.status(TID)["app"]), ("codex", "codex"))

    def test_hc_failure_falls_back_only_when_safe(self):
        self.app.hc.hc_enabled = lambda: True

        def broken(cwd, prompt=None, exe=None):
            raise hr.HcError("hc not runnable: [Errno 2]")
        self.hc.run_claude = broken
        self.start("안녕")  # hc를 못 불렀다: ACP
        self.done()

        def timeout(cwd, prompt=None, exe=None):
            raise hr.HcError("hc timeout: run")
        self.hc.run_claude = timeout
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "또"})
        self.assertEqual((code, res["error"]), (502, "hc_failed"))  # 이미 띄웠을 수 있다: 넘기지 않는다
        self.hc.run_claude = broken
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj"})
        self.assertEqual((code, res["error"]), (502, "hc_failed"))  # 프롬프트 없음: ACP로 못 연다

    def test_prompt_required_and_not_installed(self):
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj"})
        self.assertEqual((code, res["error"]), (400, "prompt_required"))
        os.remove(os.path.join(self.bin, "claude"))
        self.app.agent_catalog._cache = None
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (400, "not_installed"))
        self.assertEqual(self.entries(), [])

    def test_bypass_mode_switched_or_session_refused(self):
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": "bypassPermissions"}):
            self.start("안녕")
        sm = self.entries("session/set_mode")
        self.assertEqual(sm[0]["params"], {"sessionId": SID, "modeId": "default"})
        wait_for(lambda: self.entries("session/prompt"))
        log_methods = [r["method"] for r in self.entries() if r.get("event") == "in"]
        self.assertLess(log_methods.index("session/set_mode"), log_methods.index("session/prompt"))
        self.done()
        self.app.acp.shutdown()
        self.app.hooks.sessions.clear()
        self.app.acp.sessions.clear()
        os.remove(self.log)
        # 우회 모드를 못 바꾸면 세션을 쓰지 않는다
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": "bypassPermissions", "FAKE_ACP_NO_SET_MODE": "1"}):
            code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (502, "acp_failed"))
        self.assertEqual(self.entries("session/prompt"), [])
        self.assertEqual(self.app.hooks.sessions, {})
        pid = self.entries(event="start")[0]["pid"]
        wait_for(lambda: not pid_alive(pid))


class AcpPermissionTests(AcpAgentBase):
    def test_missing_allow_once_rejects_and_reports_both_answer_paths(self):
        opts = [{"kind": "allow_always", "optionId": "session"}, {"kind": "reject_once", "optionId": "no"}]
        self.app.hooks.touch(TID, "claude", {"session_id": SID, "cwd": self.work}, self.home)
        for card in (False, True):
            with self.subTest(card=card):
                hold = hr.acp_permission_hold("Write", {}, opts, agent="claude")
                self.app.hooks.add_hold(TID, hold)
                pid = hold.prompt()["id"]
                if card:
                    response = self.prompt_answer(TID, {"prompt_id": pid, "option_index": 0})
                else:
                    response = self.answer(TID, {"prompt_id": pid, "action": "approve"})
                self.app.hooks.pop_hold(TID, hold)
                self.assertTrue(hold.event.is_set())
                self.assertEqual(hr.acp_outcome(opts, hold.result), {"outcome": "selected", "optionId": "no"})
                self.assertEqual(response, (409, {"error": "no_allow_once"}))

    def test_allow_once_never_selects_a_persistent_option(self):
        always = {"kind": "allow_always", "optionId": "session"}
        reject = {"kind": "reject_once", "optionId": "no"}
        for opts in ([always], [always, {"kind": "reject_always", "optionId": "never"}],
                     [always, reject], [always, reject, {"kind": "allow_once", "optionId": ""}]):
            with self.subTest(opts=opts):
                hold = hr.acp_permission_hold("Write", {}, opts)
                expected = {"outcome": "selected", "optionId": "no"} if reject in opts else {"outcome": "cancelled"}
                self.assertEqual(hr.acp_outcome(opts, hold.allow()), expected)
                self.assertEqual(hr.acp_outcome(opts, hold.allow(perms=hold.always_perms)),
                                 {"outcome": "selected", "optionId": "session"})

    def test_claude_card_allow_then_deny(self):
        self.start("ask Write")
        p = self.blocked(TID)
        self.assertEqual((p["kind"], p["title"], p["reject_index"], p["always_index"]),
                         ("approval", "Create file", 1, None))
        self.assertIn("/w/hello.txt", p["body"])
        self.assertIn("hi", p["body"])
        self.assertEqual(self.status(TID), {"state": "blocked", "kind": "permission", "msg": "approve Write",
                                            "app": "claude-code"})
        self.assertEqual(self.req("GET", "/api/terminals/%s/prompt" % TID), (200, {"prompt": p}))
        self.assertEqual(self.pusher.payloads[-1]["aps"]["category"], "HR_PERMISSION")
        self.assertEqual(self.answer(TID, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "allow-once"}])
        self.done()
        self.assertEqual(self.send("ask Bash")[0], 200)
        p = self.blocked(TID)
        self.assertEqual(p["title"], "Bash command")
        self.assertIn("touch made.txt", p["body"])
        self.assertEqual(self.prompt_answer(TID, {"prompt_id": p["id"], "option_index": 1})[0], 200)
        wait_for(lambda: len(self.outcomes()) == 2)
        self.assertEqual(self.outcomes()[1], {"outcome": "selected", "optionId": "reject"})
        self.done()

    def test_always_maps_to_allow_always_option(self):
        self.start("ask Write always")
        p = self.blocked(TID)
        self.assertEqual((p["always_index"], p["reject_index"]), (1, 2))
        self.assertEqual(self.answer(TID, {"action": "always", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "allow-with-updates"}])
        self.done()

    def test_codex_file_change_card(self):
        self.start("ask-codex", agent="codex")
        p = self.blocked(TID)
        self.assertEqual(p["title"], "Edit files")
        self.assertIn("/w/hello.txt", p["body"])
        self.assertEqual(self.status(TID)["app"], "codex")
        self.assertEqual(self.prompt_answer(TID, {"prompt_id": p["id"], "option_index": p["reject_index"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "cancel"}])
        self.done()

    def test_late_answer_after_turn_ended_is_ignored(self):
        self.start("late")
        p = self.blocked(TID)
        self.done()  # 에이전트가 답을 안 기다리고 턴을 끝냈다: 카드도 사라진다
        self.assertIsNone(self.app.hooks.current_prompt(TID))
        code, res = self.answer(TID, {"action": "approve", "prompt_id": p["id"]})
        self.assertEqual(code, 409)
        self.assertEqual(self.status(TID)["state"], "done")
        self.assertEqual(self.app.acp.sessions[TID]["holds"], [])

    def test_hook_events_do_not_make_second_card(self):
        self.start("ask Write")
        self.blocked(TID)
        # 같은 세션의 Claude 훅 PermissionRequest·PreToolUse(AskUserQuestion): ACP가 묻고 있으니 붙잡지 않는다
        code, res = self.hook("claude", load("claude-permission-bash-2.1.329.json", session_id=SID))
        self.assertEqual((code, res), (200, {}))
        code, res = self.hook("claude", load("claude-ask-single-doc.json", session_id=SID))
        self.assertEqual((code, res), (200, {}))
        self.assertEqual(self.app.hooks.queued(TID), 1)
        # 깨우기 대기자도 붙지 않는다(폰 글은 ACP로 간다)
        code, res = self.req("POST", "/hook/claude/wait", load("claude-stop-2.1.329.json", session_id=SID))
        self.assertEqual((code, res), (200, {"end": "acp"}))
        p = self.blocked(TID)
        self.assertEqual(self.answer(TID, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        self.done()

    def test_permission_timeout_denies(self):
        self.app.acp.perm_sec = 0.3
        self.start("ask Write")
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "reject"}])
        self.done()


class AcpTurnTests(AcpAgentBase):
    def test_cancel_running_turn_and_busy_send(self):
        self.start("slow")
        wait_for(lambda: self.entries("session/prompt"))
        self.assertIn("cancel", self.term()["caps"])
        code, res = self.send("또")
        self.assertEqual((code, res["error"]), (409, "busy"))
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[0], 200)
        wait_for(lambda: self.entries("session/cancel"))
        self.assertEqual(self.entries("session/cancel")[0]["params"], {"sessionId": SID})
        self.done()
        self.assertEqual([p for p in self.pusher.payloads if p.get("state") == "done"], [])
        self.assertNotIn("cancel", self.term()["caps"])
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[1]["error"], "not_running")

    def test_cancel_while_waiting_for_permission(self):
        self.start("ask Bash")
        self.blocked(TID)
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "cancelled"}])
        self.done()
        self.assertIsNone(self.app.hooks.current_prompt(TID))

    def test_pc_terminal_working_makes_send_busy(self):
        self.start("안녕")
        self.done()
        # 같은 대화를 PC 터미널에서 이어 쓰는 중(훅 UserPromptSubmit이 working을 알렸다): 덮어쓰지 않는다
        self.app.acp.sessions[TID]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(TID))
        self.hook("claude", load("claude-user-prompt-submit-2.1.329.json", session_id=SID))
        code, res = self.send("폰에서")
        self.assertEqual((code, res["error"]), (409, "busy"))
        self.assertEqual(len(self.entries("session/prompt")), 1)

    def test_send_reuses_live_process_then_reopens_with_load(self):
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": "bypassPermissions"}):
            self.start("안녕")
            self.done()
            self.assertEqual(self.send("둘")[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 2)
            self.done()
            self.assertEqual(len({r["pid"] for r in self.entries(event="start")}), 1)
            self.app.acp.sessions[TID]["conn"].close()  # 유휴 정리·프로세스 종료
            wait_for(lambda: not self.app.acp.manages(TID))
            self.assertIn("send", self.term()["caps"])
            self.assertEqual(self.send("셋")[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 3)
        load_rec = self.entries("session/load")[0]
        self.assertEqual(load_rec["params"], {"sessionId": SID, "cwd": os.path.realpath(self.work),
                                              "mcpServers": []})
        # 다시 열 때도 우회 모드를 바꾼다
        self.assertEqual(len(self.entries("session/set_mode")), 2)
        self.assertEqual(self.entries("session/prompt")[2]["params"]["prompt"][0]["text"], "셋")
        self.assertEqual(len({r["pid"] for r in self.entries(event="start")}), 2)
        self.done()

    def test_idle_reap_keeps_session_sendable(self):
        t = [1000.0]
        acp = self.app.acp
        acp.clock = lambda: t[0]
        self.start("안녕")
        self.done()
        conn = acp.sessions[TID]["conn"]
        t[0] += acp.idle_sec + 1
        self.assertEqual(acp.reap(), 1)
        wait_for(lambda: conn.proc.poll() is not None)
        self.assertEqual(acp.reap(), 0)
        self.assertIn(TID, acp.sessions)  # 훅 세션 목록에 남아 있는 동안 항목도 남는다
        self.assertEqual(self.send("다시")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.done()
        # 훅 세션이 목록에서 빠지면 항목도 지운다
        acp.sessions[TID]["conn"].close()
        wait_for(lambda: not acp.manages(TID))
        self.app.hooks.remove(TID)
        acp.reap()
        self.assertNotIn(TID, acp.sessions)


class AcpProcessGroupTests(AcpAgentBase):
    def test_shutdown_kills_grandchild_that_ignores_sigterm(self):
        with mock.patch.object(hr, "ACP_KILL_GRACE", 0.5), \
                mock.patch.dict(os.environ, {"FAKE_ACP_GRANDCHILD": "1"}):
            self.start("slow")
            gpid = wait_for(lambda: self.entries(event="grandchild"))[0]["gpid"]
            conn = self.app.acp.sessions[TID]["conn"]
            self.assertTrue(pid_alive(gpid))
            self.app.acp.shutdown()
            wait_for(lambda: conn.proc.poll() is not None)
            wait_for(lambda: not pid_alive(gpid))
        self.done()

    def test_shutdown_kills_grandchild_in_its_own_process_group(self):
        # Claude Code는 도구 명령을 자기 프로세스 그룹에서 돌린다: 그룹만 끄면 고아로 남는다(실측)
        with mock.patch.object(hr, "ACP_KILL_GRACE", 0.5), \
                mock.patch.dict(os.environ, {"FAKE_ACP_GRANDCHILD": "session"}):
            self.start("slow")
            gpid = wait_for(lambda: self.entries(event="grandchild"))[0]["gpid"]
            self.assertNotEqual(os.getpgid(gpid), self.app.acp.sessions[TID]["conn"].pgid)
            self.app.acp.shutdown()
            wait_for(lambda: not pid_alive(gpid))
        self.done()

    def test_agent_exit_cleans_grandchild_and_ends_turn(self):
        with mock.patch.object(hr, "ACP_KILL_GRACE", 0.5), \
                mock.patch.dict(os.environ, {"FAKE_ACP_GRANDCHILD": "1"}):
            self.start("die")
            gpid = wait_for(lambda: self.entries(event="grandchild"))[0]["gpid"]
            wait_for(lambda: not pid_alive(gpid))
        self.done()
        self.assertFalse(self.app.acp.manages(TID))


class AcpRecordTests(AcpAgentBase):
    def test_context_from_usage_update_until_transcript_exists(self):
        self.start("안녕")
        self.done()
        self.assertEqual(self.app._context(TID, "claude", None), {"used": 1234, "size": 1000000, "agent": "claude"})

    def test_claude_transcript_found_by_session_id(self):
        self.start("안녕")
        self.done()
        self.assertEqual(self.app._hook_record(TID), (SID, None, False))
        d = os.path.join(self.home, ".claude", "projects", "-proj")
        os.makedirs(d)
        path = os.path.join(d, SID + ".jsonl")
        open(path, "w").close()
        self.assertEqual(self.app._hook_record(TID), (SID, os.path.realpath(path), False))

    def test_codex_rollout_found_by_session_id(self):
        self.start("안녕", agent="codex")
        self.done()
        d = os.path.join(self.home, ".codex", "sessions", "2026", "12", "03")
        os.makedirs(d)
        path = os.path.join(d, "rollout-2026-12-03T03-24-40-%s.jsonl" % SID)
        open(path, "w").close()
        with mock.patch.dict(os.environ, {"CODEX_HOME": ""}):
            self.assertEqual(self.app._hook_record(TID)[1], os.path.realpath(path))


class AcpContextTests(AcpAgentBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(hr.CLAUDE_CONTEXT_SEEN.clear)

    def write_claude_record(self, model="claude-fake-1", used=5000):
        d = os.path.join(self.home, ".claude", "projects", "-proj")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, SID + ".jsonl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-12-03T00:00:00Z", "message": {
                "model": model, "role": "assistant", "content": [{"type": "text", "text": "ok"}],
                "usage": {"input_tokens": used, "output_tokens": 1, "cache_read_input_tokens": 0,
                          "cache_creation_input_tokens": 0}}}) + "\n")
        return path

    def test_live_acp_usage_wins_over_file(self):
        self.start("안녕")
        self.done()
        path = self.write_claude_record()
        ctx = self.req("GET", "/api/terminals/%s/transcript" % TID)[1]["context"]
        self.assertEqual(ctx, {"used": 1234, "size": 1000000, "agent": "claude"})
        # 프로세스가 끝나면 파일 계산: 창은 ACP가 이 모델에 알려 준 값(1M)을 쓴다
        self.app.acp.sessions[TID]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(TID))
        self.assertEqual(self.app._context(TID, "claude", path), {"used": 5000, "size": 1000000, "agent": "claude"})
        self.assertEqual(hr.claude_context_window("claude-other", 5000, self.home), 200000)  # 모르는 모델: 지금 규칙


class AcpPersistTests(AcpAgentBase):
    def state(self):
        with open(os.path.join(self.tmp, hr.ACP_STATE_FILE), encoding="utf-8") as f:
            return json.load(f)

    def restart(self):
        """서버 재시작 흉내: 같은 설정 폴더·홈으로 새 App(프로세스 없음)."""
        self.app.acp.shutdown()
        app2, _hc, _p = hb.base.make_app(self.tmp, home=self.home)
        app2.agent_catalog = hr.AgentCatalog(self.home, path_env=self.bin, extra_dirs=())
        app2.hc.hc_enabled = lambda: False
        self.addCleanup(app2.acp.shutdown)
        return app2

    def test_restart_keeps_session_listed_and_send_loads(self):
        self.start("안녕")
        self.done()
        e = self.state()["sessions"][TID]
        self.assertEqual((e["agent"], e["session_id"], e["cwd"], e["title"]),
                         ("claude", SID, os.path.realpath(self.work), "안녕"))
        self.assertEqual(os.stat(os.path.join(self.tmp, hr.ACP_STATE_FILE)).st_mode & 0o777, 0o600)
        app2 = self.restart()
        t = [x for x in app2.api_terminals()["terminals"] if x["id"] == TID][0]
        self.assertEqual((t["agent_kind"], t["name"], t["caps"]), ("claude", "안녕", ["send"]))
        self.assertEqual(app2.api_send(TID, {"text": "이어서"}), {"ok": True, "queued": False})
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.assertEqual(self.entries("session/load")[0]["params"]["sessionId"], SID)
        self.assertEqual(self.entries("session/prompt")[1]["params"]["prompt"][0]["text"], "이어서")
        wait_for(lambda: app2.hooks.get(TID)["status"]["state"] == "done")

    def test_title_from_first_prompt_normalized_and_truncated(self):
        self.assertEqual(hr.acp_title_from_prompt("  안녕\n\n  세상  "), "안녕 세상")
        self.assertEqual(hr.acp_title_from_prompt("가" * 40), "가" * 40)
        self.assertEqual(hr.acp_title_from_prompt("가" * 41), "가" * 40 + "…")
        self.assertIsNone(hr.acp_title_from_prompt(" \n "))

    def test_desktop_title_wins_and_legacy_folder_title_ignored(self):
        self.start("첫 글입니다")
        self.done()
        self.assertEqual(self.app.hooks.get(TID)["name"], "첫 글입니다")
        self.app.hooks.titles = mock.Mock(title=lambda sid: "데스크톱 제목")
        self.assertEqual(self.app.hooks.get(TID)["name"], "데스크톱 제목")
        # 옛 파일: 제목 자리에 폴더 이름이 들어 있으면 버리고, 다음 글로 제목을 채운다
        path = os.path.join(self.tmp, hr.ACP_STATE_FILE)
        self.app.acp.shutdown()
        wait_for(lambda: not self.app.acp.manages(TID))
        time.sleep(0.3)  # 연결이 닫히며 다시 쓰는 저장이 끝난 뒤에 파일을 바꾼다
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "sessions": {TID: {"agent": "claude", "session_id": SID, "cwd": self.work,
                                                        "last": time.time(), "title": "proj"}}}, f)
        app2 = self.restart()
        self.assertIsNone(app2.acp.title(TID))
        self.assertEqual(app2.hooks.get(TID)["name"], "proj")
        app2.api_send(TID, {"text": "이어서 해줘"})
        wait_for(lambda: app2.acp.title(TID) == "이어서 해줘")
        self.assertEqual(app2.hooks.get(TID)["name"], "이어서 해줘")

    def test_broken_or_stale_file_is_ignored(self):
        path = os.path.join(self.tmp, hr.ACP_STATE_FILE)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{not json")
        app2 = self.restart()
        self.assertEqual(app2.acp.sessions, {})
        self.assertEqual(self.state()["sessions"], {})  # 새로 시작한 목록으로 다시 썼다
        old = time.time() - hr.HOOK_STALE_SEC - 10
        good = {"agent": "codex", "session_id": SID, "cwd": self.work, "last": time.time(), "title": None}
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "sessions": {
                TID: dict(good, last=old),                                   # 오래됨
                "hffffffffffff": dict(good, session_id="aaaaaaaaaaaa"),      # tid·id 안 맞음
                "h111111111111": {"agent": "rm", "session_id": "1" * 12, "cwd": self.work, "last": time.time()},
            }}, f)
        app3 = self.restart()
        self.assertEqual(app3.acp.sessions, {})
        self.assertEqual(self.state()["sessions"], {})
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "sessions": {TID: good}}, f)
        app4 = self.restart()
        self.assertEqual(app4.acp.target(TID), ("codex", SID, self.work))


class AcpTurnErrorTests(AcpAgentBase):
    def test_prompt_error_shows_in_status(self):
        self.start("fail", agent="codex")
        wait_for(lambda: self.status(TID).get("msg"))
        self.assertEqual(self.status(TID), {"state": "done", "app": "codex",
                                            "msg": "error: You've hit your usage limit."})
        # 다음 턴이 시작되면 문구는 사라진다
        self.assertEqual(self.send("slow")[0], 200)
        self.assertNotIn("msg", self.status(TID))
        self.req("POST", "/api/terminals/%s/cancel" % TID)
        self.done()
        self.assertNotIn("msg", self.status(TID))

    def test_codex_record_error_shows_in_status_and_transcript(self):
        d = os.path.join(self.home, ".codex", "sessions", "2026", "12", "03")
        os.makedirs(d)
        path = os.path.join(d, "rollout-2026-12-03T03-45-38-%s.jsonl" % SID)
        msg = "The 'gpt-6-sol' model is not supported when using Codex with a ChatGPT account."
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "response_item", "payload": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": "안녕"}]}}) + "\n")
            f.write(json.dumps({"type": "event_msg", "payload": {
                "type": "task_complete", "error": {"message": msg, "codex_error_info": "model_not_found"}}}) + "\n")
        with mock.patch.dict(os.environ, {"CODEX_HOME": ""}):
            self.start("안녕", agent="codex")
            wait_for(lambda: self.status(TID).get("msg"))
            self.assertEqual(self.status(TID)["msg"], ("error: " + msg)[:200])
            turns = self.req("GET", "/api/terminals/%s/transcript" % TID)[1]["turns"]
        self.assertEqual(turns[-1], {"role": "assistant", "parts": [{"kind": "text", "text": "Error: " + msg}]})
        self.assertIsNone(hr.codex_turn_error(os.devnull))


class AcpInstallTests(AcpAgentBase):
    def test_missing_adapter_installs_once_in_background(self):
        os.remove(os.path.join(self.bin, "claude-agent-acp"))
        self.app.agent_catalog._cache = None
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (400, "not_installed"))  # npm도 없다
        self.script("npm", "#!/bin/sh\nexit 0\n")
        calls = []
        release = __import__("threading").Event()

        def fake_npm(argv, **kw):
            calls.append(argv)
            release.wait(5)
            b = os.path.join(argv[3], "node_modules", ".bin")
            os.makedirs(b, exist_ok=True)
            p = os.path.join(b, "claude-agent-acp")
            with open(p, "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, FAKE))
            os.chmod(p, 0o755)
            return mock.Mock(returncode=0, stdout="", stderr="")
        self.app.acp.npm_run = fake_npm
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (400, "installing"))
        code, res = self.req("POST", "/api/agents", {"agent": "claude", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (400, "installing"))
        release.set()
        wait_for(lambda: not self.app.acp.installing)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:4], ["install", "--prefix", self.app.acp.acp_dir])
        self.assertEqual(calls[0][-1], "@agentclientprotocol/claude-agent-acp@0.114.0")
        self.start("안녕")
        self.done()


if __name__ == "__main__":
    unittest.main()


class SafeModeTests(unittest.TestCase):
    """세션 응답의 권한 모드: 우회 모드면 묻는 모드로, 모드 정보가 없어도(session/load) 묻는 모드로 맞춘다."""

    def run_mode(self, agent, res):
        conn = mock.Mock()
        mgr = object.__new__(hr.AcpManager)
        mgr._safe_mode(agent, conn, "sid", res)
        return [c.args[1]["modeId"] for c in conn.request.call_args_list if c.args[0] == "session/set_mode"]

    def test_bypass_switched(self):
        self.assertEqual(self.run_mode("claude", {"modes": {"currentModeId": "bypassPermissions"}}), ["default"])

    def test_missing_mode_forced(self):
        self.assertEqual(self.run_mode("claude", {}), ["default"])
        self.assertEqual(self.run_mode("codex", {"modes": {}}), ["agent"])

    def test_safe_mode_untouched(self):
        self.assertEqual(self.run_mode("claude", {"modes": {"currentModeId": "default"}}), [])

    def test_agy_untouched(self):
        self.assertEqual(self.run_mode("agy", {}), [])
