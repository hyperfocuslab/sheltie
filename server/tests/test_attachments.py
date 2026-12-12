"""대화 속 첨부: parse_transcript의 file 파트와 GET /api/terminals/<id>/attachment(기록에 나온 것만)."""
import base64
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_sheltie import TOKEN, hr, make_app, st  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"


def send_file(tid, files, caption=None):
    inp = {"files": files, "display": "render"}
    if caption:
        inp["caption"] = caption
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "text", "text": "시트"}, {"type": "tool_use", "id": tid, "name": "SendUserFile", "input": inp}]}}


def result(tid, failed):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "is_error": failed, "content": "denied" if failed else "ok"}]}}


def user_image(data, text="이거 봐"):
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(data).decode()}},
        {"type": "text", "text": text}]}}


class ParseTests(unittest.TestCase):
    def parse(self, recs):
        turns, _ = hr.parse_transcript([json.dumps(r) for r in recs], 0)
        return turns

    def test_send_user_file_parts_after_tool(self):
        turns = self.parse([send_file("t1", ["/h/a/cmp.jpg", "/h/b/clip.mp4", "/h/c/r.pdf"], "A / B")])
        parts = turns[0]["parts"]
        self.assertEqual([p["kind"] for p in parts], ["text", "tool", "file", "file", "file"])
        self.assertEqual(parts[2], {"kind": "file", "ref": "/h/a/cmp.jpg", "name": "cmp.jpg", "media": "image",
                                    "caption": "A / B"})
        self.assertEqual((parts[3]["media"], parts[4]["media"]), ("video", "file"))
        self.assertNotIn("caption", parts[3])

    def test_rejected_send_removes_only_its_own_file_parts(self):
        for name in hr.ATTACH_SEND_TOOLS:
            with self.subTest(name=name):
                denied = send_file("a", ["/h/private.txt", "/h/shared.txt"])
                denied["message"]["content"][1]["name"] = name
                turns = self.parse([denied, send_file("b", ["/h/shared.txt"]), result("b", False), result("a", True)])
                parts = turns[0]["parts"]
                self.assertEqual([p["state"] for p in parts if p["kind"] == "tool"], ["error", "ok"])
                self.assertEqual([p["ref"] for p in parts if p["kind"] == "file"], ["/h/shared.txt"])
                self.assertEqual(hr.transcript_refs(turns), {"/h/shared.txt"})

    def test_user_inline_image_and_upload_path(self):
        turns = self.parse([user_image(PNG), {"type": "user", "message": {"role": "user", "content":
                            "봐 /Users/x/.sheltie/uploads/2026-11-29/photo-1.jpg 이거"}}])
        p = turns[0]["parts"]
        self.assertEqual(p[0]["kind"], "file")
        self.assertTrue(p[0]["ref"].startswith("img:"))
        self.assertEqual((p[0]["media"], p[0]["name"]), ("image", "image.png"))
        self.assertEqual(p[1], {"kind": "text", "text": "이거 봐"})
        self.assertEqual(turns[1]["parts"][1]["ref"], "/Users/x/.sheltie/uploads/2026-11-29/photo-1.jpg")


class AttachmentHttpTests(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.outside = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside, True)
        os.makedirs(os.path.join(self.home, "proj/out"))
        os.makedirs(os.path.join(self.home, ".ssh"))
        self.write("proj/out/cmp.jpg", b"JPEGDATA")
        self.write("proj/out/other.jpg", b"OTHER")
        self.write(".ssh/id_ed25519", b"KEY")
        with open(os.path.join(self.outside, "secret.jpg"), "wb") as f:
            f.write(b"SECRET")
        os.symlink(os.path.join(self.outside, "secret.jpg"), os.path.join(self.home, "proj/out/link.jpg"))
        os.symlink(self.outside, os.path.join(self.home, "proj/dirlink"))
        os.mkfifo(os.path.join(self.home, "proj/out/fifo.jpg"))
        p = lambda r: os.path.join(self.home, r)  # noqa: E731
        self.sent = [p("proj/out/cmp.jpg"), p("proj/out/link.jpg"), p("proj/dirlink/secret.jpg"),
                     p("proj/out/../out/cmp.jpg"), os.path.join(self.outside, "secret.jpg"),
                     p("proj/out/fifo.jpg"), p("proj/out/missing.jpg"), "relative/cmp.jpg"]
        self.jsonl = os.path.join(self.home, "s.jsonl")
        with open(self.jsonl, "w") as f:
            f.write(json.dumps(send_file("t1", self.sent)) + "\n")
            f.write(json.dumps(user_image(PNG)) + "\n")
        self.app, self.hc, _ = make_app(home=self.home)
        self.hc.add("t1", st("working"))
        self.hc.infos["t1"]["cwd"] = p("proj")
        patcher = mock.patch.object(hr, "find_agent_transcript", lambda info, home, runner=None: ("sid", self.jsonl))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.srv = hr.make_server(self.app, "127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def write(self, rel, data):
        with open(os.path.join(self.home, rel), "wb") as f:
            f.write(data)

    def get(self, ref, token=TOKEN):
        r = urllib.request.Request("http://127.0.0.1:%d/api/terminals/t1/attachment?ref=%s"
                                   % (self.port, urllib.parse.quote(ref, safe="")))
        if token:
            r.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read(), None

    def test_sent_file_served(self):
        self.assertEqual(self.get(self.sent[0]), (200, b"JPEGDATA", "image/jpeg"))

    def test_denied_file_is_not_opened(self):
        with open(self.jsonl, "a") as f:
            f.write(json.dumps(result("t1", True)) + "\n")
        with mock.patch.object(hr, "open_attachment_path", wraps=hr.open_attachment_path) as opened:
            self.assertEqual(self.get(self.sent[0])[0], 404)
            opened.assert_not_called()

    def test_attachment_blocks_hidden_home_dirs_like_file_browser(self):
        for windows, top in [(False, "lIbRaRy"), (True, "aPPdAtA")]:
            with self.subTest(top=top), mock.patch.object(hr, "IS_WINDOWS", windows), \
                    mock.patch.object(sys, "platform", "win32" if windows else "darwin"), \
                    mock.patch.object(hr, "is_reparse_point", return_value=False):
                os.mkdir(os.path.join(self.home, top))
                self.write(top + "/fixture.txt", b"PRIVATE")
                path = os.path.join(self.home, top, "fixture.txt")
                with mock.patch.object(hr, "_open_regular") as opened:
                    with self.assertRaises(hr.ApiError) as err:
                        hr.open_attachment_path(path, self.home)
                    self.assertEqual(err.exception.body["error"], "bad_path")
                    opened.assert_not_called()

    def test_needs_token(self):
        self.assertEqual(self.get(self.sent[0], token="wrong")[0], 401)
        self.assertEqual(self.get(self.sent[0], token=None)[0], 401)

    def test_path_not_in_transcript_refused(self):
        for ref in (os.path.join(self.home, "proj/out/other.jpg"), os.path.join(self.home, ".ssh/id_ed25519"),
                    os.path.join(self.home, "s.jsonl"), "img:0000"):
            self.assertEqual(self.get(ref)[0], 404, ref)

    def test_symlink_dotdot_outside_special_refused(self):
        for ref in self.sent[1:]:
            code, body, _ = self.get(ref)
            self.assertEqual(code, 400, ref)
            self.assertNotIn(b"SECRET", body)

    def test_inline_user_image(self):
        turns, _ = hr.read_transcript(self.jsonl, 0)
        ref = [p for t in turns for p in t["parts"] if p["kind"] == "file" and p["ref"].startswith("img:")][0]["ref"]
        self.assertEqual(self.get(ref), (200, PNG, "image/png"))

    def test_transcript_api_has_file_parts(self):
        res = self.app.api_transcript("t1", "50")
        kinds = [p["kind"] for t in res["turns"] for p in t["parts"]]
        self.assertEqual(kinds.count("file"), len(self.sent) + 1)


if __name__ == "__main__":
    unittest.main()
