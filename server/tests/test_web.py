"""PC 웹 화면: 정적 파일 서빙(경로 탐색·확장자·헤더), API 인증(쿼리 토큰 무시), 로그에 토큰 없음,
웹 파일 설치(web-install: 폴더·서명 매니페스트, 원자적 교체·실패 롤백), 자동 업데이트의 웹 파일(서명·해시·구 매니페스트)."""
import hashlib
import http.client
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sheltie as hr  # noqa: E402
import test_sheltie as base  # noqa: E402
import test_update as tu  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
REPO_WEB = os.path.join(ROOT, "server", "web")


def write(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


def make_web(root):
    write(os.path.join(root, "index.html"), "<!doctype html><title>Sheltie</title>")
    write(os.path.join(root, "app.css"), "body{}")
    write(os.path.join(root, "app.js"), "1;")
    write(os.path.join(root, "mock.js"), "window.SheltieMock={};")
    write(os.path.join(root, "fonts", "A-Regular.woff2"), b"wOF2font")
    write(os.path.join(root, "fonts", "OFL.txt"), "license")
    write(os.path.join(root, "marks", "m.svg"), "<svg/>")
    write(os.path.join(root, "marks", "m.png"), b"\x89PNG")


class StaticHttpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.web = os.path.join(self.tmp, "inst", "web")
        make_web(self.web)
        write(os.path.join(self.tmp, "inst", "config.json"), '{"token": "secret"}')
        self.app, self.hc, _ = base.make_app(os.path.join(self.tmp, "cfg"))
        self.srv = hr.make_server(self.app, "127.0.0.1", 0)
        self.srv.web_dir = self.web
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def raw(self, method, path, headers=None, body=None):
        """경로를 고치지 않고 그대로 보낸다(http.client는 ..를 정리하지 않는다)."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.putrequest(method, path, skip_accept_encoding=True)
            for k, v in (headers or {}).items():
                c.putheader(k, v)
            if body is not None:
                c.putheader("Content-Length", str(len(body)))
            c.endheaders()
            if body is not None:
                c.send(body)
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            c.close()


class StaticServeTests(StaticHttpBase):
    def test_index_and_assets_without_token(self):
        for path, ctype, data in (("/", "text/html; charset=utf-8", b"<!doctype html><title>Sheltie</title>"),
                                  ("/index.html", "text/html; charset=utf-8", None),
                                  ("/app.css", "text/css; charset=utf-8", b"body{}"),
                                  ("/app.js", "text/javascript; charset=utf-8", b"1;"),
                                  ("/fonts/A-Regular.woff2", "font/woff2", b"wOF2font"),
                                  ("/fonts/OFL.txt", "text/plain; charset=utf-8", b"license"),
                                  ("/marks/m.svg", "image/svg+xml", b"<svg/>"),
                                  ("/marks/m.png", "image/png", b"\x89PNG")):
            code, h, body = self.raw("GET", path)
            self.assertEqual(code, 200, path)
            self.assertEqual(h["content-type"], ctype, path)
            if data is not None:
                self.assertEqual(body, data, path)
            self.assertEqual(h["x-content-type-options"], "nosniff", path)
            csp = h["content-security-policy"]
            self.assertIn("default-src 'self'", csp)
            self.assertIn("script-src 'self'", csp)
            self.assertNotIn("unsafe-eval", csp)
            self.assertNotRegex(csp.split("script-src", 1)[1].split(";", 1)[0], "unsafe-inline")
            self.assertIn("frame-ancestors 'none'", csp)
            # 첨부 사진은 Bearer fetch → blob URL로 넣는다. blob은 img-src에만 연다.
            self.assertIn("blob:", csp.split("img-src", 1)[1].split(";", 1)[0])
            self.assertNotIn("blob:", csp.split("script-src", 1)[1].split(";", 1)[0])
            self.assertIn("cache-control", h)
            self.assertEqual(h["referrer-policy"], "no-referrer")

    def test_cache_control(self):
        self.assertEqual(self.raw("GET", "/")[1]["cache-control"], "no-cache")
        self.assertEqual(self.raw("GET", "/app.js")[1]["cache-control"], "no-cache")
        self.assertIn("max-age", self.raw("GET", "/fonts/A-Regular.woff2")[1]["cache-control"])

    def test_etag_not_modified(self):
        code, h, _ = self.raw("GET", "/app.css")
        self.assertEqual(code, 200)
        code, _, body = self.raw("GET", "/app.css", {"If-None-Match": h["etag"]})
        self.assertEqual((code, body), (304, b""))

    def test_path_traversal_and_unknown_files_refused(self):
        write(os.path.join(self.tmp, "inst", "secret.html"), "SECRET")
        write(os.path.join(self.web, "fonts", "sub", "x.woff2"), b"x")
        write(os.path.join(self.web, "notes.py"), "print()")
        write(os.path.join(self.web, ".hidden.css"), "x")
        for path in ("/../config.json", "/../secret.html", "/fonts/../../secret.html", "/%2e%2e/secret.html",
                     "/fonts/..%2f..%2fsecret.html", "/fonts/%2e%2e/%2e%2e/secret.html", "/..\\secret.html",
                     "//etc/passwd", "/fonts/sub/x.woff2", "/notes.py", "/.hidden.css", "/mock.js",
                     "/index.html/", "/fonts/", "/fonts", "/web/index.html", "/app.js?x=../../secret.html#",
                     "/marks/m.svg%00.png", "/APP.JS"):
            code, _, body = self.raw("GET", path)
            if path.startswith("/app.js?"):  # 쿼리는 경로가 아니다: app.js 그대로
                self.assertEqual((code, body), (200, b"1;"), path)
                continue
            self.assertIn(code, (400, 401, 404), path)
            self.assertNotIn(b"SECRET", body, path)
            self.assertNotIn(b"token", body, path)

    def test_excluded_names_refused_in_any_case(self):
        # macOS·Windows 파일 시스템은 대소문자를 안 가린다: /Mock.js가 mock.js를 열면 안 된다
        for name in ("mock.js", "Mock.js", "MOCK.js", "fonts/Mock.js"):
            self.assertFalse(hr.web_rel_ok(name), name)
        for path in ("/mock.js", "/Mock.js", "/MOCK.js", "/mOcK.js"):
            self.assertEqual(self.raw("GET", path)[0], 404, path)

    def test_symlink_inside_web_refused(self):
        write(os.path.join(self.tmp, "outside.css"), "OUTSIDE")
        os.symlink(os.path.join(self.tmp, "outside.css"), os.path.join(self.web, "link.css"))
        os.symlink(os.path.join(self.tmp, "inst"), os.path.join(self.web, "marks", "dir"))
        os.rename(os.path.join(self.web, "fonts"), os.path.join(self.tmp, "realfonts"))
        os.symlink(os.path.join(self.tmp, "realfonts"), os.path.join(self.web, "fonts"))
        for path in ("/link.css", "/fonts/A-Regular.woff2"):
            code, _, body = self.raw("GET", path)
            self.assertEqual(code, 404, path)
            self.assertNotIn(b"OUTSIDE", body)

    def test_web_dir_itself_may_be_a_link(self):
        # 설치 폴더가 링크 아래에 있어도(외장 볼륨 홈 등) 웹 폴더 안의 파일은 서빙한다
        link = os.path.join(self.tmp, "weblink")
        os.symlink(self.web, link)
        self.srv.web_dir = link
        self.assertEqual(self.raw("GET", "/app.css")[0], 200)

    def test_missing_web_dir_explains(self):
        self.srv.web_dir = os.path.join(self.tmp, "nope")
        code, h, body = self.raw("GET", "/")
        self.assertEqual(code, 404)
        self.assertTrue(h["content-type"].startswith("text/plain"))
        self.assertIn("웹 화면 파일이 없다".encode(), body)
        self.assertEqual(self.raw("GET", "/app.css")[0], 404)

    def test_static_only_get(self):
        self.assertEqual(self.raw("POST", "/", body=b"x")[0], 401)
        self.assertEqual(self.raw("DELETE", "/index.html")[0], 401)

    def test_api_still_needs_header_token(self):
        tok = base.TOKEN
        self.assertEqual(self.raw("GET", "/api/terminals")[0], 401)
        self.assertEqual(self.raw("GET", "/api/terminals?token=" + tok)[0], 401)
        self.assertEqual(self.raw("GET", "/api/terminals?access_token=" + tok)[0], 401)
        self.assertEqual(self.raw("GET", "/api/terminals", {"Cookie": "token=" + tok})[0], 401)
        self.assertEqual(self.raw("GET", "/api/terminals", {"Authorization": "Bearer " + tok})[0], 200)
        # 다른 사이트가 보내는 단순 POST(헤더 없음)는 통하지 않는다
        self.assertEqual(self.raw("POST", "/api/terminals/t1/send", {"Origin": "https://evil.example",
                                                                    "Content-Type": "text/plain"},
                                  body=b'{"text":"x"}')[0], 401)
        # 교차 출처 응답을 읽게 하는 CORS 헤더를 내지 않는다
        h = self.raw("GET", "/api/terminals", {"Authorization": "Bearer " + tok, "Origin": "https://evil.example"})[1]
        self.assertNotIn("access-control-allow-origin", h)
        self.assertIn(self.raw("OPTIONS", "/api/terminals", {"Origin": "https://evil.example"})[0], (401, 501))

    def test_hook_and_unknown_api_paths_not_static(self):
        self.assertEqual(self.raw("GET", "/api/nope")[0], 401)
        self.assertEqual(self.raw("GET", "/hook/claude")[0], 401)

    def test_token_in_query_not_logged(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        hr.log.addHandler(h)
        old = hr.log.level
        hr.log.setLevel(logging.INFO)
        try:
            self.raw("GET", "/api/terminals?token=" + base.TOKEN + "&path=x")
            self.raw("GET", "/?auth=" + base.TOKEN)
            self.raw("GET", "/api/terminals", {"Authorization": "Bearer " + base.TOKEN})
        finally:
            hr.log.removeHandler(h)
            hr.log.setLevel(old)
        out = buf.getvalue()
        self.assertIn("/api/terminals", out)
        self.assertIn("path=x", out)
        self.assertNotIn(base.TOKEN, out)


class RepoWebFilesTests(unittest.TestCase):
    """저장소 server/web의 파일이 서빙 규칙에 맞는다(릴리스·설치가 같은 목록을 쓴다)."""

    def test_repo_files_allowed_and_mock_excluded(self):
        files = hr.web_files_from_dir(REPO_WEB)
        self.assertIn("index.html", files)
        self.assertIn("app.js", files)
        self.assertIn("app.css", files)
        self.assertTrue(any(k.startswith("fonts/") and k.endswith(".woff2") for k in files))
        self.assertTrue(any(k.startswith("marks/") for k in files))
        self.assertNotIn("mock.js", files)
        for k in files:
            self.assertTrue(hr.web_rel_ok(k), k)
            self.assertNotIn("_", k)  # 릴리스 자산 이름(web__…)과 겹치지 않게

    def test_asset_names_are_flat_and_unique(self):
        files = hr.web_files_from_dir(REPO_WEB)
        names = [hr.web_asset_name("web/" + k) for k in files]
        self.assertEqual(len(set(names)), len(names))
        for n in names:
            self.assertNotIn("/", n)
            self.assertTrue(n.startswith("web__"))


class InstallWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = os.path.join(self.tmp, "src")
        make_web(self.src)
        self.dest = os.path.join(self.tmp, "inst", "web")
        os.makedirs(os.path.dirname(self.dest))

    def listing(self, root):
        out = {}
        for d, _, fs in os.walk(root):
            for f in fs:
                p = os.path.join(d, f)
                out[os.path.relpath(p, root).replace(os.sep, "/")] = open(p, "rb").read()
        return out

    def test_install_from_dir_skips_mock(self):
        hr.install_web(self.dest, hr.web_files_from_dir(self.src))
        got = self.listing(self.dest)
        self.assertIn("index.html", got)
        self.assertIn("fonts/A-Regular.woff2", got)
        self.assertNotIn("mock.js", got)
        self.assertEqual(os.listdir(os.path.dirname(self.dest)), ["web"])  # 임시·prev 폴더가 남지 않는다

    def test_replace_keeps_prev_only_when_asked(self):
        hr.install_web(self.dest, {"index.html": b"old", "gone.css": b"x"})
        hr.install_web(self.dest, {"index.html": b"new"}, keep_prev=True)
        self.assertEqual(self.listing(self.dest), {"index.html": b"new"})
        self.assertEqual(self.listing(self.dest + ".prev"), {"index.html": b"old", "gone.css": b"x"})
        hr.install_web(self.dest, {"index.html": b"newer"})
        self.assertEqual(self.listing(self.dest), {"index.html": b"newer"})
        self.assertFalse(os.path.exists(self.dest + ".prev"))

    def test_write_failure_leaves_old_web_untouched(self):
        hr.install_web(self.dest, {"index.html": b"old"})
        files = {"index.html": b"new", "app.css": b"c", "fonts/A.woff2": None}  # None: 쓰기 중 TypeError
        with self.assertRaises(Exception):
            hr.install_web(self.dest, files)
        self.assertEqual(self.listing(self.dest), {"index.html": b"old"})
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.dest))), ["web"])

    def test_swap_failure_restores_old(self):
        hr.install_web(self.dest, {"index.html": b"old"})
        real = os.replace
        calls = []

        def flaky(a, b):
            calls.append((a, b))
            if os.path.basename(b) == "web" and ".new." in os.path.basename(a):
                raise OSError("disk")
            return real(a, b)
        with self.assertRaises(OSError):
            hr.install_web(self.dest, {"index.html": b"new"}, replace=flaky, sleep=lambda s: None)
        self.assertEqual(self.listing(self.dest), {"index.html": b"old"})
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.dest))), ["web"])

    def test_bad_names_refused(self):
        for bad in ({"index.html": b"x", "../x.html": b"x"}, {"index.html": b"x", "a/b.css": b"x"},
                    {"index.html": b"x", "x.py": b"x"}, {"app.css": b"x"}, {"index.html": b"x", "mock.js": b"x"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                hr.install_web(self.dest, bad)
        self.assertFalse(os.path.exists(self.dest))

    def test_from_dir_refuses_symlink(self):
        os.symlink(os.path.join(self.tmp, "x"), os.path.join(self.src, "evil.css"))
        with self.assertRaises(ValueError):
            hr.web_files_from_dir(self.src)

    def test_from_dir_needs_index(self):
        os.remove(os.path.join(self.src, "index.html"))
        with self.assertRaises(ValueError):
            hr.web_files_from_dir(self.src)


class WebManifestTests(unittest.TestCase):
    """web-install --manifest: 서명된 매니페스트의 web/ 항목만, 해시 확인, 버전은 이 서버와 같아야 한다."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rel = os.path.join(self.tmp, "rel")
        os.makedirs(self.rel)
        self.web = {"index.html": b"<html>", "fonts/A.woff2": b"font"}

    def publish(self, version="1.0.5", web=None, sign_with=tu.TEST_SECRET, tamper=None):
        web = self.web if web is None else web
        files = {"sheltie.py": sha(b"srv")}
        for k, v in web.items():
            files["web/" + k] = sha(v)
            with open(os.path.join(self.rel, hr.web_asset_name("web/" + k)), "wb") as f:
                f.write(tamper.get(k, v) if tamper else v)
        m = json.dumps({"version": version, "files": files}).encode()
        with open(os.path.join(self.rel, "manifest.json"), "wb") as f:
            f.write(m)
        with open(os.path.join(self.rel, "manifest.json.sig"), "wb") as f:
            f.write(tu.sign(m, sign_with))
        return os.path.join(self.rel, "manifest.json")

    def get(self, url, version="1.0.5"):
        return hr.web_files_from_manifest(url, version=version, keys=[tu.TEST_PUB])

    def test_good(self):
        self.assertEqual(self.get(self.publish()), self.web)

    def test_bad_signature(self):
        other = bytes.fromhex(tu.Ed25519Tests.VECTORS[1][0])
        with self.assertRaisesRegex(ValueError, "서명"):
            self.get(self.publish(sign_with=other))

    def test_hash_mismatch(self):
        with self.assertRaisesRegex(ValueError, "해시"):
            self.get(self.publish(tamper={"fonts/A.woff2": b"evil"}))

    def test_version_must_match_server(self):
        with self.assertRaisesRegex(ValueError, "버전"):
            self.get(self.publish(version="1.0.6"))

    def test_old_manifest_without_web(self):
        self.assertIsNone(self.get(self.publish(web={})))

    def test_default_keys_are_release_keys(self):
        url = self.publish(version=hr.SERVER_VERSION)
        with self.assertRaisesRegex(ValueError, "서명"):
            hr.web_files_from_manifest(url)  # 시험 키 서명은 실제 릴리스 키로 검증되지 않는다


def sha(b):
    return hashlib.sha256(b).hexdigest()


class WebInstallPrevMarkerTests(unittest.TestCase):
    """keep_prev: 이전 web/은 web.prev로, 없었으면 빈 web.prev(되돌릴 때 web/을 지우라는 표시)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dest = os.path.join(self.tmp, "inst", "web")

    def test_none_before_leaves_empty_marker(self):
        hr.install_web(self.dest, {"index.html": b"new"}, keep_prev=True)
        self.assertEqual(os.listdir(self.dest + ".prev"), [])

    def test_old_kept_and_stale_prev_replaced(self):
        hr.install_web(self.dest, {"index.html": b"v0"})
        hr.install_web(self.dest, {"index.html": b"v1"}, keep_prev=True)
        hr.install_web(self.dest, {"index.html": b"v2"}, keep_prev=True)
        self.assertEqual(open(os.path.join(self.dest + ".prev", "index.html"), "rb").read(), b"v1")
        hr.install_web(self.dest, {"index.html": b"v3"})
        self.assertFalse(os.path.lexists(self.dest + ".prev"))


class WebInstallCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_from_dir(self):
        src = os.path.join(self.tmp, "src")
        make_web(src)
        dest = os.path.join(self.tmp, "inst", "web")
        out = io.StringIO()
        self.assertEqual(hr.cmd_web_install(["--dir", dest, "--from-dir", src], out=out, err=out), 0)
        self.assertTrue(os.path.isfile(os.path.join(dest, "index.html")))
        self.assertFalse(os.path.exists(os.path.join(dest, "mock.js")))

    def test_failure_exit_code_and_old_kept(self):
        dest = os.path.join(self.tmp, "inst", "web")
        hr.install_web(dest, {"index.html": b"old"})
        out = io.StringIO()
        self.assertEqual(hr.cmd_web_install(["--dir", dest, "--from-dir", os.path.join(self.tmp, "missing")],
                                            out=out, err=out), 1)
        self.assertEqual(open(os.path.join(dest, "index.html"), "rb").read(), b"old")

    def test_usage(self):
        out = io.StringIO()
        self.assertEqual(hr.cmd_web_install([], out=out, err=out), 2)
        self.assertEqual(hr.cmd_web_install(["--dir", "x", "--from-dir", "a", "--manifest", "b"], out=out, err=out), 2)

    def test_web_command_prints_address_not_token(self):
        out = io.StringIO()
        cfg = {"bind": "127.0.0.1", "port": 8790, "token": base.TOKEN}
        self.assertEqual(hr.cmd_web(out=out, cfg=cfg, runner=lambda *a, **k: None), 0)
        self.assertIn("http://localhost:8790/", out.getvalue())
        self.assertNotIn(base.TOKEN, out.getvalue())
        out = io.StringIO()
        cfg = {"bind": "100.101.102.103", "port": 8791, "token": base.TOKEN, "public_url": "https://m.ts.net:8791"}
        hr.cmd_web(out=out, cfg=cfg)
        self.assertIn("http://100.101.102.103:8791/", out.getvalue())
        self.assertIn("https://m.ts.net:8791/", out.getvalue())
        self.assertNotIn(base.TOKEN, out.getvalue())


class UpdaterWebTests(tu.UpdaterTestBase):
    """자동 업데이트: 매니페스트의 web/ 파일을 받아 해시를 보고 설치기에 넘긴다."""

    WEB = {"index.html": b"<html>", "app.js": b"1;", "fonts/A.woff2": b"font"}

    def release_web(self, version="1.0.1", web=None, tamper=None, drop=None):
        web = self.WEB if web is None else web
        files = self.release(version)
        m = json.loads(files["manifest.json"])
        for k, v in web.items():
            m["files"]["web/" + k] = sha(v)
            if k != drop:
                files[hr.web_asset_name("web/" + k)] = (tamper or {}).get(k, v)
        files["manifest.json"] = json.dumps(m).encode()
        self.resign(files)
        return files

    def test_web_files_downloaded_next_to_server_and_passed(self):
        self.release_web()
        self.assertEqual(self.updater().check_once(), "started")
        server = self.spawned[0][1]
        web = os.path.join(os.path.dirname(server), "web")
        for k, v in self.WEB.items():
            with open(os.path.join(web, *k.split("/")), "rb") as f:
                self.assertEqual(f.read(), v)
        self.assertIn("https://example.invalid/rel/web__fonts__A.woff2", self.fetch.calls)

    def test_web_hash_mismatch_refuses_whole_update(self):
        self.release_web(tamper={"app.js": b"evil"})
        self.assertEqual(self.updater().check_once(), "hash_mismatch")
        self.assertEqual(self.spawned, [])
        self.assertFalse(os.path.exists(os.path.join(self.inst, "update")))
        self.assertNotIn("1.0.1", self.state()["failed"] if os.path.exists(
            os.path.join(self.cfg_dir, hr.UPDATE_STATE_FILE)) else [])

    def test_web_download_error_refuses_whole_update(self):
        self.release_web(drop="fonts/A.woff2")
        self.assertEqual(self.updater().check_once(), "download_error")
        self.assertEqual(self.spawned, [])
        self.assertFalse(os.path.exists(os.path.join(self.inst, "update")))

    def test_bad_web_names_in_manifest_ignored(self):
        files = self.release("1.0.1")
        m = json.loads(files["manifest.json"])
        m["files"]["web/../evil.sh"] = sha(b"x")
        m["files"]["web/x.py"] = sha(b"x")
        files["manifest.json"] = json.dumps(m).encode()
        self.resign(files)
        self.assertEqual(self.updater().check_once(), "started")
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.spawned[0][1]), "web")))
        self.assertFalse(any("evil" in c or "x.py" in c for c in self.fetch.calls))

    def test_old_manifest_without_web_still_updates(self):
        self.release("1.0.1")
        self.assertEqual(self.updater().check_once(), "started")
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.spawned[0][1]), "web")))

    def test_parse_manifest_keeps_web_entries(self):
        h = sha(b"x")
        v, files = hr.parse_manifest(json.dumps({"version": "1.0.1", "files": {
            "sheltie.py": h, "web/index.html": h, "web/fonts/A.woff2": h, "web/mock.js": h, "web/a/b/c.css": h,
            "evil.sh": h}}).encode())
        self.assertEqual(set(files), {"sheltie.py", "web/index.html", "web/fonts/A.woff2"})
        with self.assertRaises(ValueError):
            hr.parse_manifest(json.dumps({"version": "1.0.1", "files": {"web/index.html": "nothex"}}).encode())

    @unittest.skipIf(os.name == "nt", "windows=False 경로는 /bin/sh로 설치기를 띄운다(Windows에 없음)")
    def test_spawn_passes_web_dir_env(self):
        d = os.path.join(self.tmp, "upd")
        os.makedirs(os.path.join(d, "web"))
        inst = os.path.join(d, "install.sh")
        srv = os.path.join(d, "sheltie.py")
        out = os.path.join(self.tmp, "env.txt")
        write(inst, '#!/bin/sh\nprintf "%%s|%%s" "$SHELTIE_SRC" "${SHELTIE_WEB:-none}" > "%s"\n' % out)
        write(srv, "x")
        old = os.environ.get("SHELTIE_WEB")
        os.environ["SHELTIE_WEB"] = "/stale"
        try:
            hr.spawn_installer(inst, srv, os.path.join(self.tmp, "l.log"), windows=False).wait(10)
            self.assertEqual(open(out).read(), "%s|%s" % (srv, os.path.join(d, "web")))
            shutil.rmtree(os.path.join(d, "web"))
            hr.spawn_installer(inst, srv, os.path.join(self.tmp, "l.log"), windows=False).wait(10)
            self.assertEqual(open(out).read(), "%s|none" % srv)
        finally:
            if old is None:
                os.environ.pop("SHELTIE_WEB", None)
            else:
                os.environ["SHELTIE_WEB"] = old


if __name__ == "__main__":
    unittest.main()
