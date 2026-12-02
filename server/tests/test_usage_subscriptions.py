import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import sheltie as hr  # noqa: E402

hr.log.addHandler(logging.NullHandler())
hr.log.propagate = False

AGY = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.161, "reset_time": "2026-12-08T06:02:08Z"},
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.826, "reset_time": "2026-12-02T19:44:47Z"}]},
    {"name": "Claude and GPT models", "buckets": [
        {"window": "weekly", "remaining_fraction": 0, "reset_time": "2026-12-06T15:57:16Z"},
        {"window": "5h", "disabled": True, "remaining_fraction": 1}]}]}}}


def fake_run(out="", code=0, exc=None):
    def run(argv, **kw):
        if exc:
            raise exc
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr="")
    return run


class Reset(unittest.TestCase):
    def setUp(self):
        hr._usage_sub_cache.clear()


class AgyTest(Reset):
    def test_parse(self):
        r = hr.usage_agy(run=fake_run(json.dumps(AGY)), exe="/x/agy")
        self.assertEqual(r["provider"], "gemini")
        self.assertEqual(r["name"], "Antigravity")
        self.assertIsNone(r["plan"])
        self.assertIsNone(r["error"])
        w = [(x["scope"], x["kind"], x["used_percent"]) for x in r["windows"]]
        self.assertEqual(w, [("Gemini", "session", 17.4), ("Gemini", "week", 83.9), ("Claude·GPT", "week", 100.0)])
        self.assertEqual(r["windows"][1]["resets_at"], "2026-12-08T06:02:08Z")

    def test_failures_drop(self):
        for run in (fake_run("", 1), fake_run("{broken"), fake_run(exc=subprocess.TimeoutExpired("agy", 15)),
                    fake_run(exc=OSError("no")), fake_run(json.dumps({"command": {"data": {"groups": []}}}))):
            self.assertIsNone(hr.usage_agy(run=run, exe="/x/agy"))

    def test_no_exe(self):
        self.assertIsNone(hr.usage_agy(run=fake_run(json.dumps(AGY)), exe=""))


def codex_home(lines):
    d = tempfile.mkdtemp()
    p = os.path.join(d, ".codex", "sessions", "2026", "11", "28")
    os.makedirs(p)
    with open(os.path.join(p, "rollout-a.jsonl"), "w") as f:
        f.write("\n".join(json.dumps(x) for x in lines) + "\n")
    return d


def tok(ts, rl):
    return {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "rate_limits": rl}}


class CodexTest(Reset):
    def test_values(self):
        rl = {"primary": {"used_percent": 12.0, "window_minutes": 300, "resets_at": 1796000000},
              "secondary": {"used_percent": 40.25, "window_minutes": 10080, "resets_at": 1796500000}, "plan_type": "plus"}
        home = codex_home([tok("2026-11-28T01:00:00.000Z", None), tok("2026-11-28T02:00:00.000Z", rl)])
        r = hr.usage_codex(home=home)
        self.assertEqual(r["provider"], "codex")
        self.assertEqual(r["name"], "Codex")
        self.assertEqual(r["plan"], "plus")
        self.assertEqual(r["as_of"], "2026-11-28T02:00:00.000Z")
        self.assertEqual([(w["kind"], w["used_percent"]) for w in r["windows"]], [("session", 12.0), ("week", 40.2)])
        self.assertEqual(r["windows"][0]["resets_at"], hr._usage_iso(1796000000))

    def test_null_only(self):
        home = codex_home([tok("2026-11-28T01:00:00.000Z", {"primary": None, "secondary": None, "plan_type": None})])
        self.assertIsNone(hr.usage_codex(home=home))

    def test_no_files(self):
        self.assertIsNone(hr.usage_codex(home=tempfile.mkdtemp()))

    def test_resets_in_seconds(self):
        rl = {"primary": {"used_percent": 5, "window_minutes": 300, "resets_in_seconds": 3600}, "secondary": None}
        home = codex_home([tok("2026-11-28T02:00:00.000Z", rl)])
        r = hr.usage_codex(home=home)
        self.assertEqual(r["windows"][0]["resets_at"], "2026-11-28T03:00:00Z")


class SubsTest(Reset):
    def setUp(self):
        super().setUp()
        self.lim = {"plan": "max", "windows": [{"kind": "session", "scope": None, "used_percent": 1.0, "resets_at": None}],
                    "error": None}

    def test_order_and_claude_always(self):
        home = codex_home([tok("2026-11-28T02:00:00.000Z",
                               {"primary": {"used_percent": 1, "window_minutes": 300, "resets_in_seconds": 60}})])
        with mock.patch.object(hr, "usage_limits", return_value=self.lim):
            s = hr.usage_subscriptions(run=fake_run(json.dumps(AGY)), exe="/x/agy", home=home)
        self.assertEqual([x["provider"] for x in s], ["claude", "gemini", "codex"])
        self.assertEqual(s[0]["name"], "Claude")
        self.assertEqual(s[0]["plan"], "max")

    def test_one_fails_others_stay(self):
        err = {"plan": None, "windows": [], "error": "network"}
        with mock.patch.object(hr, "usage_limits", return_value=err):
            s = hr.usage_subscriptions(run=fake_run("", 1), exe="/x/agy", home=tempfile.mkdtemp())
        self.assertEqual([x["provider"] for x in s], ["claude"])
        self.assertEqual(s[0]["error"], "network")

    def test_cache(self):
        calls = []

        def run(argv, **kw):
            calls.append(1)
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(AGY), stderr="")
        home = tempfile.mkdtemp()
        with mock.patch.object(hr, "usage_limits", return_value=self.lim):
            hr.usage_subscriptions(run=run, exe="/x/agy", home=home, now=1000.0)
            hr.usage_subscriptions(run=run, exe="/x/agy", home=home, now=1010.0)
            self.assertEqual(len(calls), 1)
            hr.usage_subscriptions(run=run, exe="/x/agy", home=home, now=1011.0, refresh=True)
            self.assertEqual(len(calls), 1)  # USAGE_MIN_REFRESH 안
            hr.usage_subscriptions(run=run, exe="/x/agy", home=home, now=1100.0)
            self.assertEqual(len(calls), 2)

    def test_api_usage_has_subscriptions(self):
        with mock.patch.object(hr, "usage_limits", return_value=self.lim), \
             mock.patch.object(hr, "usage_subscriptions", return_value=[{"provider": "claude"}]), \
             mock.patch.object(hr, "usage_totals", return_value=({}, [], [])), \
             mock.patch.object(hr, "usage_cache_save_throttled"):
            r = hr.api_usage({})
        self.assertEqual(r["subscriptions"], [{"provider": "claude"}])
        self.assertEqual(r["limits"], self.lim)


if __name__ == "__main__":
    unittest.main()
