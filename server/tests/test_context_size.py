"""세션 맥락 크기(transcript 응답의 context): Claude jsonl·Codex rollout·agy ACP usage_update."""
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import sheltie as hr  # noqa: E402

hr.log.addHandler(logging.NullHandler())
hr.log.propagate = False


def asst(inp, cr, cw, out=5, model="claude-opus-5-5", n=0):
    return json.dumps({"type": "assistant", "timestamp": "2026-12-01T00:00:%02dZ" % n, "requestId": "r%d" % n,
                       "message": {"id": "m%d" % n, "model": model, "role": "assistant", "content": [],
                                   "usage": {"input_tokens": inp, "output_tokens": out,
                                             "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}}})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.home = os.path.join(self.d, "home")
        os.makedirs(os.path.join(self.home, ".claude"))

    def write(self, lines, name="t.jsonl"):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return p

    def settings(self, model):
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as f:
            json.dump({"model": model}, f)


class ClaudeContextTests(Base):
    def test_last_assistant_usage_sum_skipping_lines_without_usage(self):
        p = self.write([asst(1, 100, 10, n=1), asst(3, 5000, 200, n=2),
                        json.dumps({"type": "user", "message": {"content": "hi"}}),
                        json.dumps({"type": "assistant", "timestamp": "2026-12-01T00:00:09Z",
                                    "message": {"model": "claude-opus-5-5", "content": []}}),
                        "not json"])
        self.assertEqual(hr.claude_context(p, self.home), {"used": 5203, "size": 200000, "agent": "claude"})

    def test_synthetic_model_is_skipped(self):
        p = self.write([asst(1, 100, 10, n=1), asst(0, 0, 0, model="<synthetic>", n=2)])
        self.assertEqual(hr.claude_context(p, self.home)["used"], 111)

    def test_1m_by_setting_by_model_or_by_used(self):
        p = self.write([asst(1, 10, 0)])
        self.settings("opus[1m]")
        self.assertEqual(hr.claude_context(p, self.home)["size"], 1000000)
        self.settings("opus")
        self.assertEqual(hr.claude_context(p, self.home)["size"], 200000)
        p2 = self.write([asst(1, 10, 0, model="claude-opus-5-5[1m]")], "b.jsonl")
        self.assertEqual(hr.claude_context(p2, self.home)["size"], 1000000)
        p3 = self.write([asst(1, 250000, 0)], "c.jsonl")
        self.assertEqual(hr.claude_context(p3, self.home)["size"], 1000000)

    def test_none_when_no_usage_or_missing_file(self):
        self.assertIsNone(hr.claude_context(self.write(["x", json.dumps({"type": "user"})]), self.home))
        self.assertIsNone(hr.claude_context(os.path.join(self.d, "nope.jsonl"), self.home))

    def test_big_file_reads_only_the_tail(self):
        lines = [asst(1, 1, 1, n=1)] + ["x" * 1000] * 2000 + [asst(7, 8, 9, n=2)]
        p = self.write(lines)
        self.assertGreater(os.path.getsize(p), hr.CONTEXT_TAIL)
        self.assertEqual(hr.claude_context(p, self.home)["used"], 24)


def tc(info):
    return json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": info}})


class CodexContextTests(Base):
    def test_last_info_skipping_null(self):
        a = {"last_token_usage": {"input_tokens": 100, "total_tokens": 120}, "model_context_window": 258400}
        b = {"last_token_usage": {"input_tokens": 4000, "total_tokens": 4100}, "model_context_window": 258400}
        p = self.write([tc(a), tc(b), tc(None), json.dumps({"type": "response_item", "payload": {}})])
        self.assertEqual(hr.codex_context(p), {"used": 4100, "size": 258400, "agent": "codex"})

    def test_bad_values_are_none(self):
        self.assertIsNone(hr.codex_context(self.write([tc(None), "junk"])))
        self.assertIsNone(hr.codex_context(self.write([tc({"last_token_usage": {"total_tokens": "x"}})], "b.jsonl")))
        p = self.write([tc({"last_token_usage": {"total_tokens": 9}})], "c.jsonl")
        self.assertEqual(hr.codex_context(p), {"used": 9, "size": None, "agent": "codex"})


class AgyContextTests(unittest.TestCase):
    def conn(self):
        c = object.__new__(hr.AcpConn)
        c.usage = None
        return c

    def upd(self, **u):
        return {"sessionId": "s", "update": dict({"sessionUpdate": "usage_update"}, **u)}

    def test_usage_update_keeps_latest_and_ignores_others(self):
        c = self.conn()
        c._on_update({"update": {"sessionUpdate": "agent_message_chunk", "content": {}}})
        self.assertIsNone(c.usage)
        c._on_update(self.upd(used=0, size=1048576))
        c._on_update(self.upd(used=16997, size=1048576))
        self.assertEqual(c.usage, {"used": 16997, "size": 1048576})
        c._on_update(self.upd(used="x", size=5))
        c._on_update("junk")
        self.assertEqual(c.usage, {"used": 16997, "size": 1048576})
        c._on_update(self.upd(used=0, size=1048576))  # 멈춘 턴 끝의 0(opencode)은 앞 값을 지운다고 보지 않는다
        self.assertEqual(c.usage, {"used": 16997, "size": 1048576})

    def test_agy_acp_context_per_session(self):
        acp = hr.AgyAcp(None)
        c = self.conn()
        acp.sessions["t1"] = {"conn": c}
        self.assertIsNone(acp.context("t1"))
        c._on_update(self.upd(used=5, size=100))
        self.assertEqual(acp.context("t1"), {"used": 5, "size": 100, "agent": "agy"})
        self.assertIsNone(acp.context("other"))


class AppContextTests(unittest.TestCase):
    def test_failure_and_unknown_agent_are_null(self):
        app = object.__new__(hr.App)
        app.home = "/nonexistent"
        self.assertIsNone(app._context("t", "claude", "/nonexistent/x.jsonl"))
        self.assertIsNone(app._context("t", "opencode", "/x"))
        self.assertIsNone(app._context("t", None, None))


if __name__ == "__main__":
    unittest.main()
