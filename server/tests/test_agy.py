"""Antigravity CLI(agy 1.5.8) 훅 세션: camelCase 본문 변환, 목록·working·done, 승인 붙잡기와 agy 결정 JSON,
설치기의 ~/.gemini/config/hooks.json 병합. fixture: tests/fixtures/hooks/agy-*-1.5.8.json(실측, 경로는 가짜)."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_hook_backend as hb  # noqa: E402
from test_hook_backend import load, wait_for  # noqa: E402

hr = hb.hr
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CID = "1c09bec5-4e8a-4f27-ae4d-2033b6312b3d"
TID = "h2033b6312b3d"


class AgyHookTests(hb.HookBase):
    def post(self, name, **over):
        return self.hook("agy", load("agy-%s-1.5.8.json" % name, **over))

    def test_body_conversion(self):
        b = hr.agy_hook_body(load("agy-pretooluse-run-command-1.5.8.json"))
        self.assertEqual((b["hook_event_name"], b["session_id"], b["cwd"], b["tool_name"]),
                         ("PreToolUse", CID, "/Users/me/proj", "run_command"))
        self.assertTrue(b["transcript_path"].endswith("transcript_full.jsonl"))
        self.assertEqual(b["tool_input"]["command"], "ls")
        self.assertEqual(b["tool_input"]["CommandLine"], "ls")
        w = hr.agy_hook_body(load("agy-pretooluse-write-file-1.5.8.json"))["tool_input"]
        self.assertEqual((w["file_path"], w["content"]), (w["Path"], w["Content"]))
        # PreInvocation은 invocationNum 0만 턴 시작, 나머지·Post* 이벤트는 쓰지 않는다
        pre = load("agy-pre-invocation-1.5.8.json")
        self.assertEqual(hr.agy_hook_body(pre)["hook_event_name"], "UserPromptSubmit")
        self.assertEqual(hr.agy_hook_body(pre)["prompt"], pre["lastUserInput"])
        self.assertIsNone(hr.agy_hook_body(dict(pre, invocationNum=1)))
        self.assertIsNone(hr.agy_hook_body(load("agy-post-invocation-1.5.8.json")))
        self.assertIsNone(hr.agy_hook_body(load("agy-posttooluse-run-command-1.5.8.json")))
        self.assertEqual(hr.agy_hook_body({"hookEventName": "Stop"}), {})

    def test_session_listed_working_then_done(self):
        self.assertEqual(self.post("session-start"), (200, None))
        code, body = self.req("GET", "/api/terminals")
        h = {t["id"]: t for t in body["terminals"]}[TID]
        self.assertEqual((h["caps"], h["agent_kind"], h["name"], h["cwd"], h["status"]),
                         ([], "agy", "proj", "/Users/me/proj", {"state": "idle", "app": "agy"}))
        self.assertEqual(self.post("pre-invocation"), (200, None))
        self.assertEqual(self.status(TID), {"state": "working", "app": "agy"})
        # 같은 턴의 두 번째 모델 호출은 상태를 바꾸지 않는다
        self.assertEqual(self.post("pre-invocation", invocationNum=1), (200, None))
        self.assertEqual(self.app.hooks.sessions[TID]["turn"], 0)
        self.assertEqual(self.post("stop"), (200, None))
        self.assertEqual(self.status(TID), {"state": "done", "app": "agy"})
        self.assertEqual(self.app.hooks.sessions[TID]["turn"], 1)
        # 끝남 알림: 사용자 말(PreInvocation 0)을 본 턴의 Stop이 한 번
        done = [p for p in self.pusher.payloads if p.get("state") == "done"]
        self.assertEqual(len(done), 1, self.pusher.payloads)
        self.assertEqual(done[0]["terminal"], TID)

    def test_post_events_and_unknown_do_not_create_session(self):
        for name in ("post-invocation", "posttooluse-run-command"):
            self.assertEqual(self.post(name), (200, None))
        self.assertEqual(self.app.hooks.sessions, {})
        self.assertEqual(self.hook("agy", {"hookEventName": "Stop"})[0], 400)

    def test_unheld_tool_returns_no_output(self):
        # `{}`는 agy가 거부로 읽는다: 읽기 도구는 본문 없이 200
        self.assertEqual(self.post("pretooluse-read-file"), (200, None))
        self.assertEqual(self.app.hooks.queued(TID), 0)

    def test_run_command_hold_allow_and_deny(self):
        body = load("agy-pretooluse-run-command-1.5.8.json", toolCall={
            "id": "call_1", "name": "run_command", "args": {"CommandLine": "touch made_by_agy.txt",
                                                            "toolSummary": "Create a file"}})
        box = self.hook_bg("agy", body)
        p = self.blocked(TID)
        self.assertEqual((p["kind"], p["title"], p["reject_index"], p["always_index"]),
                         ("approval", "Shell command", 1, None))
        self.assertIn("touch made_by_agy.txt", p["body"])
        self.assertEqual(self.status(TID), {"state": "blocked", "kind": "permission", "msg": "approve run_command",
                                            "app": "agy"})
        self.assertEqual(self.pusher.payloads[-1]["aps"]["category"], "HR_PERMISSION")
        self.assertEqual(self.answer(TID, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        self.assertEqual(self.result(box), (200, {"decision": "allow"}))
        self.assertEqual(self.status(TID)["state"], "working")
        box = self.hook_bg("agy", body)
        p = self.blocked(TID)
        self.assertEqual(self.answer(TID, {"action": "always", "prompt_id": p["id"]})[1]["error"], "no_always")
        self.assertEqual(self.prompt_answer(TID, {"prompt_id": p["id"], "option_index": 1})[0], 200)
        self.assertEqual(self.result(box), (200, {"decision": "deny", "reason": hr.HOOK_REJECT_MSG}))

    def test_write_file_card_body_and_stop_releases(self):
        body = load("agy-pretooluse-write-file-1.5.8.json")
        box = self.hook_bg("agy", body)
        p = self.blocked(TID)
        self.assertEqual(p["title"], "Write file")
        self.assertIn("README.txt", p["body"])
        # PC에서 먼저 답해 턴이 끝났다: 붙잡기는 풀리고 done
        self.post("stop")
        wait_for(lambda: not box["th"].is_alive())
        self.assertEqual(self.status(TID)["state"], "done")

    def test_no_device_returns_ask(self):
        with mock.patch.object(self.app, "_hook_push_reachable", return_value=False):
            code, res = self.post("pretooluse-run-command")
        self.assertEqual((code, res), (200, {"decision": "ask"}))

    def test_wake_unsupported(self):
        self.post("session-start")
        code, res = self.req("POST", "/hook/agy/wait", load("agy-stop-1.5.8.json"))
        self.assertEqual((code, res), (200, {"end": "unsupported"}))

    def _write_agy_db(self, sub, rows):
        db = os.path.join(self.home, ".gemini", sub, "conversation_summaries.db")
        os.makedirs(os.path.dirname(db), exist_ok=True)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
                    "preview TEXT NOT NULL DEFAULT '')")
        con.executemany("INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?)", rows)
        con.commit()
        con.close()
        return db

    def _write_agy_transcript(self, sub, cid, recs, fname="transcript_full.jsonl"):
        p = os.path.join(self.home, ".gemini", sub, "brain", cid, ".system_generated", "logs", fname)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return p

    def test_title_preview_transcript_and_attachment(self):
        self._write_agy_db("antigravity", [(CID, "iPhone Sheltie Version Check", "iPhone Sheltie Version Check")])
        self.app.hooks.agy_titles = hr.AgyTitles(hr.agy_summary_dbs(self.home), ttl=15)
        img = os.path.join(self.home, ".gemini", "antigravity", "brain", CID, ".user_uploaded", "shot.jpg")
        os.makedirs(os.path.dirname(img), exist_ok=True)
        with open(img, "wb") as f:
            f.write(b"\xff\xd8\xff\xd9")
        recs = [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>\n지금 최신버전이야?\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
             "media": [{"mime_type": "image/jpeg", "uri": img}]},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "thinking": "Check device version first.",
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": os.path.join(self.home, "proj", "CLAUDE.md")}},
                 {"name": "run_command", "args": {"CommandLine": "git status", "WaitMsBeforeAsync": 5000}},
             ]},
            {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
             "content": "Created At: 2026-11-29T23:08:15+09:00\nCompleted At: 2026-11-29T23:08:16+09:00\n# Sheltie"},
            {"step_index": 3, "source": "MODEL", "type": "GENERIC", "status": "ERROR", "error": "git failed",
             "content": "Created At: 2026-11-29T23:08:15+09:00\nCompleted At: 2026-11-29T23:08:16+09:00\nEncountered error: git failed"},
            {"step_index": 4, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "content": "hidden notice"},
            {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "아니, **한 빌드 전** 버전이야."},
        ]
        tp = self._write_agy_transcript("antigravity", CID, recs)
        self.assertEqual(self.post("stop", transcriptPath=tp), (200, None))

        code, body = self.req("GET", "/api/terminals")
        self.assertEqual(code, 200)
        h = {t["id"]: t for t in body["terminals"]}[TID]
        self.assertEqual(h["name"], "iPhone Sheltie Version Check")
        self.assertEqual(h["preview"], "아니, 한 빌드 전 버전이야.")

        code, tr = self.req("GET", "/api/terminals/%s/transcript?limit=50" % TID)
        self.assertEqual(code, 200)
        self.assertEqual(len(tr["turns"]), 2)
        u_parts = tr["turns"][0]["parts"]
        self.assertEqual(u_parts[0], {"kind": "text", "text": "지금 최신버전이야?"})
        self.assertEqual(u_parts[1]["kind"], "file")
        self.assertEqual((u_parts[1]["name"], u_parts[1]["media"]), ("shot.jpg", "image"))
        a_parts = tr["turns"][1]["parts"]
        self.assertEqual([p["kind"] for p in a_parts], ["thinking", "tool", "tool", "text"])
        self.assertEqual((a_parts[1]["state"], a_parts[1]["output"]), ("ok", "# Sheltie"))
        self.assertEqual((a_parts[2]["state"], a_parts[2]["name"]), ("error", "run_command"))
        self.assertEqual(a_parts[2]["summary"], "git status")
        self.assertEqual(a_parts[3]["text"], "아니, **한 빌드 전** 버전이야.")

        # 대화 속 사용자 첨부 파일 서빙 + 민감 경로 차단
        fd, size, _ = self.app.api_attachment(TID, img)[1:]
        try:
            self.assertEqual(size, 4)
        finally:
            os.close(fd)
        secret = os.path.join(self.home, ".gemini", "oauth_creds.json")
        with open(secret, "w", encoding="utf-8") as f:
            f.write("{}")
        with self.assertRaises(hr.ApiError) as e:
            hr.open_attachment_path(secret, self.home)
        self.assertEqual(e.exception.code, 400)
        with self.assertRaises(hr.ApiError) as e:
            hr.open_attachment_path(tp, self.home)
        self.assertEqual(e.exception.code, 400)

    def test_transcript_fallback_without_hook_path(self):
        # 훅 본문에 transcriptPath가 없어도 conversationId로 brain 아래 기록을 찾는다
        self._write_agy_transcript("antigravity", CID, [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>\n안녕\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "반가워!"},
        ], fname="transcript.jsonl")
        self.assertEqual(self.post("stop", transcriptPath=""), (200, None))
        code, body = self.req("GET", "/api/terminals")
        h = {t["id"]: t for t in body["terminals"]}[TID]
        self.assertEqual(h["preview"], "반가워!")

    def test_desktop_sidebar_sessions_listed_archived_and_quit(self):
        agy_dir = os.path.join(self.home, ".gemini", "antigravity")
        daemon_dir = os.path.join(agy_dir, "daemon")
        ann_dir = os.path.join(agy_dir, "annotations")
        os.makedirs(daemon_dir, exist_ok=True)
        os.makedirs(ann_dir, exist_ok=True)
        with open(os.path.join(daemon_dir, "hub_1.json"), "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid()}, f)

        c_run = "6cf885b0-7143-4fed-89ee-f159d7c3ea17"
        c_free = "fe20bd7f-c687-434c-8413-971e562f922c"
        c_child = "11111111-1111-4111-8111-111111111111"
        c_cli = "22222222-2222-4222-8222-222222222222"
        c_arch = "33333333-3333-4333-8333-333333333333"

        db = os.path.join(agy_dir, "conversation_summaries.db")
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
                    "preview TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0, "
                    "workspace_uris TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '', "
                    "source TEXT NOT NULL DEFAULT '', parent_conversation_id TEXT NOT NULL DEFAULT '', "
                    "not_fully_idle INTEGER NOT NULL DEFAULT 0, killed INTEGER NOT NULL DEFAULT 0, "
                    "last_modified_time TEXT NOT NULL DEFAULT '')")
        con.executemany(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (c_run, "상단바 메뉴 숨기기 요청", "상단바 메뉴 숨기기 요청", 4,
                 '["file:///Users/me/hq-dashboard"]', "CASCADE_RUN_STATUS_RUNNING", "", "", 1, 0,
                 "2026-11-29 16:27:39.385452+00:00"),
                (c_free, "Global Rules Stop List Inquiry", "Global Rules Stop List Inquiry", 2,
                 "", "CASCADE_RUN_STATUS_IDLE", "", "", 0, 0,
                 "2026-11-29 13:57:29.732582+00:00"),
                (c_child, "Subagent", "Subagent", 2,
                 '["file:///Users/me/hq-dashboard"]', "CASCADE_RUN_STATUS_IDLE", "", c_run, 0, 0,
                 "2026-11-29 16:00:00+00:00"),
                (c_cli, "", "CLI one-off", 2,
                 '["file:///Users/me/cli"]', "CASCADE_RUN_STATUS_IDLE", "CORTEX_TRAJECTORY_SOURCE_CLI", "", 0, 0,
                 "2026-11-28 10:00:00+00:00"),
                (c_arch, "Archived Session", "Archived Session", 2,
                 '["file:///Users/me/proj"]', "CASCADE_RUN_STATUS_IDLE", "", "", 0, 0,
                 "2026-11-29 12:00:00+00:00"),
            ],
        )
        con.commit()
        con.close()

        with open(os.path.join(ann_dir, "%s.pbtxt" % c_arch), "w", encoding="utf-8") as f:
            f.write('title:"Archived Session" archived:true')

        self._write_agy_transcript("antigravity", c_run, [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>\n메뉴 숨겨줘\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "메뉴 숨기기 작업 중이야."},
        ])
        self._write_agy_transcript("antigravity", c_free, [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>\n멈춤 목록 알려줘\n</USER_REQUEST>"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "content": "멈춤 목록 정리야."},
        ])

        alive = [True]
        now = [100.0]
        self.app.hooks.agy_titles = hr.AgyTitles(
            hr.agy_summary_dbs(self.home), agy_dir=agy_dir, ttl=3.0,
            clock=lambda: now[0], pid_alive=lambda pid: alive[0] and pid == os.getpid(),
        )
        # 보관된 세션이 예전에 훅으로 등록돼 있었어도 사이드바에서 보관되면 숨겨진다
        self.assertEqual(self.post("stop", conversationId=c_arch), (200, None))
        self.pusher.payloads.clear()

        code, body = self.req("GET", "/api/terminals")
        self.assertEqual(code, 200)
        by_id = {t["id"]: t for t in body["terminals"] if t.get("agent_kind") == "agy"}
        t_run = hr.hook_session_tid(c_run)
        t_free = hr.hook_session_tid(c_free)
        self.assertEqual(set(by_id), {t_run, t_free})
        self.assertEqual((by_id[t_run]["name"], by_id[t_run]["cwd"], by_id[t_run]["status"]["state"]),
                         ("상단바 메뉴 숨기기 요청", "/Users/me/hq-dashboard", "working"))
        self.assertEqual(by_id[t_run]["preview"], "메뉴 숨기기 작업 중이야.")
        self.assertEqual((by_id[t_free]["name"], by_id[t_free]["cwd"], by_id[t_free]["status"]["state"]),
                         ("Global Rules Stop List Inquiry", None, "done"))
        self.assertEqual(by_id[t_free]["preview"], "멈춤 목록 정리야.")

        # 훅 없이도 대화 보기 동작
        code, tr = self.req("GET", "/api/terminals/%s/transcript?limit=50" % t_free)
        self.assertEqual(code, 200)
        self.assertEqual(len(tr["turns"]), 2)
        self.assertEqual(tr["turns"][1]["parts"][0]["text"], "멈춤 목록 정리야.")

        # poll()이 사이드바 done 세션에 대해 가짜 푸시 알림을 보내지 않는다
        self.app.poll(initial=False)
        self.assertEqual(self.pusher.payloads, [])

        # Antigravity 앱 종료 시 데스크톱 사이드바 세션이 목록에서 내려간다
        alive[0] = False
        now[0] += 5.0
        code, body = self.req("GET", "/api/terminals")
        self.assertEqual(code, 200)
        self.assertEqual([t for t in body["terminals"] if t.get("agent_kind") == "agy"], [])


class AgyTitlesAndParserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _make_db(self, rel, rows):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE IF NOT EXISTS conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', "
                    "preview TEXT NOT NULL DEFAULT '')")
        con.executemany("INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?)", rows)
        con.commit()
        con.close()
        return p

    def test_titles_priority_fallback_and_ttl_refresh(self):
        now = [100.0]
        cli_db = self._make_db("cli/conversation_summaries.db", [
            ("c1", "", "CLI 첫 질문"),
            ("c2", "", "CLI 미리보기"),
        ])
        app_db = self._make_db("app/conversation_summaries.db", [
            ("c2", "앱에서 붙은 제목", "앱에서 붙은 제목"),
        ])
        titles = hr.AgyTitles([cli_db, app_db], ttl=15, clock=lambda: now[0])
        self.assertEqual(titles.title("c1"), "CLI 첫 질문")
        self.assertEqual(titles.title("c2"), "앱에서 붙은 제목")
        self.assertIsNone(titles.title("missing"))
        # 제목이 바뀌어도 ttl 안에서는 캐시, 지나면 반영
        self._make_db("app/conversation_summaries.db", [("c2", "바뀐 제목", "바뀐 제목")])
        st = os.stat(app_db)
        os.utime(app_db, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertEqual(titles.title("c2"), "앱에서 붙은 제목")
        now[0] += 16
        self.assertEqual(titles.title("c2"), "바뀐 제목")

    def test_broken_or_missing_db_returns_none(self):
        bad = os.path.join(self.tmp, "bad.db")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("not a sqlite file")
        titles = hr.AgyTitles([os.path.join(self.tmp, "missing.db"), bad])
        self.assertIsNone(titles.title("c1"))

    def test_compact_transcript_double_encoded_args_and_orphan_generic(self):
        # transcript.jsonl: args 값이 JSON 문자열로 한 번 더 감싸져 있다 + 앞부분이 잘려 고아 GENERIC이 먼저 온 경우
        lines = [
            json.dumps({"step_index": 0, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": "orphan"}),
            json.dumps({"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                        "content": "확인해 볼게.",
                        "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"ls -la"',
                                                                        "WaitMsBeforeAsync": "5000"}}]}),
            json.dumps({"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "RUNNING",
                        "content": "Created At: 2026-11-29T23:08:16+09:00\nrunning in bg"}),
        ]
        turns, cut = hr.parse_transcript(lines, 50)
        self.assertFalse(cut)
        self.assertEqual(len(turns), 1)
        parts = turns[0]["parts"]
        self.assertEqual([p["kind"] for p in parts], ["text", "tool"])
        self.assertEqual(parts[1]["input"]["CommandLine"], "ls -la")
        self.assertEqual(parts[1]["input"]["WaitMsBeforeAsync"], 5000)
        self.assertEqual(parts[1]["summary"], "ls -la")
        self.assertEqual((parts[1]["state"], parts[1]["output"]), ("pending", "running in bg"))


class AgyCommandTests(unittest.TestCase):
    """`sheltie.py hook agy`: 서버가 없으면 출력 없이 0(agy는 빈 출력을 허용으로 읽는다)."""

    def test_hook_without_server_prints_nothing(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "server", "sheltie.py"), "hook", "agy"],
                           input=json.dumps(load("agy-pretooluse-run-command-1.5.8.json")).encode(),
                           capture_output=True, env=dict(os.environ, HOME=home, USERPROFILE=home), timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, b""))


class AgyInstallTests(unittest.TestCase):
    """hooks_merge(install.sh에 박힌 것)을 직접 돌려 ~/.gemini/config/hooks.json 병합을 본다."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, ".gemini", "config", "hooks.json")
        text = open(os.path.join(ROOT, "install.sh"), encoding="utf-8").read()
        a = text.index("# ---- hooks_merge.py begin")
        b = text.index("# ---- hooks_merge.py end")
        self.script = os.path.join(self.tmp, "hooks_merge.py")
        with open(self.script, "w", encoding="utf-8") as f:
            f.write(text[a:b])

    def run_merge(self, action, flavor="posix", dry=False):
        args = [sys.executable, self.script, action, "agy", self.path, "/usr/bin/python3", "/h/sheltie.py", flavor]
        if dry:
            args.append("dry")
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
        return r.stdout.strip()

    def write(self, doc):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_fresh_install_shape(self):
        self.assertEqual(self.run_merge("install"), "added")
        d = self.read()
        self.assertEqual(list(d), ["sheltie"])  # 최상위 키가 훅 이름: "hooks" 래핑 없음
        e = d["sheltie"]
        cmd = '"/usr/bin/python3" "/h/sheltie.py" hook agy'
        h = {"type": "command", "command": cmd}
        self.assertEqual(e["SessionStart"], [dict(h, timeout=10)])
        self.assertEqual(e["PreInvocation"], [dict(h, timeout=10)])
        self.assertEqual(e["Stop"], [dict(h, timeout=10)])
        self.assertNotIn("PreToolUse", e)  # 모든 실행·쓰기를 붙잡으면 PC agy가 폰 답을 기다리며 멈춘다
        self.assertFalse(os.path.exists(self.path + ".sheltie-bak"))

    def test_keeps_other_hooks_backup_once_and_is_idempotent(self):
        other = {"lint": {"PostToolUse": [{"matcher": "run_command", "hooks": [{"command": "./lint.sh"}]}]}}
        self.write(other)
        raw = open(self.path, encoding="utf-8").read()
        self.assertEqual(self.run_merge("install"), "added")
        d = self.read()
        self.assertEqual(d["lint"], other["lint"])
        self.assertEqual(open(self.path + ".sheltie-bak", encoding="utf-8").read(), raw)
        self.assertEqual(self.run_merge("install"), "unchanged")
        self.assertEqual(self.read(), d)

    def test_update_when_command_changes(self):
        self.assertEqual(self.run_merge("install"), "added")
        self.assertEqual(self.run_merge("install", flavor="windows"), "updated")
        c = self.read()["sheltie"]["Stop"][0]["command"]
        self.assertTrue(c.startswith("powershell.exe -NoProfile -Command"), c)
        self.assertIn("hook agy", c)

    def test_uninstall_keeps_others_and_removes_empty_file(self):
        other = {"lint": {"Stop": [{"command": "./x.sh"}]}}
        self.write(other)
        self.run_merge("install")
        self.assertEqual(self.run_merge("uninstall"), "removed")
        self.assertEqual(self.read(), other)
        self.assertEqual(self.run_merge("uninstall"), "absent")
        os.remove(self.path)
        os.remove(self.path + ".sheltie-bak")
        self.run_merge("install")
        self.assertEqual(self.run_merge("uninstall"), "removed")
        self.assertFalse(os.path.exists(self.path))

    def test_foreign_sheltie_named_hook_and_broken_json_untouched(self):
        mine = {"sheltie": {"Stop": [{"command": "./mine.sh"}]}}
        self.write(mine)
        self.assertEqual(self.run_merge("install"), "error")
        self.assertEqual(self.run_merge("uninstall"), "absent")
        self.assertEqual(self.read(), mine)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{ // comment\n}")
        self.assertEqual(self.run_merge("install"), "broken")
        self.assertEqual(open(self.path, encoding="utf-8").read(), "{ // comment\n}")

    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.run_merge("install", dry=True), "added")
        self.assertFalse(os.path.exists(os.path.dirname(self.path)))


FAKE_ACP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "fake_agy_acp.py")


class AgyAcpTests(hb.HookBase):
    """폰에서 시작·이어 말하는 agy 세션은 agy acp로 돈다. 가짜 agy(fixtures/fake_agy_acp.py)를 실제 자식 프로세스로 띄운다."""

    def setUp(self):
        super().setUp()
        self.bin = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.bin, ignore_errors=True))
        self.work = os.path.join(self.home, "proj")
        os.makedirs(self.work, exist_ok=True)
        self.log = os.path.join(self.bin, "acp.log")
        env = mock.patch.dict(os.environ, {"FAKE_ACP_LOG": self.log, "FAKE_ACP_SID": CID})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.app.agy_acp.shutdown)
        self.exe = os.path.join(self.bin, "agy")
        with open(self.exe, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, FAKE_ACP))
        os.chmod(self.exe, 0o755)
        self.app.agent_catalog = hr.AgentCatalog(self.app.home, path_env=self.bin, extra_dirs=())
        d = os.path.join(self.home, ".gemini", "antigravity-cli", "conversations")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, CID + ".db"), "wb").close()

    def entries(self, method=None):
        try:
            with open(self.log, encoding="utf-8") as f:
                recs = [json.loads(line) for line in f if line.strip()]
        except FileNotFoundError:
            return []
        return [r for r in recs if method is None or r.get("method") == method]

    def outcomes(self):
        return [r["outcome"] for r in self.entries() if r.get("event") == "outcome"]

    def new_session(self, prompt):
        code, res = self.req("POST", "/api/agents", {"agent": "agy", "path": "proj", "prompt": prompt})
        self.assertEqual((code, res), (200, {"id": TID}))

    def done(self):
        wait_for(lambda: self.status(TID)["state"] == "done")
        wait_for(lambda: not self.app.agy_acp.busy(TID))

    def test_launch_new_session_runs_acp_and_ends_done(self):
        self.assertEqual(self.req("POST", "/api/agents", {"agent": "agy", "path": "proj", "prompt": "안녕"})[0], 200)
        start = self.entries("session/new")[0]
        self.assertEqual(start["params"]["cwd"], os.path.realpath(self.work))
        self.assertEqual(self.entries()[0]["argv"], ["acp", "--process-per-session"])
        init = self.entries("initialize")[0]["params"]
        self.assertEqual(init["clientCapabilities"], {"fs": {"readTextFile": False, "writeTextFile": False},
                                                      "terminal": False})
        wait_for(lambda: self.entries("session/prompt"))
        self.assertEqual(self.entries("session/prompt")[0]["params"],
                         {"sessionId": CID, "prompt": [{"type": "text", "text": "안녕"}]})
        self.done()
        t = [x for x in self.req("GET", "/api/terminals")[1]["terminals"] if x["id"] == TID][0]
        self.assertEqual((t["agent_kind"], t["caps"]), ("agy", ["send"]))
        # 끝남 알림 한 번
        wait_for(lambda: [p for p in self.pusher.payloads if p.get("state") == "done"])
        self.assertEqual(len([p for p in self.pusher.payloads if p.get("state") == "done"]), 1)

    def test_launch_validation_and_failure(self):
        self.app.agent_catalog = hr.AgentCatalog(self.app.home, path_env=tempfile.mkdtemp(), extra_dirs=())
        self.assertEqual(self.req("POST", "/api/agents", {"agent": "agy", "path": "proj", "prompt": "안녕"})[0], 400)
        self.app.agent_catalog = hr.AgentCatalog(self.app.home, path_env=self.bin, extra_dirs=())
        self.assertEqual(self.req("POST", "/api/agents", {"agent": "agy", "path": "proj"})[0], 400)
        # acp를 모르는 agy: 바로 끝나는 프로세스 → 폴백 없이 502
        with open(self.exe, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 2\n")
        self.app.agent_catalog._cache = None
        code, res = self.req("POST", "/api/agents", {"agent": "agy", "path": "proj", "prompt": "안녕"})
        self.assertEqual((code, res["error"]), (502, "agy_failed"))
        self.assertEqual(self.app.hooks.sessions, {})

    def test_permission_card_allow_then_deny(self):
        self.new_session("ask write_file")
        p = self.blocked(TID)
        self.assertEqual((p["kind"], p["title"], p["reject_index"], p["always_index"]),
                         ("approval", "Write file", 1, None))
        self.assertIn("hello.txt", p["body"])
        self.assertEqual(self.status(TID), {"state": "blocked", "kind": "permission", "msg": "approve write_file",
                                            "app": "agy"})
        self.assertEqual(self.pusher.payloads[-1]["aps"]["category"], "HR_PERMISSION")
        self.assertEqual(self.answer(TID, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "allow"}])
        self.done()
        # 두 번째 턴: 거절
        self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "ask run_command"})[0], 200)
        p = self.blocked(TID)
        self.assertEqual(p["title"], "Shell command")
        self.assertIn("touch made.txt", p["body"])
        self.assertEqual(self.prompt_answer(TID, {"prompt_id": p["id"], "option_index": 1})[0], 200)
        wait_for(lambda: len(self.outcomes()) == 2)
        self.assertEqual(self.outcomes()[1], {"outcome": "selected", "optionId": "deny"})
        self.done()

    def test_allow_always_maps_to_session_allow(self):
        self.new_session("ask write_file always")
        p = self.blocked(TID)
        self.assertEqual((p["always_index"], p["reject_index"]), (1, 2))
        self.assertIn("session", p["options"][1]["label"])
        self.assertEqual(self.answer(TID, {"action": "always", "prompt_id": p["id"]})[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "allow_all"}])
        self.done()

    def test_hook_does_not_make_second_card_for_acp_session(self):
        self.new_session("ask write_file")
        self.blocked(TID)
        # 같은 도구 호출의 훅 PreToolUse: ACP가 이미 물었으니 훅은 붙잡지 않고 통과(출력 없음)
        code, res = self.hook("agy", load("agy-pretooluse-run-command-1.5.8.json", conversationId=CID))
        self.assertEqual((code, res), (200, None))
        self.assertEqual(self.app.hooks.queued(TID), 1)
        p = self.blocked(TID)
        self.assertEqual(self.answer(TID, {"action": "approve", "prompt_id": p["id"]})[0], 200)
        self.done()

    def test_caps_has_cancel_only_while_turn_runs(self):
        def caps():
            return [t for t in self.req("GET", "/api/terminals")[1]["terminals"] if t["id"] == TID][0]["caps"]
        self.new_session("slow")
        wait_for(lambda: self.entries("session/prompt"))
        self.assertIn("cancel", caps())
        self.assertIn("send", caps())
        self.req("POST", "/api/terminals/%s/cancel" % TID)
        self.done()
        self.assertNotIn("cancel", caps())

    def test_cancel_running_turn_ends_done_without_notification(self):
        self.new_session("slow")
        wait_for(lambda: self.entries("session/prompt"))
        self.assertEqual(self.status(TID)["state"], "working")
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[0], 200)
        wait_for(lambda: self.entries("session/cancel"))
        self.assertEqual(self.entries("session/cancel")[0]["params"], {"sessionId": CID})
        self.done()  # 훅 Stop 없이도 working이 굳지 않는다
        self.assertEqual([p for p in self.pusher.payloads if p.get("state") == "done"], [])
        # 멈출 턴이 없다
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[1]["error"], "not_running")
        self.assertEqual(self.req("POST", "/api/terminals/hnone/cancel")[0], 404)

    def test_cancel_while_waiting_for_permission_clears_card(self):
        self.new_session("ask write_file")
        self.blocked(TID)
        self.assertEqual(self.req("POST", "/api/terminals/%s/cancel" % TID)[0], 200)
        wait_for(lambda: self.outcomes() == [{"outcome": "cancelled"}])
        self.done()
        self.assertIsNone(self.app.hooks.current_prompt(TID))

    def test_turn_end_while_waiting_clears_card(self):
        # 훅 Stop(PC에서 먼저 답함)이 와도 ACP 응답은 cancelled로 나가고 카드는 사라진다
        self.new_session("ask write_file")
        self.blocked(TID)
        self.hook("agy", load("agy-stop-1.5.8.json", conversationId=CID))
        wait_for(lambda: self.outcomes() == [{"outcome": "cancelled"}])
        self.assertIsNone(self.app.hooks.current_prompt(TID))

    def test_send_reuses_live_session_and_busy(self):
        self.new_session("안녕")
        self.done()
        self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "slow"})[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "또"})[1]["error"], "busy")
        self.req("POST", "/api/terminals/%s/cancel" % TID)
        self.done()
        pids = {r["pid"] for r in self.entries()}
        self.assertEqual(len(pids), 1)  # 같은 프로세스
        self.assertEqual(self.entries("session/load"), [])

    def test_send_without_process_loads_conversation(self):
        self.new_session("안녕")
        self.done()
        self.app.agy_acp.sessions[TID]["conn"].close()  # 서버 재시작·프로세스 종료
        wait_for(lambda: not self.app.agy_acp.manages(TID))
        self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "이어서"})[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        load_rec = self.entries("session/load")[0]
        self.assertEqual(load_rec["params"]["sessionId"], CID)
        self.assertEqual(load_rec["params"]["cwd"], os.path.realpath(self.work))
        self.assertEqual(self.entries("session/prompt")[1]["params"]["prompt"][0]["text"], "이어서")
        self.assertEqual(len({r["pid"] for r in self.entries()}), 2)
        self.done()

    def test_send_load_unsupported_falls_back_to_resume_then_fails_clean(self):
        self.new_session("안녕")
        self.done()
        self.app.agy_acp.sessions[TID]["conn"].close()
        wait_for(lambda: not self.app.agy_acp.manages(TID))
        with mock.patch.dict(os.environ, {"FAKE_ACP_NO_LOAD": "1"}):
            self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "이어서"})[0], 200)
            wait_for(lambda: self.entries("session/resume"))
            wait_for(lambda: not self.app.agy_acp.busy(TID) and self.status(TID)["state"] == "done")
        self.assertEqual(len(self.entries("session/prompt")), 1)  # 열기 실패: prompt 없이 done으로 복구

    def test_idle_reap_closes_process_and_next_send_reopens(self):
        t = [1000.0]
        acp = self.app.agy_acp
        acp.clock = lambda: t[0]
        self.new_session("안녕")
        self.done()
        conn = acp.sessions[TID]["conn"]
        self.assertEqual(acp.reap(), 0)
        t[0] += acp.idle_sec - 1
        self.assertEqual(acp.reap(), 0)
        t[0] += 2
        self.assertEqual(acp.reap(), 1)
        wait_for(lambda: conn.proc.poll() is not None)
        self.assertFalse(acp.manages(TID))
        self.assertEqual(self.req("POST", "/api/terminals/%s/send" % TID, {"text": "다시"})[0], 200)
        wait_for(lambda: len(self.entries("session/prompt")) == 2)
        self.assertEqual(len(self.entries("session/load")), 1)

    def test_busy_session_is_not_reaped_and_shutdown_kills_children(self):
        t = [1000.0]
        acp = self.app.agy_acp
        acp.clock = lambda: t[0]
        self.new_session("slow")
        wait_for(lambda: self.entries("session/prompt"))
        conn = acp.sessions[TID]["conn"]
        t[0] += acp.idle_sec * 3
        self.assertEqual(acp.reap(), 0)
        acp.shutdown()
        wait_for(lambda: conn.proc.poll() is not None)

    def test_permission_timeout_denies(self):
        self.app.agy_acp.perm_sec = 0.3
        self.new_session("ask write_file")
        wait_for(lambda: self.outcomes() == [{"outcome": "selected", "optionId": "deny"}])
        self.done()

    def test_acp_outcome_mapping(self):
        opts = [{"optionId": "a", "kind": "allow_once"}, {"optionId": "b", "kind": "allow_always"},
                {"optionId": "c", "kind": "reject_once"}]
        self.assertEqual(hr.acp_outcome(opts, {"decision": "allow"}), {"outcome": "selected", "optionId": "a"})
        self.assertEqual(hr.acp_outcome(opts, {"decision": "allow", "always": True}),
                         {"outcome": "selected", "optionId": "b"})
        self.assertEqual(hr.acp_outcome(opts[:2], {"decision": "allow", "always": True}),
                         {"outcome": "selected", "optionId": "b"})
        self.assertEqual(hr.acp_outcome(opts, {"decision": "deny"}), {"outcome": "selected", "optionId": "c"})
        self.assertEqual(hr.acp_outcome(opts[:2], {"decision": "deny"}), {"outcome": "cancelled"})
        self.assertEqual(hr.acp_outcome(opts, None), {"outcome": "cancelled"})


if __name__ == "__main__":
    unittest.main()
