"""데스크톱 앱(Code 탭) 사이드바를 세션 목록에 합친다: 보관 안 된 local_*.json → 훅 세션(synth), 그리고 agy -p 숨기기."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_sheltie as base  # noqa: E402

hr = base.hr
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
C = "33333333-3333-4333-8333-333333333333"
D = "44444444-4444-4444-8444-444444444444"
HOUR = 3600 * 1000


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class SidebarBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.org = os.path.join(self.root, "acct", "org")
        os.makedirs(self.org)
        self.clock = Clock()
        self.wall = Clock()
        self.wall.t = 1_800_000_000.0
        self.n = 0

    def titles(self):
        return hr.DesktopTitles(self.root, ttl=15, clock=self.clock)

    def backend(self, titles=None):
        return hr.HookBackend(wall=self.wall, titles=titles or self.titles(), home=self.home)

    def write(self, local, **meta):
        meta.setdefault("sessionId", "local_" + local)
        p = os.path.join(self.org, "local_%s.json" % local)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        self.n += 1
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000 * self.n))
        return p

    def jsonl(self, sid, proj="-Users-x-proj"):
        d = os.path.join(self.home, ".claude", "projects", proj)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sid + ".jsonl")
        with open(p, "w", encoding="utf-8") as f:
            f.write("{}\n")
        return os.path.realpath(p)

    def ms(self, hours_ago):
        return int(self.wall.t * 1000) - int(hours_ago * HOUR)


class SidebarMergeTest(SidebarBase):
    def test_non_archived_merged_archived_excluded(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=A, title="열린 세션", cwd="/Users/x/proj",
                   lastActivityAt=self.ms(16))
        self.write("b", cliSessionId=B, title="보관한 세션", cwd="/Users/x/proj", isArchived=True,
                   lastActivityAt=self.ms(1))
        self.write("c", cliSessionId=C, title="", cwd="/Users/x/other", isArchived=False, lastActivityAt=self.ms(20))
        hb = self.backend()
        rows = hb.ls()
        self.assertEqual([r["address"] for r in rows], [hr.hook_session_tid(A), hr.hook_session_tid(C)])
        self.assertEqual([r["name"] for r in rows], ["열린 세션", "other"])
        self.assertEqual({r["agent"] for r in rows}, {"claude"})
        self.assertFalse(hb.has(hr.hook_session_tid(B)))

    def test_state_is_idle_and_status_ms_is_last_activity(self):
        self.write("a", cliSessionId=A, title="열린 세션", cwd="/Users/x/proj", lastActivityAt=self.ms(16))
        hb = self.backend()
        tid = hr.hook_session_tid(A)
        g = hb.get(tid)
        self.assertEqual(g["status"], {"state": "idle", "app": "claude-code"})
        self.assertEqual((g["status_ms"], g["name"], g["cwd"]), (self.ms(16), "열린 세션", "/Users/x/proj"))
        self.assertTrue(hb.has(tid))

    def test_visible_after_restart_and_not_pruned_after_24h(self):
        self.write("a", cliSessionId=A, title="열린 세션", cwd="/Users/x/proj", lastActivityAt=self.ms(18))
        hb = self.backend()
        self.assertEqual(len(hb.ls()), 1)
        self.wall.t += 3 * 24 * 3600  # 3일 뒤
        self.assertEqual(hb.prune(), [])
        self.assertEqual(len(hb.ls()), 1)
        hb2 = self.backend()  # 서버 재시작: 메모리 dict가 빈다
        self.assertEqual(hb2.sessions, {})
        self.assertEqual([r["address"] for r in hb2.ls()], [hr.hook_session_tid(A)])

    def test_no_duplicate_and_hook_state_wins(self):
        self.write("a", cliSessionId="old-id-0000-aaaa", lastAssistantCliSessionId=A, title="앱 제목",
                   cwd="/Users/x/proj", lastActivityAt=self.ms(2))
        hb = self.backend()
        tid = hr.hook_session_tid(A)
        hb.touch(tid, "claude", {"session_id": A, "cwd": "/Users/x/proj"}, self.home)
        hb.set_base(tid, "working", new_turn=True)
        rows = hb.ls()
        self.assertEqual([r["address"] for r in rows], [tid])
        self.assertEqual(hb.get(tid)["status"], {"state": "working", "app": "claude-code"})
        self.assertEqual(rows[0]["name"], "앱 제목")
        # 앱의 옛 CLI id로 온 훅 세션도 같은 항목이다
        hb2 = self.backend()
        old = hr.hook_session_tid("old-id-0000-aaaa")
        hb2.touch(old, "claude", {"session_id": "old-id-0000-aaaa", "cwd": "/Users/x/proj"}, self.home)
        self.assertEqual([r["address"] for r in hb2.ls()], [old])

    def test_hook_with_other_cli_id_replaces_merged_session(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=B, title="두 id", cwd="/w/a",
                   lastActivityAt=self.ms(3))
        hb = self.backend()
        self.assertEqual([r["address"] for r in hb.ls()], [hr.hook_session_tid(B)])  # 먼저 합친 세션
        ta = hr.hook_session_tid(A)
        hb.touch(ta, "claude", {"session_id": A, "cwd": "/w/a"}, self.home)  # 훅은 다른 id로 왔다
        self.assertEqual([r["address"] for r in hb.ls()], [ta])
        self.assertFalse(hb.has(hr.hook_session_tid(B)))

    def test_prior_cli_ids_dedupe(self):
        self.write("a", cliSessionId=A, priorCliSessionIds=[B], title="이어 쓴 세션", cwd="/Users/x/proj",
                   lastActivityAt=self.ms(2))
        hb = self.backend()
        tb = hr.hook_session_tid(B)
        hb.touch(tb, "claude", {"session_id": B, "cwd": "/Users/x/proj"}, self.home)
        self.assertEqual([r["address"] for r in hb.ls()], [tb])

    def test_real_hook_session_keeps_24h_rule_without_app_entry(self):
        hb = self.backend()
        tid = hr.hook_session_tid(D)
        hb.touch(tid, "claude", {"session_id": D, "cwd": "/Users/x/proj"}, self.home)
        self.wall.t += 25 * 3600
        self.assertEqual(hb.prune(), [tid])

    def test_pinned_first_then_recent_activity(self):
        self.write("a", cliSessionId=A, title="가장 최근", cwd="/w/a", lastActivityAt=self.ms(1))
        self.write("b", cliSessionId=B, title="고정(오래됨)", cwd="/w/b", lastActivityAt=self.ms(40), isStarred=True)
        self.write("c", cliSessionId=C, title="중간", cwd="/w/c", lastActivityAt=self.ms(10), isStarred=False)
        hb = self.backend()
        rows = hb.ls()
        self.assertEqual([r["name"] for r in rows], ["고정(오래됨)", "가장 최근", "중간"])
        self.assertEqual([bool(r.get("pinned")) for r in rows], [True, False, False])
        self.assertNotIn("pinned", rows[1])

    def test_archive_in_app_removes_synth_session(self):
        p = self.write("a", cliSessionId=A, title="열린 세션", cwd="/w/a", lastActivityAt=self.ms(3))
        hb = self.backend()
        self.assertEqual(len(hb.ls()), 1)
        with open(p, encoding="utf-8") as f:
            meta = json.load(f)
        meta["isArchived"] = True
        with open(p, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(len(hb.ls()), 1)  # ttl 안: 아직 다시 읽지 않는다
        self.clock.t += 16
        self.assertEqual(hb.ls(), [])
        self.assertFalse(hb.has(hr.hook_session_tid(A)))

    def test_archived_session_with_real_hooks_is_kept_until_prune(self):
        p = self.write("a", cliSessionId=A, title="열린 세션", cwd="/w/a", lastActivityAt=self.ms(3))
        hb = self.backend()
        tid = hr.hook_session_tid(A)
        hb.touch(tid, "claude", {"session_id": A, "cwd": "/w/a"}, self.home)
        hb.ls()
        with open(p, encoding="utf-8") as f:
            meta = json.load(f)
        meta["isArchived"] = True
        with open(p, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.clock.t += 16
        self.assertEqual([r["address"] for r in hb.ls()], [tid])  # 훅이 온 세션은 그대로
        self.wall.t += 25 * 3600
        self.assertEqual(hb.prune(), [tid])  # 앱 정보가 떨어졌으니 24시간 규칙이 다시 적용된다

    def test_unchanged_gen_and_sessions_skips_rescan(self):
        self.write("a", cliSessionId=A, title="a", cwd="/w/a", lastActivityAt=self.ms(3))
        hb = self.backend()
        tid = hr.hook_session_tid(A)
        self.assertTrue(hb.has(tid))
        with mock.patch.object(hr, "hook_session_tid", side_effect=AssertionError("rescan")):
            for _ in range(5):
                self.assertTrue(hb.has(tid))
                hb.ls()

    def test_new_hook_session_triggers_merge_again(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=B, title="두 id", cwd="/w/a",
                   lastActivityAt=self.ms(3))
        hb = self.backend()
        tb, ta = hr.hook_session_tid(B), hr.hook_session_tid(A)
        self.assertTrue(hb.has(tb))
        hb.has(tb)  # 두 번째: 건너뜀
        hb.touch(ta, "claude", {"session_id": A, "cwd": "/w/a"}, self.home)  # 새 훅 세션
        self.assertFalse(hb.has(tb))  # 다시 합쳐 먼저 합친 synth를 뺀다
        self.assertTrue(hb.has(ta))

    def test_first_hook_after_merge_counts_as_new_session(self):
        self.write("a", cliSessionId=A, title="열린 세션", cwd="/w/a", lastActivityAt=self.ms(3))
        hb = self.backend()
        tid = hr.hook_session_tid(A)
        self.assertTrue(hb.has(tid))
        self.assertTrue(hb.touch(tid, "claude", {"session_id": A, "cwd": "/w/a"}, self.home))  # 기준선을 잡는다
        self.assertFalse(hb.touch(tid, "claude", {"session_id": A, "cwd": "/w/a"}, self.home))

    def test_missing_or_broken_app_folder(self):
        hb = hr.HookBackend(wall=self.wall, titles=hr.DesktopTitles(os.path.join(self.root, "none")), home=self.home)
        self.assertEqual(hb.ls(), [])
        with open(os.path.join(self.org, "local_bad.json"), "w") as f:
            f.write("{nope")
        self.write("noid", title="id 없는 세션", cwd="/w/a")
        self.assertEqual(self.backend().ls(), [])
        hb = hr.HookBackend(wall=self.wall, titles=None, home=self.home)
        self.assertEqual(hb.ls(), [])

    def test_prefers_id_with_transcript(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=B, title="두 id", cwd="/w/a",
                   lastActivityAt=self.ms(3))
        path = self.jsonl(A)  # 기록은 cliSessionId 쪽에만 있다
        hb = self.backend()
        rows = hb.ls()
        self.assertEqual([r["address"] for r in rows], [hr.hook_session_tid(A)])
        self.assertEqual(hb.transcript(hr.hook_session_tid(A)), (A, path))


class SidebarAppTest(SidebarBase):
    """App 경로: 목록 응답·대화 기록 경로·이어 말하기."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app, self.hc, self.pusher = base.make_app(self.tmp, home=self.home)
        self.app.hooks.titles = self.titles()

    def test_api_terminals_lists_merged_sessions(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=A, title="열린 세션", cwd="/Users/x/proj",
                   lastActivityAt=self.ms(16), isStarred=True)
        self.write("b", cliSessionId=B, title="보관", cwd="/Users/x/proj", isArchived=True)
        ts = self.app.api_terminals()["terminals"]
        self.assertEqual([t["id"] for t in ts], [hr.hook_session_tid(A)])
        t = ts[0]
        self.assertEqual((t["name"], t["agent_kind"], t["claude"], t["caps"], t.get("pinned")),
                         ("열린 세션", "claude", True, [], True))
        self.assertEqual(t["status"], {"state": "idle", "app": "claude-code"})
        self.assertEqual(t["status_ms"], self.ms(16))

    def test_transcript_path_resolves_like_hook_session(self):
        self.write("a", cliSessionId=A, lastAssistantCliSessionId=A, title="열린 세션", cwd="/Users/x/proj",
                   lastActivityAt=self.ms(16))
        path = self.jsonl(A)
        tid = hr.hook_session_tid(A)
        self.assertEqual(self.app._hook_record(tid), (A, path, False))
        self.assertEqual(self.app.require_terminal(tid)["address"], tid)

    def test_session_without_transcript_has_no_path(self):
        self.write("a", cliSessionId=A, title="새 세션", cwd="/Users/x/proj", lastActivityAt=self.ms(1))
        tid = hr.hook_session_tid(A)
        self.assertEqual(self.app._hook_record(tid), (A, None, False))
        path = self.jsonl(A)  # 나중에 기록이 생기면 다음 훑기에서 찾는다
        self.clock.t += 16
        self.app.hooks.ls()
        self.assertEqual(self.app._hook_record(tid), (A, path, False))

    def test_send_same_as_hook_session_without_waiter(self):
        self.write("a", cliSessionId=A, title="열린 세션", cwd="/Users/x/proj", lastActivityAt=self.ms(1))
        tid = hr.hook_session_tid(A)
        with self.assertRaises(hr.ApiError) as e:
            self.app.api_send(tid, {"text": "안녕"})
        self.assertEqual((e.exception.code, e.exception.body.get("error")), (409, "unsupported"))
        # 훅으로 깨우기 대기자가 붙으면 보낼 수 있는 세션이 된다(기존 훅 세션과 같은 경로)
        self.app.hooks.touch(tid, "claude", {"session_id": A, "cwd": "/Users/x/proj"}, self.home)
        self.app.hooks.attach_waiter(tid)
        self.app.hooks.sessions[tid]["wake_ready"] = True
        self.assertEqual(self.app.api_terminals()["terminals"][0]["caps"], ["send"])


class ClaudePrintModeTest(unittest.TestCase):
    def test_print(self):
        long = "claude -p --model opus --permission-mode plan --max-turns 25 --output-format json --settings {\"a\":1} --append-system-prompt write -p flag now"
        for line in ("claude -p hi", "/Users/x/.local/bin/claude --print hi", "claude --model opus -p x", long,
                     "node /opt/claude/cli.js -p x"):
            with self.subTest(line=line):
                self.assertTrue(hr.claude_print_mode(line))

    def test_interactive(self):
        for line in ("claude", "claude --model opus", "claude --resume abc", "claude --append-system-prompt use a -p flag",
                     "claude fix the -p flag", "claude mcp list -p", "python3 sheltie.py hook claude", "", None):
            with self.subTest(line=line):
                self.assertFalse(hr.claude_print_mode(line))

    def test_parent_lookup(self):
        class R:
            def __init__(self, out):
                self.stdout = out

        outs = {"10": "20 sh -c hook", "20": "30 timeout 900 claude -p x"}
        self.assertFalse(hr.claude_headless_parent(10, lambda a, **k: R(outs[a[-1]])))
        outs["20"] = "30 claude -p x"
        self.assertTrue(hr.claude_headless_parent(10, lambda a, **k: R(outs[a[-1]])))
        self.assertTrue(hr.claude_headless_parent(20, lambda a, **k: R("1 claude --print hi")))
        self.assertFalse(hr.claude_headless_parent(20, lambda a, **k: R("1 claude")))
        self.assertFalse(hr.claude_headless_parent(20, lambda a, **k: R("")))


class AgyPrintModeTest(unittest.TestCase):
    def test_print_flags(self):
        for line in ("agy -p say ok", "/Users/x/.local/bin/agy --print hello", "agy --prompt hi", "agy -p=hi",
                     "agy --model m -p hello", "agy --add-dir /tmp/x -p do it", "agy --dangerously-skip-permissions -p x",
                     "agy --output-format json -p x"):
            with self.subTest(line=line):
                self.assertTrue(hr.agy_print_mode(line))

    def test_interactive_and_others(self):
        for line in ("agy -i say ok", "agy", "agy --model m", "agy -i fix -p flag", "agy --prompt-interactive 'a -p b'",
                     "agy acp --process-per-session", "agy --resume abc", "agy conversations list -p",
                     "node agy -p x", "python3 sheltie.py hook agy", "", None):
            with self.subTest(line=line):
                self.assertFalse(hr.agy_print_mode(line))

    def test_parent_lookup(self):
        class R:
            def __init__(self, out):
                self.stdout = out

        calls = []

        def runner(argv, **kw):
            calls.append(argv)
            return R("agy -p say ok\n")
        with mock.patch.object(hr, "IS_WINDOWS", False):
            self.assertTrue(hr.agy_headless_parent(ppid=4242, runner=runner))
            self.assertEqual(calls[0][-2:], ["-p", "4242"])
            self.assertFalse(hr.agy_headless_parent(ppid=1, runner=lambda a, **k: R("agy -i hi")))

            def boom(a, **k):
                raise OSError("no ps")
            self.assertFalse(hr.agy_headless_parent(ppid=1, runner=boom))
        with mock.patch.object(hr, "IS_WINDOWS", True):
            self.assertFalse(hr.agy_headless_parent(ppid=4242, runner=runner))


class AgyHeadlessHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = os.path.join(self.tmp, "config.json")
        with open(self.cfg, "w") as f:
            json.dump({"token": base.TOKEN, "port": 1, "bind": "127.0.0.1", "push_relay_url": "off", "hc_path": ""}, f)

    def run_cmd(self, headless):
        conns = []

        class Conn:
            def __init__(self, *a, **k):
                conns.append(a)
                raise OSError("no server")
        body = {"hookEventName": "SessionStart", "conversationId": A, "cwd": "/w/a"}
        out = io.BytesIO()
        with mock.patch.dict(os.environ, {"SHELTIE_CONFIG": self.cfg}), \
                mock.patch.object(hr, "agy_headless_parent", return_value=headless), \
                mock.patch.object(hr.http.client, "HTTPConnection", Conn):
            rc = hr.cmd_hook(["agy"], stdin=io.BytesIO(json.dumps(body).encode()), stdout=out, env={})
        return rc, out.getvalue(), conns

    def test_agy_print_run_is_not_sent_to_server(self):
        rc, out, conns = self.run_cmd(True)
        self.assertEqual((rc, out, conns), (0, b"", []))

    def test_interactive_agy_still_reaches_server(self):
        rc, out, conns = self.run_cmd(False)
        self.assertEqual((rc, out), (0, b""))
        self.assertEqual(len(conns), 1)

    def test_other_agents_do_not_look_at_parent(self):
        with mock.patch.object(hr, "agy_headless_parent", side_effect=AssertionError("claude에서 부르면 안 된다")):
            out = io.BytesIO()
            with mock.patch.dict(os.environ, {"SHELTIE_CONFIG": self.cfg}), \
                    mock.patch.object(hr.http.client, "HTTPConnection", side_effect=OSError("x")):
                rc = hr.cmd_hook(["claude"], stdin=io.BytesIO(b'{"session_id": "x"}'), stdout=out, env={})
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
