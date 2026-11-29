"""맥 앱 Code 세션의 다음 단계 카드(mcp__ccd_turn__wrap_up의 ask): 턴이 끝난 뒤 확인 요청(blocked)으로 보이고,
PC·폰에서 답하거나 새 활동·세션 다시 시작이면 내려간다. 알림은 한 번(재알림·끝남 알림 없음).
카드 선택지는 actions 라벨이고, 고르면 그 라벨이 폰 글로 전달된다."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_hook_backend as hb  # noqa: E402
import test_hook_wake as hw  # noqa: E402

hr = hb.hr
load = hb.load
SID = hw.SID
TID = hw.TID
ASK = "링크 쇼츠를 A 방식으로 바꿔 볼까?"


def cats(payloads):
    return [p["aps"]["category"] for p in payloads]


def wrap_up(ask=ASK, actions=("A로 전체 시험", "지금은 됐어"), **over):
    inp = {"recap": "털은 좋아졌어."}
    if ask is not None:
        inp["ask"] = ask
    if actions is not None:
        inp["actions"] = [{"label": a} for a in actions]
    body = {"session_id": SID, "transcript_path": "/x.jsonl", "cwd": "/Users/me/proj", "hook_event_name": "PostToolUse",
            "tool_name": hr.HOOK_WRAP_UP_TOOL, "tool_input": inp, "tool_response": [{"type": "text", "text": "ok"}]}
    body.update(over)
    return body


class AskCardTests(hw.WakeBase):
    def ups(self, prompt, pid):
        return self.hook("claude", load("claude-user-prompt-submit-2.1.329.json", prompt=prompt, prompt_id=pid))

    def stop(self, pid, **over):
        return self.hook("claude", self.stop_body(prompt_id=pid, **over))

    def tool(self, name="Bash", **over):
        body = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": name, "tool_input": {"command": "ls"}}
        body.update(over)
        return self.hook("claude", body)

    def status(self, tid=TID):
        return {t["id"]: t for t in self.req("GET", "/api/terminals")[1]["terminals"]}[tid]["status"]

    def prompt(self):
        return self.req("GET", "/api/terminals/%s/prompt" % TID)[1]["prompt"]

    def turn_with_ask(self, pid="p1", **wkw):
        self.ups("고쳐줘", pid)
        self.hook("claude", wrap_up(**wkw))
        self.assertEqual(self.status()["state"], "working")  # 턴 중에는 그대로
        self.stop(pid)

    def test_ask_blocked_after_stop_and_one_push(self):
        self.turn_with_ask()
        st = self.status()
        self.assertEqual((st["state"], st["kind"], st["msg"]), ("blocked", "question", ASK))
        self.assertEqual(cats(self.pusher.payloads), ["HR_BLOCKED"])  # 끝남 알림 대신 확인 요청 한 번
        self.assertNotIn(TID, self.app.reminders.items)  # 5분·30분 재알림 없음
        # 같은 카드의 관측 반복·폴링은 다시 알리지 않는다
        self.app.poll()
        self.assertEqual(cats(self.pusher.payloads), ["HR_BLOCKED"])

    def test_actions_only_is_done(self):
        self.ups("고쳐줘", "p1")
        self.hook("claude", wrap_up(ask="  "))
        self.stop("p1")
        self.assertEqual(self.status()["state"], "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_DONE"])

    def test_pc_answer_clears(self):
        self.turn_with_ask()
        self.ups("A로 전체 시험", "p2")
        self.assertEqual(self.status()["state"], "working")
        self.stop("p2")
        self.assertEqual(self.status()["state"], "done")
        # 카드 알림이 이 말의 몫을 썼다: 다음 사용자 말 뒤 끝남은 다시 알린다
        self.assertEqual(cats(self.pusher.payloads), ["HR_BLOCKED", "HR_DONE"])

    def test_wake_turn_activity_clears_and_no_extra_done(self):
        # 백그라운드 알림으로 깨어난 턴(UserPromptSubmit 없음): 도구 활동이 카드를 내리고, 그 턴의 끝남은 알리지 않는다
        self.turn_with_ask()
        self.tool("Read")
        self.assertEqual(self.status()["state"], "working")
        self.stop("p2")
        self.assertEqual(self.status()["state"], "done")
        self.assertEqual(cats(self.pusher.payloads), ["HR_BLOCKED"])

    def test_subagent_tool_does_not_clear(self):
        self.turn_with_ask()
        self.tool("Read", agent_id="a1", agent_type="general-purpose")
        self.assertEqual(self.status()["state"], "blocked")

    def test_new_turn_without_ask_clears(self):
        self.turn_with_ask()
        self.stop("p2")  # 자동 턴(도구 없이)의 Stop: 이 턴에는 카드가 없다
        self.assertEqual(self.status()["state"], "done")

    def test_ask_beats_background(self):
        self.ups("고쳐줘", "p1")
        self.hook("claude", wrap_up())
        self.stop("p1", background_tasks=[{"id": "b1", "type": "shell", "status": "running"}])
        self.assertEqual(self.status()["state"], "blocked")

    def test_session_end_and_restart(self):
        self.turn_with_ask()
        self.hook("claude", load("claude-session-start-2.1.329.json", source="compact"))
        self.assertEqual(self.status()["state"], "blocked")
        self.hook("claude", load("claude-session-start-2.1.329.json", source="resume"))
        self.assertEqual(self.status()["state"], "done")
        self.turn_with_ask("p3")
        self.hook("claude", {"session_id": SID, "hook_event_name": "SessionEnd", "reason": "other"})
        self.assertFalse(self.app.hooks.has(TID))

    def test_held_permission_beats_card(self):
        self.turn_with_ask()
        box = {}

        def run():
            try:
                box["r"] = self.hook("claude", load("claude-permission-bash-2.1.329.json", session_id=SID))
            except Exception as e:  # noqa: BLE001
                box["err"] = e
        th = threading.Thread(target=run, daemon=True)
        th.start()
        self.blocked(TID)
        self.assertEqual(self.status()["kind"], "permission")
        self.app.hooks.release(TID)
        th.join(5)

    def test_no_card_without_wake(self):
        self.turn_with_ask()
        self.assertIsNone(self.prompt())  # 글을 보낼 수 없는 세션: 카드 없이(앱이 PC에서 답하라고 보인다)

    def test_card_pick_sends_label(self):
        self.ups("고쳐줘", "p1")
        self.hook("claude", wrap_up())
        box = self.wait_bg(self.stop_body(prompt_id="p1"))
        self.attached()
        self.stop("p1")
        p = self.prompt()
        self.assertEqual([o["label"] for o in p["options"]], ["A로 전체 시험", "지금은 됐어", hr.HOOK_FREE_TEXT])
        self.assertEqual((p["kind"], p["question"], p["free_text_index"], p["multi_select"]),
                         ("question", ASK, 2, False))
        code, _ = self.req("POST", "/api/terminals/%s/prompt/answer" % TID, {"prompt_id": p["id"][:-1] + ("0" if p["id"][-1] != "0" else "1"), "option_index": 0})
        self.assertEqual(code, 409)
        self.assertEqual(self.req("POST", "/api/terminals/%s/prompt/answer" % TID,
                                  {"prompt_id": p["id"], "option_index": 2})[0], 400)
        self.assertEqual(self.req("POST", "/api/terminals/%s/prompt/answer" % TID,
                                  {"prompt_id": p["id"], "option_index": 0}), (200, {"ok": True}))
        self.assertEqual(self.done(box), (200, {"text": "A로 전체 시험"}))
        self.assertEqual(self.status()["state"], "working")
        self.assertIsNone(self.prompt())

    def test_card_free_text_sends(self):
        self.ups("고쳐줘", "p1")
        self.hook("claude", wrap_up())
        box = self.wait_bg(self.stop_body(prompt_id="p1"))
        self.attached()
        self.stop("p1")
        p = self.prompt()
        self.assertEqual(self.req("POST", "/api/terminals/%s/prompt/answer" % TID,
                                  {"prompt_id": p["id"], "text": "B로 해"}), (200, {"ok": True}))
        self.assertEqual(self.done(box), (200, {"text": "B로 해"}))

    def test_phone_send_clears(self):
        self.ups("고쳐줘", "p1")
        self.hook("claude", wrap_up())
        box = self.wait_bg(self.stop_body(prompt_id="p1"))
        self.attached()
        self.stop("p1")
        self.assertEqual(self.send("다른 거 해"), (200, {"ok": True, "queued": False}))
        self.assertEqual(self.done(box), (200, {"text": "다른 거 해"}))
        self.assertEqual(self.status()["state"], "working")

    def test_update_not_deferred_by_card(self):
        self.turn_with_ask()
        self.assertFalse(self.app.update_busy())


class AskParseTests(unittest.TestCase):
    def test_card(self):
        self.assertIsNone(hr.hook_ask_card({"recap": "x"}))
        self.assertIsNone(hr.hook_ask_card({"ask": "", "actions": [{"label": "a"}]}))
        self.assertIsNone(hr.hook_ask_card(None))
        c = hr.hook_ask_card({"ask": " 할까? ", "actions": [{"label": "응"}, {"label": "응"}, {"x": 1}, "s",
                                                          {"label": "a\nb"}] + [{"label": str(i)} for i in range(20)]})
        self.assertEqual(c["ask"], "할까?")
        self.assertEqual(c["labels"], ["응", "0", "1", "2", "3", "4", "5", "6"])
        self.assertEqual(c["prompt"]["free_text_index"], 8)
        self.assertRegex(c["prompt"]["id"], hr.PROMPT_ID_RE.pattern)
        self.assertEqual(hr.hook_ask_card({"ask": "할까?"})["prompt"]["options"][0]["label"], hr.HOOK_FREE_TEXT)


if __name__ == "__main__":
    unittest.main()
