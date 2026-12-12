"""CLI 자체 ACP로 여는 Gemini·Copilot·Cursor·OpenCode·Qwen·Grok과 로컬 모델 OpenCode(opencode-local): 시작·권한 카드·
멈춤, 우회 모드·설정 guard, 자식 환경(종량제 키 빼기·OpenCode 권한 ask), catalog(prompt·prompt_required·needs_hc),
훅 중복, 기록 찾기·맥락 크기, 복원, GPU 중개기 임대(가짜 중개기). 가짜 ACP(fixtures/fake_acp_agent.py, FAKE_ACP_STYLE)의
메시지 모양은 2026-12-03 실측(_scratch/herdr-remote/acp-test/multi/*.jsonl)을 따른다."""
import http.server
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.response
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_acp_agents as ta  # noqa: E402
import test_hook_backend as hb  # noqa: E402
from test_hook_backend import load, wait_for  # noqa: E402

hr = hb.hr
UUID = "1c875330-eb44-414b-a4e0-3056c3361c64"
OC_SID = "ses_dc4f0d85fffeE03P2NOBQzjh09"
CLI = {"gemini": "gemini", "copilot": "copilot", "cursor": "cursor-agent", "opencode": "opencode", "qwen": "qwen",
       "grok": "grok"}
ARGS = {"gemini": ["--acp"], "copilot": ["--acp"], "cursor": ["acp"], "opencode": ["acp"], "qwen": ["--acp"],
        "opencode-local": ["acp"], "grok": ["agent", "--no-leader", "stdio"]}
ALLOW = {"gemini": "proceed_once", "copilot": "allow_once", "cursor": "proceed_once", "opencode": "once",
         "qwen": "proceed_once", "opencode-local": "once", "grok": "allow-once"}
DENY = {"gemini": "cancel", "copilot": "reject_once", "cursor": "cancel", "opencode": "reject", "qwen": "cancel",
        "opencode-local": "reject", "grok": "reject-once"}
APP = {"gemini": "gemini", "copilot": "copilot", "cursor": "cursor-agent", "opencode": "opencode", "qwen": "qwen-code",
       "opencode-local": "opencode", "grok": "grok"}
SECRET = "sk-local-secret-123"
PAID_KEYS = {"GEMINI_API_KEY": "g", "GOOGLE_API_KEY": "g2", "GOOGLE_GENAI_USE_VERTEXAI": "1",
             "GOOGLE_APPLICATION_CREDENTIALS": "/x.json", "CURSOR_API_KEY": "c", "OPENAI_BASE_URL": "http://x",
             "OPENAI_MODEL": "m", "DASHSCOPE_API_KEY": "d", "OPENROUTER_API_KEY": "o",
             "AWS_BEARER_TOKEN_BEDROCK": "b", "GITHUB_TOKEN": "gh", "XAI_API_KEY": "x", "GROK_CODE_XAI_API_KEY": "x2"}


def style_of(agent):
    return "opencode" if agent == "opencode-local" else agent


def sid_of(agent):
    return OC_SID if agent in ("opencode", "opencode-local") else UUID


class MoreBase(ta.AcpAgentBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, PAID_KEYS)
        env.start()
        self.addCleanup(env.stop)
        for exe in CLI.values():
            self.script(exe, '#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, ta.FAKE))
        self.script("amp", "#!/bin/sh\nexit 0\n")
        self.app.agent_catalog = hr.AgentCatalog(self.app.home, path_env=self.bin, extra_dirs=())
        self.keychain_calls = []
        self.logged = []
        test = self

        class Grab(hr.logging.Handler):
            def emit(self, record):
                test.logged.append(record.getMessage())
        h = Grab(level=hr.logging.DEBUG)
        hr.log.addHandler(h)
        old = hr.log.level
        hr.log.setLevel(hr.logging.DEBUG)
        self.addCleanup(hr.log.setLevel, old)
        self.addCleanup(hr.log.removeHandler, h)

        def keychain(argv, **kw):
            self.keychain_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=SECRET + "\n", stderr="")
        self.app.acp.keychain_run = keychain

    def use(self, agent, **extra):
        """이 시험의 가짜 에이전트 모양(세션 id·FAKE_ACP_STYLE)."""
        env = dict({"FAKE_ACP_STYLE": style_of(agent), "FAKE_ACP_SID": sid_of(agent)}, **extra)
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.tid = hr.hook_session_tid(sid_of(agent))
        self.sid = sid_of(agent)

    def local_cfg(self, **over):
        cfg = {"model": "qwen3.8-flash", "base_url": "http://127.0.0.1:9/v1", "context": 32768,
               "api_key_keychain": {"service": "svc", "account": "acct"}}
        cfg.update(over)
        self.app.cfg["local_model"] = {k: v for k, v in cfg.items() if v is not None}

    def go(self, agent, prompt):
        code, res = self.req("POST", "/api/agents", {"agent": agent, "path": "proj", "prompt": prompt})
        self.assertEqual((code, res), (200, {"id": self.tid}))

    def fin(self):
        wait_for(lambda: self.status(self.tid)["state"] == "done")
        wait_for(lambda: not self.app.acp.busy(self.tid))

    def say(self, text):
        return self.req("POST", "/api/terminals/%s/send" % self.tid, {"text": text})

    def row(self):
        return [t for t in self.req("GET", "/api/terminals")[1]["terminals"] if t["id"] == self.tid][0]


class FlowTests(MoreBase):
    """에이전트마다: 시작 → 권한 카드 허용(그 에이전트의 실제 optionId) → 이어 말하기 거절 → 멈춤(cancelled)."""

    def flow(self, agent):
        self.use(agent)
        self.go(agent, "perm")
        start = self.entries(event="start")[0]
        self.assertEqual(start["argv"], ARGS[agent])
        drop = set(hr.ACP_AGENTS[agent]["drop_env"])
        for k in PAID_KEYS:  # 그 에이전트의 종량제 키만 빠지고 나머지 환경은 그대로
            self.assertEqual(start["env"][k], None if k in drop else PAID_KEYS[k], (agent, k))
        p = self.blocked(self.tid)
        self.assertEqual(p["kind"], "approval")
        self.assertIn("printf 'ok' > hello.txt", p["body"])
        self.assertEqual(self.status(self.tid)["app"], APP[agent])
        self.assertEqual(self.answer(self.tid, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": ALLOW[agent]}])
        self.fin()
        self.assertEqual(self.say("perm")[0], 200)
        p = wait_for(lambda: (self.app.hooks.current_prompt(self.tid) or {}).get("id") not in (None, p["id"])
                     and self.app.hooks.current_prompt(self.tid))
        self.assertEqual(self.answer(self.tid, {"action": "reject", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes()[1:] == [{"outcome": "selected", "optionId": DENY[agent]}])
        self.fin()
        self.assertEqual(self.say("slow")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 3)
        self.assertIn("cancel", self.row()["caps"])
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % self.tid)[0], 200)
        wait_for(lambda: self.entries("session/cancel"))
        self.fin()
        self.assertEqual(len({r["pid"] for r in self.entries(event="start")}), 1)  # 살아 있는 프로세스를 다시 쓴다
        self.assertEqual([p for p in self.pusher.payloads if p.get("state") == "done"][-1:] != [], True)
        return start

    def test_gemini(self):
        self.flow("gemini")

    def test_copilot(self):
        self.flow("copilot")

    def test_cursor(self):
        self.flow("cursor")

    def test_opencode_permission_ask_env_and_unknown_request(self):
        start = self.flow("opencode")
        conf = json.loads(start["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(conf, {"permission": {"edit": "ask", "bash": "ask", "webfetch": "ask"}})
        # 허용 뒤 OpenCode가 보내는 fs/write_text_file: method not found로 답한다(그래도 턴은 끝난다)
        r = [e for e in self.entries(event="reply") if e["method"] == "fs/write_text_file"]
        self.assertEqual(r[0]["error"]["code"], -32601)

    def test_qwen_switches_auto_mode_and_answers_unknown_request(self):
        self.flow("qwen")
        self.assertEqual(self.entries("session/set_mode")[0]["params"], {"sessionId": UUID, "modeId": "default"})
        r = [e for e in self.entries(event="reply") if e["method"] == "craft/drainMidTurnQueue"]
        self.assertEqual(r[0]["error"]["code"], -32601)

    def test_grok(self):
        """Grok: initialize 다음 authenticate(cached_token), session/new에 _meta.yoloMode false, 묻게 하는 환경,
        권한 요청 전 _x.ai 요청(id 있음)은 method not found로 답해도 턴이 간다."""
        start = self.flow("grok")
        self.assertEqual((start["env"]["_GROK_CLAUDE_MARKER_OVERRIDE"], start["env"]["GROK_REMEMBER_TOOL_APPROVALS"]),
                         ("1", "false"))
        meths = [r["method"] for r in self.entries() if r.get("event") == "in" and r.get("method")]
        self.assertEqual(meths[:3], ["initialize", "authenticate", "session/new"])
        self.assertEqual(self.entries("authenticate")[0]["params"], {"methodId": "cached_token"})
        self.assertEqual(self.entries("session/new")[0]["params"]["_meta"], {"yoloMode": False})
        r = [e for e in self.entries(event="reply") if e["method"] == "_x.ai/mcp/servers_updated"]
        self.assertEqual(r[0]["error"]["code"], -32601)
        self.assertEqual(self.entries("session/set_mode"), [])  # 모드가 없다: 바꿀 것도 없다
        ch = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["status"]["choices"]
        self.assertEqual(sorted(ch), ["effort", "model"])
        self.assertEqual((ch["model"]["current"], ch["model"]["id"], ch["effort"]["current"], ch["effort"]["id"]),
                         ("grok-4.7", "model", "high", "reasoning_effort"))

    def test_opencode_local(self):
        self.local_cfg()
        start = self.flow("opencode-local")
        conf = json.loads(start["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(conf["model"], "sheltie-local/qwen3.8-flash")
        prov = conf["provider"]["sheltie-local"]
        self.assertEqual(prov["npm"], "@ai-sdk/openai-compatible")
        self.assertEqual(prov["options"], {"baseURL": "http://127.0.0.1:9/v1", "apiKey": SECRET})
        self.assertEqual(prov["models"]["qwen3.8-flash"]["limit"], {"context": 32768, "output": 8192})
        self.assertEqual(conf["permission"], {"edit": "ask", "bash": "ask", "webfetch": "ask"})
        self.assertEqual(start["env"]["OPENAI_API_KEY"], None)
        self.assertEqual(self.keychain_calls[0][1:], ["find-generic-password", "-s", "svc", "-a", "acct", "-w"])
        self.assertEqual(self.app.hooks.get(self.tid)["agent"], "opencode-local")
        # 키는 세션 목록 파일에 남지 않는다
        with open(os.path.join(self.tmp, hr.ACP_STATE_FILE), encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(SECRET, "\n".join(self.logged))
        self.assertEqual(json.loads(raw)["sessions"][self.tid]["agent"], "opencode-local")


class LocalModelsTests(MoreBase):
    """local_model.models: 기본 모델 말고 고를 수 있는 모델을 OpenCode 제공자 models에 같이 넣는다."""

    def test_launch_lists_default_and_extra_models(self):
        self.local_cfg(models=[{"model": "inkling-2-mini", "name": "Inkling 2 Mini", "context": 131072}, "plain"])
        self.use("opencode-local")
        self.go("opencode-local", "안녕")
        self.fin()
        conf = json.loads(self.entries(event="start")[0]["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(conf["model"], "sheltie-local/qwen3.8-flash")
        m = conf["provider"]["sheltie-local"]["models"]
        self.assertEqual(list(m), ["qwen3.8-flash", "inkling-2-mini", "plain"])
        self.assertEqual(m["inkling-2-mini"], {"name": "Inkling 2 Mini", "limit": {"context": 131072, "output": 8192}})
        self.assertEqual(m["plain"], {"name": "plain", "limit": {"context": 32768, "output": 8192}})

    def test_cfg_sanitizes_models(self):
        many = ["m%d" % i for i in range(12)]
        cases = [
            (None, []), ("x", []), ([], []),
            (["qwen3.8-flash", "a", "a", "", "  ", 5, None, ["z"], {"name": "n"}, {"model": 3}, "x" * 201], [
                {"model": "a", "name": "a", "context": None}]),
            ([{"model": "b", "name": 7, "context": True}, {"model": "c", "context": -1}], [
                {"model": "b", "name": "b", "context": None}, {"model": "c", "name": "c", "context": None}]),
        ]
        for raw, want in cases:
            self.local_cfg(models=raw)
            self.assertEqual(self.app.acp.local_cfg()["models"], want, raw)
        self.local_cfg(models=many)
        self.assertEqual([x["model"] for x in self.app.acp.local_cfg()["models"]], many[:8])


class FakeModels:
    """가짜 모델 서버: GET /v1/models → data 목록. status가 200이 아니면 그 코드와 본문."""

    def __init__(self, data, status=200, raw=None):
        self.data, self.status, self.raw, self.calls = data, status, raw, []
        srv = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                srv.calls.append((self.path, self.headers.get("Authorization")))
                raw = srv.raw if srv.raw is not None else json.dumps({"object": "list", "data": srv.data}).encode()
                self.send_response(srv.status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d/v1" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class LocalRedirectTests(unittest.TestCase):
    def test_model_and_lease_keys_stay_on_original_origin(self):
        mgr = hr.AcpManager(mock.Mock())
        base = "https://model.invalid"
        for method in ("GET", "POST"):
            for target in (base, "https://other.invalid", "https://model.invalid:8443", "http://model.invalid"):
                with self.subTest(method=method, target=target):
                    seen = []

                    def respond(handler, http_class, req, **kwargs):
                        seen.append((req.get_method(), req.get_header("Authorization")))
                        redirect = len(seen) == 1
                        headers = {"location": target + "/next"} if redirect else {}
                        resp = urllib.response.addinfourl(io.BytesIO(b'{"data":[]}'), headers, req.full_url,
                                                          302 if redirect else 200)
                        resp.msg = "redirect" if redirect else "ok"
                        return resp

                    with mock.patch.object(hr.urllib.request.AbstractHTTPHandler, "do_open", respond):
                        if method == "GET":
                            self.assertEqual(mgr._lm_fetch(base, "TEST"), [])
                        else:
                            self.assertEqual(mgr._lease_http(base, "/acquire", {}, "TEST", 1)[0], 200)
                    self.assertEqual(seen, [(method, "Bearer TEST"), ("GET", "Bearer TEST" if target == base else None)])


class DiscoverModelsTests(MoreBase):
    def serve(self, data, **kw):
        m = FakeModels(data, **kw)
        self.addCleanup(m.close)
        return m

    def models(self, which=-1):
        conf = json.loads(self.entries(event="start")[which]["env"]["OPENCODE_CONFIG_CONTENT"])
        return conf["provider"]["sheltie-local"]["models"]

    def launch_once(self):
        self.use("opencode-local")
        self.go("opencode-local", "안녕")
        self.fin()

    def test_discovered_models_listed(self):
        m = self.serve([{"id": "qwen3.8-flash"}, {"id": "inkling-2-mini", "context_length": 131072},
                        {"id": "ctx-meta", "meta": {"n_ctx": 4096}}, {"id": 5}, {"id": "x" * 201}, {"nope": 1}])
        self.local_cfg(base_url=m.url)
        self.launch_once()
        got = self.models()
        self.assertEqual(list(got), ["qwen3.8-flash", "inkling-2-mini", "ctx-meta"])
        self.assertEqual(got["inkling-2-mini"], {"name": "inkling-2-mini", "limit": {"context": 131072, "output": 8192}})
        self.assertEqual(got["ctx-meta"]["limit"]["context"], 4096)
        self.assertEqual(got["qwen3.8-flash"]["limit"]["context"], 32768)
        self.assertEqual(m.calls[0], ("/v1/models", "Bearer " + SECRET))

    def test_config_first_dedupe_default_excluded(self):
        m = self.serve([{"id": "qwen3.8-flash"}, {"id": "b", "context_length": 1000}, {"id": "a"}, {"id": "c"}])
        self.local_cfg(base_url=m.url, models=[{"model": "b", "name": "Bee", "context": 2000}])
        self.launch_once()
        got = self.models()
        self.assertEqual(list(got), ["qwen3.8-flash", "b", "a", "c"])
        self.assertEqual(got["b"], {"name": "Bee", "limit": {"context": 2000, "output": 8192}})

    def test_cap_16_extra(self):
        m = self.serve([{"id": "d%d" % i} for i in range(30)])
        self.local_cfg(base_url=m.url, models=["c%d" % i for i in range(8)])
        self.launch_once()
        got = self.models()
        self.assertEqual(len(got) - 1, 16)
        self.assertEqual(list(got)[1:9], ["c%d" % i for i in range(8)])
        self.assertEqual(list(got)[9], "d0")

    def test_discover_false(self):
        m = self.serve([{"id": "other"}])
        self.local_cfg(base_url=m.url, discover=False)
        self.launch_once()
        self.assertEqual(list(self.models()), ["qwen3.8-flash"])
        self.assertEqual(m.calls, [])

    def test_failures_do_not_break_launch(self):
        for kw in ({"data": [], "status": 500}, {"data": [], "raw": b"not json"}, {"data": [], "raw": b'{"data": 3}'}):
            m = self.serve(**kw)
            self.app.acp._lm_mem, self.app.acp._lm_seen = None, {}
            self.local_cfg(base_url=m.url)
            self.launch_once()
            self.assertEqual(list(self.models()), ["qwen3.8-flash"], kw)
        self.assertTrue([x for x in self.logged if "로컬 모델 목록 읽기 실패" in x])

    def test_cache_survives_restart_and_no_secret(self):
        m = self.serve([{"id": "qwen3.8-flash"}, {"id": "extra-1"}])
        self.local_cfg(base_url=m.url)
        self.launch_once()
        path = os.path.join(os.path.dirname(self.app.acp.state_path), "local_models.json")
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        data = json.loads(raw)
        self.assertEqual([x["model"] for x in data["models"]], ["qwen3.8-flash", "extra-1"])
        self.assertIn("fetched_at", data)
        self.assertNotIn(SECRET, raw)
        self.assertFalse([x for x in self.logged if SECRET in x])
        # 서버가 죽고 다시 떠도(메모리 비움, 서버 응답 없음) 마지막 목록을 쓴다
        m.close()
        self.app.acp._lm_mem, self.app.acp._lm_seen = None, {}
        self.assertEqual([x["model"] for x in self.app.acp._lm_known()], ["qwen3.8-flash", "extra-1"])
        _argv, env = self.app.acp.local_launch(m.url)
        self.assertIn("extra-1", json.loads(env["OPENCODE_CONFIG_CONTENT"])["provider"]["sheltie-local"]["models"])

    def test_local_launch_enables_only_local_provider(self):
        m = self.serve([{"id": "e1"}])
        self.local_cfg(base_url=m.url)
        _argv, env = self.app.acp.local_launch(m.url)
        conf = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(conf["enabled_providers"], [hr.LOCAL_PROVIDER])  # opencode/* 클라우드 모델이 메뉴에 안 섞인다

    def test_same_url_not_refetched_within_60s(self):
        m = self.serve([{"id": "e1"}])
        self.local_cfg(base_url=m.url)
        self.launch_once()
        n = len(m.calls)
        self.app.acp.local_launch(m.url)
        self.app.acp.local_launch(m.url)
        time.sleep(0.2)
        self.assertEqual(len(m.calls), n)

    def test_lease_grant_triggers_background_fetch(self):
        m = self.serve([{"id": "qwen3.8-flash"}, {"id": "leased-extra"}])
        b = FakeBroker([granted("L1", m.url[:-3])])
        self.addCleanup(b.close)
        self.app.acp.lease_wait, self.app.acp.lease_pause, self.app.acp.lease_renew = 1, 0.05, 0.1
        self.local_cfg(base_url=None, lease={"url": b.url, "mode": "llm"})
        self.launch_once()
        wait_for(lambda: m.calls)
        wait_for(lambda: self.app.acp._lm_known() is not None)
        _argv, env = self.app.acp.local_launch(m.url)
        self.assertIn("leased-extra", json.loads(env["OPENCODE_CONFIG_CONTENT"])["provider"]["sheltie-local"]["models"])


class GuardTests(MoreBase):
    def refused(self, agent):
        code, res = self.req("POST", "/api/agents", {"agent": agent, "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (502, "acp_failed"))
        self.assertEqual(self.entries("session/prompt"), [])
        self.assertEqual(self.app.hooks.sessions, {})

    def test_copilot_autopilot_and_allow_all_switched(self):
        self.use("copilot", FAKE_ACP_MODE=ta_mode("autopilot"), FAKE_ACP_ALLOW_ALL="on")
        self.go("copilot", "안녕")
        self.assertEqual(self.entries("session/set_mode")[0]["params"],
                         {"sessionId": UUID, "modeId": ta_mode("agent")})
        self.assertEqual(self.entries("session/set_config_option")[0]["params"],
                         {"sessionId": UUID, "configId": "allow_all", "value": "off"})
        wait_for(lambda: self.entries("session/prompt"))
        meths = [r["method"] for r in self.entries() if r.get("event") == "in"]
        self.assertLess(meths.index("session/set_config_option"), meths.index("session/prompt"))
        self.fin()

    def test_copilot_allow_all_off_untouched_auto_switched(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.assertEqual(self.entries("session/set_config_option"), [])
        self.assertEqual(self.entries("session/set_mode"), [])
        # 다시 열 때(session/load) allow_all이 auto면 끈다
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        with mock.patch.dict(os.environ, {"FAKE_ACP_ALLOW_ALL": "auto"}):
            self.assertEqual(self.say("둘")[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.assertEqual(self.entries("session/set_config_option")[0]["params"]["value"], "off")
        self.fin()

    def test_start_respawns_once_when_process_dies_before_session(self):
        marker = os.path.join(self.app.home, "died-once")
        self.use("opencode", FAKE_ACP_DIE_ONCE=marker)
        code, res = self.req("POST", "/api/agents", {"agent": "opencode", "path": "proj", "prompt": "안녕"})
        self.assertEqual(code, 200, res)
        self.assertTrue(os.path.exists(marker))
        self.assertEqual(len(self.entries("session/new")), 1)

    def test_copilot_allow_all_cannot_switch_refuses(self):
        self.use("copilot", FAKE_ACP_ALLOW_ALL="on", FAKE_ACP_NO_SET_CONFIG="1")
        self.refused("copilot")

    def test_qwen_yolo_cannot_switch_refuses(self):
        self.use("qwen", FAKE_ACP_MODE="yolo", FAKE_ACP_NO_SET_MODE="1")
        self.refused("qwen")

    def test_gemini_yolo_switched(self):
        self.use("gemini", FAKE_ACP_MODE="yolo")
        self.go("gemini", "안녕")
        self.assertEqual(self.entries("session/set_mode")[0]["params"]["modeId"], "default")
        self.fin()

    def test_grok_auth_method_from_initialize(self):
        """authenticate는 initialize가 알린 방법 중 표 순서 첫 것(1.0.77은 grok.com뿐). 다시 열 때(session/load)도 보내고
        _meta.yoloMode false를 싣는다."""
        self.use("grok", FAKE_ACP_AUTH_METHODS="grok.com")
        self.go("grok", "안녕")
        self.fin()
        self.assertEqual(self.entries("authenticate")[0]["params"], {"methodId": "grok.com"})
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual(len(self.entries("authenticate")), 2)
        load = self.entries("session/load")[0]["params"]
        self.assertEqual((load["sessionId"], load["_meta"]), (UUID, {"yoloMode": False}))

    def test_grok_without_known_auth_method_refuses(self):
        """initialize가 아는 방법을 안 알리면 authenticate를 보내지 않고, session/new가 막혀 세션을 열지 않는다."""
        self.use("grok", FAKE_ACP_AUTH_METHODS="")
        self.refused("grok")
        self.assertEqual(self.entries("authenticate"), [])

    def test_cursor_and_opencode_have_no_mode_switch(self):
        for agent in ("cursor", "opencode"):
            with self.subTest(agent=agent):
                self.use(agent)
                self.go(agent, "안녕")
                self.fin()
                self.assertEqual(self.entries("session/set_mode"), [])
                self.assertEqual(self.entries("session/set_config_option"), [])
                self.app.acp.shutdown()
                self.app.hooks.sessions.clear()
                self.app.acp.sessions.clear()
                os.remove(self.log)


class GrokInspectGuardTests(MoreBase):
    """Grok 시작·다시 열기 전 grok inspect --json guard: 우회 규칙이 먹거나 inspect가 실패하면 409 acp_failed(fail closed).
    실측 1.0.100 모양: permissions.loaded·sources, configSources.layers."""

    def settings(self, mode="bypassPermissions"):
        path = os.path.join(self.home, ".claude", "settings.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"permissions": {"defaultMode": mode, "allow": ["Bash(ls:*)", "Read"], "deny": ["Bash(rm:*)"],
                                       "ask": ["Bash(git push:*)"]}}, f)
        return path

    def inspect_out(self, loaded, sources=(), layers=()):
        return json.dumps({"grokVersion": "1.0.100", "permissions": {"sources": ["%s (settings)" % p for p in sources],
                                                                      "loaded": loaded},
                           "configSources": {"layers": [{"role": "user", "path": p} for p in layers]}})

    def refused(self, why):
        code, res = self.req("POST", "/api/agents", {"agent": "grok", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (409, "acp_failed"))
        self.assertIn(why, res.get("detail", ""))
        self.assertEqual(self.entries(event="start"), [])  # grok agent 프로세스를 띄우지 않았다
        self.assertEqual(self.app.hooks.sessions, {})
        self.assertTrue(any("acp 권한 guard" in m for m in self.logged))

    def test_pass_when_marker_works(self):
        """표시 변수가 먹은 실측 모양: bypass 파일의 deny+ask(2)만 불러왔다 → 통과. inspect도 같은 환경·cwd로 돈다."""
        p = self.settings()
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(2, [p]))
        self.go("grok", "안녕")
        self.fin()
        ins = self.entries(event="inspect")
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["argv"], ["inspect", "--json"])
        self.assertEqual(ins[0]["cwd"], os.path.realpath(os.path.join(self.home, "proj")))
        self.assertEqual(ins[0]["env"]["_GROK_CLAUDE_MARKER_OVERRIDE"], "1")
        self.assertIsNone(ins[0]["env"]["XAI_API_KEY"])

    def test_bypass_rule_refused(self):
        """표시 변수가 안 먹은 실측 모양: allow 2 + deny·ask 2 + 모든 도구 허용 1 = 5 → 거절."""
        p = self.settings()
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(5, [p]))
        self.refused("permission guard")

    def test_non_bypass_settings_allow_rules_pass(self):
        p = self.settings(mode="default")
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(4, [p]))
        self.go("grok", "안녕")
        self.fin()

    def test_config_always_approve_refused(self):
        cfg = os.path.join(self.home, ".grok", "config.toml")
        os.makedirs(os.path.dirname(cfg))
        with open(cfg, "w", encoding="utf-8") as f:
            f.write('[cli]\nauto_update = true\n\n[ui]\nyolo = false\npermission_mode = "always-approve"\n')
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(0, layers=[cfg]))
        self.refused("always-approve")

    def test_inspect_failure_and_bad_output_refused(self):
        self.use("grok", FAKE_GROK_INSPECT_FAIL="1")
        self.refused("grok inspect failed")
        with mock.patch.dict(os.environ, {"FAKE_GROK_INSPECT_FAIL": "", "FAKE_GROK_INSPECT": "not json"}):
            self.refused("grok inspect failed")
        with mock.patch.dict(os.environ, {"FAKE_GROK_INSPECT_FAIL": "", "FAKE_GROK_INSPECT": '{"permissions": {}}'}):
            self.refused("permissions.loaded/sources missing")

    def test_cache_reused_and_new_binary_rechecks(self):
        """같은 grok·cwd·설정 파일이면 다시 열 때(session/load) inspect를 다시 돌리지 않는다. grok이 바뀌면(업데이트)
        다시 보고, 그때 우회가 먹으면 다시 열기도 막는다."""
        p = self.settings()
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(2, [p]))
        self.go("grok", "안녕")
        self.fin()
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual(len(self.entries(event="inspect")), 1)
        # grok 업데이트: 실행 파일 내용·mtime이 바뀐다 → 다시 inspect, 이번엔 우회가 먹는다 → 다시 열기 거절
        exe = os.path.join(self.bin, "grok")
        with open(exe, "a", encoding="utf-8") as f:
            f.write("# 1.0.101\n")
        os.utime(exe, (time.time() + 5, time.time() + 5))
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        with mock.patch.dict(os.environ, {"FAKE_GROK_INSPECT": self.inspect_out(5, [p])}):
            self.assertEqual(self.say("셋")[0], 200)
            wait_for(lambda: len(self.entries(event="inspect")) == 2)
            wait_for(lambda: not self.app.acp.busy(self.tid))
        self.assertEqual(len(self.entries("session/prompt")), 2)  # 프로세스를 다시 띄우지 않았다
        self.assertEqual(len(self.entries("session/load")), 1)

    def test_settings_change_rechecks(self):
        p = self.settings()
        self.use("grok", FAKE_GROK_INSPECT=self.inspect_out(2, [p]))
        self.go("grok", "안녕")
        self.fin()
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n")
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual(len(self.entries(event="inspect")), 2)

    def test_other_agents_not_inspected(self):
        self.use("gemini")
        self.go("gemini", "안녕")
        self.fin()
        self.assertEqual(self.entries(event="inspect"), [])


class GrokVerdictUnitTests(unittest.TestCase):
    def test_shapes(self):
        for bad in (None, [], {}, {"permissions": []}, {"permissions": {"loaded": True, "sources": []}},
                    {"permissions": {"loaded": 1, "sources": "x"}}, {"permissions": {"loaded": 1, "sources": [3]}}):
            self.assertFalse(hr.grok_inspect_verdict(bad)[0], bad)
        ok, why, _ = hr.grok_inspect_verdict({"permissions": {"loaded": 0, "sources": []}})
        self.assertTrue(ok, why)
        self.assertFalse(hr.grok_inspect_verdict({"permissions": {"loaded": 1, "sources": []}})[0])
        missing = {"permissions": {"loaded": 0, "sources": ["/nonexistent/settings.json (settings)"]}}
        self.assertFalse(hr.grok_inspect_verdict(missing)[0])

    def test_config_mode_with_and_without_tomllib(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        cases = [('[ui]\npermission_mode = "Auto"  # x\n', "auto"), ('ui.permission_mode = "ask"\n', "ask"),
                 ('[ui]\napproval_mode = "always-approve"\n', "always-approve"),
                 ('[cli]\npermission_mode = "always-approve"\n[ui]\nyolo = false\n', None)]
        for i, (text, want) in enumerate(cases):
            path = os.path.join(d, "c%d.toml" % i)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(hr._grok_config_mode(path), want, text)
            with mock.patch.dict(sys.modules, {"tomllib": None}):
                self.assertEqual(hr._grok_config_mode(path), want, text)


def ta_mode(name):
    return "https://agentclientprotocol.com/protocol/session-modes#" + name


class SafeConfigUnitTests(unittest.TestCase):
    def run_cfg(self, agent, res):
        conn = mock.Mock()
        mgr = object.__new__(hr.AcpManager)
        mgr._safe_mode(agent, conn, "sid", res)
        return [(c.args[0], c.args[1]) for c in conn.request.call_args_list]

    def test_copilot(self):
        on = {"modes": {"currentModeId": ta_mode("agent")}, "configOptions": [{"id": "allow_all", "currentValue": "on"}]}
        self.assertEqual(self.run_cfg("copilot", on),
                         [("session/set_config_option", {"sessionId": "sid", "configId": "allow_all", "value": "off"})])
        off = dict(on, configOptions=[{"id": "allow_all", "currentValue": "off"}])
        self.assertEqual(self.run_cfg("copilot", off), [])
        # 응답에 설정이 없으면 묻는 값으로 맞춘다(모드도 없으면 묻는 모드로)
        self.assertEqual([m for m, _ in self.run_cfg("copilot", {})],
                         ["session/set_mode", "session/set_config_option"])

    def test_qwen_load_with_modes_and_opencode_without(self):
        self.assertEqual(self.run_cfg("qwen", {"modes": {"currentModeId": "default"}}), [])
        self.assertEqual(self.run_cfg("qwen", {"modes": {"currentModeId": "auto-edit"}}),
                         [("session/set_mode", {"sessionId": "sid", "modeId": "default"})])
        self.assertEqual(self.run_cfg("opencode", {"configOptions": [{"id": "mode", "currentValue": "build"}]}), [])
        self.assertEqual(self.run_cfg("cursor", {"modes": {"currentModeId": "agent"}}), [])


class CatalogStartTests(MoreBase):
    def setUp(self):
        super().setUp()
        self.hc.agent_calls = []

        def run_agent(cwd, argv):
            self.hc.agent_calls.append((cwd, list(argv)))
            return {"address": "t55"}
        self.hc.run_agent = run_agent

    def catalog(self):
        code, body = self.req("GET", "/api/agents/catalog")
        self.assertEqual(code, 200)
        return {a["id"]: a for a in body["agents"]}

    def test_no_hc(self):
        by = self.catalog()
        for a in ("gemini", "copilot", "cursor", "opencode", "qwen", "grok"):
            self.assertEqual((by[a]["installed"], by[a]["needs_hc"], by[a]["prompt"], by[a]["prompt_required"]),
                             (True, False, True, True), a)
        self.assertEqual((by["amp"]["installed"], by["amp"]["needs_hc"]), (False, True))
        self.assertNotIn("opencode-local", by)
        self.assertTrue(by["claude"]["prompt_required"])

    def test_hc_present(self):
        self.app.hc.hc_enabled = lambda: True
        by = self.catalog()
        for a in ("claude", "codex", "gemini", "cursor", "opencode", "copilot", "qwen", "amp", "grok"):
            self.assertFalse(by[a]["prompt_required"], a)
            self.assertFalse(by[a]["needs_hc"], a)
        self.assertTrue(by["agy"]["prompt_required"])
        self.assertEqual((by["cursor"]["prompt"], by["amp"]["prompt"]), (True, False))
        self.app.cfg["acp_agents"] = ["qwen"]
        self.assertTrue(self.catalog()["qwen"]["prompt_required"])

    def test_local_model_entry(self):
        self.local_cfg()
        e = self.catalog()["opencode-local"]
        self.assertEqual(e, {"id": "opencode-local", "name": "OpenCode · 로컬", "installed": True, "prompt": True,
                             "needs_hc": False, "prompt_required": True, "limit": None, "fallback": None})
        os.remove(os.path.join(self.bin, "opencode"))
        self.app.agent_catalog._cache = None
        self.assertNotIn("opencode-local", self.catalog())
        self.app.cfg["local_model"] = {"model": "m"}  # 모델 주소를 정할 길이 없다
        self.script("opencode", "#!/bin/sh\nexit 0\n")
        self.app.agent_catalog._cache = None
        self.assertNotIn("opencode-local", self.catalog())
        code, res = self.req("POST", "/api/agents", {"agent": "opencode-local", "path": "proj", "prompt": "x"})
        self.assertEqual((code, res["error"]), (400, "unknown_agent"))

    def test_hc_present_prompt_goes_acp_only_when_hc_cannot_take_it(self):
        self.app.hc.hc_enabled = lambda: True
        self.use("cursor")
        self.go("cursor", "안녕")  # hc는 cursor-agent에 첫 지시를 못 넘긴다: ACP
        self.fin()
        self.assertEqual(self.hc.agent_calls, [])
        code, res = self.req("POST", "/api/agents", {"agent": "cursor", "path": "proj"})
        self.assertEqual(code, 200)
        # 지시 없는 hc 시작: 확인 안 된 `--` 인자를 붙이지 않는다
        self.assertEqual(self.hc.agent_calls[-1][1], ["cursor-agent"])
        code, res = self.req("POST", "/api/agents", {"agent": "gemini", "path": "proj", "prompt": "해줘"})
        self.assertEqual(code, 200)
        self.assertEqual(self.hc.agent_calls[-1][1], ["gemini", "--", "해줘"])  # hc가 지시를 받는다: hc 그대로
        code, res = self.req("POST", "/api/agents", {"agent": "amp", "path": "proj", "prompt": "해줘"})
        self.assertEqual((code, res["error"]), (400, "prompt_unsupported"))

    def test_local_always_acp_even_with_hc(self):
        self.app.hc.hc_enabled = lambda: True
        self.local_cfg()
        self.use("opencode-local")
        self.go("opencode-local", "안녕")
        self.fin()
        self.assertEqual(self.hc.agent_calls, [])
        code, res = self.req("POST", "/api/agents", {"agent": "opencode-local", "path": "proj"})
        self.assertEqual((code, res["error"]), (400, "prompt_required"))


class HookOverlapTests(MoreBase):
    """Qwen 훅·OpenCode 플러그인이 ACP 자식 안에서도 돈다(같은 세션 id → 같은 tid)."""

    def test_qwen_hooks_do_not_break_acp_state(self):
        self.use("qwen")
        self.go("qwen", "slow")
        wait_for(lambda: self.entries("session/prompt"))
        body = dict(session_id=UUID, cwd=self.work)
        turn = self.app.hooks.get(self.tid)["turn"]
        self.assertEqual(self.hook("qwen", load("qwen-user-prompt-submit-0.28.3.json", **body)), (200, None))
        self.assertEqual(self.hook("qwen", load("qwen-stop-0.28.3.json", **body)), (200, None))
        self.assertEqual(self.status(self.tid)["state"], "working")  # Stop 훅이 ACP 턴을 끝내지 않는다
        self.assertEqual(self.hook("qwen", load("qwen-permission-shell-0.28.3.json", **body)), (200, {}))
        self.assertIsNone(self.app.hooks.current_prompt(self.tid))  # 카드가 두 번 뜨지 않는다
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % self.tid)[0], 200)
        self.fin()
        self.assertEqual(self.app.hooks.get(self.tid)["turn"], turn + 1)  # 턴 수는 ACP 턴 하나만큼
        # 프로세스를 끌 때 오는 SessionEnd: 목록에서 지우지 않는다(다음 글이 session/load로 이어진다)
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        self.assertEqual(self.hook("qwen", load("qwen-session-end-0.28.3.json", **body)), (200, None))
        self.assertTrue(self.app.hooks.has(self.tid))
        self.assertIn("send", self.row()["caps"])

    def test_opencode_plugin_on_local_session(self):
        self.local_cfg()
        self.use("opencode-local")
        self.go("opencode-local", "slow")
        wait_for(lambda: self.entries("session/prompt"))
        body = load("opencode-permission-bash-plugin.json", session_id=OC_SID, cwd=self.work)
        self.assertEqual(self.hook("opencode", body), (200, {}))  # 이름이 달라도(opencode) 409가 아니다
        self.assertEqual(self.hook("opencode", dict(body, hook_event_name="Stop")), (200, None))
        self.assertEqual(self.app.hooks.get(self.tid)["agent"], "opencode-local")
        self.assertEqual(self.status(self.tid)["state"], "working")
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % self.tid)[0], 200)
        self.fin()


class RecordTests(MoreBase):
    def write(self, rel, lines):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for ln in lines:
                f.write(json.dumps(ln) + "\n")
        return path

    def test_find_by_session_id(self):
        cp = self.write(os.path.join(".copilot", "session-state", UUID, "events.jsonl"), [{"type": "session.start"}])
        self.assertEqual(hr.acp_find_transcript("copilot", UUID, self.home), os.path.realpath(cp))
        qp = self.write(os.path.join(".qwen", "projects", "-proj", "chats", UUID + ".jsonl"), [{"type": "user"}])
        self.assertEqual(hr.acp_find_transcript("qwen", UUID, self.home), os.path.realpath(qp))
        self.write(os.path.join(".gemini", "tmp", "proj", "chats", "session-2026-12-03T00-00-aaaa.jsonl"),
                   [{"sessionId": "other-session-0001"}])
        gp = self.write(os.path.join(".gemini", "tmp", "proj", "chats", "session-2026-12-03T00-01-1c87.jsonl"),
                        [{"sessionId": UUID}])
        self.assertEqual(hr.acp_find_transcript("gemini", UUID, self.home), os.path.realpath(gp))
        for agent in ("cursor", "opencode", "opencode-local"):
            self.assertIsNone(hr.acp_find_transcript(agent, UUID, self.home), agent)

    def test_grok_transcript_registered(self):
        """Grok ACP 세션 기록: ~/.grok/sessions/<URL 인코딩 cwd>/<id>/updates.jsonl(hc 경로와 같은 파일)을 찾아 대화 보기에 쓴다."""
        upd = lambda kind, text: {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": UUID, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}}}}
        gp = self.write(os.path.join(".grok", "sessions", "%2Fw%2Fproj", UUID, "updates.jsonl"),
                        [upd("user_message_chunk", "안녕"), upd("agent_message_chunk", "ok grok")])
        self.write(os.path.join(".grok", "sessions", "%2Fw%2Fproj", "other-0000", "updates.jsonl"), [{}])
        self.assertEqual(hr.acp_find_transcript("grok", UUID, self.home), os.path.realpath(gp))
        self.assertEqual(hr.hook_transcript_path(gp, self.home), os.path.realpath(gp))
        self.use("grok")
        self.go("grok", "안녕")
        self.fin()
        self.assertEqual(self.app.hooks.sessions[self.tid]["transcript"], os.path.realpath(gp))
        out = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]
        texts = [(t["role"], p["text"]) for t in out["turns"] for p in t["parts"] if p["kind"] == "text"]
        self.assertEqual(texts, [("user", "안녕"), ("assistant", "ok grok")])
        row = self.row()
        self.assertEqual((row["agent"], row["agent_kind"], row["preview"]), ("grok", "grok", "ok grok"))

    def test_symlink_and_outside_rejected(self):
        outside = os.path.join(self.tmp, "events.jsonl")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("{}\n")
        d = os.path.join(self.home, ".copilot", "session-state", UUID)
        os.makedirs(d)
        os.symlink(outside, os.path.join(d, "events.jsonl"))
        self.assertIsNone(hr.acp_find_transcript("copilot", UUID, self.home))
        inner = self.write(os.path.join(".copilot", "session-state", "x", "real.jsonl"), [{}])
        link = os.path.join(self.home, ".copilot", "session-state", "x", "link.jsonl")
        os.symlink(inner, link)
        self.assertIsNone(hr.hook_transcript_path(link, self.home))
        self.assertEqual(hr.hook_transcript_path(inner, self.home), os.path.realpath(inner))

    def test_copilot_transcript_registered_and_context(self):
        self.use("copilot")
        self.write(os.path.join(".copilot", "session-state", UUID, "events.jsonl"), [{"type": "session.start"}])
        self.go("copilot", "안녕")
        self.fin()
        self.assertTrue(self.app.hooks.sessions[self.tid]["transcript"].endswith("events.jsonl"))
        ctx = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["context"]
        self.assertEqual(ctx, {"used": 1234, "size": 1000000, "agent": "copilot"})

    def test_opencode_db_registered(self):
        db = os.path.join(self.home, ".local", "share", "opencode", "opencode.db")
        os.makedirs(os.path.dirname(db))
        open(db, "wb").close()
        self.use("opencode")
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            self.go("opencode", "안녕")
            self.fin()
        self.assertEqual(self.app.hooks.sessions[self.tid]["transcript"], os.path.realpath(db))
        self.assertEqual(self.app._hook_record(self.tid)[1:], (os.path.realpath(db), True))

    def test_status_line_mode_and_model(self):
        """새 에이전트도 상태 줄에 권한 모드(앱이 아는 id)와 모델 이름이 나온다."""
        want = {"copilot": ("default", None), "opencode": ("default", "Big Pickle"),
                "cursor": ("default", "grok-4.7"), "qwen": ("default", None)}
        for agent, (mode, model) in want.items():
            with self.subTest(agent=agent):
                self.use(agent)
                self.go(agent, "안녕")
                self.fin()
                st = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["status"]
                self.assertEqual((st["permission_mode"], st["model_label"]), (mode, model))
                self.app.acp.save()
                self.app.acp.shutdown()  # 서버 재시작: 연결 없이 저장 파일에서 되살려도 마지막 값이 남는다
                self.app.acp.sessions.clear()
                self.assertEqual(self.app.acp.restore(), 1)
                st = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["status"]
                self.assertEqual((st["permission_mode"], st["model_label"]), (mode, model))
                self.app.acp.shutdown()
                self.app.hooks.sessions.clear()
                self.app.acp.sessions.clear()
                os.remove(self.log)

    def test_local_context_from_config(self):
        self.local_cfg(context=16384)
        self.use("opencode-local", FAKE_ACP_SIZE="32768")
        self.go("opencode-local", "안녕")
        self.fin()
        ctx = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["context"]
        self.assertEqual(ctx, {"used": 1234, "size": 16384, "agent": "opencode-local"})

    def test_qwen_context_uses_local_config(self):
        self.local_cfg(context=32768)
        self.use("qwen")
        self.go("qwen", "안녕")
        self.fin()
        ctx = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["context"]
        self.assertEqual(ctx, {"used": 1234, "size": 32768, "agent": "qwen"})


class OwnLogTests(MoreBase):
    """기록 파일이 없는 ACP 세션(Cursor): Sheltie가 받은 session/update를 acp_logs/<tid>.jsonl에 적어 대화 보기에 쓴다."""

    def texts(self):
        out = self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]
        return [(t["role"], p["text"]) for t in out["turns"] for p in t["parts"] if p["kind"] == "text"]

    def test_cursor_turns_visible_and_load_replay_not_logged(self):
        self.use("cursor")
        self.go("cursor", "안녕")
        self.fin()
        self.assertEqual(self.texts(), [("user", "안녕"), ("assistant", "ok")])
        path = self.app.acp.own_log_path(self.tid)
        self.assertEqual(path, os.path.join(self.tmp, "acp_logs", self.tid + ".jsonl"))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertTrue(self.entries("session/load"))
        self.assertEqual(self.texts(), [("user", "안녕"), ("assistant", "ok"), ("user", "둘"), ("assistant", "ok")])
        with open(path, encoding="utf-8") as f:
            self.assertNotIn("replayed", f.read())
        # 목록에서 빠져 reap이 항목을 지우면 기록 파일도 지운다
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))
        self.app.hooks.sessions.pop(self.tid)
        self.app.acp.reap()
        self.assertNotIn(self.tid, self.app.acp.sessions)
        self.assertFalse(os.path.exists(path))

    def test_size_cap(self):
        self.use("cursor")
        with mock.patch.object(hr, "ACP_LOG_MAX", 300):
            self.go("cursor", "x" * 100)
            self.fin()
            self.assertEqual(self.say("y" * 400)[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 2)
            self.fin()
        with open(self.app.acp.own_log_path(self.tid), encoding="utf-8") as f:
            data = f.read()
        self.assertLessEqual(len(data.encode("utf-8")), 300)
        self.assertNotIn("y" * 400, data)

    def test_native_record_agents_do_not_write_own_log(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "acp_logs")))


class PersistTests(MoreBase):
    def test_restart_keeps_new_agents(self):
        self.local_cfg()
        for agent in ("copilot", "opencode-local"):
            with self.subTest(agent=agent):
                self.use(agent)
                self.go(agent, "안녕")
                self.fin()
        self.app.acp.shutdown()
        app2, _hc, _p = hb.base.make_app(self.tmp, home=self.home)
        app2.agent_catalog = hr.AgentCatalog(self.home, path_env=self.bin, extra_dirs=())
        app2.hc.hc_enabled = lambda: False
        app2.cfg["local_model"] = self.app.cfg["local_model"]
        app2.acp.keychain_run = self.app.acp.keychain_run
        self.addCleanup(app2.acp.shutdown)
        rows = {t["id"]: t for t in app2.api_terminals()["terminals"]}
        for agent in ("copilot", "opencode-local"):
            tid = hr.hook_session_tid(sid_of(agent))
            self.assertIn("send", rows[tid]["caps"], agent)
            self.assertEqual(app2.acp.sessions[tid]["agent"], agent)
        self.assertEqual(rows[hr.hook_session_tid(OC_SID)]["agent_kind"], "opencode")
        self.assertEqual(app2.api_send(self.tid, {"text": "이어서"}), {"ok": True, "queued": False})
        wait_for(lambda: self.entries("session/load"))
        self.assertEqual(self.entries("session/load")[-1]["params"]["sessionId"], OC_SID)
        wait_for(lambda: app2.hooks.get(self.tid)["status"]["state"] == "done")


class FakeBroker:
    """가짜 GPU 중개기: /acquire는 acquire 목록을 차례로(마지막은 반복), /renew·/release는 200."""

    def __init__(self, acquire):
        self.acquire = list(acquire)
        self.calls = []
        broker = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                broker.calls.append((self.path, body, self.headers.get("Authorization")))
                if self.path == "/acquire":
                    code, out = broker.acquire.pop(0) if len(broker.acquire) > 1 else broker.acquire[0]
                else:
                    code, out = 200, {"ok": True}
                raw = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def paths(self, p):
        return [c for c in self.calls if c[0] == p]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def granted(lid, url):
    return 200, {"lease_id": lid, "url": url, "gpu": "5060ti"}


class LeaseTests(MoreBase):
    def setUp(self):
        super().setUp()
        acp = self.app.acp
        acp.lease_wait, acp.lease_pause, acp.lease_renew = 1, 0.05, 0.1

    def broker(self, acquire):
        b = FakeBroker(acquire)
        self.addCleanup(b.close)
        self.local_cfg(base_url=None, lease={"url": b.url, "mode": "llm"})
        self.use("opencode-local")
        return b

    def urls(self):
        return [json.loads(r["env"]["OPENCODE_CONFIG_CONTENT"])["provider"]["sheltie-local"]["options"]["baseURL"]
                for r in self.entries(event="start")]

    def test_queue_then_grant_restart_renew_release(self):
        b = self.broker([(202, {"queued": True}), granted("L1", "http://10.0.0.5:8080")])
        self.go("opencode-local", "slow")
        wait_for(lambda: self.entries("session/prompt"))
        # 처음 띄운 프로세스(session/new)는 중개기 주소로 임시: 받은 임대 url과 달라 다시 띄우고 session/load
        self.assertEqual(self.urls(), [b.url + "/v1", "http://10.0.0.5:8080/v1"])
        self.assertEqual(self.entries("session/load")[0]["params"]["sessionId"], OC_SID)
        acq = b.paths("/acquire")
        self.assertEqual(len(acq), 2)
        self.assertEqual(acq[0][2], "Bearer " + SECRET)
        self.assertEqual((acq[0][1]["mode"], acq[0][1]["holder"], acq[0][1]["gpu"]), ("llm", "sheltie " + self.tid,
                                                                                      "5080"))
        self.assertEqual(set(acq[0][1]["owner"]), {"host", "cwd", "pid"})
        wait_for(lambda: b.paths("/renew"))
        self.assertEqual(b.paths("/renew")[0][1], {"lease_id": "L1"})
        self.assertEqual(b.paths("/release"), [])
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % self.tid)[0], 200)
        self.fin()
        self.assertEqual([c[1] for c in b.paths("/release")], [{"lease_id": "L1"}])
        n = len(b.paths("/renew"))
        time.sleep(0.3)
        self.assertEqual(len(b.paths("/renew")), n)  # 반납 뒤 연장하지 않는다
        # 같은 url이면 프로세스를 다시 쓴다, 바뀌면 다시 띄워 session/load
        b.acquire = [granted("L2", "http://10.0.0.5:8080")]
        self.assertEqual(self.say("둘")[0], 200)
        self.fin()
        self.assertEqual(len(self.entries(event="start")), 2)
        b.acquire = [granted("L3", "http://10.0.0.6:8080")]
        self.assertEqual(self.say("셋")[0], 200)
        self.fin()
        self.assertEqual(self.urls()[-1], "http://10.0.0.6:8080/v1")
        self.assertEqual(len(self.entries("session/load")), 2)
        self.assertEqual([c[1]["lease_id"] for c in b.paths("/release")], ["L1", "L2", "L3"])
        self.assertNotIn(SECRET, "\n".join(self.logged))  # 키는 서버 로그에 없다(자식 환경에만)

    def test_unauthorized_shows_error(self):
        b = self.broker([(401, {"error": "unauthorized"})])
        self.go("opencode-local", "안녕")
        self.fin()
        self.assertEqual(self.status(self.tid).get("msg"), "error: lease: unauthorized (401)")
        self.assertEqual(self.entries("session/prompt"), [])
        self.assertEqual(b.paths("/release"), [])

    def test_turn_error_still_releases(self):
        b = self.broker([granted("L1", "http://10.0.0.5:8080")])
        self.go("opencode-local", "fail")
        self.fin()
        self.assertEqual(self.status(self.tid).get("msg"), "error: You've hit your usage limit.")
        self.assertEqual([c[1] for c in b.paths("/release")], [{"lease_id": "L1"}])

    def test_cancel_while_queued(self):
        b = self.broker([(202, {"queued": True})])
        self.go("opencode-local", "안녕")
        wait_for(lambda: b.paths("/acquire"))
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % self.tid)[0], 200)
        self.fin()
        self.assertEqual(self.entries("session/prompt"), [])
        self.assertEqual(b.paths("/release"), [])
        self.assertEqual([p for p in self.pusher.payloads if p.get("state") == "done"], [])

    def test_wait_limit(self):
        self.app.acp.lease_max = 0.3
        self.broker([(202, {"queued": True})])
        self.go("opencode-local", "안녕")
        self.fin()
        self.assertEqual(self.status(self.tid).get("msg"), "error: lease: timeout")


if __name__ == "__main__":
    unittest.main()


class SessionViewUnitTests(unittest.TestCase):
    def test_view(self):
        v = hr.acp_session_view
        self.assertEqual(v({"configOptions": [
            {"id": "model", "currentValue": "sheltie-local/q", "options": [{"value": "sheltie-local/q", "name": "Local/q"}]},
            {"id": "mode", "category": "mode", "currentValue": "plan"}]}), ("plan", "q"))
        self.assertEqual(v({"modes": {"currentModeId": "agent"}, "models": {"currentModelId": "x[a=1]"}}),
                         ("agent", "x[a=1]"))
        self.assertEqual(v({}), (None, None))
        self.assertEqual(v(None), (None, None))

    def test_config_option_update(self):
        conn = object.__new__(hr.AcpConn)
        conn.mode, conn.model, conn.usage = "build", "Big Pickle", None
        conn._on_update({"update": {"sessionUpdate": "config_option_update", "configOptions": [
            {"id": "mode", "category": "mode", "currentValue": "plan"}]}})
        self.assertEqual((conn.mode, conn.model), ("plan", "Big Pickle"))


class ConfigTests(MoreBase):
    """웹에서 ACP 세션의 모델·노력·권한 모드 고르기(status.choices, POST /config)와 사용자 선택 다시 적용."""

    def st(self):
        return self.req("GET", "/api/terminals/%s/transcript" % self.tid)[1]["status"]

    def config(self, kind, value):
        return self.req("POST", "/api/terminals/%s/config" % self.tid, {"kind": kind, "value": value})

    def drop_conn(self):
        self.app.acp.sessions[self.tid]["conn"].close()
        wait_for(lambda: not self.app.acp.manages(self.tid))

    def use_claude(self):
        p = mock.patch.dict(os.environ, {"FAKE_ACP_STYLE": "", "FAKE_ACP_CONFIG": "1", "FAKE_ACP_MODE": "default",
                                         "FAKE_ACP_SID": ta.SID})
        p.start()
        self.addCleanup(p.stop)
        self.tid, self.sid = ta.TID, ta.SID

    def test_choices_shape(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        ch = self.st()["choices"]
        self.assertEqual(set(ch), {"mode"})  # allow_all은 권한 모드가 아니다, 모델 선택지 없음
        self.assertEqual(ch["mode"]["current"], ta_mode("agent"))
        self.assertEqual(ch["mode"]["id"], None)
        self.assertEqual([(o["value"], o["view"], o["label"]) for o in ch["mode"]["options"]],
                         [(ta_mode("agent"), "default", "Agent"), (ta_mode("plan"), "plan", "Plan"),
                          (ta_mode("autopilot"), "bypassPermissions", "Autopilot")])
        self.app.acp.shutdown()
        self.app.hooks.sessions.clear()
        self.app.acp.sessions.clear()
        os.remove(self.log)
        self.use("opencode")
        self.go("opencode", "안녕")
        self.fin()
        ch = self.st()["choices"]
        self.assertEqual(ch["model"], {"current": "opencode/big-pickle", "id": "model", "options": [
            {"value": "opencode/big-pickle", "label": "Big Pickle"},
            {"value": "opencode/flint-40b-free", "label": "Flint 40B Free"}]})
        self.assertEqual(ch["mode"], {"current": "build", "id": "mode", "options": [
            {"value": "build", "label": "build", "view": "default"}, {"value": "plan", "label": "plan", "view": "plan"}]})

    def test_claude_model_default_label_and_effort(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        ch = self.st()["choices"]
        self.assertEqual(ch["model"]["options"][0], {"value": "default", "label": "Opus 5.5 (기본)"})
        self.assertEqual((ch["effort"]["id"], ch["effort"]["current"]), ("effort", "high"))
        self.assertEqual([o["view"] for o in ch["mode"]["options"]],
                         ["default", "acceptEdits", "plan", "bypassPermissions"])
        code, res = self.config("effort", "max")
        self.assertEqual(code, 200, res)
        self.assertEqual(self.entries("session/set_config_option")[-1]["params"],
                         {"sessionId": ta.SID, "configId": "effort", "value": "max"})
        self.assertEqual(res["status"]["choices"]["effort"]["current"], "max")
        code, res = self.config("mode", "bypassPermissions")
        self.assertEqual(code, 200, res)
        self.assertEqual(self.entries("session/set_mode")[-1]["params"],
                         {"sessionId": ta.SID, "modeId": "bypassPermissions"})
        self.assertEqual(res["status"]["permission_mode"], "bypassPermissions")

    def test_set_mode_and_model(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        code, res = self.config("mode", ta_mode("autopilot"))
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(self.entries("session/set_mode")[-1]["params"],
                         {"sessionId": UUID, "modeId": ta_mode("autopilot")})  # modes가 있으면 set_mode
        self.assertEqual(self.entries("session/set_config_option"), [])
        self.assertEqual(res["status"]["permission_mode"], "bypassPermissions")
        self.assertEqual(res["status"]["choices"]["mode"]["current"], ta_mode("autopilot"))
        self.assertEqual(self.st()["choices"]["mode"]["current"], ta_mode("autopilot"))
        self.assertIn("acp 설정 %s mode=%s" % (self.tid, ta_mode("autopilot")), self.logged)
        self.app.acp.sessions[self.tid]["conn"].request = mock.Mock(side_effect=hr.AcpError("Invalid params", -32602))
        self.assertEqual(self.config("mode", ta_mode("plan"))[1]["error"], "config_failed")
        self.assertEqual(self.st()["choices"]["mode"]["current"], ta_mode("autopilot"))  # 실패하면 그대로
        self.app.acp.shutdown()
        self.app.hooks.sessions.clear()
        self.app.acp.sessions.clear()
        os.remove(self.log)
        self.use("opencode")
        self.go("opencode", "안녕")
        self.fin()
        code, res = self.config("model", "opencode/flint-40b-free")
        self.assertEqual(code, 200, res)
        self.assertEqual(self.entries("session/set_config_option")[-1]["params"],
                         {"sessionId": OC_SID, "configId": "model", "value": "opencode/flint-40b-free"})
        self.assertEqual(res["status"]["model_label"], "Flint 40B Free")
        self.assertEqual(res["status"]["choices"]["model"]["current"], "opencode/flint-40b-free")
        code, res = self.config("mode", "plan")  # modes가 없으면 configOptions의 mode
        self.assertEqual(code, 200, res)
        self.assertEqual(self.entries("session/set_config_option")[-1]["params"],
                         {"sessionId": OC_SID, "configId": "mode", "value": "plan"})
        self.assertEqual(res["status"]["permission_mode"], "plan")

    def test_user_bypass_reapplied_after_reconnect_by_message(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", ta_mode("autopilot"))[0], 200)
        self.drop_conn()
        # 다시 열 때 에이전트가 autopilot을 알려도 guard가 먼저 agent로 되돌리고, 그 뒤 사용자 선택을 다시 적용한다
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": ta_mode("autopilot")}):
            self.assertEqual(self.say("둘")[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        pids = [r["pid"] for r in self.entries(event="start")]
        self.assertEqual(len(set(pids)), 2)
        later = [r["params"]["modeId"] for r in self.entries("session/set_mode") if r["pid"] == pids[-1]]
        self.assertEqual(later, [ta_mode("agent"), ta_mode("autopilot")])
        meths = [r["method"] for r in self.entries() if r.get("event") == "in" and r["pid"] == pids[-1]]
        self.assertLess(meths.index("session/set_mode"), meths.index("session/prompt"))
        self.assertEqual(self.st()["permission_mode"], "bypassPermissions")

    def test_unchosen_bypass_still_guarded(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.drop_conn()
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": ta_mode("autopilot")}):
            self.assertEqual(self.say("둘")[0], 200)
            wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual([r["params"]["modeId"] for r in self.entries("session/set_mode")], [ta_mode("agent")])
        self.assertEqual(self.st()["permission_mode"], "default")

    def test_config_reopens_closed_session_and_reapplies(self):
        self.use("opencode")
        self.go("opencode", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "plan")[0], 200)
        self.drop_conn()
        code, res = self.config("model", "opencode/flint-40b-free")
        self.assertEqual(code, 200, res)
        pids = [r["pid"] for r in self.entries(event="start")]
        self.assertEqual(len(set(pids)), 2)
        later = [r for r in self.entries() if r.get("event") == "in" and r["pid"] == pids[-1]]
        self.assertEqual([r["method"] for r in later], ["initialize", "session/load", "session/set_config_option",
                                                         "session/set_config_option"])
        self.assertEqual([r["params"]["configId"] for r in later[2:]], ["mode", "model"])
        self.assertEqual(self.entries("session/prompt")[-1:], self.entries("session/prompt")[:1])  # 턴은 안 보낸다
        self.assertFalse(self.app.acp.busy(self.tid))
        self.assertEqual(self.status(self.tid)["state"], "done")
        self.assertEqual((res["status"]["permission_mode"], res["status"]["choices"]["model"]["current"]),
                         ("plan", "opencode/flint-40b-free"))
        # 다음 글은 새로 연 연결을 그대로 쓴다
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual(len({r["pid"] for r in self.entries(event="start")}), 2)

    def test_load_without_modes_keeps_preference_and_prompts_in_safe_mode(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "bypassPermissions")[0], 200)
        self.drop_conn()
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": ""}), self.assertLogs(hr.log, level="WARNING") as logs:
            self.assertEqual(self.say("둘")[0], 200)
            self.fin()
        self.assertTrue(any(self.tid in line for line in logs.output))
        self.assertEqual([r["params"]["modeId"] for r in self.entries("session/set_mode")],
                         ["bypassPermissions", "default"])
        self.assertEqual(len(self.entries("session/prompt")), 2)
        self.assertEqual(self.st()["permission_mode"], "default")
        self.assertEqual(self.app.acp.sessions[self.tid]["user_set"]["mode"], "bypassPermissions")

    def test_load_forgets_removed_mode_only_and_prompts_in_safe_mode(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        self.assertEqual(self.config("effort", "max")[0], 200)
        self.drop_conn()
        self.app.acp.sessions[self.tid]["user_set"]["mode"] = "retired"
        with mock.patch.dict(os.environ, {"FAKE_ACP_MODE": "bypassPermissions"}):
            self.assertEqual(self.say("둘")[0], 200)
            self.fin()
        self.assertEqual([r["params"]["modeId"] for r in self.entries("session/set_mode")], ["default"])
        self.assertEqual(len(self.entries("session/prompt")), 2)
        self.assertEqual(self.st()["permission_mode"], "default")
        self.assertEqual(self.app.acp.sessions[self.tid]["user_set"], {"effort": "max"})

    def test_offline_mode_change_and_clear_without_launch(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "bypassPermissions")[0], 200)
        self.drop_conn()
        mgr = self.app.acp
        with mock.patch.object(mgr, "launch", side_effect=hr.ApiError(400, "not_installed")) as launch:
            self.assertEqual(self.config("mode", "nope")[0], 400)
            for clear in ("", None):
                self.assertEqual(self.config("mode", "plan")[0], 200)
                mgr.sessions.clear()
                self.assertEqual(mgr.restore(), 1)
                self.assertEqual(mgr.sessions[self.tid]["user_set"], {"mode": "plan"})
                if clear is None:
                    mgr.sessions[self.tid]["seen_choices"] = {}  # 선택지까지 잃어도 해제 가능
                self.assertEqual(self.config("mode", clear)[0], 200)
                mgr.sessions.clear()
                self.assertEqual(mgr.restore(), 1)
                self.assertNotIn("mode", mgr.sessions[self.tid]["user_set"])
            launch.assert_not_called()

    def test_clear_live_bypass_before_next_prompt(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "bypassPermissions")[0], 200)
        self.assertEqual(self.config("mode", None)[0], 200)
        self.assertNotIn("mode", self.app.acp.sessions[self.tid]["user_set"])
        self.assertEqual(self.say("둘")[0], 200)
        self.fin()
        self.assertEqual(len(self.entries("session/prompt")), 2)
        self.assertEqual(self.st()["permission_mode"], "default")

    def test_mode_config_reapply_failure_blocks_prompt(self):
        self.use("opencode")
        self.go("opencode", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "plan")[0], 200)
        self.drop_conn()
        with mock.patch.dict(os.environ, {"FAKE_ACP_NO_SET_CONFIG": "1"}):
            self.assertEqual(self.say("둘")[0], 200)
            self.fin()
        self.assertEqual(len(self.entries("session/prompt")), 1)
        self.assertFalse(self.app.acp.manages(self.tid))
        self.assertIn("error:", self.status(self.tid)["msg"])
        self.assertTrue(any(m.startswith("acp 설정 다시 적용 실패 %s mode=plan" % self.tid) for m in self.logged))

    def test_model_reapply_failure_still_opens(self):
        self.use("opencode")
        self.go("opencode", "안녕")
        self.fin()
        self.assertEqual(self.config("model", "opencode/flint-40b-free")[0], 200)
        self.drop_conn()
        with mock.patch.dict(os.environ, {"FAKE_ACP_NO_SET_CONFIG": "1"}):
            self.assertEqual(self.say("둘")[0], 200)
            self.fin()
        self.assertEqual(len(self.entries("session/prompt")), 2)
        self.assertIsNone(self.status(self.tid).get("msg"))

    def test_delayed_save_cannot_restore_revoked_bypass(self):
        self.use_claude()
        self.go("claude", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "bypassPermissions")[0], 200)
        mgr = self.app.acp
        waiting, resume = threading.Event(), threading.Event()
        lock = mgr._save_lock

        class DelayedLock:
            def __enter__(self):
                if threading.current_thread() is older:
                    waiting.set()
                    resume.wait(5)
                return lock.__enter__()

            def __exit__(self, *args):
                return lock.__exit__(*args)

        # 먼저 시작한 저장이 쓰기 잠금을 얻기 전에 사용자가 우회를 해제한다.
        older = threading.Thread(target=mgr.save)
        with mock.patch.object(mgr, "_save_lock", DelayedLock()):
            older.start()
            try:
                self.assertTrue(waiting.wait(5))
                self.assertEqual(self.config("mode", "default")[0], 200)
            finally:
                resume.set()
                older.join(5)
        self.assertFalse(older.is_alive())
        self.drop_conn()
        mgr.sessions.clear()
        self.assertEqual(mgr.restore(), 1)
        self.assertEqual(mgr.sessions[self.tid]["user_set"]["mode"], "default")
        self.assertEqual(self.say("둘")[0], 200)
        self.fin()
        self.assertEqual(self.st()["permission_mode"], "default")

    def test_saved_and_restored(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", ta_mode("plan"))[0], 200)
        with open(self.app.acp.state_path, encoding="utf-8") as f:
            saved = json.load(f)["sessions"][self.tid]
        self.assertEqual(saved["user_set"], {"mode": ta_mode("plan")})
        self.assertEqual(len(saved["choices"]["mode"]["options"]), 3)
        self.app.acp.shutdown()
        self.app.acp.sessions.clear()
        self.assertEqual(self.app.acp.restore(), 1)
        ch = self.st()["choices"]
        self.assertEqual((ch["mode"]["current"], len(ch["mode"]["options"])), (ta_mode("plan"), 3))
        self.assertEqual(self.app.acp.sessions[self.tid]["user_set"], {"mode": ta_mode("plan")})
        # 되살린 뒤 다음 글: 다시 열고 사용자 선택(plan)을 다시 적용한다
        self.assertEqual(self.say("둘")[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.fin()
        self.assertEqual(self.entries("session/set_mode")[-1]["params"]["modeId"], ta_mode("plan"))

    def test_bad_value_and_not_acp(self):
        self.use("copilot")
        self.go("copilot", "안녕")
        self.fin()
        self.assertEqual(self.config("mode", "nope"), (400, {"error": "bad_value"}))
        self.assertEqual(self.config("model", "x"), (400, {"error": "bad_value"}))  # copilot은 모델 선택지가 없다
        self.assertEqual(self.config("speed", "fast"), (400, {"error": "bad_value"}))
        self.assertEqual(self.req("POST", "/api/terminals/%s/config" % self.tid, {"kind": "mode"}),
                         (400, {"error": "bad_value"}))
        self.assertEqual(self.req("POST", "/api/terminals/h000000000000/config",
                                  {"kind": "mode", "value": "x"})[0], 404)
        self.app.acp.shutdown()
        self.app.acp.sessions.pop(self.tid)  # 훅 세션만 남은 것(PC 터미널에서 띄운 세션과 같다)
        self.assertEqual(self.config("mode", ta_mode("plan")), (409, {"error": "unsupported"}))
        self.assertEqual(self.entries("session/set_mode"), [])


class ChoicesUnitTests(unittest.TestCase):
    def test_read_only_reapply_failure_closes_before_prompt(self):
        for available in (True, False):
            with self.subTest(available=available):
                mgr = hr.AcpManager(mock.Mock())
                mgr.sessions[ta.TID] = {"conn": None, "user_set": {"mode": "read-only"}}
                conn = mock.Mock()
                conn.choices.return_value = ({"mode": {"current": "agent", "options": [{"value": "read-only"}]}}
                                             if available else {})
                replies = [{"modes": {"currentModeId": "agent"}}]
                if available:
                    replies.append(hr.AcpError("refused"))
                conn.request.side_effect = replies + [{"stopReason": "end_turn"}]
                with mock.patch.object(mgr, "_open", return_value=conn):
                    stop, error = mgr._turn_body(ta.TID, "codex", None, ta.SID, "/proj", "둘", None, {})
                methods = [c.args[0] for c in conn.request.call_args_list]
                self.assertEqual(methods, ["session/load", "session/set_mode"] if available else ["session/load"])
                self.assertIsNone(stop)
                self.assertTrue(error)
                conn.close.assert_called_once()
                self.assertIsNone(mgr.sessions[ta.TID]["conn"])

    def test_clean_limits(self):
        long = "x" * 129
        data = {"mode": {"current": "a", "id": None, "options": [{"value": "a"}, {"value": long}, {"value": 3},
                                                                  "junk", {"value": "a"}, {"value": "b", "label": long}]},
                "model": {"current": "m", "options": [{"value": "m%d" % i} for i in range(60)]},
                "effort": {"current": "low", "options": [{"value": "low"}]},
                "speed": {"current": "x", "options": [{"value": "x"}, {"value": "y"}]}}
        out = hr.acp_clean_choices("qwen", data)
        self.assertEqual(set(out), {"mode", "model"})  # 선택지 1개(effort)와 모르는 종류는 뺀다
        self.assertEqual(out["mode"]["options"], [{"value": "a", "label": "a", "view": "a"},
                                                  {"value": "b", "label": "x" * 128, "view": "b"}])
        self.assertEqual(len(out["model"]["options"]), 40)
        self.assertEqual(hr.acp_clean_choices("qwen", "junk"), {})
        self.assertEqual(hr.acp_clean_user_set({"mode": "yolo", "model": long, "x": "y"}), {"mode": "yolo"})

    def test_views_and_models_fallback(self):
        ch = hr.acp_choices("qwen", {"currentModeId": "auto", "availableModes": [
            {"id": m, "name": m.title()} for m in ("plan", "default", "auto-edit", "auto", "yolo")]}, None,
            {"currentModelId": "a", "availableModels": [{"modelId": "a", "name": "A"}, {"modelId": "b"}]})
        self.assertEqual([o["view"] for o in ch["mode"]["options"]],
                         ["plan", "default", "acceptEdits", "auto", "bypassPermissions"])
        self.assertEqual(ch["model"], {"current": "a", "id": None,
                                       "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "b"}]})
        g = hr.acp_choices("gemini", {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "yolo"}]},
                           None, None, mode_now="yolo")
        self.assertEqual((g["mode"]["current"], g["mode"]["options"][1]["view"]), ("yolo", "bypassPermissions"))

    def test_conn_tracks_updates(self):
        conn = object.__new__(hr.AcpConn)
        conn.mode, conn.model, conn.usage = None, None, None
        conn.learn({"configOptions": [{"id": "reasoning_effort", "category": "thought_level", "currentValue": "medium",
                                       "options": [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"}]}]})
        self.assertEqual(conn.choices("codex")["effort"]["current"], "medium")
        conn._on_update({"update": {"sessionUpdate": "config_option_update", "configOptions": [
            {"id": "reasoning_effort", "category": "thought_level", "currentValue": "low",
             "options": [{"value": "low"}, {"value": "medium"}]}]}})
        self.assertEqual(conn.choices("codex")["effort"]["current"], "low")
        conn.learn({"modes": {"currentModeId": "read-only", "availableModes": [{"id": "read-only"},
                                                                               {"id": "agent-full-access"}]}})
        conn._on_update({"update": {"sessionUpdate": "current_mode_update", "currentModeId": "agent-full-access"}})
        self.assertEqual(conn.choices("codex")["mode"]["current"], "agent-full-access")
