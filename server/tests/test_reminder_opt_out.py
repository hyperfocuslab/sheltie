"""기기별 다시 알림 끄기: 등록 body의 reminders, 발송 때 재알림만 건너뛰기."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sheltie as hr  # noqa: E402
import test_fcm as fcm  # noqa: E402

TOK_ON = "aa" * 32
TOK_OFF = "bb" * 32
TOK_OLD = "cc" * 32


class RecordingPusher(hr.ApnsPusher):
    def __init__(self, cfg, devices):
        super().__init__(cfg, devices)
        self.sent = []

    def available(self):
        return True

    def _deliver(self, d, payload, ttl=None):
        self.sent.append((d["token"], "reminder" in payload))
        return 200, ""


class ReminderOptOutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = fcm.make_app(self.tmp)

    def test_register_stores_only_off(self):
        self.app.api_add_device({"token": TOK_ON, "env": "sandbox", "reminders": True})
        self.app.api_add_device({"token": TOK_OFF, "env": "sandbox", "reminders": False})
        self.app.api_add_device({"token": TOK_OLD, "env": "sandbox"})  # 옛 앱: 값 없음
        devs = {d["token"]: d for d in self.app.devices.list()}
        self.assertNotIn("reminders", devs[TOK_ON])
        self.assertIs(devs[TOK_OFF]["reminders"], False)
        self.assertTrue(hr.wants_reminders(devs[TOK_OLD]))
        self.assertFalse(hr.wants_reminders(devs[TOK_OFF]))

    def test_reregister_turns_back_on(self):
        self.app.api_add_device({"token": TOK_OFF, "env": "sandbox", "reminders": False})
        self.app.api_add_device({"token": TOK_OFF, "env": "sandbox", "reminders": True})
        self.assertTrue(hr.wants_reminders(self.app.devices.list()[0]))

    def test_bad_value_rejected(self):
        for bad in ("false", 0, None, [], {}):
            with self.assertRaises(hr.ApiError):
                self.app.api_add_device({"token": TOK_ON, "env": "sandbox", "reminders": bad})

    def test_push_skips_reminder_only_for_off_device(self):
        for tok, rem in ((TOK_ON, True), (TOK_OFF, False)):
            self.app.devices.add(tok, "sandbox", reminders=rem)
        self.app.devices.add(TOK_OLD, "sandbox")
        p = RecordingPusher(self.app.cfg, self.app.devices)
        self.assertEqual(p.push({"aps": {}, "state": "blocked"}), 3)  # 처음 알림은 모두에게
        self.assertEqual(p.push({"aps": {}, "state": "blocked", "reminder": 1}), 2)
        reminded = sorted(t for t, r in p.sent if r)
        self.assertEqual(reminded, sorted([TOK_ON, TOK_OLD]))

    def test_push_status_reports_device_setting(self):
        self.app.api_add_device({"token": TOK_OFF, "env": "sandbox", "reminders": False})
        st = self.app.api_push_status(hr.device_id(TOK_OFF))
        self.assertIs(st["device"]["reminders"], False)
        st = self.app.api_push_status(hr.device_id(TOK_ON))
        self.assertIsNone(st["device"]["reminders"])
        json.dumps(st)


if __name__ == "__main__":
    unittest.main()
