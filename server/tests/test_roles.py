import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import sheltie as hr  # noqa: E402
from test_agent_catalog import touch_exe  # noqa: E402
from test_sheltie import make_app  # noqa: E402

hr.log.addHandler(logging.NullHandler())
hr.log.propagate = False


def win(pct, resets=None, scope=None, kind="session"):
    return {"kind": kind, "scope": scope, "used_percent": pct, "resets_at": resets}


def subs(**by_provider):
    return [{"provider": p, "windows": w} for p, w in by_provider.items()]


class LimitTests(unittest.TestCase):
    def test_window_full_is_exhausted(self):
        r = hr.agent_limit("claude", subs(claude=[win(100, "2026-12-09T10:00:00Z")]))
        self.assertEqual(r, {"exhausted": True, "resets_at": "2026-12-09T10:00:00Z"})

    def test_99_9_not_exhausted(self):
        r = hr.agent_limit("claude", subs(claude=[win(99.9, "2026-12-09T10:00:00Z")]))
        self.assertEqual(r, {"exhausted": False, "resets_at": None})

    def test_no_windows_or_provider_is_null(self):
        self.assertIsNone(hr.agent_limit("claude", subs(claude=[])))
        self.assertIsNone(hr.agent_limit("claude", []))
        self.assertIsNone(hr.agent_limit("gemini", subs(gemini=[win(100)])))  # 구독 한도를 모르는 에이전트

    def test_resets_at_is_latest_of_exhausted_windows(self):
        w = [win(100, "2026-12-03T10:00:00Z"), win(100, "2026-12-09T10:00:00Z", kind="week"),
             win(50, "2026-12-20T10:00:00Z")]
        self.assertEqual(hr.agent_limit("codex", subs(codex=w)),
                         {"exhausted": True, "resets_at": "2026-12-09T10:00:00Z"})

    def test_exhausted_without_reset_time(self):
        self.assertEqual(hr.agent_limit("codex", subs(codex=[win(100)])), {"exhausted": True, "resets_at": None})

    def test_agy_uses_only_gemini_scope(self):
        w = [win(100, "2026-12-09T10:00:00Z", scope="Claude·GPT"), win(10, None, scope="Gemini")]
        self.assertEqual(hr.agent_limit("agy", subs(gemini=w)), {"exhausted": False, "resets_at": None})
        w = [win(10, None, scope="Claude·GPT"), win(100, "2026-12-09T10:00:00Z", scope="Gemini")]
        self.assertEqual(hr.agent_limit("agy", subs(gemini=w)),
                         {"exhausted": True, "resets_at": "2026-12-09T10:00:00Z"})
        self.assertIsNone(hr.agent_limit("agy", subs(gemini=[win(100, None, scope="Claude·GPT")])))

    def test_provider_error_value_is_null(self):
        # claude 조회 오류: windows가 빈 값이 캐시된다
        with mock.patch.dict(hr._usage_limits_cache, {"value": {"plan": None, "windows": [], "error": "http_401"}}):
            s = hr.usage_subscriptions_cached()
        self.assertIsNone(hr.agent_limit("claude", s))


class AppBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.realpath(tempfile.mkdtemp())
        os.makedirs(os.path.join(self.home, "proj"))
        self.bin = tempfile.mkdtemp()
        for n in ("claude", "codex", "agy"):
            touch_exe(self.bin, n)
        self.app, self.hc, _ = make_app(self.tmp, home=self.home)
        self.hc.run_agent = lambda cwd, argv: {"address": "t55"}
        self.app.agent_catalog = hr.AgentCatalog(self.home, path_env=self.bin, extra_dirs=())
        self.subs = []
        p = mock.patch.object(hr, "usage_subscriptions_cached", lambda: self.subs)
        p.start()
        self.addCleanup(p.stop)
        self.warms = []
        w = mock.patch.object(hr, "warm_subscriptions", lambda: self.warms.append(1))
        w.start()
        self.addCleanup(w.stop)

    def catalog(self):
        return self.app.api_agent_catalog()

    def by(self):
        return {a["id"]: a for a in self.catalog()["agents"]}

    def roles_path(self):
        return os.path.join(self.tmp, "roles.json")


class CatalogTests(AppBase):
    def test_fields_and_empty_roles(self):
        c = self.catalog()
        self.assertEqual(c["roles"], {"plan": None, "build": None})
        for a in c["agents"]:
            self.assertIn("limit", a)
            self.assertIsNone(a["fallback"])
        self.assertIsNone(self.by()["claude"]["limit"])

    def test_fallback_order_claude_codex_agy(self):
        self.subs = subs(claude=[win(100, "2026-12-09T10:00:00Z")])
        a = self.by()["claude"]
        self.assertEqual(a["limit"], {"exhausted": True, "resets_at": "2026-12-09T10:00:00Z"})
        self.assertEqual(a["fallback"], "codex")

    def test_fallback_prefers_roles_then_skips_exhausted_and_missing(self):
        hr.write_private(self.roles_path(), {"plan": "agy", "build": "codex"})
        self.subs = subs(claude=[win(100)])
        self.assertEqual(self.by()["claude"]["fallback"], "agy")  # roles 우선(plan이 먼저)
        self.subs = subs(claude=[win(100)], gemini=[win(100, scope="Gemini")])
        self.assertEqual(self.by()["claude"]["fallback"], "codex")  # agy는 한도 참
        self.subs = subs(claude=[win(100)], gemini=[win(100, scope="Gemini")], codex=[win(100)])
        self.assertIsNone(self.by()["claude"]["fallback"])

    def test_fallback_skips_not_installed(self):
        os.unlink(os.path.join(self.bin, "codex" + (".exe" if os.name == "nt" else "")))
        self.app.agent_catalog = hr.AgentCatalog(self.home, path_env=self.bin, extra_dirs=())
        self.subs = subs(claude=[win(100)])
        self.assertEqual(self.by()["claude"]["fallback"], "agy")

    def test_fallback_skips_agent_without_first_prompt(self):
        hr.write_private(self.roles_path(), {"plan": "cursor", "build": None})  # cursor: 첫 지시 못 받음
        touch_exe(self.bin, "cursor-agent")
        self.app.agent_catalog = hr.AgentCatalog(self.home, path_env=self.bin, extra_dirs=())
        self.subs = subs(claude=[win(100)])
        self.assertEqual(self.by()["claude"]["fallback"], "codex")

    def test_fallback_only_when_exhausted(self):
        self.subs = subs(claude=[win(50)])
        self.assertIsNone(self.by()["claude"]["fallback"])

    def test_broken_roles_file_is_null(self):
        with open(self.roles_path(), "w") as f:
            f.write("{not json")
        self.assertEqual(self.catalog()["roles"], {"plan": None, "build": None})
        hr.write_private(self.roles_path(), {"plan": "nope", "build": 3})
        self.assertEqual(self.catalog()["roles"], {"plan": None, "build": None})
        with open(self.roles_path(), "w") as f:
            f.write("[1]")
        self.assertEqual(self.catalog()["roles"], {"plan": None, "build": None})


class NoExternalCallTests(unittest.TestCase):
    def test_cached_only_no_command_or_network(self):
        app, _hc, _ = make_app(tempfile.mkdtemp())
        with mock.patch.dict(hr._usage_limits_cache, {"at": 0.0, "next": 0.0, "value": None}), \
                mock.patch.dict(hr._usage_sub_cache, {}, clear=True), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("command")), \
                mock.patch.object(hr, "usage_fetch_oauth", side_effect=AssertionError("network")), \
                mock.patch.object(hr, "usage_find_credentials", side_effect=AssertionError("creds")), \
                mock.patch.object(hr, "warm_subscriptions", lambda: None):
            c = app.api_agent_catalog()
        self.assertTrue(all(a["limit"] is None for a in c["agents"]))

    def test_catalog_warms_cache_in_background(self):
        """catalog는 캐시를 기다리지 않고, 뒤쪽 스레드가 usage_subscriptions를 한 번만 부른다."""
        import threading
        started, release = threading.Event(), threading.Event()
        calls = []

        def slow(refresh=False):
            calls.append(refresh)
            started.set()
            release.wait(5)
            return []

        app, _hc, _ = make_app(tempfile.mkdtemp())
        with mock.patch.object(hr, "usage_subscriptions", slow), \
                mock.patch.object(hr, "usage_subscriptions_cached", lambda: []):
            app.api_agent_catalog()
            self.assertTrue(started.wait(5))
            app.api_agent_catalog()  # 앞 스레드가 도는 중: 새로 띄우지 않는다
            release.set()
            for _ in range(100):
                if not hr._usage_warm["running"]:
                    break
                time.sleep(0.02)
        self.assertEqual(calls, [False])
        self.assertFalse(hr._usage_warm["running"])

    def test_uses_cached_values(self):
        cached = {"at": 1.0, "next": 9e18, "value": {"provider": "codex", "windows": [win(100)]}}
        with mock.patch.dict(hr._usage_limits_cache, {"value": {"windows": [win(5)], "error": None}}), \
                mock.patch.dict(hr._usage_sub_cache, {"codex": cached}, clear=True):
            s = hr.usage_subscriptions_cached()
        self.assertEqual({i["provider"] for i in s}, {"claude", "codex"})
        self.assertTrue(hr.agent_limit("codex", s)["exhausted"])


class StartRoleTests(AppBase):
    def start(self, **kw):
        body = {"path": "proj"}
        body.update(kw)
        return self.app.api_agents(body)

    def read(self):
        with open(self.roles_path(), encoding="utf-8") as f:
            return json.load(f)

    def test_role_saved_with_actual_agent(self):
        self.start(agent="codex", role="build")
        self.assertEqual(self.read()["build"], "codex")
        self.start(role="plan")  # agent 없음 = claude
        self.assertEqual(self.read(), {"plan": "claude", "build": "codex"})
        self.assertEqual(self.catalog()["roles"], {"plan": "claude", "build": "codex"})
        if os.name != "nt":
            self.assertEqual(os.stat(self.roles_path()).st_mode & 0o777, 0o600)

    def test_no_role_writes_nothing(self):
        self.start(agent="codex")
        self.assertFalse(os.path.exists(self.roles_path()))

    def test_bad_role_400_and_nothing_started(self):
        for bad in ("review", "", 1, ["plan"]):
            with self.assertRaises(hr.ApiError) as cm:
                self.start(role=bad)
            self.assertEqual((cm.exception.code, cm.exception.body["error"]), (400, "bad_role"))
        self.assertFalse(os.path.exists(self.roles_path()))

    def test_start_failure_does_not_save(self):
        with self.assertRaises(hr.ApiError):
            self.start(agent="gemini", role="plan")  # 미설치
        with self.assertRaises(hr.ApiError):
            self.start(agent="nope", role="plan")
        self.assertFalse(os.path.exists(self.roles_path()))

    def test_exhausted_agent_still_starts(self):
        self.subs = subs(codex=[win(100)])
        self.assertEqual(self.start(agent="codex", role="build"), {"id": "t55"})

    def test_config_json_untouched(self):
        self.start(agent="codex", role="build")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "config.json")))


if __name__ == "__main__":
    unittest.main()
