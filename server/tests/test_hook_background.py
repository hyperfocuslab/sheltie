"""턴은 끝났지만(Stop) 백그라운드 작업이 남은 Claude 세션: Stop 본문의 background_tasks(2.1.331 실측)로
진행 중(working)을 유지하고, 대화 기록에 그 작업의 <task-notification>이 오거나 다음 Stop이 빈 목록을 주면 done.
Claude 프로세스가 죽었거나, 세션을 다시 시작했거나, 상한 시간이 지나면 working을 거둔다. 막힘은 덮지 않는다.
끝남 알림은 작업이 다 끝난 뒤 한 번만 간다."""
import io
import json
import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_hook_backend as hb  # noqa: E402
import test_hook_wake as hw  # noqa: E402

hr = hb.hr
load = hb.load
SID = hw.SID
TID = hw.TID


def cats(payloads):
    return [p["aps"]["category"] for p in payloads]


def shell(tid, status="running"):
    return {"id": tid, "type": "shell", "status": status, "description": "worker", "command": "claude-credit x"}


def note_text(task_id, status="completed"):
    return ("<task-notification>\n<task-id>%s</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n"
            "<status>%s</status>\n<summary>Background command done</summary>\n</task-notification>" % (task_id, status))


def note_line(task_id, status="completed"):
    text = note_text(task_id, status)
    return json.dumps({"type": "queue-operation", "operation": "enqueue", "content": text}) + "\n"


class BgTasksParseTests(unittest.TestCase):
    def test_ids(self):
        self.assertIsNone(hr.hook_bg_tasks({}))  # 옛 버전: 필드 없음
        self.assertEqual(hr.hook_bg_tasks({"background_tasks": []}), set())
        body = {"background_tasks": [shell("b1"), {"id": "a2", "type": "subagent", "status": "running"},
                                     {"id": "w3", "type": "workflow", "status": "pending"},
                                     {"id": "m4", "type": "monitor", "status": "running"},  # 감시는 일이 아니다
                                     {"id": "b5", "type": "shell", "status": "completed"},
                                     "x", {"type": "shell"}, {"id": "", "type": "shell"}]}
        self.assertEqual(hr.hook_bg_tasks(body), {"b1", "a2", "w3"})


class HookBackgroundTests(hw.WakeBase):
    def setUp(self):
        super().setUp()
        self.now = 1000000.0
        self.app.hooks.wall = lambda: self.now
        self.alive = {}
        self.app.hooks.proc_alive = lambda pid: self.alive.get(pid)
        proj = os.path.join(self.home, ".claude", "projects", "-p")
        os.makedirs(proj)
        self.tp = os.path.join(proj, SID + ".jsonl")
        with open(self.tp, "w") as f:
            f.write(json.dumps({"type": "user", "message": {"role": "user", "content": "고쳐줘"}}) + "\n")

    def append(self, line):
        with open(self.tp, "a") as f:
            f.write(line)

    def stop(self, pid, tasks=None, ppid=None):
        over = {"prompt_id": pid, "transcript_path": self.tp, "background_tasks": tasks or []}
        if ppid is not None:
            over[hr.HOOK_PPID_KEY] = ppid
        return self.hook("claude", self.stop_body(**over))

    def ups(self, prompt, pid):
        return self.hook("claude", load("claude-user-prompt-submit-2.1.329.json", prompt=prompt, prompt_id=pid,
                                        transcript_path=self.tp))

    def state(self):
        return {t["id"]: t for t in self.req("GET", "/api/terminals")[1]["terminals"]}[TID]["status"]["state"]

    def tick(self, sec=0):
        self.now += sec
        self.app.poll()

    def test_background_keeps_working_then_done_once(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("bfwbiynnr")])
        self.assertEqual(self.state(), "working")
        self.tick(60)
        self.assertEqual(self.state(), "working")
        self.assertEqual(cats(self.pusher.payloads), [])  # 작업이 남았다: 아직 끝남 알림 없음
        self.append(note_line("bfwbiynnr"))
        self.tick(1)
        self.assertEqual(self.state(), "working")  # 깨어난 턴이 시작할 틈(유예)
        self.tick(hr.HOOK_BG_GRACE_SEC)
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])
        # 그 뒤 알림으로 깨어난 턴의 Stop: 상태만
        self.ups(note_text("bfwbiynnr"), "p2")
        self.stop("p2")
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_wake_turn_without_prompt_stays_working(self):
        # 2.1.331 실측: 완료 알림으로 깨어난 턴은 UserPromptSubmit 없이 돈다. 기록이 늘어나는 동안은 working
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        self.append(note_line("b1"))
        for _ in range(4):
            self.tick(hr.HOOK_BG_GRACE_SEC - 5)
            self.append(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": []}}) + "\n")
        self.tick(1)
        self.assertEqual(self.state(), "working")
        self.assertEqual(cats(self.pusher.payloads), [])
        self.stop("p2")  # 깨어난 턴의 Stop: 빈 목록
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])
        self.tick(hr.HOOK_BG_GRACE_SEC + 1)
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_wake_turn_stop_ends_background(self):
        # 보통 경로: 작업이 끝나면 Claude가 깨어나 턴을 돌고, 그 Stop이 빈 background_tasks를 준다
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1"), {"id": "a1", "type": "subagent", "status": "running"}])
        self.assertEqual(self.state(), "working")
        self.append(note_line("b1"))
        self.tick(hr.HOOK_BG_GRACE_SEC + 1)
        self.assertEqual(self.state(), "working")  # 하나(a1)가 남았다
        self.ups(note_text("b1"), "p2")
        self.stop("p2", [{"id": "a1", "type": "subagent", "status": "running"}])
        self.assertEqual(self.state(), "working")
        self.assertEqual(cats(self.pusher.payloads), [])
        self.ups(note_text("a1"), "p3")
        self.stop("p3", [])
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_no_background_done_as_before(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [{"id": "m1", "type": "monitor", "status": "running"}])
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_process_gone_ends(self):
        self.alive[4242] = True
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")], ppid=4242)
        self.tick(30)
        self.assertEqual(self.state(), "working")
        self.alive[4242] = False  # 완료 기록 없이 Claude가 죽었다
        self.tick(15)  # 작업을 거두고 끝남을 알린 뒤, 죽은 프로세스의 세션도 목록에서 뺀다
        self.assertIn("HR_DONE", cats(self.pusher.payloads))
        self.assertFalse(self.app.hooks.has(TID))

    def test_ppid_not_claude_ignored(self):
        # 훅을 부른 프로세스가 Claude가 아니면(셸 등) pid로 판정하지 않는다
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")], ppid=5151)  # proc_alive → None(Claude 아님)
        self.tick(30)
        self.assertEqual(self.state(), "working")

    def test_session_restart_ends(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        self.hook("claude", load("claude-session-start-2.1.329.json", source="compact", transcript_path=self.tp))
        self.assertEqual(self.state(), "working")  # 압축은 작업을 죽이지 않는다
        self.hook("claude", load("claude-session-start-2.1.329.json", source="resume", transcript_path=self.tp))
        self.assertEqual(self.state(), "done")

    def test_max_age_ends(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        self.tick(hr.HOOK_BG_MAX_SEC - 60)
        self.assertEqual(self.state(), "working")
        self.tick(120)
        self.assertEqual(self.state(), "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_blocked_not_hidden(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        box = {}

        def run():
            try:
                box["r"] = self.hook("claude", load("claude-permission-bash-2.1.329.json", session_id=SID))
            except Exception as e:  # noqa: BLE001
                box["err"] = e
        th = threading.Thread(target=run, daemon=True)
        th.start()
        self.blocked(TID)
        self.assertEqual(self.state(), "blocked")
        self.assertIn("HR_PERMISSION", cats(self.pusher.payloads))
        self.app.hooks.release(TID)
        th.join(5)

    def test_phone_text_delivered_while_background(self):
        # 턴은 끝났다: 백그라운드 작업 중에도 폰 글은 바로 전달된다(Claude가 입력을 받는다)
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        box = self.wait_bg(self.stop_body(prompt_id="p1", transcript_path=self.tp))
        self.attached()
        self.assertEqual(self.send("이어서 해"), (200, {"ok": True, "queued": False}))
        self.assertEqual(self.done(box), (200, {"text": "이어서 해"}))

    def test_notification_text_in_tool_output_ignored(self):
        self.ups("고쳐줘", "p1")
        self.stop("p1", [shell("b1")])
        quoted = json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "x", "content": note_line("b1")}]}}) + "\n"
        self.append(quoted)
        self.tick(hr.HOOK_BG_GRACE_SEC + 1)
        self.assertEqual(self.state(), "working")


class HookPpidCommandTests(hb.HookBase):
    def setUp(self):
        super().setUp()
        self.cfg = os.path.join(self.tmp, "config.json")
        self.write_cfg(self.port)

    write_cfg = hb.HookCommandTests.write_cfg
    run_cmd = hb.HookCommandTests.run_cmd

    def test_stop_carries_ppid(self):
        seen = []
        orig = self.app.hook_event

        def spy(agent, body, alive=lambda: True):
            seen.append(dict(body))
            return orig(agent, body, alive)
        with mock.patch.object(self.app, "hook_event", spy):
            self.run_cmd("claude", load("claude-stop-2.1.329.json"))
            self.run_cmd("claude", load("claude-session-start-2.1.329.json"))
        self.assertEqual(seen[0].get(hr.HOOK_PPID_KEY), os.getppid())
        self.assertEqual(seen[1].get(hr.HOOK_PPID_KEY), os.getppid())  # 모든 이벤트에 들어간다
        perm = hr.hook_add_ppid(json.dumps(load("claude-permission-bash-2.1.329.json")).encode(), 99)
        self.assertEqual(json.loads(perm)[hr.HOOK_PPID_KEY], 99)

    def test_add_ppid_keeps_bad_body(self):
        self.assertEqual(hr.hook_add_ppid(b"not json \"Stop\"", 7), b"not json \"Stop\"")
        self.assertEqual(json.loads(hr.hook_add_ppid(b'{"hook_event_name": "Stop", "a": "\xed\x95\x9c"}', 7)),
                         {"hook_event_name": "Stop", "a": "한", hr.HOOK_PPID_KEY: 7})


class DeadBlockedTests(hw.WakeBase):
    def setUp(self):
        super().setUp()
        self.now = 1000000.0
        self.app.hooks.wall = lambda: self.now
        self.alive = {}
        self.app.hooks.proc_alive = lambda pid: self.alive.get(pid)
        self.clk = [100.0]
        self.app.hook_clock = lambda: self.clk[0]
        self.body = load("claude-permission-bash-2.1.329.json")
        self.body[hr.HOOK_PPID_KEY] = 4242
        self.tid = self.tid_of(self.body)

    def expire(self):
        box = self.hook_bg("claude", self.body)
        self.blocked(self.tid)
        self.clk[0] += hr.HOOK_HOLD_SEC + 1
        self.assertEqual(self.result(box), (200, {}))
        self.assertEqual(self.status(self.tid)["state"], "blocked")

    def tick(self, sec=0):
        self.now += sec
        self.app.poll()

    def test_permission_stores_pid(self):
        box = self.hook_bg("claude", self.body)
        self.blocked(self.tid)
        self.assertEqual(self.app.hooks.sessions[self.tid]["pid"], 4242)
        self.clk[0] += hr.HOOK_HOLD_SEC + 1
        self.result(box)

    def test_dead_expired_blocked_is_removed(self):
        self.expire()
        self.alive[4242] = False
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertFalse(self.app.hooks.has(self.tid))

    def test_unknown_liveness_keeps_session(self):
        self.expire()
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)  # alive.get -> None
        self.assertEqual(self.status(self.tid)["state"], "blocked")
        self.alive[4242] = True
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertEqual(self.status(self.tid)["state"], "blocked")

    def test_dead_working_session_is_removed(self):
        self.hook("claude", load("claude-session-start-2.1.329.json", **{hr.HOOK_PPID_KEY: 4343}))
        tid = hr.hook_session_tid(load("claude-session-start-2.1.329.json")["session_id"])
        self.hook("claude", load("claude-user-prompt-submit-2.1.329.json", prompt="x", prompt_id="p1",
                                 **{hr.HOOK_PPID_KEY: 4343}))
        self.assertEqual(self.status(tid)["state"], "working")
        self.alive[4343] = True
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertEqual(self.status(tid)["state"], "working")
        self.alive[4343] = False
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertFalse(self.app.hooks.has(tid))

    def test_synth_session_untouched(self):
        self.hook("claude", load("claude-session-start-2.1.329.json", **{hr.HOOK_PPID_KEY: 4343}))
        tid = hr.hook_session_tid(load("claude-session-start-2.1.329.json")["session_id"])
        self.app.hooks.sessions[tid]["synth"] = True
        self.alive[4343] = False
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertIn(tid, self.app.hooks.sessions)

    def test_waiting_hold_untouched(self):
        box = self.hook_bg("claude", self.body)
        self.blocked(self.tid)
        self.alive[4242] = False
        self.tick(hr.HOOK_PID_CHECK_SEC + 1)
        self.assertTrue(self.app.hooks.has(self.tid))
        self.assertEqual(self.status(self.tid)["state"], "blocked")
        self.clk[0] += hr.HOOK_HOLD_SEC + 1
        self.result(box)


class ClaudePidTests(unittest.TestCase):
    def test_dead_and_not_claude(self):
        self.assertIsNone(hr.claude_pid_alive(os.getpid()))  # 파이썬(Claude 아님)
        self.assertIsNone(hr.claude_pid_alive(None))
        if not hr.IS_WINDOWS:
            import subprocess
            p = subprocess.Popen(["true"])
            p.wait()
            self.assertFalse(hr.claude_pid_alive(p.pid))
        with mock.patch.object(hr.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="/x/claude.app/Contents/MacOS/claude\n")):
            self.assertTrue(hr.claude_pid_alive(123))


if __name__ == "__main__":
    unittest.main()
