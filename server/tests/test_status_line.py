"""대화 화면 상태 줄(transcript 응답의 status): 모델·캐시 적중·권한 모드·노력."""
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import sheltie as hr  # noqa: E402

hr.log.addHandler(logging.NullHandler())
hr.log.propagate = False


def asst(inp, cr, cw, n=0, model="claude-opus-5-5", effort="medium", mid=None):
    d = {"type": "assistant", "timestamp": "2026-12-01T00:00:%02dZ" % n, "requestId": "r%d" % n,
         "message": {"id": mid or "m%d" % n, "model": model, "role": "assistant", "content": [],
                     "usage": {"input_tokens": inp, "output_tokens": 5,
                               "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}}}
    if effort:
        d["effort"] = effort
    return json.dumps(d)


def user(mode=None):
    d = {"type": "user", "message": {"role": "user", "content": "x"}}
    if mode:
        d["permissionMode"] = mode
    return json.dumps(d)


def turn_ctx(model="gpt-6-sol", approval="on-request", sandbox="workspace-write", effort="high"):
    return json.dumps({"type": "turn_context", "payload": {"model": model, "approval_policy": approval,
                                                           "sandbox_policy": {"type": sandbox}, "effort": effort}})


def token_count(last, total):
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
        "last_token_usage": last, "total_token_usage": total, "model_context_window": 258400}}})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        hr._CLAUDE_SCAN.clear()

    def write(self, lines, name="t.jsonl", mode="w"):
        p = os.path.join(self.d, name)
        with open(p, mode, encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p


class ModelLabelTests(unittest.TestCase):
    def test_labels(self):
        cases = {"claude-opus-5-5": "Opus 5.5", "claude-sonnet-4-5-20250929": "Sonnet 4.5",
                 "claude-sonnet-4-20250514": "Sonnet 4", "claude-3-5-sonnet-20241022": "Sonnet 3.5",
                 "claude-3-opus-20240229": "Opus 3", "claude-fable-5-2": "Fable 5.2", "claude-opus-4-1[1m]": "Opus 4.1",
                 "claude-haiku-5-5": "Haiku 5.5", "gpt-6-sol": "gpt-6-sol"}
        for raw, want in cases.items():
            self.assertEqual(hr.model_label(raw), want, raw)
        for bad in (None, "", "<synthetic>", 5):
            self.assertIsNone(hr.model_label(bad))


class ClaudeStatusTests(Base):
    def test_last_response_and_session_average(self):
        # 마지막: read 900 / (100+900+0) = 90%. 평균: (0+900) / (1000+1000) = 45%
        p = self.write([user("default"), asst(1000, 0, 0, n=1), user(), asst(100, 900, 0, n=2, effort="high")])
        self.assertEqual(hr.claude_status(p), {"model": "claude-opus-5-5", "model_label": "Opus 5.5", "cache_hit": 90,
                                               "cache_hit_avg": 45, "permission_mode": "default", "effort": "high"})

    def test_mode_from_last_line_anywhere_and_permission_mode_record(self):
        p = self.write([user("bypassPermissions"), asst(1, 1, 0, n=1),
                        json.dumps({"type": "permission-mode", "permissionMode": "plan"}), asst(1, 1, 0, n=2)])
        self.assertEqual(hr.claude_status(p)["permission_mode"], "plan")

    def test_repeated_usage_lines_count_once_and_appends_are_incremental(self):
        p = self.write([asst(0, 100, 0, n=1, mid="a"), asst(0, 100, 0, n=1, mid="a")])
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 100)
        self.write([asst(100, 0, 0, n=2)], mode="a")
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 50)

    def test_partial_last_line_is_read_later(self):
        p = self.write([asst(0, 100, 0, n=1)])
        with open(p, "a", encoding="utf-8") as f:
            f.write(asst(100, 0, 0, n=2)[:40])
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 100)
        with open(p, "a", encoding="utf-8") as f:
            f.write(asst(100, 0, 0, n=2)[40:] + "\n")
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 50)

    def test_rewritten_file_restarts(self):
        p = self.write([asst(0, 100, 0, n=1), asst(0, 100, 0, n=2), asst(0, 100, 0, n=3)])
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 100)
        self.write([asst(100, 0, 0, n=1)])
        self.assertEqual(hr.claude_status(p)["cache_hit_avg"], 0)

    def test_missing_values_are_null(self):
        p = self.write([asst(0, 0, 0, n=1, effort=None), asst(0, 0, 0, n=2, model="<synthetic>")])
        st = hr.claude_status(p)
        self.assertEqual((st["model_label"], st["cache_hit"], st["cache_hit_avg"], st["permission_mode"], st["effort"]),
                         ("Opus 5.5", None, None, None, None))
        self.assertIsNone(hr.claude_status(self.write([user(), "junk"], "b.jsonl")))
        self.assertIsNone(hr.claude_status(os.path.join(self.d, "none.jsonl")))


class CodexStatusTests(Base):
    def test_turn_context_and_token_count(self):
        p = self.write([turn_ctx(effort="low"), token_count({"input_tokens": 100, "cached_input_tokens": 0},
                                                           {"input_tokens": 100, "cached_input_tokens": 0}),
                        turn_ctx(), token_count({"input_tokens": 200, "cached_input_tokens": 150},
                                                {"input_tokens": 300, "cached_input_tokens": 150})])
        self.assertEqual(hr.codex_status(p), {"model": "gpt-6-sol", "model_label": "gpt-6-sol", "cache_hit": 75,
                                              "cache_hit_avg": 50, "permission_mode": "on-request", "effort": "high"})

    def test_full_access_is_bypass_and_missing_usage_null(self):
        p = self.write([turn_ctx(approval="never", sandbox="danger-full-access")])
        st = hr.codex_status(p)
        self.assertEqual((st["permission_mode"], st["cache_hit"], st["cache_hit_avg"]), ("bypassPermissions", None, None))
        self.assertIsNone(hr.codex_status(self.write(["junk"], "b.jsonl")))


class AcpModeTests(unittest.TestCase):
    def test_mode_update_and_app_override(self):
        c = object.__new__(hr.AcpConn)
        c.usage = None
        c.mode = None
        c._on_update({"update": {"sessionUpdate": "current_mode_update", "currentModeId": "acceptEdits"}})
        c._on_update({"update": {"sessionUpdate": "current_mode_update", "currentModeId": 5}})
        self.assertEqual(c.mode, "acceptEdits")
        acp = hr.AgyAcp(None)
        acp.sessions["t1"] = {"conn": c}
        self.assertEqual(acp.mode("t1"), "acceptEdits")
        self.assertIsNone(acp.mode("other"))
        app = object.__new__(hr.App)
        app.acp = acp
        self.assertEqual(app._status("t1", "agy", None)["permission_mode"], "acceptEdits")
        self.assertIsNone(app._status("t2", "agy", None))
        self.assertEqual(app._status("t1", "opencode", None)["permission_mode"], "acceptEdits")  # ACP 연결이면 에이전트 무관

    def test_failure_is_null(self):
        app = object.__new__(hr.App)  # acp 없음 → 예외 → None
        self.assertIsNone(app._status("t", "claude", "/nonexistent/x.jsonl"))


if __name__ == "__main__":
    unittest.main()
