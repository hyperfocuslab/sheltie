#!/usr/bin/env python3
"""Sheltie: 맥미니의 herdr-core(`hc`) 위 Claude Code 에이전트를 아이폰에서 지켜보고 답하는 개인용 중계 서버.

Tailscale 주소에만 열리고, API·훅 요청에 Bearer 토큰이 필요하다(웹 화면 정적 파일 web/만 토큰 없음). 표준 라이브러리만 쓴다.
hc는 항상 argv 리스트(shell=False)로 부르며, 임의 명령을 실행하는 경로는 없다.

명령
  python3 sheltie.py init       설정이 없으면 토큰을 만들어 저장하고 한 번 출력한다(있으면 그대로 둔다).
  python3 sheltie.py serve      서버 실행(기본 동작).
  python3 sheltie.py test-push  등록된 모든 기기에 시험 푸시 1건.
  python3 sheltie.py pair       앱 연결용 QR과 sheltie:// 주소 출력(설정 public_url, 없으면 Tailscale 이름).
  python3 sheltie.py web        PC 웹 화면 주소 출력(예: http://localhost:8790/). 토큰은 출력하지 않는다.
  python3 sheltie.py web-install --dir D (--from-dir S | --manifest M) [--keep-prev]  설치기가 웹 화면 파일을 놓는다.
  python3 sheltie.py hook claude|codex|qwen|opencode|agy  에이전트 훅이 부른다(stdin 훅 JSON → 로컬 서버 → stdout 결정 JSON).

폰 접속: 맥미니 방화벽이 Homebrew Python의 들어오는 연결을 막으므로 127.0.0.1에만 열고
tailscale serve로 tailnet 안에만 HTTPS로 내보낸다(다른 맥미니 서비스와 같은 방식, Funnel 아님):
ssh my-mac '/opt/homebrew/bin/tailscale serve --bg --https=8790 http://127.0.0.1:8790'
→ 앱 주소 https://my-mac.tailnet.ts.net:8790

상시 실행 설치(홈이 외장 볼륨이면 ~/Library/LaunchAgents는 bootstrap이 실패한다.
/Library/LaunchAgents에 root 소유로 두고 사용자 gui 도메인에 올린다. sudo 비밀번호가 필요하다):
ssh -t my-mac 'python3 ~/Documents/github/herdr-remote/server/sheltie.py init && sudo install -o root -g wheel -m 644 ~/Documents/github/herdr-remote/deploy/com.hyperfocuslab.sheltie.plist /Library/LaunchAgents/ && launchctl bootstrap gui/$(id -u) /Library/LaunchAgents/com.hyperfocuslab.sheltie.plist'
재시작: launchctl kickstart -k gui/$(id -u)/com.hyperfocuslab.sheltie; tail ~/Library/Logs/sheltie.log
해제: launchctl bootout gui/$(id -u)/com.hyperfocuslab.sheltie && sudo rm /Library/LaunchAgents/com.hyperfocuslab.sheltie.plist
APNs 키: Apple Developer에서 받은 .p8을 ~/.config/sheltie/AuthKey.p8 (0600)에 둔다. 없으면 푸시만 꺼진다.
중계 모드: APNs 키 파일이 없고 설정의 push_relay_url이 비어 있으면 기본 중계(DEFAULT_RELAY_URL)로 키 없이 보낸다
(App Store판 앱, 기기마다 relay_sig 필요). push_relay_url에 https 주소를 넣으면 그 중계를 쓰고, "off"면 중계를 끈다.
키 파일이 있고 push_relay_url이 비어 있으면 지금처럼 APNs 직접 모드.
Android(env "fcm") 기기는 APNs 키가 있어도 항상 중계로 보낸다: push_relay_url이 비면 기본 중계, 주소면 그 중계,
"off"면 보내지 않고 발송 상태에 실패(fcm_relay_off)로 남긴다.

환경변수
  SHELTIE_CONFIG  설정 파일(기본 ~/.config/sheltie/config.json). devices.json은 같은 폴더.
  SHELTIE_LOG     로그 파일(기본 ~/Library/Logs/sheltie.log, 1MB 회전)

Windows(Python 3.9+, 표준 라이브러리만): 같은 파일 하나로 돈다. 맥과 다른 점만 적는다.
  설정·devices.json은 맥과 같은 ~/.config/sheltie/ (토큰이 든 파일이라 로밍 %APPDATA%에 두지 않는다).
  로그 기본 %LOCALAPPDATA%\\sheltie\\sheltie.log. hc 기본 %LOCALAPPDATA%\\Programs\\herdr-core\\hc.exe.
  상시 실행은 작업 스케줄러(로그온 시)로 `pythonw.exe sheltie.py serve`(콘솔 없음 → 자식 프로세스는 CREATE_NO_WINDOW).
  에이전트는 PATH·흔한 설치 폴더에서 .exe 우선으로 찾아 절대 경로로 hc에 넘긴다(hc 코어는 PATH를 띄운 환경에서 물려받는다).
  APNs 직접 모드(curl·openssl)는 지원하지 않는다: 푸시는 중계 모드만 쓴다.
"""
import base64
from datetime import datetime
import glob
import hashlib
import hmac
import http.client
import http.server
import ipaddress
import json
import logging
import logging.handlers
import math
import mimetypes
import ntpath
import os
import random
import re
import secrets
import select
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid

# 플랫폼 분기는 이 상수 하나로만 한다(테스트는 monkeypatch로 Windows 경로를 맥에서 돌린다).
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000

DEFAULT_CONFIG_PATH = "~/.config/sheltie/config.json"
DEFAULT_LOG_PATH = "~/Library/Logs/sheltie.log"


def _local_appdata():
    return os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")


def default_log_path():
    if IS_WINDOWS:
        return os.path.join(_local_appdata(), "sheltie", "sheltie.log")
    return DEFAULT_LOG_PATH


def default_hc_path():
    if IS_WINDOWS:
        return os.path.join(_local_appdata(), "Programs", "herdr-core", "hc.exe")
    return "~/.local/bin/hc"


def subprocess_kwargs(text=False):
    """자식 프로세스 공용 인자. 맥은 빈 dict(주입된 runner의 kwargs가 그대로다).
    Windows: pythonw에는 콘솔이 없어 콘솔 앱을 부를 때마다 창이 깜빡이므로 CREATE_NO_WINDOW,
    텍스트 출력은 로케일(cp949)이 아니라 UTF-8로 읽는다."""
    if not IS_WINDOWS:
        return {}
    kw = {"creationflags": CREATE_NO_WINDOW}
    if text:
        kw.update(encoding="utf-8", errors="replace")
    return kw


def is_abs_path(p):
    """cwd가 절대 경로인가. Windows 규칙은 맥에서도 ntpath로 검사할 수 있다."""
    return ntpath.isabs(p) or os.path.isabs(p) if IS_WINDOWS else os.path.isabs(p)
DEFAULTS = {
    "bind": "127.0.0.1",
    "port": 8790,
    "token": "",
    "hc_path": default_hc_path(),
    "apns_key_path": "~/.config/sheltie/AuthKey.p8",
    "apns_key_id": "5BN2SS5X65",
    "team_id": "2CU9248L85",
    "topic": "com.hyperfocuslab.sheltie",
    "apns_hosts": {"sandbox": "https://api.sandbox.push.apple.com",
                   "production": "https://api.push.apple.com"},
    "push_relay_url": "",
}

DEFAULT_RELAY_URL = "https://sheltie-push-relay.cpubench.workers.dev"
RELAY_OFF = "off"  # push_relay_url에 이 값을 넣으면 중계를 쓰지 않는다

HC_TIMEOUT = 10
HC_STYLED_WAIT = 0.4  # hc attach --observe 첫 그림을 받는 시간(초). 실측 hc 0.1.21: 붙고 6ms 안에 다 온다
MAX_BODY = 64 * 1024
# 이 프로세스가 뜬 시각(/api/health의 started). 설치기가 재설치 뒤 응답한 서버가 새 서버인지 대조한다.
PROCESS_STARTED = time.time()
# 서버 버전(/api/health의 server_version). 릴리스(ops/release-server.sh)마다 올린다. 자동 업데이트는 이보다 높은 버전만 받는다.
SERVER_VERSION = "1.0.47"
POLL_INTERVAL = 15
BIND_RETRY = 10
EVENTS_MAX_BACKOFF = 30
JWT_TTL = 50 * 60
RELAY_TIMEOUT = 10
RELAY_IDLE_MAX = 60  # 이보다 오래 쉰 연결은 NAT가 조용히 버렸을 수 있어 새로 맺는다
RELAY_RETRY_WAIT = 1.0  # 중계 5xx 뒤 한 번 다시 보내기 전 쉬는 시간(초)
PRESENCE_QUIET_SEC = 120  # PC 입력이 이 초 안에 있었으면 끝남 알림을 보내지 않는다. config presence_quiet_sec(0이면 끔)
PRESENCE_CACHE_SEC = 5  # PC 입력 시각을 다시 읽지 않고 쓰는 시간(초). 끝남이 몰려도 ioreg를 여러 번 띄우지 않게
PRESENCE_CMD_TIMEOUT = 2
IOREG_PATH = "/usr/sbin/ioreg"
REMINDER_AFTER_SEC = (300, 1800)  # 막힘 첫 알림 뒤 다시 알릴 시점(초). config reminder_after_sec로 바꾼다
PUSH_STATUS_FILE = "push_status.json"
PUSH_FAILING_WINDOW_MS = 24 * 3600 * 1000
PUSH_LOG_MAX_DEVICES = 64
PUSH_TEST_MIN_GAP = 10.0  # 같은 기기 시험 알림 최소 간격(초)
LIVE_ACTIVITY_FILE = "live_activity.json"
LIVE_ACTIVITY_MIN_GAP = 5.0  # 같은 기기 Live Activity 푸시 최소 간격(초). 그 안의 변화는 한 번으로 합친다
LIVE_ACTIVITY_START_WAIT = 60.0  # 예전 재시도 간격(초). 지금은 막힘 한 번에 start 한 번이라 쓰지 않는다
LIVE_ACTIVITY_ATTRIBUTES_TYPE = "SheltieActivityAttributes"  # 앱 확장의 ActivityAttributes 타입 이름
LIVE_ACTIVITY_TTL = 3600  # 갱신 푸시 유효기간(초)
LIVE_ACTIVITY_END_LINGER = 0  # 끝(end) 뒤 잠금화면에 남기는 시간(초). 0이면 바로 내린다
LIVE_ACTIVITY_STALE = 900  # start·update에 넣는 stale-date(초 뒤). end를 못 보내도 낡은 것으로 표시된다
LIVE_ACTIVITY_REFRESH = 600  # 막힘이 그대로여도 이만큼 지나면 update로 stale-date를 늦춘다(초)

ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
DEVICE_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{32,200}$")
# FCM 등록 토큰: 대소문자를 가리므로 바꾸지 않고 저장한다. 중계(relay.ts FCM_TOKEN_RE)와 같은 범위.
FCM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_:\-]{20,1024}$")
APNS_ENVS = ("sandbox", "production")
FCM_ENV = "fcm"
FCM_RELAY_OFF_REASON = "fcm_relay_off"
RELAY_SIG_RE = re.compile(r"^v1\.[A-Za-z0-9_-]{43}$")
DEVICE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
ALLOWED_KEYS = frozenset(["enter", "esc", "up", "down", "left", "right", "tab", "space",
                          "shift-tab", "ctrl-c", "ctrl-d"] + [str(i) for i in range(1, 10)])
# API 키 이름 → hc 키 이름(hc는 `ctrl+c`처럼 + 로 잇는다). 여기 없는 이름은 그대로 넘긴다.
HC_KEY_NAMES = {"shift-tab": "shift+tab", "ctrl-c": "ctrl+c", "ctrl-d": "ctrl+d"}
SCREEN_WAIT_MAX = 20          # screen long-poll 최대 대기(초)
SCREEN_WAIT_INTERVAL = 0.3    # 서버 안에서 화면이 바뀌었는지 보는 간격
SCREEN_WAIT_SLOTS = 8         # 동시에 기다릴 수 있는 long-poll 수(넘으면 기다리지 않고 바로 돌려준다)
MAX_KEYS = 10
MAX_TEXT = 4000
TRUST_MSG = "trust this folder"
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")

log = logging.getLogger("sheltie")


# ---------------------------------------------------------------- 설정·파일

def config_path():
    return os.path.expanduser(os.environ.get("SHELTIE_CONFIG") or DEFAULT_CONFIG_PATH)


def ensure_private_dir(d):
    if IS_WINDOWS:
        # Windows는 사용자 프로필(홈) ACL을 그대로 물려받는다. Python 3.13+는 mode=0o700이면 "소유자만" ACL을 거는데,
        # 관리자 PowerShell에서 설치하면 소유자가 Administrators가 되어 일반 권한 서비스가 설정을 못 읽는다(7950 실측).
        os.makedirs(d, exist_ok=True)
        return
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)


def write_private(path, data):
    """data(dict/list)를 JSON으로 0600 파일에 원자적으로 쓴다."""
    ensure_private_dir(os.path.dirname(path) or ".")
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_config(path=None):
    path = path or config_path()
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    cfg = dict(DEFAULTS)
    cfg.update(raw)
    hosts = dict(DEFAULTS["apns_hosts"])
    hosts.update(raw.get("apns_hosts") or {})
    cfg["apns_hosts"] = hosts
    for k in ("hc_path", "apns_key_path"):
        cfg[k] = os.path.expanduser(cfg[k])
    raw_relay = cfg.get("push_relay_url")
    cfg["push_relay_url"] = resolve_relay_url(raw_relay, cfg["apns_key_path"])
    cfg["fcm_relay_url"] = resolve_fcm_relay_url(raw_relay)
    cfg["port"] = int(cfg["port"])
    cfg["_path"] = path
    cfg["_dir"] = os.path.dirname(path)
    return cfg


def resolve_relay_url(url, apns_key_path):
    """실제로 쓸 중계 주소. "off"면 "", 비었고 APNs 키 파일이 없으면 기본 중계, 아니면 check_relay_url."""
    if url == RELAY_OFF:
        return ""
    # Windows는 APNs 직접 모드(curl·openssl)를 지원하지 않으므로 키 파일이 있어도 중계를 쓴다.
    if (url is None or url == "") and (IS_WINDOWS or not os.path.isfile(apns_key_path or "")):
        return DEFAULT_RELAY_URL
    return check_relay_url(url)


def resolve_fcm_relay_url(url):
    """Android(fcm) 기기에 쓸 중계 주소. APNs 키와 상관없다: "off"면 "", 비었으면 기본 중계, 아니면 check_relay_url."""
    if url == RELAY_OFF:
        return ""
    if url is None or url == "":
        return DEFAULT_RELAY_URL
    return check_relay_url(url)


def check_relay_url(url):
    """push_relay_url 검사. 비었으면 "", https만 허용(로컬 시험용 http://127.0.0.1·localhost 예외). 끝 슬래시는 뗀다."""
    if url is None or url == "":
        return ""
    if not isinstance(url, str):
        raise ValueError("push_relay_url은 문자열이어야 한다")
    u = urllib.parse.urlsplit(url)
    u.port  # 포트가 숫자가 아니면 ValueError
    ok = u.hostname and (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")))
    if not ok or u.username or u.password or u.query or u.fragment:
        raise ValueError("push_relay_url 거부: https://만 허용(로컬 시험은 http://127.0.0.1·http://localhost): %r" % url)
    return url.rstrip("/")


def cli_ko(env=None):
    """명령줄 출력 언어: SHELTIE_LANG(ko|en), 없으면 LC_ALL → LC_MESSAGES → LANG이 ko로 시작하면 한국어. 설치기와 같은 규칙."""
    env = os.environ if env is None else env
    forced = (env.get("SHELTIE_LANG") or "").strip().lower()
    if forced in ("ko", "en"):
        return forced == "ko"
    for k in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = env.get(k)
        if v:
            return v.lower().startswith("ko")
    return False


def tr(ko, en):
    """명령줄 문구 하나(한국어, 영어)."""
    return ko if cli_ko() else en


def init_config(path=None, out=None):
    """설정이 없을 때만 만든다. 만들었으면 토큰을 한 번 출력한다. 반환: 만들었는지."""
    out = out or sys.stdout
    path = path or config_path()
    ensure_private_dir(os.path.dirname(path))
    if os.path.exists(path):
        print(tr("설정이 이미 있어 그대로 둔다: %s", "Config already exists, left as is: %s") % path, file=out)
        return False
    cfg = json.loads(json.dumps(DEFAULTS))
    cfg["token"] = secrets.token_urlsafe(32)
    write_private(path, cfg)
    print(tr("설정을 만들었다: %s", "Created config: %s") % path, file=out)
    print(tr("토큰(QR이 안 될 때만 앱에 입력): %s", "Token (enter it in the app only if the QR does not work): %s") % cfg["token"], file=out)
    return True


def setup_logging(path=None):
    path = os.path.expanduser(path or os.environ.get("SHELTIE_LOG") or default_log_path())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def short_token(tok):
    return (tok or "")[:6] + "…"


# ---------------------------------------------------------------- hc

class HcError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class Hc:
    """hc CLI 래퍼. 항상 argv 리스트, shell=False, 타임아웃 10초."""

    def __init__(self, path, runner=None):
        self.path = path
        self.runner = runner or subprocess.run

    def _run(self, args):
        argv = [self.path] + list(args)
        try:
            p = self.runner(argv, capture_output=True, text=True, timeout=HC_TIMEOUT, shell=False,
                            **subprocess_kwargs(text=True))
        except subprocess.TimeoutExpired:
            raise HcError("hc timeout: %s" % args[0])
        except OSError as e:
            raise HcError("hc not runnable: %s" % e)
        if p.returncode != 0:
            raise HcError((p.stderr or p.stdout or "").strip()[:300] or "hc exit %d" % p.returncode,
                          p.returncode)
        return p.stdout

    def _json(self, args):
        out = self._run(args)
        try:
            return json.loads(out)
        except ValueError:
            raise HcError("hc returned non-JSON for %s" % args[0])

    def ls(self):
        return self._json(["ls", "--json"]).get("terminals") or []

    def get(self, tid):
        return self._json(["get", tid, "--json"])

    def read(self, tid, lines=0):
        args = ["read", tid, "--json"]
        if lines:
            args += ["--lines", str(int(lines))]
        return self._json(args)

    def read_styled(self, tid):
        """색(SGR)이 남은 지금 화면: `hc attach --observe`의 첫 그림(실측 hc 0.1.21: 붙자마자 화면 전체를 줄마다
        \\r\\n으로 다시 그린다). 보기만 하고 입력·크기 변경은 안 한다. 그 뒤 흐름은 HC_STYLED_WAIT에서 끊는다."""
        argv = [self.path, "attach", "--observe", tid]
        try:
            out = self.runner(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=HC_STYLED_WAIT,
                              shell=False, **subprocess_kwargs()).stdout
        except subprocess.TimeoutExpired as e:
            out = e.stdout if e.stdout is not None else e.output  # 그림을 받은 뒤 끊었다(정상)
        except OSError as e:
            raise HcError("hc not runnable: %s" % e)
        if not out:
            raise HcError("hc attach: no paint")
        return out.decode("utf-8", "replace") if isinstance(out, bytes) else out

    def keys(self, tid, keys):
        self._run(["keys", tid] + [HC_KEY_NAMES.get(k, k) for k in keys])

    def send(self, tid, text, force=False):
        # `--` 로 끝맺어 '-'로 시작하는 문장이 옵션(--force 등)으로 읽히지 않게 한다.
        # force: 메뉴의 자유 입력 줄에 쓸 때만(hc는 blocked 터미널에 쓰기를 기본으로 거부한다).
        self._run(["send"] + (["--force"] if force else []) + [tid, "--", text])

    def run_claude(self, cwd, prompt=None, exe=None):
        """새 Claude 터미널. 실행 프로그램은 claude로 고정, prompt는 `--` 뒤라 옵션으로 읽히지 않는다(실측 2.1.329).
        exe: Windows에서 찾아 둔 claude 절대 경로(hc 코어가 PATH를 못 찾는다). 맥은 None이라 이름 그대로."""
        argv = ["run", "--bg", "--json", "--cwd", cwd, exe or "claude"]
        if prompt:
            argv += ["--", prompt]
        return self._json(argv)

    def run_agent(self, cwd, argv):
        """허용 목록 에이전트 터미널. argv는 agent_argv()가 만든 리스트만 온다(프롬프트는 `--` 뒤)."""
        return self._json(["run", "--bg", "--json", "--cwd", cwd] + list(argv))

    def events_argv(self):
        return [self.path, "events"]


def status_of(info):
    s = (info or {}).get("status")
    return s if isinstance(s, dict) else {}


def live_cwd(info):
    """지금 폴더: 앞에서 도는 프로그램의 cwd(셸에서 cd한 뒤의 폴더), 없으면 터미널을 연 폴더."""
    info = info or {}
    fg = info.get("foreground")
    if isinstance(fg, dict) and isinstance(fg.get("cwd"), str) and fg.get("cwd"):
        return fg["cwd"]
    cwd = info.get("cwd")
    return cwd if isinstance(cwd, str) else None


def _is_claude_binary(arg0):
    if IS_WINDOWS:  # C:\\...\\claude.exe: 구분자 두 가지, 확장자, 대소문자
        base = ntpath.basename(arg0).lower()
        if base.endswith(".exe"):
            base = base[:-4]
        return base == "claude"
    return os.path.basename(arg0) == "claude"


def is_claude(info):
    info = info or {}
    if info.get("agent") in ("claude", "claude-code"):
        return True
    if status_of(info).get("app") == "claude-code":
        return True
    fg = info.get("foreground")
    if isinstance(fg, dict):
        argv = fg.get("argv")
        if isinstance(argv, list) and argv and isinstance(argv[0], str):
            if _is_claude_binary(argv[0]):
                return True
    return False


def _binary_base(arg0):
    if IS_WINDOWS:
        base = ntpath.basename(arg0).lower()
        for ext in (".exe", ".cmd"):
            if base.endswith(ext):
                return base[:-len(ext)]
        return base
    return os.path.basename(arg0)


def is_codex(info):
    """OpenAI Codex CLI 터미널. hc가 agent·status.app을 codex로 알려 주거나 앞 프로그램이 codex다."""
    info = info or {}
    if info.get("agent") == "codex" or status_of(info).get("app") == "codex":
        return True
    fg = info.get("foreground")
    if isinstance(fg, dict):
        argv = fg.get("argv")
        if isinstance(argv, list) and argv and isinstance(argv[0], str) and _binary_base(argv[0]) == "codex":
            return True
    return False


SCRIPT_HOSTS = ("node", "bun", "deno")


def _agent_names(info):
    """hc agent, status.app, 앞 프로그램 이름(node·bun으로 도는 CLI는 그 스크립트 이름)."""
    info = info or {}
    names = set()
    for v in (info.get("agent"), status_of(info).get("app")):
        if isinstance(v, str) and v:
            names.add(v)
    fg = info.get("foreground")
    argv = fg.get("argv") if isinstance(fg, dict) else None
    if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
        base = _binary_base(argv[0])
        names.add(base)
        if base in SCRIPT_HOSTS:
            script = next((a for a in argv[1:] if not a.startswith("-")), None)
            if script:
                names.add(_binary_base(script))
    return names


def _named(*names):
    want = set(names)
    return lambda info: bool(_agent_names(info) & want)


def agent_kind(info):
    """잠금화면 답·대화 보기·메시지 보내기를 지원하는 에이전트 종류(AGENTS 키), 아니면 None."""
    for kind in AGENT_ORDER:
        if AGENTS[kind]["match"](info):
            return kind
    return None


def agent_spec(kind):
    """에이전트 표 항목. 모르는 종류는 Claude 항목(옛 동작)."""
    return AGENTS.get(kind) or AGENTS["claude"]


def is_permission(status):
    msg = status.get("msg") or ""
    if msg == TRUST_MSG:
        return True
    return status.get("kind") == "permission" and msg.startswith("approve ")


class ApiError(Exception):
    def __init__(self, code, error, **extra):
        super().__init__(error)
        self.code = code
        self.body = dict(error=error, **extra)


def decide_answer(info, action, expect_msg=None):
    """현재 hc get 결과를 보고 보낼 키를 정한다. 오래된 알림에서 허락을 눌러도
    작업 중인 입력창에 '1'이 들어가지 않게 하는 guard."""
    if action not in ("approve", "reject"):
        raise ApiError(400, "bad_action")
    st = status_of(info)
    if st.get("state") != "blocked":
        raise ApiError(409, "not_blocked")
    msg = st.get("msg")
    if expect_msg is not None and expect_msg != msg:
        raise ApiError(409, "changed", msg=msg)
    if action == "reject":
        return ["esc"]
    if msg == TRUST_MSG:
        return ["down", "enter"]
    if st.get("kind") == "permission" and isinstance(msg, str) and msg.startswith("approve "):
        return ["1"]
    raise ApiError(409, "needs_manual", msg=msg)


def validate_text(text):
    if not isinstance(text, str) or not (1 <= len(text) <= MAX_TEXT):
        raise ApiError(400, "bad_text")
    for ch in text:
        if ch in "\n\t":
            continue
        o = ord(ch)
        if o < 0x20 or o == 0x7F or 0x80 <= o < 0xA0:
            raise ApiError(400, "bad_text")
    return text


def validate_keys(keys):
    if not isinstance(keys, list) or not (1 <= len(keys) <= MAX_KEYS):
        raise ApiError(400, "bad_keys")
    for k in keys:
        if not isinstance(k, str) or k not in ALLOWED_KEYS:
            raise ApiError(400, "bad_keys")
    return keys


# ---------------------------------------------------------------- 메뉴 카드(화면 파싱)
#
# Claude Code 화면에서 활성 메뉴(권한 승인, 질문, 계획, 리뷰, 확인)를 읽는다.
# 방식은 Ovis(MIT, devswha/ovis, server/agents/claude.ts·shared.ts)를 따라 줄였다:
# 힌트 줄로 종류를 정하고, 힌트가 화면 끝에 있을 때만 활성으로 본다.
# 실측: Claude Code 2.1.329, 맥미니 200열(tests/fixtures/claude-*-2.1.329.txt).

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ASK_HINT_RE = re.compile(r"enter to select.*(?:↑/↓|tab/arrow keys) to navigate.*esc to cancel", re.I)
CONFIRM_HINT_RE = re.compile(r"enter to confirm.*esc to (?:cancel|exit|go back)", re.I)
ESC_HINT_RE = re.compile(r"esc to cancel", re.I)
PLAN_Q_RE = re.compile(r"Claude has written up a plan and is ready to execute\. Would you like to proceed\?")
APPROVAL_Q_RE = re.compile(r"^Do you want to .+\?$")
SOLID_RULE_RE = re.compile(r"^[─━]{8,}$")
LABELED_RULE_RE = re.compile(r"^─{3,}\s.*─$")
DASH_RULE_RE = re.compile(r"^[╌┄┈╍]{8,}$")
NUM_ROW_RE = re.compile(r"^(\s*)([›>❯])?\s*(\d+)\.\s+(.+)$")
CHECKBOX_RE = re.compile(r"^\[([ xX✓✔])\]\s*")
SUBMIT_ROW_RE = re.compile(r"^(?:([›>❯])\s*)?Submit$")
TABS_RE = re.compile(r"^←\s+[☐☒☑✔]")
CHIP_RE = re.compile(r"^([☐☒☑✔])\s+(\S.*)$")
TAB_ITEM_RE = re.compile(r"([☐☒☑✔])\s+(.+?)(?=\s{2,}|\s*$)")
CALL_RE = re.compile(r"^[●⏺]\s+[\w.:-]+(?:\s[\w.:-]+)*(?:\s\(MCP\))?\(")
PLAN_FILE_RE = re.compile(r"(~/\.claude/plans/[A-Za-z0-9._-]+\.md)")
FREE_TEXT_RE = re.compile(r"^(?:Type something\.?|Tell Claude what to change)$", re.I)
SELECTED_MARK_RE = re.compile(r"^[❯›>]\s*")
PROMPT_ID_RE = re.compile(r"^[0-9a-f]{12}$")
SIDE_PANEL_MIN_COL = 40
SIDE_PANEL_MIN_ROWS = 8
MAX_PROMPT_BODY = 12000
PROMPT_KINDS = ("approval", "question", "plan", "confirm", "submit")


def char_width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def strip_side_panel(lines):
    """오른쪽에 붙은 플러그인 사이드 패널(같은 표시 열의 `│`가 8행 이상, 열 40 이상)을 잘라낸다.
    폭 계산이 터미널과 한 칸 어긋나는 글자가 있어도 잘리게 ±2열 안의 `│`를 본다."""
    cols = []
    counts = {}
    for line in lines:
        found = []
        w = 0
        for i, ch in enumerate(line):
            if ch == "│" and w >= SIDE_PANEL_MIN_COL - 2:
                found.append((w, i))
            w += char_width(ch)
        cols.append(found)
        for c in set(w for w, _ in found):
            counts[c] = counts.get(c, 0) + 1
    if not counts:
        return lines
    best = max(counts.items(), key=lambda kv: (kv[1], -kv[0]))
    col, n = best
    if n < SIDE_PANEL_MIN_ROWS or col < SIDE_PANEL_MIN_COL:
        return lines
    out = []
    for line, found in zip(lines, cols):
        near = [(abs(w - col), i) for w, i in found if abs(w - col) <= 2]
        if near:
            out.append(line[:min(near)[1]].rstrip())
        else:
            out.append(line)
    return out


def screen_lines(text):
    lines = [ln.rstrip() for ln in ANSI_RE.sub("", text or "").replace("\r", "").split("\n")]
    return [ln.rstrip() for ln in strip_side_panel(lines)]


def _is_rule(s):
    return bool(SOLID_RULE_RE.match(s) or LABELED_RULE_RE.match(s) or DASH_RULE_RE.match(s))


def _meaningful_tail(lines, n):
    """빈 줄·가로줄을 뺀 마지막 n줄의 index(위→아래 순)."""
    out = []
    for i in range(len(lines) - 1, -1, -1):
        s = lines[i].strip()
        if not s or _is_rule(s):
            continue
        out.append(i)
        if len(out) >= n:
            break
    return list(reversed(out))


def _hint_index(lines, rx, tail=3):
    for i in reversed(_meaningful_tail(lines, tail)):
        s = lines[i].strip()
        joined = s + " " + lines[i + 1].strip() if i + 1 < len(lines) else s
        if rx.search(s) or rx.search(joined):
            return i
    return -1


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _menu_rows(lines, start, end):
    """번호 줄 메뉴. 커서(❯) 줄과 같은 열의 번호만, 마지막 '1.'부터. 이어지는 들여쓴 줄은 extra."""
    rows = []
    for i in range(max(0, start), min(end, len(lines))):
        m = NUM_ROW_RE.match(lines[i])
        if not m:
            continue
        rows.append({"line": i, "num": int(m.group(3)), "selected": bool(m.group(2)),
                     "col": lines[i].index(m.group(3), len(m.group(1))), "label": m.group(4).strip()})
    if not rows:
        return []
    anchor = ([r for r in rows if r["selected"]] or rows)[-1]
    rows = [r for r in rows if r["col"] == anchor["col"]]
    ones = [k for k, r in enumerate(rows) if r["num"] == 1]
    rows = rows[ones[-1]:] if ones else []
    if not rows or any(r["num"] != k + 1 for k, r in enumerate(rows)):
        return []
    for k, r in enumerate(rows):
        stop = rows[k + 1]["line"] if k + 1 < len(rows) else end
        extra = []
        r["submit"] = None
        for j in range(r["line"] + 1, min(stop, len(lines))):
            s = lines[j].strip()
            if not s or _is_rule(s):
                if extra:
                    break
                continue
            sm = SUBMIT_ROW_RE.match(s)
            if sm:
                r["submit"] = {"line": j, "selected": bool(sm.group(1))}
                break
            if _indent(lines[j]) <= r["col"]:
                break
            extra.append(s)
        r["extra"] = extra
        r["end"] = (r["submit"] or {}).get("line", r["line"] + len(extra))
        cb = CHECKBOX_RE.match(r["label"])
        r["checkbox"] = bool(cb)
        r["checked"] = bool(cb) and cb.group(1) != " "
        if cb:
            r["label"] = r["label"][cb.end():].strip()
    return rows


def _norm(s):
    return " ".join(s.split())


def _dedent_block(lines):
    lines = list(lines)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return None
    ind = min(_indent(ln) for ln in lines if ln.strip())
    return "\n".join(ln[ind:] if ln.strip() else "" for ln in lines)[:MAX_PROMPT_BODY]


def _tabs_above(lines, first_row):
    """질문 위의 탭 막대(`←  ☒ 색  ☐ 과일  ✔ Submit  →`)나 단일 질문 칩(`☐ 계절`)."""
    for i in range(first_row - 1, max(-1, first_row - 40), -1):
        s = lines[i].strip()
        if SOLID_RULE_RE.match(s):
            return None, None, -1
        if TABS_RE.match(s):
            inner = s[1:].rstrip("→").strip()
            tabs = [{"label": m.group(2).strip(), "answered": m.group(1) != "☐"}
                    for m in TAB_ITEM_RE.finditer(inner) if m.group(1) != "✔"]
            return tabs, None, i
        m = CHIP_RE.match(s)
        if m and not NUM_ROW_RE.match(lines[i]):
            return None, m.group(2).strip(), i
    return None, None, -1


def _question_text(lines, stop, first_row):
    text = []
    for i in range(first_row - 1, max(stop, first_row - 30), -1):
        s = lines[i].strip()
        if not s:
            if text:
                break
            continue
        if _is_rule(s) or TABS_RE.match(s) or CHIP_RE.match(s):
            break
        text.insert(0, s)
    return _norm(" ".join(text)) or None


def prompt_id(p):
    key = [p["kind"], p["title"], p["question"], p["body"],
           [[o["label"], o["description"], o.get("number")] for o in p["options"]],
           bool(p["multi_select"]), [t["label"] for t in (p.get("tabs") or [])]]
    raw = json.dumps(key, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _finish(kind, title, question, body, options, selected=None, multi=False, checked=None,
            free_text_index=None, tabs=None, always_index=None, reject_index=None, persist_index=None):
    """options: (label, description, 화면 번호 또는 None). 번호는 숨긴 줄(Chat about this 등)을 건너뛰어도
    화면에 찍힌 그대로라 키 계산은 index가 아니라 number로 한다."""
    p = {"kind": kind, "title": title, "question": question, "body": body,
         "options": [{"index": k, "label": o[0], "description": o[1], "number": o[2] if len(o) > 2 else None}
                     for k, o in enumerate(options)],
         "selected": selected, "multi_select": bool(multi), "checked": list(checked or []),
         "free_text_index": free_text_index, "tabs": tabs,
         "always_index": always_index, "reject_index": reject_index, "persist_index": persist_index}
    p["id"] = prompt_id(p)
    return p


def _parse_question(lines):
    h = _hint_index(lines, ASK_HINT_RE)
    if h < 0:
        return None
    rows = _menu_rows(lines, h - 64, h)
    if len(rows) < 2:
        return None
    submit = next((r["submit"] for r in rows if r["submit"]), None)
    on_submit = bool(submit and submit["selected"])
    nsel = sum(1 for r in rows if r["selected"])
    multi = any(r["checkbox"] for r in rows)
    if nsel != (0 if on_submit else 1) or (on_submit and not multi):
        return None
    # 복수 선택의 "Type something"은 체크박스 줄이라 자유 입력으로 다루지 않는다(카드에서 뺀다).
    opts = [r for r in rows if r["label"] != "Chat about this"
            and not (multi and FREE_TEXT_RE.match(r["label"]))]
    if not opts:
        return None
    tabs, chip, tabs_line = _tabs_above(lines, rows[0]["line"])
    question = _question_text(lines, tabs_line, rows[0]["line"])
    if not question:
        return None
    if tabs is not None:
        title = tabs[0]["label"] if len(tabs) == 1 else None
    else:
        title = chip
    free = next((k for k, r in enumerate(opts) if FREE_TEXT_RE.match(r["label"])), None)
    sel = next((k for k, r in enumerate(opts) if r["selected"]), None)
    return _finish("question", title, question, None,
                   [(r["label"], _norm(" ".join(r["extra"])) or None, r["num"]) for r in opts],
                   selected=sel, multi=multi, checked=[k for k, r in enumerate(opts) if r["checked"]],
                   free_text_index=free, tabs=tabs)


def _parse_submit(lines):
    tail = _meaningful_tail(lines, 4)
    head = -1
    for i in range(len(lines) - 1, max(-1, len(lines) - 80), -1):
        s = lines[i].strip()
        if s in ("Review your answers", "Ready to submit your answers?"):
            head = i
            break
    if head < 0:
        return None
    rows = _menu_rows(lines, head + 1, len(lines))
    if [r["label"] for r in rows] != ["Submit answers", "Cancel"]:
        return None
    if sum(1 for r in rows if r["selected"]) != 1:
        return None
    after = [i for i in tail if i > rows[-1]["end"]]
    if any(not ESC_HINT_RE.search(lines[i]) for i in after):
        return None
    tabs, _, _ = _tabs_above(lines, head + 1)
    body = "\n".join(ln.strip() for ln in lines[head + 1:rows[0]["line"]] if ln.strip()) or None
    return _finish("submit", None, lines[head].strip(), body, [(r["label"], None, r["num"]) for r in rows],
                   selected=next(k for k, r in enumerate(rows) if r["selected"]), tabs=tabs)


def _parse_plan(lines, plan_reader=None):
    q = -1
    for i in range(len(lines) - 1, -1, -1):
        if PLAN_Q_RE.search(lines[i]):
            q = i
            break
    if q < 0:
        return None
    rows = _menu_rows(lines, q + 1, len(lines))
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    covered = set()
    for r in rows:
        covered.update(range(r["line"], r["end"] + 1))
    plan_path = None
    for i in range(q + 1, len(lines)):
        s = lines[i].strip()
        if not s or _is_rule(s) or i in covered:
            continue
        m = PLAN_FILE_RE.search(s) if s.lower().startswith("ctrl+g") else None
        if not m:
            return None  # 메뉴 아래에 다른 글이 있으면 이미 지나간 메뉴다
        plan_path = m.group(1)
    title = None
    start = 0
    for i in range(q - 1, -1, -1):
        s = lines[i].strip()
        if s == "Ready to code?":
            title, start = s, i + 1
            break
    body = None
    if plan_path and plan_reader:
        body = plan_reader(plan_path)
    if not body:
        seg = lines[start:q]
        for k, ln in enumerate(seg):
            if ln.strip() == "Here is Claude's plan:":
                seg = seg[k + 1:]
                break
        body = _dedent_block([ln for ln in seg if not _is_rule(ln.strip())])
    free = next((k for k, r in enumerate(rows) if FREE_TEXT_RE.match(r["label"])), None)
    return _finish("plan", title, lines[q].strip(), body,
                   [(r["label"], _norm(" ".join(r["extra"])) or None, r["num"]) for r in rows],
                   selected=next(k for k, r in enumerate(rows) if r["selected"]), free_text_index=free)


def _approval_panel(lines, q):
    call = -1
    for i in range(q - 1, -1, -1):
        if CALL_RE.match(lines[i].strip()):
            call = i
            break
    rules = [i for i in range(call + 1, q) if SOLID_RULE_RE.match(lines[i].strip())]
    if not rules:
        return None, None
    rule = rules[0] if call >= 0 else rules[-1]
    if q - rule > 60:
        return None, None
    panel = [ln for ln in lines[rule + 1:q]
             if not ln.strip().startswith("Tip:") and not DASH_RULE_RE.match(ln.strip())]
    while panel and not panel[0].strip():
        panel.pop(0)
    if not panel:
        return None, None
    return panel[0].strip(), _dedent_block(panel[1:])


APPROVE_UNSAFE = ("switch to", "auto mode", "don't ask", "always")
REJECT_UNSAFE = ("don't ask", "never", "always")


def _safe_index(labels, word, unsafe):
    """정확히 word("Yes"/"No")인 항목, 없으면 word로 시작하되 영구 설정 문구가 없는 첫 항목, 없으면 None."""
    low = [_norm(lb).lower().replace("\u2019", "'") for lb in labels]
    for k, lb in enumerate(low):
        if lb == word:
            return k
    rx = re.compile(r"^%s\b" % word)
    for k, lb in enumerate(low):
        if rx.match(lb) and not any(u in lb for u in unsafe):
            return k
    return None


def approve_index(labels):
    return _safe_index(labels, "yes", APPROVE_UNSAFE)


def reject_index(labels):
    return _safe_index(labels, "no", REJECT_UNSAFE)


PERSIST_MARKS = ("don't ask again", "always allow", "this project", "from this project")


def allow_more_indices(labels):
    """(세션 한정 허용, 프로젝트 영구 허용) 선택지 index. auto mode 전환은 둘 다 아니다.
    세션: "Yes, and switch to accept edits … for this session", "Yes, allow all edits during this session".
    영구: "Yes, and don't ask again for … in <dir>", "Yes, and always allow access to <dir> from this project"."""
    session = persist = None
    for k, lb in enumerate(labels):
        low = _norm(lb).lower().replace("\u2019", "'")
        if not re.match(r"^yes\b", low) or low == "yes" or "auto mode" in low:
            continue
        if "this session" in low:
            if session is None:
                session = k
        elif persist is None and (low.startswith("yes, and") or any(m in low for m in PERSIST_MARKS)):
            persist = k
    return session, persist


def _parse_approval(lines):
    h = _hint_index(lines, ESC_HINT_RE)
    if h < 0:
        return None
    q = -1
    for i in range(h - 1, max(-1, h - 40), -1):
        if APPROVAL_Q_RE.match(lines[i].strip()):
            q = i
            break
    if q < 0:
        return None
    rows = _menu_rows(lines, q + 1, h)
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    labels = [_norm(" ".join([r["label"]] + r["extra"])) for r in rows]
    title, body = _approval_panel(lines, q)
    always, persist = allow_more_indices(labels)
    return _finish("approval", title, lines[q].strip(), body,
                   [(lb, None, r["num"]) for lb, r in zip(labels, rows)],
                   selected=next(k for k, r in enumerate(rows) if r["selected"]),
                   always_index=always, reject_index=reject_index(labels), persist_index=persist)


def _parse_confirm(lines):
    h = _hint_index(lines, CONFIRM_HINT_RE)
    if h < 0:
        return None
    end = h - 1
    while end >= 0 and not lines[end].strip():
        end -= 1
    start = end
    while start > 0 and lines[start - 1].strip() and not _is_rule(lines[start - 1].strip()):
        start -= 1
    rows = [(i, lines[i].strip()) for i in range(start, end + 1)]
    if not 2 <= len(rows) <= 9 or any(NUM_ROW_RE.match(lines[i]) for i, _ in rows):
        return None
    sel = [k for k, (_, s) in enumerate(rows) if SELECTED_MARK_RE.match(s)]
    if len(sel) != 1:
        return None
    labels = [SELECTED_MARK_RE.sub("", s).strip() for _, s in rows]
    top = start - 1
    while top >= 0 and not _is_rule(lines[top].strip()) and start - top <= 30:
        top -= 1
    panel = [ln.strip() for ln in lines[top + 1:start] if ln.strip()]
    title = panel[0].rstrip(":") if panel else None
    prose = _norm(" ".join(panel[1:]))
    m = re.search(r"(?:^|[.:!]\s+)([^.:!?]*\?)", prose)
    question = m.group(1).strip() if m else (title or "")
    body = "\n".join(panel[1:]) or None
    return _finish("confirm", title, question, body, [(lb, None) for lb in labels], selected=sel[0],
                   reject_index=reject_index(labels))


# ---- Codex CLI 메뉴. 실측: codex-cli 0.171.0, 200열(tests/fixtures/codex-*-0.171.0.txt).
# 커서는 `›`, 숫자 키가 그 항목을 바로 고르고 제출한다(승인·질문 모두). 모르는 화면은 None(카드·버튼 없음).
CODEX_APPROVAL_HINT_RE = re.compile(r"^Press enter to confirm or esc to cancel$")
CODEX_APPROVAL_Q_RE = re.compile(r"^Would you like to (.+)\?$")
CODEX_QUESTION_HINT_RE = re.compile(r"^tab to add notes \| enter to submit (?:answer|all)\b")
CODEX_QUESTION_HEAD_RE = re.compile(r"^Question (\d+)/(\d+)\b")
CODEX_SHORTCUT_RE = re.compile(r"\s+\(([a-z]|esc)\)$")
CODEX_FREE_TEXT = "None of the above"
CODEX_APPROVAL_TITLES = {"run the following command": "Run command", "make the following edits": "Edit files"}


def _codex_hint(lines, rx):
    tail = _meaningful_tail(lines, 1)
    if not tail or not rx.match(lines[tail[0]].strip()):
        return -1
    return tail[0]


def _find_above(lines, h, rx, span=40):
    for i in range(h - 1, max(-1, h - span), -1):
        if rx.match(lines[i].strip()):
            return i
    return -1


def _parse_codex_approval(lines):
    h = _codex_hint(lines, CODEX_APPROVAL_HINT_RE)
    if h < 0:
        return None
    q = _find_above(lines, h, CODEX_APPROVAL_Q_RE)
    if q < 0:
        return None
    rows = _menu_rows(lines, q + 1, h)
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    labels, shortcuts = [], []
    for r in rows:
        lb = _norm(" ".join([r["label"]] + r["extra"]))
        m = CODEX_SHORTCUT_RE.search(lb)
        labels.append(lb[:m.start()] if m else lb)
        shortcuts.append(m.group(1) if m else None)
    body = _dedent_block(lines[q + 1:rows[0]["line"]])
    question = lines[q].strip()
    title = CODEX_APPROVAL_TITLES.get(CODEX_APPROVAL_Q_RE.match(question).group(1).lower(), question)

    def yes_with(key):  # (a)=이 세션 동안 허용, (p)=규칙 파일(~/.codex/rules)에 영구 허용. 실측 0.171.0
        return next((k for k, (lb, s) in enumerate(zip(labels, shortcuts))
                     if s == key and re.match(r"^yes\b", lb.lower())), None)
    p = _finish("approval", title, question, body, [(lb, None, r["num"]) for lb, r in zip(labels, rows)],
                selected=next(k for k, r in enumerate(rows) if r["selected"]),
                always_index=yes_with("a"), reject_index=reject_index(labels), persist_index=yes_with("p"))
    p["agent"] = "codex"
    return p


def _parse_codex_question(lines):
    h = _codex_hint(lines, CODEX_QUESTION_HINT_RE)
    if h < 0:
        return None
    head = _find_above(lines, h, CODEX_QUESTION_HEAD_RE, span=64)
    if head < 0:
        return None
    rows = _menu_rows(lines, head + 1, h)
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    question = _norm(" ".join(ln.strip() for ln in lines[head + 1:rows[0]["line"]] if ln.strip()))
    if not question:
        return None
    opts = []
    for r in rows:
        parts = re.split(r"\s{2,}", r["label"], maxsplit=1)
        desc = _norm(" ".join(parts[1:] + r["extra"])) or None
        opts.append((parts[0].strip(), desc, r["num"]))
    m = CODEX_QUESTION_HEAD_RE.match(lines[head].strip())
    title = "Question %s/%s" % (m.group(1), m.group(2)) if m.group(2) != "1" else None
    free = next((k for k, o in enumerate(opts) if o[0] == CODEX_FREE_TEXT), None)
    p = _finish("question", title, question, None, opts,
                selected=next(k for k, r in enumerate(rows) if r["selected"]), free_text_index=free)
    p["agent"] = "codex"
    return p


CODEX_PLAN_HINT_RE = re.compile(r"^enter select · esc back$")
CODEX_PLAN_Q = "Implement this plan?"
CODEX_PLAN_HEAD = "• Proposed Plan"
CODEX_PLAN_WORKED_RE = re.compile(r"^Worked for .+")
CODEX_PLAN_MODE_RE = re.compile(r"\bPlan mode \(")  # 입력창 아래 줄: "Plan mode (⇧tab to cycle)"
CODEX_PLAN_SETTLE = 1.5  # 플랜 모드 턴이 끝난 뒤 메뉴를 다시 볼 때까지(초)


def _parse_codex_plan(lines):
    """플랜 모드 끝 "Implement this plan?" 메뉴(실측 0.171.0). hc는 이 화면을 blocked로 보지 않는다."""
    h = _codex_hint(lines, CODEX_PLAN_HINT_RE)
    if h < 0:
        return None
    q = _find_above(lines, h, re.compile(r"^%s$" % re.escape(CODEX_PLAN_Q)), span=8)
    if q < 0:
        return None
    rows = _menu_rows(lines, q + 1, h)
    if len(rows) != 3 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    opts = []
    for r in rows:
        parts = re.split(r"\s{2,}", r["label"], maxsplit=1)
        opts.append((parts[0].strip(), _norm(" ".join(parts[1:] + r["extra"])) or None, r["num"]))
    if not (opts[0][0].lower().startswith("yes") and opts[2][0].lower().startswith("no")):
        return None
    body = None
    for i in range(q - 1, max(-1, q - 400), -1):
        if lines[i].strip() == CODEX_PLAN_HEAD:
            seg = [ln for ln in lines[i + 1:q] if not CODEX_PLAN_WORKED_RE.match(ln.strip())]
            body = _dedent_block(seg)
            break
        if lines[i].strip().startswith("› ") and not NUM_ROW_RE.match(lines[i]):
            break  # 사용자 입력 줄을 넘어가면 이번 계획이 아니다
    p = _finish("plan", None, CODEX_PLAN_Q, body, opts,
                selected=next(k for k, r in enumerate(rows) if r["selected"]), reject_index=2)
    p["agent"] = "codex"
    return p


# ---- Gemini CLI 대화 상자. 실측: gemini-cli 0.70.0, 200열(tests/fixtures/gemini-*-0.70.0.txt).
# 메뉴는 화면 맨 끝의 ╭…╰ 상자 안에 있고 커서는 `●`, 숫자 키가 그 항목을 바로 고르고 제출한다.
# 직접 입력 줄("Enter a custom value", "Type your feedback...")은 숫자로 커서만 옮기고 입력 칸이 열린다.
# ask_user 여러 질문은 상자 안 탭 막대(`← □ Features │ ✓ DB │ ≡ Review →`, ✓ = 답한 질문. 지금 탭은 색으로만 보인다)가 있고,
# 목록은 늘 3항목(6줄) 창으로 스크롤된다(▲/▼, 질문 하나여도 4항목 이상이면). 그래서 항목 전체는 화면이 아니라 Gemini
# 기록(jsonl)에 먼저 쓰이는 ask_user 호출 인자(status "scheduled")에서 읽고, 보이는 질문 문장·탭 이름·번호 줄이 그것과
# 맞을 때만 카드로 만든다(지금 질문 = 문장이 같은 질문). 키(실측 0.70.0): 숫자 = 그 항목으로 커서 + 고르기(단일 선택은
# 고르고 다음 탭, 마지막이면 제출. 복수 선택은 토글). 복수 선택 항목은 옵션들, "All of the above"(옵션 2개 이상),
# 직접 입력, "Done"(번호 표시 없지만 숫자 키는 된다: 다음 탭/제출). 안 보이는 항목의 체크는 모르니 All → 1 → All → All
# (어느 상태에서든 전부 해제)로 비운 뒤 고를 것만 토글하고 Done. 직접 입력은 그 번호 → 붙여넣기+enter(다음 탭). 글 질문은
# 붙여넣기+enter. Review 탭은 enter 제출(안 답한 질문은 빠진 채로), esc는 질문 전체 취소(턴이 멈춘다).
# 커서가 직접 입력 줄에 있으면(숫자가 글자로 들어간다) 카드 없음. 안 보이는 직접 입력 줄에 PC에서 글을 넣었으면 그 글도
# 같이 간다(화면으로 못 본다).
GEMINI_APPROVE_FIRST = "Allow once"
GEMINI_ALWAYS = "Allow for this session"
GEMINI_EDITOR_RE = re.compile(r"external editor", re.I)
GEMINI_HEAD_RE = re.compile(r"^\?\s+(\S.*)$")
GEMINI_Q_HEAD = "Answer Questions"
GEMINI_Q_HINT_RE = re.compile(r"^Enter to select · ↑/↓ to navigate · Esc to cancel$")
GEMINI_TEXT_HINT_RE = re.compile(r"^Enter to submit · Esc to cancel$")
GEMINI_TEXT_PLACEHOLDER = "> Enter your response"
GEMINI_FREE_LABELS = ("Enter a custom value", "Type your feedback...")
GEMINI_PLAN_Q = "Ready to start implementation?"
GEMINI_PLAN_HINT_RE = re.compile(r"^Enter to select · ↑/↓ to navigate · Ctrl\+G to edit plan · Esc to cancel$")
GEMINI_TITLE_BLOCKED_RE = re.compile(r"^\s*✋")  # 터미널 제목: ✋ Action Required / ✦ Working… / ◇ Ready
GEMINI_TITLE_WORKING_RE = re.compile(r"^\s*✦")
GEMINI_ASK_KEY = "gemini:ask_user"  # parse의 reader에 이 키를 주면 답을 기다리는 ask_user 질문들(list)을 준다
GEMINI_TABS_HINT = "Enter to select · ←/→ to switch questions · Esc to cancel"
GEMINI_TABS_TEXT_HINT = "Enter to submit · Tab/Shift+Tab to switch questions · Esc to cancel"
GEMINI_REVIEW_HINT = "Enter to submit · Tab/Shift+Tab to edit answers · Esc to cancel"
GEMINI_REVIEW_HEAD = "Review your answers:"
GEMINI_REVIEW_WARN_RE = re.compile(r"^⚠ You have \d+ unanswered questions?$")
GEMINI_MULTI_NOTE = "(Select all that apply)"
GEMINI_ALL = "All of the above"
GEMINI_DONE = "Done"
GEMINI_ASK_ROW_RE = re.compile(r"^(●)?\s*(\d+)\.\s+(?:\[([ x])\]\s+)?(\S.*)$")
GEMINI_ASK_DONE_RE = re.compile(r"^(●)?\s+Done$")
GEMINI_SUBMIT_LABELS = ("Submit", "Cancel")


def _box_unwrap(line):
    """`│ 글자 │` → 글자(안쪽 한 칸 여백 제거). 상자 줄이 아니면 None. 오른쪽 테두리는 screen_lines의
    사이드 패널 자르기가 이미 지웠을 수 있어 없어도 된다."""
    s = line.rstrip()
    if not s.startswith("│"):
        return None
    s = s[1:-1] if s.endswith("│") and len(s) >= 2 else s[1:]
    return (s[1:] if s.startswith(" ") else s).rstrip()


def _last_box(lines):
    """화면 맨 끝(마지막 글자 줄)이 상자 아래 테두리면 그 상자의 안쪽 줄들, 아니면 None."""
    last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), -1)
    if last < 0:
        return None
    col = lines[last].find("╰")
    if col < 0 or lines[last][:col].strip():
        return None
    top = next((i for i in range(last - 1, max(-1, last - 400), -1)
                if len(lines[i]) > col and lines[i][col] == "╭" and not lines[i][:col].strip()), -1)
    if top < 0:
        return None
    inner = []
    for ln in lines[top + 1:last]:
        u = _box_unwrap(ln[col:])
        if u is None:
            return None
        inner.append(u)
    return inner


def _gemini_rows(inner, start=0):
    conv = [("›" + ln[1:]) if ln.startswith("●") else ln for ln in inner]
    rows = _menu_rows(conv, start, len(conv))
    if not rows or sum(1 for r in rows if r["selected"]) != 1:
        return []
    return rows


def _gemini_body(lines):
    """본문 줄: 안쪽 상자(명령·차이)는 테두리를 벗긴다."""
    out = []
    for ln in lines:
        s = ln.strip()
        if s.startswith(("╭", "╰")):
            continue
        u = _box_unwrap(ln.strip())
        out.append(u if u is not None else ln)
    return _dedent_block(out)


def _parse_gemini_approval(inner):
    rows = _gemini_rows(inner)
    if len(rows) < 2 or rows[0]["label"] != GEMINI_APPROVE_FIRST or rows[0]["num"] != 1:
        return None
    if not (rows[-1]["label"].startswith("No") and rows[-1]["label"].endswith("(esc)")):
        return None
    first = rows[0]["line"]
    q = next((i for i in range(first - 1, max(-1, first - 6), -1) if inner[i].strip().endswith("?")), -1)
    head = next((i for i in range(0, q) if GEMINI_HEAD_RE.match(inner[i].strip())), -1) if q > 0 else -1
    if q < 0 or head < 0:
        return None
    rest = GEMINI_HEAD_RE.match(inner[head].strip()).group(1)
    title = re.split(r"\s{2,}", rest, maxsplit=1)[0]
    body = _gemini_body(inner[head + 1:q]) or rest
    opts, sel = [], None
    for r in rows:
        if GEMINI_EDITOR_RE.search(r["label"]):
            continue  # 외부 편집기는 PC에서만 열린다
        if r["selected"]:
            sel = len(opts)
        lb = _norm(r["label"])
        opts.append((lb[:-len("(esc)")].rstrip() if lb.endswith("(esc)") else lb, None, r["num"]))
    lbs = [o[0] for o in opts]
    p = _finish("approval", title, inner[q].strip(), body, opts, selected=sel,
                always_index=lbs.index(GEMINI_ALWAYS) if GEMINI_ALWAYS in lbs else None,
                reject_index=next((k for k, lb in enumerate(lbs) if lb.startswith("No")), None))
    p["approve_index"] = 0  # "Allow once"(rows[0]로 확인)
    p["agent"] = "gemini"
    return p


def _gemini_meaningful(inner):
    return [i for i, ln in enumerate(inner) if ln.strip()]


def _parse_gemini_question(inner, plan_reader=None):
    idx = _gemini_meaningful(inner)
    if len(idx) < 3 or inner[idx[0]].strip() != GEMINI_Q_HEAD:
        return None
    if any(inner[i].strip() in ("▲", "▼") or inner[i].strip().startswith("←") for i in idx):
        # 여러 질문(탭)·스크롤되는 목록: 화면엔 일부만 보여 기록의 ask_user 인자와 맞춰 본다(없으면 카드 없음)
        return _parse_gemini_ask(inner, idx, plan_reader(GEMINI_ASK_KEY) if plan_reader else None)
    hint = inner[idx[-1]].strip()
    rows = _gemini_rows(inner, idx[0] + 1)
    if rows and GEMINI_Q_HINT_RE.match(hint):
        question = _norm(" ".join(inner[i].strip() for i in idx if idx[0] < i < rows[0]["line"]))
        opts = []
        for r in rows:
            opts.append((_norm(r["label"]), _norm(" ".join(r["extra"])) or None, r["num"]))
        free = next((k for k, o in enumerate(opts) if o[0] in GEMINI_FREE_LABELS), None)
        sel = next(k for k, r in enumerate(rows) if r["selected"])
    elif not rows and GEMINI_TEXT_HINT_RE.match(hint):
        ph = [i for i in idx if inner[i].strip() == GEMINI_TEXT_PLACEHOLDER]
        if len(ph) != 1:
            return None  # 이미 PC에서 입력 중
        question = _norm(" ".join(inner[i].strip() for i in idx if idx[0] < i < ph[0]))
        opts, free, sel = [(GEMINI_TEXT_PLACEHOLDER[2:], None, None)], 0, None
    else:
        return None
    if not question:
        return None
    p = _finish("question", None, question, None, opts, selected=sel, free_text_index=free)
    p["agent"] = "gemini"
    return p


def _gemini_tab_bar(s):
    """`← □ Features │ ✓ DB │ ≡ Review →` → [(답했는가, 이름)](Review 뺌) 또는 None."""
    if not (s.startswith("← ") and s.endswith(" →")):
        return None
    items = s[2:-2].split(" │ ")
    if len(items) < 3 or items[-1] != "≡ Review":
        return None
    out = []
    for it in items[:-1]:
        if len(it) < 3 or it[0] not in "□✓" or it[1] != " ":
            return None
        out.append((it[0] == "✓", it[2:]))
    return out


def _gemini_ask_questions(qs):
    """기록의 ask_user questions → [(type, 질문, 머리말, [(라벨, 설명)], 복수 선택, placeholder)] 또는 None(모르는 모양)."""
    if not isinstance(qs, list) or not qs:
        return None
    out = []
    for q in qs:
        if not isinstance(q, dict) or not isinstance(q.get("question"), str) or not isinstance(q.get("header"), str):
            return None
        t = q.get("type")
        ph = q.get("placeholder") if isinstance(q.get("placeholder"), str) and q.get("placeholder") else None
        if t == "yesno":
            opts = [("Yes", None), ("No", None)]
        elif t == "choice":
            raw = q.get("options")
            if not isinstance(raw, list) or not raw or any(
                    not isinstance(o, dict) or not isinstance(o.get("label"), str) or not o["label"].strip() for o in raw):
                return None
            opts = [(_norm(o["label"]), _norm(o["description"]) if isinstance(o.get("description"), str)
                     and o["description"].strip() else None) for o in raw]
        elif t == "text":
            opts = []
        else:
            return None
        out.append((t, _norm(q["question"]), q["header"], opts, t == "choice" and q.get("multiSelect") is True, ph))
    return out


def _parse_gemini_review(body, tabs):
    if not body or body[0] != GEMINI_REVIEW_HEAD:
        return None
    rest = body[1:]
    if rest and GEMINI_REVIEW_WARN_RE.match(rest[0]):
        rest = rest[1:]
    entries = []
    for ln in rest:
        k = len(entries)
        if k < len(tabs) and ln.startswith(tabs[k]["label"] + " → "):
            entries.append(ln)
        elif entries:
            entries[-1] += " " + ln  # 긴 답이 줄바꿈됐다
        else:
            return None
    if len(entries) != len(tabs):
        return None
    return _finish("submit", None, GEMINI_REVIEW_HEAD[:-1], "\n".join(entries),
                   [(lb, None, None) for lb in GEMINI_SUBMIT_LABELS], reject_index=1, tabs=tabs)


def _parse_gemini_ask(inner, idx, qs):
    """탭·스크롤 목록이 있는 ask_user 상자. qs: 기록의 ask_user questions(답을 기다리는 호출)."""
    qs = _gemini_ask_questions(qs)
    if not qs or len(idx) < 4:
        return None
    bar = _gemini_tab_bar(inner[idx[1]].strip())
    if bar is not None:
        if [h for _, h in bar] != [q[2] for q in qs]:
            return None
        tabs = [{"label": h, "answered": a} for a, h in bar]
        pos = 2
    elif len(qs) == 1 and not inner[idx[1]].strip().startswith("←"):
        tabs, pos = None, 1
    else:
        return None
    hint = inner[idx[-1]].strip()
    body = [inner[i] for i in idx[pos:-1]]
    if hint == GEMINI_REVIEW_HINT:
        p = _parse_gemini_review([b.strip() for b in body], tabs) if tabs else None
        if p:
            p["agent"] = "gemini"
        return p
    stop = next((k for k, b in enumerate(body) if b.strip() in ("▲", "▼", GEMINI_MULTI_NOTE)
                 or b.strip().startswith("> ") or GEMINI_ASK_ROW_RE.match(b.strip())
                 or GEMINI_ASK_DONE_RE.match(b)), len(body))
    text = _norm(" ".join(b.strip() for b in body[:stop]))
    hit = [k for k, q in enumerate(qs) if q[1] == text]
    if not text or len(hit) != 1:
        return None
    t, question, header, src, multi, ph = qs[hit[0]]
    title = header if tabs else None
    rest = body[stop:]
    if t == "text":
        want_hint = GEMINI_TABS_TEXT_HINT if tabs else "Enter to submit · Esc to cancel"
        label = ph or GEMINI_TEXT_PLACEHOLDER[2:]
        if hint != want_hint or [b.strip() for b in rest] != ["> " + label]:
            return None  # PC에서 글을 넣었다(placeholder 대신 글이 보인다)
        p = _finish("question", title, question, None, [(label, None, None)], free_text_index=0, tabs=tabs)
        p["agent"] = "gemini"
        return p
    if hint != (GEMINI_TABS_HINT if tabs else "Enter to select · ↑/↓ to navigate · Esc to cancel"):
        return None  # 직접 입력 줄에 커서(힌트가 Enter to submit으로 바뀐다)
    n = len(src)
    other = ph or GEMINI_FREE_LABELS[0]
    items = [lb for lb, _ in src] + ([GEMINI_ALL] if multi and n > 1 else []) + [other]
    total = len(items) + (1 if multi else 0)
    if total > 9:
        return None  # 두 자리 번호는 숫자 키가 1초 기다린다. ask_user가 options를 4개로 막아(0.70.0 검증) 실제로는 최대 7
    if (GEMINI_MULTI_NOTE in [b.strip() for b in rest]) != multi or (rest and rest[0].strip() == GEMINI_MULTI_NOTE) != multi:
        return None
    cursor, checked, seen, prev_row = [], [], 0, False
    for b in rest[1:] if multi else rest:
        s = b.strip()
        if s in ("▲", "▼"):
            prev_row = False
            continue
        m = GEMINI_ASK_ROW_RE.match(s)
        d = GEMINI_ASK_DONE_RE.match(b) if not m else None
        if m:
            k = int(m.group(2))
            if not 1 <= k <= len(items) or m.group(4) != items[k - 1] or (m.group(3) is not None) != multi:
                return None  # 기록과 다른 항목, PC에서 직접 입력 줄에 글을 넣었다
            if m.group(1):
                cursor.append(k)
            if multi and m.group(3) == "x" and k <= n:
                checked.append(k - 1)
            seen += 1
            prev_row = True
        elif d and multi:
            if d.group(1):
                cursor.append(total)
            prev_row = False
        elif prev_row and b.startswith(" "):
            continue  # 항목 설명 줄
        else:
            return None
    if not seen or len(cursor) != 1 or cursor[0] == len(items):
        return None  # 커서가 직접 입력 줄이면 숫자가 글자로 들어간다
    sel = cursor[0] - 1 if cursor[0] <= n else None
    opts = [(lb, desc, k + 1) for k, (lb, desc) in enumerate(src)]
    free = None
    if not multi:
        opts.append((other, None, n + 1))
        free = n
    p = _finish("question", title, question, None, opts, selected=sel, multi=multi, checked=checked,
                free_text_index=free, tabs=tabs)
    p["agent"] = "gemini"
    return p


def _pick_gemini(p, option_index):
    """Review 탭 확인 카드: Submit = enter, Cancel = esc(질문 전체 취소, 실측). 그 밖에는 기본(숫자 키)."""
    if p["kind"] != "submit":
        return None
    return [("keys", ["enter" if option_index == 0 else "esc"])]


def _multi_gemini(p, num, want):
    """복수 선택(실측 0.70.0): 숫자 = 토글. 안 보이는 항목의 체크를 모르니 옵션이 둘 이상이면 All → 1 → All(어느 상태든
    전부 체크) → All(전부 해제)로 비우고 고를 것만 숫자로 토글한 뒤 Done 번호(다음 탭, 마지막·질문 하나면 제출).
    옵션 하나면 All이 없고 항목이 다 보여 체크를 안다."""
    n = len(p["options"])
    if n > 1:
        keys = [str(n + 1), "1", str(n + 1), str(n + 1)] + [str(i + 1) for i in sorted(want)]
        done = n + 3
    else:
        keys = ["1"] if (0 in want) != (0 in p["checked"]) else []
        done = n + 2
    if done > 9:
        raise ApiError(400, "bad_option")
    return [("keys", keys + [str(done)])]


def _gemini_dialog_group(text):
    """여러 질문 상자(탭 막대)면 묶음 키(탭 이름들), 아니면 None."""
    inner = _last_box(screen_lines(text))
    idx = _gemini_meaningful(inner or [])
    if len(idx) < 2 or inner[idx[0]].strip() != GEMINI_Q_HEAD:
        return None
    bar = _gemini_tab_bar(inner[idx[1]].strip())
    return ("gemini-questions", tuple(h for _, h in bar)) if bar else None


GEMINI_ASK_TAIL = 2 * 1024 * 1024
GEMINI_TOOL_DONE = ("success", "error", "cancelled")
_gemini_ask_cache = {}  # 기록 경로 → ((크기, 시각), questions)


def read_gemini_ask(path):
    """Gemini 기록(jsonl)에서 답을 기다리는 마지막 ask_user 호출의 questions 또는 None. 실측 0.70.0: 호출은 상자가 뜰 때
    status "scheduled" 줄로 쓰이고, 답하면 같은 호출 id가 "success"(esc면 "cancelled") 줄로 다시 쓰인다."""
    try:
        st_ = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    key = (st_.st_size, st_.st_mtime_ns)
    hit = _gemini_ask_cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    try:
        data = read_regular_file(path, GEMINI_ASK_TAIL, tail=True)
    except OSError:
        return None
    calls = {}
    for ln in data.split(b"\n"):
        if b'"ask_user"' not in ln:
            continue
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        tcs = rec.get("toolCalls") if isinstance(rec, dict) else None
        for tc in tcs if isinstance(tcs, list) else []:
            if isinstance(tc, dict) and tc.get("name") == "ask_user" and isinstance(tc.get("id"), str):
                calls.pop(tc["id"], None)
                calls[tc["id"]] = (tc.get("status"), tc.get("args"))
    pending = [a for s, a in calls.values() if s not in GEMINI_TOOL_DONE]
    qs = pending[-1].get("questions") if pending and isinstance(pending[-1], dict) else None
    if len(_gemini_ask_cache) > 50:
        _gemini_ask_cache.clear()
    _gemini_ask_cache[path] = (key, qs)
    return qs


def gemini_pending_ask(info, home, runner=None):
    _, path = find_gemini_transcript(info, home, runner=runner)
    return read_gemini_ask(path) if path else None


def _parse_gemini_plan(inner):
    idx = _gemini_meaningful(inner)
    if len(idx) < 4 or inner[idx[0]].strip() != GEMINI_PLAN_Q or not GEMINI_PLAN_HINT_RE.match(inner[idx[-1]].strip()):
        return None
    rows = _gemini_rows(inner, idx[0] + 1)
    if len(rows) != 3 or not rows[0]["label"].startswith("Yes"):
        return None
    opts = [(_norm(r["label"]), _norm(" ".join(r["extra"])) or None, r["num"]) for r in rows]
    free = next((k for k, o in enumerate(opts) if o[0] in GEMINI_FREE_LABELS), None)
    p = _finish("plan", None, GEMINI_PLAN_Q, _gemini_body(inner[idx[0] + 1:rows[0]["line"]]), opts,
                selected=next(k for k, r in enumerate(rows) if r["selected"]), free_text_index=free)
    p["agent"] = "gemini"
    return p


def _parse_gemini_lines(lines, plan_reader=None):
    inner = _last_box(lines)
    if inner is None:
        return None
    return _parse_gemini_approval(inner) or _parse_gemini_question(inner, plan_reader) or _parse_gemini_plan(inner)


# ---- GitHub Copilot CLI 대화 상자. 실측: copilot 1.0.114, 200열(tests/fixtures/copilot-*-1.0.114.txt).
# 승인·폴더 신뢰·계획·autopilot 권한은 화면 맨 끝 ╭…╰ 상자(제목, 가로줄, 본문, 번호 메뉴, 힌트)다. 숫자 키가 그 항목을
# 바로 고르고 제출한다. "No, and tell Copilot…"·"Suggest changes"는 입력 항목이라 숫자는 커서만 옮기고 글자를 치면
# 라벨이 입력값으로 바뀐다(빈 enter는 무시): 숫자 → 붙여넣기+enter. esc는 거절과 함께 턴 전체를 멈춘다: 앱의 거절은
# 3번 + 정해진 문구(COPILOT_DENY_TEXT)로 보내 Copilot이 다른 방법으로 이어 가게 한다.
# ask_user 질문은 가로줄 두 개 사이 대화 상자이고 번호가 없다(숫자 키 무시): ↑/↓ + enter. "Other"로 커서를 옮기면
# 상자 아래 입력 칸이 열린다.
# 여러 칸 폼은 메시지 아래 탭 막대(`  Language   Features   Project name   Public repo?`, 지금 탭·답한 탭 표시는 글자로
# 안 보인다)가 있고 칸 제목으로 지금 탭을 안다. 카드는 지금 칸 하나. 키(실측 1.0.114): enter가 그 칸을 확정하고 다음
# 탭(마지막 탭이면 폼 전체 제출). 단일 선택은 ↑/↓ + enter, 답한 항목은 커서가 없을 때 `✓ TypeScript`. 복수 선택
# (`❯ • lint`, 체크 `✓ ci`)은 ↑/↓ + space 토글 후 enter(안 골라도 넘어가고, 질문 하나면 빈 답으로 제출된다).
# 복수 선택의 "Other"는 커서가 오면 입력 칸이 열리고 space가 글자로 들어가 카드에서 뺀다. 글 입력 칸은 붙여넣기+enter
# (빈 enter도 다음 탭). PC에서 글을 넣었거나(`❯ demo`, `Other: Rust`) 복수 선택 커서가 Other에 있으면 카드 없음.
COPILOT_HINT_RE = re.compile(r"^↑/↓ to navigate · enter to select(?: · ctrl\+e to show full plan)? · esc to cancel$")
COPILOT_APPROVAL_Q_RE = re.compile(r"^Do you (?:want to .+|trust the files in this folder)\?$")
COPILOT_ESC_SUFFIX_RE = re.compile(r"\s*\(Esc(?: to stop)?\)$")
COPILOT_REJECT_FREE = "No, and tell Copilot what to do differently"
COPILOT_REJECT_LABEL = "No"  # 서버가 승인 카드 끝에 더하는 거절 버튼(화면에는 없다, 키는 3번 + COPILOT_DENY_TEXT)
COPILOT_DENY_TEXT = "Denied from phone. Don't do this; suggest another way."
COPILOT_TRUST_TITLE = "Confirm folder trust"
COPILOT_PLAN_TITLE = "Plan Ready for Review"
COPILOT_PLAN_FREE = "Suggest changes"
COPILOT_AUTOPILOT_TITLE = "Enable autopilot mode"
COPILOT_Q_HEAD = "Copilot needs information."
COPILOT_Q_HINT_RE = re.compile(r"^(↑/↓ select · )?(space toggle · )?enter accept · (tab next · )?(shift\+tab prev · )?"
                               r"ctrl\+d decline · esc cancel$")
COPILOT_OTHER = "Other (type your answer)"
COPILOT_OTHER_RE = re.compile(r"^Other \(type your answer(?: below)?\)$")
COPILOT_OTHER_INPUT = "┃ Type your answer..."
COPILOT_CHOICE_RE = re.compile(r"^(\s*?)(❯|✓| ) (\S.*)$")  # ✓: 여러 칸 폼에서 답한 단일 선택 항목(커서가 없을 때)
COPILOT_MULTI_ROW_RE = re.compile(r"^([•✓]) (\S.*)$")


def _copilot_box(lines):
    """화면 맨 끝 메뉴 상자 → (제목, 안쪽 줄, 메뉴 줄, 라벨) 또는 None."""
    inner = _last_box(lines)
    if not inner or len(inner) < 4 or not inner[0].strip() or not SOLID_RULE_RE.match(inner[1].strip()):
        return None
    idx = [i for i, ln in enumerate(inner) if ln.strip()]
    if not COPILOT_HINT_RE.match(inner[idx[-1]].strip()):
        return None
    rows = _menu_rows(inner, 2, idx[-1])
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    labels = [COPILOT_ESC_SUFFIX_RE.sub("", _norm(" ".join([r["label"]] + r["extra"]))) for r in rows]
    return inner[0].strip(), inner, rows, labels


def _parse_copilot_box(lines):
    box = _copilot_box(lines)
    if box is None:
        return None
    title, inner, rows, labels = box
    sel = next(k for k, r in enumerate(rows) if r["selected"])
    opts = [(lb, None, r["num"]) for lb, r in zip(labels, rows)]
    first = rows[0]["line"]
    if title == COPILOT_PLAN_TITLE:
        if len(rows) != 4 or labels[-1] != COPILOT_PLAN_FREE \
                or not all(lb.startswith(("Accept plan", "Exit")) for lb in labels[:3]):
            return None  # 4번에 PC에서 글자를 치는 중이면 라벨이 입력값으로 바뀐다
        p = _finish("plan", None, COPILOT_PLAN_TITLE, _dedent_block(inner[2:first]), opts, selected=sel,
                    free_text_index=3)
    elif title == COPILOT_AUTOPILOT_TITLE:
        if len(rows) != 4 or labels[-1] != "Cancel" or not all(lb.startswith("Use ") for lb in labels[:3]):
            return None
        p = _finish("question", None, COPILOT_AUTOPILOT_TITLE, _dedent_block(inner[2:first]), opts, selected=sel)
    else:
        # 질문 줄: 메뉴 바로 위 빈 줄 사이 덩어리(긴 경로는 접힐 수 있다)
        q_end = first - 1
        while q_end > 1 and not inner[q_end].strip():
            q_end -= 1
        q_start = q_end
        while q_start > 2 and inner[q_start - 1].strip() and q_end - q_start < 4:
            q_start -= 1
        question = _norm(" ".join(ln.strip() for ln in inner[q_start:q_end + 1]))
        if not COPILOT_APPROVAL_Q_RE.match(question) or labels[0] != "Yes":
            return None
        body = _gemini_body(inner[2:q_start])
        if title == COPILOT_TRUST_TITLE:
            if labels[-1] != "No" or len(rows) != 3:
                return None
            free, reject = None, len(rows) - 1
        elif labels[-1] == COPILOT_REJECT_FREE:
            # 거절 항목은 입력 항목이라 숫자만으로는 제출되지 않는다: 이 줄은 직접 입력(지시와 함께 거절)으로 두고,
            # 앱이 입력 항목을 버튼에서 빼므로 번호 없는 거절 버튼 "No"를 끝에 더한다. 키는 3번 + 정해진 문구
            # (_pick_copilot. 라벨의 "Esc to stop"은 턴 전체를 멈춘다)
            free, reject = len(rows) - 1, len(rows)
            opts.append((COPILOT_REJECT_LABEL, None, None))
        else:
            return None  # 3번에 PC에서 글자를 치는 중(라벨이 입력값으로 바뀐다) 등
        _, persist = allow_more_indices(labels)  # "Yes, and don't ask again …"은 permissions-config.json에 영구 저장
        p = _finish("approval", title, question, body, opts, selected=sel, free_text_index=free,
                    reject_index=reject, persist_index=persist)
    p["agent"] = "copilot"
    return p


def _copilot_question_dialog(lines):
    """화면 맨 끝 가로줄 두 개 사이 질문 상자의 안쪽 줄과 "Other" 입력 칸이 열려 있는지. 아니면 None."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nz:
        return None
    k = len(nz) - 1
    other_open = False
    if lines[nz[k]].strip().startswith("╹"):
        # "Other" 입력 칸(╻▄▄ / ┃ Type your answer... / ╹▀▀). 이미 글자를 쳤으면 카드 없음
        if k < 3 or lines[nz[k - 1]].strip() != COPILOT_OTHER_INPUT or not lines[nz[k - 2]].strip().startswith("╻"):
            return None
        k -= 3
        other_open = True
    if k < 1 or not SOLID_RULE_RE.match(lines[nz[k]].strip()):
        return None
    bottom = nz[k]
    top = next((i for i in range(bottom - 1, max(-1, bottom - 120), -1) if SOLID_RULE_RE.match(lines[i].strip())), -1)
    if top < 0:
        return None
    return lines[top + 1:bottom], other_open


def _copilot_tab_bar(line):
    """여러 칸 폼의 탭 막대(`  Language   Features   Project name`, 두 칸 들여쓰기·칸 사이 공백 여럿) → 라벨 목록 또는 None."""
    if not line.startswith("  ") or line.startswith("   "):
        return None
    items = re.split(r"\s{2,}", line.strip())
    return items if len(items) >= 2 and len(set(items)) == len(items) else None


def _parse_copilot_question(lines):
    got = _copilot_question_dialog(lines)
    if got is None:
        return None
    inner, other_open = got
    idx = [i for i, ln in enumerate(inner) if ln.strip()]
    if len(idx) < 4 or inner[idx[0]].strip() != COPILOT_Q_HEAD:
        return None
    hint = COPILOT_Q_HINT_RE.match(inner[idx[-1]].strip())
    if not hint:
        return None
    choice, multi, tab_next, tab_prev = (bool(hint.group(k)) for k in (1, 2, 3, 4))
    msg = []
    j = idx[0] + 1
    while j < len(inner) and inner[j].strip():
        msg.append(inner[j].strip())
        j += 1
    # 여러 칸 폼: 메시지 아래 탭 막대(빈 줄 사이). 힌트의 tab next / shift+tab prev와 함께 있어야 한다
    tab_labels = None
    k = j
    while k < idx[-1] and not inner[k].strip():
        k += 1
    if k < idx[-1] and k + 1 < len(inner) and not inner[k + 1].strip():
        tab_labels = _copilot_tab_bar(inner[k])
        if tab_labels is not None:
            j = k + 1
    if (tab_labels is not None) != (tab_next or tab_prev):
        return None
    field = [ln for ln in inner[j:idx[-1]]]
    ms = [COPILOT_CHOICE_RE.match(ln) for ln in field]
    cur = [k for k, m in enumerate(ms) if m and m.group(2) == "❯"]
    text_in = [k for k, ln in enumerate(field) if ln.strip() == "❯"]
    checked = []
    if choice and len(cur) == 1 and not text_in:
        col = len(ms[cur[0]].group(1))
        a = b = cur[0]
        while a > 0 and ms[a - 1] and len(ms[a - 1].group(1)) == col:
            a -= 1
        while b + 1 < len(field) and ms[b + 1] and len(ms[b + 1].group(1)) == col:
            b += 1
        labels = [m.group(3).strip() for m in ms[a:b + 1]]
        sel = cur[0] - a
        if multi:
            # 복수 선택 `❯ • lint` / `  ✓ ci`, 끝 줄은 "Other". 커서가 Other에 오면 입력 칸이 열려 카드 없음
            rows = [COPILOT_MULTI_ROW_RE.match(lb) for lb in labels]
            if not all(rows) or any(m.group(2) == "✓" for m in ms[a:b + 1]) or other_open \
                    or rows[-1].group(1) != "•" or rows[-1].group(2) != COPILOT_OTHER or sel == len(rows) - 1:
                return None
            labels = [r.group(2) for r in rows[:-1]]
            checked = [k for k, r in enumerate(rows[:-1]) if r.group(1) == "✓"]
            free = None
        else:
            if any(lb.startswith(("•", "✓")) for lb in labels) or labels[-1].startswith("Other: "):
                return None  # 모르는 줄 모양, PC에서 Other에 답을 넣었다
            labels = [COPILOT_OTHER if COPILOT_OTHER_RE.match(lb) else lb for lb in labels]
            free = labels.index(COPILOT_OTHER) if COPILOT_OTHER in labels else None
            if other_open != (free is not None and sel == free):
                return None  # 입력 칸은 커서가 "Other"에 있을 때만 열린다
        if len(labels) < 2 - multi:
            return None
        head = [ln.strip() for ln in field[:a] if ln.strip()]
        t = next((k for k in range(len(head) - 1, -1, -1) if head[k].endswith(":")), None)
        if t is None:
            return None
        msg += head[:t]
        title, desc = head[t][:-1].strip(), _norm(" ".join(head[t + 1:])) or None
        opts = [(lb, None, None) for lb in labels]
    elif not choice and not multi and len(text_in) == 1 and not cur and not other_open:
        k = text_in[0]
        if k < 1 or not field[k - 1].strip().startswith("▄") or k + 1 >= len(field) \
                or not field[k + 1].strip().startswith("▀"):
            return None
        head = [ln.strip() for ln in field[:k - 1]]
        while head and not head[-1]:
            head.pop()
        para = []
        while head and head[-1]:
            para.insert(0, head.pop())
        msg += [h for h in head if h]
        if not para:
            return None
        title, desc = para[0], _norm(" ".join(para[1:])) or None
        opts, free, sel = [(title, None, None)], 0, None
    else:
        return None
    if tab_labels is not None:
        # 지금 탭은 칸 제목으로 안다. 첫 탭엔 shift+tab prev, 마지막 탭엔 tab next가 없다
        if tab_labels.count(title) != 1:
            return None
        n = tab_labels.index(title)
        if tab_prev != (n > 0) or tab_next != (n < len(tab_labels) - 1):
            return None
    question = _norm(" ".join(msg))
    if not question:
        return None
    # 지금 탭이 아닌 칸에 답했는지는 화면 글자로 안 보여 tabs는 채우지 않는다(제목이 지금 칸)
    p = _finish("question", title or None, question, desc, opts, selected=sel, multi=multi, checked=checked,
                free_text_index=free)
    p["agent"] = "copilot"
    return p


def _parse_copilot_lines(lines, plan_reader=None):
    return _parse_copilot_box(lines) or _parse_copilot_question(lines)


def _pick_copilot(p, option_index):
    """승인 카드에 서버가 더한 거절 버튼(번호 없음): 입력 항목 3번을 고르고 정해진 문구를 붙여넣기+enter(직접 입력과
    같은 키). esc는 거절과 함께 턴 전체를 멈춘다(실측 1.0.114). 그 밖에는 기본."""
    o = p["options"][option_index]
    if p["kind"] == "approval" and option_index == p.get("reject_index") and o.get("number") is None:
        return _free_text_digit(p, lambda i: p["options"][i]["number"], COPILOT_DENY_TEXT)
    return None


def _copilot_status_reject(p):
    """카드 없이(prompt_id 없이) 거절: 승인 카드에 서버가 더한 거절 버튼이 있으면 그 키 단계(3번 + 문구).
    폴더 신뢰·계획 등 다른 상자나 카드를 못 읽으면 None(예전대로 esc)."""
    if not p or p.get("agent") != "copilot" or p["kind"] != "approval":
        return None
    ri = p.get("reject_index")
    if ri is None or p["options"][ri].get("number") is not None:
        return None
    return _pick_copilot(p, ri)


def _multi_copilot(p, num, want):
    """복수 선택: 숫자 키를 무시한다. ↑/↓로 항목마다 가서 space 토글, enter 확정(다음 탭, 마지막 탭·질문 하나면 제출).
    안 골라도 enter가 넘어간다(실측 1.0.114). 커서가 Other에 가면 space가 글자로 들어가 Other는 건너뛴다(카드에 없다)."""
    cur = p.get("selected")
    if cur is None:
        raise ApiError(409, "no_cursor")
    keys = []
    for i in sorted(want.symmetric_difference(set(p["checked"]))):
        keys += nav_keys(cur, i) + ["space"]
        cur = i
    return [("keys", keys + ["enter"])]


def _copilot_overlay_card(p):
    """hc가 막힘으로 보지 않는 Copilot 상자(폴더 신뢰: idle, autopilot 권한: working). 실측 1.0.114."""
    return (p["kind"], p["title"] or p["question"]) in (("approval", COPILOT_TRUST_TITLE),
                                                        ("question", COPILOT_AUTOPILOT_TITLE))


# ---- Qwen Code 대화 상자. 실측: qwen-code 0.28.3, 200열(tests/fixtures/qwen-*-0.28.3.txt).
# 승인·계획·질문은 상자 없이 `? <도구 표시명> <요약> ←` 줄 아래에 본문, 질문 줄, 번호 메뉴(커서 승인 `›`, 질문 `❯`)가
# 그려지고 화면 끝은 `⠏ Waiting for user confirmation...`이다. 숫자 키가 그 항목을 바로 고르고 제출한다.
# "No, suggest changes (esc)"·"No, keep planning (esc)"는 esc와 같다(입력 칸 없이 턴이 끝난다).
# 질문 하나·단일 선택은 숫자 키가 고르고 제출. "Type something..."은 숫자 → 붙여넣기+enter.
# 여러 질문은 맨 위 탭 막대(`▸ Features   Deploy  Submit`, 답한 탭 뒤 ✓)가 있고 카드는 지금 탭 하나만 담는다.
# 단일 선택 탭은 숫자 키 = 고르고 다음 탭, 직접 입력도 숫자 → 붙여넣기+enter(실측). 복수 선택(`❯ [✓] 1. Auth`)은
# 숫자 키가 커서만 옮기고 space가 토글, enter가 확정(질문 하나면 제출, 여럿이면 다음 탭). 아무것도 안 고르면 enter가
# 무시된다. Submit 탭(`Ready to submit your answers?` 1 Submit answers / 2 Cancel)도 숫자는 커서만 옮겨 숫자+enter.
# Cancel은 도구를 취소하고 턴이 끝난다. 폴더 신뢰는 화면 끝 ╭…╰ 상자(Qwen이 permission "Approval needed"를 보낸다).
QWEN_WAIT_RE = re.compile(r"^\S Waiting for user confirmation\.\.\.$")
QWEN_HEAD_RE = re.compile(r"^\? (\S+)(?: (.*?))? ←$")
QWEN_ESC_SUFFIX = " (esc)"
QWEN_APPROVE_FIRST = "Yes, allow once"
QWEN_REJECT = "No, suggest changes"
QWEN_SHELL_PERSIST_RE = re.compile(r"^Always allow run .+ commands (?:in this project|for this user)$")
QWEN_EDIT_TOOLS = ("WriteFile", "Edit")
QWEN_EDIT_ALWAYS = "Yes, allow always"  # 파일 저장 없이 이 세션만 auto-accept edits로 바뀐다(실측)
QWEN_PLAN_TOOL = "ExitPlanMode"
QWEN_PLAN_Q = "Would you like to proceed?"
QWEN_PLAN_EDITOR = "o open full plan in editor"
QWEN_PLAN_LABELS = ("Yes, and auto-accept edits", "Yes, and manually approve edits", "No, keep planning")
QWEN_PLAN_RESTORE = "Yes, restore previous mode ("
QWEN_Q_TOOL = "AskUserQuestion"
QWEN_Q_SUMMARY = "Ask user 1 question"
QWEN_Q_SUMMARY_RE = re.compile(r"^Ask user (\d+) questions$")
QWEN_Q_HINT = "↑/↓: Navigate | Enter: Select | Esc: Cancel"
QWEN_Q_HINT_MULTI = "↑/↓: Navigate | Space: Toggle | Enter: Confirm | Esc: Cancel"
QWEN_Q_HINT_TAB = "↑/↓: Navigate | ←/→: Switch tabs | Enter: Select | Esc: Cancel"
QWEN_Q_HINT_TAB_MULTI = "↑/↓: Navigate | ←/→: Switch tabs | Space: Toggle | Enter: Confirm | Esc: Cancel"
QWEN_SUBMIT_HINT = "↑/↓: Navigate | ←/→: Switch tabs | Enter: Select"
QWEN_SUBMIT_Q = "Ready to submit your answers?"
QWEN_SUBMIT_HEAD = "Your answers:"
QWEN_SUBMIT_LABELS = ["Submit answers", "Cancel"]
QWEN_SUBMIT_TAB = "Submit"
QWEN_TAB_CUR = "▸ "
QWEN_TAB_DONE = " ✓"
QWEN_CHECK_ROW_RE = re.compile(r"^(\s*(?:❯\s*)?)\[([ ✓])\]\s+(\d+\.\s+)")
QWEN_FREE = "Type something..."
QWEN_TRUST_Q = "Do you trust this folder?"


def _qwen_block(lines):
    """화면 끝 대기 줄 위의 `? 도구 … ←` 블록 → (도구, 요약, 안쪽 줄) 또는 None."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nz or not QWEN_WAIT_RE.match(lines[nz[-1]].strip()):
        return None
    end = nz[-1]
    head = next((i for i in range(end - 1, max(-1, end - 400), -1) if QWEN_HEAD_RE.match(lines[i].strip())), -1)
    if head < 0:
        return None
    m = QWEN_HEAD_RE.match(lines[head].strip())
    return m.group(1), (m.group(2) or "").strip(), lines[head + 1:end]


def _qwen_menu(inner, stop=None):
    """번호 메뉴(커서 하나) → (rows, 라벨, 질문 줄 index) 또는 None. 라벨 끝 " (esc)"는 뗀다."""
    rows = _menu_rows(inner, 0, len(inner) if stop is None else stop)
    if len(rows) < 2 or sum(1 for r in rows if r["selected"]) != 1:
        return None
    q = next((i for i in range(rows[0]["line"] - 1, -1, -1) if inner[i].strip()), -1)
    if q < 0:
        return None
    labels = []
    for r in rows:
        lb = _norm(r["label"])
        labels.append(lb[:-len(QWEN_ESC_SUFFIX)] if lb.endswith(QWEN_ESC_SUFFIX) else lb)
    return rows, labels, q


def _qwen_finish(p, approve=None):
    if approve is not None:
        p["approve_index"] = approve
    p["agent"] = "qwen"
    return p


def _parse_qwen_approval(tool, summary, inner):
    menu = _qwen_menu(inner)
    if menu is None:
        return None
    rows, labels, q = menu
    question = inner[q].strip()
    if labels[0] != QWEN_APPROVE_FIRST or labels[-1] != QWEN_REJECT or not question.endswith("?"):
        return None
    always = persist = None
    if tool == "Shell":
        # 2번 <cwd>/.qwen/settings.json, 3번 $QWEN_HOME/settings.json의 permissions.allow에 영구 저장(실측)
        if len(rows) != 4 or not all(QWEN_SHELL_PERSIST_RE.match(lb) for lb in labels[1:3]):
            return None
        persist = 1
    elif tool in QWEN_EDIT_TOOLS:
        if len(rows) != 3 or labels[1] != QWEN_EDIT_ALWAYS:
            return None
        always = 1
    else:
        return None  # 캡처하지 않은 도구
    block = _dedent_block(inner[:q])
    body = "\n\n".join(x for x in (summary, block) if x) or None
    opts = [(lb, None, r["num"]) for lb, r in zip(labels, rows)]
    return _qwen_finish(_finish("approval", tool, question, body, opts,
                                selected=next(k for k, r in enumerate(rows) if r["selected"]),
                                always_index=always, reject_index=len(rows) - 1, persist_index=persist), approve=0)


def _parse_qwen_plan(inner):
    menu = _qwen_menu(inner)
    if menu is None:
        return None
    rows, labels, q = menu
    if inner[q].strip() != QWEN_PLAN_Q or len(rows) != 4 or not labels[0].startswith(QWEN_PLAN_RESTORE) \
            or tuple(labels[1:]) != QWEN_PLAN_LABELS:
        return None
    body = _dedent_block([ln for ln in inner[:q] if ln.strip() != QWEN_PLAN_EDITOR])
    opts = [(lb, None, r["num"]) for lb, r in zip(labels, rows)]
    return _qwen_finish(_finish("plan", QWEN_PLAN_TOOL, QWEN_PLAN_Q, body, opts,
                                selected=next(k for k, r in enumerate(rows) if r["selected"]), reject_index=3))


def _qwen_tabs(line, n):
    """탭 막대 `▸ Features   Deploy  Submit` / `Features ✓ ▸ Deploy  Submit` → ([{label, answered}], 지금 탭 index)
    또는 None. 질문 탭 n개 + 맨 끝 Submit이어야 한다."""
    s = line.strip().replace(" " + QWEN_TAB_CUR, "  " + QWEN_TAB_CUR)
    items = [x for x in re.split(r"\s{2,}", s) if x]
    if len(items) != n + 1:
        return None
    tabs, cur = [], None
    for k, it in enumerate(items):
        if it.startswith(QWEN_TAB_CUR):
            if cur is not None:
                return None
            cur, it = k, it[len(QWEN_TAB_CUR):]
        done = it.endswith(QWEN_TAB_DONE)
        if done:
            it = it[:-len(QWEN_TAB_DONE)]
        if not it or "▸" in it:
            return None
        tabs.append({"label": it, "answered": done})
    if cur is None or tabs[-1] != {"label": QWEN_SUBMIT_TAB, "answered": False}:
        return None
    return tabs[:-1], cur


def _parse_qwen_question(summary, inner):
    nz = [i for i, ln in enumerate(inner) if ln.strip()]
    if len(nz) < 4:
        return None
    hint = inner[nz[-1]].strip()
    m = QWEN_Q_SUMMARY_RE.match(summary)
    tabs = cur = None
    if m:
        t = _qwen_tabs(inner[nz[0]], int(m.group(1)))
        if t is None:
            return None
        tabs, cur = t
        if cur == len(tabs):
            return _parse_qwen_submit(inner, nz, tabs)
        if hint not in (QWEN_Q_HINT_TAB, QWEN_Q_HINT_TAB_MULTI):
            return None
        multi = hint == QWEN_Q_HINT_TAB_MULTI
    elif summary == QWEN_Q_SUMMARY and hint in (QWEN_Q_HINT, QWEN_Q_HINT_MULTI):
        multi = hint == QWEN_Q_HINT_MULTI
    else:
        return None
    # 복수 선택 줄 `❯ [✓] 1. Auth`를 `❯ 1. [✓] Auth`로 바꿔 공통 메뉴 읽기(체크박스는 번호 뒤)를 쓴다
    body = [QWEN_CHECK_ROW_RE.sub(r"\1\3[\2] ", ln) for ln in inner] if multi else inner
    menu = _qwen_menu(body, nz[-1])
    if menu is None:
        return None
    rows, labels, _ = menu
    if any(r["checkbox"] for r in rows) != multi or (multi and not all(r["checkbox"] for r in rows)) \
            or any(lb.startswith(">") for lb in labels):
        return None  # 힌트와 줄 모양이 다르거나, PC에서 직접 입력 칸을 연 상태(`❯ 4. > Type something...`)
    head = [body[i].strip() for i in nz if i < rows[0]["line"]]
    if tabs is not None:
        head = head[1:]  # 탭 막대
        if not head or labels[-1] != QWEN_FREE:
            return None
        title, question = None, _norm(" ".join(head))
    else:
        if len(head) < 2:
            return None
        title, question = head[0], _norm(" ".join(head[1:]))
    keep = list(range(len(rows)))
    if multi:
        # 복수 선택의 "Type something..."은 체크박스 줄이라 카드에서 뺀다(Claude와 같다). PC에서 체크했으면 모르는 상태
        if labels[-1] != QWEN_FREE or rows[-1]["checked"]:
            return None
        keep = keep[:-1]
    opts = [(labels[k], _norm(" ".join(rows[k]["extra"])) or None, rows[k]["num"]) for k in keep]
    kl = [labels[k] for k in keep]
    free = kl.index(QWEN_FREE) if QWEN_FREE in kl and not multi else None
    sel = next((j for j, k in enumerate(keep) if rows[k]["selected"]), None)
    return _qwen_finish(_finish("question", title, question, None, opts, selected=sel, multi=multi,
                                checked=[j for j, k in enumerate(keep) if rows[k]["checked"]],
                                free_text_index=free, tabs=tabs))


def _parse_qwen_submit(inner, nz, tabs):
    """여러 질문 끝 Submit 탭: "Your answers:" 요약 + "Ready to submit your answers?" 1 Submit answers / 2 Cancel."""
    if inner[nz[-1]].strip() != QWEN_SUBMIT_HINT:
        return None
    menu = _qwen_menu(inner, nz[-1])
    if menu is None:
        return None
    rows, labels, q = menu
    if labels != QWEN_SUBMIT_LABELS or inner[q].strip() != QWEN_SUBMIT_Q:
        return None
    ans = [i for i in nz if nz[0] < i < q]
    if not ans or inner[ans[0]].strip() != QWEN_SUBMIT_HEAD:
        return None
    body = "\n".join(inner[i].strip() for i in ans)
    return _qwen_finish(_finish("submit", None, QWEN_SUBMIT_Q, body, [(lb, None, r["num"]) for lb, r in zip(labels, rows)],
                                selected=next(k for k, r in enumerate(rows) if r["selected"]), tabs=tabs))


def _pick_qwen(p, option_index):
    """Submit 탭은 숫자 키가 커서만 옮긴다: 숫자 + enter(실측 0.28.3). 그 밖에는 기본(숫자 키 = 고르고 제출)."""
    if p["kind"] == "submit":
        return [("keys", [str(p["options"][option_index]["number"]), "enter"])]
    return None


def _multi_qwen(p, num, want):
    """복수 선택: 숫자 키는 커서만 옮기고 space가 토글, enter가 확정(실측 0.28.3). 하나도 안 고르면 enter가 무시된다."""
    if not want:
        raise ApiError(400, "bad_option")
    if any(num(i) > 9 for i in want.symmetric_difference(set(p["checked"]))):  # 누를 숫자 키는 한 자리만
        raise ApiError(400, "bad_option")
    keys = []
    for i in sorted(want.symmetric_difference(set(p["checked"]))):
        keys += [str(num(i)), "space"]
    return [("keys", keys + ["enter"])]


def _parse_qwen_trust(lines):
    inner = _last_box(lines)
    if inner is None:
        return None
    menu = _qwen_menu(inner)
    if menu is None:
        return None
    rows, labels, _ = menu
    nz = [i for i, ln in enumerate(inner) if ln.strip() and i < rows[0]["line"]]
    if not nz or inner[nz[0]].strip() != QWEN_TRUST_Q or len(rows) != 3 \
            or not labels[0].startswith("Trust folder") or not labels[1].startswith("Trust parent folder") \
            or labels[2] != "Don't trust":
        return None
    body = _dedent_block(inner[nz[0] + 1:rows[0]["line"]])
    opts = [(lb, None, r["num"]) for lb, r in zip(labels, rows)]
    # 1번도 $QWEN_HOME/trustedFolders.json에 저장되지만 신뢰 화면의 기본 답이다. 2번(상위 폴더)은 더 넓은 영구 허용
    return _qwen_finish(_finish("approval", None, QWEN_TRUST_Q, body, opts,
                                selected=next(k for k, r in enumerate(rows) if r["selected"]),
                                reject_index=2, persist_index=1), approve=0)


def _parse_qwen_lines(lines, plan_reader=None):
    blk = _qwen_block(lines)
    if blk is None:
        return _parse_qwen_trust(lines)
    tool, summary, inner = blk
    if tool == QWEN_PLAN_TOOL:
        return _parse_qwen_plan(inner)
    if tool == QWEN_Q_TOOL:
        return _parse_qwen_question(summary, inner)
    return _parse_qwen_approval(tool, summary, inner)


def is_qwen(info):
    """Qwen Code 터미널. hc agent·status.app("qwen-code")·`node …/qwen`, 또는 Qwen이 자기 자신을 다시 띄운
    `node --expose-gc …/@qwen-code/qwen-code/cli.js`(실측 0.28.3)."""
    if _agent_names(info) & {"qwen", "qwen-code"}:
        return True
    fg = (info or {}).get("foreground")
    argv = fg.get("argv") if isinstance(fg, dict) else None
    if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv) \
            and _binary_base(argv[0]) in SCRIPT_HOSTS:
        script = next((a for a in argv[1:] if not a.startswith("-")), "")
        return script.replace("\\", "/").endswith("/@qwen-code/qwen-code/cli.js")
    return False


# ---- OpenCode 대화 상자. 실측: opencode 1.19.6, 194열(tests/fixtures/opencode-*-1.19.6.txt).
# 승인·질문·plan_exit는 화면 맨 아래 왼쪽 막대(`┃`) 블록이다. 오른쪽 사이드바(제목·Context·경로·"• OpenCode <버전>")가
# 테두리 없이 같은 줄에 붙어 있어 마지막 줄의 "• OpenCode" 열에서 자른다(사이드바가 없는 좁은 화면은 자르지 않는다).
# OSC 7501을 안 보내고 제목은 "OC | <세션 제목>"으로 고정이라 막힘·작업 중은 화면으로만 안다.
# 승인 메뉴 `Allow once   Allow always   Reject`는 번호가 없고 숫자 키를 무시한다. ←/→(h/l)는 끝에서 반대편으로 돌고
# 지금 고른 버튼은 색으로만 보여 화면 글자로 알 수 없다. 메뉴가 뜰 때 커서는 늘 Allow once라(실측) 그 자리를 기준으로
# 한 번 허용 = enter, 계속 허용 = right enter + 2차 확인(Confirm) enter, 거절 = esc(커서 위치와 상관없다).
# "Allow always"는 메모리에만 있다("until OpenCode is restarted", 재시작 뒤 다시 물음 실측): 세션 한정.
# 2차 확인 화면(△ Always allow)의 esc는 Cancel(원래 메뉴로, 커서는 다시 Allow once), esc 두 번이면 거절(실측).
# 질문(질문 1개·단일 선택)은 번호를 누르면 바로 제출, "Type your own answer"는 번호 → 붙여넣기+enter.
# 여러 질문이거나 복수 선택이면 위에 탭 막대(`Features   License   Confirm`, 질문 하나 복수 선택도 `Langs   Confirm`)가 있고
# 카드는 지금 탭 하나만 담는다. 지금 탭·답한 탭은 색으로만 보여 화면 글자로 모른다: 질문 탭이 하나일 때만 tabs를 채우고
# 여럿이면 tabs 없음. Confirm 탭(Review)은 `<탭>: <답>`/`(not answered)` 요약이라 거기서는 답한 탭을 안다.
# 키(실측 1.19.6): 복수 선택(`1. [✓] Logging`, `enter toggle`)은 숫자 키 = 토글(커서와 상관없이), tab = 다음 탭(안 골라도
# 넘어가고 모델은 "Unanswered"를 받는다). 단일 선택 탭(`enter confirm`)은 숫자 = 고르고 다음 탭, 직접 입력은 숫자 → 붙여넣기+enter
# (입력 뒤 다음 탭). Review(`enter submit`)는 enter = 제출, esc = 질문 dismiss(턴 끝).
# 직접 입력 칸이 열렸거나 글이 들어간 상태(항목 아래 줄)는 숫자가 칸에 써지므로 카드 없음. 복수 선택 카드엔 직접 입력 없음.
# plan_exit(실험 플랜 모드)는 질문 모양 Yes/No(No는 턴 끝).
OPENCODE_SIDEBAR_RE = re.compile(r"• OpenCode \d")
OPENCODE_PERM_HEAD = "△ Permission required"
OPENCODE_ALWAYS_HEAD = "△ Always allow"
OPENCODE_PERM_LABELS = ("Allow once", "Allow always", "Reject")
OPENCODE_BUTTONS_RE = re.compile(r"^Allow once {2,}Allow always {2,}Reject {2,}(.+)$")
OPENCODE_CONFIRM_RE = re.compile(r"^Confirm {2,}Cancel {2,}(.+)$")
OPENCODE_PERM_HINT_RE = re.compile(r"^(?:ctrl\+f (?:fullscreen|minimize) {2})?⇆ select {2}enter confirm$")
OPENCODE_ALWAYS_Q_RE = re.compile(r"^This will allow .+ until OpenCode is restarted\.?$")
OPENCODE_SHELL_HEAD = "# Shell command"
OPENCODE_EDIT_HEAD_RE = re.compile(r"^→ (Edit \S.*)$")
OPENCODE_Q_HINT = "↑↓ select  enter submit  esc dismiss"
OPENCODE_FREE = "Type your own answer"
OPENCODE_Q_HINT_MULTI = "⇆ tab  ↑↓ select  enter toggle  esc dismiss"
OPENCODE_Q_HINT_TAB = "⇆ tab  ↑↓ select  enter confirm  esc dismiss"
OPENCODE_REVIEW_HINT = "⇆ tab  enter submit  esc dismiss"
OPENCODE_REVIEW_HEAD = "Review"
OPENCODE_CONFIRM_TAB = "Confirm"
OPENCODE_MULTI_SUFFIX = " (select all that apply)"
OPENCODE_NOT_ANSWERED = "(not answered)"
OPENCODE_SUBMIT_LABELS = ("Submit", "Dismiss")
OPENCODE_PLAN_Q_RE = re.compile(
    r"^Plan at \S+ is complete\. Would you like to switch to the build agent and start implementing\?$")
OPENCODE_BUSY_RE = re.compile(r"^\s*\S+\s+esc interrupt\b")  # 작업 중 맨 아래 줄 "⬝⬝⬝⬝⬝⬝⬝⬝  esc interrupt"
# 카드를 못 읽어도 막힘인 대화 상자 힌트(승인·2차 확인 "⇆ select  enter confirm", 질문·여러 질문 "… esc dismiss")
OPENCODE_DIALOG_RE = re.compile(r"⇆ select {2}enter confirm|\besc dismiss\b")
OPENCODE_ANSWER_KEYS = {"Allow once": ["enter"], "Allow always": ["right", "enter", "enter"], "Reject": ["esc"],
                        "Confirm": ["enter"], "Cancel": ["esc"], "Submit": ["enter"], "Dismiss": ["esc"]}


def _cut_cols(line, col):
    """표시 열 col부터 잘라 낸 앞부분."""
    w = 0
    for i, ch in enumerate(line):
        if w >= col:
            return line[:i]
        w += char_width(ch)
    return line


def _opencode_block(lines):
    """화면 맨 아래 `┃` 블록의 안쪽 줄(막대 뒤 글자, 사이드바는 잘라 냄). 맨 아래가 막대 블록이 아니면 None."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nz:
        return None
    last = nz[-1]
    bar = lines[last].find("┃")
    if bar < 0 or lines[last][:bar].strip():
        return None
    m = OPENCODE_SIDEBAR_RE.search(lines[last])
    cut = sum(char_width(c) for c in lines[last][:m.start()]) if m else None
    top = last
    while top > 0 and len(lines[top - 1]) > bar and lines[top - 1][bar] == "┃" and not lines[top - 1][:bar].strip():
        top -= 1
    return [(_cut_cols(ln, cut) if cut is not None else ln)[bar + 1:].rstrip() for ln in lines[top:last + 1]]


def _parse_opencode_approval(inner):
    idx = [i for i, ln in enumerate(inner) if ln.strip()]
    if len(idx) < 3:
        return None
    head, btn = inner[idx[0]].strip(), idx[-1]
    rx = {OPENCODE_PERM_HEAD: OPENCODE_BUTTONS_RE, OPENCODE_ALWAYS_HEAD: OPENCODE_CONFIRM_RE}.get(head)
    m = rx.match(inner[btn].strip()) if rx else None
    if not m or not OPENCODE_PERM_HINT_RE.match(m.group(1).strip()):
        return None
    mid = [i for i in idx if idx[0] < i < btn]
    if not mid:
        return None
    first = inner[mid[0]].strip()
    if head == OPENCODE_PERM_HEAD:
        if first == OPENCODE_SHELL_HEAD:
            title = first[2:]
        else:
            me = OPENCODE_EDIT_HEAD_RE.match(first)
            if not me:
                return None  # 캡처하지 않은 권한(웹 가져오기, 폴더 밖 접근 등)
            title = me.group(1)
        p = _finish("approval", title, OPENCODE_PERM_HEAD[2:], _dedent_block(inner[mid[0] + 1:btn]),
                    [(lb, None, None) for lb in OPENCODE_PERM_LABELS], selected=0, always_index=1, reject_index=2)
    else:
        if not OPENCODE_ALWAYS_Q_RE.match(first):
            return None
        # 거절(reject_index 없음)은 esc 두 번: 2차 확인의 esc는 Cancel(원래 메뉴)이라 한 번 더 눌러 거절한다
        p = _finish("approval", OPENCODE_ALWAYS_HEAD[2:], first, _dedent_block(inner[mid[0] + 1:btn]) or first,
                    [("Confirm", None, None), ("Cancel", None, None)], selected=0)
    p["approve_index"] = 0
    return p


def _opencode_tabs(line):
    """탭 막대 `Features   License   Confirm` → 질문 탭 라벨 목록(맨 끝 Confirm 뺌) 또는 None."""
    items = [x for x in re.split(r"\s{2,}", line.strip()) if x]
    if len(items) < 2 or items[-1] != OPENCODE_CONFIRM_TAB or OPENCODE_CONFIRM_TAB in items[:-1]:
        return None
    return items[:-1]


def _parse_opencode_review(inner, idx, labels):
    """Confirm 탭: `Review` + 탭마다 `<라벨>: <답>`(안 답하면 `(not answered)`) → 확인 카드(Submit = enter, Dismiss = esc)."""
    body = [inner[i].strip() for i in idx[1:-1]]
    if not body or body[0] != OPENCODE_REVIEW_HEAD:
        return None
    entries = []
    for ln in body[1:]:
        k = len(entries)
        if k < len(labels) and ln.startswith(labels[k] + ": "):
            entries.append(ln)
        elif entries:
            entries[-1] += " " + ln  # 긴 답이 줄바꿈됐다
        else:
            return None
    if len(entries) != len(labels):
        return None
    tabs = [{"label": lb, "answered": e[len(lb) + 2:].strip() != OPENCODE_NOT_ANSWERED} for lb, e in zip(labels, entries)]
    return _finish("submit", None, OPENCODE_REVIEW_HEAD, "\n".join(entries),
                   [(lb, None, None) for lb in OPENCODE_SUBMIT_LABELS], reject_index=1, tabs=tabs)


def _parse_opencode_question(inner):
    idx = [i for i, ln in enumerate(inner) if ln.strip()]
    if len(idx) < 3:
        return None
    hint = inner[idx[-1]].strip()
    labels_tab = None
    if hint in (OPENCODE_Q_HINT_MULTI, OPENCODE_Q_HINT_TAB, OPENCODE_REVIEW_HINT):
        labels_tab = _opencode_tabs(inner[idx[0]])
        if labels_tab is None:
            return None
        if hint == OPENCODE_REVIEW_HINT:
            return _parse_opencode_review(inner, idx, labels_tab)
        idx = idx[1:]
    elif hint != OPENCODE_Q_HINT:
        return None
    multi = hint == OPENCODE_Q_HINT_MULTI
    rows = _menu_rows(inner, idx[0], idx[-1])
    if not rows or any(r["selected"] for r in rows) or any(r["checkbox"] != multi for r in rows):
        return None
    head = [inner[i].strip() for i in idx if i < rows[0]["line"]]
    if not head:
        return None
    question = _norm(" ".join(head))
    if multi:
        if not question.endswith(OPENCODE_MULTI_SUFFIX):
            return None
        question = question[:-len(OPENCODE_MULTI_SUFFIX)].strip()
    labels = [_norm(r["label"]) for r in rows]
    # 이미 답한 단일 선택 탭에 다시 오면 고른 항목이 `MIT ✓`로 그려진다: 라벨에서 떼고 답했다는 것만 남긴다
    answered_here = not multi and any(lb.endswith(" ✓") for lb in labels)
    labels = [lb[:-2] if not multi and lb.endswith(" ✓") else lb for lb in labels]
    free = None
    if labels[-1] == OPENCODE_FREE:
        if rows[-1]["extra"] or rows[-1]["checked"]:
            return None  # PC에서 직접 입력 칸을 열었거나 글을 넣었다(칸·글이 항목 아래에 그려진다)
        free = len(rows) - 1
    elif labels_tab is not None:
        return None  # 탭 화면은 늘 직접 입력 항목이 끝에 있다(실측)
    keep = list(range(len(rows)))
    if multi:
        keep, free = keep[:-1], None  # 복수 선택의 직접 입력은 체크박스 줄이라 카드에서 뺀다(Claude와 같다)
    opts = [(labels[k], _norm(" ".join(rows[k]["extra"])) or None, rows[k]["num"]) for k in keep]
    tabs = title = None
    if labels_tab is not None and len(labels_tab) == 1:
        title, tabs = labels_tab[0], [{"label": labels_tab[0], "answered": False}]
    if labels_tab is None and OPENCODE_PLAN_Q_RE.match(question):
        if labels != ["Yes", "No"]:
            return None
        return _finish("plan", None, question, None, opts, reject_index=1)
    p = _finish("question", title, question, None, opts, multi=multi,
                checked=[j for j, k in enumerate(keep) if rows[k]["checked"]], free_text_index=free, tabs=tabs)
    if answered_here:
        p["answered_here"] = True  # prompt_id에는 안 들어간다
    return p


def _parse_opencode_lines(lines, plan_reader=None):
    inner = _opencode_block(lines)
    if inner is None:
        return None
    p = _parse_opencode_approval(inner) or _parse_opencode_question(inner)
    if p:
        p["agent"] = "opencode"
    return p


def _opencode_dialog_group(text):
    """여러 질문 상자(탭 막대 + 탭 힌트)면 탭 라벨 묶음, 아니면 None."""
    inner = _opencode_block(screen_lines(text))
    idx = [i for i, ln in enumerate(inner or []) if ln.strip()]
    if len(idx) < 2 or inner[idx[-1]].strip() not in (OPENCODE_Q_HINT_MULTI, OPENCODE_Q_HINT_TAB, OPENCODE_REVIEW_HINT):
        return None
    tabs = _opencode_tabs(inner[idx[0]])
    return tuple(tabs) if tabs else None


SGR_SEQ_RE = re.compile(r"\x1b\[([0-9;:]*)m|\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")


def _sgr_cells(line):
    """색 그림 한 줄 → (글자들, 글자마다 (글자색, 배경색, 반전)). SGR 말고 다른 제어열은 버린다."""
    fg = bg = None
    rev = False
    chars, styles = [], []
    pos = 0
    for m in list(SGR_SEQ_RE.finditer(line)) + [None]:
        end = m.start() if m else len(line)
        for ch in line[pos:end]:
            if ch >= " ":
                chars.append(ch)
                styles.append((fg, bg, rev))
        if m is None:
            break
        pos = m.end()
        if m.group(1) is None:
            continue
        ps = [int(x) if x.isdigit() else 0 for x in re.split(r"[;:]", m.group(1))]
        k = 0
        while k < len(ps):
            v = ps[k]
            if v in (38, 48) and k + 1 < len(ps):
                n = 3 if ps[k + 1] == 2 else 1
                col = tuple(ps[k + 2:k + 2 + n])
                if v == 38:
                    fg = col
                else:
                    bg = col
                k += 2 + n
                continue
            if v == 0:
                fg = bg = None
                rev = False
            elif v == 7:
                rev = True
            elif v == 27:
                rev = False
            elif v == 39:
                fg = None
            elif v == 49:
                bg = None
            elif 30 <= v <= 37 or 90 <= v <= 97:
                fg = (v,)
            elif 40 <= v <= 47 or 100 <= v <= 107:
                bg = (v,)
            k += 1
    return "".join(chars), styles


def _opencode_style_tabs(p, text, read):
    """여러 질문 탭 막대의 지금 탭·답한 탭은 색으로만 보인다(실측 1.19.6, 기본 테마): 지금 탭은 배경이 강조색,
    답한 탭은 글자색이 밝고 답 안 한 탭은 Confirm 탭과 같은 흐린 글자색. read()가 준 색 그림(hc attach)으로 카드의
    tabs·title을 채운다. id는 그대로(글자 화면으로 만든 재확인·알림 카드와 같아야 한다). 못 읽으면 그대로 둔다."""
    if not p or p["kind"] != "question" or p.get("tabs") is not None:
        return p
    labels = _opencode_dialog_group(text)
    if not labels or len(labels) < 2:
        return p
    raw = read() if callable(read) else read
    names = list(labels) + [OPENCODE_CONFIRM_TAB]
    bar = re.compile(r"(?:^|\s)" + r"\s{2,}".join("(%s)" % re.escape(x) for x in names) + r"(?=\s|$)")
    for line in (raw or "").split("\n"):
        plain, styles = _sgr_cells(line.rstrip("\r"))
        m = bar.search(plain)
        if not m:
            continue
        st = [styles[m.start(k + 1)] for k in range(len(names))]
        if any(x[2] for x in st):
            return p  # 반전으로 그린 테마: 모르는 모양
        bgs = [x[1] for x in st]
        cur = [k for k in range(len(st)) if bgs.count(bgs[k]) == 1]
        if len(cur) != 1 or cur[0] == len(labels) or st[-1][0] is None:
            return p
        muted = st[-1][0]
        c = cur[0]
        if p["multi_select"]:
            now = bool(p["checked"])
        else:
            now = bool(p.get("answered_here"))  # 답한 단일 선택 탭에 다시 오면 `MIT ✓`(파서가 라벨에서 뗀다)
        p["tabs"] = [{"label": lb, "answered": now if k == c else st[k][0] != muted} for k, lb in enumerate(labels)]
        p["title"] = labels[c]
        return p
    return p


def _pick_opencode(p, option_index):
    """승인·2차 확인 버튼(번호 없음, 커서가 돌아 화면으로 위치를 모른다): 뜰 때 자리(첫 버튼) 기준 키.
    Review 탭은 enter(제출)·esc(dismiss). 질문은 숫자 키."""
    if p["kind"] not in ("approval", "submit"):
        return None
    return [("keys", list(OPENCODE_ANSWER_KEYS[p["options"][option_index]["label"]]))]


def _multi_opencode(p, num, want):
    """복수 선택: 숫자 키 = 토글(커서와 상관없이), tab = 다음 탭(실측 1.19.6). 안 골라도 tab으로 넘어간다."""
    if any(num(i) > 9 for i in want.symmetric_difference(set(p["checked"]))):  # 누를 숫자 키는 한 자리만
        raise ApiError(400, "bad_option")
    return [("keys", [str(num(i)) for i in sorted(want.symmetric_difference(set(p["checked"])))] + ["tab"])]


def _reject_keys_opencode(p):
    return ["esc", "esc"] if p["kind"] == "approval" and p["title"] == OPENCODE_ALWAYS_HEAD[2:] else ["esc"]


# ---- Grok Build 대화 상자. 실측: grok 1.0.77, 200열(tests/fixtures/grok-*-1.0.77.txt).
# 승인·질문은 화면 끝 힌트 줄 바로 위 `┃` 줄들(왼쪽 막대)에 그려진다. 메뉴 줄은 `1 (●) Yes, proceed`(질문 직접 입력 `z`).
# 승인 힌트 `1/N:select │ … │ Esc:scrollback`의 N이 항목 수다. 항목 수·번호가 명령마다 달라(4개 또는 5개, Yes가 2번 또는 3번)
# 라벨로 맞춘다. 숫자 키가 그 항목을 바로 고르고 제출한다. Esc는 거절이 아니라 포커스를 스크롤백으로 옮긴다(그때 힌트가
# `Tab/Space:permission`으로 바뀌고 숫자 키를 무시한다: 카드 없음). always-approve 모드 항목은 $GROK_HOME/config.toml에
# 전역 영구 저장, "Always allow:"·"Never allow:"는 그 폴더 권한 파일에 영구 저장, "allow all edits during this session"만
# 세션 한정(파일 변화 없음). 계획 검토는 숫자 메뉴 없이 a 승인 / s 수정 요청(입력창으로) / q 계획 포기.
# 폴더 신뢰는 화면 가운데 y/n 글자 키.
# 여러 질문은 메뉴 아래 `[1/2] ↑/↓ navigate · ←/→ question · y copy  Enter:…`(질문 이름 탭 막대 없음): 카드는 지금 질문
# 하나(제목 "k/N"). 복수 선택은 `1 [x] Tests`(질문 하나여도). 키(실측 1.0.77): 단일 선택 질문은 숫자 = 고르고 다음 질문
# (마지막이면 전체 제출), 직접 입력은 z → 붙여넣기+enter. 복수 선택은 숫자 = 토글(커서와 상관없이), 고른 게 있으면
# enter = 다음 질문(마지막이면 제출, 힌트 Enter:next/submit · Esc:unselect), 하나도 없으면 enter가 커서 줄을 골라 버려
# → = 다음 질문(안 답한 질문은 모델에 안 간다), 마지막 질문이면 카드에서 빈 답 불가. 복수 선택의 z 줄은 카드에서 뺀다.
# hc msg는 지금 질문 문장이라 질문을 넘기면 바뀐다: dialog_group으로 같은 상자면 알림 한 번.
GROK_GUTTER = "┃"
GROK_ROW_RE = re.compile(r"^([1-9z]) (\([○●]\)|\[[ xX✓]\]) ?(.*)$")
GROK_APPROVAL_HINT_RE = re.compile(r"^1/(\d+):select │ .*│ Esc:scrollback$")
GROK_SCOPE_RE = re.compile(r"^← → narrow scope(?: · e edit pattern)?$")
GROK_EDIT_Q_RE = re.compile(r"^Allow Edit to (.+)\?$")
GROK_EDIT_STATUS_RE = re.compile(r"^◆ Running (?:Write|Edit) `")
GROK_EDIT_HEAD_RE = re.compile(r"^◆ (?:Creating|Edit) (\S.*)$")
GROK_ALWAYS_APPROVE = "Yes, and don't ask again for anything (always-approve mode)"
GROK_SESSION_EDITS = "Yes, allow all edits during this session"
GROK_REJECT = "No, reject"
GROK_REJECT_SUFFIX = " (type to add feedback)"
GROK_RULE_PREFIXES = ("Always allow: ", "Never allow: ")
GROK_EDIT_LABELS = (GROK_ALWAYS_APPROVE, GROK_SESSION_EDITS, "Yes", GROK_REJECT)
GROK_Q_HINT_RE = re.compile(r"^Tab:next answer │ Esc:(scrollback|unselect) │ Shift\+x:dismiss$")
GROK_Q_NAV_RE = re.compile(r"^(?:\[(\d+)/(\d+)\] )?↑/↓ navigate · (←/→ question · )?y copy Enter:(submit|edit|select|next)$")
GROK_FREE = "Type your answer here"
GROK_PLAN_HINT = "c:comment │ y:copy plan │ a:approve │ q:quit plan │ v:select │ Tab:prompt"
GROK_PLAN_MENU = "a approve | s request changes | c comment | y copy plan | q quit plan"
GROK_PLAN_WAIT = "◆ Waiting on plan approval"
GROK_PLAN_TOP = "╭─ plan.md"
GROK_PLAN_Q = "Review the plan"
GROK_PLAN_LINE_RE = re.compile(r"^\s*(\d+)(?: (.*))?$")
GROK_TRUST_Q = "Do you trust the contents of this directory?"
GROK_TRUST_ROW_RE = re.compile(r"^(Yes, proceed|No, quit)\s{2,}([yn])$")
GROK_FOOTER_RE = re.compile(r"^Grok Build\s+\d+\.\d+\.\d+\S*$")
# 번호 없는 항목의 글자 키(계획 검토 a/q, 폴더 신뢰 y/n). "Request changes"는 직접 입력(s → 붙여넣기)
GROK_LETTER_KEYS = {("plan", "Approve"): "a", ("plan", "Quit plan"): "q",
                    ("approval", "Yes, proceed"): "y", ("approval", "No, quit"): "n"}


def _grok_gutter(lines):
    """화면 끝 힌트 줄 바로 위의 `┃` 줄들 → (힌트(공백 정리), 안쪽 줄들, 첫 `┃` 줄 index) 또는 None.
    오른쪽 끝 스크롤 막대(█)는 뗀다."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nz:
        return None
    end = nz[-1]
    i = end - 1
    while i >= 0 and not lines[i].strip():
        i -= 1
    inner = []
    while i >= 0 and lines[i].lstrip().startswith(GROK_GUTTER):
        s = lines[i].lstrip()[1:]
        s = s[2:] if s.startswith("  ") else s.lstrip()
        inner.append(s.rstrip().rstrip("█").rstrip())
        i -= 1
    if not inner:
        return None
    inner.reverse()
    return _norm(lines[end]), inner, i + 1


def _grok_rows(inner, stop=None):
    """메뉴 줄(이어진 줄만) → [{line, key, mark, text}] 또는 None."""
    rows = []
    for k, s in enumerate(inner[:stop]):
        m = GROK_ROW_RE.match(s)
        if m:
            rows.append({"line": k, "key": m.group(1), "mark": m.group(2), "text": m.group(3)})
    if not rows or rows[-1]["line"] - rows[0]["line"] != len(rows) - 1:
        return None
    return rows


def _grok_edit_preview(lines, top, path):
    """파일 승인 위 대화 영역의 미리보기(`◆ Creating <파일>`/`◆ Edit <파일>` 아래 줄들). 승인 상자 바로 위 상태 줄
    (`◆ Running Write|Edit …`) 위의 마지막 `◆` 줄이 같은 파일일 때만. 없으면 None."""
    st = next((i for i in range(top - 1, -1, -1) if lines[i].strip()), -1)
    if st < 0 or not GROK_EDIT_STATUS_RE.match(lines[st].strip()):
        return None
    head = next((i for i in range(st - 1, -1, -1) if lines[i].strip().startswith("◆ ")), -1)
    m = GROK_EDIT_HEAD_RE.match(lines[head].strip()) if head >= 0 else None
    if not m or m.group(1).rsplit("/", 1)[-1] != path.rsplit("/", 1)[-1]:
        return None
    return _dedent_block([ln.rstrip("█").rstrip() for ln in lines[head + 1:st]])


def _parse_grok_approval(hint, inner, lines, top):
    m = GROK_APPROVAL_HINT_RE.match(hint)
    rows = _grok_rows(inner) if m else None
    if not rows:
        return None
    n = int(m.group(1))
    if len(rows) != n or [r["key"] for r in rows] != [str(k) for k in range(1, n + 1)] \
            or any(r["mark"] not in ("(○)", "(●)") for r in rows) or sum(r["mark"] == "(●)" for r in rows) != 1 \
            or any(s.strip() for s in inner[rows[-1]["line"] + 1:]):
        return None
    head = [s for s in inner[:rows[0]["line"]] if s.strip()]
    if not head or not head[0].startswith("›"):
        return None
    question = head[0][1:].strip()
    cmd, rest = [], head[1:]
    while rest and rest[0].startswith("│"):
        s = rest.pop(0)
        cmd.append(s[2:] if s.startswith("│ ") else s[1:])
    if rest and GROK_SCOPE_RE.match(_norm(rest[0])):
        rest.pop(0)
    if rest or not question:
        return None
    labels = []
    for r in rows:
        lb = _norm(r["text"])
        labels.append(lb[:-len(GROK_REJECT_SUFFIX)] if lb.endswith(GROK_REJECT_SUFFIX) else lb)
    if cmd:
        # 셸 명령(run_terminal_command): 질문은 모델이 준 description(hc status msg와 같다)
        if "Yes, proceed" not in labels or GROK_REJECT not in labels or labels[0] != GROK_ALWAYS_APPROVE \
                or any(lb not in (GROK_ALWAYS_APPROVE, "Yes, proceed", GROK_REJECT)
                       and not lb.startswith(GROK_RULE_PREFIXES) for lb in labels):
            return None
        title, body, approve, always = "Shell", "\n".join(cmd), labels.index("Yes, proceed"), None
    else:
        em = GROK_EDIT_Q_RE.match(question)
        if not em or tuple(labels) != GROK_EDIT_LABELS:
            return None  # 캡처하지 않은 승인
        path = em.group(1)
        pv = _grok_edit_preview(lines, top, path)
        title, body = "Edit", path + ("\n\n" + pv if pv else "")
        approve, always = 2, 1  # 2번 "allow all edits during this session"은 메모리만(실측: 파일 변화 없음)
    opts = [(lb, None, int(r["key"])) for lb, r in zip(labels, rows)]
    # 거절 줄은 입력 항목이다(글자를 치면 그 줄이 입력 칸이 된다): 거절 버튼은 그 번호(reject_keys),
    # 이 줄을 고르면 직접 입력으로 메모와 함께 거절(턴이 이어지고 메모가 새 사용자 메시지로 간다, 실측)
    p = _finish("approval", title, question, body, opts,
                selected=next(k for k, r in enumerate(rows) if r["mark"] == "(●)"),
                always_index=always, free_text_index=labels.index(GROK_REJECT), persist_index=0)
    p["approve_index"] = approve
    return p


def _grok_q_nav(inner):
    """질문 메뉴 아래 안내 줄 → (match, 그 줄 index) 또는 None. 여러 질문이면 `[k/N] … ←/→ question` 둘 다 있어야 한다."""
    nz = [k for k, s in enumerate(inner) if s.strip()]
    nav = GROK_Q_NAV_RE.match(_norm(inner[nz[-1]])) if nz else None
    if not nav or (nav.group(1) is None) != (nav.group(3) is None):
        return None
    if nav.group(1) is not None and not 1 <= int(nav.group(1)) <= int(nav.group(2)):
        return None
    return nav, nz


def _parse_grok_question(hint, inner):
    hm = GROK_Q_HINT_RE.match(hint)
    nv = _grok_q_nav(inner) if hm else None
    if not nv:
        return None  # 직접 입력 중에는 힌트가 다르다
    nav, nz = nv
    rows = _grok_rows(inner, nz[-1])
    if not rows:
        return None
    multi = rows[0]["mark"].startswith("[")
    if any(r["mark"].startswith("[") != multi for r in rows):
        return None
    keys = [r["key"] for r in rows]
    if keys[-1] != "z" or keys[:-1] != [str(k) for k in range(1, len(rows))] or rows[-1]["text"] != GROK_FREE \
            or any(inner[k].strip() for k in range(rows[-1]["line"] + 1, nz[-1])):
        return None  # z 줄에 입력 칸이 열린 상태(`z (●) ❯`) 등
    checked = [k for k, r in enumerate(rows[:-1]) if multi and r["mark"] != "[ ]"]
    tab, ntab, enter = nav.group(1), nav.group(2), nav.group(4)
    last = tab is None or tab == ntab
    if multi:
        if rows[-1]["mark"] != "[ ]" or len(rows) < 2:
            return None  # PC에서 z 줄을 체크했다(모르는 상태)
        # 실측: 체크가 있으면 Esc:unselect, 마지막이 아니면 체크 여부에 따라 Enter:next / Enter:select
        if (hm.group(1) == "unselect") != bool(checked) \
                or enter != ("submit" if last else ("next" if checked else "select")):
            return None
    elif hm.group(1) != "scrollback" or enter != ("select" if not last else ("edit" if len(rows) == 1 else "submit")):
        return None  # 옵션 없는 질문만 Enter:edit(커서가 이미 z 줄). 탭 중간의 옵션 없는 질문·답한 탭으로 돌아온 화면은 안 봄
    if tab is not None and len(rows) == 1:
        return None
    q = [inner[k].strip() for k in nz if k < rows[0]["line"]]
    if not q:
        return None
    opts = []
    for r in rows[:-1]:
        parts = re.split(r"\s{2,}", r["text"].strip(), maxsplit=1)
        opts.append((parts[0], parts[1] if len(parts) > 1 else None, int(r["key"])))
    free = None
    if not multi:
        opts.append((GROK_FREE, None, None))
        free = len(opts) - 1
    sel = next((k for k, r in enumerate(rows) if r["mark"] == "(●)"), None)
    p = _finish("question", None if tab is None else "%s/%s" % (tab, ntab), _norm(" ".join(q)), None, opts,
                selected=sel, multi=multi, checked=checked, free_text_index=free)
    p["last_tab"] = last  # 복수 선택 답의 확정 키(마지막 질문이면 enter가 제출)
    return p


def _grok_dialog_group(text):
    """여러 질문 상자(`[k/N] … ←/→ question`)면 묶음 키, 아니면 None. 질문 문장(hc msg)이 탭마다 바뀌어도 같은 상자다."""
    g = _grok_gutter(screen_lines(text))
    nv = _grok_q_nav(g[1]) if g else None
    if not nv or nv[0].group(1) is None:
        return None
    return ("grok-questions", int(nv[0].group(2)))


def _parse_grok_plan(lines):
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if len(nz) < 6 or _norm(lines[nz[-1]]) != GROK_PLAN_HINT:
        return None
    wait = next((i for i in reversed(nz[-20:-1]) if lines[i].strip() == GROK_PLAN_WAIT), -1)
    if wait < 0:
        return None
    above = [i for i in nz if i < wait]
    if len(above) < 4 or not lines[above[-1]].strip().startswith("╰"):
        return None
    menu, sep = above[-2], above[-3]
    if _norm(lines[menu].strip().lstrip("│").rstrip("│")) != GROK_PLAN_MENU \
            or not lines[sep].strip().startswith("│─"):
        return None
    top = next((i for i in range(sep - 1, -1, -1) if lines[i].strip().startswith(GROK_PLAN_TOP)), -1)
    if top < 0:
        return None
    out = []
    for ln in lines[top + 1:sep]:
        s = ln.strip()
        if not s.startswith("│"):
            return None
        s = s[1:].rstrip("│█ ")
        m = GROK_PLAN_LINE_RE.match(s)
        if m:
            out.append(m.group(2) or "")
        elif s.strip():
            out.append(s.strip())  # 줄 번호 없는 줄(긴 줄이 접힌 것)
    body = "\n".join(out).strip()
    if not body:
        return None
    opts = [("Approve", None, None), ("Request changes", None, None), ("Quit plan", None, None)]
    # q는 계획을 버리고 plan 모드를 끈다(실측). 실행은 안 된다. 계획을 이어 가려면 수정 요청(직접 입력)
    return _finish("plan", "plan.md", GROK_PLAN_Q, body[:MAX_PROMPT_BODY], opts, free_text_index=1, reject_index=2)


def _parse_grok_trust(lines):
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if len(nz) < 4 or not GROK_FOOTER_RE.match(lines[nz[-1]].strip()):
        return None
    r1, r2 = (GROK_TRUST_ROW_RE.match(lines[i].strip()) for i in nz[-3:-1])
    if not r1 or not r2 or (r1.group(1), r1.group(2), r2.group(1), r2.group(2)) != ("Yes, proceed", "y", "No, quit", "n"):
        return None
    q = next((i for i in reversed(nz[:-3]) if lines[i].strip() == GROK_TRUST_Q), -1)
    if q < 0 or nz.index(q) < len(nz) - 10:
        return None
    mid = [lines[i].strip() for i in nz if q < i < nz[-3]]
    if not mid:
        return None
    body = mid[0] + ("\n\n" + " ".join(mid[1:]) if mid[1:] else "")
    p = _finish("approval", None, GROK_TRUST_Q, body, [("Yes, proceed", None, None), ("No, quit", None, None)],
                reject_index=1)
    p["approve_index"] = 0  # $GROK_HOME/trusted_folders.toml에 저장되지만 신뢰 화면의 기본 답이다. n은 grok을 끝낸다
    return p


def _parse_grok_lines(lines, plan_reader=None):
    p = None
    g = _grok_gutter(lines)
    if g:
        hint, inner, top = g
        p = _parse_grok_approval(hint, inner, lines, top) or _parse_grok_question(hint, inner)
    if p is None:
        p = _parse_grok_plan(lines) or _parse_grok_trust(lines)
    if p:
        p["agent"] = "grok"
    return p


def _pick_grok(p, option_index):
    """번호 없는 항목(계획 검토 a/q, 폴더 신뢰 y/n)은 글자 키. 번호 있는 항목은 기본(숫자 키 = 고르고 제출)."""
    o = p["options"][option_index]
    if o.get("number") is not None:
        return None
    k = GROK_LETTER_KEYS.get((p["kind"], o["label"]))
    return [("keys", [k])] if k else None


def _multi_grok(p, num, want):
    """복수 선택: 숫자 키 = 토글. 고른 게 있으면 enter(다음 질문, 마지막이면 제출), 없으면 →(다음 질문).
    마지막 질문에서 빈 답은 enter가 커서 줄을 골라 제출해 버린다(실측 1.0.77): 400."""
    if any(num(i) > 9 for i in want.symmetric_difference(set(p["checked"]))):  # 누를 숫자 키는 한 자리만
        raise ApiError(400, "bad_option")
    keys = [str(num(i)) for i in sorted(want.symmetric_difference(set(p["checked"])))]
    if want:
        return [("keys", keys + ["enter"])]
    if p.get("last_tab", True):
        raise ApiError(400, "bad_option")
    return [("keys", keys + ["right"])]


def _reject_keys_grok(p):
    """승인 카드의 거절 버튼: "No, reject" 번호(숫자 키 = 고르고 제출, 턴이 끝난다. 실측). Esc는 거절이 아니다."""
    row = next((o for o in p["options"] if o["label"] == GROK_REJECT and o.get("number")), None)
    if p["kind"] != "approval" or row is None:
        raise ApiError(409, "needs_manual", prompt=p)
    return [str(row["number"])]


def _free_text_grok(p, num, text):
    """Grok(실측 1.0.77): 승인 거절 메모는 커서를 "No, reject" 줄로 옮기고 글자 하나(x)로 입력 칸을 연 뒤 지우고
    붙여넣기+enter. 계획 수정 요청은 s(입력창으로) → 붙여넣기+enter. 옵션 있는 질문은 z(입력 칸으로, 글자로 안
    들어감) → 붙여넣기+enter. 옵션 없는 질문은 커서가 이미 z 줄이라 z가 글자로 들어간다: enter(편집 시작) → 붙여넣기+enter."""
    if p["kind"] == "approval":
        keys = nav_keys(None if p.get("selected") is None else num(p["selected"]), num(p["free_text_index"]))
        if keys is None:
            raise ApiError(409, "no_cursor")
        return [("keys", keys + ["x", "backspace"]), ("text", text)]
    if p["kind"] == "plan":
        return [("keys", ["s"]), ("text", text)]
    if p["kind"] == "question":
        return [("keys", ["enter" if len(p["options"]) == 1 else "z"]), ("text", text)]
    raise ApiError(400, "no_free_text")


def is_cursor(info):
    """Cursor Agent CLI 터미널. 앞 프로그램 `~/.local/bin/cursor-agent`(node 실행 파일, 실측 2026.11.19), hc agent
    "cursor-agent", 또는 `node …/cursor-agent/versions/<버전>/index.js`. 같은 것인 `agent` 이름은 다른 CLI(Grok 등)와
    겹쳐 보지 않는다."""
    if _agent_names(info) & {"cursor-agent"}:
        return True
    fg = (info or {}).get("foreground")
    argv = fg.get("argv") if isinstance(fg, dict) else None
    if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv) \
            and _binary_base(argv[0]) in SCRIPT_HOSTS:
        script = next((a for a in argv[1:] if not a.startswith("-")), "")
        return "/cursor-agent/versions/" in script.replace("\\", "/")
    return False


# ---- Cursor Agent CLI. 실측: cursor-agent 2026.11.19-f005e9d, 200열(tests/fixtures/cursor-*-2026.11.19.txt).
# OSC 7501을 안 보내고 제목은 AI가 붙인 대화 제목으로 고정이라 막힘·작업 중은 화면으로만 안다(screen "full").
# 셸 승인(`Run this command?`)·작업 폴더 밖 파일 쓰기 승인(`Write to this file?`)·모드 전환 승인(`Switch to … mode?`)은
# 화면 맨 아래 `→ 라벨 (키)` 줄들이다. 숫자 표시가 없고 괄호 안 글자 키가 바로 고른다: y 실행, tab 허용 목록 추가
# (전역 ~/.cursor/cli-config.json permissions.allow에 영구 저장 → persist만), esc/n 거절 → "대신 할 말" 입력칸
# (붙여넣기+enter를 모델이 "Rejected: <글>"로 받는다). "Run Everything"(shift+tab)은 저장 방식을 모르고 키를 안 써 봐
# 카드에서 뺀다. 계획 승인(`Ready to build?`)은 박스 안 번호 줄이고 숫자 키가 바로 제출한다(3은 수정 입력칸, 빈 칸
# enter는 무시, esc는 메뉴로: 글 없는 거절이 없다).
# 폴더 신뢰는 `[a] Trust this workspace / [q] Quit` 박스(a 신뢰, q 종료).
# 질문 도구(AskQuestion, grok-4.7 모델에서만 뜬다)는 화면 맨 아래 `┌ … └` 박스: 제목, `Question N of M`(탭 막대 없음, 한 번에
# 한 질문), `N. 질문 (multi-select)`, `› [ ] 항목`(단일 선택도 체크칸, 커서 ›), 끝에 늘 `[ ] Other: (type to answer)`,
# 힌트 `↑/↓ option · ←/→ question · Space select · Enter next/submit · Esc to skip`. 키(실측): 숫자 무시. enter가 커서 항목을
# 고르고 다음 질문(마지막이면 제출): 단일 선택은 ↑/↓ + enter. Other는 커서 → 붙여넣기+enter. 복수 선택은 ↑/↓ + space 토글,
# tab = 다음 질문. 마지막 질문의 복수 선택은 고른 항목 위에서 enter(커서 항목을 체크한 채 제출, 실측 2026.11.28). esc 건너뛰기는
# 실측 못 해 거절 버튼 없음. PC에서 Other에 글을 넣었으면 카드 없음. 카드 답은 실제 cursor-agent로 확인(2026.11.28).
CURSOR_ROW_RE = re.compile(r"^(→\s+)?(\S.*?) \(([^()]+)\)$")
CURSOR_SHELL_Q = "Run this command?"
CURSOR_WRITE_Q = "Write to this file?"
CURSOR_SWITCH_Q_RE = re.compile(r"^Switch to (\S.*) mode\?$")
CURSOR_MENU_HINTS = ("↑/↓ to navigate • Enter to select • auto-rejects when the bar runs out",
                     "ctrl+r to review changed files")
CURSOR_RUN_EVERYTHING = "Run Everything"
CURSOR_SHELL_LABELS = (re.compile(r"^Run \(once\)$"), re.compile(r"^Add Shell\(.+\) to allowlist\?$"),
                       re.compile(r"^Run Everything$"), re.compile(r"^Skip & tell the agent what to do instead$"))
CURSOR_WRITE_LABELS = (re.compile(r"^Proceed$"), re.compile(r"^Reject & propose changes$"),
                       re.compile(r"^Add Write\(.+\) to allowlist\?$"), re.compile(r"^Run Everything$"))
CURSOR_SWITCH_LABELS = (re.compile(r"^Approve mode switch$"), re.compile(r"^Reject$"))
CURSOR_WRITE_IN_RE = re.compile(r"^in (\S.*)$")
CURSOR_PLAN_Q = "Ready to build?"
CURSOR_PLAN_HEAD = "Suggested Plan"
CURSOR_PLAN_ROW_RE = re.compile(r"^(→\s+)?([1-9])\.\s+(\S.*?) \(([^()]+)\)$")
CURSOR_PLAN_SAVED_RE = re.compile(r"^Saved to (\S.*)$")
CURSOR_PLAN_REVISE = "No, propose changes"
CURSOR_TRUST_HEAD = "⚠ Workspace Trust Required"
CURSOR_TRUST_Q = "Do you trust the contents of this directory?"
CURSOR_TRUST_ROW_RE = re.compile(r"^(▶\s+)?\[([a-z])\] (\S.*)$")
CURSOR_TRUST_HINT = "Use arrow keys to navigate, Enter to select, or press the key shown"
CURSOR_TRUST_MSG_RE = re.compile(r"^approve Workspace Trust Required$")  # 신뢰 카드의 막힘 msg(_card_status)
CURSOR_Q_HINT = "↑/↓ option · ←/→ question · Space select · Enter next/submit · Esc to skip"
CURSOR_Q_COUNT_RE = re.compile(r"^Question (\d+) of (\d+)$")
CURSOR_Q_ROW_RE = re.compile(r"^(›\s+)?\[([ x])\] (\S.*)$")
CURSOR_Q_MULTI = " (multi-select)"
CURSOR_OTHER = "Other: (type to answer)"
# 작업 중: 입력줄 오른쪽 "ctrl+c to stop", 또는 그 위 스피너 줄 "⠀⠞ Working"
CURSOR_BUSY_RE = re.compile(r"ctrl\+c to stop$|^\s*[⠀-⣿]+\s+Working\b")
# 카드를 못 읽어도 막힘: 거절 뒤 "대신 할 말"·계획 수정 입력칸, 모드 전환·신뢰 힌트, 메뉴 줄의 거절·Run Everything 키
CURSOR_DIALOG_RE = re.compile(
    r"→ Tell the agent what to do instead \(|→ Describe how to revise the plan \("
    r"|auto-rejects when the bar runs out|Use arrow keys to navigate, Enter to select, or press the key shown"
    r"|Enter next/submit · Esc to skip"
    r"|\((?:esc or n(?: or p)?|n or esc|p or Esc|shift\+tab)\)")


def _cursor_key(spec):
    """괄호 안 키 설명("y", "tab", "esc or n", "n or esc") → 보낼 키 하나(글자 우선). 모르면 None."""
    toks = [t.strip() for t in spec.split(" or ")]
    for t in toks:
        if len(t) == 1 and t.isalpha():
            return t.lower()
    return "tab" if toks == ["tab"] else None


def _cursor_body_above(lines, qi):
    """질문 줄 위, 가장 가까운 가로줄 아래의 줄들(명령·파일 미리보기)과 그 가로줄 index."""
    for r in range(qi - 1, max(-1, qi - 80), -1):
        if SOLID_RULE_RE.match(lines[r].strip()):
            return lines[r + 1:qi], r
    return None, -1


def _parse_cursor_approval(lines):
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if nz and lines[nz[-1]].strip() in CURSOR_MENU_HINTS:
        nz = nz[:-1]
    rows = []
    for i in reversed(nz):
        m = CURSOR_ROW_RE.match(lines[i].strip())
        if not m:
            break
        rows.insert(0, (i, m))
    if len(rows) < 2 or rows[-1][0] - rows[0][0] != len(rows) - 1:
        return None
    first = rows[0][0]
    qi = next((j for j in range(first - 1, max(-1, first - 6), -1)
               if lines[j].strip() in (CURSOR_SHELL_Q, CURSOR_WRITE_Q) or CURSOR_SWITCH_Q_RE.match(lines[j].strip())),
              -1)
    if qi < 0 or any(not lines[j].strip() for j in range(qi + 1, first)):
        return None
    question = lines[qi].strip()
    info = [lines[j].strip() for j in range(qi + 1, first)]
    labels = [_norm(m.group(2)) for _, m in rows]
    keys = [_cursor_key(m.group(3)) for _, m in rows]
    want = CURSOR_SHELL_LABELS if question == CURSOR_SHELL_Q else \
        CURSOR_WRITE_LABELS if question == CURSOR_WRITE_Q else CURSOR_SWITCH_LABELS
    if len(labels) != len(want) or any(not rx.match(lb) for rx, lb in zip(want, labels)):
        return None  # 캡처하지 않은 모양(항목이 다르다)
    keep = [k for k, lb in enumerate(labels) if lb != CURSOR_RUN_EVERYTHING]
    if any(keys[k] is None for k in keep):
        return None
    selected = next((n for n, k in enumerate(keep) if rows[k][1].group(1)), None)
    opts = [(labels[k], None, None) for k in keep]
    okeys = [keys[k] for k in keep]
    if question == CURSOR_SHELL_Q:
        above, _ = _cursor_body_above(lines, qi)
        cmd = _dedent_block(above or [])
        if not cmd or not cmd.startswith("$"):
            return None
        body = re.sub(r"^\$\s+", "", cmd) + ("\n\n" + "\n".join(info) if info else "")
        # 거절 줄은 입력 항목: 고르면 "대신 할 말" 입력칸이 열린다(직접 입력). 거절 버튼은 reject_keys
        p = _finish("approval", "Shell", question, body, opts, selected=selected, free_text_index=2, persist_index=1)
    elif question == CURSOR_WRITE_Q:
        m = CURSOR_WRITE_IN_RE.match(info[0]) if len(info) == 1 else None
        if not m:
            return None
        above, rule = _cursor_body_above(lines, qi)
        pv = _dedent_block(above or [])
        body = m.group(1) + ("\n\n" + pv if pv and rule >= 0 else "")
        p = _finish("approval", "Write", question, body[:MAX_PROMPT_BODY], opts, selected=selected,
                    free_text_index=1, persist_index=2)
    else:
        # 모드 전환(SwitchMode 도구): 줄어드는 바가 다 되면 자동 거절. y 승인, n 거절
        p = _finish("approval", "SwitchMode", question, " ".join(info) or question, opts, selected=selected,
                    reject_index=1)
    p["approve_index"] = 0
    p["option_keys"] = okeys
    return p


def _cursor_box(lines, bottom, side):
    """화면 맨 아래 박스(맨 끝 줄이 bottom 글자로 시작)의 안쪽 줄들. 맨 위 테두리가 화면 밖이면 보이는 데까지."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    if not nz or not lines[nz[-1]].strip().startswith(bottom):
        return None
    inner = []
    i = nz[-1] - 1
    while i >= 0 and lines[i].strip().startswith(side):
        s = lines[i].strip()[1:]
        inner.append((s[:-1] if s.endswith(side) else s).rstrip())
        i -= 1
    inner.reverse()
    return inner or None


def _parse_cursor_plan(lines):
    inner = _cursor_box(lines, "└", "│")
    if not inner:
        return None
    nz = [k for k, s in enumerate(inner) if s.strip()]
    qi = next((k for k in nz if inner[k].strip() == CURSOR_PLAN_Q), -1)
    if qi < 0:
        return None
    rows = [CURSOR_PLAN_ROW_RE.match(inner[k].strip()) for k in nz if k > qi]
    if not rows or any(m is None for m in rows) or [int(m.group(2)) for m in rows] != list(range(1, len(rows) + 1)):
        return None
    labels = [_norm(m.group(3)) for m in rows]
    if labels[-1] != CURSOR_PLAN_REVISE or not all(lb.startswith("Yes, ") for lb in labels[:-1]):
        return None
    before = [k for k in nz if k < qi]
    if len(before) < 2 or not SOLID_RULE_RE.match(inner[before[-1]].strip()):
        return None
    saved = CURSOR_PLAN_SAVED_RE.match(inner[before[-2]].strip())
    if not saved:
        return None
    head = next((k for k in nz if inner[k].strip() == CURSOR_PLAN_HEAD), -1)
    body = _dedent_block([s for s in inner[head + 1:before[-2]] if not SOLID_RULE_RE.match(s.strip())])
    if not body:
        return None
    # 숫자 키가 그 항목을 바로 제출한다(실측). 3은 "어떻게 고칠지" 입력칸을 연다(직접 입력)
    return _finish("plan", saved.group(1).rsplit("/", 1)[-1], CURSOR_PLAN_Q, body[:MAX_PROMPT_BODY],
                   [(lb, None, int(m.group(2))) for lb, m in zip(labels, rows)],
                   selected=next((k for k, m in enumerate(rows) if m.group(1)), None),
                   free_text_index=len(rows) - 1)


def _parse_cursor_trust(lines):
    inner = _cursor_box(lines, "╰", "│")
    if not inner:
        return None
    nz = [inner[k].strip() for k, s in enumerate(inner) if s.strip()]
    if len(nz) < 6 or nz[0] != CURSOR_TRUST_HEAD or nz[-1] != CURSOR_TRUST_HINT:
        return None
    r1, r2 = (CURSOR_TRUST_ROW_RE.match(s) for s in nz[-3:-1])
    if not r1 or not r2 or (r1.group(2), r1.group(3), r2.group(2), r2.group(3)) != (
            "a", "Trust this workspace", "q", "Quit"):
        return None
    if CURSOR_TRUST_Q not in nz:
        return None
    path = nz[nz.index(CURSOR_TRUST_Q) + 1:-3]
    if len(path) != 1:
        return None
    p = _finish("approval", CURSOR_TRUST_HEAD[2:], CURSOR_TRUST_Q, path[0],
                [("Trust this workspace", None, None), ("Quit", None, None)],
                selected=0 if r1.group(1) else 1 if r2.group(1) else None, reject_index=1)
    # 신뢰는 ~/.cursor/projects/<폴더>/.workspace-trusted에 저장되지만 이 화면의 기본 답이다. q는 cursor-agent를 끝낸다
    p["approve_index"] = 0
    p["option_keys"] = ["a", "q"]
    return p


def _cursor_question_box(lines):
    """질문 박스 → (제목, 질문 번호, 질문 수, 안쪽 줄들, 힌트 줄 index) 또는 None."""
    inner = _cursor_box(lines, "└", "│")
    nz = [k for k, s in enumerate(inner or []) if s.strip()]
    if len(nz) < 4 or inner[nz[-1]].strip() != CURSOR_Q_HINT:
        return None
    m = CURSOR_Q_COUNT_RE.match(inner[nz[1]].strip())
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        return None
    return inner[nz[0]].strip(), int(m.group(1)), int(m.group(2)), inner, nz


def _parse_cursor_question(lines):
    box = _cursor_question_box(lines)
    if not box:
        return None
    title, n, total, inner, nz = box
    body = nz[2:-1]
    ri = next((j for j, k in enumerate(body) if CURSOR_Q_ROW_RE.match(inner[k].strip())), None)
    if ri is None or ri == 0:
        return None
    qlines, rlines = body[:ri], body[ri:]
    if rlines[-1] - rlines[0] != len(rlines) - 1:
        return None  # 항목 사이에 다른 줄(설명 등): 캡처하지 않은 모양
    rows = [CURSOR_Q_ROW_RE.match(inner[k].strip()) for k in rlines]
    if any(r is None for r in rows):
        return None
    q = _norm(" ".join(inner[k].strip() for k in qlines))
    prefix = "%d. " % n
    if not q.startswith(prefix):
        return None
    q = q[len(prefix):]
    multi = q.endswith(CURSOR_Q_MULTI)
    if multi:
        q = q[:-len(CURSOR_Q_MULTI)].strip()
    labels = [_norm(r.group(3)) for r in rows]
    if not q or len(labels) < 2 or labels[-1] != CURSOR_OTHER or rows[-1].group(2) != " ":
        return None  # PC에서 Other에 글을 넣었다(`[x] Other: duckdb`)
    cur = [k for k, r in enumerate(rows) if r.group(1)]
    if len(cur) != 1:
        return None
    checked = [k for k, r in enumerate(rows[:-1]) if r.group(2) == "x"]
    last = n == total
    if multi:
        opts, free = [(lb, None, None) for lb in labels[:-1]], None
    else:
        if len(checked) > 1:
            return None
        # 다른 항목에 [x]가 있을 때 Other에 글을 넣으면 어느 쪽이 가는지 모른다: 직접 입력(Other)은 빈 폼에서만
        opts = [(lb, None, None) for lb in labels[:-1]] + ([] if checked else [("Other", None, None)])
        free = None if checked else len(opts) - 1
        checked = []
    p = _finish("question", "%s %d/%d" % (title, n, total) if total > 1 else title, q, None, opts,
                selected=cur[0], multi=multi, checked=checked, free_text_index=free)
    p["last_tab"] = last
    return p


def _cursor_dialog_group(text):
    """여러 질문 박스(`Question N of M`, M > 1)면 묶음 키(제목, 질문 수), 아니면 None."""
    box = _cursor_question_box(screen_lines(text))
    if not box or box[2] < 2:
        return None
    return ("cursor-questions", box[0], box[2])


def _parse_cursor_lines(lines, plan_reader=None):
    p = _parse_cursor_approval(lines) or _parse_cursor_plan(lines) or _parse_cursor_trust(lines) \
        or _parse_cursor_question(lines)
    if p:
        p["agent"] = "cursor"
    return p


def _pick_cursor(p, option_index):
    """승인·신뢰 항목은 괄호 안 글자 키(바로 고른다). 계획은 기본(숫자 키 = 고르고 제출)."""
    keys = p.get("option_keys")
    if p["kind"] != "approval" or not keys or not keys[option_index]:
        return None
    return [("keys", [keys[option_index]])]


def _reject_keys_cursor(p):
    """reject_index가 없는 카드의 거절: 승인은 거절 줄 키(n) → 빈 "대신 할 말" 칸에 enter(그냥 거절, 실측).
    계획은 글 없는 거절이 없다(3 → 빈 칸 enter는 아무 일도 없고 esc는 메뉴로 돌아온다, 실측): 앱에서 수정 글로."""
    fi = p.get("free_text_index")
    if p["kind"] != "approval" or fi is None:
        raise ApiError(409, "needs_manual", prompt=p)
    return [p["option_keys"][fi], "enter"]


def _free_text_cursor(p, num, text):
    """승인 거절 메모: 거절 줄 키(n)로 "대신 할 말" 입력칸을 연 뒤 붙여넣기+enter(모델이 "Rejected: <글>"로 받는다, 실측).
    계획 수정: 3 → 붙여넣기+enter(실측)."""
    if p["kind"] == "approval":
        return [("keys", [p["option_keys"][p["free_text_index"]]]), ("text", text)]
    if p["kind"] == "question":
        # 질문: 커서를 "Other"로 옮기면 글자가 그 칸에 들어간다. 붙여넣기+enter가 다음 질문(마지막이면 제출, 실측)
        keys = nav_keys(p.get("selected"), p["free_text_index"])
        if keys is None:
            raise ApiError(409, "no_cursor")
        return ([("keys", keys)] if keys else []) + [("text", text)]
    return _free_text_digit(p, num, text)


def _multi_cursor(p, num, want):
    """복수 선택: 숫자 키 무시. ↑/↓로 항목마다 가서 space 토글(실측). 확정은 마지막 질문이 아니면 tab(다음 질문),
    마지막 질문이면 enter(제출). enter는 커서 항목을 체크(토글 아님)한 채 제출한다(실측 2026.11.28: 체크된 항목 위면
    그대로, 안 된 항목 위면 추가): 마지막 질문은 고른 항목 위로 커서를 옮긴 뒤 enter, 빈 답은 400."""
    cur = p.get("selected")
    if cur is None:
        raise ApiError(409, "no_cursor")
    last = p.get("last_tab", True)
    if last and not want:
        raise ApiError(400, "bad_option")
    keys = []
    for i in sorted(want.symmetric_difference(set(p["checked"]))):
        keys += nav_keys(cur, i) + ["space"]
        cur = i
    if not last:
        return [("keys", keys + ["tab"])]
    if cur not in want:
        dest = min(want, key=lambda i: (abs(i - cur), i))
        keys += nav_keys(cur, dest)
    return [("keys", keys + ["enter"])]


def _cursor_status_approve(p):
    """카드 없이(prompt_id 없이) 승인: 지금 화면 카드의 승인 키. 카드를 못 읽으면 None(앱에서 직접)."""
    if not p or p["kind"] != "approval" or p.get("approve_index") is None:
        return None
    return [p["option_keys"][p["approve_index"]]]


def _cursor_status_reject(p):
    if not p or p["kind"] != "approval":
        return None
    if p.get("reject_index") is not None:
        return [s for _, v in answer_steps(p, option_index=p["reject_index"]) for s in v]
    try:
        return _reject_keys_cursor(p)
    except ApiError:
        return None


# ---- Amp CLI. 실측: amp 0.0.1795233642-g42d75f, 200열(tests/fixtures/amp-*-0.0.1795233642.txt).
# OSC 7501로 막힘을 보내지만 kind가 없다: 승인·질문 모두 {"msg": "Input needed", "state": "blocked"}. 종류는 화면 상자
# 제목으로 가른다. 대화 상자는 입력 상자 위 `╭─ 제목 ─╮` 상자이고 아래 테두리에 힌트가 있다(그 아래 "Up next (N)" 요약
# 줄과 입력 상자만 올 수 있다). 메뉴에 번호가 없고 숫자 키는 아무것도 안 한다: 커서(‣, 늘 0에서 시작) ↓/↑ + enter.
# 승인: Allow Once / Reject with feedback(입력칸 "Tell Amp what to do differently") / Allow All for This Session(메모리만,
# 파일 변화 없음) / Allow All for Every Session(settings.json에 "amp.dangerouslyAllowAll": true를 써서 모든 도구가 영구
# 무승인이 된다: 카드에서 뺀다). Esc는 거절(도구 결과가 거절이 되고 모델이 이어 간다). 셸(`Bash:`)·패치(`Apply Patch:`)만
# 캡처했다. 질문(ask_user_choice `Choose an option`)은 단일 선택, 직접 입력 없음, Esc는 고르지 않고 닫기. 계획 모드 없음.
AMP_DIALOG_HINT_RE = re.compile(r"^╰─+ (↑/↓/j/k move · Enter select(?: · Ctrl\+E/Ctrl\+Y scroll)? · Esc cancel) ─╯$")
AMP_TOP_RE = re.compile(r"^╭─ (\S.*?) ─+╮?$")
AMP_UP_NEXT_RE = re.compile(r"^  (?:Up next \(\d+\)|\d+\. \S.*)$")
AMP_SCROLLBAR_RE = re.compile(r"\s+[▀-▟]$")
AMP_APPROVAL_HEAD = "Approval Required"
AMP_QUESTION_HEAD = "Choose an option"
AMP_APPROVAL_TOOLS = {"Bash:": "Bash", "Apply Patch:": "Apply Patch"}
AMP_RULE_RE = re.compile(r"^Matches (?:built-in|user) permissions rule \d+: ")
AMP_APPROVAL_LABELS = ("Allow Once", "Reject with feedback", "Allow All for This Session",
                       "Allow All for Every Session")
AMP_ROW_RE = re.compile(r"^(‣| ) (\S.*)$")
AMP_FEEDBACK_WAIT = 0.5  # 피드백 입력칸이 그려지는 시간(실측 0.1~0.2초)


def _amp_dialog(lines):
    """화면 끝의 활성 Amp 대화 상자 → (제목, 안쪽 줄들). 아래 테두리 힌트 뒤에 "Up next" 요약 줄과 입력 상자(╭│╰ 줄)만
    있어야 한다(대화가 그 아래로 이어지면 지난 상자다). 없으면 None."""
    nz = [i for i, ln in enumerate(lines) if ln.strip()]
    bottom = None
    for i in reversed(nz):
        s = lines[i]
        if AMP_DIALOG_HINT_RE.match(s):
            bottom = i
            break
        if not (s.startswith(("╭", "│", "╰")) or AMP_UP_NEXT_RE.match(s)):
            return None
    if bottom is None:
        return None
    after = [lines[i] for i in nz if i > bottom]
    if not after or not after[-1].startswith("╰") or AMP_DIALOG_HINT_RE.match(after[-1]):
        return None  # 입력 상자가 화면 맨 아래에 있어야 한다
    top = next((i for i in range(bottom - 1, max(-1, bottom - 400), -1) if lines[i].startswith("╭")), -1)
    m = AMP_TOP_RE.match(lines[top]) if top >= 0 else None
    if not m:
        return None
    inner = []
    for ln in lines[top + 1:bottom]:
        u = _box_unwrap(ln)
        if u is None:
            return None
        inner.append(AMP_SCROLLBAR_RE.sub("", u).rstrip())
    return m.group(1), inner


def _amp_rows(inner):
    """메뉴 줄(`‣ 라벨` / `  라벨`)은 상자 안 마지막 글자 줄들이다. → (첫 메뉴 줄 index, 라벨들, 커서 index)."""
    idx = [i for i, ln in enumerate(inner) if ln.strip()]
    rows = []
    for i in reversed(idx):
        m = AMP_ROW_RE.match(inner[i])
        if not m or (rows and i != rows[0][0] - 1):
            break
        rows.insert(0, (i, m.group(1) == "‣", m.group(2).strip()))
    if not rows or sum(1 for r in rows if r[1]) != 1:
        return None
    return rows[0][0], [r[2] for r in rows], next(k for k, r in enumerate(rows) if r[1])


def _parse_amp_approval(inner):
    got = _amp_rows(inner)
    if not got:
        return None
    first, labels, cur = got
    if tuple(labels) != AMP_APPROVAL_LABELS:
        return None
    head = [i for i in range(first) if inner[i].strip()]
    if not head or inner[head[0]].strip() not in AMP_APPROVAL_TOOLS:
        return None  # 캡처하지 않은 도구(create_file·edit_file 등)
    title = AMP_APPROVAL_TOOLS[inner[head[0]].strip()]
    body = [ln for ln in inner[head[0] + 1:first] if not AMP_RULE_RE.match(ln.strip())]
    lead = next((k for k, ln in enumerate(body) if ln.strip()), None)
    if lead is not None and body[lead].strip() == "Patchtext:":
        body = body[lead + 1:]  # 패치 원문 위 인자 이름 줄
    body = _dedent_block(body)
    if not body:
        return None
    # "Allow All for Every Session"은 전역 영구 무승인 스위치라 카드에서 뺀다(마지막 줄이라 앞 항목의 커서 이동은 같다)
    p = _finish("approval", title, AMP_APPROVAL_HEAD, body, [(lb, None, None) for lb in labels[:3]],
                selected=cur if cur < 3 else None, free_text_index=1, always_index=2)
    p["approve_index"] = 0
    return p


def _parse_amp_question(inner):
    got = _amp_rows(inner)
    if not got:
        return None
    first, labels, cur = got
    head = [inner[i].strip() for i in range(first) if inner[i].strip()]
    if not head:
        return None
    return _finish("question", None, _norm(" ".join(head)), None, [(lb, None, None) for lb in labels], selected=cur)


def _parse_amp_lines(lines, plan_reader=None):
    got = _amp_dialog(lines)
    if not got:
        return None
    title, inner = got
    p = (_parse_amp_approval(inner) if title == AMP_APPROVAL_HEAD
         else _parse_amp_question(inner) if title == AMP_QUESTION_HEAD else None)
    if p:
        p["agent"] = "amp"
    return p


def _free_text_amp(p, num, text):
    """승인 거절 메모: 커서를 "Reject with feedback"으로 옮겨 enter(입력칸이 열린다) → 칸이 그려질 때까지 잠깐 →
    붙여넣기+enter(실측: 도구 결과가 "Tool rejected by plugin: <글>". 바로 붙여넣으면 글이 사라지고 빈 거절이 된다)."""
    if p["kind"] != "approval":
        raise ApiError(400, "no_free_text")
    keys = nav_keys(None if p.get("selected") is None else num(p["selected"]), num(p["free_text_index"]))
    if keys is None:
        raise ApiError(409, "no_cursor")
    return [("keys", keys + ["enter"]), ("wait", AMP_FEEDBACK_WAIT), ("text", text)]


def _amp_status_approve(p):
    """카드 없이(prompt_id 없이) 승인: 지금 화면 승인 카드의 Allow Once로 커서 이동 + enter. 카드가 없으면 None."""
    if not p or p["kind"] != "approval":
        return None
    try:
        return [s for _, v in answer_steps(p, option_index=p["approve_index"]) for s in v]
    except ApiError:
        return None


def _amp_status_reject(p):
    """카드 없이 거절: 승인·질문 카드가 보이면 esc(승인은 거절, 질문은 고르지 않고 닫기). 피드백 입력칸 등 카드가
    없으면 None(그 칸의 esc는 입력 취소라 거절이 아니다)."""
    return ["esc"] if p and p["kind"] in ("approval", "question") else None


def _parse_codex_lines(lines, plan_reader=None):
    return _parse_codex_approval(lines) or _parse_codex_question(lines) or _parse_codex_plan(lines)


def parse_codex_prompt(screen_text):
    return _parse_codex_lines(screen_lines(screen_text))


def _parse_claude_lines(lines, plan_reader=None):
    for fn in (_parse_question, _parse_submit, _parse_approval, _parse_confirm):
        p = fn(lines)
        if p:
            return p
    return _parse_plan(lines, plan_reader)


def parse_prompt(screen_text, plan_reader=None, agent=None):
    """화면 글자 → 활성 메뉴 카드(dict) 또는 None. plan_reader(path)는 계획 파일 본문을 준다.
    agent(AGENTS 키)의 파서로 읽는다. 없거나 모르면 Claude Code 화면으로 읽는다."""
    return agent_spec(agent)["parse"](screen_lines(screen_text), plan_reader)


def make_plan_reader(home):
    """`~/.claude/plans/<이름>.md`만 읽는다(심볼릭 링크·일반 파일 아님은 거부, 12000자 상한)."""
    base = os.path.join(home, ".claude", "plans")

    def read(path):
        if not isinstance(path, str) or not PLAN_FILE_RE.fullmatch(path):
            return None
        name = path.rsplit("/", 1)[-1]
        try:
            data = read_regular_file(os.path.join(base, name), MAX_PROMPT_BODY * 4)
        except OSError:
            return None
        text = data.decode("utf-8", "replace").strip()
        return text[:MAX_PROMPT_BODY] or None
    return read


def is_reparse_point(path):
    """Windows 심볼릭 링크·정션 등(FILE_ATTRIBUTE_REPARSE_POINT). 없는 경로는 False."""
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def read_regular_file(path, max_bytes, tail=False):
    """O_NOFOLLOW로 열고 일반 파일만. tail이면 끝 max_bytes. 반환 bytes(잘렸으면 tail 모드에서 첫 줄 버림)."""
    if IS_WINDOWS and is_reparse_point(path):  # Windows에는 O_NOFOLLOW가 없다: 심볼릭 링크·정션은 미리 거른다
        raise OSError("reparse point")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0))
    try:
        st_ = os.fstat(fd)
        if not stat.S_ISREG(st_.st_mode):
            raise OSError("not a regular file")
        size = st_.st_size
        cut = False
        if tail and size > max_bytes:
            os.lseek(fd, size - max_bytes, os.SEEK_SET)
            cut = True
        chunks = []
        left = max_bytes
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if cut:
        nl = data.find(b"\n")
        data = data[nl + 1:] if nl >= 0 else b""
    return data


def nav_keys(cur, target):
    if cur is None:
        return None
    d = target - cur
    return (["down"] * d if d > 0 else ["up"] * (-d))


def _free_text_digit(p, num, text):
    """자유 입력 줄 번호를 눌러 커서를 옮긴 뒤 붙여넣기+enter(Claude 실측 2.1.329)."""
    fi = p["free_text_index"]
    if num(fi) > 9:
        raise ApiError(400, "bad_option")
    return [("keys", [str(num(fi))]), ("text", text)]


def _free_text_codex(p, num, text):
    """Codex: 숫자는 그 항목으로 바로 제출한다. 커서를 "None of the above"로 옮기고 tab으로 메모 칸을 연 뒤
    붙여넣기+enter(실측 0.171.0: 답 "None of the above" + 메모가 간다)."""
    cur = p.get("selected")
    keys = nav_keys(None if cur is None else num(cur), num(p["free_text_index"]))
    if keys is None:
        raise ApiError(409, "no_cursor")
    return [("keys", keys + ["tab"]), ("text", text)]


def _free_text_gemini(p, num, text):
    """Gemini: 입력만 받는 질문(번호 없음)은 바로 붙여넣기+enter, 그 밖에는 Claude처럼 번호 → 붙여넣기."""
    if p["options"][p["free_text_index"]].get("number") is None:
        return [("text", text)]
    return _free_text_digit(p, num, text)


def _free_text_copilot(p, num, text):
    """Copilot: 승인 3·계획 4(번호 있는 입력 항목)는 숫자 → 붙여넣기+enter. 질문(번호 없음)은 커서를 "Other"로 옮겨
    입력 칸을 연 뒤 붙여넣기+enter, 입력만 받는 질문은 바로 붙여넣기+enter(실측 1.0.114)."""
    fi = p["free_text_index"]
    if p["options"][fi].get("number") is not None:
        return _free_text_digit(p, num, text)
    if p.get("selected") is None:
        return [("text", text)]
    keys = nav_keys(num(p["selected"]), num(fi))
    return ([("keys", keys)] if keys else []) + [("text", text)]


def answer_steps(p, option_index=None, option_indices=None, text=None):
    """카드에 대한 답 → [("keys",[...]) | ("text", s)].
    실측(2.1.329): 숫자 키는 승인·계획·단일 선택·리뷰에서 바로 고른다. 자유 입력 줄은 숫자로 커서만 옮기고,
    붙여넣기+enter(hc send --force)로 보낸다. 복수 선택은 숫자가 토글, right가 다음 탭/리뷰로 간다."""
    n = len(p["options"])
    kind = p["kind"]

    def num(i):  # 화면 번호(번호 없는 confirm은 순서)
        v = p["options"][i].get("number")
        return v if v is not None else i + 1
    if text is not None:
        fi = p.get("free_text_index")
        if fi is None or p["multi_select"]:
            raise ApiError(400, "no_free_text")
        if "\n" in text or "\t" in text:
            raise ApiError(400, "bad_text")
        return agent_spec(p.get("agent"))["free_text"](p, num, text)
    if option_indices is not None:
        if not p["multi_select"]:
            raise ApiError(400, "not_multi_select")
        want = set(option_indices)
        if any(not 0 <= i < n for i in want):
            raise ApiError(400, "bad_option")
        if p.get("free_text_index") in want:
            raise ApiError(400, "no_free_text")
        multi = agent_spec(p.get("agent")).get("multi")  # 에이전트만의 토글·확정 키(Qwen: 숫자+space, enter)
        if multi:  # 숫자 키 상한(9)은 숫자로 답하는 에이전트 함수가 정한다(Copilot·Cursor는 화살표라 상한 없음)
            return multi(p, num, want)
        if any(num(i) > 9 for i in want):
            raise ApiError(400, "bad_option")
        toggle = sorted(want.symmetric_difference(set(p["checked"])) - {p.get("free_text_index")})
        return [("keys", [str(num(i)) for i in toggle] + ["right"])]
    if option_index is None:
        raise ApiError(400, "bad_answer")
    if not 0 <= option_index < n:
        raise ApiError(400, "bad_option")
    if p["multi_select"]:
        raise ApiError(400, "use_option_indices")
    if option_index == p.get("free_text_index"):
        raise ApiError(400, "needs_text")
    pick = agent_spec(p.get("agent")).get("pick")  # 에이전트만의 키(OpenCode 승인 버튼)
    steps = pick(p, option_index) if pick else None
    if steps is not None:
        return steps
    # 화면에 번호가 없는 메뉴(Claude confirm, Copilot 질문: 숫자 키를 무시한다)는 커서 이동 + enter
    if kind == "confirm" or num(option_index) > 9 or p["options"][option_index].get("number") is None:
        cur = p.get("selected")
        keys = nav_keys(None if cur is None else num(cur), num(option_index))
        if keys is None:
            raise ApiError(409, "no_cursor")
        return [("keys", keys + ["enter"])]
    return [("keys", [str(num(option_index))])]


# ---------------------------------------------------------------- 대화 기록(jsonl)

HIDDEN_USER_PREFIXES = ("<command-", "<local-command", "<task-")
MAX_PART = 8000
TRANSCRIPT_TAIL = 4 * 1024 * 1024
SESSION_ID_RE = re.compile(r"^[0-9A-Za-z-]{8,64}$")


def _cap(s, n=MAX_PART):
    return s if len(s) <= n else s[:n]


def _cap_obj(v):
    if isinstance(v, str):
        return _cap(v)
    if isinstance(v, list):
        return [_cap_obj(x) for x in v[:200]]
    if isinstance(v, dict):
        return {str(k): _cap_obj(x) for k, x in list(v.items())[:100]}
    return v


def _tilde(s):
    """홈 아래 절대 경로를 ~/...로 줄인다(폰 화면 폭이 좁아 /Users/<이름>/ 부분이 경로 끝을 밀어낸다)."""
    seps = "\\/" if IS_WINDOWS else os.sep  # Windows는 도구가 "/"로 보낸 경로도 있다. 드라이브 문자 대소문자는 무시
    fold = str.lower if IS_WINDOWS else (lambda x: x)
    for h in {os.path.expanduser("~"), home_real()}:
        h = h.rstrip(seps)
        if h and (fold(s) == fold(h) or (len(s) > len(h) and fold(s[:len(h)]) == fold(h) and s[len(h)] in seps)):
            return "~" + s[len(h):]
    return s


def _tool_summary(name, inp):
    if not isinstance(inp, dict):
        return ""
    for k in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            v = v.strip().split("\n", 1)[0]
            if k in ("file_path", "path"):
                v = _tilde(v)
            return _cap(v, 200)
    for v in inp.values():
        if isinstance(v, str) and v.strip():
            return _cap(v.strip().split("\n", 1)[0], 200)
    qs = inp.get("questions")  # AskUserQuestion
    if isinstance(qs, list) and qs and isinstance(qs[0], dict) and isinstance(qs[0].get("question"), str):
        return _cap(qs[0]["question"], 200)
    return ""


def _result_text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        out = []
        for x in c:
            if isinstance(x, dict) and isinstance(x.get("text"), str):
                out.append(x["text"])
            elif isinstance(x, dict) and x.get("type"):
                out.append("[%s]" % x.get("type"))
        return "\n".join(out)
    return ""


def _strip_ansi(text):
    """도구 출력(Bash 결과 등)의 터미널 제어 문자를 지운다. 화면 읽기와 같은 ANSI_RE + 남은 ESC·\r."""
    text = re.sub(r"\x1b[()*+][0-9A-Za-z]", "", ANSI_RE.sub("", text))  # 문자 집합 지정(ESC ( B)
    return text.replace("\x1b", "").replace("\r\n", "\n").replace("\r", "\n")


# Claude 앱·Claude Code가 사용자 말 자리에 끼워 넣는 내부 알림 블록. 통째로 지우고 남은 글만 보인다.
INJECTED_BLOCK_RE = re.compile(
    r"<(system-reminder|side-sessions-event|ci-monitor-event|task-notification)>.*?</\1>\s*", re.S)


# 폰에서 보낸 글(hook-wait가 Stop 훅 stderr로 넣는다, 첫 줄이 이 표시). 이 블록만 사용자 말로 살린다.
# 세션 모델이 사용자 말로 받게, 언어와 상관없이 읽히게 영어로 쓴다.
HOOK_WAKE_MARK = "[Sheltie] Message the user sent from their phone (treat it as the user's own message):"
# 1.0.4까지 쓴 표시. 이미 쌓인 대화 기록을 사용자 말로 보이려고 대화 보기만 같이 알아본다.
HOOK_WAKE_MARKS_OLD = ("[Sheltie] 폰에서 보낸 메시지:",)
WAKE_BLOCK_RE = re.compile(
    r'<system-reminder>\s*Stop hook blocking error from command "[^\n]*?": (?:'
    + "|".join(re.escape(m) for m in (HOOK_WAKE_MARK,) + HOOK_WAKE_MARKS_OLD)
    + r")[ \t]*\n(.*?)\s*</system-reminder>", re.S)


def _hidden(text):
    return text.lstrip().startswith(HIDDEN_USER_PREFIXES)


def _user_text(text):
    """사용자 말로 보일 글. 내부 블록을 빼고(폰에서 보낸 글 블록은 그 글만 남긴다),
    남은 게 없거나 숨길 명령 출력이면 None."""
    woke = [m.strip() for m in WAKE_BLOCK_RE.findall(text) if m.strip()]
    if woke:
        text = WAKE_BLOCK_RE.sub("", text)
    text = INJECTED_BLOCK_RE.sub("", text).strip()
    if text and _hidden(text):
        text = ""
    text = "\n\n".join(woke + ([text] if text else []))
    return text or None


CODEX_HIDDEN_USER_PREFIXES = ("<", "# AGENTS.md instructions")


def _codex_add(turns, role, parts):
    if not parts:
        return
    if role == "assistant" and turns and turns[-1]["role"] == "assistant":
        turns[-1]["parts"].extend(parts)
    else:
        turns.append({"role": role, "parts": parts})


def _codex_record(p, turns, tools):
    """Codex rollout의 response_item 하나를 Claude 대화와 같은 turns 모양으로 더한다.
    message(user/assistant, developer는 숨김), reasoning 요약, function_call·custom_tool_call과 그 output."""
    if not isinstance(p, dict):
        return
    pt = p.get("type")
    if pt == "message":
        role = p.get("role")
        if role not in ("user", "assistant"):
            return
        parts = []
        for c in p.get("content") if isinstance(p.get("content"), list) else []:
            t = c.get("text") if isinstance(c, dict) else None
            if not isinstance(t, str) or not t.strip():
                continue
            if role == "user" and t.lstrip().startswith(CODEX_HIDDEN_USER_PREFIXES):
                continue  # 환경·지침 주입(<environment_context>, AGENTS.md 등)
            parts.append({"kind": "text", "text": _cap(t)})
        _codex_add(turns, role, parts)
    elif pt == "reasoning":
        summ = p.get("summary") if isinstance(p.get("summary"), list) else []
        text = "\n\n".join(s["text"] for s in summ if isinstance(s, dict) and isinstance(s.get("text"), str)).strip()
        if text:
            _codex_add(turns, "assistant", [{"kind": "thinking", "text": _cap(text)}])
    elif pt in ("function_call", "custom_tool_call"):
        name = p.get("name") if isinstance(p.get("name"), str) else "?"
        if pt == "function_call":
            try:
                inp = json.loads(p.get("arguments") or "{}")
            except (TypeError, ValueError):
                inp = {"arguments": p.get("arguments")}
            if not isinstance(inp, dict):
                inp = {"arguments": inp}
        else:
            inp = {"input": p.get("input") if isinstance(p.get("input"), str) else ""}
        summary = _tool_summary(name, {"command": inp["cmd"]} if isinstance(inp.get("cmd"), str) else inp)
        t = {"kind": "tool", "name": name, "summary": summary, "input": _cap_obj(inp), "output": None,
             "state": "pending"}
        if isinstance(p.get("call_id"), str):
            tools[p["call_id"]] = t
        _codex_add(turns, "assistant", [t])
    elif pt in ("function_call_output", "custom_tool_call_output"):
        t = tools.get(p.get("call_id"))
        if t is not None:
            out = p.get("output")
            if isinstance(out, dict):
                out = out.get("content")
            t["output"] = _cap(_strip_ansi(_result_text(out)))
            t["state"] = "ok"


GEMINI_HIDDEN_USER_PREFIXES = ("<session_context>",)


def _gemini_tool_result(tc):
    res = tc.get("result")
    for part in res if isinstance(res, list) else []:
        fr = part.get("functionResponse") if isinstance(part, dict) else None
        resp = fr.get("response") if isinstance(fr, dict) else None
        if isinstance(resp, dict):
            v = resp.get("output", resp.get("error"))
            if isinstance(v, str):
                return v
            if v is not None:
                return json.dumps(v, ensure_ascii=False)
    return None


def _parse_gemini_transcript(recs, limit):
    """Gemini chats jsonl(실측 0.70.0): 같은 id 줄이 다시 오면 갱신, $patch는 content 갱신, $set은 메타.
    user(content 부분 목록, functionResponse는 도구 결과라 건너뜀), gemini(content·thoughts·toolCalls)."""
    by_id, order = {}, []
    for rec in recs:
        patch = rec.get("$patch")
        if isinstance(patch, dict):
            for u in patch.get("updates") if isinstance(patch.get("updates"), list) else []:
                if isinstance(u, dict) and u.get("id") in by_id:
                    by_id[u["id"]] = dict(by_id[u["id"]], **{k: v for k, v in u.items() if k != "id"})
            continue
        rid = rec.get("id")
        if not isinstance(rid, str) or rec.get("type") not in ("user", "gemini"):
            continue
        if rid not in by_id:
            order.append(rid)
        by_id[rid] = rec
    turns = []
    for rid in order:
        rec = by_id[rid]
        content = rec.get("content")
        if rec["type"] == "user":
            parts = []
            for c in content if isinstance(content, list) else [{"text": content}]:
                t = c.get("text") if isinstance(c, dict) else None
                if isinstance(t, str) and t.strip() and not t.lstrip().startswith(GEMINI_HIDDEN_USER_PREFIXES):
                    parts.append({"kind": "text", "text": _cap(t)})
            if parts:
                turns.append({"role": "user", "parts": parts})
            continue
        parts = []
        for th in rec.get("thoughts") if isinstance(rec.get("thoughts"), list) else []:
            if isinstance(th, dict):
                t = "\n".join(x for x in (th.get("subject"), th.get("description")) if isinstance(x, str) and x.strip())
                if t.strip():
                    parts.append({"kind": "thinking", "text": _cap(t)})
        if isinstance(content, str):
            texts = [content]
        else:
            texts = [c.get("text") for c in content if isinstance(c, dict)] if isinstance(content, list) else []
        for t in texts:
            if isinstance(t, str) and t.strip():
                parts.append({"kind": "text", "text": _cap(t)})
        for tc in rec.get("toolCalls") if isinstance(rec.get("toolCalls"), list) else []:
            if not isinstance(tc, dict):
                continue
            name = tc.get("name") if isinstance(tc.get("name"), str) else "?"
            inp = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            out = _gemini_tool_result(tc)
            status = tc.get("status")
            state = "ok" if status == "success" else ("error" if status in ("error", "cancelled") else "pending")
            parts.append({"kind": "tool", "name": name, "summary": _tool_summary(name, inp), "input": _cap_obj(inp),
                          "output": _cap(_strip_ansi(out)) if out is not None else None, "state": state})
        if not parts:
            continue
        if turns and turns[-1]["role"] == "assistant":
            turns[-1]["parts"].extend(parts)
        else:
            turns.append({"role": "assistant", "parts": parts})
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


def _is_gemini_record(rec):
    return rec.get("type") == "gemini" or "$set" in rec or "$patch" in rec or "projectHash" in rec


def _is_copilot_record(rec):
    """Copilot 이벤트 줄: type이 "user.message"처럼 점으로 나뉘고 data가 있다(Claude·Codex·Gemini 줄 type에는 점이 없다)."""
    typ = rec.get("type")
    return isinstance(typ, str) and "." in typ and isinstance(rec.get("data"), dict)


def _parse_copilot_transcript(recs, limit):
    """Copilot events.jsonl(실측 1.0.114): user.message(content, 빈 것은 Copilot이 넣은 재촉이라 숨김),
    assistant.message(reasoningText·content·toolRequests), tool.execution_complete(success, result.content·error.message)."""
    turns, tools = [], {}
    for rec in recs:
        typ, d = rec.get("type"), rec.get("data")
        if not isinstance(d, dict):
            continue
        if typ == "user.message":
            c = d.get("content")
            if isinstance(c, str) and c.strip():
                turns.append({"role": "user", "parts": [{"kind": "text", "text": _cap(c)}]})
        elif typ == "assistant.message":
            parts = []
            r = d.get("reasoningText")
            if isinstance(r, str) and r.strip():
                parts.append({"kind": "thinking", "text": _cap(r)})
            c = d.get("content")
            if isinstance(c, str) and c.strip():
                parts.append({"kind": "text", "text": _cap(c)})
            for tr in d.get("toolRequests") if isinstance(d.get("toolRequests"), list) else []:
                if not isinstance(tr, dict):
                    continue
                name = tr.get("name") if isinstance(tr.get("name"), str) else "?"
                inp = tr.get("arguments") if isinstance(tr.get("arguments"), dict) else {}
                t = {"kind": "tool", "name": name, "summary": _tool_summary(name, inp), "input": _cap_obj(inp),
                     "output": None, "state": "pending"}
                if isinstance(tr.get("toolCallId"), str):
                    tools[tr["toolCallId"]] = t
                parts.append(t)
            _codex_add(turns, "assistant", parts)
        elif typ == "tool.execution_complete":
            t = tools.get(d.get("toolCallId"))
            if t is None:
                continue
            ok = d.get("success") is True
            src = d.get("result") if ok else d.get("error")
            out = src.get("content" if ok else "message") if isinstance(src, dict) else None
            t["output"] = _cap(_strip_ansi(out)) if isinstance(out, str) else None
            t["state"] = "ok" if ok else "error"
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


QWEN_HIDDEN_USER_PREFIXES = ("<system-reminder>", "<session_context>")


def _is_qwen_record(rec):
    """Qwen 줄: message.parts(Gemini API 모양) 또는 systemPayload(system 줄). Claude message에는 content만 있다."""
    msg = rec.get("message")
    return (isinstance(msg, dict) and isinstance(msg.get("parts"), list)) or "systemPayload" in rec \
        or rec.get("type") == "tool_result"


def _parse_qwen_transcript(recs, limit):
    """Qwen chats jsonl(실측 0.28.3): user(message.parts text), assistant(text·thought·functionCall),
    tool_result(functionResponse + toolCallResult.status success|cancelled|error), system은 무시."""
    turns, tools = [], {}
    for rec in recs:
        typ, msg = rec.get("type"), rec.get("message")
        parts_in = msg.get("parts") if isinstance(msg, dict) and isinstance(msg.get("parts"), list) else []
        if typ == "user":
            parts = []
            for pt in parts_in:
                t = pt.get("text") if isinstance(pt, dict) else None
                if isinstance(t, str) and t.strip() and not t.lstrip().startswith(QWEN_HIDDEN_USER_PREFIXES):
                    parts.append({"kind": "text", "text": _cap(t)})
            if parts:
                turns.append({"role": "user", "parts": parts})
        elif typ == "assistant":
            parts = []
            for pt in parts_in:
                if not isinstance(pt, dict):
                    continue
                fc = pt.get("functionCall")
                if isinstance(fc, dict):
                    name = fc.get("name") if isinstance(fc.get("name"), str) else "?"
                    inp = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                    t = {"kind": "tool", "name": name, "summary": _tool_summary(name, inp), "input": _cap_obj(inp),
                         "output": None, "state": "pending"}
                    if isinstance(fc.get("id"), str):
                        tools[fc["id"]] = t
                    parts.append(t)
                elif isinstance(pt.get("text"), str) and pt["text"].strip():
                    parts.append({"kind": "thinking" if pt.get("thought") else "text", "text": _cap(pt["text"])})
            _codex_add(turns, "assistant", parts)
        elif typ == "tool_result":
            res = rec.get("toolCallResult") if isinstance(rec.get("toolCallResult"), dict) else {}
            for pt in parts_in:
                fr = pt.get("functionResponse") if isinstance(pt, dict) else None
                if not isinstance(fr, dict):
                    continue
                t = tools.get(fr.get("id")) or tools.get(res.get("callId"))
                if t is None:
                    continue
                resp = fr.get("response") if isinstance(fr.get("response"), dict) else {}
                v = resp.get("output", resp.get("error"))
                if v is not None and not isinstance(v, str):
                    v = json.dumps(v, ensure_ascii=False)
                t["output"] = _cap(_strip_ansi(v)) if isinstance(v, str) else None
                status = res.get("status")
                ok = status == "success" if status else "output" in resp
                t["state"] = "ok" if ok else "error"
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


def _is_grok_record(rec):
    """Grok updates.jsonl 줄: ACP `session/update`(또는 `_x.ai/session/update`) 알림 그대로. 다른 기록에는 method가 없다."""
    return rec.get("method") in ("session/update", "_x.ai/session/update") and isinstance(rec.get("params"), dict)


def _grok_tool_output(u):
    raw = u.get("rawOutput")
    if isinstance(raw, dict) and isinstance(raw.get("output_for_prompt"), str):
        return raw["output_for_prompt"]
    texts = []
    for c in u.get("content") if isinstance(u.get("content"), list) else []:
        inner = c.get("content") if isinstance(c, dict) and c.get("type") == "content" else None
        if isinstance(inner, dict) and isinstance(inner.get("text"), str) and inner["text"]:
            texts.append(inner["text"])
    if texts:
        return "\n".join(texts)
    if raw is not None and not isinstance(raw, str):
        return json.dumps(raw, ensure_ascii=False)
    return raw


def _parse_grok_transcript(recs, limit):
    """Grok updates.jsonl(실측 1.0.77): user_message_chunk·agent_message_chunk·agent_thought_chunk(조각을 이어 붙인다),
    tool_call(title=도구 이름, rawInput), tool_call_update(status completed|failed, rawOutput·content).
    turn_completed·current_mode_update 등은 글을 끊기만 한다."""
    turns, tools = [], {}
    open_ = None  # (role, kind, 묶음 키), 이어 붙일 part

    for rec in recs:
        u = rec["params"].get("update")
        if not isinstance(u, dict):
            continue
        su = u.get("sessionUpdate")
        if su in ("user_message_chunk", "agent_message_chunk", "agent_thought_chunk"):
            c = u.get("content")
            t = c.get("text") if isinstance(c, dict) and c.get("type") == "text" else None
            if not isinstance(t, str) or not t:
                continue
            role = "user" if su == "user_message_chunk" else "assistant"
            kind = "thinking" if su == "agent_thought_chunk" else "text"
            meta = u.get("_meta") if isinstance(u.get("_meta"), dict) else {}
            key = (role, kind, meta.get("promptIndex") if role == "user" else None)
            if open_ and open_[0] == key:
                open_[1]["text"] = _cap(open_[1]["text"] + t)
                continue
            part = {"kind": kind, "text": _cap(t)}
            _codex_add(turns, role, [part])
            open_ = (key, part)
            continue
        open_ = None
        tid = u.get("toolCallId")
        if su == "tool_call":
            name = u.get("title") if isinstance(u.get("title"), str) else "?"
            inp = u.get("rawInput") if isinstance(u.get("rawInput"), dict) else {}
            t = {"kind": "tool", "name": name, "summary": _tool_summary(name, inp), "input": _cap_obj(inp),
                 "output": None, "state": "pending"}
            if isinstance(tid, str):
                tools[tid] = t
            _codex_add(turns, "assistant", [t])
        elif su == "tool_call_update" and u.get("status") in ("completed", "failed"):
            t = tools.get(tid)
            if t is None:
                continue
            v = _grok_tool_output(u)
            t["output"] = _cap(_strip_ansi(v)) if isinstance(v, str) else None
            raw = u.get("rawOutput") if isinstance(u.get("rawOutput"), dict) else {}
            code = raw.get("exit_code")
            bad = u["status"] == "failed" or (isinstance(code, int) and not isinstance(code, bool) and code != 0)
            t["state"] = "error" if bad else "ok"
    for turn in turns:
        turn["parts"] = [p for p in turn["parts"] if p["kind"] == "tool" or p["text"].strip()]
    turns = [t for t in turns if t["parts"]]
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


AGY_RECORD_TYPES = ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE")
AGY_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AGY_USER_META_RE = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?</\1>\s*", re.S)
AGY_GENERIC_TS_RE = re.compile(r"^(?:(?:Created|Completed) At: [^\n]*\n)+")
AGY_SUMMARY_KEY_MAP = {"CommandLine": "command", "Path": "file_path", "TargetFile": "file_path",
                       "SearchPath": "path", "Query": "query", "toolSummary": "description",
                       "Content": "content"}


def _is_agy_record(rec):
    return (isinstance(rec.get("step_index"), int) and not isinstance(rec.get("step_index"), bool)
            and rec.get("type") in AGY_RECORD_TYPES)


def _agy_user_text(text):
    if not isinstance(text, str):
        return None
    m = AGY_USER_REQ_RE.search(text)
    cleaned = m.group(1) if m else AGY_USER_META_RE.sub("", text)
    cleaned = cleaned.strip()
    return cleaned or None


def _agy_tool_args(args):
    """transcript.jsonl은 args 값이 한 번 더 JSON 문자열화돼 있고, transcript_full.jsonl은 원래 값이다. 둘 다 푼다."""
    if not isinstance(args, dict):
        return {}
    out = {}
    for k, v in args.items():
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, (str, int, float, bool, list, dict)):
                    v = parsed
            except ValueError:
                pass
        out[k] = v
    return out


def _agy_tool_summary(name, inp):
    if not isinstance(inp, dict):
        return ""
    mapped = dict(inp)
    for src, dst in AGY_SUMMARY_KEY_MAP.items():
        if dst not in mapped and isinstance(inp.get(src), str) and inp[src].strip():
            mapped[dst] = inp[src]
    return _tool_summary(name, mapped)


def _agy_generic_output(rec):
    raw = rec.get("content") if isinstance(rec.get("content"), str) else ""
    cleaned = AGY_GENERIC_TS_RE.sub("", raw).strip()
    status = rec.get("status")
    if status == "ERROR":
        err = rec.get("error") if isinstance(rec.get("error"), str) else ""
        return (cleaned or err.strip() or None), "error"
    if status == "DONE":
        return (cleaned or None), "ok"
    return (cleaned or None), "pending"


def _parse_agy_transcript(recs, limit):
    """Antigravity(앱 2.0·CLI agy) transcript_full.jsonl·transcript.jsonl → (turns, 잘렸는지).
    USER_INPUT(<USER_REQUEST> 본문 + media 첨부), PLANNER_RESPONSE(thinking·content·tool_calls),
    GENERIC(직전 PLANNER_RESPONSE의 tool_calls 순서대로 결과·상태). SYSTEM_MESSAGE는 숨긴다."""
    turns = []
    pending_tools = []
    for rec in recs:
        if not _is_agy_record(rec):
            continue
        typ = rec.get("type")
        if typ == "USER_INPUT":
            pending_tools = []
            parts = []
            t = _agy_user_text(rec.get("content"))
            if t:
                parts.append({"kind": "text", "text": _cap(t)})
                parts.extend(_file_part(p) for p in _upload_paths(t))
            media = rec.get("media")
            if isinstance(media, list):
                for item in media:
                    uri = item.get("uri") if isinstance(item, dict) else None
                    if not isinstance(uri, str) or not uri.strip():
                        continue
                    fp = _file_part(uri.strip())
                    mt = item.get("mime_type") if isinstance(item.get("mime_type"), str) else ""
                    if fp["media"] == "file":
                        if mt.startswith("image/"):
                            fp["media"] = "image"
                        elif mt.startswith("video/"):
                            fp["media"] = "video"
                    parts.append(fp)
            if parts:
                turns.append({"role": "user", "parts": parts})
        elif typ == "PLANNER_RESPONSE":
            parts = []
            thinking = rec.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                parts.append({"kind": "thinking", "text": _cap(thinking)})
            content = rec.get("content")
            if isinstance(content, str) and content.strip():
                parts.append({"kind": "text", "text": _cap(content)})
            pending_tools = []
            tcs = rec.get("tool_calls")
            if isinstance(tcs, list):
                for tc in tcs:
                    if not isinstance(tc, dict):
                        continue
                    name = tc.get("name") if isinstance(tc.get("name"), str) else "?"
                    inp = _agy_tool_args(tc.get("args"))
                    tool = {"kind": "tool", "name": name, "summary": _agy_tool_summary(name, inp),
                            "input": _cap_obj(inp), "output": None, "state": "pending"}
                    parts.append(tool)
                    pending_tools.append(tool)
            if parts:
                _codex_add(turns, "assistant", parts)
        elif typ == "GENERIC":
            if not pending_tools:
                continue
            tool = pending_tools.pop(0)
            out, state = _agy_generic_output(rec)
            tool["output"] = _cap(_strip_ansi(out)) if out else None
            tool["state"] = state
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


# 대화 속 첨부(SendUserFile로 보낸 파일, 사용자가 붙인 이미지, Sheltie로 올린 첨부). 대화 기록에는
# {"kind": "file", "ref", "name", "media": image|video|file, "caption"?} 파트로 넣고, 바이트는
# GET /api/terminals/<id>/attachment?ref=가 그 대화 기록에 실제로 나온 ref만 내준다.
# 옛 앱은 모르는 kind를 그냥 건너뛴다.
ATTACH_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tiff", ".tif"}
ATTACH_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".avi", ".mkv"}
ATTACH_SEND_TOOLS = ("SendUserFile", "mcp__ccd_session__send_user_file")
_UPLOAD_PATH_RE = re.compile(r"""(?:[A-Za-z]:)?[^\s"'`<>()]*[\\/]\.sheltie[\\/]uploads[\\/][^\s"'`<>()]+""")


def attach_media(name):
    ext = os.path.splitext(name)[1].lower()
    return "image" if ext in ATTACH_IMAGE_EXT else "video" if ext in ATTACH_VIDEO_EXT else "file"


def _attach_name(path):
    return re.split(r"[\\/]", path.rstrip("/\\"))[-1] or path


def _file_part(path, caption=None):
    part = {"kind": "file", "ref": path, "name": _attach_name(path), "media": attach_media(path)}
    if caption:
        part["caption"] = _cap(caption)
    return part


def _inline_image_ref(c):
    """user 줄의 base64 image 블록 → ref("img:" + sha256 앞 24자리). 모양이 다르면 None."""
    src = c.get("source") if isinstance(c.get("source"), dict) else {}
    data = src.get("data")
    if src.get("type") != "base64" or not isinstance(data, str) or not data:
        return None, None
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}.get(src.get("media_type"),
                                                                                              "png")
    return "img:" + hashlib.sha256(data.encode("ascii", "replace")).hexdigest()[:24], ext


def _send_file_parts(inp):
    files = inp.get("files") if isinstance(inp.get("files"), list) else []
    paths = [f for f in files if isinstance(f, str) and f.strip()]
    cap = inp.get("caption") if isinstance(inp.get("caption"), str) and inp["caption"].strip() else None
    return [_file_part(p, cap if i == 0 else None) for i, p in enumerate(paths)]


def _upload_paths(text):
    return [m.group(0) for m in _UPLOAD_PATH_RE.finditer(text)]


def find_inline_image(lines, ref):
    """대화 기록 줄들에서 ref에 맞는 사용자 이미지 블록 → (바이트, 확장자). 없으면 None."""
    for line in lines:
        if '"image"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        for c in content if isinstance(content, list) else []:
            if isinstance(c, dict) and c.get("type") == "image":
                r, ext = _inline_image_ref(c)
                if r == ref:
                    try:
                        return base64.b64decode(c["source"]["data"], validate=False), ext
                    except (ValueError, TypeError):
                        return None
    return None


def transcript_refs(turns):
    return {p["ref"] for t in turns for p in t["parts"] if p.get("kind") == "file"}


def _is_agy_upload(norm, home):
    """~/.gemini/antigravity(-cli)/brain/<cid>/.user_uploaded/<파일>: 사용자가 대화에 올린 첨부만."""
    rh = os.path.realpath(home)
    for sub in ("antigravity", "antigravity-cli"):
        base = os.path.realpath(os.path.join(rh, ".gemini", sub, "brain"))
        prefix = base.rstrip(os.sep) + os.sep
        if norm.startswith(prefix):
            rest = norm[len(prefix):].split(os.sep)
            if (len(rest) == 3 and AGY_CID_RE.match(rest[0]) and rest[1] == ".user_uploaded"
                    and rest[2] and not rest[2].startswith(".")):
                return True
    return False


def open_attachment_path(path, home):
    """대화 기록에 나온 첨부 파일 열기: 절대 경로, 홈 아래, ..·심볼릭 링크 없이(경로 어디에도), 일반 파일, FILE_MAX까지."""
    if not isinstance(path, str) or not is_abs_path(path) or "\x00" in path:
        raise ApiError(400, "bad_path")
    if ".." in re.split(r"[\\/]", path):
        raise ApiError(400, "bad_path")
    norm = os.path.normpath(path)
    rel = rel_to_home(norm, home)
    if os.path.realpath(norm) != norm or (rel is None and not _is_agy_upload(norm, home)) or _blocked_top(rel or ""):
        raise ApiError(400, "bad_path")
    if IS_WINDOWS and is_reparse_point(norm):
        raise ApiError(400, "bad_path")
    return _open_regular(norm)



def parse_transcript(lines, limit=50):
    """Claude Code 세션 jsonl(또는 Codex rollout jsonl, Gemini chats jsonl, Copilot events.jsonl,
    Qwen chats jsonl, Grok updates.jsonl) 줄들 → (turns, 잘렸는지)."""
    recs = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            recs.append(rec)
    if any(_is_grok_record(r) for r in recs[:50]):
        return _parse_grok_transcript([r for r in recs if _is_grok_record(r)], limit)
    if any(_is_gemini_record(r) for r in recs[:50]):
        return _parse_gemini_transcript(recs, limit)
    if any(_is_copilot_record(r) for r in recs[:50]):
        return _parse_copilot_transcript(recs, limit)
    if any(_is_qwen_record(r) for r in recs[:50]):
        return _parse_qwen_transcript(recs, limit)
    if any(_is_agy_record(r) for r in recs[:50]):
        return _parse_agy_transcript(recs, limit)
    turns = []
    tools = {}
    has_sends = False
    for rec in recs:
        if rec.get("isMeta") or rec.get("isSidechain"):
            continue
        typ = rec.get("type")
        if typ == "response_item":  # Codex rollout 줄
            _codex_record(rec.get("payload"), turns, tools)
            continue
        if typ == "event_msg":  # Codex 턴 끝의 오류(모델 미지원·사용 한도): 조용히 끝나지 않게 한 줄 보인다
            ep = rec.get("payload")
            err = ep.get("error") if isinstance(ep, dict) and ep.get("type") == "task_complete" else None
            if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"].strip():
                _codex_add(turns, "assistant", [{"kind": "text", "text": _cap("Error: " + err["message"].strip())}])
            continue
        att = rec.get("attachment")
        if typ == "attachment" and isinstance(att, dict) and att.get("type") == "queued_command":
            # 작업 중에 보낸 사용자 말. Claude Code는 user 줄 대신 첨부로 남긴다.
            prompt = att.get("prompt")
            items = [{"type": "text", "text": prompt}] if isinstance(prompt, str) else prompt
            parts = []
            for c in items if isinstance(items, list) else []:
                if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str):
                    t = _user_text(c["text"])
                    if t:
                        parts.append({"kind": "text", "text": _cap(t)})
            if parts:
                turns.append({"role": "user", "parts": parts})
            continue
        if typ not in ("user", "assistant"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if typ == "user":
            parts = []
            if isinstance(content, str):
                t = _user_text(content)
                if t:
                    parts.append({"kind": "text", "text": _cap(t)})
                    parts.extend(_file_part(p) for p in _upload_paths(t))
            elif isinstance(content, list):
                for c in content:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "text" and isinstance(c.get("text"), str):
                        t = _user_text(c["text"])
                        if t:
                            parts.append({"kind": "text", "text": _cap(t)})
                            parts.extend(_file_part(p) for p in _upload_paths(t))
                    elif c.get("type") == "image":
                        ref, ext = _inline_image_ref(c)
                        if ref:
                            parts.append({"kind": "file", "ref": ref, "name": "image.%s" % ext, "media": "image"})
                    elif c.get("type") == "tool_result":
                        t = tools.get(c.get("tool_use_id"))
                        if t is not None:
                            t["output"] = _cap(_strip_ansi(_result_text(c.get("content"))))
                            t["state"] = "error" if c.get("is_error") else "ok"
            if parts:
                turns.append({"role": "user", "parts": parts})
            continue
        parts = []
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            ct = c.get("type")
            if ct == "text" and isinstance(c.get("text"), str) and c["text"].strip():
                parts.append({"kind": "text", "text": _cap(c["text"])})
            elif ct == "thinking" and isinstance(c.get("thinking"), str) and c["thinking"].strip():
                parts.append({"kind": "thinking", "text": _cap(c["thinking"])})
            elif ct == "tool_use":
                name = c.get("name") if isinstance(c.get("name"), str) else "?"
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                t = {"kind": "tool", "name": name, "summary": _tool_summary(name, inp),
                     "input": _cap_obj(inp), "output": None, "state": "pending"}
                if isinstance(c.get("id"), str):
                    tools[c["id"]] = t
                parts.append(t)
                if name in ATTACH_SEND_TOOLS:
                    t["_files"] = _send_file_parts(inp)
                    has_sends = True
        if not parts:
            continue
        if turns and turns[-1]["role"] == "assistant":
            turns[-1]["parts"].extend(parts)
        else:
            turns.append({"role": "assistant", "parts": parts})
    cut = len(turns) > limit
    if limit:
        turns = turns[-limit:]
    if has_sends:
        # 뒤에 오는 tool_result까지 읽은 뒤 해당 호출이 거절된 경우에만 그 첨부를 뺀다.
        for turn in turns:
            if turn["role"] != "assistant":
                continue
            parts = []
            for part in turn["parts"]:
                parts.append(part)
                files = part.pop("_files", None)
                if files and part["state"] != "error":
                    parts.extend(files)
            turn["parts"] = parts
    return turns, cut


def ps_lstart(pid, runner=None):
    runner = runner or subprocess.run
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    try:
        p = runner(["/bin/ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                   timeout=HC_TIMEOUT, shell=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return _norm(p.stdout or "") or None


def proc_create_filetime(pid):
    """Windows: 프로세스 생성 시각 FILETIME(1601년부터 100ns, 정수). 못 얻으면 None. ~/.claude/sessions의 procStart와 같은 값."""
    if not IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return None
            return (c.dwHighDateTime << 32) | c.dwLowDateTime
        finally:
            k32.CloseHandle(h)
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def _proc_start_matches(proc_start, pid, runner, filetime):
    if IS_WINDOWS:
        ft = (filetime or proc_create_filetime)(pid)
        return ft is not None and proc_start.strip() == str(ft)
    return _norm(proc_start) == ps_lstart(pid, runner)


def find_transcript(info, home, runner=None, filetime=None):
    """hc get 결과 → (session_id, jsonl 경로) 또는 (None, None).
    pid → ~/.claude/sessions/<pid>.json(interactive, procStart가 ps lstart와 같아야 함) → projects/<cwd 변환>/<id>.jsonl."""
    info = info or {}
    pid = info.get("pid")
    if not isinstance(pid, int):
        pid = (info.get("foreground") or {}).get("pid") if isinstance(info.get("foreground"), dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None, None
    try:
        raw = read_regular_file(os.path.join(home, ".claude", "sessions", "%d.json" % pid), 256 * 1024)
        sess = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None, None
    if not isinstance(sess, dict) or sess.get("kind") != "interactive":
        return None, None
    sid = sess.get("sessionId")
    if not isinstance(sid, str) or not SESSION_ID_RE.match(sid):
        return None, None
    proc_start = sess.get("procStart")
    if not isinstance(proc_start, str) or not _proc_start_matches(proc_start, pid, runner, filetime):
        return None, None  # pid가 다른 프로세스로 재사용됐다
    cwd = sess.get("cwd") if isinstance(sess.get("cwd"), str) else live_cwd(info)
    projects = os.path.join(home, ".claude", "projects")
    if isinstance(cwd, str):
        path = os.path.join(projects, re.sub(r"[^A-Za-z0-9]", "-", cwd), sid + ".jsonl")
        if os.path.isfile(path) and not os.path.islink(path):
            return sid, path
    try:
        for d in sorted(os.listdir(projects)):
            path = os.path.join(projects, d, sid + ".jsonl")
            if os.path.isfile(path) and not os.path.islink(path):
                return sid, path
    except OSError:
        pass
    return sid, None


CODEX_ROLLOUT_RE = re.compile(r"^rollout-[0-9T:-]+-([0-9a-fA-F-]{8,64})\.jsonl$")
CODEX_SCAN_DAYS = 3


def codex_sessions_dir(home):
    env = os.environ.get("CODEX_HOME")
    return os.path.join(os.path.expanduser(env) if env else os.path.join(home, ".codex"), "sessions")


def _codex_rollout(path, base):
    """base(sessions) 아래 일반 파일인 rollout-*.jsonl이면 (session_id, path)."""
    m = CODEX_ROLLOUT_RE.match(os.path.basename(path))
    if not m:
        return None
    real = os.path.realpath(path)
    root = os.path.realpath(base)
    if not real.startswith(root + os.sep) or os.path.islink(path) or not os.path.isfile(path):
        return None
    return m.group(1), path


def _lsof_rollouts(pid, base, runner):
    """그 프로세스가 열어 둔 rollout 파일(맥·리눅스). Codex는 세션 동안 rollout을 열어 둔다(실측 0.171.0)."""
    exe = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(p)), None)
    if not exe:
        return None
    try:
        r = runner([exe, "-a", "-p", str(int(pid)), "-Fn"], capture_output=True, text=True,
                   timeout=HC_TIMEOUT, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("n"):
            hit = _codex_rollout(ln[1:], base)
            if hit:
                return hit
    return None


def _rollout_cwd(path):
    try:
        data = read_regular_file(path, 512 * 1024)
    except OSError:
        return None
    first = data.split(b"\n", 1)[0]
    try:
        rec = json.loads(first.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    p = rec.get("payload") if isinstance(rec, dict) and rec.get("type") == "session_meta" else None
    return p.get("cwd") if isinstance(p, dict) and isinstance(p.get("cwd"), str) else None


def _latest_rollout_in(cwd, base):
    """열린 파일을 못 볼 때(Windows 등): 최근 며칠 rollout 중 같은 폴더에서 시작한 가장 최근 수정 파일."""
    if not isinstance(cwd, str):
        return None
    want = os.path.normcase(os.path.realpath(cwd))
    cands = []
    try:
        for y in sorted(os.listdir(base), reverse=True)[:2]:
            for mo in sorted(os.listdir(os.path.join(base, y)), reverse=True)[:2]:
                for d in sorted(os.listdir(os.path.join(base, y, mo)), reverse=True)[:CODEX_SCAN_DAYS]:
                    folder = os.path.join(base, y, mo, d)
                    for name in os.listdir(folder):
                        hit = _codex_rollout(os.path.join(folder, name), base)
                        if hit:
                            cands.append((os.stat(hit[1]).st_mtime, hit))
    except OSError:
        pass
    for _, hit in sorted(cands, reverse=True)[:30]:
        c = _rollout_cwd(hit[1])
        if c and os.path.normcase(os.path.realpath(c)) == want:
            return hit
    return None


def find_codex_transcript(info, home, runner=None):
    """Codex 터미널 → (session_id, rollout 경로) 또는 (None, None)."""
    info = info or {}
    runner = runner or subprocess.run
    base = codex_sessions_dir(home)
    pid = info.get("pid")
    if not isinstance(pid, int):
        fg = info.get("foreground")
        pid = fg.get("pid") if isinstance(fg, dict) else None
    hit = None
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and not IS_WINDOWS:
        hit = _lsof_rollouts(pid, base, runner)
    if hit is None:
        hit = _latest_rollout_in(live_cwd(info), base)
    return hit if hit else (None, None)


GEMINI_SESSION_RE = re.compile(r"^session-[0-9T-]+-[0-9a-fA-F]{4,64}\.jsonl$")


def gemini_dir(home):
    env = os.environ.get("GEMINI_CLI_HOME")
    return os.path.join(os.path.expanduser(env) if env else home, ".gemini")


def _gemini_project_dirs(base, cwd):
    """그 폴더의 기록 폴더 후보: projects.json의 짧은 이름, 없으면 tmp/*/.project_root가 같은 폴더."""
    want = {cwd, os.path.realpath(cwd)}
    out = []
    try:
        data = json.loads(read_regular_file(os.path.join(base, "projects.json"), 1 << 20).decode("utf-8", "replace"))
        projects = data.get("projects") if isinstance(data, dict) else None
        for k, v in (projects or {}).items():
            if isinstance(k, str) and isinstance(v, str) and v and k in want:
                out.append(v)
    except (OSError, ValueError):
        pass
    if not out:
        try:
            for name in os.listdir(os.path.join(base, "tmp")):
                try:
                    root = read_regular_file(os.path.join(base, "tmp", name, ".project_root"), 4096)
                except OSError:
                    continue
                if root.decode("utf-8", "replace").strip() in want:
                    out.append(name)
        except OSError:
            pass
    return [n for n in out if n not in (".", "..") and "/" not in n and "\\" not in n]


def _jsonl_first(path):
    try:
        head = read_regular_file(path, 64 * 1024).decode("utf-8", "replace").split("\n", 1)[0]
        rec = json.loads(head)
    except (OSError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def find_gemini_transcript(info, home, runner=None):
    """Gemini 터미널 → (session_id, 기록 경로). 실측 0.70.0: ~/.gemini/tmp/<이름>/chats/session-*.jsonl,
    이름은 ~/.gemini/projects.json이 폴더마다 정한다. 세션 동안 파일을 열어 두지 않아 그 폴더의 가장 최근 파일을 본다."""
    cwd = live_cwd(info)
    if not cwd:
        return None, None
    base = gemini_dir(home)
    best = None
    for name in _gemini_project_dirs(base, cwd):
        chats = os.path.join(base, "tmp", name, "chats")
        try:
            names = os.listdir(chats)
        except OSError:
            continue
        for f in names:
            if not GEMINI_SESSION_RE.match(f):
                continue
            path = os.path.join(chats, f)
            try:
                st_ = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st_.st_mode) and (best is None or st_.st_mtime > best[0]):
                best = (st_.st_mtime, path)
    if best is None:
        return None, None
    sid = _jsonl_first(best[1]).get("sessionId")
    return (sid if isinstance(sid, str) and SESSION_ID_RE.match(sid) else None), best[1]


COPILOT_SCAN_SESSIONS = 50  # 잠금 파일로 못 찾았을 때 폴더를 비교해 볼 최근 세션 수
COPILOT_CWD_RE = re.compile(r"^cwd:\s*(.+?)\s*$", re.M)
COPILOT_LOCK_RE = re.compile(r"^inuse\.(\d{1,10})\.lock$")


def _child_pids(pid, runner):
    """바로 아래 자식 pid들(맥·리눅스 pgrep). 못 구하면 []."""
    exe = next((p for p in ("/usr/bin/pgrep", "/bin/pgrep") if os.path.exists(p)), None)
    if IS_WINDOWS or not exe:
        return []
    try:
        r = runner([exe, "-P", str(int(pid))], capture_output=True, text=True, timeout=HC_TIMEOUT, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(x) for x in (r.stdout or "").split() if x.isdigit()]


def copilot_dir(home):
    env = os.environ.get("COPILOT_HOME")
    return os.path.expanduser(env) if env else os.path.join(home, ".copilot")


def _copilot_workspace_cwd(sdir):
    try:
        m = COPILOT_CWD_RE.search(read_regular_file(os.path.join(sdir, "workspace.yaml"), 64 * 1024)
                                  .decode("utf-8", "replace"))
    except OSError:
        return None
    if not m:
        return None
    v = m.group(1)
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v


def find_copilot_transcript(info, home, runner=None):
    """Copilot 터미널 → (session_id, events.jsonl). 실측 1.0.114: ~/.copilot/session-state/<id>/events.jsonl.
    쓰는 동안 파일을 열어 두지 않는다. 살아 있는 세션 폴더에는 inuse.<pid>.lock이 있어 그 pid(또는 그 자식)의 세션을
    먼저 찾고, 없으면 workspace.yaml의 cwd가 같은 가장 최근 세션."""
    info = info or {}
    base = os.path.join(copilot_dir(home), "session-state")
    try:
        names = os.listdir(base)
    except OSError:
        return None, None
    entries = []
    for name in names:
        if not SESSION_ID_RE.match(name):
            continue
        try:
            st_ = os.stat(os.path.join(base, name, "events.jsonl"), follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(st_.st_mode):
            entries.append((st_.st_mtime, name))
    entries.sort(reverse=True)
    locks = {}  # 잠금 pid → 세션
    for _, name in entries:
        try:
            for f in os.listdir(os.path.join(base, name)):
                m = COPILOT_LOCK_RE.match(f)
                if m:
                    locks.setdefault(int(m.group(1)), name)
        except OSError:
            continue
    if locks:
        fg = info.get("foreground")
        pids = {v for v in (info.get("pid"), fg.get("pid") if isinstance(fg, dict) else None)
                if isinstance(v, int) and not isinstance(v, bool) and v > 0}
        hit = next((locks[p] for p in pids if p in locks), None)
        if hit is None:
            # npm으로 깐 copilot은 node 런처가 플랫폼 바이너리를 자식으로 띄우고, 잠금은 자식 pid다(실측 1.0.114)
            kids = [c for p in pids for c in _child_pids(p, runner or subprocess.run)]
            hit = next((locks[c] for c in kids if c in locks), None)
        if hit is not None:
            return hit, os.path.join(base, hit, "events.jsonl")
    cwd = live_cwd(info)
    if not cwd:
        return None, None
    want = {cwd, os.path.realpath(cwd)}
    for _, name in entries[:COPILOT_SCAN_SESSIONS]:
        if _copilot_workspace_cwd(os.path.join(base, name)) in want:
            return name, os.path.join(base, name, "events.jsonl")
    return None, None


QWEN_CHAT_RE = re.compile(r"^([0-9A-Za-z-]{8,64})\.jsonl$")


def qwen_dir(home):
    env = os.environ.get("QWEN_HOME")
    return os.path.expanduser(env) if env else os.path.join(home, ".qwen")


def _qwen_project(cwd):
    """Qwen sanitizeCwd: 영숫자가 아닌 글자를 모두 '-'로(윈도우는 소문자로 먼저). 실측 0.28.3."""
    return re.sub(r"[^a-zA-Z0-9]", "-", cwd.lower() if IS_WINDOWS else cwd)


def _qwen_chats(base, cwd):
    out = []
    for c in (cwd, os.path.realpath(cwd)):
        d = os.path.join(base, "projects", _qwen_project(c), "chats")
        if d not in out:
            out.append(d)
    return out


def find_qwen_transcript(info, home, runner=None):
    """Qwen 터미널 → (session_id, 기록 경로). 실측 0.28.3: $QWEN_HOME(기본 ~/.qwen)/projects/<cwd 변환>/chats/<id>.jsonl.
    실행 중에는 $QWEN_HOME/sessions/<pid>.json(sessionId, cwd)이 지금 세션을 알려 준다(/clear 뒤 새 세션도).
    파일을 열어 두지 않는다. 세션 파일이 없거나 그 기록이 아직 없으면 그 폴더의 가장 최근 기록."""
    info = info or {}
    base = qwen_dir(home)
    fg = info.get("foreground")
    pids = [v for v in (info.get("pid"), fg.get("pid") if isinstance(fg, dict) else None)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0]
    cwd = live_cwd(info)

    def session_of(pid):
        try:
            rec = json.loads(read_regular_file(os.path.join(base, "sessions", "%d.json" % pid), 64 * 1024)
                             .decode("utf-8", "replace"))
        except (OSError, ValueError):
            return None
        return rec if isinstance(rec, dict) else None
    sess = next((s for s in (session_of(p) for p in dict.fromkeys(pids)) if s), None)
    if sess is None and pids and os.path.isdir(os.path.join(base, "sessions")):
        # node 런처가 자기 자신을 자식으로 다시 띄우면 세션 파일은 자식 pid다(실측 0.28.3)
        kids = [c for p in dict.fromkeys(pids) for c in _child_pids(p, runner or subprocess.run)]
        sess = next((s for s in (session_of(c) for c in kids) if s), None)
    if sess is not None:
        sid, scwd = sess.get("sessionId"), sess.get("cwd")
        if isinstance(sid, str) and SESSION_ID_RE.match(sid) and isinstance(scwd, str) and scwd:
            for d in _qwen_chats(base, scwd):
                path = os.path.join(d, sid + ".jsonl")
                try:
                    if stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode):
                        return sid, path
                except OSError:
                    continue
        if isinstance(scwd, str) and scwd:
            cwd = scwd
    if not cwd:
        return None, None
    best = None
    for d in _qwen_chats(base, cwd):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for f in names:
            m = QWEN_CHAT_RE.match(f)
            if not m:
                continue
            path = os.path.join(d, f)
            try:
                st_ = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st_.st_mode) and (best is None or st_.st_mtime > best[0]):
                best = (st_.st_mtime, path, m.group(1))
    if best is None:
        return None, None
    return best[2], best[1]


# OpenCode 기록은 세션별 파일이 아니라 SQLite 하나다(실측 1.19.6): $XDG_DATA_HOME/opencode/opencode.db
# (기본 ~/.local/share/opencode/opencode.db, WAL). session(id ses_…, directory=cwd, parent_id=하위 에이전트),
# message(id, session_id, time_created, data JSON: role…), part(id, message_id, session_id, data JSON: type text·reasoning·
# tool·step-start…). 실행 중인 OpenCode가 계속 열어 두므로 읽기 전용(mode=ro)으로만 연다.
OPENCODE_SESSION_RE = re.compile(r"^ses_[0-9A-Za-z]{8,64}$")
OPENCODE_MAX_MESSAGES = 1000  # 대화 보기에 읽을 최근 메시지 수(넘으면 truncated)
OPENCODE_PREVIEW_MESSAGES = 40
OPENCODE_DB_TIMEOUT = 1.0
OPENCODE_HIDDEN_USER_PREFIXES = ("<system-reminder>",)
_opencode_preview_cache = {}  # (db 경로, 세션) → ((db·wal 크기·시각), 미리보기)


def opencode_db(home):
    env = os.environ.get("XDG_DATA_HOME")
    base = os.path.expanduser(env) if env else os.path.join(home, ".local", "share")
    return os.path.join(base, "opencode", "opencode.db")


def _opencode_query(path, sql, args=()):
    """읽기 전용으로 열어 한 번 묻고 닫는다. 못 열거나 실패하면 None."""
    try:
        import pathlib
        import sqlite3
    except ImportError:  # _sqlite3 없이 빌드된 Python
        return None
    try:
        if not stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode):
            return None
        con = sqlite3.connect(pathlib.Path(os.path.abspath(path)).as_uri() + "?mode=ro", uri=True,
                              timeout=OPENCODE_DB_TIMEOUT, check_same_thread=False)
    except (OSError, ValueError, sqlite3.Error):
        return None
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.Error:
        return None
    finally:
        con.close()


def find_opencode_transcript(info, home, runner=None):
    """OpenCode 터미널 → (session_id, opencode.db 경로). 그 폴더(session.directory)에서 가장 최근에 바뀐 최상위 세션."""
    cwd = live_cwd(info or {})
    if not cwd:
        return None, None
    path = opencode_db(home)
    rows = _opencode_query(path, "SELECT id FROM session WHERE directory IN (?, ?) AND parent_id IS NULL "
                                 "ORDER BY time_updated DESC LIMIT 1", (cwd, os.path.realpath(cwd)))
    if not rows or not isinstance(rows[0][0], str) or not OPENCODE_SESSION_RE.match(rows[0][0]):
        return None, None
    return rows[0][0], path


def _opencode_tool_summary(name, inp):
    fp = inp.get("filePath")
    if isinstance(fp, str) and fp.strip():
        return _cap(_tilde(fp.strip()), 200)
    return _tool_summary(name, inp)


def _parse_opencode_transcript(items, limit):
    """[(message data, [part data…])] → (turns, 잘렸는지). user는 text(OpenCode가 넣은 synthetic·system-reminder 숨김),
    assistant는 text·reasoning·tool(state.status completed → output, error → error, 그 밖은 대기). 실측 1.19.6."""
    turns = []
    for msg, parts in items:
        role = msg.get("role") if isinstance(msg, dict) else None
        out = []
        for pt in parts:
            if not isinstance(pt, dict):
                continue
            typ, text = pt.get("type"), pt.get("text")
            if role == "user":
                if typ == "text" and isinstance(text, str) and text.strip() and not pt.get("synthetic") \
                        and not text.lstrip().startswith(OPENCODE_HIDDEN_USER_PREFIXES):
                    out.append({"kind": "text", "text": _cap(text)})
            elif typ in ("text", "reasoning"):
                if isinstance(text, str) and text.strip():
                    out.append({"kind": "text" if typ == "text" else "thinking", "text": _cap(text)})
            elif typ == "tool":
                name = pt.get("tool") if isinstance(pt.get("tool"), str) else "?"
                s = pt.get("state") if isinstance(pt.get("state"), dict) else {}
                inp = s.get("input") if isinstance(s.get("input"), dict) else {}
                status = s.get("status")
                res = s.get("output") if status == "completed" else s.get("error") if status == "error" else None
                out.append({"kind": "tool", "name": name, "summary": _opencode_tool_summary(name, inp),
                            "input": _cap_obj(inp), "output": _cap(_strip_ansi(res)) if isinstance(res, str) else None,
                            "state": {"completed": "ok", "error": "error"}.get(status, "pending")})
        if role == "user" and out:
            turns.append({"role": "user", "parts": out})
        elif role == "assistant":
            _codex_add(turns, "assistant", out)
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


def read_opencode_transcript(path, sid, limit=50, max_messages=OPENCODE_MAX_MESSAGES):
    if not isinstance(sid, str) or not OPENCODE_SESSION_RE.match(sid):
        return [], False
    msgs = _opencode_query(path, "SELECT id, data FROM message WHERE session_id = ? "
                                 "ORDER BY time_created DESC, id DESC LIMIT ?", (sid, max_messages + 1))
    if not msgs:
        return [], False
    more = len(msgs) > max_messages
    msgs = list(reversed(msgs[:max_messages]))
    by_msg = {m[0]: [] for m in msgs}
    ids = list(by_msg)
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        rows = _opencode_query(path, "SELECT message_id, data FROM part WHERE session_id = ? AND message_id IN (%s) "
                                     "ORDER BY message_id, id" % ",".join("?" * len(chunk)), [sid] + chunk)
        for mid, data in rows or []:
            try:
                by_msg[mid].append(json.loads(data))
            except (ValueError, TypeError, KeyError):
                continue
    items = []
    for mid, data in msgs:
        try:
            items.append((json.loads(data), by_msg[mid]))
        except (ValueError, TypeError):
            continue
    turns, cut = _parse_opencode_transcript(items, limit)
    return turns, cut or more


def opencode_preview(path, sid):
    """목록 미리보기: 최근 메시지 몇 개만 읽어 마지막 assistant 글. db·wal이 안 바뀌었으면 기억한 값."""
    key = []
    for f in (path, path + "-wal"):
        try:
            st_ = os.stat(f, follow_symlinks=False)
            key.append((st_.st_mtime_ns, st_.st_size))
        except OSError:
            key.append(None)
    hit = _opencode_preview_cache.get((path, sid))
    if hit and hit[0] == key:
        return hit[1]
    turns, _ = read_opencode_transcript(path, sid, 0, max_messages=OPENCODE_PREVIEW_MESSAGES)
    pv = None
    for turn in reversed(turns):
        texts = [p["text"] for p in turn["parts"] if p.get("kind") == "text"] if turn["role"] == "assistant" else []
        if texts:
            pv = preview_clean(texts[-1])
            break
    if len(_opencode_preview_cache) > 200:
        _opencode_preview_cache.clear()
    _opencode_preview_cache[(path, sid)] = (key, pv)
    return pv


def grok_dir(home):
    env = os.environ.get("GROK_HOME")
    return os.path.expanduser(env) if env else os.path.join(home, ".grok")


def _grok_cwd_dirs(base, cwd):
    """그 폴더의 세션 폴더들: $GROK_HOME/sessions/<URL 인코딩 cwd>(실측 1.0.77: `%2FUsers%2Fme%2Fwork%2Fdemo`).
    인코딩이 조금 달라도 맞게 이름을 풀어 비교하고, 255바이트가 넘는 이름(slug+hash)은 안의 `.cwd` 파일로 맞춘다."""
    want = {cwd, os.path.realpath(cwd)}
    root = os.path.join(base, "sessions")
    out = []
    for c in want:
        d = os.path.join(root, urllib.parse.quote(c, safe=""))
        if d not in out and os.path.isdir(d) and not os.path.islink(d):
            out.append(d)
    if out:
        return out
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for name in names:
        d = os.path.join(root, name)
        if not os.path.isdir(d) or os.path.islink(d):
            continue
        if urllib.parse.unquote(name) in want:
            out.append(d)
            continue
        try:
            if read_regular_file(os.path.join(d, ".cwd"), 8192).decode("utf-8", "replace").strip() in want:
                out.append(d)
        except OSError:
            continue
    return out


def _grok_updates(d):
    """세션 폴더 → (session_id, updates.jsonl 경로) 또는 None."""
    sid = os.path.basename(d)
    path = os.path.join(d, "updates.jsonl")
    if not SESSION_ID_RE.match(sid):
        return None
    try:
        if not stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode):
            return None
    except OSError:
        return None
    return sid, path


def _lsof_grok(pid, base, runner):
    """grok이 세션 동안 열어 두는 `sessions/<cwd>/<id>/events.jsonl`(실측 1.0.77) → 그 세션의 updates.jsonl."""
    exe = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(p)), None)
    if not exe:
        return None
    try:
        r = runner([exe, "-a", "-p", str(int(pid)), "-Fn"], capture_output=True, text=True,
                   timeout=HC_TIMEOUT, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    root = os.path.realpath(os.path.join(base, "sessions"))
    for ln in (r.stdout or "").splitlines():
        if not ln.startswith("n") or os.path.basename(ln[1:]) != "events.jsonl":
            continue
        d = os.path.dirname(ln[1:])
        if os.path.realpath(os.path.dirname(os.path.dirname(d))) != root:
            continue
        hit = _grok_updates(d)
        if hit:
            return hit
    return None


def find_grok_transcript(info, home, runner=None):
    """Grok 터미널 → (session_id, updates.jsonl 경로). 실측 1.0.77: $GROK_HOME(기본 ~/.grok)/sessions/<URL 인코딩 cwd>/
    <세션 id>/updates.jsonl(ACP 알림 기록). 지금 세션은 grok이 열어 둔 events.jsonl(lsof)로, 못 보면 그 폴더의 최근 기록."""
    info = info or {}
    runner = runner or subprocess.run
    base = grok_dir(home)
    fg = info.get("foreground")
    pids = [v for v in (info.get("pid"), fg.get("pid") if isinstance(fg, dict) else None)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0]
    if not IS_WINDOWS:
        for pid in dict.fromkeys(pids):
            hit = _lsof_grok(pid, base, runner)
            if hit:
                return hit
    cwd = live_cwd(info)
    if not cwd:
        return None, None
    best = None
    for cd in _grok_cwd_dirs(base, cwd):
        try:
            names = os.listdir(cd)
        except OSError:
            continue
        for name in names:
            hit = _grok_updates(os.path.join(cd, name))
            if not hit:
                continue
            try:
                mt = os.stat(hit[1], follow_symlinks=False).st_mtime
            except OSError:
                continue
            if best is None or mt > best[0]:
                best = (mt, hit)
    return best[1] if best else (None, None)


# Cursor 기록(실측 2026.11.19): ~/.cursor/chats/<md5(cwd)>/<chatId>/store.db(SQLite, WAL, 세션 동안 열어 둔다).
# blobs(id = 내용 sha256 hex, data), meta(key '0' = hex로 적은 JSON {latestRootBlobId, name, mode, …}).
# root blob(protobuf)의 field 1 반복이 메시지 blob id(32바이트) 순서 목록이고 메시지 blob은 AI SDK 모양 JSON
# (role system/user/assistant/tool, content: text·reasoning·tool-call·tool-result). 읽기 전용으로만 연다.
# 같은 대화의 agent-transcripts/<id>.jsonl은 도구 결과·거절이 없어 쓰지 않는다.
CURSOR_CHAT_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
CURSOR_MAX_MESSAGES = 1000
CURSOR_PREVIEW_MESSAGES = 40
CURSOR_USER_QUERY_RE = re.compile(r"<user_query>\n?(.*?)\n?</user_query>", re.S)
_cursor_preview_cache = {}  # (db 경로, 대화) → ((db·wal 크기·시각), 미리보기)


def cursor_dir(home):
    return os.path.join(home, ".cursor")


def _cursor_chat_dirs(base, cwd):
    out = []
    for c in dict.fromkeys((cwd, os.path.realpath(cwd))):
        out.append(os.path.join(base, "chats", hashlib.md5(c.encode("utf-8")).hexdigest()))
    return out


def _cursor_store(d):
    """대화 폴더 → (chatId, store.db 경로) 또는 None."""
    cid = os.path.basename(d)
    path = os.path.join(d, "store.db")
    if not CURSOR_CHAT_RE.match(cid):
        return None
    try:
        if not stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode):
            return None
    except OSError:
        return None
    return cid, path


def _lsof_cursor(pid, base, runner):
    exe = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(p)), None)
    if not exe:
        return None
    try:
        r = runner([exe, "-a", "-p", str(int(pid)), "-Fn"], capture_output=True, text=True,
                   timeout=HC_TIMEOUT, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    root = os.path.realpath(os.path.join(base, "chats"))
    for ln in (r.stdout or "").splitlines():
        if not ln.startswith("n") or os.path.basename(ln[1:]) != "store.db":
            continue
        d = os.path.dirname(ln[1:])
        if os.path.realpath(os.path.dirname(os.path.dirname(d))) != root:
            continue
        hit = _cursor_store(d)
        if hit:
            return hit
    return None


def _mtime_with_wal(path):
    best = None
    for f in (path, path + "-wal"):
        try:
            mt = os.stat(f, follow_symlinks=False).st_mtime
        except OSError:
            continue
        best = mt if best is None else max(best, mt)
    return best


def find_cursor_transcript(info, home, runner=None):
    """Cursor 터미널 → (chatId, store.db 경로). 지금 대화는 cursor-agent가 열어 둔 store.db(lsof)로,
    못 보면 그 폴더(md5(cwd)) 대화 중 가장 최근에 바뀐 것."""
    info = info or {}
    runner = runner or subprocess.run
    base = cursor_dir(home)
    fg = info.get("foreground")
    pids = [v for v in (info.get("pid"), fg.get("pid") if isinstance(fg, dict) else None)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0]
    if not IS_WINDOWS:
        for pid in dict.fromkeys(pids):
            hit = _lsof_cursor(pid, base, runner)
            if hit:
                return hit
    cwd = live_cwd(info)
    if not cwd:
        return None, None
    best = None
    for cd in _cursor_chat_dirs(base, cwd):
        try:
            names = os.listdir(cd)
        except OSError:
            continue
        for name in names:
            hit = _cursor_store(os.path.join(cd, name))
            mt = _mtime_with_wal(hit[1]) if hit else None
            if mt is not None and (best is None or mt > best[0]):
                best = (mt, hit)
    return best[1] if best else (None, None)


def _pb_fields(buf):
    """protobuf 메시지를 얕게 훑는다: [(field, wire type, 값)]. 깨졌으면 거기까지."""
    out = []
    i, n = 0, len(buf)

    def varint(i):
        v = shift = 0
        while i < n:
            b = buf[i]
            i += 1
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                return v, i
            shift += 7
            if shift > 63:
                break
        raise ValueError("varint")
    try:
        while i < n:
            key, i = varint(i)
            field, wt = key >> 3, key & 7
            if wt == 0:
                v, i = varint(i)
            elif wt == 1:
                v, i = buf[i:i + 8], i + 8
            elif wt == 2:
                ln, i = varint(i)
                if i + ln > n:
                    break
                v, i = buf[i:i + ln], i + ln
            elif wt == 5:
                v, i = buf[i:i + 4], i + 4
            else:
                break
            out.append((field, wt, v))
    except ValueError:
        pass
    return out


def _cursor_user_text(content):
    """사용자 메시지에서 <user_query> 안 글만(시스템이 넣은 user_info·system_reminder·첨부는 숨김)."""
    if isinstance(content, str):
        raw = content
    elif isinstance(content, list):
        raw = "\n".join(c.get("text") for c in content
                        if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str))
    else:
        return None
    qs = [q.strip() for q in CURSOR_USER_QUERY_RE.findall(raw) if q.strip()]
    return "\n\n".join(qs) or None


def _parse_cursor_messages(msgs, limit):
    """AI SDK 모양 메시지 목록 → (turns, 잘렸는지). 도구 결과(role tool)는 같은 toolCallId 호출에 붙인다.
    거절은 결과 "Rejected: <사용자 글>"과 highLevelToolCallResult.output.rejected(실측)."""
    turns = []
    calls = {}
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role, content = m.get("role"), m.get("content")
        if role == "user":
            text = _cursor_user_text(content)
            if text:
                turns.append({"role": "user", "parts": [{"kind": "text", "text": _cap(text)}]})
        elif role == "assistant" and isinstance(content, list):
            out = []
            for c in content:
                if not isinstance(c, dict):
                    continue
                typ = c.get("type")
                if typ in ("text", "reasoning") and isinstance(c.get("text"), str) and c["text"].strip():
                    out.append({"kind": "text" if typ == "text" else "thinking", "text": _cap(c["text"])})
                elif typ == "tool-call":
                    name = c.get("toolName") if isinstance(c.get("toolName"), str) else "?"
                    args = c.get("args") if isinstance(c.get("args"), dict) else {}
                    if name == "CallDynamicTool" and isinstance(args.get("toolName"), str):
                        name = args["toolName"]  # TodoWrite·SwitchMode 등은 CallDynamicTool로 불린다
                        args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
                    part = {"kind": "tool", "name": name, "summary": _tool_summary(name, args),
                            "input": _cap_obj(args), "output": None, "state": "pending"}
                    if isinstance(c.get("toolCallId"), str):
                        calls[c["toolCallId"]] = part
                    out.append(part)
            _codex_add(turns, "assistant", out)
        elif role == "tool" and isinstance(content, list):
            hl = ((m.get("providerOptions") or {}).get("cursor") or {}).get("highLevelToolCallResult") \
                if isinstance(m.get("providerOptions"), dict) else None
            hl = hl if isinstance(hl, dict) else {}
            outp = hl.get("output") if isinstance(hl.get("output"), dict) else {}
            bad = bool(hl.get("isError")) or "rejected" in outp or "error" in outp
            for c in content:
                if not isinstance(c, dict) or c.get("type") != "tool-result":
                    continue
                part = calls.get(c.get("toolCallId"))
                if part is None:
                    continue
                res = c.get("result")
                if not isinstance(res, str):
                    res = json.dumps(res, ensure_ascii=False) if res is not None else None
                part["output"] = _cap(_strip_ansi(res)) if res is not None else None
                part["state"] = "error" if bad or (res or "").startswith("Rejected") else "ok"
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


def read_cursor_transcript(path, sid, limit=50, max_messages=CURSOR_MAX_MESSAGES):
    if not isinstance(sid, str) or not CURSOR_CHAT_RE.match(sid):
        return [], False
    rows = _opencode_query(path, "SELECT value FROM meta WHERE key = '0'")
    try:
        raw = rows[0][0]
        raw = raw.decode("ascii") if isinstance(raw, bytes) else raw
        meta = json.loads(bytes.fromhex(raw).decode("utf-8"))
        root_id = meta["latestRootBlobId"]
        if not isinstance(root_id, str) or not re.match(r"^[0-9a-fA-F]{64}$", root_id):
            return [], False
    except (TypeError, IndexError, ValueError, KeyError, AttributeError):
        return [], False
    rows = _opencode_query(path, "SELECT data FROM blobs WHERE id = ?", (root_id,))
    if not rows or not isinstance(rows[0][0], (bytes, bytearray)):
        return [], False
    ids = [bytes(v).hex() for f, wt, v in _pb_fields(bytes(rows[0][0])) if f == 1 and wt == 2 and len(v) == 32]
    more = len(ids) > max_messages
    ids = ids[-max_messages:]
    data = {}
    uniq = list(dict.fromkeys(ids))
    for k in range(0, len(uniq), 500):
        chunk = uniq[k:k + 500]
        for bid, blob in _opencode_query(path, "SELECT id, data FROM blobs WHERE id IN (%s)"
                                         % ",".join("?" * len(chunk)), chunk) or []:
            data[bid] = blob
    msgs = []
    for bid in ids:
        blob = data.get(bid)
        try:
            msgs.append(json.loads(bytes(blob).decode("utf-8") if isinstance(blob, (bytes, bytearray)) else blob))
        except (TypeError, ValueError, UnicodeDecodeError):
            continue
    turns, cut = _parse_cursor_messages(msgs, limit)
    return turns, cut or more


def cursor_preview(path, sid):
    """목록 미리보기: 최근 메시지 몇 개만 읽어 마지막 assistant 글. db·wal이 안 바뀌었으면 기억한 값."""
    key = []
    for f in (path, path + "-wal"):
        try:
            st_ = os.stat(f, follow_symlinks=False)
            key.append((st_.st_mtime_ns, st_.st_size))
        except OSError:
            key.append(None)
    hit = _cursor_preview_cache.get((path, sid))
    if hit and hit[0] == key:
        return hit[1]
    turns, _ = read_cursor_transcript(path, sid, 0, max_messages=CURSOR_PREVIEW_MESSAGES)
    pv = None
    for turn in reversed(turns):
        texts = [p["text"] for p in turn["parts"] if p.get("kind") == "text"] if turn["role"] == "assistant" else []
        if texts:
            pv = preview_clean(texts[-1])
            break
    if len(_cursor_preview_cache) > 200:
        _cursor_preview_cache.clear()
    _cursor_preview_cache[(path, sid)] = (key, pv)
    return pv


# ---- Amp 대화 기록. 본문은 Amp 서버(ampcode.com)에만 있다(실측 0.0.1795233642). 로컬에는 스레드별 운영 로그
# $XDG_CACHE_HOME/amp/logs/threads/<T-id>.log만 있고 amp가 세션 동안 쓰기로 열어 둔다(lsof로 스레드 ID).
# lsof가 없거나(Windows) 못 찾으면 `amp threads list --json`(1.2초 안팎, [{id, title, updated, tree: "file:///<폴더>",
# messageCount}])에서 그 터미널 폴더의 가장 최근 스레드를 고른다.
# 본문은 `amp threads export <T-id>`(JSON, 0.6초 안팎)로 읽는다. 실행 비용 때문에 대화 보기 요청 때만 부르고
# 목록 미리보기에는 쓰지 않는다. 실행 파일은 허용 목록 이름(AGENT_BY_ID)을 find_executable로 찾고 인자는 검증한 id만.
AMP_THREAD_RE = re.compile(r"^T-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
AMP_EXPORT_TIMEOUT = 8.0
AMP_EXPORT_TTL = 5.0  # 같은 스레드 export를 다시 쓰는 시간(초)
AMP_EXPORT_MAX = 16 * 1024 * 1024
AMP_SUGGESTED_RE = re.compile(r"\s*<suggested-replies>.*?</suggested-replies>\s*", re.S)
AMP_LIST_LIMIT = 50
AMP_LIST_TTL = 5.0  # threads list를 다시 쓰는 시간(초)
_amp_export_cache = {}  # (exe, id) → (시각, dict)
_amp_list_cache = {}    # exe → (시각, list)
_amp_export_lock = threading.Lock()


def _lsof_exe():
    return next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.path.exists(p)), None)


def _lsof_amp(pid, runner):
    exe = _lsof_exe()
    if not exe:
        return None
    try:
        r = runner([exe, "-a", "-p", str(int(pid)), "-Fn"], capture_output=True, text=True,
                   timeout=HC_TIMEOUT, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for ln in (r.stdout or "").splitlines():
        if not ln.startswith("n"):
            continue
        path = ln[1:].replace("\\", "/")
        name = path.rsplit("/", 1)[-1]
        if not name.endswith(".log") or not path[:-len(name)].endswith("/amp/logs/threads/"):
            continue
        if AMP_THREAD_RE.match(name[:-4]):
            return name[:-4]
    return None


def amp_executable(home):
    return find_executable(AGENT_BY_ID["amp"][2], agent_search_dirs(home))


def _amp_tree_path(tree, win=IS_WINDOWS):
    """threads list의 tree("file:///Users/me/demo", Windows "file:///C:/…") → 폴더 경로 또는 None."""
    if not isinstance(tree, str) or not tree.startswith("file://"):
        return None
    p = urllib.parse.unquote(tree[len("file://"):])
    if win:
        if re.match(r"^/[A-Za-z]:", p):
            return p[1:]
        return "//" + p if p and not p.startswith("/") else None  # file://server/share → UNC
    return p if p.startswith("/") else None


def _amp_same_dir(a, b, win=IS_WINDOWS):
    """같은 폴더인가. Windows는 대소문자·구분자·끝 구분자를 무시한다."""
    if win:
        def f(x):
            return ntpath.normcase(ntpath.normpath(x)).rstrip("\\")
    else:
        def f(x):
            return os.path.normcase(os.path.realpath(x))
    return f(a) == f(b)


def amp_latest_thread_in(cwd, exe, runner=None, clock=time.monotonic):
    """`amp threads list --json`에서 cwd 폴더(tree)의 가장 최근(updated) 스레드 ID. 없거나 실패하면 None.
    목록은 AMP_LIST_TTL 동안 기억한 값."""
    if not isinstance(cwd, str) or not cwd or not is_abs_path(cwd):
        return None
    if not isinstance(exe, str) or not is_abs_path(exe) or not os.path.isfile(exe):
        return None
    now = clock()
    with _amp_export_lock:
        hit = _amp_list_cache.get(exe)
    if hit and now - hit[0] < AMP_LIST_TTL:
        rows = hit[1]
    else:
        runner = runner or subprocess.run
        try:
            r = runner([exe, "threads", "list", "--json", "--limit", str(AMP_LIST_LIMIT)], capture_output=True,
                       text=True, timeout=AMP_EXPORT_TIMEOUT, shell=False, **subprocess_kwargs(text=True))
        except (OSError, subprocess.TimeoutExpired):
            return None
        out = r.stdout if isinstance(r.stdout, str) else ""
        if getattr(r, "returncode", 0) != 0 or not out or len(out) > AMP_EXPORT_MAX:
            return None
        try:
            rows = json.loads(out)
        except ValueError:
            return None
        if not isinstance(rows, list):
            return None
        with _amp_export_lock:
            if len(_amp_list_cache) > 10:
                _amp_list_cache.clear()
            _amp_list_cache[exe] = (now, rows)
    best = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        tid, updated, path = row.get("id"), row.get("updated"), _amp_tree_path(row.get("tree"))
        if not isinstance(tid, str) or not AMP_THREAD_RE.match(tid) or not isinstance(updated, str) or not path:
            continue
        if _amp_same_dir(path, cwd) and (best is None or updated > best[0]):
            best = (updated, tid)
    return best[1] if best else None


def find_amp_transcript(info, home, runner=None):
    """Amp 터미널 → (스레드 ID, amp 실행 파일 경로). 스레드는 amp가 열어 둔 운영 로그(lsof)로 먼저 찾고, lsof가 없거나
    못 찾으면 threads list에서 그 터미널 폴더의 가장 최근 스레드(같은 폴더에 Amp 둘이면 최근 것). 실행 파일을 못 찾으면
    경로 None(대화 보기 빈 목록)."""
    info = info or {}
    runner = runner or subprocess.run
    fg = info.get("foreground")
    pids = [v for v in (info.get("pid"), fg.get("pid") if isinstance(fg, dict) else None)
            if isinstance(v, int) and not isinstance(v, bool) and v > 0]
    for pid in dict.fromkeys(pids):
        tid = _lsof_amp(pid, runner)
        if tid:
            return tid, amp_executable(home)
    exe = amp_executable(home)
    tid = amp_latest_thread_in(info.get("cwd"), exe, runner=runner) if exe else None
    return (tid, exe) if tid else (None, None)


def amp_thread_export(exe, thread_id, runner=None, clock=time.monotonic):
    """`amp threads export <id>` → dict 또는 None. 같은 스레드는 AMP_EXPORT_TTL 동안 기억한 값."""
    if not isinstance(thread_id, str) or not AMP_THREAD_RE.match(thread_id):
        return None
    if not isinstance(exe, str) or not is_abs_path(exe) or not os.path.isfile(exe):
        return None
    now = clock()
    with _amp_export_lock:
        hit = _amp_export_cache.get((exe, thread_id))
        if hit and now - hit[0] < AMP_EXPORT_TTL:
            return hit[1]
    runner = runner or subprocess.run
    try:
        r = runner([exe, "threads", "export", thread_id], capture_output=True, text=True,
                   timeout=AMP_EXPORT_TIMEOUT, shell=False, **subprocess_kwargs(text=True))
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout if isinstance(r.stdout, str) else ""
    if getattr(r, "returncode", 0) != 0 or not out or len(out) > AMP_EXPORT_MAX:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("id") != thread_id or not isinstance(data.get("messages"), list):
        return None
    with _amp_export_lock:
        if len(_amp_export_cache) > 50:
            _amp_export_cache.clear()
        _amp_export_cache[(exe, thread_id)] = (now, data)
    return data


def _amp_tool_output(run):
    res = run.get("result")
    if isinstance(res, str):
        return res
    if isinstance(res, dict):
        if isinstance(res.get("output"), str):
            return res["output"]
        if isinstance(res.get("summary"), str):
            return res["summary"]
    if res is None:
        return None
    return json.dumps(res, ensure_ascii=False)


def _parse_amp_thread(data, limit):
    """export JSON(실측): messages[] = {role: user|assistant, content: [text | thinking | tool_use{id,name,input} |
    tool_result{toolUseID, run{status, result}}]}. tool_result는 user 메시지에 오지만 도구 줄에 붙인다."""
    turns, tools = [], {}
    for m in data.get("messages") or []:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        role = m["role"]
        parts = []
        for c in m.get("content") if isinstance(m.get("content"), list) else []:
            if not isinstance(c, dict):
                continue
            t = c.get("type")
            if t == "text" and isinstance(c.get("text"), str):
                text = AMP_SUGGESTED_RE.sub("\n", c["text"]).strip() if role == "assistant" else c["text"]
                if text.strip():
                    parts.append({"kind": "text", "text": _cap(text)})
            elif t == "thinking" and role == "assistant" and isinstance(c.get("thinking"), str) and c["thinking"].strip():
                parts.append({"kind": "thinking", "text": _cap(c["thinking"])})
            elif t == "tool_use" and role == "assistant":
                name = c.get("name") if isinstance(c.get("name"), str) else "?"
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                tool = {"kind": "tool", "name": name, "summary": _tool_summary(name, inp), "input": _cap_obj(inp),
                        "output": None, "state": "pending"}
                if isinstance(c.get("id"), str):
                    tools[c["id"]] = tool
                parts.append(tool)
            elif t == "tool_result":
                tool = tools.get(c.get("toolUseID"))
                run = c.get("run") if isinstance(c.get("run"), dict) else {}
                if tool is None or run.get("status") in (None, "in-progress", "queued", "blocked-on-user"):
                    continue
                v = _amp_tool_output(run)
                tool["output"] = _cap(_strip_ansi(v)) if isinstance(v, str) else None
                res = run.get("result")
                code = res.get("exitCode") if isinstance(res, dict) else None
                bad = run.get("status") != "done" \
                    or (isinstance(code, int) and not isinstance(code, bool) and code != 0) \
                    or (isinstance(res, str) and res.startswith("Tool rejected"))
                tool["state"] = "error" if bad else "ok"
        if role == "user":
            if parts:
                turns.append({"role": "user", "parts": parts})
        else:
            _codex_add(turns, "assistant", parts)
    cut = len(turns) > limit
    return turns[-limit:] if limit else turns, cut


def read_amp_transcript(exe, thread_id, limit=50):
    data = amp_thread_export(exe, thread_id)
    if data is None:
        return [], False
    return _parse_amp_thread(data, limit)


def find_agent_transcript(info, home, runner=None):
    return agent_spec(agent_kind(info))["transcript"](info, home, runner=runner)


def read_transcript(path, limit=50):
    data = read_regular_file(path, TRANSCRIPT_TAIL, tail=True)
    try:
        size = os.stat(path, follow_symlinks=False).st_size
    except OSError:
        size = 0
    turns, cut = parse_transcript(data.decode("utf-8", "replace").split("\n"), limit)
    return turns, cut or size > TRANSCRIPT_TAIL


CONTEXT_TAIL = 512 * 1024


def _context_tail_lines(path):
    try:
        data = read_regular_file(path, CONTEXT_TAIL, tail=True)
    except OSError:
        return []
    return data.decode("utf-8", "replace").split("\n")


# ACP(claude-agent-acp)가 usage_update로 알려 준 모델별 맥락 창 {모델 id: size}. Claude Code가 결과의 modelUsage로 확정한
# 값이라(계정·요금제마다 1M 여부가 다르다) 기록 파일 계산보다 맞다. AcpManager가 채우고 acp_sessions.json에 남긴다.
CLAUDE_CONTEXT_SEEN = {}


def claude_context_window(model, used, home):
    """Claude 맥락 창 크기. 설정 model에 [1m]이 있으면 1M, ACP가 이 모델의 창을 알려 줬으면 그 값, 모르면 used가
    20만을 넘을 때만 1M(넘었다면 1M 창이다)."""
    setting = None
    try:
        with open(os.path.join(home, ".claude", "settings.json"), "rb") as f:
            d = json.loads(f.read(1 << 20).decode("utf-8", "replace"))
        if isinstance(d, dict) and isinstance(d.get("model"), str):
            setting = d["model"]
    except (OSError, ValueError):
        pass
    for m in (setting, model):
        if isinstance(m, str) and "[1m]" in m.lower():
            return 1_000_000
    seen = CLAUDE_CONTEXT_SEEN.get(model) if isinstance(model, str) else None
    if seen:
        return max(seen, used)
    return 1_000_000 if used > 200_000 else 200_000


def claude_context(path, home):
    """Claude jsonl 끝부분의 마지막 assistant usage -> {used,size,agent} 또는 None."""
    for line in reversed(_context_tail_lines(path)):
        rec = _usage_parse_line(line.encode("utf-8"))
        if rec is None:
            continue
        used = rec[3] + rec[5] + rec[6]
        return {"used": used, "size": claude_context_window(rec[2], used, home), "agent": "claude"}
    return None


def codex_context(path):
    """Codex rollout 끝부분의 마지막 token_count(info가 null이면 그 앞) -> {used,size,agent} 또는 None."""
    for line in reversed(_context_tail_lines(path)):
        if '"token_count"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        info = p.get("info") if isinstance(p, dict) and p.get("type") == "token_count" else None
        if not isinstance(info, dict):
            continue
        last = info.get("last_token_usage")
        used = last.get("total_tokens") if isinstance(last, dict) else None  # Codex TUI의 맥락 사용량과 같은 값
        if not isinstance(used, int) or isinstance(used, bool) or used < 0:
            continue
        size = info.get("model_context_window")
        size = size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else None
        return {"used": used, "size": size, "agent": "codex"}
    return None


# ---------------------------------------------------------------- 상태 줄(모델·캐시 적중·권한 모드·노력)

_CLAUDE_MODEL_RE = re.compile(r"^claude-(?:(\d+)(?:-(\d+))?-)?(opus|sonnet|haiku|fable)(?:-(\d{1,2})(?:-(\d{1,2}))?)?"
                              r"(?:-\d{8})?(?:\[1m\])?$", re.I)


def model_label(model):
    """표시용 모델 이름: claude-opus-5-5 → "Opus 5.5", claude-3-5-sonnet-20241022 → "Sonnet 3.5". 모르는 이름은 그대로."""
    if not isinstance(model, str) or not model.strip() or model.startswith("<"):
        return None
    m = _CLAUDE_MODEL_RE.match(model.strip())
    if not m:
        return model.strip()[:40]
    old_major, old_minor, fam, major, minor = m.groups()
    major, minor = (major, minor) if major else (old_major, old_minor)
    ver = major + ("." + minor if minor else "") if major else ""
    return (fam.capitalize() + (" " + ver if ver else ""))


def _pct(part, whole):
    return round(part * 100 / whole) if whole > 0 else None


def _short_str(v, n=64):
    return v if isinstance(v, str) and 0 < len(v) <= n else None


# 세션 평균 캐시 적중과 마지막 권한 모드: 파일마다 읽은 끝 위치와 합계를 두고 늘어난 부분만 더 읽는다(권한 모드는
# 세션 첫 줄에만 있기도 해서 끝부분만으로는 못 찾는다). {경로: {"ino", "pos", "keys", "read", "total", "mode"}}
_CLAUDE_SCAN = {}
_CLAUDE_SCAN_MAX = 64
_CLAUDE_SCAN_LOCK = threading.Lock()


def _claude_scan_lines(c, f):
    while True:
        ln = f.readline()
        if not ln:
            return
        if not ln.endswith(b"\n"):
            try:
                json.loads(ln.decode("utf-8", "replace"))
            except ValueError:
                return  # 쓰다 만 줄
        c["pos"] += len(ln)
        if b'"permissionMode"' in ln:
            try:
                d = json.loads(ln.decode("utf-8", "replace"))
            except ValueError:
                d = None
            if isinstance(d, dict) and _short_str(d.get("permissionMode")):
                c["mode"] = d["permissionMode"]
        rec = _usage_parse_line(ln)
        if rec is None:
            continue
        key, _ts, _m, inp, _out, cr, cw = rec
        if key is not None:
            if key in c["keys"]:
                continue  # 한 응답이 여러 줄로 나뉘어 같은 usage가 되풀이된다
            c["keys"].add(key)
        c["read"] += cr
        c["total"] += inp + cr + cw


def claude_scan(path):
    """Claude jsonl 전체 -> (캐시 적중 평균 % 또는 None, 마지막 permissionMode 또는 None).
    평균은 assistant usage 합의 cache_read/(input+cache_read+cache_creation)."""
    try:
        st = os.stat(path)
    except OSError:
        return None, None
    with _CLAUDE_SCAN_LOCK:
        c = _CLAUDE_SCAN.get(path)
        if c is None or c["ino"] != st.st_ino or st.st_size < c["pos"]:
            c = {"ino": st.st_ino, "pos": 0, "keys": set(), "read": 0, "total": 0, "mode": None}
        if st.st_size > c["pos"]:
            try:
                with open(path, "rb") as f:
                    f.seek(c["pos"])
                    _claude_scan_lines(c, f)
            except OSError:
                return None, None
        _CLAUDE_SCAN.pop(path, None)
        _CLAUDE_SCAN[path] = c
        while len(_CLAUDE_SCAN) > _CLAUDE_SCAN_MAX:
            _CLAUDE_SCAN.pop(next(iter(_CLAUDE_SCAN)))
        return _pct(c["read"], c["total"]), c["mode"]


def claude_status(path):
    """Claude jsonl -> {model, model_label, cache_hit, cache_hit_avg, permission_mode, effort} (모르는 값은 None) 또는 None.
    모델·노력·캐시는 끝부분의 마지막 assistant 응답, 평균·권한 모드(permissionMode가 있는 마지막 줄)는 파일 전체."""
    model = effort = hit = None
    for line in reversed(_context_tail_lines(path)):
        if '"assistant"' not in line or '"usage"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        msg = d.get("message") if isinstance(d, dict) else None
        if d.get("type") != "assistant" or not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict) \
                or not model_label(msg.get("model")):
            continue
        model = msg["model"][:128]
        effort = _short_str(d.get("effort"), 16)
        u = msg["usage"]
        cr = _usage_int(u.get("cache_read_input_tokens"))
        hit = _pct(cr, _usage_int(u.get("input_tokens")) + cr + _usage_int(u.get("cache_creation_input_tokens")))
        break
    avg, mode = claude_scan(path)
    if model is None and mode is None:
        return None
    return {"model": model, "model_label": model_label(model), "cache_hit": hit, "cache_hit_avg": avg,
            "permission_mode": mode, "effort": effort}


def codex_status(path):
    """Codex rollout -> 상태 dict 또는 None. 모델·노력·승인 정책은 마지막 turn_context, 캐시는 마지막 token_count
    (input_tokens에 cached_input_tokens가 들어 있다). approval never + danger-full-access는 bypassPermissions로 낸다."""
    tc = info = None
    for line in reversed(_context_tail_lines(path)):
        if tc is None and '"turn_context"' in line or info is None and '"token_count"' in line:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            p = d.get("payload") if isinstance(d, dict) else None
            if not isinstance(p, dict):
                continue
            if tc is None and d.get("type") == "turn_context":
                tc = p
            elif info is None and p.get("type") == "token_count" and isinstance(p.get("info"), dict):
                info = p["info"]
        if tc is not None and info is not None:
            break
    if tc is None and info is None:
        return None
    tc = tc or {}
    model = _short_str(tc.get("model"), 128)
    mode = _short_str(tc.get("approval_policy"))
    sb = tc.get("sandbox_policy")
    if mode == "never" and isinstance(sb, dict) and sb.get("type") == "danger-full-access":
        mode = "bypassPermissions"

    def hit(u):
        if not isinstance(u, dict):
            return None
        return _pct(_usage_int(u.get("cached_input_tokens")), _usage_int(u.get("input_tokens")))
    info = info or {}
    return {"model": model, "model_label": model_label(model), "cache_hit": hit(info.get("last_token_usage")),
            "cache_hit_avg": hit(info.get("total_token_usage")), "permission_mode": mode,
            "effort": _short_str(tc.get("effort"), 16)}


def codex_turn_error(path):
    """Codex rollout의 마지막 턴 끝(task_complete)에 오류가 있으면 그 문구(모델 미지원·사용 한도 등), 없으면 None."""
    for line in reversed(_context_tail_lines(path)):
        if '"task_complete"' not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        if not isinstance(p, dict) or p.get("type") != "task_complete":
            continue
        err = p.get("error")
        msg = err.get("message") if isinstance(err, dict) else None
        return msg.strip()[:300] if isinstance(msg, str) and msg.strip() else None
    return None


# ---------------------------------------------------------------- 목록 미리보기(마지막 응답)

PREVIEW_MAX = 160
PREVIEW_TAIL = 256 * 1024
PREVIEW_SESSION_TTL = 30.0
_preview_by_file = {}  # jsonl 경로 → ((mtime_ns, size), preview)
_preview_by_pid = {}   # pid → (만료 시각, (sid, path))


def preview_clean(text, limit=PREVIEW_MAX):
    """마크다운 기호를 대충 걷고 공백을 한 칸으로 합쳐 limit자 안팎으로 자른다."""
    t = re.sub(r"```[^\n]*", " ", text)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"(?m)^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+", "", t)
    t = re.sub(r"(\*\*|__|~~)", "", t)
    t = re.sub(r"(?m)^\s*([-*_]\s*){3,}$", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        t = t[:limit].rstrip() + "…"
    return t or None


def preview_from_lines(lines):
    """jsonl 줄들에서 마지막 assistant 텍스트(thinking·tool 제외)."""
    turns, _ = parse_transcript(lines, 0)
    for turn in reversed(turns):
        if turn["role"] != "assistant":
            continue
        texts = [p["text"] for p in turn["parts"] if p.get("kind") == "text"]
        if texts:
            return preview_clean(texts[-1])
    return None


def preview_for_path(path):
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _preview_by_file.get(path)
    if hit and hit[0] == key:
        return hit[1]
    pv = None
    # 진행 중에는 끝부분이 도구 호출·큰 도구 결과뿐이라 마지막 말이 256KB 밖에 있을 수 있다.
    # 이전에 구한 값이 있으면 그것을 쓰고(파일이 커져도 마지막 말은 그대로일 때가 많다), 없으면 창을 넓혀 가며 찾는다.
    for size in (PREVIEW_TAIL, PREVIEW_TAIL * 8, PREVIEW_TAIL * 32):
        try:
            data = read_regular_file(path, size, tail=True)
        except OSError:
            return None
        pv = preview_from_lines(data.decode("utf-8", "replace").split("\n"))
        if pv or st.st_size <= size:  # 찾았거나 파일 전체를 읽었다
            break
    if pv is None and hit:
        pv = hit[1]
    if len(_preview_by_file) > 200:
        _preview_by_file.clear()
    _preview_by_file[path] = (key, pv)
    return pv


def terminal_preview(info, home, runner=None, now=None):
    """Claude 터미널 한 개의 미리보기. 실패하면 None(목록 전체에 영향 없음)."""
    try:
        pid = (info or {}).get("pid")
        if not isinstance(pid, int):
            fg = (info or {}).get("foreground")
            pid = fg.get("pid") if isinstance(fg, dict) else None
        now = time.monotonic() if now is None else now
        spec = agent_spec(agent_kind(info))
        if "preview" in spec and spec["preview"] is None:
            return None  # 미리보기가 없는 에이전트(Amp: 기록 찾기에 lsof·threads list를 부른다)
        hit = _preview_by_pid.get(pid) if isinstance(pid, int) else None
        if hit and hit[0] > now:
            sid, path = hit[1]
        else:
            sid, path = find_agent_transcript(info, home, runner=runner)
            if isinstance(pid, int):
                if len(_preview_by_pid) > 200:
                    _preview_by_pid.clear()
                _preview_by_pid[pid] = (now + PREVIEW_SESSION_TTL, (sid, path))
        if not path:
            return None
        pv = agent_spec(agent_kind(info)).get("preview")  # 기록이 jsonl이 아닌 에이전트(OpenCode SQLite)
        return pv(path, sid) if pv else preview_for_path(path)
    except Exception:
        return None


# ---------------------------------------------------------------- 폴더

# 홈 바로 아래에서 폴더 목록에 안 보이는 것(Finder도 숨긴다. 에이전트를 여기서 시작할 일이 없다).
# Library는 macOS, AppData는 Windows에만 있는 시스템 폴더다. 리눅스에서는 같은 이름의 사용자 폴더일 수 있다.
def hidden_home_dirs():
    if IS_WINDOWS:
        return frozenset({"AppData"})
    if sys.platform == "darwin":
        return frozenset({"Library"})
    return frozenset()


HIDDEN_HOME_DIRS = hidden_home_dirs()


def home_real():
    return os.path.realpath(os.path.expanduser("~"))


def resolve_home_path(rel, home):
    """홈 기준 상대 경로 → 홈 아래 실제 폴더 절대 경로. 숨김 요소, 절대 경로, 홈 밖(심볼릭 링크 포함)은 400."""
    p = _resolve_under_home(rel, home)
    if not os.path.isdir(p):
        raise ApiError(400, "bad_path")
    return p


def _resolve_under_home(rel, home):
    """resolve_home_path의 경로 검사(폴더인지는 안 본다). 파일 보기 API도 같은 검사를 쓴다."""
    if rel is None:
        rel = ""
    if not isinstance(rel, str) or len(rel) > 1024 or "\x00" in rel or rel.startswith("/"):
        raise ApiError(400, "bad_path")
    if IS_WINDOWS and ("\\" in rel or ":" in rel):  # 앱은 "/" 구분만 보낸다. 역슬래시·드라이브 문자·대체 스트림 거부
        raise ApiError(400, "bad_path")
    parts = [x for x in rel.split("/") if x]
    if any(x.startswith(".") for x in parts):
        raise ApiError(400, "bad_path")
    p = os.path.realpath(os.path.join(home, *parts)) if parts else home
    if p != home and not p.startswith(home.rstrip(os.sep) + os.sep):
        raise ApiError(400, "bad_path")
    if p != home and rel_to_home(p, home) is None:  # 심볼릭 링크로 숨김 폴더에 들어간 경우
        raise ApiError(400, "bad_path")
    return p


def rel_to_home(p, home):
    if p == home:
        return ""
    if not p.startswith(home.rstrip(os.sep) + os.sep):
        return None
    r = os.path.relpath(p, home)
    if IS_WINDOWS:  # 앱과는 항상 "/" 구분
        r = r.replace("\\", "/")
    if any(x.startswith(".") for x in r.split("/" if IS_WINDOWS else os.sep)):
        return None
    return r


# ---------------------------------------------------------------- 파일 보기·첨부
#
# 파일 보기(GET /api/files, /api/files/raw)는 폴더 고르기(/api/folders)와 같은 경로 검사에 더해
# 홈 바로 아래 Library(macOS)·AppData(Windows)를 통째로 막는다. 키체인·메일·메시지·브라우저 프로필이 거기 있다.
# 맥 기본 파일 시스템은 대소문자를 가리지 않으므로 "library"도 막는다.
# 첨부(POST /api/uploads)는 ~/.sheltie/uploads/<날짜>/에만 쓴다(점 폴더라 파일 보기로는 안 보인다).

FILE_MAX = 32 * 1024 * 1024
FILE_IO_TIMEOUT = 60  # 업로드·다운로드 소켓: 이만큼 진전이 없으면 끊는다(초)
FILES_LIST_MAX = 1000
UPLOAD_NAME_MAX = 80


def _blocked_top(rel):
    """홈 기준 상대 경로의 첫 요소가 홈의 숨김 폴더(Library 등)인가. 대소문자 무시."""
    first = rel.replace("\\", "/").split("/", 1)[0].lower()
    return first in {d.lower() for d in hidden_home_dirs()}


def resolve_home_file(rel, home):
    """파일 보기용: 홈 아래 실제 절대 경로(파일·폴더). 폴더 API 규칙 + Library 금지 + 없는 경로 400."""
    p = _resolve_under_home(rel, home)
    if p != home:
        if _blocked_top(rel or "") or _blocked_top(rel_to_home(p, home) or ""):
            raise ApiError(400, "bad_path")
    if not os.path.exists(p):
        raise ApiError(400, "bad_path")
    return p


def open_home_file(rel, home):
    """GET /api/files/raw: (fd, 크기, 실제 경로). 일반 파일만, FILE_MAX 넘으면 413. fd는 호출한 쪽이 닫는다."""
    if not rel:
        raise ApiError(400, "bad_path")
    p = resolve_home_file(rel, home)
    if IS_WINDOWS and is_reparse_point(p):
        raise ApiError(400, "bad_path")
    return _open_regular(p)


def _open_regular(p):
    try:
        # FIFO에서 멈추지 않게 O_NONBLOCK, 검사와 열기 사이에 링크로 바뀐 경우를 막으려고 O_NOFOLLOW
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except OSError:
        raise ApiError(400, "bad_path")
    try:
        st_ = os.fstat(fd)
        if not stat.S_ISREG(st_.st_mode):
            raise ApiError(400, "not_file")
        if st_.st_size > FILE_MAX:
            raise ApiError(413, "too_large", max=FILE_MAX)
    except BaseException:
        os.close(fd)
        raise
    return fd, st_.st_size, p


def list_home_dir(rel, home):
    """GET /api/files: 폴더 안 파일·폴더. 숨김, 홈의 Library, 홈 밖·숨김으로 가는 링크, 특수 파일은 뺀다."""
    p = resolve_home_file(rel or "", home)
    if not os.path.isdir(p):
        raise ApiError(400, "not_dir")
    entries = []
    try:
        with os.scandir(p) as it:
            for e in it:
                if e.name.startswith(".") or (p == home and _blocked_top(e.name)):
                    continue
                try:
                    if e.is_symlink():
                        r = rel_to_home(os.path.realpath(e.path), home)
                        if r is None or r == "" or _blocked_top(r):
                            continue
                    st_ = e.stat(follow_symlinks=True)
                except OSError:
                    continue
                is_dir = stat.S_ISDIR(st_.st_mode)
                if not is_dir and not stat.S_ISREG(st_.st_mode):
                    continue
                entries.append({"name": e.name, "dir": is_dir, "size": None if is_dir else st_.st_size,
                                "mtime": int(st_.st_mtime)})
    except OSError:
        raise ApiError(400, "bad_path")
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return {"path": rel_to_home(p, home) or "", "entries": entries[:FILES_LIST_MAX],
            "truncated": len(entries) > FILES_LIST_MAX}


def sanitize_upload_name(name):
    """첨부 파일 이름: 마지막 경로 요소만, 글자·숫자·._-만 남기고 나머지는 _, 앞의 점(숨김)은 뗀다."""
    if not isinstance(name, str):
        name = ""
    name = unicodedata.normalize("NFC", name)
    name = re.split(r"[/\\]", name)[-1]
    out = "".join(c if (c.isalnum() or c in "._-") else "_" for c in name)
    out = re.sub(r"_{2,}", "_", out).lstrip(".").rstrip(".")
    if len(out) > UPLOAD_NAME_MAX:
        stem, ext = os.path.splitext(out)
        ext = ext if len(ext) <= 16 else ""
        out = stem[:UPLOAD_NAME_MAX - len(ext)] + ext
    if not out or not any(c.isalnum() for c in out):
        out = "file" + (os.path.splitext(out)[1] if out else "")
    return out


def upload_dir(home, day):
    """~/.sheltie/uploads/<day>. 단계마다 0700, 링크면 거부(다른 곳에 쓰지 않게)."""
    d = home
    for part in (".sheltie", "uploads", day):
        d = os.path.join(d, part)
        try:
            os.mkdir(d) if IS_WINDOWS else os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        st_ = os.lstat(d)
        if not stat.S_ISDIR(st_.st_mode) or (IS_WINDOWS and is_reparse_point(d)):
            raise ApiError(500, "upload_dir")
        if not IS_WINDOWS:
            os.chmod(d, 0o700, follow_symlinks=False) if os.chmod in os.supports_follow_symlinks else os.chmod(d, 0o700)
    return d


UPLOAD_KEEP_DAYS = 7
_UPLOAD_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_last_prune_day = None
_prune_lock = threading.Lock()


def prune_uploads(home, now=None, keep_days=UPLOAD_KEEP_DAYS):
    """~/.sheltie/uploads/ 아래 keep_days일 지난 날짜 폴더를 지운다. 링크는 따라가지도 지우지도 않는다."""
    now = time.time() if now is None else now
    cutoff = time.strftime("%Y-%m-%d", time.localtime(now - keep_days * 86400))
    d = home
    for part in (".sheltie", "uploads"):
        d = os.path.join(d, part)
        try:
            st_ = os.lstat(d)
        except OSError:
            return
        if not stat.S_ISDIR(st_.st_mode) or (IS_WINDOWS and is_reparse_point(d)):
            return
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        if not _UPLOAD_DAY_RE.match(name) or name >= cutoff:
            continue
        p = os.path.join(d, name)
        try:
            st_ = os.lstat(p)
        except OSError:
            continue
        if not stat.S_ISDIR(st_.st_mode) or (IS_WINDOWS and is_reparse_point(p)):
            continue
        # rmtree는 안쪽 링크를 따라가지 않고 링크만 지운다
        shutil.rmtree(p, ignore_errors=True)


def _prune_uploads_daily(home):
    """업로드 때 하루 한 번만 정리한다. 정리 실패는 업로드를 막지 않는다."""
    global _last_prune_day
    today = time.strftime("%Y-%m-%d")
    with _prune_lock:
        if _last_prune_day == today:
            return
        _last_prune_day = today
    try:
        prune_uploads(home)
    except Exception:  # noqa: BLE001
        log.exception("첨부 폴더 정리 실패")


def save_upload(home, name, length, rfile, day=None):
    """POST /api/uploads 본문 length 바이트를 새 파일에 쓴다. 덜 오면 지우고 400."""
    _prune_uploads_daily(home)
    safe = sanitize_upload_name(name)
    d = upload_dir(home, day or time.strftime("%Y-%m-%d"))
    path = os.path.join(d, "%s-%s" % (secrets.token_hex(4), safe))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0), 0o600)
    left = length
    try:
        with os.fdopen(fd, "wb") as f:
            while left > 0:
                b = rfile.read(min(left, 1 << 20))
                if not b:
                    break
                f.write(b)
                left -= len(b)
    except BaseException:
        _unlink_quiet(path)
        raise
    if left:
        _unlink_quiet(path)
        raise ApiError(400, "short_body")
    return {"path": path, "name": os.path.basename(path), "size": length}


def _unlink_quiet(path):
    try:
        os.unlink(path)
    except OSError:
        pass


# ---------------------------------------------------------------- QR(페어링)
#
# 표준 라이브러리만 쓰는 QR 인코더: 바이트 모드, 오류 정정 M, 버전 1~10, 마스크 8개 중 벌점 최소.
# 알고리즘은 Project Nayuki "QR Code generator library"(MIT, https://www.nayuki.io/page/qr-code-generator-library)를 따랐다.

QR_ECC_M_PER_BLOCK = [None, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26]
QR_ECC_M_BLOCKS = [None, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5]
QR_MAX_VERSION = 10


def _qr_raw_modules(ver):
    r = (16 * ver + 128) * ver + 64
    if ver >= 2:
        na = ver // 7 + 2
        r -= (25 * na - 10) * na - 55
        if ver >= 7:
            r -= 36
    return r


def _qr_data_codewords(ver):
    return _qr_raw_modules(ver) // 8 - QR_ECC_M_PER_BLOCK[ver] * QR_ECC_M_BLOCKS[ver]


def _gf_mul(x, y):
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    res = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            res[j] = _gf_mul(res[j], root)
            if j + 1 < degree:
                res[j] ^= res[j + 1]
        root = _gf_mul(root, 0x02)
    return res


def _rs_remainder(data, div):
    res = [0] * len(div)
    for b in data:
        factor = b ^ res.pop(0)
        res.append(0)
        for i, coef in enumerate(div):
            res[i] ^= _gf_mul(coef, factor)
    return res


def _qr_align_positions(ver, size):
    if ver == 1:
        return []
    na = ver // 7 + 2
    step = (ver * 8 + na * 3 + 5) // (na * 4 - 4) * 2
    return list(reversed([size - 7 - i * step for i in range(na - 1)] + [6]))


def qr_encode(data):
    """bytes → 모듈 행렬(list[list[bool]], True=어두움)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    ver = None
    for v in range(1, QR_MAX_VERSION + 1):
        ccbits = 8 if v <= 9 else 16
        if 4 + ccbits + 8 * len(data) <= _qr_data_codewords(v) * 8:
            ver = v
            break
    if ver is None:
        raise ValueError("data too long for QR version %d" % QR_MAX_VERSION)
    bits = []

    def put(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)
    put(0x4, 4)
    put(len(data), 8 if ver <= 9 else 16)
    for b in data:
        put(b, 8)
    cap = _qr_data_codewords(ver) * 8
    put(0, min(4, cap - len(bits)))
    put(0, (-len(bits)) % 8)
    pad = 0xEC
    while len(bits) < cap:
        put(pad, 8)
        pad ^= 0xEC ^ 0x11
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    # 블록 나누기·오류 정정·섞기
    nblocks = QR_ECC_M_BLOCKS[ver]
    ecclen = QR_ECC_M_PER_BLOCK[ver]
    raw = _qr_raw_modules(ver) // 8
    nshort = nblocks - raw % nblocks
    shortlen = raw // nblocks
    div = _rs_divisor(ecclen)
    blocks = []
    k = 0
    for i in range(nblocks):
        dat = words[k:k + shortlen - ecclen + (0 if i < nshort else 1)]
        k += len(dat)
        ecc = _rs_remainder(dat, div)
        if i < nshort:
            dat = dat + [0]
        blocks.append(dat + ecc)
    final = []
    for i in range(len(blocks[0])):
        for j, blk in enumerate(blocks):
            if i != shortlen - ecclen or j >= nshort:
                final.append(blk[i])
    size = ver * 4 + 17
    mod = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def setf(x, y, dark):
        mod[y][x] = dark
        fn[y][x] = True
    for i in range(size):
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    al = _qr_align_positions(ver, size)
    for i, ax in enumerate(al):
        for j, ay in enumerate(al):
            if (i == 0 and j == 0) or (i == 0 and j == len(al) - 1) or (i == len(al) - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask):
        d = (0 << 3) | mask  # ECC M의 format bits = 0
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        b = ((d << 10) | rem) ^ 0x5412
        bit = lambda i: ((b >> i) & 1) != 0  # noqa: E731
        for i in range(6):
            setf(8, i, bit(i))
        setf(8, 7, bit(6))
        setf(8, 8, bit(7))
        setf(7, 8, bit(8))
        for i in range(9, 15):
            setf(14 - i, 8, bit(i))
        for i in range(8):
            setf(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            setf(8, size - 15 + i, bit(i))
        setf(8, size - 8, True)
    draw_format(0)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        vb = (ver << 12) | rem
        for i in range(18):
            dark = ((vb >> i) & 1) != 0
            a, b2 = size - 11 + i % 3, i // 3
            setf(a, b2, dark)
            setf(b2, a, dark)
    i = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = size - 1 - vert if upward else vert
                if not fn[y][x] and i < len(final) * 8:
                    mod[y][x] = ((final[i >> 3] >> (7 - (i & 7))) & 1) != 0
                    i += 1
        right -= 2
    masks = [
        lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
        lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
        lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
        lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
    ]
    base = [row[:] for row in mod]
    best = None
    for m in range(8):
        for y in range(size):
            for x in range(size):
                mod[y][x] = base[y][x] ^ (not fn[y][x] and masks[m](x, y))
        draw_format(m)
        pen = _qr_penalty(mod)
        if best is None or pen < best[0]:
            best = (pen, m, [row[:] for row in mod])
    return best[2]


def _qr_penalty(mod):
    size = len(mod)
    pen = 0
    lines = [list(r) for r in mod] + [[mod[y][x] for y in range(size)] for x in range(size)]
    pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    pat2 = pat1[::-1]
    for ln in lines:
        run = 1
        for k in range(1, size + 1):
            if k < size and ln[k] == ln[k - 1]:
                run += 1
            else:
                if run >= 5:
                    pen += 3 + run - 5
                run = 1
        padded = [0] * 4 + [int(v) for v in ln] + [0] * 4
        for k in range(len(padded) - 10):
            w = padded[k:k + 11]
            if w == pat1 or w == pat2:
                pen += 40
    for y in range(size - 1):
        for x in range(size - 1):
            c = mod[y][x]
            if c == mod[y][x + 1] == mod[y + 1][x] == mod[y + 1][x + 1]:
                pen += 3
    dark = sum(sum(1 for v in r if v) for r in mod)
    total = size * size
    k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
    pen += max(0, k) * 10
    return pen


def qr_halfblocks(mod, quiet=2, ansi=True):
    """유니코드 반블록 두 줄씩. ansi면 흰 배경·검은 글자를 강제해 터미널 테마와 상관없이 읽히게 한다."""
    size = len(mod)
    n = size + 2 * quiet

    def dark(x, y):
        x -= quiet
        y -= quiet
        return 0 <= x < size and 0 <= y < size and mod[y][x]
    out = []
    for y in range(0, n, 2):
        row = []
        for x in range(n):
            top, bot = dark(x, y), (dark(x, y + 1) if y + 1 < n else False)
            row.append("█" if top and bot else "▀" if top else "▄" if bot else " ")
        s = "".join(row)
        out.append("\x1b[30;47m" + s + "\x1b[0m" if ansi else s)
    return "\n".join(out)


TAILSCALE_PATHS = ("/opt/homebrew/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                   "C:\\Program Files\\Tailscale\\tailscale.exe")


def find_tailscale():
    for p in TAILSCALE_PATHS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which("tailscale")


def server_public_url(cfg, runner=None, tailscale=None):
    url = cfg.get("public_url")
    if isinstance(url, str) and url.strip():
        return url.strip().rstrip("/")
    runner = runner or subprocess.run
    ts = tailscale or find_tailscale()
    if not ts:
        return None
    try:
        p = runner([ts, "status", "--json"], capture_output=True, text=True, timeout=HC_TIMEOUT, shell=False,
                    **subprocess_kwargs(text=True))
        name = json.loads(p.stdout or "{}").get("Self", {}).get("DNSName")
    except (OSError, ValueError, subprocess.TimeoutExpired, AttributeError):
        return None
    if not isinstance(name, str) or not name.strip(".") or not re.match(r"^[A-Za-z0-9.-]+$", name):
        return None
    return "https://%s:%d" % (name.rstrip("."), int(cfg["port"]))


def pair_url(server_url, token):
    return "sheltie://pair?u=%s&t=%s" % (urllib.parse.quote(server_url, safe=""),
                                             urllib.parse.quote(token, safe=""))


# ---------------------------------------------------------------- APNs

def b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _der_len(buf, i):
    n = buf[i]
    i += 1
    if n < 0x80:
        return n, i
    k = n & 0x7F
    if k == 0 or k > 2:
        raise ValueError("bad DER length")
    n = int.from_bytes(buf[i:i + k], "big")
    return n, i + k


def der_to_raw(der, size=32):
    """ECDSA DER(SEQUENCE{INTEGER r, INTEGER s}) → r||s (각 size 바이트)."""
    der = bytes(der)
    if not der or der[0] != 0x30:
        raise ValueError("not a DER sequence")
    seq_len, i = _der_len(der, 1)
    if i + seq_len != len(der):
        raise ValueError("bad DER sequence length")
    out = b""
    for _ in range(2):
        if der[i] != 0x02:
            raise ValueError("expected INTEGER")
        n, i = _der_len(der, i + 1)
        v = der[i:i + n].lstrip(b"\x00")
        i += n
        if len(v) > size:
            raise ValueError("integer too large")
        out += v.rjust(size, b"\x00")
    if i != len(der):
        raise ValueError("trailing bytes")
    return out


def raw_to_der(raw):
    """r||s → DER. 검증(openssl dgst -verify)용."""
    half = len(raw) // 2

    def enc_int(b):
        b = b.lstrip(b"\x00") or b"\x00"
        if b[0] & 0x80:
            b = b"\x00" + b
        return b"\x02" + bytes([len(b)]) + b

    body = enc_int(raw[:half]) + enc_int(raw[half:])
    return b"\x30" + bytes([len(body)]) + body


def find_openssl():
    return shutil.which("openssl") or "/usr/bin/openssl"


def make_jwt(key_path, key_id, team_id, now=None, openssl=None, runner=None):
    runner = runner or subprocess.run
    now = int(now if now is not None else time.time())
    header = b64url(json.dumps({"alg": "ES256", "kid": key_id}, separators=(",", ":")).encode())
    claims = b64url(json.dumps({"iss": team_id, "iat": now}, separators=(",", ":")).encode())
    signing_input = ("%s.%s" % (header, claims)).encode("ascii")
    p = runner([openssl or find_openssl(), "dgst", "-sha256", "-sign", key_path],
               input=signing_input, capture_output=True, timeout=HC_TIMEOUT, shell=False,
               **subprocess_kwargs())
    if p.returncode != 0:
        raise RuntimeError("openssl sign failed (exit %d)" % p.returncode)
    sig = der_to_raw(p.stdout)
    return "%s.%s" % (signing_input.decode("ascii"), b64url(sig))


def push_category(state, status, prompt=None):
    if state == "done":
        return "HR_DONE"
    if state == "exited":
        return "HR_EXITED"
    if prompt:
        if prompt["kind"] == "approval" and prompt.get("body") is None:
            return "HR_BLOCKED"  # 패널을 못 읽어 prompt_id가 명령 내용을 담지 못한다: 버튼 없이 앱에서 직접
        if prompt["kind"] == "approval":
            return "HR_PERMISSION_ALWAYS" if prompt.get("always_index") is not None else "HR_PERMISSION"
        if prompt["kind"] == "confirm":
            return "HR_PERMISSION"
        return "HR_BLOCKED"
    if is_permission(status or {}):
        return "HR_PERMISSION"
    return "HR_BLOCKED"


TIME_SENSITIVE_CATEGORIES = {"HR_PERMISSION", "HR_PERMISSION_ALWAYS", "HR_BLOCKED"}

# 알림 문구는 앱의 String Catalog 키(loc-key)로 보내 기기 언어로 보이게 한다.
# 평문 subtitle/body(영어)는 키를 모르는 구버전 앱과 로그용이다.
SUBTITLES = {"HR_PERMISSION": "Permission needed", "HR_PERMISSION_ALWAYS": "Permission needed",
             "HR_BLOCKED": "Needs you", "HR_DONE": "Idle", "HR_EXITED": "Exited"}
# HR_BLOCKED는 요청 종류에 따라 제목을 나눈다(질문·계획 확인). 종류를 모르면 "Needs you".
BLOCKED_SUBTITLES = {"question": "Question", "plan": "Review plan"}
SUBTITLE_KEYS = {"HR_PERMISSION": "push.subtitle.permission", "HR_PERMISSION_ALWAYS": "push.subtitle.permission",
                 "HR_BLOCKED": "push.subtitle.blocked", "HR_DONE": "push.subtitle.done",
                 "HR_EXITED": "push.subtitle.exited"}
# 알림 유효기간(초). 이 시간 안에 기기에 못 닿으면 APNs·FCM이 버린다(오래 꺼진 폰에 지난 알림이 늦게 오지 않게).
PUSH_TTL_BLOCKED = 3600  # 답을 기다리는 막힘·권한 요청(미답 재알림 포함)
PUSH_TTL_DONE = 6 * 3600  # 작업 끝남·터미널 종료
PUSH_TTL_TEST = 300  # 시험 알림
PUSH_TTLS = {"HR_PERMISSION": PUSH_TTL_BLOCKED, "HR_PERMISSION_ALWAYS": PUSH_TTL_BLOCKED,
             "HR_BLOCKED": PUSH_TTL_BLOCKED, "HR_DONE": PUSH_TTL_DONE, "HR_EXITED": PUSH_TTL_DONE,
             "HR_TEST": PUSH_TTL_TEST}


def push_ttl(payload):
    """알림 종류(category)별 유효기간(초). 모르는 종류는 막힘과 같이 1시간."""
    aps = payload.get("aps") if isinstance(payload, dict) else None
    cat = aps.get("category") if isinstance(aps, dict) else None
    if cat is None and isinstance(payload, dict):
        cat = payload.get("category")
    return PUSH_TTLS.get(cat, PUSH_TTL_BLOCKED)


REMINDER_SUBTITLE_KEYS = {"HR_PERMISSION": "push.subtitle.reminder.permission",
                          "HR_PERMISSION_ALWAYS": "push.subtitle.reminder.permission",
                          "HR_BLOCKED": "push.subtitle.reminder.blocked"}


# 질문·계획 전용 부제 키(push.subtitle.question/plan). 옛 iOS 앱은 이 키를 몰라 키 문자열이 그대로 보인다.
# 새 앱(iOS 1.0.6 (19)·Android 1.0.7)이 충분히 퍼진 뒤 True로 바꾼다. 그 전에는 blocked 키(새 앱 "확인 요청")를 보낸다.
PUSH_KIND_KEYS = False


def blocked_variant(status, prompt=None):
    """HR_BLOCKED 알림 제목의 종류: "question" | "plan" | None(종류를 모름). 카드 종류가 먼저, 없으면 status.kind."""
    kind = prompt["kind"] if prompt else None
    if kind not in BLOCKED_SUBTITLES:
        kind = (status or {}).get("kind")
    return kind if kind in BLOCKED_SUBTITLES else None


def test_alert():
    return {"title": "Sheltie", "subtitle": "Test notification", "body": "Notifications are working",
            "subtitle-loc-key": "push.subtitle.test", "loc-key": "push.body.test"}


def build_payload(tid, name, state, status, prompt=None, exit_code=None):
    """푸시 본문. 카드 내용은 넣지 않는다(앱이 열 때 /prompt로 가져온다): prompt_id·kind·category만."""
    status = status or {}
    msg = status.get("msg")
    cat = push_category(state, status, prompt)
    loc_key, loc_args = None, None
    if state == "done":
        body = msg or "Task finished"
        loc_key = None if msg else "push.body.done"
    elif state == "exited":
        msg = None
        if exit_code is None:
            body, loc_key = "Terminal exited", "push.body.exited"
        else:
            body, loc_key = "Terminal exited (exit %s)" % exit_code, "push.body.exited.code"
            loc_args = [str(exit_code)]
    else:
        body = msg or "Needs your reply"
        loc_key = None if msg else "push.body.blocked"
    body = body[:200]
    subtitle, subtitle_key = SUBTITLES[cat], SUBTITLE_KEYS[cat]
    variant = blocked_variant(status, prompt) if cat == "HR_BLOCKED" and PUSH_KIND_KEYS else None
    if variant:
        subtitle, subtitle_key = BLOCKED_SUBTITLES[variant], "push.subtitle." + variant
    alert = {"title": name or "Untitled terminal", "subtitle": subtitle, "body": body,
             "subtitle-loc-key": subtitle_key}
    if not name:
        alert["title-loc-key"] = "push.title.untitled"  # id를 제목으로 보이지 않는다
    if loc_key:
        alert["loc-key"] = loc_key
        if loc_args:
            alert["loc-args"] = loc_args
    aps = {"alert": alert, "sound": "default", "category": cat, "thread-id": tid}
    if cat in TIME_SENSITIVE_CATEGORIES:
        # 에이전트가 답을 기다리는 알림: 집중 모드에서도 배너·소리가 나게(앱에 Time Sensitive 엔타이틀먼트).
        aps["interruption-level"] = "time-sensitive"
    payload = {
        "aps": aps,
        "terminal": tid,
        "name": name,
        "state": state,
        "msg": msg,
        "category": cat,
        "prompt_id": prompt["id"] if prompt else None,
        "kind": prompt["kind"] if prompt else None,
    }
    if state == "exited":
        payload["exit_code"] = exit_code
    return payload


def _curl_quote(s):
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


class DeviceStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return [d for d in data if isinstance(d, dict) and d.get("token")]
        except FileNotFoundError:
            return []
        except ValueError:
            log.warning("devices.json 읽기 실패, 빈 목록으로 본다")
            return []

    def list(self):
        with self.lock:
            return self._load()

    def add(self, token, env, relay_sig=None, reminders=True):
        """reminders=False: 이 기기에는 다시 알림(5분·30분)을 보내지 않는다. 값이 없는 옛 앱은 켬."""
        with self.lock:
            devs = [d for d in self._load() if d["token"] != token]
            dev = {"token": token, "env": env, "added": int(time.time())}
            if relay_sig:
                dev["relay_sig"] = relay_sig
            if not reminders:
                dev["reminders"] = False
            devs.append(dev)
            write_private(self.path, devs)

    def mark_relay_sig_bad(self, token, sig):
        """중계가 서명을 거절했다: 서명을 지우고 relay_sig_bad를 남긴다(기기는 유지).
        그 사이 새 서명으로 다시 등록됐으면(sig가 다르면) 건드리지 않는다."""
        with self.lock:
            devs = self._load()
            for d in devs:
                if d["token"] == token and d.get("relay_sig") == sig:
                    d.pop("relay_sig", None)
                    d["relay_sig_bad"] = True
                    write_private(self.path, devs)
                    return True
            return False

    def relay_resign(self):
        """다시 등록이 필요한 기기들의 sha256(소문자 토큰) hex 앞 16자."""
        return [hashlib.sha256(d["token"].lower().encode("ascii")).hexdigest()[:16]
                for d in self.list() if d.get("relay_sig_bad")]

    def remove(self, token):
        with self.lock:
            devs = self._load()
            keep = [d for d in devs if d["token"] != token]
            if len(keep) != len(devs):
                write_private(self.path, keep)
                return True
            return False


def wants_reminders(device):
    """기기가 다시 알림을 받는가. 앱이 끈 기기만 False로 저장된다(값 없음·옛 앱은 켬)."""
    return device.get("reminders") is not False


def device_id(token):
    """기기 ID: sha256(소문자 토큰) hex 앞 16자. 앱과 relay_resign이 같은 값을 쓴다."""
    return hashlib.sha256(token.lower().encode("ascii")).hexdigest()[:16]


def _ms_or_none(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


class PushLog:
    """발송 결과 기록(시각은 epoch ms). 토큰은 남기지 않고 기기 ID만 쓴다.
    path가 있으면 발송마다 0600 파일로 저장해 재시작해도 남긴다. 저장 실패는 경고만 하고 발송을 막지 않는다."""

    def __init__(self, path=None, wall=time.time):
        self.path = path
        self.wall = wall
        self.lock = threading.Lock()
        self.data = self._load()

    @staticmethod
    def _empty():
        return {"last_success_at": None, "last_error_at": None, "relay_limited_at": None, "devices": {}}

    def _load(self):
        d = self._empty()
        if not self.path:
            return d
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return d
        except (OSError, ValueError):
            log.warning("%s 읽기 실패, 새로 시작한다", PUSH_STATUS_FILE)
            return d
        if not isinstance(raw, dict):
            return d
        for k in ("last_success_at", "last_error_at", "relay_limited_at"):
            d[k] = _ms_or_none(raw.get(k))
        devs = raw.get("devices")
        if isinstance(devs, dict):
            for did, e in devs.items():
                if not (isinstance(did, str) and DEVICE_ID_RE.match(did) and isinstance(e, dict)):
                    continue
                err = e.get("last_error")
                if isinstance(err, dict) and _ms_or_none(err.get("at")) is not None:
                    code = err.get("code")
                    err = {"at": err["at"], "code": code if isinstance(code, int) and not isinstance(code, bool) else 0,
                           "reason": str(err.get("reason") or "")[:100]}
                else:
                    err = None
                d["devices"][did] = {"last_success_at": _ms_or_none(e.get("last_success_at")),
                                     "last_attempt_at": _ms_or_none(e.get("last_attempt_at")), "last_error": err}
        return d

    def now_ms(self):
        return int(self.wall() * 1000)

    def _save(self):  # self.lock 안에서
        if not self.path:
            return
        try:
            write_private(self.path, self.data)
        except OSError as e:
            log.warning("%s 저장 실패: %s", PUSH_STATUS_FILE, e.strerror or type(e).__name__)

    def record(self, token, code, reason=""):
        """한 기기 발송 결과. code 200이면 성공, 아니면 last_error를 바꾼다(성공해도 last_error는 남긴다)."""
        now = self.now_ms()
        did = device_id(token)
        with self.lock:
            devs = self.data["devices"]
            e = devs.setdefault(did, {"last_success_at": None, "last_attempt_at": None, "last_error": None})
            e["last_attempt_at"] = now
            if code == 200:
                e["last_success_at"] = now
                self.data["last_success_at"] = now
            else:
                e["last_error"] = {"at": now, "code": code if isinstance(code, int) else 0,
                                   "reason": str(reason or "")[:100]}
                self.data["last_error_at"] = now
            if len(devs) > PUSH_LOG_MAX_DEVICES:
                for old in sorted(devs, key=lambda k: devs[k]["last_attempt_at"] or 0)[:len(devs) - PUSH_LOG_MAX_DEVICES]:
                    del devs[old]
            self._save()

    def relay_limited(self):
        with self.lock:
            self.data["relay_limited_at"] = self.now_ms()
            self._save()

    def device(self, did):
        with self.lock:
            e = self.data["devices"].get(did)
            return json.loads(json.dumps(e)) if e else None

    def summary(self):
        with self.lock:
            return {k: self.data[k] for k in ("last_success_at", "last_error_at", "relay_limited_at")}


class ApnsPusher:

    def __init__(self, cfg, devices, runner=None, curl="/usr/bin/curl", openssl=None, clock=time.time, push_log=None):
        self.cfg = cfg
        self.devices = devices
        self.runner = runner or subprocess.run
        self.curl = curl
        self.openssl = openssl
        self.clock = clock
        self.push_log = push_log if push_log is not None else PushLog()
        self._jwt = None
        self._jwt_at = 0
        self._lock = threading.Lock()
        self._warned = False
        self._fcm = None
        self._fcm_lock = threading.Lock()

    def available(self):
        ok = os.path.isfile(self.cfg["apns_key_path"])
        if not ok and not self._warned:
            log.warning("APNs 키 파일이 없어 푸시를 보내지 않는다")
            self._warned = True
        return ok

    def jwt(self):
        with self._lock:
            now = self.clock()
            if self._jwt is None or now - self._jwt_at >= JWT_TTL:
                self._jwt = make_jwt(self.cfg["apns_key_path"], self.cfg["apns_key_id"],
                                     self.cfg["team_id"], now=now, openssl=self.openssl)
                self._jwt_at = now
            return self._jwt

    def send_one(self, device, payload, ttl=None):
        """반환: (http_code, reason). 토큰·JWT는 argv가 아니라 stdin의 curl 설정으로 넘긴다.
        ttl(초)을 안 주면 알림 종류로 정한다(push_ttl)."""
        if ttl is None:
            ttl = push_ttl(payload)
        return self._apns_post(device, device["token"], payload, ttl, self.cfg["topic"], "alert", 10)

    def send_live_activity(self, device, token, payload, priority=10, ttl=LIVE_ACTIVITY_TTL):
        """Live Activity 푸시. token은 Activity 푸시 토큰 또는 push-to-start 토큰, device는 앱의 일반 기기 항목.
        topic은 번들 ID + ".push-type.liveactivity"로 고정. 반환: (http_code, reason)."""
        return self._apns_post(device, token, payload, ttl, self.cfg["topic"] + ".push-type.liveactivity",
                               "liveactivity", priority)

    def _apns_post(self, device, tok, payload, ttl, topic, push_type, priority):
        hosts = self.cfg.get("apns_hosts") or DEFAULTS["apns_hosts"]
        env = device.get("env") if device.get("env") in ("sandbox", "production") else "sandbox"
        base = (hosts.get(env) or DEFAULTS["apns_hosts"][env]).rstrip("/")
        if not base.startswith("https://"):
            raise ValueError("apns host must be https")
        body = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        conf = "\n".join([
            "url = " + _curl_quote("%s/3/device/%s" % (base, tok)),
            "header = " + _curl_quote("apns-topic: %s" % topic),
            "header = " + _curl_quote("apns-push-type: %s" % push_type),
            "header = " + _curl_quote("apns-priority: %d" % priority),
            "header = " + _curl_quote("apns-expiration: %d" % (int(self.clock()) + ttl)),
            "header = " + _curl_quote("authorization: bearer %s" % self.jwt()),
            "data = " + _curl_quote(body),
        ]) + "\n"
        argv = [self.curl, "--http2", "-s", "--max-time", "15", "-o", "-",
                "-w", "\n%{http_code}", "--config", "-"]
        p = self.runner(argv, input=conf, capture_output=True, text=True, timeout=30, shell=False,
                         **subprocess_kwargs(text=True))
        out = (p.stdout or "").rsplit("\n", 1)
        code = out[-1].strip() if out else ""
        reason = ""
        if len(out) == 2 and out[0].strip():
            try:
                reason = json.loads(out[0]).get("reason", "")
            except ValueError:
                reason = out[0][:100]
        try:
            return int(code), reason
        except ValueError:
            return 0, "curl exit %d" % p.returncode

    def push(self, payload, ttl=None):
        sent = 0
        apns_ok = None  # APNs 기기가 있을 때만 확인한다(키 없음 경고도 그때 한 번)
        for d in self.devices.list():
            if payload.get("reminder") and not wants_reminders(d):
                continue  # 이 기기는 다시 알림을 껐다(처음 알림은 그대로 간다)
            if d.get("env") == FCM_ENV:
                code, _ = self._deliver_fcm(d, payload, ttl)
            else:
                if apns_ok is None:
                    apns_ok = self.available()
                if not apns_ok:
                    continue
                code, _ = self._deliver(d, payload, ttl)
            if code == 200:
                sent += 1
        return sent

    def can_reach(self, device):
        """보내 보지 않고, 이 기기에 알림을 보낼 설정이 갖춰졌는가(훅 붙잡기가 본다).
        알림 권한이 꺼진 폰은 서버가 알 수 없어 True로 본다."""
        if device.get("env") == FCM_ENV:
            return self._fcm_pusher() is not None and bool(device.get("relay_sig"))
        return self._can_reach_apns(device)

    def _can_reach_apns(self, device):
        return self.available()

    def push_device(self, device, payload, ttl=None):
        """기기 하나에만 보낸다(시험 알림). 반환: (http_code, reason). 예외는 (0, 예외 이름)."""
        if device.get("env") == FCM_ENV:
            return self._deliver_fcm(device, payload, ttl)
        return self._deliver(device, payload, ttl)

    def fcm_relay_url(self):
        return self.cfg.get("fcm_relay_url") or ""

    def _fcm_pusher(self):
        """fcm 기기를 보낼 중계 발송기. 없으면(off) None. 이 발송기가 같은 중계를 쓰면 자기 자신."""
        url = self.fcm_relay_url()
        if not url:
            return None
        if isinstance(self, RelayPusher) and self._url == url:
            return self
        with self._fcm_lock:
            if self._fcm is None:
                self._fcm = RelayPusher(self.cfg, self.devices, url=url, push_log=self.push_log)
            return self._fcm

    def _deliver_fcm(self, d, payload, ttl=None):
        """Android 기기: APNs 키가 있어도 항상 중계로. 중계가 꺼져 있으면 보내지 않고 실패로 남긴다."""
        p = self._fcm_pusher()
        if p is None:
            self._record(d, 0, FCM_RELAY_OFF_REASON)
            log.warning("푸시 %s: Android 기기인데 중계가 꺼져 있어(push_relay_url off) 보내지 않는다",
                        short_token(d.get("token")))
            return 0, FCM_RELAY_OFF_REASON
        if p is self:
            return self._deliver(d, payload, ttl)
        return p.push_device(d, payload, ttl)

    def _deliver(self, d, payload, ttl=None):
        """한 기기 발송 + 결과 처리(기기 삭제·서명 표시) + PushLog 기록. 반환: (http_code, reason)."""
        try:
            code, reason = self.send_one(d, payload, ttl)
        except Exception as e:  # noqa: BLE001 - 한 기기 실패가 다른 기기를 막지 않게
            log.warning("푸시 실패 %s: %s", short_token(d.get("token")), type(e).__name__)
            self._record(d, 0, type(e).__name__)
            return 0, type(e).__name__
        self._record(d, code, reason)
        if code == 200:
            log.info("푸시 %s → %s 200", payload.get("terminal"), short_token(d["token"]))
        elif code == 410 or reason in ("BadDeviceToken", "Unregistered"):
            self.devices.remove(d["token"])
            log.info("푸시 %s: %d %s, 기기 삭제", short_token(d["token"]), code, reason)
        elif reason == "no_relay_sig":
            pass  # send_one이 기기마다 한 번 경고했다
        elif reason == "relay:bad_sig":
            self.devices.mark_relay_sig_bad(d["token"], d.get("relay_sig"))
            log.warning("푸시 %s: 중계가 서명을 거절, 서명을 지웠다(앱에서 다시 등록 필요)", short_token(d["token"]))
        else:
            log.warning("푸시 %s: %d %s", short_token(d["token"]), code, reason)
        return code, reason

    def _record(self, d, code, reason):
        try:
            self.push_log.record(d["token"], code, reason)
        except Exception:  # noqa: BLE001 - 기록 실패가 발송을 막지 않게
            log.exception("발송 기록 오류")


class RelayPusher(ApnsPusher):
    """키 없이 Sheltie 푸시 중계(POST <push_relay_url>/v1/push)로 보낸다. 연결은 keep-alive로 재사용한다."""

    def __init__(self, cfg, devices, timeout=RELAY_TIMEOUT, clock=time.monotonic, sleep=time.sleep, push_log=None,
                 url=None):
        super().__init__(cfg, devices, clock=clock, push_log=push_log)
        self.sleep = sleep
        self._url = url or cfg["push_relay_url"]
        u = urllib.parse.urlsplit(self._url)
        self._https = u.scheme == "https"
        self._host = u.hostname
        self._port = u.port
        self._path = u.path.rstrip("/") + "/v1/push"
        self._timeout = timeout
        self._conn = None
        self._conn_used = 0.0
        self._conn_lock = threading.Lock()
        self._no_sig_warned = set()
        self._push_ctx = threading.local()

    def available(self):
        return bool(self._url)

    def _can_reach_apns(self, device):
        return bool(self._url) and bool(device.get("relay_sig"))  # 서명 없으면 send_one이 건너뛴다

    def _new_conn(self):
        cls = http.client.HTTPSConnection if self._https else http.client.HTTPConnection
        return cls(self._host, self._port, timeout=self._timeout)

    def _drop_conn(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def _post(self, body):
        """반환: (status, 본문 bytes). 연결 오류·끊긴 연결이면 새 연결로 한 번만 다시 보낸다.
        시간 초과는 중계가 이미 받았을 수 있어(중복 알림) 다시 보내지 않는다."""
        headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
        with self._conn_lock:
            if self._conn is not None and self.clock() - self._conn_used > RELAY_IDLE_MAX:
                self._drop_conn()
            for attempt in (0, 1):
                if self._conn is None:
                    self._conn = self._new_conn()
                try:
                    self._conn.request("POST", self._path, body=body, headers=headers)
                    resp = self._conn.getresponse()
                    data = resp.read()
                    self._conn_used = self.clock()
                    if resp.will_close:
                        self._drop_conn()
                    return resp.status, data
                except socket.timeout:
                    self._drop_conn()
                    raise
                except (http.client.HTTPException, OSError):
                    self._drop_conn()
                    if attempt:
                        raise

    def push(self, payload, ttl=None):
        # 알림 하나에 collapse_id 하나: 중계가 apns-collapse-id로 넘겨 재시도 중복을 하나로 합친다.
        self._push_ctx.collapse_id = uuid.uuid4().hex
        try:
            return super().push(payload, ttl)
        finally:
            self._push_ctx.collapse_id = None

    def push_device(self, device, payload, ttl=None):
        self._push_ctx.collapse_id = uuid.uuid4().hex
        try:
            return super().push_device(device, payload, ttl)
        finally:
            self._push_ctx.collapse_id = None

    def send_one(self, device, payload, ttl=None):
        """반환: (http_code, reason). 중계 자신의 거절은 reason "relay:<error>".
        ttl(초)은 중계가 APNs apns-expiration·FCM android.ttl로 바꾼다. 안 주면 알림 종류로 정한다."""
        tok = device["token"]
        sig = device.get("relay_sig")
        if not sig:
            if tok not in self._no_sig_warned:
                self._no_sig_warned.add(tok)
                log.warning("푸시 %s: relay_sig가 없어 건너뛴다(앱에서 다시 등록 필요)", short_token(tok))
            return 0, "no_relay_sig"
        env = device.get("env") if device.get("env") in APNS_ENVS + (FCM_ENV,) else "sandbox"
        cid = getattr(self._push_ctx, "collapse_id", None) or uuid.uuid4().hex
        if ttl is None:
            ttl = push_ttl(payload)
        body = json.dumps({"device_token": tok, "env": env, "relay_sig": sig, "collapse_id": cid, "ttl": int(ttl),
                           "payload": payload}, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return self._post_with_retry(tok, body)

    def send_live_activity(self, device, token, payload, priority=10, ttl=LIVE_ACTIVITY_TTL):
        """Live Activity 푸시를 중계로. 서명은 token이 아니라 앱의 일반 기기 토큰(auth_token)용이다."""
        sig = device.get("relay_sig")
        if not sig:
            return 0, "no_relay_sig"
        env = device.get("env") if device.get("env") in APNS_ENVS else "sandbox"
        body = json.dumps({"push_type": "liveactivity", "device_token": token, "auth_token": device["token"],
                           "env": env, "relay_sig": sig, "priority": int(priority), "ttl": int(ttl),
                           "payload": payload}, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return self._post_with_retry(token, body)

    def _post_with_retry(self, tok, body):
        status, data = self._post(body)
        if 500 <= status < 600:
            # 중계·APNs 쪽 일시 오류: 같은 collapse_id로 한 번만 다시(중계가 apns-collapse-id로 중복을 합친다).
            log.info("푸시 %s: 중계 %d, %g초 뒤 한 번 다시 보낸다", short_token(tok), status, RELAY_RETRY_WAIT)
            self.sleep(RELAY_RETRY_WAIT)
            status, data = self._post(body)
        if status == 429:
            self.push_log.relay_limited()  # 다시 보내지 않는다(한도에 더 부딪힌다)
        reason = ""
        try:
            obj = json.loads(data.decode("utf-8")) if data else {}
        except (ValueError, UnicodeDecodeError):
            obj = None
        if isinstance(obj, dict):
            if isinstance(obj.get("error"), str):
                reason = "relay:" + obj["error"][:50]
            elif isinstance(obj.get("reason"), str):
                reason = obj["reason"][:100]
        elif status != 200:
            reason = "relay:bad_response"
        return status, reason


# ---------------------------------------------------------------- 전이 판정

class Tracker:
    """터미널마다 마지막 관측 (state, msg)를 기억하고, 바뀌었고 새 state가 blocked/done이면 알린다.

    - 같은 관측의 반복은 무시한다. blocked→working→blocked(같은 msg)는 새 막힘이라 다시 알린다.
    - 시작 직후 첫 폴링(initial): blocked는 알린다(재시작 중 막힌 걸 놓치지 않게), done은 기준선만.
    - done은 hc의 turn 번호당 한 번만 알린다(이벤트의 done과 폴링의 done이 겹쳐도 1건).
    - gate_done을 건 터미널(사용자 말을 알 수 있는 훅 세션)은 사용자 말 하나(arm_done)당 done을 한 번만 알린다.
      그 뒤 사용자 말 없이 끝난 턴(백그라운드 작업 알림 등으로 자동으로 깨어난 턴)은 상태만 바꾸고 알리지 않는다.
      서버가 사용자 말을 아직 못 본 터미널은 첫 done을 알린다(다시 켠 뒤 모두 조용해지지 않게).
    - PC 입력이 quiet_sec 안에 있었으면(presence) done을 보내지 않고 알린 것으로 친다. 입력 시각을 모르면 보낸다.
      blocked·재알림·exited는 상관없다.
    """

    def __init__(self, notify, prompt_for=None, reminders=None, presence=None, quiet_sec=0):
        self.notify = notify
        self.prompt_for = prompt_for
        self.reminders = reminders
        self.presence = presence  # () → PC 마지막 입력 뒤 지난 초, 모르면 None
        self.quiet_sec = quiet_sec  # 입력이 이 초 안에 있었으면 done을 보내지 않는다(0이면 끔)
        self.lock = threading.Lock()
        self.last = {}
        self.done_turn = {}
        self.done_gated = set()
        self.done_armed = {}
        self.claude_seen = {}
        self.names = {}
        self.suggest = set()  # 막힘이 다음 단계 카드(wrap_up ask)인 터미널: 재알림 없음, 끝남 알림 몫을 쓴다

    def observe(self, tid, status, turn=None, name=None, initial=False):
        status = status or {}
        state = status.get("state")
        key = (state, status.get("msg") if state == "blocked" else None)
        with self.lock:
            prev = self.last.get(tid)
            self.last[tid] = key
            if name:
                self.names[tid] = name
            if prev == key:
                return None
            if self.reminders is not None:
                # 막힘이 풀렸거나 바뀌었다: 이전 막힘의 재알림 취소(새 막힘이면 아래에서 다시 잡는다)
                self.reminders.cancel(tid)
            if state == "blocked":
                if tid in self.suggest and tid in self.done_gated:
                    self.done_armed[tid] = False  # 이 말의 알림은 카드 알림 한 번으로(끝남 알림과 겹치지 않게)
            elif state == "done":
                if turn is not None:
                    if self.done_turn.get(tid) == turn:
                        return None
                    self.done_turn[tid] = turn
                if initial and prev is None:
                    return None
                if tid in self.done_gated:
                    if self.done_armed.get(tid) is False:
                        log.info("끝남 알림 생략 %s: 사용자 말 뒤 이미 알렸다", tid)
                        return None
                    self.done_armed[tid] = False
            else:
                return None
        if state == "done" and self.presence is not None and self.quiet_sec > 0:
            # 사용자가 PC 앞에 있다: 끝남은 화면으로 본다. 위에서 이미 이 turn과 사용자 말 몫(done_armed)을 썼으므로
            # 알린 것으로 친다. 그래서 사용자가 자리를 뜬 뒤 자동으로 깨어난 턴이 이 말의 끝남을 대신 알리지 않는다.
            idle = self.presence()
            if idle is not None and idle < self.quiet_sec:
                log.info("끝남 알림 생략 %s: PC 사용 중(입력 %d초 전)", tid, int(idle))
                return None
        prompt = None
        if state == "blocked" and self.prompt_for:
            prompt = self.prompt_for(tid)
        payload = build_payload(tid, name, state, status, prompt=prompt)
        if state == "blocked" and self.reminders is not None and tid not in self.suggest:
            self.reminders.start(tid, key, name)  # 첫 알림 발송 성공 여부와 상관없이 일정을 잡는다
        self.notify(payload)
        return payload

    def mark_claude(self, tid, name):
        with self.lock:
            self.claude_seen[tid] = name

    def set_suggest(self, tid, on):
        with self.lock:
            if on:
                self.suggest.add(tid)
            else:
                self.suggest.discard(tid)

    def gate_done(self, tid):
        """이 터미널의 done 알림을 사용자 말 하나당 한 번으로 묶는다(사용자 말을 arm_done으로 알려 주는 터미널만)."""
        with self.lock:
            self.done_gated.add(tid)

    def arm_done(self, tid):
        """사용자 말이 왔다: 다음 done 한 번을 알린다."""
        with self.lock:
            self.done_armed[tid] = True

    def exited(self, tid, exit_code=None, name=None):
        """본 적 있는 Claude 터미널이 끝나면 HR_EXITED 1회. 두 번째 호출부터는 None."""
        with self.lock:
            if tid not in self.claude_seen:
                return None
            seen_name = self.claude_seen.pop(tid)
        payload = build_payload(tid, name or seen_name, "exited", None, exit_code=exit_code)
        self.notify(payload)
        return payload

    def blocked_items(self):
        """지금 막힌 터미널 [(tid, 이름, 막힘 msg)]."""
        with self.lock:
            return [(tid, self.names.get(tid), key[1]) for tid, key in self.last.items() if key[0] == "blocked"]

    def forget(self, tid):
        with self.lock:
            self.last.pop(tid, None)
            self.names.pop(tid, None)
            self.done_turn.pop(tid, None)
            self.done_gated.discard(tid)
            self.done_armed.pop(tid, None)
            self.suggest.discard(tid)
        if self.reminders is not None:
            self.reminders.cancel(tid)

    def known(self):
        with self.lock:
            return set(self.last)

    def known_claude(self):
        with self.lock:
            return set(self.claude_seen)


# ---------------------------------------------------------------- PC 앞에 있는지(마지막 입력)

HID_IDLE_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def parse_hid_idle(text):
    """ioreg -c IOHIDSystem 출력의 HIDIdleTime(나노초)을 초로. 없으면 None."""
    m = HID_IDLE_RE.search(text or "")
    return int(m.group(1)) / 1e9 if m else None


def win_idle_ms(tick64, last_input):
    """Windows: GetTickCount64 값과 GetLastInputInfo.dwTime(32비트 GetTickCount)으로 마지막 입력 뒤 밀리초.
    dwTime은 49.7일마다 0으로 돌아가므로 하위 32비트끼리 2^32 나머지로 뺀다. 켜진 시간보다 길면 엉터리라 None."""
    if tick64 is None or last_input is None or tick64 < 0:
        return None
    idle = ((tick64 & 0xFFFFFFFF) - (last_input & 0xFFFFFFFF)) & 0xFFFFFFFF
    return idle if idle <= tick64 else None


def mac_idle_sec(runner=None):
    # launchd PATH에는 /usr/sbin이 없다(2026-11-25 1.0.6 실측: 늘 모름이 되어 끝남 알림이 그대로 나갔다): 절대 경로로 부른다
    exe = IOREG_PATH if os.path.exists(IOREG_PATH) else "ioreg"
    try:
        p = (runner or subprocess.run)([exe, "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True,
                                       timeout=PRESENCE_CMD_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_hid_idle(p.stdout) if p.returncode == 0 else None


def win_idle_sec():
    """서버가 도는 대화형 세션의 마지막 입력만 보인다(다른 세션·서비스 세션이면 엉터리일 수 있다)."""
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
        u32.GetLastInputInfo.restype = wintypes.BOOL
        k32.GetTickCount64.argtypes = []
        k32.GetTickCount64.restype = ctypes.c_ulonglong
        lii = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not u32.GetLastInputInfo(ctypes.byref(lii)):
            return None
        ms = win_idle_ms(int(k32.GetTickCount64()), int(lii.dwTime))
    except (OSError, ValueError, AttributeError, ImportError):
        return None
    return ms / 1000.0 if ms is not None else None


def pc_idle_sec():
    """PC 마지막 키보드·마우스 입력 뒤 지난 초. 모르면(실패, 다른 OS) None."""
    if sys.platform == "darwin":
        return mac_idle_sec()
    if IS_WINDOWS:
        return win_idle_sec()
    return None


class IdleProbe:
    """pc_idle_sec를 PRESENCE_CACHE_SEC 동안 재사용한다. 재사용할 때는 지난 시간만큼 더한다(모름은 그대로)."""

    def __init__(self, read, clock=time.monotonic, ttl=PRESENCE_CACHE_SEC):
        self.read = read
        self.clock = clock
        self.ttl = ttl
        self.lock = threading.Lock()
        self.at = None
        self.value = None

    def __call__(self):
        with self.lock:
            now = self.clock()
            if self.at is None or now - self.at >= self.ttl:
                self.value = self.read()
                self.at = now
            return None if self.value is None else self.value + (now - self.at)


def presence_quiet_sec(cfg):
    """config presence_quiet_sec: 0 이상 초(0이면 끔). 형식이 틀리면 기본값."""
    v = cfg.get("presence_quiet_sec", PRESENCE_QUIET_SEC)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
        return v
    log.warning("presence_quiet_sec 형식이 틀려 기본값 %s를 쓴다", PRESENCE_QUIET_SEC)
    return PRESENCE_QUIET_SEC


# ---------------------------------------------------------------- 미답 재알림

def reminder_intervals(cfg):
    """config reminder_after_sec: 양수 초 목록(빈 목록이면 재알림 끔). 형식이 틀리면 기본값."""
    v = cfg.get("reminder_after_sec", list(REMINDER_AFTER_SEC))
    if isinstance(v, list) and all(isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 for x in v):
        return sorted(v)
    log.warning("reminder_after_sec 형식이 틀려 기본값 %s를 쓴다", list(REMINDER_AFTER_SEC))
    return list(REMINDER_AFTER_SEC)


class Reminders:
    """같은 막힘(터미널, (state, msg))이 계속되면 첫 알림 뒤 intervals초마다 한 번씩 다시 알릴 일정.
    막힘이 풀리거나 바뀌거나 터미널이 사라지면(Tracker가 cancel) 지운다. 확인은 poll_loop 주기에서 due()로."""

    def __init__(self, intervals, clock=time.monotonic):
        self.intervals = list(intervals)
        self.clock = clock
        self.lock = threading.Lock()
        self.items = {}

    def start(self, tid, key, name):
        if not self.intervals:
            return
        with self.lock:
            self.items[tid] = {"key": key, "name": name, "t0": self.clock(), "sent": 0}

    def cancel(self, tid):
        with self.lock:
            self.items.pop(tid, None)

    def due(self):
        """지금 보낼 재알림 [(tid, key, n, name)]. n은 1부터. 여러 시점을 한꺼번에 넘겼으면 마지막 것 하나만."""
        now = self.clock()
        out = []
        with self.lock:
            for tid, it in list(self.items.items()):
                passed = sum(1 for s in self.intervals if now - it["t0"] >= s)
                if passed > it["sent"]:
                    it["sent"] = passed
                    out.append((tid, it["key"], passed, it["name"]))
                if it["sent"] >= len(self.intervals):
                    del self.items[tid]
        return out


# ---------------------------------------------------------------- 막힘 시작 시각

class BlockedSince:
    """터미널별로 blocked가 시작된 시각(epoch ms)을 기억한다. hc의 status_ms는 의미가 확인되지 않아 쓰지 않는다.

    blocked가 아닌 관측이 한 번이라도 있으면 지우고, 사라진 터미널도 지운다.
    서버를 다시 켠 시점에 이미 막혀 있던 터미널은 그때부터 센다.
    """

    def __init__(self, wall=time.time):
        self.wall = wall
        self.lock = threading.Lock()
        self.since = {}

    def update(self, observed):
        """observed: {tid: blocked 여부}. {tid: blocked_since(ms)|None}를 돌려준다."""
        now_ms = int(self.wall() * 1000)
        out = {}
        with self.lock:
            for tid in list(self.since):
                if tid not in observed:
                    del self.since[tid]
            for tid, blocked in observed.items():
                if blocked:
                    out[tid] = self.since.setdefault(tid, now_ms)
                else:
                    self.since.pop(tid, None)
                    out[tid] = None
        return out


# ---------------------------------------------------------------- 여러 PC(앱 목록·알림 구분)

def server_tag(token):
    """알림에 넣는 PC 표시. 앱은 저장한 토큰으로 같은 값을 계산해 알림을 보낸 PC를 고른다.
    sha256("sheltie-server:" + 토큰) hex 앞 12자(토큰 자체는 드러나지 않는다)."""
    return hashlib.sha256(("sheltie-server:" + (token or "")).encode()).hexdigest()[:12]


def machine_name():
    """/api/health가 주는 PC 이름(앱이 처음 추가할 때 기본 이름). 호스트 이름에서 .local을 뗀다."""
    try:
        name = socket.gethostname() or ""
    except OSError:
        return None
    if name.lower().endswith(".local"):
        name = name[:-6]
    return name or None


def git_branch(cwd, max_up=40):
    """cwd가 속한 git 저장소의 현재 브랜치. 저장소가 아니면 None, 브랜치가 없으면(detached) 커밋 앞 7자.
    git을 부르지 않고 .git/HEAD를 직접 읽는다(worktree의 `gitdir:` 파일도 따라간다).
    일반 파일만 읽고(FIFO 등에서 멈추지 않게), 결과는 브랜치 이름 형식이나 커밋 hex일 때만 돌려준다
    (심볼릭 링크가 저장소 밖 파일을 가리켜도 그 내용이 나가지 않게)."""
    if not isinstance(cwd, str) or not is_abs_path(cwd):
        return None

    def read_regular(path):
        # O_NONBLOCK: FIFO를 열 때 막히지 않는다. 연 뒤 fstat으로 일반 파일인지 본다(확인과 열기 사이 바꿔치기 방지).
        if not os.path.isfile(path):
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            return os.read(fd, 4096).decode("utf-8", "replace")
        finally:
            os.close(fd)

    def safe_branch(name):
        if re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", name) and ".." not in name:
            return name
        return None
    d = os.path.normpath(cwd)
    for _ in range(max_up):
        dot = os.path.join(d, ".git")
        head = None
        try:
            if os.path.isdir(dot):
                head = os.path.join(dot, "HEAD")
            elif os.path.isfile(dot):
                line = (read_regular(dot) or "").strip()
                if line.startswith("gitdir:"):
                    gd = line[len("gitdir:"):].strip()
                    if not os.path.isabs(gd):
                        gd = os.path.normpath(os.path.join(d, gd))
                    head = os.path.join(gd, "HEAD")
            if head:
                ref = read_regular(head)
                if ref is None:
                    return None
                ref = ref.strip()
                if ref.startswith("ref:"):
                    ref = ref[4:].strip()
                    return safe_branch(ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref)
                if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", ref):
                    return ref[:7]
                return None
        except OSError:
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


class BranchCache:
    """cwd별 브랜치를 잠깐 기억한다(목록은 5초마다 불린다)."""

    def __init__(self, ttl=10.0, clock=time.monotonic, reader=git_branch):
        self.ttl = ttl
        self.clock = clock
        self.reader = reader
        self.lock = threading.Lock()
        self.cache = {}

    def get(self, cwd):
        if not isinstance(cwd, str) or not cwd:
            return None
        now = self.clock()
        with self.lock:
            hit = self.cache.get(cwd)
            if hit and now - hit[0] < self.ttl:
                return hit[1]
        try:
            b = self.reader(cwd)
        except Exception:  # noqa: BLE001 - 브랜치 실패가 목록을 막지 않게
            b = None
        with self.lock:
            self.cache[cwd] = (now, b)
            if len(self.cache) > 512:
                self.cache.clear()
        return b


# ---------------------------------------------------------------- 훅 세션(herdr 없이)
#
# Claude Code·Codex·Qwen Code 공식 훅과 OpenCode 플러그인(설치기가 쓰는 sheltie.js)이
# `sheltie.py hook <claude|codex|qwen|opencode>`로 이벤트 JSON을 POST /hook/<agent>에 보낸다.
# 막힘(PermissionRequest, PreToolUse AskUserQuestion·ExitPlanMode)은 폰 답이 올 때까지 그 요청을 붙잡았다가
# 결정을 돌려준다. 세션 하나가 터미널 하나(id "h" + session_id 영숫자 끝 12자)이고, App은 MultiBackend로
# hc 터미널과 같은 자리에서 다룬다. 화면·키·새 작업은 없다. 글 보내기는 Claude 세션만, Stop 훅 asyncRewake의
# hook-wait로 깨워서 한다(caps ["send"], 아래 HOOK_WAKE_*).

HOOK_AGENTS = ("claude", "codex", "qwen", "opencode", "agy")
# 우리 훅을 빌려 부르는 다른 에이전트의 표시(Grok Build 1.0.77 실측: GROK_* 환경변수,
# camelCase 필드 hookEventName·sessionId·workspaceRoot를 snake_case와 같이 보낸다. Cursor 2026.11.19는
# ~/.claude/settings.json 훅을 claude-code 호환으로 부르며 cursor_version·conversation_id를 넣는다).
FOREIGN_HOOK_ENV = ("GROK_SESSION_ID", "GROK_HOOK_EVENT")


def headless_claude(env):
    """`claude -p`·Agent SDK 실행(CLAUDE_CODE_ENTRYPOINT=sdk-cli/sdk-ts/sdk-py): 사람이 보는 세션이 아니다.
    스크립트가 돌릴 때마다 종료 알림이 쌓이고 권한 요청을 붙잡으면 스크립트가 멈추니 훅을 넘긴다."""
    return str(env.get("CLAUDE_CODE_ENTRYPOINT") or "").startswith("sdk-")


# agy(1.5.23 실측): `agy -p`(--print·--prompt)와 대화형(-i)은 훅 본문·환경변수·대화 DB가 모두 같다(cwd 값만 다르고
# 그것도 대화형이 항상 비는 건 아니다). 다른 점은 훅의 부모 프로세스(agy) 실행 줄뿐이다: `agy -p say ok` / `agy -i say ok`.
AGY_VALUE_FLAGS = frozenset((
    "--add-dir", "--agent", "--conversation", "-r", "--resume", "--effort", "--mode", "--model", "--project",
    "--settings", "--input-format", "--output-format", "--json-schema", "--log-file", "--print-timeout", "--log-level"))


def agy_print_mode(cmdline):
    """agy 실행 줄이 비대화형 한 번 실행(-p·--print·--prompt)인가. 첫 위치 인자(acp 같은 하위 명령)나 -i를 만나면 아니다.
    프롬프트 글에 든 "-p"는 보지 않는다(-i 값은 읽지 않고 멈춘다)."""
    toks = str(cmdline or "").split()
    if not toks or os.path.basename(toks[0]).lower() not in ("agy", "agy.exe"):
        return False
    i = 1
    while i < len(toks):
        t = toks[i]
        if t in ("-p", "--print", "--prompt") or t.startswith(("-p=", "--print=", "--prompt=")):
            return True
        if t in ("-i", "--prompt-interactive") or t.startswith(("-i=", "--prompt-interactive=")):
            return False
        if not t.startswith("-"):
            return False
        i += 2 if t in AGY_VALUE_FLAGS else 1
    return False


def agy_headless_parent(ppid=None, runner=None):
    """이 훅을 부른 agy가 `agy -p` 한 번 실행인가(맥·리눅스 ps). 못 읽거나 Windows면 False(세션을 숨기지 않는다)."""
    if IS_WINDOWS:
        return False
    runner = runner or subprocess.run
    ppid = os.getppid() if ppid is None else ppid
    try:
        ps = next((p for p in ("/bin/ps", "/usr/bin/ps") if os.path.exists(p)), "ps")
        r = runner([ps, "-o", "command=", "-p", str(ppid)], capture_output=True, text=True, timeout=3, shell=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return agy_print_mode((r.stdout or "").strip())
# claude(2.1.333 실측): 데스크톱 세션의 Bash에서 `claude -p`를 돌리면 자식에도 부모의 CLAUDE_CODE_ENTRYPOINT=claude-desktop이
# 그대로 남아 headless_claude(env)가 놓친다. 그래서 agy처럼 훅의 부모 프로세스(claude) 실행 줄의 -p/--print로 판별한다.
CLAUDE_VALUE_FLAGS = frozenset((
    "--model", "--permission-mode", "--max-turns", "--output-format", "--input-format", "--settings", "--append-system-prompt",
    "--system-prompt", "--append-system-prompt-file", "--system-prompt-file", "--resume", "-r", "--session-id", "--fallback-model",
    "--max-budget-usd", "--agent", "--agents", "--effort", "--json-schema", "--name", "-n", "--setting-sources", "--debug-file",
    "--permission-prompt-tool", "--betas", "--plugin-dir", "--add-dir", "--allowedTools", "--allowed-tools", "--disallowedTools",
    "--disallowed-tools", "--tools", "--mcp-config"))


def claude_print_mode(cmdline):
    """claude 실행 줄이 비대화형 한 번 실행(-p·--print)인가. 값을 받는 플래그의 값은 건너뛰고, 첫 위치 인자(프롬프트 글·하위 명령)를
    만나면 아니다(ps 줄은 공백으로 쪼개져 값 안의 "-p"에 속을 수 있어서). node로 실행된 줄(node …/claude/cli.js)도 읽는다."""
    toks = str(cmdline or "").split()
    base = lambda t: os.path.basename(t).lower()
    if toks and base(toks[0]) in ("node", "node.exe") and len(toks) > 1 and "claude" in toks[1].lower():
        toks = toks[1:]
    elif not toks or base(toks[0]) not in ("claude", "claude.exe"):
        return False
    i = 1
    while i < len(toks):
        t = toks[i]
        if t in ("-p", "--print") or t.startswith("--print="):
            return True
        if not t.startswith("-"):
            return False
        i += 2 if t in CLAUDE_VALUE_FLAGS else 1
    return False


def claude_headless_parent(ppid=None, runner=None):
    """이 훅을 부른 claude가 `claude -p` 한 번 실행인가(맥·리눅스 ps). 훅이 sh -c로 불리면 한두 단계 위까지 본다.
    못 읽거나 Windows면 False(세션을 숨기지 않는다)."""
    if IS_WINDOWS:
        return False
    runner = runner or subprocess.run
    pid = os.getppid() if ppid is None else ppid
    ps = next((p for p in ("/bin/ps", "/usr/bin/ps") if os.path.exists(p)), "ps")
    for _ in range(3):
        try:
            r = runner([ps, "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True, timeout=3, shell=False)
        except (OSError, subprocess.SubprocessError):
            return False
        parts = (r.stdout or "").strip().split(None, 1)
        if len(parts) < 2:
            return False
        cmd = parts[1]
        if os.path.basename(cmd.split()[0]).lower() in ("sh", "bash", "zsh", "dash"):
            pid = parts[0]
            continue
        return claude_print_mode(cmd)
    return False


FOREIGN_HOOK_KEYS = ("workspaceRoot", "hookEventName", "cursor_version")
# app 값은 hc status가 그 에이전트에 쓰는 이름(Qwen "qwen-code")이나 에이전트 이름 그대로
HOOK_APPS = {"claude": "claude-code", "codex": "codex", "qwen": "qwen-code", "opencode": "opencode", "agy": "agy",
             # ACP로만 등록되는 에이전트(훅 없음): hc status.app 값(Cursor는 "cursor-agent")에 맞춘다
             "gemini": "gemini", "copilot": "copilot", "cursor": "cursor-agent", "opencode-local": "opencode",
             "grok": "grok"}
HOOK_OPENCODE_AGENTS = ("opencode", "opencode-local")  # 기록이 opencode.db(SQLite)인 세션
# 우리가 등록하는 이벤트. 그 밖의 이름은 세션을 만들지 않고 넘긴다(다른 에이전트가 빌려 부르는 이벤트 등)
HOOK_EVENTS = ("SessionStart", "SessionEnd", "UserPromptSubmit", "Stop", "PermissionRequest", "PreToolUse",
               "PostToolUse", "PostToolUseFailure")
# Claude의 도구 실행 끝 이벤트(PostToolUse 성공, PostToolUseFailure 실패·중단): 붙잡힌 같은 요청이 PC에서 이미 승인돼
# 실행됐다는 신호다. PC에서 "거절"하면 어떤 신호도 오지 않는다(실측 2.1.332: PermissionDenied는 자동 모드 분류기 전용).
HOOK_TOOL_DONE_EVENTS = ("PostToolUse", "PostToolUseFailure")
HOOK_ALWAYS_AGENTS = ("claude", "opencode", "agy")  # agy는 ACP 권한 요청에 allow_always가 있을 때만 always_perms가 생긴다
# UserPromptSubmit에 사용자가 친 글(prompt)을 주는 에이전트: 끝남 알림을 사용자 말 하나당 한 번으로 묶는다.
# OpenCode 플러그인의 UserPromptSubmit은 busy 상태에서 만든 것이라 글이 없다: 묶지 않는다.
HOOK_DONE_GATE_AGENTS = ("claude", "codex", "qwen", "agy")
# 사용자가 친 말이 아니라 세션을 자동으로 깨운 프롬프트의 시작(예약 작업, 다른 Claude 세션이 보낸 말).
# 대화 보기에서는 숨기지 않고 끝남 알림 판정에만 쓴다(실측: Claude 데스크톱 앱 기록의 origin task-notification·peer).
HOOK_AUTO_PROMPT_PREFIXES = ("<scheduled-task", "<cross-session-message", "Another Claude session sent a message:")  # 계속 허용을 결정으로 돌려줄 수 있는 에이전트
# Qwen은 이 도구들에 allow를 줘도 대화상자를 띄운다(requiresUserInteraction, 0.28.3 번들): 붙잡지 않는다
QWEN_HOOK_INTERACTIVE = ("ask_user_question", "exit_plan_mode", "propose_goal")
QWEN_HOOK_TITLES = {"run_shell_command": "Shell", "write_file": "WriteFile", "edit": "Edit"}
OPENCODE_HOOK_TITLES = {"bash": "Shell command", "edit": "Edit file", "write": "Write file"}
OPENCODE_HOOK_MAX_ALWAYS = 50
# Antigravity CLI(agy 1.5.8)의 훅: 이벤트 JSON이 camelCase(hookEventName·conversationId·toolCall)이고 세션 끝 이벤트가 없다.
# PreToolUse는 모든 도구(읽기 포함)마다 오고, 출력에 decision이 없으면(`{}`) 거부된다(빈 출력·exit 0은 허용, 실측).
# 그래서 붙잡는 도구는 실행·쓰기뿐이고 나머지는 출력 없이 넘긴다. 못 붙잡으면 {"decision": "ask"}(agy 평소 승인).
AGY_HOLD_TOOLS = ("run_command", "write_file", "edit_file", "replace_file_content", "multi_replace_file_content",
                  "send_command_input")
AGY_HOOK_TITLES = {"run_command": "Shell command", "write_file": "Write file", "edit_file": "Edit file",
                   "replace_file_content": "Edit file", "multi_replace_file_content": "Edit file",
                   "send_command_input": "Command input"}
CLAUDE_HOOK_TITLES = {"Bash": "Bash command", "Write": "Create file", "Edit": "Edit file"}
AGY_ARG_KEYS = {"CommandLine": "command", "Path": "file_path", "Content": "content", "toolSummary": "description"}
HOOK_HOLD_SEC = 540           # 훅 타임아웃(600초)보다 짧게. 지나면 결정 없이 {} → 터미널 대화상자로
HOOK_CLIENT_TIMEOUT = 590     # hook 하위 명령이 서버 답을 기다리는 상한(초)
HOOK_POLL = 0.2               # 붙잡은 동안 폰 답·연결 끊김을 보는 간격(초)
HOOK_MAX_BODY = 4 * 1024 * 1024  # Write의 tool_input에는 파일 내용 전체가 들어 있다
HOOK_MAX_OUT = 1024 * 1024
HOOK_STALE_SEC = 24 * 3600    # 이 시간 동안 이벤트가 없던 세션은 목록에서 뺀다(SessionEnd 없이 죽은 세션)
HOOK_REJECT_MSG = "Rejected from phone (Sheltie)"
HOOK_PROXY_HEADERS = ("Tailscale-User-Login", "Tailscale-User-Name", "X-Forwarded-For")
HOOK_HOLD_TOOLS = ("AskUserQuestion", "ExitPlanMode")
HOOK_CAPS = ["read", "keys", "send"]  # hc 터미널이 지원하는 것. 훅 세션은 [](깨우기가 되는 Claude 세션만 ["send"])
HOOK_FREE_TEXT = "Type something."
HOOK_PLAN_FREE_TEXT = "Tell Claude what to change"
HOOK_NO_REPLY = object()      # 클라이언트가 이미 끊겼다: 아무것도 쓰지 않는다
HOOK_WRITTEN = object()       # 응답을 이미 썼다(폰 글 전달: 쓰기가 성공해야 전달 확정)
# 폰 → 훅 세션 글 보내기(Claude만). Stop 훅 asyncRewake가 `sheltie.py hook-wait claude`를 띄워 두고, 글이 오면
# stderr에 HOOK_WAKE_MARK + 글을 쓰고 exit 2 → Claude Code가 그 글을 system-reminder로 넣고 세션을 깨운다
# (2.1.326 실측: `Stop hook blocking error from command "Stop": <stderr>`). 표시 HOOK_WAKE_MARK는 대화 기록 쪽에 있다.
HOOK_WAKE_AGENTS = ("claude",)
HOOK_WAIT_HOLD_SEC = 540      # 대기 요청 하나를 붙잡는 상한. 지나면 {"again": true} → 클라이언트가 다시 붙는다
HOOK_WAIT_MAX_SEC = 86400 - 60  # hook-wait 프로세스 전체 수명(훅 timeout 86400보다 짧게)
HOOK_WAIT_DOWN_SEC = 120      # 서버가 이만큼 계속 안 닿으면 hook-wait는 조용히 0으로 끝난다
HOOK_WAIT_BACKOFF = (0.5, 1, 2, 4, 8)
HOOK_INBOX_MAX = 20           # 세션당 전달 못 한 글 상한
HOOK_SEND_WAIT = 1.0          # send가 바로 전달됐는지 기다려 보는 시간(초). 넘으면 queued: true
# hook-wait가 wait 요청 본문에 넣는 자기 표시 {"started": 프로세스 시작 time.time(), "pid": pid}.
# 서버는 세션마다 본 가장 늦은 started만 대기자로 받는다(옛 Stop의 프로세스가 재접속해 새 것을 밀어내지 않게).
HOOK_WAIT_STAMP_KEY = "sheltie_wait"
# 턴은 끝났지만 백그라운드 작업이 남은 Claude 세션(Stop 본문 background_tasks, 2.1.331 실측: 백그라운드 Bash·
# 서브에이전트·워크플로·monitor의 {id, type, status, description}). 남은 작업이 있으면 done 대신 working으로 보이고,
# 대화 기록에 그 작업의 <task-notification>이 오거나 다음 Stop이 빈 목록을 주면 done. 감시(monitor)는 일이 아니다
# (persistent면 세션 끝까지 돈다). 예약 깨우기(session_crons)도 진행 중으로 치지 않는다.
HOOK_BG_SKIP_TYPES = ("monitor",)
HOOK_BG_END_STATUSES = ("completed", "failed", "killed", "stopped")
HOOK_BG_MAX_TASKS = 200
# 남은 작업이 모두 끝난 뒤 대화 기록이 이만큼 멈춰 있으면 done. 완료 알림으로 깨어난 턴은 UserPromptSubmit 없이
# 바로 돈다(2.1.331 실측): 그 턴이 기록을 쓰는 동안은 working으로 두고 보통은 그 턴의 Stop(빈 목록)이 done을 만든다.
HOOK_BG_GRACE_SEC = 45
HOOK_BG_MAX_SEC = 6 * 3600    # 완료 기록 없이 이만큼 지나면 working을 거둔다(알림이 끝내 오지 않는 경우)
HOOK_BG_READ_MAX = 4 * 1024 * 1024  # 한 번에 읽을 대화 기록 늘어난 부분 상한
HOOK_BG_NOTE_RE = re.compile(r"<task-id>([A-Za-z0-9_-]{1,64})</task-id>")
# 맥 앱 Code 세션이 턴 끝에 띄우는 다음 단계 카드(도구 {recap, ask, actions:[{label}]}, 2.1.331 실측). 훅으로 붙잡을 수는
# 없고(PostToolUse로만 안다) 턴이 끝난 뒤 ask가 있으면 확인 요청(blocked)으로 보인다. 답은 폰 글(깨우기)로 전달한다.
HOOK_WRAP_UP_TOOL = "mcp__ccd_turn__wrap_up"
HOOK_ASK_MAX_ACTIONS = 8


def hook_ask_card(tool_input):
    """wrap_up 입력 → {"ask", "prompt"} 또는 None(ask가 비었다). prompt는 질문 카드 모양(선택지 = actions 라벨 + 자유 입력)."""
    inp = tool_input if isinstance(tool_input, dict) else {}
    ask = inp.get("ask")
    if not isinstance(ask, str) or not ask.strip():
        return None
    ask = ask.strip()[:1000]
    labels = []
    acts = inp.get("actions") if isinstance(inp.get("actions"), list) else []
    for a in acts:
        label = a.get("label") if isinstance(a, dict) else None
        if isinstance(label, str) and label.strip() and "\n" not in label and label.strip() not in labels:
            labels.append(label.strip()[:200])
        if len(labels) >= HOOK_ASK_MAX_ACTIONS:
            break
    options = [(lb, None) for lb in labels] + [(HOOK_FREE_TEXT, None)]
    p = _finish("question", None, ask, None, options, selected=0, free_text_index=len(labels))
    return {"ask": ask, "labels": labels, "prompt": _hook_card_id(p, [inp], secrets.token_hex(8))}


# hook 하위 명령이 Stop 본문에 넣는 자기 부모 pid(Claude 프로세스). 서버는 이 pid가 사라지면 남은 작업도 끝난 것으로 본다.
HOOK_PPID_KEY = "sheltie_ppid"
HOOK_PID_CHECK_SEC = 15  # 훅 세션의 Claude 생존 확인 간격(세션별, 초)


def hook_bg_tasks(body):
    """Stop의 background_tasks → 진행 중 작업 id 집합(monitor·끝난 것 제외). 필드가 없는 옛 버전은 None."""
    v = body.get("background_tasks") if isinstance(body, dict) else None
    if not isinstance(v, list):
        return None
    ids = set()
    for t in v[:HOOK_BG_MAX_TASKS]:
        if not isinstance(t, dict):
            continue
        i = t.get("id")
        if not isinstance(i, str) or not i or len(i) > 64:
            continue
        if t.get("type") in HOOK_BG_SKIP_TYPES or t.get("status") in HOOK_BG_END_STATUSES:
            continue
        ids.add(i)
    return ids


def hook_bg_notes(path, off, limit=HOOK_BG_READ_MAX):
    """대화 기록 off 뒤에 붙은 줄에서 끝난 백그라운드 작업 id 집합과 다음 off. 마지막 줄이 덜 쓰였으면 거기서 멈춘다.
    알림 블록은 사용자 쪽 줄(queue-operation·user 글·attachment)에서만 센다(도구 출력에 인용된 글은 넘긴다)."""
    done = set()
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size < off:  # 파일이 바뀌었다(덮어씀): 처음부터
                off = 0
            f.seek(off)
            data = f.read(min(limit, size - off))
    except OSError:
        return done, off
    end = data.rfind(b"\n")
    if end < 0:
        return done, off
    for raw in data[:end].split(b"\n"):
        if b"<task-notification>" not in raw:
            continue
        try:
            d = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(d, dict):
            continue
        kind = d.get("type")
        if kind == "queue-operation":
            text = d.get("content")
        elif kind == "attachment":
            text = json.dumps(d.get("attachment"), ensure_ascii=False)
        elif kind == "user":
            c = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
            if isinstance(c, list):
                text = "\n".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"
                                 and isinstance(b.get("text"), str))
            else:
                text = c
        else:
            continue
        if isinstance(text, str):
            done.update(HOOK_BG_NOTE_RE.findall(text))
    return done, off + end + 1


def claude_pid_alive(pid):
    """pid가 살아 있는 Claude 프로세스면 True, 없으면 False, Claude가 아니거나 알 수 없으면 None(윈도우 포함)."""
    if IS_WINDOWS or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return None
    try:
        r = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    name = (r.stdout or "").strip()
    if r.returncode != 0 or not name:
        return False
    return True if "claude" in os.path.basename(name).lower() else None


def hook_add_ppid(raw, ppid=None):
    """Claude 훅 본문(모든 이벤트)에 부모 pid(HOOK_PPID_KEY)를 넣는다. 읽을 수 없는 본문은 그대로."""
    if b'"hook_event_name"' not in raw:
        return raw
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return raw
    if not isinstance(d, dict) or not isinstance(d.get("hook_event_name"), str):
        return raw
    d[HOOK_PPID_KEY] = os.getppid() if ppid is None else ppid
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def hook_wait_stamp(body):
    """wait 본문의 (started, pid). 없거나 모양이 틀리면 None(옛 클라이언트: 순서 확인 없이 받는다)."""
    v = body.get(HOOK_WAIT_STAMP_KEY) if isinstance(body, dict) else None
    if not isinstance(v, dict):
        return None
    t, pid = v.get("started"), v.get("pid")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
        return None
    if isinstance(pid, bool) or not isinstance(pid, int):
        return None
    return (float(t), pid)


def hook_prompt_is_user(prompt):
    """UserPromptSubmit의 prompt가 사용자가 친 말인가. 대화 보기와 같은 기준(_user_text)으로 내부 블록
    (<task-notification>·<system-reminder>·<side-sessions-event>·<ci-monitor-event>·<local-command-…> 등)을 빼고
    보일 글이 남아야 한다. 폰에서 보낸 글(깨우기 블록)은 사용자 말이다. prompt가 없는 버전은 알림을 막지 않게 True."""
    if not isinstance(prompt, str):
        return True
    text = _user_text(prompt)
    return bool(text) and not text.lstrip().startswith(HOOK_AUTO_PROMPT_PREFIXES)


def hook_session_tid(session_id):
    """session_id → 훅 세션 id("h" + 영숫자 끝 12자). 못 만들면 None.
    끝을 쓴다: Codex는 UUIDv7이라 앞 12자가 밀리초 시각이어서 같은 순간에 시작한 세션끼리 겹친다."""
    if not isinstance(session_id, str):
        return None
    s = re.sub(r"[^A-Za-z0-9]", "", session_id)[-12:]
    return "h" + s if s else None


def agy_tool_input(args):
    """agy 도구 인자(CommandLine·Path·Content…) → Claude 훅 모양 tool_input(command·file_path·content…을 더한 사본)."""
    args = args if isinstance(args, dict) else {}
    inp = dict(args)
    for k, v in AGY_ARG_KEYS.items():
        if isinstance(args.get(k), str) and args[k]:
            inp[v] = args[k]
    return inp


def agy_hook_body(raw):
    """agy 훅 본문 → Claude 훅 모양(hook_event_name·session_id·cwd·tool_name·tool_input·prompt). 쓰지 않는 이벤트는 None,
    세션을 알 수 없는 본문은 {}. PreInvocation은 턴마다 invocationNum 0으로 시작한다(Claude의 UserPromptSubmit),
    Stop은 턴 끝, SessionStart는 대화의 첫 턴에 한 번."""
    ev = raw.get("hookEventName")
    cid = raw.get("conversationId")
    if not isinstance(ev, str) or not isinstance(cid, str) or not cid:
        return {}
    ws = raw.get("workspacePaths")
    cwd = raw.get("cwd") if isinstance(raw.get("cwd"), str) and raw.get("cwd") else (
        ws[0] if isinstance(ws, list) and ws and isinstance(ws[0], str) else None)
    out = {"session_id": cid, "cwd": cwd}
    tp = raw.get("transcriptPath")
    if isinstance(tp, str) and tp:
        out["transcript_path"] = tp
    if ev == "PreInvocation":
        if raw.get("invocationNum") != 0:
            return None
        out["hook_event_name"] = "UserPromptSubmit"
        out["prompt"] = raw.get("lastUserInput") if isinstance(raw.get("lastUserInput"), str) else None
    elif ev in ("SessionStart", "Stop"):
        out["hook_event_name"] = ev
    elif ev == "PreToolUse":
        tc = raw.get("toolCall") if isinstance(raw.get("toolCall"), dict) else {}
        inp = agy_tool_input(tc.get("args"))
        out.update({"hook_event_name": ev, "tool_name": tc.get("name") if isinstance(tc.get("name"), str) else "tool",
                    "tool_input": inp})
    else:
        return None
    return out


AGY_CID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def agy_transcript_path(cid, home):
    """Antigravity conversationId → brain/<cid>/.system_generated/logs/transcript(_full).jsonl. 없으면 None."""
    if not isinstance(cid, str) or not AGY_CID_RE.match(cid):
        return None
    for sub in ("antigravity", "antigravity-cli"):
        for fname in ("transcript_full.jsonl", "transcript.jsonl"):
            p = os.path.join(home, ".gemini", sub, "brain", cid, ".system_generated", "logs", fname)
            if os.path.isfile(p):
                found = hook_transcript_path(p, home)
                if found:
                    return found
    return None


def hook_transcript_path(path, home):
    """훅이 준 transcript_path가 ~/.claude/projects, Codex sessions, Qwen projects, Antigravity brain(그리고 ACP 세션의
    Copilot session-state·Gemini tmp·Grok sessions) 아래 .jsonl이면 실제 경로, 아니면 None."""
    if not isinstance(path, str) or not path.endswith(".jsonl") or "\x00" in path or len(path) > 4096:
        return None
    try:
        real = os.path.realpath(path)
        for base in (os.path.join(home, ".claude", "projects"), codex_sessions_dir(home),
                     os.path.join(qwen_dir(home), "projects"),
                     os.path.join(home, ".gemini", "antigravity", "brain"),
                     os.path.join(home, ".gemini", "antigravity-cli", "brain")):
            rb = os.path.realpath(base)
            if real.startswith(rb.rstrip(os.sep) + os.sep):
                return real
        # ACP로 연 Copilot·Gemini CLI·Grok 기록(서버가 세션 id로 찾는다): 파일 자체가 심볼릭 링크면 받지 않는다
        if os.path.islink(path):
            return None
        for base in (os.path.join(copilot_dir(home), "session-state"), os.path.join(gemini_dir(home), "tmp"),
                     os.path.join(grok_dir(home), "sessions")):
            rb = os.path.realpath(base)
            if real.startswith(rb.rstrip(os.sep) + os.sep):
                return real
    except (OSError, ValueError):
        pass
    return None


def hook_opencode_db(path, home):
    """OpenCode 플러그인이 준 opencode_db가 home 아래 실제 파일이고 이름이 opencode.db면 실제 경로, 아니면 None."""
    if not isinstance(path, str) or not path or "\x00" in path or len(path) > 4096:
        return None
    try:
        real = os.path.realpath(path)
        rh = os.path.realpath(home)
        if os.path.basename(real) != "opencode.db" or not real.startswith(rh.rstrip(os.sep) + os.sep):
            return None
        if not stat.S_ISREG(os.stat(real).st_mode):
            return None
        return real
    except (OSError, ValueError):
        return None


def _hook_str(v, n=MAX_PROMPT_BODY):
    return v[:n] if isinstance(v, str) and v else None


def hook_tool_body(tool, inp):
    """카드 본문: 무엇을 승인하는지(명령·파일 경로·바꿀 내용). 비지 않는다."""
    inp = inp if isinstance(inp, dict) else {}
    parts = []
    for k in ("command", "file_path", "notebook_path", "path", "url"):
        v = _hook_str(inp.get(k))
        if v:
            parts.append(v)
    if tool in ("Write", "write_file"):  # Qwen write_file·edit은 Claude Write·Edit와 같은 인자다
        v = _hook_str(inp.get("content"), 4000)
        if v:
            parts.append(v)
    elif tool in ("Edit", "edit"):
        old, new = _hook_str(inp.get("old_string"), 2000), _hook_str(inp.get("new_string"), 2000)
        if old or new:
            parts.append("- %s\n+ %s" % (old or "", new or ""))
    desc = _hook_str(inp.get("description"), 1000)
    if desc:
        parts.append(desc)
    if not parts:
        parts.append(json.dumps(inp, ensure_ascii=False, indent=2)[:MAX_PROMPT_BODY] if inp else (tool or "tool"))
    return "\n\n".join(parts)[:MAX_PROMPT_BODY]


def opencode_hook_body(inp):
    """OpenCode 카드 본문: permission.asked의 metadata(command·filepath·diff), 없으면 patterns."""
    inp = inp if isinstance(inp, dict) else {}
    meta = inp.get("metadata") if isinstance(inp.get("metadata"), dict) else {}
    parts = []
    for k in ("command", "filepath", "filePath", "path", "url"):
        v = _hook_str(meta.get(k))
        if v:
            parts.append(v)
    diff = _hook_str(meta.get("diff"), 4000)
    if diff:
        parts.append(diff)
    if not parts:
        pats = inp.get("patterns") if isinstance(inp.get("patterns"), list) else []
        pats = [x for x in pats if isinstance(x, str) and x]
        if pats:
            parts.append("\n".join(pats))
    if not parts:
        parts.append(json.dumps(meta, ensure_ascii=False, indent=2)[:MAX_PROMPT_BODY] if meta else "tool")
    return "\n\n".join(parts)[:MAX_PROMPT_BODY]


def hook_opencode_always(patterns):
    """permission.asked의 always 패턴(이 OpenCode 프로세스 안에서만 남는 허용). 이상하면 []."""
    if not isinstance(patterns, list) or not 1 <= len(patterns) <= OPENCODE_HOOK_MAX_ALWAYS:
        return []
    if not all(isinstance(x, str) and x and len(x) <= 500 for x in patterns):
        return []
    return list(patterns)


def _hook_rule_text(rule):
    if not isinstance(rule, dict) or not isinstance(rule.get("toolName"), str):
        return None
    rc = rule.get("ruleContent")
    return "%s(%s)" % (rule["toolName"], rc) if isinstance(rc, str) and rc else rule["toolName"]


def hook_always_rules(suggestions):
    """permission_suggestions 중 계속 허용에 쓸 것: type addRules, behavior allow만(addDirectories·setMode는 쓰지 않는다).
    destination은 항상 session으로 바꾼다. Claude Code는 보통 localSettings로 제안하는데 그대로 돌려주면
    설정 파일에 영구 규칙이 남는다. 폰 버튼은 "이 세션 동안 허용"이다(SPEC: 영구 허용은 잠금화면 버튼에 붙이지 않는다)."""
    out = []
    if isinstance(suggestions, list):
        for s in suggestions:
            if (isinstance(s, dict) and s.get("type") == "addRules" and s.get("behavior") == "allow"
                    and isinstance(s.get("rules"), list) and s["rules"]
                    and all(_hook_rule_text(r) for r in s["rules"])):
                out.append(dict(s, destination="session"))
    return out


class HookHold:
    """붙잡힌 훅 요청 하나. state: waiting → decided(폰 답) | gone(PC가 먼저 답해 연결 끊김) | expired(시간 초과)."""

    def __init__(self, agent, event_name, kind, tool_name, tool_input, status, prompts, always_perms=None,
                 questions=None, acp=False, acp_allow_once=True):
        self.agent = agent
        self.acp = acp  # ACP session/request_permission 붙잡기: 결과는 훅 출력이 아니라 {decision} 모양(acp_outcome이 읽는다)
        self.acp_allow_once = acp_allow_once
        self.event_name = event_name
        self.kind = kind  # permission | question | plan
        self.tool_name = tool_name
        self.tool_input = tool_input if isinstance(tool_input, dict) else {}
        self.status = status
        self.prompts = prompts
        self.always_perms = always_perms or None
        self.questions = questions or []
        self.qi = 0
        self.answers = {}
        self.state = "waiting"
        self.result = None
        self.event = threading.Event()

    def prompt(self):
        if self.state != "waiting":
            return None
        return self.prompts[min(self.qi, len(self.prompts) - 1)]

    def allow(self, updated_input=None, perms=None):
        if self.acp and not perms and not self.acp_allow_once:
            return self.deny("no_allow_once")
        if self.agent == "agy" or self.acp:
            return {"decision": "allow", "always": True} if perms else {"decision": "allow"}
        if self.event_name == "PreToolUse":
            out = {"hookEventName": "PreToolUse", "permissionDecision": "allow"}
            if updated_input is not None:
                out["updatedInput"] = updated_input
        else:
            d = {"behavior": "allow"}
            if perms:
                d["updatedPermissions"] = perms
            out = {"hookEventName": "PermissionRequest", "decision": d}
        return {"hookSpecificOutput": out}

    def deny(self, message=HOOK_REJECT_MSG):
        if self.agent == "agy" or self.acp:
            return {"decision": "deny", "reason": message}
        if self.event_name == "PreToolUse":
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": message}}
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                       "decision": {"behavior": "deny", "message": message}}}


def _hook_card_id(p, tool_input, nonce):
    """카드 id: 화면 카드와 같은 prompt_id에 원본 tool_input 전체와 요청마다 다른 nonce를 섞는다.
    잘린 본문이 같아도, 같은 명령을 다시 물어도 이전 알림의 답이 새 요청에 들어가지 않게."""
    raw = json.dumps([prompt_id(p), tool_input, nonce], ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str).encode("utf-8")
    p["id"] = hashlib.sha256(raw).hexdigest()[:12]
    return p


def hook_permission_hold(agent, body):
    tool = body.get("tool_name") if isinstance(body.get("tool_name"), str) else "tool"
    inp = body.get("tool_input") if isinstance(body.get("tool_input"), dict) else {}
    nonce = secrets.token_hex(8)
    perms = []
    if agent == "claude":
        perms = hook_always_rules(body.get("permission_suggestions"))
    elif agent == "opencode":
        perms = hook_opencode_always(body.get("always"))
    yes, no, text = "Yes", "No", None
    if agent == "codex":
        title = CODEX_APPROVAL_TITLES.get("make the following edits" if tool == "apply_patch"
                                          else "run the following command") if tool in ("Bash", "apply_patch") else tool
        question = ("Would you like to make the following edits?" if tool == "apply_patch"
                    else "Would you like to run the following command?" if tool == "Bash"
                    else "Allow %s?" % tool)
    elif agent == "qwen":
        title = QWEN_HOOK_TITLES.get(tool, tool)
        question = "Do you want to proceed?"
        yes = QWEN_APPROVE_FIRST
    elif agent == "agy":
        title = AGY_HOOK_TITLES.get(tool, tool)
        question = "Do you want to proceed?"
    elif agent == "opencode":
        title = OPENCODE_HOOK_TITLES.get(tool, tool)
        question = "Permission required"
        yes, no, text = OPENCODE_PERM_LABELS[0], OPENCODE_PERM_LABELS[2], opencode_hook_body(inp)
    else:
        title = CLAUDE_HOOK_TITLES.get(tool, tool)
        question = "Do you want to proceed?"
    options = [(yes, None)]
    always = None
    if perms:
        always = len(options)
        if agent == "opencode":
            options.append(("%s: %s" % (OPENCODE_PERM_LABELS[1], ", ".join(perms))[:300], None))
        else:
            rules = [_hook_rule_text(r) for s in perms for r in s["rules"]]
            options.append(("Yes, and don't ask again this session for %s" % ", ".join(rules)[:300], None))
    reject = len(options)
    options.append((no, None))
    p = _finish("approval", title, question, text or hook_tool_body(tool, inp), options, selected=0,
                always_index=always, reject_index=reject)
    status = {"state": "blocked", "kind": "permission", "msg": "approve %s" % tool, "app": HOOK_APPS[agent]}
    return HookHold(agent, "PermissionRequest", "permission", tool, inp, status,
                    [_hook_card_id(p, inp, nonce)], always_perms=perms)


def acp_option_id(options, kind):
    for o in options:
        if isinstance(o, dict) and o.get("kind") == kind and isinstance(o.get("optionId"), str) and o["optionId"]:
            return o["optionId"]
    return None


def acp_permission_hold(tool, inp, options, title=None, agent="agy"):
    """ACP의 session/request_permission → 훅 승인 카드와 같은 모양의 붙잡기. allow_always 선택지가 있으면
    "이 세션 동안 허용" 카드 선택지를 더한다(always_perms가 그 표시). 카드 제목은 에이전트별 표(ACP_AGENTS titles)."""
    nonce = secrets.token_hex(8)
    has_always = acp_option_id(options, "allow_always") is not None
    has_once = acp_option_id(options, "allow_once") is not None
    opts = [("Yes", None)]
    always = None
    if has_always:
        always = len(opts)
        opts.append(("Yes, and don't ask again this session", None))
    reject = len(opts)
    opts.append(("No", None))
    titles = ACP_AGENTS[agent]["titles"]
    p = _finish("approval", titles.get(tool) or title or tool, "Do you want to proceed?",
                hook_tool_body(tool, inp), opts, selected=0, always_index=always, reject_index=reject)
    status = {"state": "blocked", "kind": "permission", "msg": "approve %s" % tool, "app": HOOK_APPS[agent]}
    return HookHold(agent, "PermissionRequest", "permission", tool, inp, status, [_hook_card_id(p, inp, nonce)],
                    always_perms=["session"] if has_always else None, acp=True, acp_allow_once=has_once)


def hook_question_hold(agent, body):
    """AskUserQuestion: 질문마다 카드 하나(탭처럼 차례로). 질문이 이상하면 None(붙잡지 않는다)."""
    inp = body.get("tool_input") if isinstance(body.get("tool_input"), dict) else {}
    qs = inp.get("questions")
    if not isinstance(qs, list) or not 1 <= len(qs) <= 8:
        return None
    clean = []
    for q in qs:
        if not isinstance(q, dict) or not isinstance(q.get("question"), str) or not q["question"]:
            return None
        opts = q.get("options")
        if not isinstance(opts, list) or not opts or len(opts) > 20:
            return None
        labels = []
        for o in opts:
            if not isinstance(o, dict) or not isinstance(o.get("label"), str) or not o["label"]:
                return None
            labels.append((o["label"], o.get("description") if isinstance(o.get("description"), str) else None))
        clean.append({"question": q["question"], "header": q.get("header") if isinstance(q.get("header"), str) else None,
                      "options": labels, "multi": bool(q.get("multiSelect"))})
    nonce = secrets.token_hex(8)
    prompts = []
    for i, q in enumerate(clean):
        options = list(q["options"])
        free = None
        if not q["multi"]:  # 화면 카드와 같게: 복수 선택에는 자유 입력을 두지 않는다
            free = len(options)
            options.append((HOOK_FREE_TEXT, None))
        tabs = ([{"label": c["header"] or c["question"][:40], "answered": k < i} for k, c in enumerate(clean)]
                if len(clean) > 1 else None)
        p = _finish("question", q["header"], q["question"], None, options, selected=0, multi=q["multi"],
                    free_text_index=free, tabs=tabs)
        prompts.append(_hook_card_id(p, [inp, i], nonce))
    status = {"state": "blocked", "kind": "question", "msg": clean[0]["question"][:200], "app": HOOK_APPS[agent]}
    return HookHold(agent, "PreToolUse", "question", "AskUserQuestion", inp, status, prompts, questions=clean)


def hook_plan_hold(agent, body):
    inp = body.get("tool_input") if isinstance(body.get("tool_input"), dict) else {}
    plan = _hook_str(inp.get("plan")) or _hook_str(inp.get("planFilePath")) or "(plan)"
    p = _finish("plan", "Ready to code?",
                "Claude has written up a plan and is ready to execute. Would you like to proceed?", plan,
                [("Yes", None), ("No, keep planning", None), (HOOK_PLAN_FREE_TEXT, None)],
                selected=0, free_text_index=2, reject_index=1)
    status = {"state": "blocked", "kind": "plan", "msg": None, "app": HOOK_APPS[agent]}
    return HookHold(agent, "PreToolUse", "plan", "ExitPlanMode", inp, status,
                    [_hook_card_id(p, inp, secrets.token_hex(8))])


class HookWaiter:
    """hook-wait 요청 하나(붙잡힌 스레드). end가 정해지면 그 이유로 끝난다. event는 끝남·새 글을 알린다."""

    def __init__(self):
        self.event = threading.Event()
        self.end = None


DESKTOP_TITLES_TTL = 15.0  # 데스크톱 앱 세션 제목을 다시 읽는 간격(초). 사이드바에서 제목을 바꾸면 이만큼 뒤에 따라간다
DESKTOP_TITLES_MAX = 400  # 제목으로 쓸 최대 글자 수


def desktop_sessions_dirs(home=None, env=None):
    """Claude 데스크톱 앱(Code 탭)이 세션 메타데이터를 두는 폴더 후보. 맥 ~/Library/Application Support/Claude,
    윈도우 %APPDATA%\\Claude와 MSIX 설치(스토어·winget)의 %LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude
    (MSIX 앱의 %APPDATA% 쓰기는 이곳으로 옮겨져 패키지 밖 프로세스인 서버에는 여기로 보인다)
    아래 claude-code-sessions/<계정>/<조직>/local_*.json."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    if sys.platform == "win32":
        roaming = env.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        local = env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        out = [os.path.join(roaming, "Claude", "claude-code-sessions")]
        pkgs = os.path.join(local, "Packages")
        try:
            names = sorted(n for n in os.listdir(pkgs) if n.startswith("Claude_"))
        except OSError:
            names = []
        out += [os.path.join(pkgs, n, "LocalCache", "Roaming", "Claude", "claude-code-sessions") for n in names]
        return out
    if sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return [os.path.join(base, "Claude", "claude-code-sessions")]


DESKTOP_LOCAL_RE = re.compile(r"^local_[A-Za-z0-9-]{1,80}$")


class DesktopTitles:
    """CLI 세션 id(훅 본문의 session_id) → 데스크톱 앱 사이드바 제목. 읽기만 한다.
    local_*.json의 cliSessionId·lastAssistantCliSessionId가 id, title이 제목. 파일은 mtime·크기가 바뀐 것만 다시 읽고
    폴더 훑기는 ttl마다 한 번(목록 요청 때). 폴더가 없거나 못 읽으면 None(폴더 이름을 쓴다)."""

    def __init__(self, roots, ttl=DESKTOP_TITLES_TTL, clock=time.monotonic):
        self.roots = [roots] if isinstance(roots, str) else list(roots)
        self.ttl = ttl
        self.clock = clock
        self.lock = threading.Lock()
        self._files = {}  # path → ((mtime_ns, size), [ids], title, local id)
        self._by_id = {}
        self._by_local = {}  # "local_…"(앱 답의 세션 링크) → [CLI id], 최근 것 먼저
        self._sessions = []  # 보관 안 된 앱 세션(sessions()가 준다)
        self.gen = 0  # 폴더를 다시 훑을 때마다 올라간다(HookBackend가 합칠 때 바뀐 게 있는지 본다)
        self._at = None

    def _scan(self):
        files = {}
        dirs = []
        for root in self.roots:
            try:
                accts = os.listdir(root)
            except OSError:
                continue
            for a in accts:
                try:
                    dirs += [os.path.join(root, a, o) for o in os.listdir(os.path.join(root, a))]
                except OSError:
                    continue
        for d in dirs:
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for n in names:
                if not (n.startswith("local_") and n.endswith(".json")):
                    continue
                p = os.path.join(d, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                key = (st.st_mtime_ns, st.st_size)
                old = self._files.get(p)
                if old is not None and old[0] == key:
                    files[p] = old
                    continue
                try:
                    with open(p, encoding="utf-8") as f:
                        meta = json.load(f)
                except (OSError, ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(meta, dict):
                    continue
                title = meta.get("title")
                title = " ".join(title.split())[:DESKTOP_TITLES_MAX] if isinstance(title, str) else ""
                ids = [v for v in (meta.get("lastAssistantCliSessionId"), meta.get("cliSessionId"))
                       if isinstance(v, str) and v]
                local = meta.get("sessionId")
                if not (isinstance(local, str) and local.startswith("local_")):
                    local = n[:-len(".json")]
                last = meta.get("lastActivityAt")
                last = last if isinstance(last, (int, float)) and not isinstance(last, bool) and last > 0 else 0
                cwd = meta.get("cwd")
                prior = meta.get("priorCliSessionIds")
                info = None if meta.get("isArchived") is True or not ids else {
                    "ids": ids, "title": title, "last": int(last),
                    "cwd": cwd if isinstance(cwd, str) and cwd else None,
                    "starred": meta.get("isStarred") is True,
                    "prior": [v for v in prior if isinstance(v, str) and v] if isinstance(prior, list) else []}
                files[p] = (key, ids, title, local, info)
        by_id = {}
        by_local = {}
        active = []
        # 같은 CLI id가 여러 파일에 있으면(포크 등) 최근에 바뀐 파일의 제목
        for p, (key, ids, title, local, info) in sorted(files.items(), key=lambda kv: kv[1][0][0]):
            if title:
                for i in ids:
                    by_id[i] = title
            if ids:
                by_local[local] = ids
            if info is not None:
                active.append(info)
        self._files = files
        self._by_id = by_id
        self._by_local = by_local
        self._sessions = active
        self.gen += 1

    def _refresh(self):
        """잠금 안에서 부른다. ttl이 지났으면 다시 훑는다."""
        now = self.clock()
        if self._at is None or now - self._at >= self.ttl:
            self._at = now
            try:
                self._scan()
            except Exception:  # 앱 파일 모양이 바뀌어도 목록은 폴더 이름으로 계속 나와야 한다
                log.warning("데스크톱 세션 제목 읽기 실패", exc_info=True)

    def title(self, session_id):
        if not isinstance(session_id, str) or not session_id:
            return None
        with self.lock:
            self._refresh()
            return self._by_id.get(session_id)

    def sessions(self):
        """앱 사이드바에 있는(isArchived가 아닌) 세션 [{ids, title, last(ms), cwd, starred, prior}]과 폴더를 훑은 횟수 gen.
        앱 폴더가 없으면 빈 목록."""
        with self.lock:
            self._refresh()
            return list(self._sessions), self.gen

    def cli_ids(self, local_id, fresh=False):
        """데스크톱 세션 id("local_…") → CLI 세션 id 목록(lastAssistantCliSessionId 먼저). 모르면 [].
        fresh: ttl과 상관없이 다시 훑는다(방금 만든 세션의 링크)."""
        if not isinstance(local_id, str) or not local_id.startswith("local_"):
            return []
        with self.lock:
            if fresh:
                self._at = None
            self._refresh()
            return list(self._by_local.get(local_id, []))


AGY_SIDEBAR_TTL = 3.0
AGY_ARCHIVED_RE = re.compile(r"\barchived\s*:\s*true\b")


def _pid_alive(pid):
    """프로세스 pid가 지금 살아 있는가."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return False
    if IS_WINDOWS:
        return proc_create_filetime(pid) is not None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _agy_hub_alive(agy_dir, pid_alive=_pid_alive):
    """~/.gemini/antigravity/daemon/hub_*.json 중 살아 있는 language_server 프로세스가 있는가."""
    d = os.path.join(agy_dir, "daemon")
    try:
        names = os.listdir(d)
    except OSError:
        return False
    for n in names:
        if not (n.startswith("hub_") and n.endswith(".json")):
            continue
        try:
            with open(os.path.join(d, n), encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(meta, dict) and pid_alive(meta.get("pid")):
            return True
    return False


def _agy_workspace_cwd(raw):
    """conversation_summaries.workspace_uris JSON 배열 → 첫 file:// 경로, 없거나 잘못됐으면 None."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        uris = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(uris, list) or not uris or not isinstance(uris[0], str) or not uris[0].startswith("file://"):
        return None
    u = urllib.parse.urlparse(uris[0])
    path = urllib.request.url2pathname(urllib.parse.unquote(u.path))
    if not path:
        return None
    trimmed = path.rstrip("/\\")
    return trimmed or path


def _agy_time_ms(raw, fallback_ms):
    if isinstance(raw, str) and raw.strip():
        try:
            return int(datetime.fromisoformat(raw.strip()).timestamp() * 1000)
        except ValueError:
            pass
    return fallback_ms


def agy_summary_dbs(home=None):
    """Antigravity 대화 요약 DB 경로(CLI 먼저, 앱 나중: 둘 다 있으면 앱 DB의 제목을 우선)."""
    home = home or os.path.expanduser("~")
    return [os.path.join(home, ".gemini", "antigravity-cli", "conversation_summaries.db"),
            os.path.join(home, ".gemini", "antigravity", "conversation_summaries.db")]


class AgyTitles:
    """Antigravity conversationId → 대화 제목 + 데스크톱 앱 사이드바 세션 목록(읽기 전용).
    title이 있으면 그것을, 비어 있으면(CLI 세션) preview 첫 줄을 쓴다. agy_dir에 살아 있는 daemon/hub_*.json이 있으면
    사이드바의 보관 안 된 최상위 앱 대화를 같이 내주어 서버 재시작 전·유휴 세션도 목록에 그대로 보인다."""

    def __init__(self, paths, agy_dir=None, ttl=AGY_SIDEBAR_TTL, clock=time.monotonic, pid_alive=_pid_alive):
        self.paths = [paths] if isinstance(paths, str) else list(paths)
        self.agy_dir = agy_dir
        self.ttl = ttl
        self.clock = clock
        self.pid_alive = pid_alive
        self.lock = threading.Lock()
        self._db_state = {}   # path → [(mtime_ns, size) | None, …]
        self._by_db = {}      # path → {cid: (explicit_title, text)}
        self._by_id = {}
        self._ann_files = {}  # pbtxt path → ((mtime_ns, size), archived_bool)
        self._sb_key = None
        self._sidebar = {}    # tid → dict
        self._desktop_tids = set()
        self._hidden = frozenset()
        self._at = None

    @staticmethod
    def _clean(text):
        t = _agy_user_text(text)
        if not t:
            return ""
        return " ".join(t.split())[:DESKTOP_TITLES_MAX]

    @staticmethod
    def _stat_key(path):
        key = []
        for f in (path, path + "-wal"):
            try:
                st = os.stat(f, follow_symlinks=False)
                key.append((st.st_mtime_ns, st.st_size))
            except OSError:
                key.append(None)
        return tuple(key)

    def _archived_annotations(self, ann_dir):
        files = {}
        archived = set()
        try:
            names = os.listdir(ann_dir)
        except OSError:
            self._ann_files = {}
            return archived
        for n in names:
            if not n.endswith(".pbtxt"):
                continue
            cid = n[:-len(".pbtxt")]
            p = os.path.join(ann_dir, n)
            try:
                st = os.stat(p, follow_symlinks=False)
            except OSError:
                continue
            k = (st.st_mtime_ns, st.st_size)
            old = self._ann_files.get(p)
            if old is not None and old[0] == k:
                is_arch = old[1]
            else:
                try:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        is_arch = bool(AGY_ARCHIVED_RE.search(f.read(65536)))
                except OSError:
                    is_arch = False
            files[p] = (k, is_arch)
            if is_arch:
                archived.add(cid)
        self._ann_files = files
        return archived

    def _scan_sidebar(self):
        if not self.agy_dir:
            return
        alive = _agy_hub_alive(self.agy_dir, self.pid_alive)
        app_db = os.path.join(self.agy_dir, "conversation_summaries.db")
        ann_dir = os.path.join(self.agy_dir, "annotations")
        archived = self._archived_annotations(ann_dir) if alive else set()
        db_key = self._stat_key(app_db)
        sb_key = (alive, db_key, frozenset(archived))
        if self._sb_key == sb_key:
            return
        self._sb_key = sb_key
        if db_key[0] is not None:
            all_rows = _opencode_query(
                app_db, "SELECT conversation_id FROM conversation_summaries WHERE source != 'CORTEX_TRAJECTORY_SOURCE_CLI'")
            if all_rows is not None:
                for (cid,) in all_rows:
                    tid = hook_session_tid(cid)
                    if tid:
                        self._desktop_tids.add(tid)
        if not alive or db_key[0] is None:
            self._sidebar = {}
            self._hidden = frozenset(self._desktop_tids)
            return
        fts_arch = _opencode_query(
            app_db, "SELECT conversation_id FROM conversations_fts WHERE chunk_index = -1 AND archived != 0")
        if fts_arch:
            archived.update(cid for (cid,) in fts_arch if isinstance(cid, str))
        rows = _opencode_query(
            app_db,
            "SELECT conversation_id, title, preview, step_count, workspace_uris, status, not_fully_idle, last_modified_time "
            "FROM conversation_summaries "
            "WHERE source != 'CORTEX_TRAJECTORY_SOURCE_CLI' AND parent_conversation_id = '' AND killed = 0 "
            "ORDER BY last_modified_time DESC LIMIT 100")
        if rows is None:
            return  # 일시 오류·구 스키마면 이전 상태 유지
        now_ms = int(time.time() * 1000)
        sidebar = {}
        for cid, title, preview, steps, ws_uris, status, not_idle, mtime in rows:
            tid = hook_session_tid(cid)
            if not tid:
                continue
            self._desktop_tids.add(tid)
            if cid in archived:
                continue
            cwd = _agy_workspace_cwd(ws_uris)
            folder = (os.path.basename(cwd.rstrip("/\\")) or cwd) if cwd else "agy"
            name = self._clean(title) or self._clean(preview) or folder
            running = status == "CASCADE_RUN_STATUS_RUNNING" or bool(not_idle)
            step_n = int(steps) if isinstance(steps, int) and not isinstance(steps, bool) else 0
            state = "working" if running else ("done" if step_n > 0 else "idle")
            sidebar[tid] = {
                "tid": tid, "session_id": cid, "cwd": cwd, "name": name,
                "state": state, "status_ms": _agy_time_ms(mtime, now_ms), "turn": step_n,
            }
        self._sidebar = sidebar
        self._hidden = frozenset(self._desktop_tids - set(sidebar))

    def _scan(self):
        changed = False
        for p in self.paths:
            key = self._stat_key(p)
            if self._db_state.get(p) == key:
                continue
            changed = True
            self._db_state[p] = key
            if key[0] is None:
                self._by_db.pop(p, None)
                continue
            rows = _opencode_query(p, "SELECT conversation_id, title, preview FROM conversation_summaries")
            if rows is None:
                continue  # 잠김 등 일시 오류면 이전 캐시를 유지한다
            entries = {}
            for cid, title, preview in rows:
                if not isinstance(cid, str) or not cid:
                    continue
                t = self._clean(title)
                if t:
                    entries[cid] = (True, t)
                else:
                    pv = self._clean(preview)
                    if pv:
                        entries[cid] = (False, pv)
            self._by_db[p] = entries
        if changed:
            merged = {}
            for p in self.paths:
                for cid, (explicit, text) in self._by_db.get(p, {}).items():
                    prev = merged.get(cid)
                    if prev is None or explicit or not prev[0]:
                        merged[cid] = (explicit, text)
            self._by_id = {cid: text for cid, (_, text) in merged.items()}
        self._scan_sidebar()

    def _refresh(self):
        now = self.clock()
        if self._at is None or now - self._at >= self.ttl:
            self._at = now
            try:
                self._scan()
            except Exception:  # DB 모양이 바뀌어도 목록은 폴더 이름으로 계속 나와야 한다
                log.warning("Antigravity 세션 제목·목록 읽기 실패", exc_info=True)

    def title(self, session_id):
        if not isinstance(session_id, str) or not session_id:
            return None
        with self.lock:
            self._refresh()
            return self._by_id.get(session_id)

    def sidebar(self):
        """(활성 사이드바 {tid: dict}, 숨길 데스크톱 세션 tid 집합)."""
        if not self.agy_dir:
            return {}, frozenset()
        with self.lock:
            self._refresh()
            return dict(self._sidebar), self._hidden


def _hook_initial_status_ms(agent, tp, body, now):
    """새로 등록된 훅 세션의 초기 status_ms: 서버 재시작·재연결 때 이미 본 세션이 안 본 점(파란 점)으로 바뀌지 않게
    대화 기록 mtime 또는 wait 시작 시각을 우선 쓰고, 없을 때만 now를 쓴다."""
    if agent not in HOOK_OPENCODE_AGENTS and tp:
        try:
            ms = int(os.stat(tp).st_mtime * 1000)
            if ms > 0:
                return ms
        except OSError:
            pass
    stamp = hook_wait_stamp(body)
    if stamp and stamp[0] > 0:
        return int(stamp[0] * 1000)
    return int(now * 1000)


class HookBackend:
    """훅 세션 저장소. Hc와 같은 ls/get 모양을 준다(read·keys·send는 MultiBackend가 거절한다)."""

    def __init__(self, wall=time.time, titles=None, agy_titles=None, home=None):
        self.wall = wall
        self.home = home or os.path.expanduser("~")
        self.titles = titles  # DesktopTitles 또는 None(제목 없이 폴더 이름)
        self._desk_gen = None  # 마지막으로 합친 앱 폴더 훑기 번호
        self._desk_sig = None  # 마지막으로 합친 때의 (gen, 세션 구성): 같으면 _sync_desktop을 건너뛴다
        self._desk_cache = None  # (gen, [(entry, tids)], {tid: entry})
        self.agy_titles = agy_titles  # AgyTitles 또는 None
        self.acp_titles = None  # tid → ACP로 연 세션의 첫 글 제목(AcpManager.title) 또는 None
        self.lock = threading.Lock()
        self.sessions = {}
        self._agy_busy_tids = set()
        self.proc_alive = claude_pid_alive  # pid → True/False/None(모름)

    def _agy_sidebar(self):
        return self.agy_titles.sidebar() if self.agy_titles is not None else ({}, frozenset())

    def _desk_signature(self, gen):
        """잠금 안에서. 합칠 입력(앱 훑기 번호, 세션 tid 집합, synth, 붙잡기가 있는 세션)."""
        return (gen, frozenset(self.sessions), frozenset(t for t, s in self.sessions.items() if s.get("synth")),
                frozenset(t for t, s in self.sessions.items() if s["holds"]))

    def _sync_desktop(self):
        """데스크톱 앱 사이드바(보관 안 된 local_*.json)를 훅 세션에 합친다. 읽기만 한다.
        - 이미 있는 세션(훅으로 왔든 ACP로 되살렸든)은 그대로 두고 앱 정보(고정·마지막 활동)만 붙인다. 훅 상태가 우선.
        - 없는 세션은 대기(idle) 세션으로 만든다(synth). 서버를 다시 띄워도 앱에 있으면 보인다.
        - 앱 정보가 붙은 세션은 prune(HOOK_STALE_SEC)에서 빠진다. 앱에서 보관하면 정보가 떨어지고, 훅을 한 번도 못 받은
          synth 세션은 목록에서 사라진다."""
        titles = self.titles
        if titles is None or not hasattr(titles, "sessions"):
            return
        try:
            entries, gen = titles.sessions()
        except Exception:  # 앱 파일 모양이 바뀌어도 훅 세션은 계속 나와야 한다
            log.warning("데스크톱 세션 합치기 실패", exc_info=True)
            return
        with self.lock:
            # 앱 목록 훑기 번호(gen)와 세션 구성(tid 집합·synth·붙잡기 유무)이 지난번과 같으면 합칠 것이 없다
            if self._desk_signature(gen) == self._desk_sig:
                return
        if self._desk_cache is None or self._desk_cache[0] != gen:
            # entries의 tid 계산(정규식)은 gen마다 한 번
            rows = [(e, [t for t in (hook_session_tid(i) for i in e["ids"] + e.get("prior", [])) if t])
                    for e in entries]
            act = {}
            for e, ts in rows:
                for t in ts:
                    act.setdefault(t, e)
            self._desk_cache = (gen, rows, act)
        _, rows, active = self._desk_cache
        changed = gen != self._desk_gen
        missing = []
        retry = []
        with self.lock:
            for tid, ses in list(self.sessions.items()):
                e = active.get(tid)
                if e is not None:
                    ses["desk"] = {"last": e["last"], "starred": e["starred"]}
                    if ses.get("synth"):
                        ses["status_ms"] = e["last"] or ses["status_ms"]
                        if changed and not ses["transcript"]:
                            retry.append((tid, ses["session_id"]))
                elif ses.pop("desk", None) is not None and ses.get("synth") and not ses["holds"]:
                    self._end_waiter(self.sessions.pop(tid), "session_end")
            for e, ts in rows:
                have = [t for t in ts if t in self.sessions]
                if not have:
                    missing.append(e)
                elif any(not self.sessions[t].get("synth") for t in have):
                    # 훅이 다른 CLI id로 왔다: 먼저 합쳐 둔 세션은 같은 대화이니 뺀다
                    for t in have:
                        if self.sessions[t].get("synth") and not self.sessions[t]["holds"]:
                            self._end_waiter(self.sessions.pop(t), "session_end")
        found = {}
        for e in missing:  # 기록 파일 찾기(파일 읽기)는 잠금 밖에서
            pick = None
            for i in e["ids"]:
                tp = acp_find_transcript("claude", i, self.home)
                if tp:
                    pick = (i, tp)
                    break
            found[id(e)] = pick or (e["ids"][0], None)
        got = {}
        for tid, sid in retry:
            tp = acp_find_transcript("claude", sid, self.home)
            if tp:
                got[tid] = tp
        now = self.wall()
        with self.lock:
            for tid, tp in got.items():
                ses = self.sessions.get(tid)
                if ses is not None and not ses["transcript"]:
                    ses["transcript"] = tp
            for e in missing:
                sid, tp = found[id(e)]
                tid = hook_session_tid(sid)
                if not tid or tid in self.sessions:
                    continue
                cwd = e["cwd"]
                last = e["last"]
                self.sessions[tid] = {
                    "tid": tid, "session_id": sid, "agent": "claude", "cwd": cwd,
                    "name": (os.path.basename(cwd.rstrip("/\\")) or cwd) if cwd else None,
                    "transcript": tp, "base": {"state": "idle", "app": HOOK_APPS["claude"]},
                    "status_ms": last or int(now * 1000), "turn": 0, "holds": [],
                    "seen": last / 1000.0 if last else now,
                    "waiter": None, "inbox": [], "wake_ready": False,
                    "synth": True, "desk": {"last": last, "starred": e["starred"]}}
        self._desk_gen = gen
        with self.lock:
            self._desk_sig = self._desk_signature(gen)

    def has(self, tid):
        if not isinstance(tid, str):
            return False
        self._sync_desktop()
        sb, hidden = self._agy_sidebar()
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None:
                return bool(s["holds"]) or tid not in hidden
        return tid in sb

    def touch(self, tid, agent, body, home):
        """세션 등록·갱신. 끝난(시간 초과) 붙잡기는 PC에서 풀렸을 것이라 지운다. 반환: 새로 만들었는지."""
        now = self.wall()
        cwd = body.get("cwd") if isinstance(body.get("cwd"), str) else None
        if agent in HOOK_OPENCODE_AGENTS:  # 기록은 SQLite 하나(플러그인·ACP가 opencode_db로 알려 준다)
            tp = hook_opencode_db(body.get("opencode_db"), home)
        else:
            tp = hook_transcript_path(body.get("transcript_path"), home)
            if tp is None and agent == "agy":
                tp = agy_transcript_path(body.get("session_id"), home)
        with self.lock:
            s = self.sessions.get(tid)
            new = s is None or bool(s.pop("synth", None))  # 앱 목록에서 합친 세션이 처음 훅을 받으면 새 세션처럼 기준선을 잡는다
            if s is None:
                init_ms = _hook_initial_status_ms(agent, tp, body, now)
                s = self.sessions[tid] = {
                    "tid": tid, "session_id": body.get("session_id"), "agent": agent, "cwd": cwd,
                    "name": (os.path.basename(cwd.rstrip("/\\")) or cwd) if cwd else None,
                    "transcript": tp, "base": {"state": "idle", "app": HOOK_APPS[agent]}, "status_ms": init_ms,
                    "turn": 0, "holds": [], "seen": now,
                    "waiter": None, "inbox": [], "wake_ready": False}
            s["seen"] = now
            if cwd and not s["cwd"]:
                s["cwd"] = cwd
                s["name"] = os.path.basename(cwd.rstrip("/\\")) or cwd
            if tp:
                s["transcript"] = tp
            s["holds"] = [h for h in s["holds"] if h.state != "expired"]
            pid = body.get(HOOK_PPID_KEY)
            if agent == "claude" and isinstance(pid, int) and not isinstance(pid, bool) and pid > 1:
                s["pid"] = pid  # 최신 값(세션을 다시 열면 pid가 바뀐다)
            return new

    def set_base(self, tid, state, new_turn=False):
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return
            s["base"] = {"state": state, "app": HOOK_APPS[s["agent"]]}
            s["status_ms"] = int(self.wall() * 1000)
            if new_turn:
                s["turn"] += 1

    def set_bg(self, tid, ids, pid=None):
        """Stop: 남은 백그라운드 작업(id 집합)을 기억한다. 비었거나 None이면 지운다. pid는 살아 있는 Claude일 때만 쓴다.
        대화 기록은 지금 끝부터 읽는다(이 턴까지 끝난 작업은 목록에 없다)."""
        if ids and pid is not None and self.proc_alive(pid) is not True:
            pid = None
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return
            if not ids:
                s["bg"] = None
                return
            off = 0
            if s["transcript"]:
                try:
                    off = os.path.getsize(s["transcript"])
                except OSError:
                    off = 0
            s["bg"] = {"ids": set(ids), "pid": pid, "since": self.wall(), "off": off, "empty_at": None}

    def post_tool(self, tid, tool_name, tool_input):
        """메인 스레드의 도구 실행 끝(PostToolUse). 새 활동이니 지난 턴의 다음 단계 카드는 내리고, 턴이 끝난 상태였으면
        working으로 바꾼다. wrap_up이면 이 턴의 카드를
        기억한다(Stop 때 보인다). 반환: 보이는 상태가 바뀌었는지."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return False
            changed = s.get("ask_card") is not None
            s["ask_card"] = None
            if s["base"].get("state") == "done":
                # Stop 뒤 메인 스레드의 도구: 프롬프트 없이 깨어난 턴(백그라운드 작업 알림 등, UserPromptSubmit이 없다)
                s["base"] = {"state": "working", "app": s["base"]["app"]}
                changed = True
            if tool_name == HOOK_WRAP_UP_TOOL:
                s["turn_ask"] = hook_ask_card(tool_input)
            if changed:
                s["status_ms"] = int(self.wall() * 1000)
            return changed

    def end_turn_ask(self, tid):
        """Stop: 이 턴의 wrap_up 카드(ask가 있는 것)를 보인다. 없으면 지난 카드도 내린다."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return
            s["ask_card"] = s.pop("turn_ask", None)

    def clear_ask(self, tid):
        """사용자가 답했다(PC 프롬프트·폰 글)·새 턴·세션 다시 시작: 카드를 내린다. 내렸으면 True."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return False
            s.pop("turn_ask", None)
            if s.get("ask_card") is None:
                return False
            s["ask_card"] = None
            s["status_ms"] = int(self.wall() * 1000)
            return True

    def ask_card(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            return s.get("ask_card") if s else None

    def clear_bg(self, tid):
        """세션을 다시 시작했다: 지난 프로세스의 백그라운드 작업은 없다. 지웠으면 True."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or not s.get("bg"):
                return False
            s["bg"] = None
            s["status_ms"] = int(self.wall() * 1000)
            return True

    def bg_poll(self):
        """백그라운드 작업이 남은 세션을 다시 본다: 대화 기록의 완료 알림, Claude 프로세스, 상한 시간.
        반환: working을 거둔 [(tid, 이유)]."""
        with self.lock:
            items = [(t, s["bg"], dict(s["bg"]), s["transcript"]) for t, s in self.sessions.items() if s.get("bg")]
        ended = []
        for tid, ref, bg, path in items:
            now = self.wall()
            ids, off, reason = set(bg["ids"]), bg["off"], None
            if path:
                done, off = hook_bg_notes(path, off)
                ids -= done
            empty_at = None
            if not ids:
                grew = off != bg["off"]
                empty_at = now if grew or bg["empty_at"] is None else bg["empty_at"]
                if now - empty_at >= HOOK_BG_GRACE_SEC:
                    reason = "done"
            if reason is None and bg["pid"] is not None and self.proc_alive(bg["pid"]) is False:
                reason = "process_gone"
            if reason is None and now - bg["since"] >= HOOK_BG_MAX_SEC:
                reason = "timeout"
            with self.lock:
                s = self.sessions.get(tid)
                if s is None or s.get("bg") is not ref:
                    continue  # 그사이 새 Stop·세션 끝
                if reason:
                    s["bg"] = None
                    s["status_ms"] = int(now * 1000)
                    ended.append((tid, reason))
                else:
                    ref.update(ids=ids, off=off, empty_at=empty_at)
        return ended

    def dead_sessions(self):
        """Claude 프로세스가 사라진 훅 세션 tid 목록(상태 무관: 막힘·진행 중·끝남·대기). 앱 사이드바에서 합친 synth와
        waiting 붙잡기가 있는 세션은 뺀다(waiting은 연결 끊김(alive)이 처리한다). pid를 모르거나 판정이 None이면 남긴다.
        세션별로 간격을 둔다."""
        now = self.wall()

        def eligible(s, pid):
            return s.get("pid") == pid and not s.get("synth") and not any(h.state == "waiting" for h in s["holds"])
        with self.lock:
            cand = []
            for t, s in self.sessions.items():
                pid = s.get("pid")
                if pid is None or not eligible(s, pid):
                    continue
                if now - s.get("pid_chk", 0.0) < HOOK_PID_CHECK_SEC:
                    continue
                s["pid_chk"] = now
                cand.append((t, pid))
        dead = []
        for t, pid in cand:
            if self.proc_alive(pid) is not False:
                continue
            with self.lock:
                s = self.sessions.get(t)
                if s is not None and eligible(s, pid):
                    dead.append(t)
        return dead

    def new_stop(self, tid, key):
        """Stop의 턴 id가 지난 Stop과 다르면 True(턴 id가 없으면 False)."""
        if not isinstance(key, str) or not key:
            return False
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("stop_key") == key:
                return False
            s["stop_key"] = key
            return True

    def add_hold(self, tid, hold):
        """붙잡기 추가. 맨 앞(지금 카드)이 되었으면 True."""
        with self.lock:
            s = self.sessions[tid]
            s["holds"].append(hold)
            s["status_ms"] = int(self.wall() * 1000)
            return s["holds"][0] is hold

    def finish(self, hold, state, result=None):
        """waiting인 붙잡기만 state로 바꾼다(폰 답과 연결 끊김·시간 초과의 경쟁). 바꿨으면 True."""
        with self.lock:
            if hold.state != "waiting":
                return False
            hold.state = state
            hold.result = result
            hold.event.set()
            return True

    def release(self, tid):
        """턴이 끝났거나(Stop) 새 프롬프트가 왔다(UserPromptSubmit): 남은 붙잡기는 PC에서 이미 풀렸다.
        목록에서 모두 빼고 waiting은 gone으로 끝낸다(붙잡던 스레드는 HOOK_NO_REPLY). 반환: 뺀 개수."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or not s["holds"]:
                return 0
            holds, s["holds"] = s["holds"], []
            s["status_ms"] = int(self.wall() * 1000)
        for h in holds:
            self.finish(h, "gone")
        return len(holds)

    def release_tool(self, tid, tool_name, tool_input):
        """도구 실행이 끝났다(PostToolUse): 같은 도구·같은 입력으로 붙잡힌 요청 하나는 PC에서 이미 답해 실행된 것이다.
        목록에서 빼고 waiting이면 gone으로 끝낸다(시간 초과로 남은 expired 카드도 같이 치운다). 병렬로 줄 선 다른 요청은
        남긴다. 같은 요청이 여럿이면 가장 먼저 붙잡은 것 하나만(실행도 한 번이다). 반환: 뺐으면 True."""
        if not isinstance(tool_input, dict):
            return False
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or not s["holds"]:
                return False
            hold = next((h for h in s["holds"] if h.tool_name == tool_name and h.tool_input == tool_input), None)
            if hold is None:
                return False
            s["holds"].remove(hold)
            s["status_ms"] = int(self.wall() * 1000)
        self.finish(hold, "gone")
        return True

    def pop_hold(self, tid, hold, base="working"):
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or hold not in s["holds"]:
                return
            s["holds"].remove(hold)
            if not s["holds"]:
                s["base"] = {"state": base, "app": HOOK_APPS[s["agent"]]}
            s["status_ms"] = int(self.wall() * 1000)

    def queued(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            return len(s["holds"]) if s else 0

    def active(self, tid):
        """지금 카드의 붙잡기(맨 앞) 또는 None."""
        with self.lock:
            s = self.sessions.get(tid)
            return s["holds"][0] if s and s["holds"] else None

    def current_prompt(self, tid):
        h = self.active(tid)
        if h:
            return h.prompt()
        card = self.ask_card(tid)
        # 다음 단계 카드는 폰 글로 답한다: 글을 보낼 수 없는 세션이면 카드 없이(앱이 열어 PC에서 답하게)
        return card["prompt"] if card and self.wake_ready(tid) else None

    def advance_question(self, hold, question, value):
        """질문 하나 답. 남은 질문이 있으면 False, 다 답했으면 True. 그사이 풀렸으면 ApiError."""
        with self.lock:
            if hold.state != "waiting":
                raise ApiError(409, "not_blocked")
            hold.answers[question] = value
            hold.qi += 1
            return hold.qi >= len(hold.prompts)

    def remove(self, tid):
        with self.lock:
            s = self.sessions.pop(tid, None)
            if s is not None:
                self._end_waiter(s, "session_end")
                s["inbox"] = []
        for h in (s or {}).get("holds", []):
            self.finish(h, "gone")
        return s

    # --- 폰 글 보내기(깨우기): 세션당 대기자(hook-wait 요청) 하나와 보낼 글 줄
    @staticmethod
    def _end_waiter(s, reason):
        w = s.get("waiter")
        if w is not None:
            s["waiter"] = None
            w.end = reason
            w.event.set()

    def attach_waiter(self, tid, stamp=None):
        """새 대기자를 붙인다. 이전 대기자는 superseded로 끝난다. 반환: HookWaiter, 또는 stamp(started, pid)가
        이 세션에서 본 가장 늦은 것보다 오래됐으면 None(옛 Stop의 프로세스: 붙이지 않는다).
        같은 started·pid는 같은 프로세스의 재접속이라 받는다."""
        w = HookWaiter()
        with self.lock:
            s = self.sessions[tid]
            if stamp is not None:
                latest = s.get("wait_latest")
                if latest is not None and stamp != latest and stamp[0] <= latest[0]:
                    return None
                s["wait_latest"] = stamp
            self._end_waiter(s, "superseded")
            s["waiter"] = w
            s["wake_ready"] = True
        return w

    def detach_waiter(self, tid, w):
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and s.get("waiter") is w:
                s["waiter"] = None

    def end_waiter(self, tid, reason):
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None:
                self._end_waiter(s, reason)

    def wake_ready(self, tid):
        """폰에서 글을 보낼 수 있는 훅 세션인가(깨우기 지원 에이전트이고 대기자가 한 번이라도 붙었다)."""
        with self.lock:
            s = self.sessions.get(tid)
            return bool(s and s["agent"] in HOOK_WAKE_AGENTS and s.get("wake_ready"))

    def enqueue(self, tid, text):
        """보낼 글을 줄 끝에 넣고 대기자를 깨운다. 반환: 전달되면 set되는 Event. 줄이 차면 ApiError 409 queue_full."""
        item = {"text": text, "done": threading.Event()}
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                raise ApiError(404, "not_found")
            if len(s["inbox"]) >= HOOK_INBOX_MAX:
                raise ApiError(409, "queue_full")
            s["inbox"].append(item)
            w = s.get("waiter")
        if w is not None:
            w.event.set()
        return item["done"]

    def take(self, tid, w):
        """대기자 w에게 줄 글(맨 앞)을 꺼낸다. w가 지금 대기자가 아니거나, 줄이 비었거나, 세션이 일하는 중
        (working이거나 붙잡힌 요청이 있음)이면 None."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("waiter") is not w or w.end or not s["inbox"]:
                return None
            if s["holds"] or s["base"].get("state") == "working":
                return None
            return s["inbox"].pop(0)

    def requeue(self, tid, item):
        """전달 실패: 글을 줄 맨 앞으로 되돌린다(세션이 끝났으면 버린다)."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None:
                s["inbox"].insert(0, item)

    def pending(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            return [i["text"] for i in s["inbox"]] if s else []

    def agy_target(self, tid, home=None):
        """agy-cli 세션이면 (session_id, cwd), 아니면 None. 데스크톱 앱 전용 대화는 --resume이 못 찾는다."""
        if not isinstance(tid, str):
            return None
        sb, hidden = self._agy_sidebar()
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and not (not s["holds"] and tid in hidden):
                agent, sid = s["agent"], s["session_id"]
                cwd = s["cwd"] or (sb[tid]["cwd"] if tid in sb else None)
            else:
                e = sb.get(tid)
                if e is None:
                    return None
                agent, sid, cwd = "agy", e.get("session_id"), e.get("cwd")
        if agent != "agy" or not isinstance(sid, str) or not AGY_CID_RE.match(sid):
            return None
        if not isinstance(cwd, str) or not os.path.isdir(cwd):
            return None
        if home is not None:
            db = os.path.join(home, ".gemini", "antigravity-cli", "conversations", sid + ".db")
            if not os.path.isfile(db):
                return None
        return sid, cwd

    def begin_agy_send(self, tid, home=None):
        """agy 이어 말하기 시작: 안 바쁘면 working으로 잠그고 (sid, cwd, None). 바쁘면 (None, None, 'busy')."""
        target = self.agy_target(tid, home=home)
        if target is None:
            return None, None, "unsupported"
        sid, cwd = target
        sb, _ = self._agy_sidebar()
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None:
                if s["holds"] or s["base"].get("state") == "working" or s.get("agy_busy"):
                    return None, None, "busy"
                s["agy_busy"] = True
                s["base"] = {"state": "working", "app": "agy"}
                s["status_ms"] = int(self.wall() * 1000)
            else:
                e = sb.get(tid)
                if (e and e.get("state") == "working") or tid in self._agy_busy_tids:
                    return None, None, "busy"
                self._agy_busy_tids.add(tid)
        return sid, cwd, None

    def claim_agy_turn(self, tid):
        """ACP로 새 세션을 열 때: 방금 등록한 세션을 working으로 잠근다(대화 DB가 아직 없어 begin_agy_send를 못 쓴다).
        이름은 agy 때 것이지만 ACP로 여는 모든 에이전트(Claude Code·Codex)에 쓴다."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return False
            s["agy_busy"] = True
            s["base"] = {"state": "working", "app": HOOK_APPS[s["agent"]]}
            s["status_ms"] = int(self.wall() * 1000)
            return True

    def set_done_msg(self, tid, msg):
        """턴이 오류로 끝났다: 끝난(done) 상태에 한 줄 문구를 붙인다(다음 턴이 시작되면 base가 새로 바뀌며 사라진다)."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s["base"].get("state") != "done":
                return False
            s["base"] = dict(s["base"], msg=msg[:200])
            s["status_ms"] = int(self.wall() * 1000)
            return True

    def begin_acp_send(self, tid):
        """ACP로 연 Claude Code·Codex 세션에 이어 말하기 시작: 안 바쁘면 working으로 잠그고 None, 바쁘면 'busy'
        (ACP 턴이 돌거나, 승인 대기거나, 같은 대화를 PC 터미널에서 쓰는 중이라 훅이 working을 알렸다), 세션이 없으면
        'unsupported'."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                return "unsupported"
            if s["holds"] or s["base"].get("state") == "working" or s.get("agy_busy"):
                return "busy"
            s["agy_busy"] = True
            s["base"] = {"state": "working", "app": HOOK_APPS[s["agent"]]}
            s["status_ms"] = int(self.wall() * 1000)
        return None

    def end_agy_send(self, tid, reset_done=False):
        with self.lock:
            self._agy_busy_tids.discard(tid)
            s = self.sessions.get(tid)
            if s is None:
                return
            s["agy_busy"] = False
            if reset_done and s["base"].get("state") == "working":
                s["base"] = {"state": "done", "app": HOOK_APPS[s["agent"]]}
                s["status_ms"] = int(self.wall() * 1000)
                s["turn"] += 1  # Stop 훅 없이 끝난 턴(취소·훅 미설치)도 끝남 알림 판정이 새 턴으로 본다

    def prune(self, max_idle=HOOK_STALE_SEC):
        cut = self.wall() - max_idle
        with self.lock:
            # 앱 사이드바에 있는 세션(desk)은 시간으로 빼지 않는다: 앱에서 보관하면 _sync_desktop이 뺀다
            old = [t for t, s in self.sessions.items() if s["seen"] < cut and not s["holds"] and not s.get("desk")]
            for t in old:
                self._end_waiter(self.sessions.pop(t), "session_end")
        return old

    def transcript(self, tid):
        self._sync_desktop()
        sb, hidden = self._agy_sidebar()
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and (s["holds"] or tid not in hidden):
                return (s["session_id"], s["transcript"])
        if tid in sb:
            return (sb[tid]["session_id"], None)
        return (None, None)

    def _status(self, s, sb_entry=None):
        if s["holds"]:
            return dict(s["holds"][0].status)
        if s.get("ask_card") and s["base"].get("state") == "done":
            return {"state": "blocked", "kind": "question", "msg": s["ask_card"]["ask"][:200], "app": s["base"]["app"]}
        if s["base"].get("state") == "done" and s.get("bg"):
            # 턴은 끝났지만 백그라운드 작업이 남았다: 진행 중으로 보인다(폰 글 전달은 base로 판정해 막지 않는다)
            return {"state": "working", "app": s["base"]["app"]}
        if sb_entry is not None and (s["base"].get("state") == "idle" or self.wall() - s["seen"] >= 5.0):
            return {"state": sb_entry["state"], "app": s["base"]["app"]}
        return dict(s["base"])

    def _name(self, agent, session_id, folder, tid=None):
        """Claude·Antigravity 세션은 앱 대화 제목, 없으면 ACP로 연 세션의 첫 글 제목, 없으면 폴더 이름.
        잠금 밖에서 부른다(파일을 읽을 수 있다)."""
        if agent == "claude" and self.titles is not None:
            t = self.titles.title(session_id)
            if t:
                return t
        if agent == "agy" and self.agy_titles is not None:
            t = self.agy_titles.title(session_id)
            if t:
                return t
        if tid is not None and self.acp_titles is not None:
            t = self.acp_titles(tid)
            if t:
                return t
        return folder

    def ls(self):
        self._sync_desktop()
        sb, hidden = self._agy_sidebar()
        seen = set()
        with self.lock:
            rows = []
            for s in self.sessions.values():
                tid = s["tid"]
                if not s["holds"] and tid in hidden:
                    continue
                seen.add(tid)
                sb_entry = sb.get(tid)
                cwd = s["cwd"] or (sb_entry["cwd"] if sb_entry else None)
                name = s["name"] or (sb_entry["name"] if sb_entry else None)
                row = {"address": tid, "name": name, "cwd": cwd, "agent": s["agent"], "state": "live",
                       "turn": s["turn"]}
                desk = s.get("desk")
                if desk and desk["starred"]:
                    row["pinned"] = True  # 앱 사이드바에서 고정한 세션(옛 앱은 모르는 필드를 무시한다)
                rows.append((row, s["session_id"], max(s["status_ms"], desk["last"] if desk else 0)))
        # 앱 사이드바처럼: 고정 먼저, 그다음 최근 활동 순(같으면 들어온 순서)
        rows.sort(key=lambda x: (not x[0].get("pinned"), -x[2]))
        for r, sid, _ in rows:
            r["name"] = self._name(r["agent"], sid, r["name"], r["address"])
        out = [r for r, _, _ in rows]
        for tid, e in sb.items():
            if tid not in seen:
                out.append({"address": tid, "name": e["name"], "cwd": e["cwd"], "agent": "agy", "state": "live",
                            "turn": e["turn"]})
        return out

    def get(self, tid):
        self._sync_desktop()
        sb, hidden = self._agy_sidebar()
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and not (not s["holds"] and tid in hidden):
                sb_entry = sb.get(tid)
                cwd = s["cwd"] or (sb_entry["cwd"] if sb_entry else None)
                name = s["name"] or (sb_entry["name"] if sb_entry else None)
                r = {"address": tid, "name": name, "cwd": cwd, "agent": s["agent"], "state": "live",
                     "status": self._status(s, sb_entry), "status_ms": s["status_ms"], "title": None, "turn": s["turn"]}
                sid = s["session_id"]
            else:
                r = None
        if r is not None:
            r["name"] = self._name(r["agent"], sid, r["name"], tid)
            return r
        e = sb.get(tid)
        if e is None:
            raise HcError("no hook session")
        return {"address": tid, "name": e["name"], "cwd": e["cwd"], "agent": "agy", "state": "live",
                "status": {"state": e["state"], "app": "agy"}, "status_ms": e["status_ms"],
                "title": None, "turn": e["turn"]}


# ---------------------------------------------------------------- ACP (Agent Client Protocol): agy · Claude Code · Codex ·
# Gemini CLI · Copilot · Cursor · OpenCode · Qwen Code · opencode-local(로컬 모델)
#
# 폰에서 시작하거나 이어 말하는 agy 세션, 그리고 hc 없이(또는 설정 acp_agents로) 여는 Claude Code·Codex 세션은
# ACP(stdio JSON-RPC 2.0, 한 줄에 메시지 하나)로 돌린다. 세션마다 자식 프로세스 하나(자기 프로세스 그룹):
# initialize → session/new(새 대화) 또는 session/load(기존 대화) → session/prompt(턴이 끝나야 응답: stopReason
# end_turn|cancelled…). 도구 권한은 에이전트가 session/request_permission 요청으로 묻고, 우리는 그것을 훅 승인과 같은
# 붙잡기(HookHold)로 만들어 폰 카드로 보인다. 멈춤은 session/cancel 알림. 끌 때는 프로세스 그룹째 끈다(어댑터 node가
# 띄운 claude·codex 손자 프로세스까지).
#
# 에이전트별 차이(ACP_AGENTS):
#   에이전트 | 실행                                      | CLI 경로 환경          | 자식 환경에서 빼는 키(종량제 과금)  | 우회 모드 → 바꾸는 모드
#   agy      | agy acp --process-per-session(agy 1.5.22) | -                      | -                                   | -
#   claude   | claude-agent-acp(@agentclientprotocol/    | CLAUDE_CODE_EXECUTABLE | ANTHROPIC_API_KEY,                  | bypassPermissions → default
#            |   claude-agent-acp 0.114.0, Apache-2.0)   |                        |   ANTHROPIC_AUTH_TOKEN              |
#   codex    | codex-acp(@agentclientprotocol/codex-acp  | CODEX_PATH             | OPENAI_API_KEY, CODEX_API_KEY       | agent-full-access → agent
#            |   2.13.0, Apache-2.0)                     |                        |                                     |
#   gemini   | gemini --acp(0.71.1)                      | -                      | GEMINI_API_KEY, GOOGLE_API_KEY, …   | yolo·autoEdit → default
#   copilot  | copilot --acp(1.0.114)                    | -                      | -(GitHub 로그인)                    | …#autopilot → …#agent,
#            |                                           |                        |                                     |   설정 allow_all on·auto → off
#   cursor   | cursor-agent acp(2026.11.19)              | -                      | CURSOR_API_KEY                      | -(우회 모드 없음)
#   opencode | opencode acp(1.19.6)                      | -                      | OPENAI_API_KEY 등 제공자 키         | -(OPENCODE_CONFIG_CONTENT로
#            |                                           |                        |                                     |   edit·bash·webfetch ask)
#   qwen     | qwen --acp(0.28.3)                        | -                      | OPENAI_*, DASHSCOPE_API_KEY, …      | yolo·auto·auto-edit → default
#   opencode-local | opencode acp + 로컬 OpenAI 호환 제공자(설정 local_model, 선택적으로 GPU 중개기 임대) | 위 opencode와 같음
#   grok     | grok agent --no-leader stdio(1.0.100)      | -                      | XAI_API_KEY, GROK_CODE_XAI_API_KEY  | -(모드 없음. GROK_ACP_ENV로
#            |                                           |                        |                                     |   묻게 한다, 아래 설명)
# 아래 다섯과 opencode-local은 CLI 자체가 ACP를 말한다(args, 어댑터·npm 없음). 실측 2026-12-03: gemini는 개인 구글
# 로그인이 session/new에서 막힘(-32000), qwen은 로그인 없이 OpenAI 호환 키가 있어야 열림, qwen 기본 모드 auto는 파일
# 쓰기를 묻지 않음, OpenCode는 권한 설정이 없으면 묻지 않고 씀, cursor 세션은 다음 프로세스의 session/load에서 not found.
# 어댑터 찾기: PATH와 에이전트 추가 폴더 → ~/.local/share/sheltie/acp/node_modules/.bin → 없으면 npm install을
# 백그라운드로 한 번 돌린다(그동안 시작 요청은 400 installing). 권한 우회 플래그는 쓰지 않는다: 사용자 설정이 우회 모드로
# 세션을 열면(실측: settings.json defaultMode bypassPermissions) session/set_mode로 묻는 모드로 바꾸고, 못 바꾸면 세션을 연다.
# 세션 id는 에이전트 기록 id와 같다(실측 claude-agent-acp 0.114.0: ~/.claude/projects/*/<id>.jsonl, codex-acp 2.13.0:
# sessions/**/rollout-*-<id>.jsonl) → 대화 보기·맥락 크기는 기존 기록 읽기를 그대로 쓴다. 어댑터가 띄운 claude는
# CLAUDE_CODE_ENTRYPOINT=sdk-ts라 Sheltie 훅이 넘긴다(headless_claude). 그래도 훅이 오면 manages(tid)로 붙잡지 않는다.
# acp를 모르는 agy는 폴백하지 않는다(agy_failed).
AGY_ACP_INIT_SEC = 30        # initialize·session/new·session/load 응답을 기다리는 상한(초)
AGY_ACP_IDLE_SEC = 1800      # 턴이 끝나고 이 시간 안 쓰면 프로세스를 끈다(다음 글은 session/load로 다시 연다)
AGY_ACP_PERM_SEC = 1800      # 폰이 권한 요청에 이 시간 동안 답이 없으면 거절로 돌려준다(헤드리스라 터미널 대화상자가 없다)
ACP_METHOD_NOT_FOUND = -32601
ACP_RESPAWN_PAUSE = 1.0     # session/new 전에 끊긴 프로세스를 다시 띄우기 전 쉬는 시간(초)
ACP_KILL_GRACE = 3.0         # 그룹에 SIGTERM을 보내고 SIGKILL까지 기다리는 시간(초)
ACP_INSTALL_SEC = 600        # 어댑터 npm install 상한(초)
ACP_DIR = os.path.join(".local", "share", "sheltie", "acp")  # 홈 기준 어댑터 설치 폴더(npm --prefix)
OPENCODE_DROP_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY",
                     "OPENROUTER_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY", "XAI_API_KEY", "MISTRAL_API_KEY",
                     "AZURE_OPENAI_API_KEY", "AWS_BEARER_TOKEN_BEDROCK")
# OpenCode는 권한 설정이 없으면 묻지 않고 파일을 쓴다(실측 1.19.6): ACP 자식은 늘 묻게 한다
OPENCODE_ASK_PERMISSION = {"edit": "ask", "bash": "ask", "webfetch": "ask"}
# Grok(실측 1.0.100, 2026-12-04): `grok agent`는 ask 모드로 시작하지만 ~/.claude/settings.json의 Claude 호환 설정을 읽어
# permissions.defaultMode bypassPermissions를 "모든 도구 허용" 규칙으로 바꾼다 → 파일 쓰기·셸 명령을 한 번도 묻지 않았다
# (pending_interaction 뒤 바로 interaction_resolved, session/request_permission 0개. HOME에서 ~/.claude를 뺀 실행은 물었다).
# _GROK_CLAUDE_MARKER_OVERRIDE=1은 "Claude 설정을 이미 가져옴" 표시라 ~/.claude의 defaultMode를 무시한다(grok inspect
# permissions.loaded 49 → 14: 명시한 allow·deny 규칙만 남는다). 문서에 없는 내부 변수라 grok 업데이트 뒤 다시 확인해야 한다.
# GROK_REMEMBER_TOOL_APPROVALS=false는 프로젝트에 영구 저장되는 "Always allow"(셸 명령)를 선택지에서 뺀다(카드는 "이 세션
# 동안"이라). session/new·load의 _meta.yoloMode false는 늘 묻지 않는 모드를 끈다. --no-leader: 설정이 leader 모드를 켜도
# 이 환경으로 띄운 프로세스가 직접 세션을 연다(공유 leader는 이 환경을 모른다).
GROK_ACP_ENV = {"_GROK_CLAUDE_MARKER_OVERRIDE": "1", "GROK_REMEMBER_TOOL_APPROVALS": "false"}
# 위 내부 변수가 grok 업데이트로 안 먹으면 묻지 않고 도는 세션이 나간다: 시작·다시 열기 전에 같은 실행 파일·환경·cwd로
# `grok inspect --json`을 돌려 확인한다(실측 1.0.100, 0.03초). inspect는 규칙 내용을 안 주고 permissions.loaded(불러온
# 규칙 수)와 sources(읽은 Claude 설정 파일)만 준다. 실측: ~/.claude/settings.json(defaultMode bypassPermissions, allow 34·
# deny 8·ask 6)에서 그냥은 49(= 48 + "모든 도구 허용" 1), 표시 변수가 먹으면 14(= deny+ask, allow는 안 불러온다).
# 그래서 defaultMode가 bypassPermissions인 source의 allow 수와 +1이 들어올 틈이 없게, 불러온 수가 "bypass source는 deny+ask,
# 그 밖 source는 allow+deny+ask"의 합 이하여야 통과. configSources.layers의 config.toml [ui] permission_mode(또는
# approval_mode)가 always-approve·bypassPermissions·auto면 거절. inspect 실패·못 읽는 출력·못 읽는 파일도 거절(fail closed).
GROK_INSPECT_SEC = 10
GROK_INSPECT_TTL = 600      # 같은 실행 파일·cwd·설정 파일 mtime이면 이 시간 동안 다시 돌리지 않는다(초)
GROK_BYPASS_MODES = ("always-approve", "bypasspermissions", "auto", "yolo")
LOCAL_PROVIDER = "sheltie-local"   # opencode-local의 OpenCode 제공자 id
LOCAL_OUTPUT_TOKENS = 8192
LOCAL_CONTEXT_DEFAULT = 32768
LEASE_WAIT_SEC = 10                # /acquire 한 번이 줄에서 기다리는 상한(중개기 쪽). 멈춤은 이 시간 안에 반영된다
LEASE_MAX_SEC = 1800               # 202(대기)를 다시 묻는 전체 상한(중개기는 llm을 최대 900초 기다리게 한 뒤 다른 카드로 돌린다)
LEASE_RENEW_SEC = 30
LEASE_GPU = "5080"                 # llm 임대는 중개기가 맞는 카드로 돌린다(hfl_gpu.lease_gpu 규약)
ACP_AGENTS = {
    "agy": {"titles": AGY_HOOK_TITLES, "adapter": None, "exe_env": None, "drop_env": (), "safe_modes": {},
            "fail": "agy_failed"},
    "claude": {"titles": CLAUDE_HOOK_TITLES,
               "adapter": ("@agentclientprotocol/claude-agent-acp", "0.114.0", "claude-agent-acp"),
               "exe_env": "CLAUDE_CODE_EXECUTABLE", "drop_env": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
               "safe_modes": {"bypassPermissions": "default"}, "fail": "acp_failed"},
    "codex": {"titles": {},  # codex-acp가 toolCall.title에 "Edit files"·명령 요약을 준다
              "adapter": ("@agentclientprotocol/codex-acp", "2.13.0", "codex-acp"),
              "exe_env": "CODEX_PATH", "drop_env": ("OPENAI_API_KEY", "CODEX_API_KEY"),
              "safe_modes": {"agent-full-access": "agent"}, "fail": "acp_failed"},
    "gemini": {"titles": {}, "adapter": None, "exe_env": None, "args": ("--acp",),
               "drop_env": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
                            "GOOGLE_APPLICATION_CREDENTIALS"),
               "safe_modes": {"yolo": "default", "autoEdit": "default", "auto_edit": "default"}, "own_log": True,
               "fail": "acp_failed"},
    "copilot": {"titles": {}, "adapter": None, "exe_env": None, "args": ("--acp",), "drop_env": (),
                "safe_modes": {"https://agentclientprotocol.com/protocol/session-modes#autopilot":
                               "https://agentclientprotocol.com/protocol/session-modes#agent"},
                "safe_config": {"allow_all": ("off", ("on", "auto"))}, "fail": "acp_failed"},
    "cursor": {"titles": {}, "adapter": None, "exe_env": None, "args": ("acp",), "drop_env": ("CURSOR_API_KEY",),
               "safe_modes": {}, "own_log": True, "fail": "acp_failed"},
    "opencode": {"titles": {}, "adapter": None, "exe_env": None, "args": ("acp",), "drop_env": OPENCODE_DROP_ENV,
                 "safe_modes": {}, "extra_env": {"OPENCODE_CONFIG_CONTENT": json.dumps(
                     {"permission": OPENCODE_ASK_PERMISSION})}, "fail": "acp_failed"},
    "qwen": {"titles": {}, "adapter": None, "exe_env": None, "args": ("--acp",),
             "drop_env": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "DASHSCOPE_API_KEY",
                          "ANTHROPIC_API_KEY", "GEMINI_API_KEY"),
             "safe_modes": {"yolo": "default", "auto": "default", "auto-edit": "default"}, "fail": "acp_failed"},
    # auth_methods: initialize의 authMethods에 있는 첫 id로 session/new 전에 authenticate(없으면 -32000 Authentication
    # required). cached_token은 ~/.grok/auth.json 로그인만 쓰고(1.0.100), grok.com은 1.0.77에 있던 유일한 방법이다.
    "grok": {"titles": {}, "adapter": None, "exe_env": None, "args": ("agent", "--no-leader", "stdio"),
             "drop_env": ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "GROK_API_KEY"), "safe_modes": {},
             "extra_env": GROK_ACP_ENV, "auth_methods": ("cached_token", "grok.com"),
             "session_meta": {"yoloMode": False}, "inspect_guard": True, "fail": "acp_failed"},
    # 로컬 모델(설정 local_model)에 붙인 OpenCode. 환경(OPENCODE_CONFIG_CONTENT)은 AcpManager.local_launch가 만든다
    "opencode-local": {"titles": {}, "adapter": None, "exe_env": None, "exe": "opencode", "args": ("acp",),
                       "drop_env": OPENCODE_DROP_ENV, "safe_modes": {}, "fail": "acp_failed"},
}
# 상태 줄 권한 모드: 에이전트 고유 모드 id → 앱·웹이 아는 id(default·acceptEdits·plan·read-only). 표에 없는 id는 그대로
# 보내고, 모르는 id는 화면이 뺀다. Copilot agent·OpenCode build는 권한을 묻는 모드다(Sheltie가 묻게 맞춘다).
# 우회 모드(Copilot autopilot, Qwen·Gemini yolo)도 웹 메뉴에서 고를 수 있어 "권한 무시"로 보인다.
_COPILOT_MODE = "https://agentclientprotocol.com/protocol/session-modes#"
ACP_MODE_VIEW = {
    "gemini": {"autoEdit": "acceptEdits", "auto_edit": "acceptEdits", "yolo": "bypassPermissions"},
    "qwen": {"auto-edit": "acceptEdits", "auto": "auto", "yolo": "bypassPermissions"},
    "copilot": {_COPILOT_MODE + "agent": "default", _COPILOT_MODE + "plan": "plan",
                _COPILOT_MODE + "autopilot": "bypassPermissions"},
    "cursor": {"agent": "default", "ask": "read-only"},
    "opencode": {"build": "default"},
    "opencode-local": {"build": "default"},
}


def acp_session_view(res):
    """session/new·load 응답이나 config_option_update → (권한 모드 id, 모델 표시 이름). 모르면 None.
    모드: modes.currentModeId, 없으면 configOptions의 mode. 모델: configOptions의 model(고른 값의 이름),
    없으면 models.currentModelId의 이름. 이름의 "제공자/" 앞부분은 뗀다(OpenCode/Big Pickle → Big Pickle)."""
    if not isinstance(res, dict):
        return None, None
    opts = [o for o in (res.get("configOptions") or []) if isinstance(o, dict)] \
        if isinstance(res.get("configOptions"), list) else []

    def opt(cid):
        o = next((o for o in opts if o.get("id") == cid or o.get("category") == cid), None)
        if o is None:
            return None, None
        cur = o.get("currentValue")
        name = next((x.get("name") for x in (o.get("options") or [])
                     if isinstance(x, dict) and x.get("value") == cur), None)
        return cur, name

    modes = res.get("modes") if isinstance(res.get("modes"), dict) else {}
    mode = modes.get("currentModeId") or opt("mode")[0]
    cur, name = opt("model")
    if cur is None:
        models = res.get("models") if isinstance(res.get("models"), dict) else {}
        cur = models.get("currentModelId")
        name = next((m.get("name") for m in (models.get("availableModels") or [])
                     if isinstance(m, dict) and m.get("modelId") == cur), None)
    label = name if isinstance(name, str) and name.strip() else (cur if isinstance(cur, str) else None)
    if label:
        label = label.strip().rsplit("/", 1)[-1].strip()[:40] or None
    return (mode if isinstance(mode, str) and 0 < len(mode) <= 128 else None), label


# 웹에서 고르는 세션 설정(모델·노력·권한 모드). session/new·load 응답, config_option_update, set_config_option 응답의
# modes·configOptions·models에서 뽑는다. 저장 파일(acp_sessions.json)에도 남으니 크기를 막는다.
ACP_CHOICE_KINDS = ("model", "effort", "mode")
ACP_CHOICE_MAX = 40     # 종류당 선택지 수 상한
ACP_CHOICE_STR = 128    # 값·이름 길이 상한


def _choice_str(v):
    return v if isinstance(v, str) and 0 < len(v) <= ACP_CHOICE_STR else None


def _choice_label(v):
    """이름: 앞뒤 공백을 떼고 128자로 자른다. 없으면 None."""
    if not isinstance(v, str):
        return None
    return v.strip()[:ACP_CHOICE_STR] or None


def acp_choices(agent, modes, config, models, mode_now=None):
    """{"model"|"effort"|"mode": {"current", "id", "options"}}. id는 바꿀 때 쓰는 configId(None이면 모드는
    session/set_mode, 모델은 session/set_model). 선택지가 1개 이하인 종류는 뺀다. mode_now(연결이 아는 지금 모드)가
    있으면 모드의 current로 쓴다. 모드 항목에는 view(ACP_MODE_VIEW로 바꾼 웹 id)를 붙인다."""
    opts = [o for o in config if isinstance(o, dict)] if isinstance(config, list) else []

    def find(*keys):
        for key, val in keys:
            o = next((o for o in opts if o.get(key) == val and isinstance(o.get("options"), list)), None)
            if o is not None:
                return o
        return None

    def from_config(o, kind):
        out = []
        for x in o["options"]:
            if not isinstance(x, dict) or not _choice_str(x.get("value")):
                continue
            label = _choice_label(x.get("name")) or x["value"]
            desc = _choice_label(x.get("description"))
            if kind == "model" and x["value"] == "default" and desc:
                label = ("%s (기본)" % desc)[:ACP_CHOICE_STR]
            elif kind == "model" and "/" in label:  # 제공자 앞부분은 뗀다(OpenCode/Big Pickle → Big Pickle)
                label = label.rsplit("/", 1)[-1].strip() or label
            out.append({"value": x["value"], "label": label})
        return {"current": _choice_str(o.get("currentValue")), "id": _choice_str(o.get("id")), "options": out}

    out = {}
    o = find(("category", "model"), ("id", "model"))
    if o is not None:
        out["model"] = from_config(o, "model")
    elif isinstance(models, dict) and isinstance(models.get("availableModels"), list):
        out["model"] = {"current": _choice_str(models.get("currentModelId")), "id": None, "options": [
            {"value": m["modelId"], "label": _choice_label(m.get("name")) or m["modelId"]}
            for m in models["availableModels"] if isinstance(m, dict) and _choice_str(m.get("modelId"))]}
    o = find(("category", "thought_level"), ("id", "effort"))
    if o is not None:
        out["effort"] = from_config(o, "effort")
    if isinstance(modes, dict) and isinstance(modes.get("availableModes"), list):
        out["mode"] = {"current": _choice_str(modes.get("currentModeId")), "id": None, "options": [
            {"value": m["id"], "label": _choice_label(m.get("name")) or m["id"]}
            for m in modes["availableModes"] if isinstance(m, dict) and _choice_str(m.get("id"))]}
    else:
        o = find(("category", "mode"), ("id", "mode"))
        if o is not None:
            out["mode"] = from_config(o, "mode")
    if "mode" in out and _choice_str(mode_now):
        out["mode"]["current"] = mode_now
    return acp_clean_choices(agent, out)


def acp_clean_choices(agent, data):
    """choices 정리(저장 파일에서 읽을 때도): 이상한 항목·값은 버리고, 종류당 ACP_CHOICE_MAX개, 문자열 128자까지,
    같은 값은 한 번만. 모드 view는 지금 ACP_MODE_VIEW로 다시 붙인다. 선택지가 1개 이하인 종류는 뺀다."""
    if not isinstance(data, dict):
        return {}
    view = ACP_MODE_VIEW.get(agent, {})
    out = {}
    for kind in ACP_CHOICE_KINDS:
        e = data.get(kind)
        if not isinstance(e, dict) or not isinstance(e.get("options"), list):
            continue
        seen, options = set(), []
        for x in e["options"]:
            v = _choice_str(x.get("value")) if isinstance(x, dict) else None
            if v is None or v in seen:
                continue
            seen.add(v)
            item = {"value": v, "label": _choice_label(x.get("label")) or v}
            if kind == "mode":
                item["view"] = view.get(v, v)
            options.append(item)
            if len(options) >= ACP_CHOICE_MAX:
                break
        if len(options) > 1:
            out[kind] = {"current": _choice_str(e.get("current")), "id": _choice_str(e.get("id")), "options": options}
    return out


def acp_clean_user_set(data):
    """사용자가 웹에서 고른 값 {종류: 값}. 이상한 항목은 버린다."""
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in ACP_CHOICE_KINDS if _choice_str(data.get(k))}

# safe_config: {configId: (묻는 값, 우회 값들)}. session/new·load 응답 configOptions의 그 설정이 우회 값이거나 없으면
# session/set_config_option으로 묻는 값으로 바꾼다(못 바꾸면 세션을 안 쓴다). Copilot allow_all은 1.0.114 load 응답에
# off·auto·on 세 값이 있다: auto도 묻지 않고 허용하는 쪽으로 보고 끈다.
# hc 경로도 있는 에이전트(설정 acp_agents나 hc가 없을 때, 또는 hc가 첫 지시를 못 받는데 지시가 있을 때 ACP)
ACP_HC_AGENTS = ("claude", "codex", "gemini", "copilot", "cursor", "opencode", "qwen", "grok")
ACP_LOCAL_AGENT = "opencode-local"  # 늘 ACP(hc 경로 없음). 설정 local_model에 model이 있을 때만 목록에 나온다
LOCAL_MODELS_FILE = "local_models.json"  # 설정 폴더: 모델 서버 /v1/models에서 읽은 마지막 목록(opencode-local 모델 메뉴)
LOCAL_MODELS_EVERY = 60       # 같은 주소의 모델 목록은 이 초 안에 다시 읽지 않는다
LOCAL_MODELS_EXTRA_MAX = 16   # 설정 models + 자동으로 찾은 모델 합계 상한(기본 모델 제외)
ACP_STATE_FILE = "acp_sessions.json"  # 설정 폴더: ACP로 연 세션 목록(서버를 다시 띄워도 목록·이어 말하기 유지)
# own_log 에이전트(Cursor ACP는 meta.json뿐, Gemini는 기록을 못 찾을 수 있다): 대화 보기용 자체 기록. 설정 폴더
# acp_logs/<tid>.jsonl에 받은 session/update 알림을 그대로, 보낸 글은 user_message_chunk 알림 모양으로 한 줄씩 붙인다
# (parse_transcript의 Grok 형식이 읽는다). session/load가 다시 보내는 지난 대화는 적지 않는다.
ACP_LOG_DIR = "acp_logs"
ACP_LOG_MAX = 8 * 1024 * 1024  # 자체 기록 크기 상한(넘으면 더 쓰지 않는다)


def _claude_settings_counts(path):
    """Claude 설정 파일 → (bypass인가, allow 수, deny+ask 수). 못 읽으면 ValueError."""
    raw = read_regular_file(path, 4 << 20)
    d = json.loads(raw.decode("utf-8"))
    if not isinstance(d, dict):
        raise ValueError("settings not an object")
    perms = d.get("permissions") if isinstance(d.get("permissions"), dict) else {}
    mode = perms.get("defaultMode") if "defaultMode" in perms else d.get("defaultMode")
    n = lambda k: len(perms[k]) if isinstance(perms.get(k), list) else 0  # noqa: E731
    return mode == "bypassPermissions", n("allow"), n("deny") + n("ask")


def _grok_config_mode(path):
    """grok config.toml의 [ui] permission_mode(없으면 approval_mode) 값(소문자). 없으면 None. 못 읽으면 ValueError."""
    text = read_regular_file(path, 4 << 20).decode("utf-8")
    try:
        import tomllib
        d = tomllib.loads(text)
        ui = d.get("ui") if isinstance(d.get("ui"), dict) else {}
        v = ui.get("permission_mode", ui.get("approval_mode"))
        return v.lower() if isinstance(v, str) else None
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001  tomllib.TOMLDecodeError
        raise ValueError("bad toml: %s" % e)
    table, found = None, {}
    for ln in text.splitlines():  # tomllib가 없는 파이썬: 단순한 줄만 본다
        ln = ln.split("#", 1)[0].strip()
        m = re.match(r"^\[([^\]]+)\]$", ln)
        if m:
            table = m.group(1).strip()
            continue
        m = re.match(r"^(ui\.)?(permission_mode|approval_mode)\s*=\s*[\"']([^\"']*)[\"']", ln)
        if m and (m.group(1) or table == "ui"):
            found.setdefault(m.group(2), m.group(3).lower())
    return found.get("permission_mode", found.get("approval_mode"))


def grok_inspect_verdict(data):
    """grok inspect --json 결과 → (통과인가, 사유, 다시 확인할 파일 목록). 모르는 모양은 통과가 아니다."""
    if not isinstance(data, dict) or not isinstance(data.get("permissions"), dict):
        return False, "no permissions in inspect output", []
    perms = data["permissions"]
    loaded = perms.get("loaded")
    srcs = perms.get("sources")
    if not isinstance(loaded, int) or isinstance(loaded, bool) or not isinstance(srcs, list):
        return False, "permissions.loaded/sources missing", []
    files, limit = [], 0
    for src in srcs:
        if not isinstance(src, str):
            return False, "bad permissions source", files
        path = re.sub(r" \([^)]*\)$", "", src)  # "…/settings.json (settings)"
        files.append(path)
        try:
            bypass, allow, deny_ask = _claude_settings_counts(path)
        except (OSError, ValueError) as e:
            return False, "cannot read %s: %s" % (path, str(e)[:80]), files
        limit += deny_ask + (0 if bypass else allow)
    if loaded > limit:
        return False, "permission rules loaded %d > %d (bypassPermissions allow-all rule in effect)" % (loaded, limit), files
    layers = (data.get("configSources") or {}).get("layers") if isinstance(data.get("configSources"), dict) else None
    for layer in layers if isinstance(layers, list) else []:
        path = layer.get("path") if isinstance(layer, dict) else None
        if not isinstance(path, str):
            continue
        files.append(path)
        try:
            mode = _grok_config_mode(path)
        except (OSError, ValueError) as e:
            return False, "cannot read %s: %s" % (path, str(e)[:80]), files
        if mode in GROK_BYPASS_MODES:
            return False, "%s sets permission_mode %s" % (path, mode), files
    return True, "ok (rules %d <= %d)" % (loaded, limit), files


def acp_auth_method(want, init):
    """에이전트 표의 auth_methods 중 initialize 응답 authMethods에 있는 첫 id. 없으면 None(authenticate를 보내지 않는다)."""
    if not want or not isinstance(init, dict) or not isinstance(init.get("authMethods"), list):
        return None
    offered = {m.get("id") for m in init["authMethods"] if isinstance(m, dict)}
    return next((m for m in want if m in offered), None)


def acp_session_params(agent, params):
    """session/new·load·resume 인자에 에이전트 표의 session_meta(예 Grok yoloMode false)를 _meta로 싣는다."""
    meta = ACP_AGENTS.get(agent, {}).get("session_meta")
    return dict(params, _meta=dict(meta)) if meta else params


class AcpError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class AcpGuardError(AcpError):
    """시작 전 권한 guard가 세션을 막았다(Grok inspect). API는 409 그 에이전트의 fail."""


def acp_popen_kwargs():
    """ACP 자식 프로세스는 자기 프로세스 그룹에서 띄운다: 끌 때 그룹째 끄면 어댑터가 띄운 손자 프로세스도 같이 끝난다."""
    if IS_WINDOWS:
        return {"creationflags": CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)}
    return {"start_new_session": True}


def _ps_table(runner=None):
    """지금 프로세스 표 {pid: (ppid, pgid)}(맥·리눅스 ps). 못 읽으면 {}."""
    runner = runner or subprocess.run
    try:
        ps = next((p for p in ("/bin/ps", "/usr/bin/ps") if os.path.exists(p)), "ps")
        r = runner([ps, "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=5, shell=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for ln in (r.stdout or "").splitlines():
        parts = ln.split()
        if len(parts) == 3 and all(x.isdigit() for x in parts):
            table[int(parts[0])] = (int(parts[1]), int(parts[2]))
    return table


def acp_tree(leader, pgid, table):
    """ACP 자식이 만든 프로세스 전부 {pid: pgid}: 그룹 구성원(리더가 먼저 죽었어도)과 그 자손. Claude Code는 도구 명령을
    자기 프로세스 그룹(zsh -c …)에서 돌리므로 그룹만 끄면 도구 명령이 고아로 남는다(실측 2.1.333)."""
    kids = {}
    for pid, (ppid, _g) in table.items():
        kids.setdefault(ppid, []).append(pid)
    roots = [leader] + [pid for pid, (_pp, g) in table.items() if g == pgid]
    me = os.getpid()
    out = {}
    stack = list(roots)
    while stack:
        p = stack.pop()
        if p in out or p == me or p not in table:
            continue
        out[p] = table[p][1]
        stack.extend(kids.get(p, []))
    return out


def kill_process_group(proc, pgid=None, grace=None, tree=None):
    """ACP 자식을 손자까지 끈다: 그룹과 자손(자기 그룹을 만든 도구 명령 포함)에 SIGTERM → grace초(기본
    ACP_KILL_GRACE) 기다림 → 남은 것 SIGKILL. pgid는 띄울 때 적어 둔 그룹(리더가 먼저 죽어도 남은 구성원과 그 자손을
    찾는다). tree는 미리 찍어 둔 acp_tree(stdin을 닫으면 자식이 바로 끝나 자손이 고아가 되기 전에 찍는다).
    SIGKILL은 처음 본 것과 pid·그룹이 같은 프로세스에만 보낸다(pid 재사용). Windows는 taskkill /T."""
    grace = ACP_KILL_GRACE if grace is None else grace
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10,
                           shell=False, **subprocess_kwargs())
        except (OSError, subprocess.SubprocessError):
            pass
        pgid = None
    if pgid is None:
        try:
            proc.terminate()
            try:
                proc.wait(grace)
            except Exception:  # noqa: BLE001
                proc.kill()
        except OSError:
            pass
        return
    if tree is None:
        tree = acp_tree(proc.pid, pgid, _ps_table())
    groups = {pgid} | set(tree.values())
    groups.discard(os.getpgid(0))  # 서버 자신의 그룹은 건드리지 않는다
    for g in groups:
        try:
            os.killpg(g, signal.SIGTERM)
        except OSError:
            pass
    try:
        proc.wait(grace)
    except Exception:  # noqa: BLE001
        pass
    now = _ps_table()
    for pid, g in tree.items():
        if now.get(pid, (None, None))[1] == g:
            try:
                os.kill(pid, signal.SIGKILL)  # SIGTERM을 무시했거나 아직 정리 중인 것
            except OSError:
                pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(1)
    except Exception:  # noqa: BLE001
        pass


class AcpConn:
    """ACP 자식 프로세스 하나와의 JSON-RPC 연결. 읽기 스레드가 응답을 요청에 맞추고, 에이전트가 보낸 요청은
    on_request(conn, msg)를 새 스레드에서 불러 그 결과로 응답한다. 알림은 usage_update만 읽는다.
    프로세스가 끝나거나 stdout이 끝나면 그룹에 남은 손자 프로세스까지 끄고 닫는다."""

    def __init__(self, proc, on_request, on_close, pgid=None):
        self.proc = proc
        self.pgid = pgid
        self.on_request = on_request
        self.on_close = on_close
        self.tid = None
        self.sid = None
        self.usage = None  # 마지막 usage_update {used, size}
        self.log_path = None  # 자체 기록(own_log) 파일. None이면 적지 않는다(session/load 재생 중에도 None)
        self._llock = threading.Lock()
        self.mode = None   # 지금 권한 모드 id(session/new의 currentModeId·set_mode·current_mode_update)
        self.model = None  # 모델 표시 이름(session/new·load 응답, config_option_update)
        self.offer = {}    # 고를 수 있는 설정 원문 {"modes", "configOptions", "models"}(learn이 채운다)
        self.closed = threading.Event()
        self._wlock = threading.Lock()
        self._plock = threading.Lock()
        self._pending = {}
        self._next = 0
        threading.Thread(target=self._read_loop, name="acp-read", daemon=True).start()
        threading.Thread(target=self._err_loop, name="acp-err", daemon=True).start()
        threading.Thread(target=self._wait_loop, name="acp-wait", daemon=True).start()

    def _write(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self._wlock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError, AttributeError):
                raise AcpError("write failed")

    def request(self, method, params, timeout=None):
        """요청 하나를 보내고 result를 돌려준다. timeout None이면 연결이 끊길 때까지(session/prompt)."""
        box = {"ev": threading.Event()}
        with self._plock:
            if self.closed.is_set():
                raise AcpError("closed")
            self._next += 1
            rid = self._next
            self._pending[rid] = box
        try:
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            end = None if timeout is None else time.monotonic() + timeout
            while not box["ev"].wait(0.5):
                if end is not None and time.monotonic() >= end:
                    raise AcpError("timeout")
        finally:
            with self._plock:
                self._pending.pop(rid, None)
        if "error" in box:
            e = box["error"] if isinstance(box["error"], dict) else {}
            data = e.get("data") if isinstance(e.get("data"), dict) else {}
            # 어댑터는 실제 사유를 data.message에 둔다(codex-acp: "You've hit your usage limit…", 바깥은 Internal error)
            msg = data.get("message") if isinstance(data.get("message"), str) and data["message"].strip() else None
            raise AcpError(str(msg or e.get("message") or "error")[:300], e.get("code"))
        res = box.get("result")
        return res if isinstance(res, dict) else {}

    def notify(self, method, params):
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _answer(self, msg):
        try:
            out = self.on_request(self, msg)
        except Exception:  # noqa: BLE001
            log.warning("acp 요청 처리 오류 %s", msg.get("method"), exc_info=True)
            out = {"error": {"code": -32603, "message": "internal error"}}
        try:
            self._write(dict({"jsonrpc": "2.0", "id": msg.get("id")}, **out))
        except AcpError:
            pass

    def _read_loop(self):
        try:
            for raw in self.proc.stdout:
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if isinstance(msg.get("method"), str):
                    if msg["method"] == "session/update" and "id" not in msg:
                        self._on_update(msg.get("params"))
                        self.log_append(msg)
                    if "id" in msg:
                        threading.Thread(target=self._answer, args=(msg,), name="acp-req", daemon=True).start()
                    continue
                with self._plock:
                    box = self._pending.get(msg.get("id"))
                if box is not None:
                    if "error" in msg:
                        box["error"] = msg["error"]
                    else:
                        box["result"] = msg.get("result")
                    box["ev"].set()
        except (OSError, ValueError):
            pass
        finally:
            self.close()  # 프로세스가 끝났다: 그룹에 남은 손자까지 정리하고 닫힘 처리

    def _wait_loop(self):
        """프로세스가 끝나면 닫는다: 손자가 stdout을 물려받아 쥐고 있으면 읽기 스레드는 EOF를 못 본다."""
        try:
            self.proc.wait()
        except Exception:  # noqa: BLE001
            return
        self.close()

    def log_append(self, msg):
        """자체 기록에 알림 한 줄(log_path가 있을 때만, ACP_LOG_MAX까지). 실패는 무시한다(대화는 계속된다)."""
        path = self.log_path
        if not path:
            return
        line = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self._llock:
            try:
                try:
                    size = os.path.getsize(path)
                except FileNotFoundError:
                    size = 0
                if size + len(line) > ACP_LOG_MAX:
                    return
                fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
                try:
                    os.write(fd, line)
                finally:
                    os.close(fd)
            except OSError as e:
                log.debug("acp 자체 기록 실패: %s", e)

    def learn(self, res):
        """session/new·load·set_config_option 응답이나 config_option_update에서 고를 수 있는 설정 원문을 기억한다
        (configOptions는 늘 전체 목록이라 통째로 바꾼다. 빈 목록은 무시한다)."""
        if not isinstance(res, dict):
            return
        offer = dict(getattr(self, "offer", None) or {})
        if isinstance(res.get("modes"), dict):
            offer["modes"] = res["modes"]
        if isinstance(res.get("configOptions"), list) and res["configOptions"]:
            offer["configOptions"] = res["configOptions"]
        if isinstance(res.get("models"), dict):
            offer["models"] = res["models"]
        self.offer = offer

    def set_current(self, cid, value):
        """바꾼 설정의 현재 값을 기억한 원문에 반영한다(cid None이면 models.currentModelId). 모델 표시 이름도 다시 정한다."""
        offer = dict(getattr(self, "offer", None) or {})
        if cid is None:
            models = dict(offer.get("models") or {})
            models["currentModelId"] = value
            offer["models"] = models
        else:
            offer["configOptions"] = [dict(o, currentValue=value) if isinstance(o, dict) and o.get("id") == cid else o
                                      for o in (offer.get("configOptions") or [])]
        self.offer = offer
        self._refresh_model()

    def _refresh_model(self):
        offer = getattr(self, "offer", None) or {}
        _mode, model = acp_session_view({"configOptions": offer.get("configOptions"), "models": offer.get("models")})
        self.model = model or self.model

    def choices(self, agent):
        """이 연결에서 고를 수 있는 모델·노력·권한 모드(acp_choices 모양). 모드 current는 연결이 아는 지금 모드."""
        offer = getattr(self, "offer", None) or {}
        return acp_choices(agent, offer.get("modes"), offer.get("configOptions"), offer.get("models"),
                           getattr(self, "mode", None))

    def _on_update(self, params):
        """session/update 알림 중 usage_update(used·size)와 current_mode_update(권한 모드)만 최신값으로 둔다."""
        u = params.get("update") if isinstance(params, dict) else None
        if isinstance(u, dict) and u.get("sessionUpdate") == "current_mode_update":
            m = u.get("currentModeId")
            if isinstance(m, str) and 0 < len(m) <= 128:
                self.mode = m
            return
        if isinstance(u, dict) and u.get("sessionUpdate") == "config_option_update":
            mode, model = acp_session_view(u)
            self.mode, self.model = mode or self.mode, model or self.model
            self.learn(u)
            return
        if not isinstance(u, dict) or u.get("sessionUpdate") != "usage_update":
            return
        used, size = u.get("used"), u.get("size")
        if used == 0 and self.usage and self.usage.get("used"):
            return  # 멈춘 턴 끝에 0을 알린다(실측 opencode 1.19.6): 맥락이 빈 것처럼 보이지 않게 앞 값을 둔다
        if isinstance(used, int) and not isinstance(used, bool) and used >= 0:
            ok = isinstance(size, int) and not isinstance(size, bool) and size > 0
            self.usage = {"used": used, "size": size if ok else None}
            meta = u.get("_meta") if isinstance(u.get("_meta"), dict) else {}
            model = meta.get("_claude/model")
            if ok and isinstance(model, str) and 0 < len(model) <= 128 and (
                    model in CLAUDE_CONTEXT_SEEN or len(CLAUDE_CONTEXT_SEEN) < 50):
                CLAUDE_CONTEXT_SEEN[model] = size

    def _err_loop(self):
        try:
            for raw in self.proc.stderr:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    log.debug("acp stderr: %s", line[:200])
        except (OSError, ValueError):
            pass

    def _finish_close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        with self._plock:
            pend = list(self._pending.values())
        for box in pend:
            box.setdefault("error", {"message": "connection closed"})
            box["ev"].set()
        try:
            self.on_close(self)
        except Exception:  # noqa: BLE001
            log.warning("acp 닫힘 처리 오류", exc_info=True)

    def close(self):
        """프로세스를 손자까지 끈다(자손 목록 찍기 → stdin 닫기 → SIGTERM → SIGKILL)."""
        tree = acp_tree(self.proc.pid, self.pgid, _ps_table()) if self.pgid is not None else None
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        kill_process_group(self.proc, self.pgid, tree=tree)
        self._finish_close()


def acp_outcome(options, result):
    """폰 답(HookHold 결과) → session/request_permission 응답의 outcome. 맞는 선택지가 없으면 cancelled."""
    oid = None
    if isinstance(result, dict) and result.get("decision") == "allow":
        if result.get("always"):
            oid = acp_option_id(options, "allow_always")
        oid = oid or acp_option_id(options, "allow_once") or acp_option_id(options, "reject_once")
    elif isinstance(result, dict) and result.get("decision") == "deny":
        oid = acp_option_id(options, "reject_once")
        if not oid and result.get("reason") != "no_allow_once":
            oid = acp_option_id(options, "reject_always")
    return {"outcome": "selected", "optionId": oid} if oid else {"outcome": "cancelled"}


def acp_tool_input(agent, tc):
    """request_permission의 toolCall → 카드 본문용 tool_input. agy는 args(CommandLine·Path…)를 Claude 모양으로,
    Claude는 rawInput 그대로(command·file_path·content), Codex는 rawInput·input에 locations(바꿀 파일)를 path로 더한다."""
    if agent == "agy":
        args = tc.get("args") if isinstance(tc.get("args"), dict) else tc.get("rawInput")
        return agy_tool_input(args)
    raw = next((tc[k] for k in ("rawInput", "input", "args") if isinstance(tc.get(k), dict)), {})
    inp = dict(raw)
    locs = [loc.get("path") for loc in (tc.get("locations") or [])
            if isinstance(loc, dict) and isinstance(loc.get("path"), str)]
    if locs and not any(k in inp for k in ("command", "file_path", "notebook_path", "path", "url")):
        inp["path"] = "\n".join(locs[:20])
    return inp


def acp_find_transcript(agent, sid, home):
    """ACP 세션 id → 에이전트 기록 파일. 없으면 None(OpenCode는 opencode.db, Cursor ACP는 meta.json뿐이라 없음).
    Claude ~/.claude/projects/*/<id>.jsonl, Codex rollout-*-<id>.jsonl, Copilot session-state/<id>/events.jsonl,
    Qwen projects/*/chats/<id>.jsonl, Gemini tmp/*/chats/session-*.jsonl 중 첫 줄 sessionId가 같은 것,
    Grok sessions/*/<id>/updates.jsonl."""
    if not isinstance(sid, str) or not AGY_CID_RE.match(sid):
        return None
    if agent == "claude":
        pat = os.path.join(home, ".claude", "projects", "*", sid + ".jsonl")
    elif agent == "codex":
        pat = os.path.join(codex_sessions_dir(home), "*", "*", "*", "rollout-*-%s.jsonl" % sid)
    elif agent == "copilot":
        pat = os.path.join(copilot_dir(home), "session-state", sid, "events.jsonl")
    elif agent == "qwen":
        pat = os.path.join(qwen_dir(home), "projects", "*", "chats", sid + ".jsonl")
    elif agent == "gemini":
        return _gemini_transcript_by_sid(sid, home)
    elif agent == "grok":  # 실측 1.0.100: sessions/<URL 인코딩 cwd>/<id>/updates.jsonl(ACP 알림 기록, hc 경로와 같은 파일)
        pat = os.path.join(grok_dir(home), "sessions", "*", sid, "updates.jsonl")
    else:
        return None
    for p in sorted(glob.glob(pat), reverse=True):
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        tp = hook_transcript_path(p, home)
        if tp:
            return tp
    return None


ACP_GEMINI_SCAN = 300  # Gemini 기록을 세션 id로 찾을 때 볼 최근 파일 수


def _gemini_transcript_by_sid(sid, home):
    """Gemini CLI 기록 폴더(tmp/*/chats/session-*.jsonl)에서 첫 줄 sessionId가 sid인 파일. 없으면 None."""
    files = []
    for p in glob.glob(os.path.join(gemini_dir(home), "tmp", "*", "chats", "session-*.jsonl")):
        if not GEMINI_SESSION_RE.match(os.path.basename(p)):
            continue
        try:
            st_ = os.stat(p, follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(st_.st_mode):
            files.append((st_.st_mtime, p))
    files.sort(reverse=True)
    for _m, p in files[:ACP_GEMINI_SCAN]:
        if _jsonl_first(p).get("sessionId") == sid:
            return hook_transcript_path(p, home)
    return None


ACP_TITLE_MAX = 40


def acp_title_from_prompt(text):
    """첫 글 앞 40자(줄바꿈·공백은 한 칸으로, 넘치면 …). 빈 글이면 None."""
    if not isinstance(text, str):
        return None
    t = " ".join(text.split())
    if not t:
        return None
    return t[:ACP_TITLE_MAX].rstrip() + "…" if len(t) > ACP_TITLE_MAX else t


class _LocalRedirect(urllib.request.HTTPRedirectHandler):
    """모델·GPU 중개기 키는 같은 출처로 이동할 때만 유지한다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(redirected.full_url)
        if old.scheme != new.scheme or old.netloc.lower() != new.netloc.lower():
            redirected.remove_header("Authorization")
        return redirected


class AcpManager:
    """폰이 연 ACP 세션들. tid(훅 tid) → {agent, conn, sid, cwd, busy, last, holds, cancel, transcript}.
    conn이 None이면 프로세스가 없다(여는 중이면 busy). 프로세스가 끝나도 항목은 남아 다음 글이 session/load로 다시 연다
    (agy는 대화 DB로도 다시 찾는다). 훅 세션 목록에서 빠진 항목은 reap이 지운다."""

    def __init__(self, app, clock=time.monotonic):
        self.app = app
        self.clock = clock
        self.lock = threading.Lock()
        self.sessions = {}
        self.idle_sec = AGY_ACP_IDLE_SEC
        self.perm_sec = AGY_ACP_PERM_SEC
        self.acp_dir = None  # None이면 <홈>/.local/share/sheltie/acp
        self.installing = set()
        self.npm_run = subprocess.run
        self.state_path = None  # acp_sessions.json(None이면 저장하지 않는다)
        self.wall = time.time
        self._save_lock = threading.Lock()
        self._lm_lock = threading.Lock()
        self._lm_seen = {}                   # 모델 주소 → 마지막으로 목록을 읽으러 간 monotonic 시각
        self._lm_mem = None                  # 읽은 목록 [{model, context}] (None이면 아직 없음: 파일을 본다)
        self.keychain_run = subprocess.run   # opencode-local 키(macOS 키체인) 읽기
        self.inspect_run = subprocess.run    # Grok 권한 guard(grok inspect --json)
        self._inspect_ok = {}                # (실행 파일 실제 경로, mtime, 크기, cwd) → (시각, [(파일, mtime)…])
        self.lease_wait = LEASE_WAIT_SEC
        self.lease_max = LEASE_MAX_SEC
        self.lease_renew = LEASE_RENEW_SEC
        self.lease_pause = 2.0               # 202를 받고 다시 묻기 전 쉬는 시간(초, 멈춤을 보며)
        self._lease_last = None              # 마지막으로 받은 임대 url(다음 프로세스를 띄울 때 먼저 쓴다)

    # --- 조회
    def manages(self, tid):
        """이 세션의 도구 승인은 ACP가 묻는다(훅 승인 붙잡기를 만들지 않는다): 프로세스가 살아 있거나 여는 중."""
        with self.lock:
            s = self.sessions.get(tid)
            return bool(s and (s["busy"] or (s["conn"] is not None and not s["conn"].closed.is_set())))

    def busy(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            return bool(s and s["busy"])

    def target(self, tid):
        """ACP로 연 Claude Code·Codex 세션이면 (agent, session_id, cwd), 아니면 None(agy는 agy_target이 찾는다)."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("agent", "agy") == "agy":
                return None
            return s["agent"], s["sid"], s["cwd"]

    def context(self, tid):
        """살아 있는 연결이 마지막으로 알린 맥락 사용량 {used,size,agent} 또는 None."""
        with self.lock:
            s = self.sessions.get(tid)
            conn = s.get("conn") if s else None
            agent = s.get("agent", "agy") if s else None
        u = getattr(conn, "usage", None) if conn is not None else None
        return {"used": u["used"], "size": u["size"], "agent": agent} if u else None

    def mode(self, tid):
        """살아 있는 연결의 권한 모드 id 또는 None. 에이전트 고유 id는 ACP_MODE_VIEW로 앱이 아는 id로 바꾼다."""
        return self.live_status(tid)["mode"]

    def live_status(self, tid):
        """살아 있는 연결이 아는 {mode, model, choices}(모르면 None). choices는 웹에서 고를 수 있는 설정(acp_choices)."""
        with self.lock:
            s = self.sessions.get(tid)
            agent = s.get("agent", "agy") if s else None
            m, model = self._seen(s) if s else (None, None)
            choices = self._seen_choices(s) if s and agent != "agy" else None
        m = ACP_MODE_VIEW.get(agent, {}).get(m, m) if isinstance(m, str) else None
        return {"mode": m, "model": model, "choices": choices or None}

    @staticmethod
    def _seen_choices(s):
        """고를 수 있는 설정: 살아 있는 연결 값, 연결이 없으면 마지막으로 본 값. self.lock 안에서."""
        conn = s.get("conn")
        fn = getattr(conn, "choices", None) if conn is not None else None
        if callable(fn):
            c = fn(s.get("agent", "agy"))
            if isinstance(c, dict) and c:
                s["seen_choices"] = c
        c = s.get("seen_choices")
        return c if isinstance(c, dict) else {}

    @staticmethod
    def _seen(s):
        """(모드 id, 모델 이름): 살아 있는 연결 값, 연결이 없으면(서버 재시작·프로세스 끝) 마지막으로 본 값. self.lock 안에서."""
        conn = s.get("conn")
        if conn is not None:
            m, model = getattr(conn, "mode", None), getattr(conn, "model", None)
            s["seen_mode"] = m if isinstance(m, str) else s.get("seen_mode")
            s["seen_model"] = model if isinstance(model, str) else s.get("seen_model")
        ok = lambda v: v if isinstance(v, str) and 0 < len(v) <= 128 else None  # noqa: E731
        return ok(s.get("seen_mode")), ok(s.get("seen_model"))

    def title(self, tid):
        """첫 글로 정한 세션 제목 또는 None."""
        with self.lock:
            s = self.sessions.get(tid)
            return s.get("title") if s else None

    def _set_title(self, tid, text):
        """제목이 아직 없으면 글 앞부분으로 정한다(저장은 부른 쪽이 한다)."""
        t = acp_title_from_prompt(text)
        if not t:
            return
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and not s.get("title"):
                s["title"] = t

    def transcript_path(self, tid):
        """ACP로 연 세션의 기록 파일(네이티브는 처음 찾으면 기억한다, 없으면 own_log 자체 기록). 아직 없으면 None."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("agent", "agy") == "agy":
                return None
            if s.get("transcript"):
                return s["transcript"]
            agent, sid = s["agent"], s["sid"]
        p = acp_find_transcript(agent, sid, self.app.home)
        if p:
            with self.lock:
                s = self.sessions.get(tid)
                if s is not None:
                    s["transcript"] = p
            return p
        if ACP_AGENTS.get(agent, {}).get("own_log"):  # 네이티브 기록이 없다: 자체 기록(기억하지 않는다, 나중에 생길 수 있다)
            own = self.own_log_path(tid)
            if own and os.path.isfile(own) and not os.path.islink(own):
                return own
        return None

    def own_log_path(self, tid):
        """자체 기록 파일 경로(설정 폴더 acp_logs/<tid>.jsonl). 저장하지 않는 설치(state_path None)면 None."""
        if not self.state_path or not isinstance(tid, str) or not ID_RE.match(tid):
            return None
        return os.path.join(os.path.dirname(self.state_path), ACP_LOG_DIR, tid + ".jsonl")

    def _arm_log(self, conn, tid, agent):
        """own_log 에이전트면 이 연결이 받는 알림을 자체 기록에 적기 시작한다(폴더 0700, 파일 0600)."""
        if not ACP_AGENTS.get(agent, {}).get("own_log"):
            return
        path = self.own_log_path(tid)
        if not path:
            return
        try:
            d = os.path.dirname(path)
            os.makedirs(d, mode=0o700, exist_ok=True)
            os.chmod(d, 0o700)
        except OSError as e:
            log.debug("acp 자체 기록 폴더 실패: %s", e)
            return
        conn.log_path = path

    def _drop_log(self, tid):
        path = self.own_log_path(tid)
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _live(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            if s and s["conn"] is not None and not s["conn"].closed.is_set():
                return s["conn"]
        return None

    # --- 실행 명령
    def _dir(self):
        return self.acp_dir or os.path.join(self.app.home, ACP_DIR)

    def launch(self, agent):
        """에이전트를 ACP로 띄울 (argv, env). env None이면 서버 환경 그대로. 400: not_installed(CLI·어댑터·npm 없음),
        installing(어댑터를 설치하는 중)."""
        cat = self.app.agent_catalog
        if agent == "agy":
            exe = cat.executable("agy")
            if not exe:
                raise ApiError(400, "not_installed")
            return [exe, "acp", "--process-per-session"], None
        spec = ACP_AGENTS[agent]
        if agent == ACP_LOCAL_AGENT:
            return self.local_launch(self._local_url_guess())
        if spec.get("args") is not None:  # CLI 자체가 ACP를 말한다(어댑터·npm 없음)
            exe = cat.executable(spec.get("exe") or agent)
            if not exe:
                raise ApiError(400, "not_installed")
            dirs = agent_search_dirs(self.app.home, cat.path_env, cat.extra_dirs)
            env = acp_child_env(spec, None, find_executable("node", dirs))
            env.update(spec.get("extra_env") or {})
            return [exe] + list(spec["args"]), env
        cli = cat.executable(agent)
        if not cli:
            raise ApiError(400, "not_installed")
        dirs = agent_search_dirs(self.app.home, cat.path_env, cat.extra_dirs)
        _pkg, _ver, binname = spec["adapter"]
        adapter = (find_executable(binname, dirs)
                   or find_executable(binname, [os.path.join(self._dir(), "node_modules", ".bin")]))
        if adapter is None:
            self._install(agent, dirs)  # 언제나 ApiError
        env = acp_child_env(spec, cli, find_executable("node", dirs))
        return [adapter], env

    def _install(self, agent, dirs):
        """어댑터를 npm으로 받는다(백그라운드, 에이전트마다 한 번에 하나). 끝나면 다음 시작 요청이 찾는다."""
        pkg, ver, _bin = ACP_AGENTS[agent]["adapter"]
        npm = find_executable("npm", dirs)
        if npm is None:
            raise ApiError(400, "not_installed", detail="npm")
        with self.lock:
            if agent in self.installing:
                raise ApiError(400, "installing")
            self.installing.add(agent)
        node = find_executable("node", dirs)
        argv = [npm, "install", "--prefix", self._dir(), "--no-audit", "--no-fund", "%s@%s" % (pkg, ver)]

        def run():
            try:
                os.makedirs(self._dir(), exist_ok=True)
                r = self.npm_run(argv, capture_output=True, text=True, timeout=ACP_INSTALL_SEC, shell=False,
                                 env=acp_child_env({"drop_env": ()}, None, node), **subprocess_kwargs(text=True))
                if r.returncode != 0:
                    log.warning("acp 어댑터 설치 실패 %s: %s", pkg, (r.stderr or r.stdout or "")[-300:])
                else:
                    log.info("acp 어댑터 설치 %s@%s", pkg, ver)
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("acp 어댑터 설치 실패 %s: %s", pkg, e)
            finally:
                with self.lock:
                    self.installing.discard(agent)
        threading.Thread(target=run, name="acp-install", daemon=True).start()
        log.info("acp 어댑터 설치 시작 %s@%s → %s", pkg, ver, self._dir())
        raise ApiError(400, "installing")

    # --- 로컬 모델(opencode-local): 설정 local_model, 키는 키체인, 선택적으로 GPU 중개기 임대
    def local_cfg(self):
        """설정 local_model 정리본 {model, base_url, context, keychain, lease_url, lease_mode}. model이 없거나 모델 주소를
        정할 길(base_url·lease)이 없으면 None."""
        v = self.app.cfg.get("local_model")
        if not isinstance(v, dict):
            return None
        model = v.get("model")
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            return None

        def url(x):
            return x.rstrip("/") if isinstance(x, str) and x.startswith(("http://", "https://")) and len(x) < 500 \
                else None
        ctx = v.get("context")
        kc = v.get("api_key_keychain")
        lease = v.get("lease") if isinstance(v.get("lease"), dict) else {}
        out = {"model": model.strip(), "base_url": url(v.get("base_url")), "models": self._local_extra(v, model.strip()),
               "context": ctx if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0 else None,
               "keychain": ((kc["service"], kc["account"]) if isinstance(kc, dict)
                            and all(isinstance(kc.get(k), str) and kc[k] for k in ("service", "account")) else None),
               "discover": v.get("discover") is not False,
               "lease_url": url(lease.get("url")),
               "lease_mode": lease.get("mode") if isinstance(lease.get("mode"), str) and lease["mode"] else "llm"}
        if not out["base_url"] and not out["lease_url"]:
            return None
        return out

    @staticmethod
    def _local_extra(v, default):
        """local_model.models: 기본 모델 말고 고를 수 있는 모델 [{model, name, context}]. 항목은 문자열 또는
        {"model","name"?,"context"?}. 잘못된 항목·중복·기본 모델은 버리고 8개까지."""
        raw = v.get("models")
        out, seen = [], {default}
        for it in (raw if isinstance(raw, list) else []):
            d = {"model": it} if isinstance(it, str) else it
            if not isinstance(d, dict):
                continue
            m = d.get("model")
            if not isinstance(m, str) or not m.strip() or len(m) > 200 or m.strip() in seen:
                continue
            m = m.strip()
            name, ctx = d.get("name"), d.get("context")
            seen.add(m)
            out.append({"model": m,
                        "name": name.strip() if isinstance(name, str) and name.strip() and len(name) <= 200 else m,
                        "context": ctx if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0 else None})
            if len(out) >= 8:
                break
        return out

    # --- 모델 서버 GET {url}/models(OpenAI 호환)로 찾은 모델: 메모리 + 설정 폴더 local_models.json 캐시
    @staticmethod
    def _lm_parse(raw):
        """/v1/models 응답 본문 → [{model, context}] (잘못되면 None). id는 200자 이하 문자열만."""
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return None
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            return None
        out, seen = [], set()
        for it in data:
            m = it.get("id") if isinstance(it, dict) else None
            if not isinstance(m, str) or not m.strip() or len(m) > 200 or m.strip() in seen:
                continue
            meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
            ctx = None
            for c in (it.get("context_length"), it.get("max_model_len"), it.get("max_context"), meta.get("n_ctx")):
                if isinstance(c, int) and not isinstance(c, bool) and c > 0:
                    ctx = c
                    break
            seen.add(m.strip())
            out.append({"model": m.strip(), "context": ctx})
        return out

    def _lm_fetch(self, url, key):
        """GET {url}/models → [{model, context}], 실패는 None(경고 한 줄, 키·주소 없이)."""
        req = urllib.request.Request(url.rstrip("/") + "/models", method="GET",
                                     headers={"Authorization": "Bearer " + (key or "local")})
        try:
            with urllib.request.build_opener(_LocalRedirect).open(req, timeout=5) as r:
                raw = r.read(1 << 20)
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("로컬 모델 목록 읽기 실패: %s", type(e).__name__)
            return None
        got = self._lm_parse(raw)
        if got is None:
            log.warning("로컬 모델 목록 읽기 실패: 응답 형식")
        return got

    def _lm_path(self):
        return os.path.join(os.path.dirname(self.state_path), LOCAL_MODELS_FILE) if self.state_path else None

    def _lm_known(self):
        """마지막으로 읽은 목록(없으면 파일, 그것도 없으면 None)."""
        with self._lm_lock:
            if self._lm_mem is not None:
                return list(self._lm_mem)
        path = self._lm_path()
        if not path:
            return None
        try:
            with open(path, "rb") as f:
                data = json.loads(f.read(1 << 20).decode("utf-8"))
            items = data.get("models") if isinstance(data, dict) else None
            if not isinstance(items, list):
                return None
            out = self._lm_parse(json.dumps({"data": [{"id": x.get("model"), "context_length": x.get("context")}
                                                      for x in items if isinstance(x, dict)]}))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        with self._lm_lock:
            if self._lm_mem is None:
                self._lm_mem = out
        return out

    def _lm_refresh(self, url, lc, force=False):
        """url의 모델 목록을 읽어 메모리·캐시 파일에 둔다(같은 주소는 60초 안에 다시 안 읽는다). 읽었으면 True."""
        with self._lm_lock:
            now = time.monotonic()
            last = self._lm_seen.get(url)
            if last is not None and now - last < LOCAL_MODELS_EVERY and not force:
                return False
            self._lm_seen[url] = now
        got = self._lm_fetch(url, self.local_key(lc))
        if got is None:
            return False
        with self._lm_lock:
            self._lm_mem = got
        path = self._lm_path()
        if path:
            with self._save_lock:
                try:
                    write_private(path, {"fetched_at": self.wall(), "models": got})
                except OSError as e:
                    log.warning("로컬 모델 목록 저장 실패: %s", e)
        return True

    def _lm_refresh_bg(self, url, lc):
        threading.Thread(target=self._lm_refresh, args=(url, lc), name="acp-local-models", daemon=True).start()

    def local_key(self, lc):
        """키체인(security find-generic-password -s 서비스 -a 계정 -w)의 키. 없거나 못 읽으면 None. 로그에 남기지 않는다."""
        if not lc or not lc["keychain"] or IS_WINDOWS:
            return None
        service, account = lc["keychain"]
        try:
            r = self.keychain_run(["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
                                  capture_output=True, text=True, timeout=10, shell=False)
        except (OSError, subprocess.SubprocessError):
            return None
        key = (r.stdout or "").strip() if r.returncode == 0 else ""
        return key or None

    def _local_url(self, lease_url):
        lc = self.local_cfg() or {}
        return lc.get("base_url") or lease_url.rstrip("/") + "/v1"

    def _local_url_guess(self):
        """턴 전에 프로세스를 띄울 때(새 대화의 session/new) 쓸 모델 주소: base_url, 아니면 마지막 임대 url, 아니면
        중개기 주소(임시. 첫 턴에 받은 임대 url과 다르면 다시 띄운다)."""
        lc = self.local_cfg()
        if lc is None:
            raise ApiError(400, "not_installed", detail="local_model")
        return lc["base_url"] or (self._lease_last or lc["lease_url"]) + "/v1"

    def local_launch(self, url):
        """opencode-local 실행 (argv, env): OpenCode에 OpenAI 호환 제공자 하나와 묻는 권한을 넣는다."""
        lc = self.local_cfg()
        if lc is None:
            raise ApiError(400, "not_installed", detail="local_model")
        cat = self.app.agent_catalog
        exe = cat.executable("opencode")
        if not exe:
            raise ApiError(400, "not_installed")
        model = lc["model"]
        def entry(name, ctx):
            return {"name": name, "limit": {"context": ctx or lc["context"] or LOCAL_CONTEXT_DEFAULT,
                                            "output": LOCAL_OUTPUT_TOKENS}}
        models = {model: entry(model, None)}
        extra = list(lc["models"])
        if lc["discover"]:
            known = self._lm_known()
            if lc["base_url"]:  # 임대 쓰는 설정은 임대를 받은 직후에 읽는다(_lease_acquire)
                if known is None:
                    self._lm_refresh(url, lc)
                    known = self._lm_known()
                else:
                    self._lm_refresh_bg(url, lc)
            seen = {model} | {x["model"] for x in extra}
            for x in known or []:
                if x["model"] not in seen:
                    seen.add(x["model"])
                    extra.append({"model": x["model"], "name": x["model"], "context": x["context"]})
        for x in extra[:LOCAL_MODELS_EXTRA_MAX]:
            models[x["model"]] = entry(x["name"], x["context"])
        conf = {"provider": {LOCAL_PROVIDER: {
                    "npm": "@ai-sdk/openai-compatible", "name": "Local",
                    "options": {"baseURL": url, "apiKey": self.local_key(lc) or "local"},
                    "models": models}},
                "model": "%s/%s" % (LOCAL_PROVIDER, model), "permission": dict(OPENCODE_ASK_PERMISSION),
                # 우리 제공자만: OpenCode 자체 클라우드 무료 모델(opencode/*)이 메뉴에 섞이면 고른 순간 코드가 밖으로 나간다
                "enabled_providers": [LOCAL_PROVIDER]}
        dirs = agent_search_dirs(self.app.home, cat.path_env, cat.extra_dirs)
        env = acp_child_env(ACP_AGENTS[ACP_LOCAL_AGENT], None, find_executable("node", dirs))
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(conf)
        return [exe] + list(ACP_AGENTS[ACP_LOCAL_AGENT]["args"]), env

    def _leased(self, agent):
        if agent != ACP_LOCAL_AGENT:
            return False
        lc = self.local_cfg()
        return bool(lc and lc["lease_url"])

    def _cancelled(self, tid):
        with self.lock:
            s = self.sessions.get(tid)
            return bool(s is None or s.get("cancel"))

    def _lease_http(self, base, path, data, key, timeout):
        """(상태 코드, dict). 연결 실패는 (None, {}). 키는 머리글에만 싣고 어디에도 남기지 않는다."""
        req = urllib.request.Request(base + path, method="POST", data=json.dumps(data).encode("utf-8"),
                                     headers={"Authorization": "Bearer " + (key or ""),
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.build_opener(_LocalRedirect).open(req, timeout=timeout) as r:
                status, raw = r.status, r.read(1 << 20)
        except urllib.error.HTTPError as e:
            with e:
                status, raw = e.code, e.read(1 << 20)
        except (urllib.error.URLError, OSError, ValueError):
            return None, {}
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        return status, body if isinstance(body, dict) else {}

    def _lease_acquire(self, tid, cwd):
        """GPU 임대를 받는다: {"id","url","base","key","stop"} (renew 스레드가 돈다). 멈춤을 누르면 None.
        200 → 받음, 202 → 다시(lease_max초까지), 401·연결 실패·그 밖 → AcpError(턴 오류 문구)."""
        lc = self.local_cfg()
        if lc is None or not lc["lease_url"]:
            raise AcpError("lease: not configured")
        base, key = lc["lease_url"], self.local_key(lc)
        payload = {"mode": lc["lease_mode"], "holder": "sheltie %s" % tid, "wait": self.lease_wait, "gpu": LEASE_GPU,
                   "owner": {"host": socket.gethostname(), "cwd": cwd, "pid": os.getpid()}}
        end = time.monotonic() + self.lease_max
        while True:
            if self._cancelled(tid):
                return None
            status, body = self._lease_http(base, "/acquire", payload, key, self.lease_wait + 15)
            if status == 200 and isinstance(body.get("lease_id"), str) and isinstance(body.get("url"), str) \
                    and body["url"].startswith(("http://", "https://")):
                break
            if status == 202:
                if time.monotonic() >= end:
                    raise AcpError("lease: timeout")
                deadline = time.monotonic() + self.lease_pause  # 바로 202를 주는 경우(정비 중)에 쉬지 않고 묻지 않게
                while time.monotonic() < deadline and not self._cancelled(tid):
                    time.sleep(0.05)
                continue
            if status == 401:
                raise AcpError("lease: unauthorized (401)")
            if status is None:
                raise AcpError("lease: broker unreachable")
            raise AcpError("lease: HTTP %d" % status)
        if self._cancelled(tid):  # 받는 사이에 멈춤: 바로 돌려준다
            self._lease_http(base, "/release", {"lease_id": body["lease_id"]}, key, 10)
            return None
        url = body["url"].rstrip("/")
        self._lease_last = url
        lease = {"id": body["lease_id"], "url": url, "base": base, "key": key, "stop": threading.Event()}

        def renew():
            while not lease["stop"].wait(self.lease_renew):
                st, _b = self._lease_http(base, "/renew", {"lease_id": lease["id"]}, key, 10)
                if st != 200:
                    log.warning("GPU 임대 연장 실패 %s: %s", tid, st)
        threading.Thread(target=renew, name="acp-lease-renew", daemon=True).start()
        log.info("GPU 임대 받음 %s", tid)
        if lc["discover"]:
            self._lm_refresh_bg(self._local_url(url), lc)
        return lease

    def _lease_release(self, lease):
        if not lease:
            return
        lease["stop"].set()
        st, _b = self._lease_http(lease["base"], "/release", {"lease_id": lease["id"]}, lease["key"], 10)
        log.info("GPU 임대 반납 (%s)", st)

    # --- 연결
    def _open(self, launch, cwd, agent=None):
        """띄우기 → initialize(→ 에이전트가 로그인을 요구하면 authenticate). 실패는 AcpError(프로세스는 닫는다)."""
        argv, env = launch
        try:
            proc = self.app._agy_popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, **acp_popen_kwargs())
        except OSError as e:
            raise AcpError("spawn failed: %s" % str(e)[:150])
        conn = AcpConn(proc, self._on_request, self._on_close, pgid=None if IS_WINDOWS else proc.pid)
        conn.base_url = local_launch_url(env)  # opencode-local이 붙은 모델 주소(임대 url이 바뀌면 다시 띄운다)
        try:
            init = conn.request("initialize", {"protocolVersion": 1, "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=AGY_ACP_INIT_SEC)
            method = acp_auth_method(ACP_AGENTS.get(agent, {}).get("auth_methods"), init)
            if method:
                conn.request("authenticate", {"methodId": method}, timeout=AGY_ACP_INIT_SEC)
        except AcpError:
            conn.close()
            raise
        return conn

    @staticmethod
    def _stamp(paths):
        out = []
        for p in paths:
            try:
                st = os.stat(p)
                out.append((p, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append((p, None, None))
        return out

    def _inspect_guard(self, agent, launch, cwd, tid=None):
        """inspect_guard 에이전트(Grok): 띄우기 전에 같은 실행 파일·환경·cwd로 `<exe> inspect --json`을 돌려 묻지 않고
        허용하는 설정이 먹는지 본다(grok_inspect_verdict). 실패·못 읽음·우회는 AcpGuardError(fail closed). 사용자가 웹에서
        우회 모드를 골랐으면 보지 않는다. 통과는 (실행 파일, mtime, 크기, cwd)마다 GROK_INSPECT_TTL 동안 기억하고, 그 사이
        읽은 설정 파일(그리고 cwd·홈의 .claude 설정)의 mtime이 바뀌면 다시 본다. grok 업데이트는 실행 파일이 바뀐다."""
        if not ACP_AGENTS.get(agent, {}).get("inspect_guard"):
            return
        if tid is not None:
            with self.lock:
                s = self.sessions.get(tid)
                picked = (s.get("user_set") or {}).get("mode") if s else None
            if picked and ACP_MODE_VIEW.get(agent, {}).get(picked) == "bypassPermissions":
                return
        argv, env = launch
        exe = os.path.realpath(argv[0])
        try:
            st = os.stat(exe)
        except OSError as e:
            raise AcpGuardError("grok inspect: %s" % e)
        key = (exe, st.st_mtime_ns, st.st_size, os.path.realpath(cwd))
        extra = [os.path.join(d, ".claude", n) for d in (cwd, self.app.home)
                 for n in ("settings.json", "settings.local.json")]
        with self.lock:
            hit = self._inspect_ok.get(key)
        if hit and self.clock() - hit[0] < GROK_INSPECT_TTL and self._stamp(hit[1]) == hit[2]:
            return
        try:
            r = self.inspect_run([argv[0], "inspect", "--json"], cwd=cwd, env=env, capture_output=True,
                                 timeout=GROK_INSPECT_SEC, shell=False, **subprocess_kwargs(text=False))
            if r.returncode != 0:
                raise ValueError("exit %s" % r.returncode)
            data = json.loads(r.stdout.decode("utf-8") if isinstance(r.stdout, bytes) else r.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            log.warning("acp 권한 guard: grok inspect 실패 (%s): %s", cwd, str(e)[:200])
            raise AcpGuardError("grok inspect failed: %s" % str(e)[:150])
        ok, why, files = grok_inspect_verdict(data)
        if not ok:
            log.warning("acp 권한 guard: Grok이 묻지 않고 허용할 수 있어 열지 않음 (%s): %s", cwd, why)
            raise AcpGuardError("permission guard: %s" % why)
        watch = list(dict.fromkeys(files + extra))
        with self.lock:
            self._inspect_ok[key] = (self.clock(), watch, self._stamp(watch))
        log.info("acp 권한 guard 통과 (grok %s, %s): %s", data.get("grokVersion"), cwd, why)

    def _safe_mode(self, agent, conn, sid, res):
        """세션이 권한 우회 모드로 열렸으면(사용자 설정의 기본 모드) 묻는 모드로 바꾼다. 못 바꾸면 AcpError(세션을 안 쓴다)."""
        modes = res.get("modes") if isinstance(res.get("modes"), dict) else {}
        cur = modes.get("currentModeId")
        safe = ACP_AGENTS[agent]["safe_modes"]
        to = safe.get(cur)
        if cur is None and safe:  # 응답에 모드가 없으면(session/load 등) 우회 모드인지 모르니 묻는 모드로 맞춘다
            to = next(iter(safe.values()))
        if to:
            conn.request("session/set_mode", {"sessionId": sid, "modeId": to}, timeout=AGY_ACP_INIT_SEC)
            log.info("acp 권한 모드 %s → %s (%s)", cur, to, agent)
        seen_mode, conn.model = acp_session_view(res)
        mode = to or cur or seen_mode
        if isinstance(mode, str) and 0 < len(mode) <= 128:
            conn.mode = mode
        self._safe_config(agent, conn, sid, res)

    def _safe_config(self, agent, conn, sid, res):
        """우회 설정(safe_config, 예 Copilot allow_all)이 켜져 있거나 응답에 없으면 묻는 값으로 바꾼다. 못 바꾸면 AcpError."""
        want = ACP_AGENTS[agent].get("safe_config") or {}
        opts = res.get("configOptions") if isinstance(res.get("configOptions"), list) else []
        for cid, (safe, bad) in want.items():
            cur = next((o.get("currentValue") for o in opts if isinstance(o, dict) and o.get("id") == cid), None)
            if cur is None or cur in bad:
                conn.request("session/set_config_option", {"sessionId": sid, "configId": cid, "value": safe},
                             timeout=AGY_ACP_INIT_SEC)
                log.info("acp 설정 %s %s → %s (%s)", cid, cur, safe, agent)

    def _register(self, tid, agent, sid, cwd, conn):
        conn.tid, conn.sid = tid, sid
        with self.lock:
            s = self.sessions.setdefault(tid, {"holds": [], "cancel": False, "transcript": None})
            s.update(agent=agent, conn=conn, sid=sid, cwd=cwd, busy=True, last=self.clock(), wall=self.wall())

    def _on_close(self, conn):
        holds = []
        with self.lock:
            for s in self.sessions.values():
                if s["conn"] is conn:
                    holds = list(s["holds"])
                    s["holds"] = []
                    s["conn"] = None
        for h in holds:
            self.app.hooks.finish(h, "gone")

    # --- 시작·이어 말하기·멈춤
    def start(self, agent, launch, cwd, prompt):
        """새 대화: 연결·session/new까지 하고 tid를 돌려준다. 첫 prompt는 백그라운드로 돈다."""
        conn = None
        try:
            self._inspect_guard(agent, launch, cwd)
            for attempt in (1, 2):
                try:
                    conn = self._open(launch, cwd, agent)  # initialize 실패면 _open이 닫고 AcpError
                    res = conn.request("session/new", acp_session_params(agent, {"cwd": cwd, "mcpServers": []}),
                                       timeout=AGY_ACP_INIT_SEC)
                    break
                except AcpError as e:
                    # 세션을 만들기 전에 프로세스가 끝났다(실측 opencode 1.19.6: 다른 opencode와 같은 순간에 뜰 때 드물게
                    # "connection closed"): 아직 아무것도 안 만들었으니 한 번만 다시 띄운다. 오류 응답·시간 초과는 그대로
                    if attempt == 2 or e.code is not None or str(e) not in ("closed", "connection closed"):
                        raise
                    log.warning("acp 시작 중 끊김, 다시 띄움 (%s): %s", agent, e)
                    if conn is not None:
                        conn.close()
                    conn = None
                    time.sleep(ACP_RESPAWN_PAUSE)
            sid = res.get("sessionId")
            tid = hook_session_tid(sid) if isinstance(sid, str) and AGY_CID_RE.match(sid) else None
            if not tid:
                raise AcpError("no sessionId")
            conn.learn(res)
            self._safe_mode(agent, conn, sid, res)
        except AcpError as e:
            if conn is not None:
                conn.close()
            raise ApiError(409 if isinstance(e, AcpGuardError) else 502, ACP_AGENTS[agent]["fail"], detail=str(e)[:200])
        app = self.app
        self._register(tid, agent, sid, cwd, conn)
        self._arm_log(conn, tid, agent)
        self._set_title(tid, prompt)
        app.hooks.touch(tid, agent, self._hook_body(tid, agent, sid, cwd), app.home)
        self.save()
        app.hooks.claim_agy_turn(tid)
        app.tracker.gate_done(tid)  # 끝남 알림은 폰 글 하나당 한 번(멈춤으로 끝난 턴은 알리지 않는다): 훅 없는 에이전트도
        app.tracker.arm_done(tid)
        app._hook_observe(tid)
        threading.Thread(target=self._send_bg, args=(tid, agent, launch, sid, cwd, prompt, conn), name="acp-turn",
                         daemon=True).start()
        return tid

    def _hook_body(self, tid, agent, sid, cwd):
        """훅 세션 등록 body: OpenCode는 opencode.db, 그 밖은 찾은 기록 파일."""
        body = {"session_id": sid, "cwd": cwd}
        if agent in HOOK_OPENCODE_AGENTS:
            body["opencode_db"] = opencode_db(self.app.home)
        elif agent != "agy":
            tp = self.transcript_path(tid)
            if tp:
                body["transcript_path"] = tp
        return body

    def send(self, tid, agent, launch, sid, cwd, text):
        """이어 말하기(begin_agy_send·begin_acp_send로 working을 이미 잠갔다): 살아 있는 연결이면 그 세션에, 아니면 새
        프로세스에서 session/load로 연 뒤 prompt. 오래 걸리니 백그라운드."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None:
                self.sessions[tid] = {"agent": agent, "conn": None, "sid": sid, "cwd": cwd, "busy": True,
                                      "last": self.clock(), "wall": self.wall(), "holds": [], "cancel": False,
                                      "transcript": None, "title": None}
            else:
                s["busy"] = True
                s["cancel"] = False
        self._set_title(tid, text)  # 제목이 없던 옛 항목은 이어 말한 첫 글로
        self.app.tracker.gate_done(tid)
        self.app.tracker.arm_done(tid)
        threading.Thread(target=self._send_bg, args=(tid, agent, launch, sid, cwd, text), name="acp-send",
                         daemon=True).start()

    def _send_bg(self, tid, agent, launch, sid, cwd, text, conn=None):
        """턴 하나(백그라운드): (opencode-local이면 GPU 임대) → 연결(없으면 session/load로 다시 연다) → prompt →
        임대 반납 → 턴 끝 처리. 임대는 턴 끝 처리보다 먼저 놓는다(다음 턴이 바로 다시 받을 수 있게)."""
        held = {}
        try:
            stop, error = self._turn_body(tid, agent, launch, sid, cwd, text, conn, held)
        except Exception:  # noqa: BLE001
            log.warning("acp 턴 처리 오류 %s", tid, exc_info=True)
            stop, error = None, "internal error"
        finally:
            self._lease_release(held.get("lease"))
        self._end_turn(tid, stop, error=error)

    def _turn_body(self, tid, agent, launch, sid, cwd, text, conn, held):
        if self._leased(agent):
            try:
                lease = self._lease_acquire(tid, cwd)
            except AcpError as e:
                return None, str(e)
            if lease is None:
                return "cancelled", None  # 임대를 기다리다 멈춤
            held["lease"] = lease
            want = self._local_url(lease["url"])
            try:
                launch = self.local_launch(want)
            except ApiError as e:
                return None, "local model: %s" % e.body.get("error")
            live = conn or self._live(tid)
            if live is not None and getattr(live, "base_url", None) != want:
                log.info("acp 로컬 모델 주소가 바뀜 %s: 프로세스를 다시 띄운다", tid)
                live.close()
                live = None
            conn = live
        conn = conn or self._live(tid)
        if conn is None:
            try:
                conn = self._load(tid, agent, launch, sid, cwd)
            except AcpError as e:
                log.warning("acp 열기 실패 %s: %s", tid, e)
                return None, str(e)
        return self._prompt(tid, conn, sid, text)

    def _load(self, tid, agent, launch, sid, cwd):
        """프로세스가 없는 세션을 다시 연다: 띄우기 → session/load(오류 응답이면 session/resume) → 우회 모드 guard →
        사용자가 웹에서 고른 설정 다시 적용 → 등록(busy가 된다) → 자체 기록. 실패는 AcpError(띄운 프로세스는 닫는다)."""
        conn = None
        try:
            self._inspect_guard(agent, launch, cwd, tid)
            conn = self._open(launch, cwd, agent)
            params = acp_session_params(agent, {"sessionId": sid, "cwd": cwd, "mcpServers": []})
            try:
                res = conn.request("session/load", params, timeout=AGY_ACP_INIT_SEC)
            except AcpError as e:
                if e.code is None:  # 끊김·시간 초과는 다른 방법도 소용없다
                    raise
                res = conn.request("session/resume", params, timeout=AGY_ACP_INIT_SEC)
            conn.learn(res)
            self._safe_mode(agent, conn, sid, res)
            self._reapply(tid, agent, conn, sid, modes_missing=not res.get("modes"))
            self._register(tid, agent, sid, cwd, conn)
            self._arm_log(conn, tid, agent)  # load 응답 뒤부터: load가 다시 보낸 지난 대화는 적지 않는다
        except AcpError:
            if conn is not None:
                conn.close()
            raise
        return conn

    def _reapply(self, tid, agent, conn, sid, *, modes_missing):
        """guard 뒤에 사용자가 고른 값을 다시 적용한다. 모드 목록이 누락되면 선택을 보류하고 목록에서 사라진 모드는
        잊는다. 에이전트가 지원하는 모드로 바꾸기를 거절하면 더 넓은 권한으로 진행하지 않는다."""
        with self.lock:
            s = self.sessions.get(tid)
            want = dict(s.get("user_set") or {}) if s else {}
        for kind, value in want.items():
            entry = conn.choices(agent).get(kind)
            if kind == "mode" and entry is None:
                if modes_missing:
                    log.warning("acp 모드 목록 누락 %s mode=%s: 안전 모드 유지", tid, value)
                elif conn.mode != value:  # 고정 모드가 저장한 모드와 다르면 권한 확대를 막는다
                    raise AcpError("Saved permission mode unavailable: %s" % value)
                continue
            if entry is None or value not in [o["value"] for o in entry["options"]]:
                if kind == "mode":
                    with self.lock:
                        s = self.sessions.get(tid)
                        if s and (s.get("user_set") or {}).get("mode") == value:
                            del s["user_set"]["mode"]
                    self.save()
                    log.warning("acp 저장한 모드 삭제 %s mode=%s: 선택지에 없어 안전 모드 유지", tid, value)
                else:
                    log.info("acp 설정 다시 적용 못 함 %s %s=%s: 선택지에 없음", tid, kind, value)
                continue
            if entry["current"] == value:
                continue
            try:
                self._apply(conn, sid, kind, entry, value)
                log.info("acp 설정 다시 적용 %s %s=%s", tid, kind, value)
            except AcpError as e:
                log.warning("acp 설정 다시 적용 실패 %s %s=%s: %s", tid, kind, value, e)
                if kind == "mode":
                    raise AcpError("Could not restore permission mode %s: %s" % (value, e)) from e

    @staticmethod
    def _apply(conn, sid, kind, entry, value):
        """설정 하나를 에이전트에 보낸다. 모드: configId가 없으면(modes) session/set_mode, 있으면 session/set_config_option.
        모델·노력: session/set_config_option(모델이 models에서 왔으면 session/set_model). 실패는 AcpError."""
        cid = entry.get("id")
        if kind == "mode" and cid is None:
            conn.request("session/set_mode", {"sessionId": sid, "modeId": value}, timeout=AGY_ACP_INIT_SEC)
            conn.mode = value
            return
        if cid is None:
            conn.request("session/set_model", {"sessionId": sid, "modelId": value}, timeout=AGY_ACP_INIT_SEC)
        else:
            res = conn.request("session/set_config_option", {"sessionId": sid, "configId": cid, "value": value},
                               timeout=AGY_ACP_INIT_SEC)
            conn.learn(res)
        conn.set_current(cid, value)
        if kind == "mode":
            conn.mode = value

    def set_config(self, tid, kind, value, launch_fn):
        """웹에서 고른 설정을 바꾼다. 연결이 없으면 모드는 다음에 열 때 적용하고, 모델·노력은 session/load로 다시 연다.
        모드 해제(None·빈 문자열)는 저장한 선택을 지우고 유휴 연결도 닫아 다음 글 전에 권한을 다시 확인한다.
        launch_fn()은 연결을 열 때만 부른다. 400 bad_value(선택지에 없음), 409 unsupported(ACP 세션 아님)·busy(여는
        중)·not_running(임대가 필요한 로컬 모델)·acp_failed(다시 열기 실패)·config_failed(에이전트가 바꾸기를 거절)."""
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("agent", "agy") == "agy":
                raise ApiError(409, "unsupported")
            agent, sid, cwd = s["agent"], s["sid"], s["cwd"]
            entry = self._seen_choices(s).get(kind) if kind in ACP_CHOICE_KINDS else None
            clear_mode = kind == "mode" and value in (None, "")
            if not clear_mode and (entry is None or value not in [o["value"] for o in entry["options"]]):
                raise ApiError(400, "bad_value")
            conn = s["conn"] if s["conn"] is not None and not s["conn"].closed.is_set() else None
            opening = conn is None
            if (opening or clear_mode) and s["busy"]:
                raise ApiError(409, "busy")
            save_only = kind == "mode" and (opening or clear_mode)
            if save_only:
                s["conn"] = None
                s["user_set"] = acp_clean_user_set(dict(s.get("user_set") or {}, mode=value))
                s["seen_mode"] = value or None
                if entry is not None:
                    s["seen_choices"] = dict(s["seen_choices"], mode=dict(entry, current=value or None))
            elif opening:
                if self._leased(agent):
                    raise ApiError(409, "not_running")
                s["busy"] = True  # 여는 동안 다른 글·설정이 프로세스를 하나 더 띄우지 않게
        if save_only:
            if conn is not None:
                conn.close()
            log.info("acp 설정 %s mode=%s", tid, value)
            self.save()
            return
        try:
            if opening:
                try:
                    conn = self._load(tid, agent, launch_fn(), sid, cwd)
                except ApiError as e:
                    raise ApiError(409, "unsupported", detail=e.body.get("error"))
                except AcpError as e:
                    log.warning("acp 열기 실패 %s: %s", tid, e)
                    raise ApiError(409, ACP_AGENTS[agent]["fail"], detail=str(e)[:200])
            entry = conn.choices(agent).get(kind)  # 다시 열었으면 새 연결의 선택지로 다시 확인
            if entry is None or value not in [o["value"] for o in entry["options"]]:
                raise ApiError(400, "bad_value")
            try:
                self._apply(conn, sid, kind, entry, value)
            except AcpError as e:
                log.warning("acp 설정 실패 %s %s=%s: %s", tid, kind, value, e)
                raise ApiError(409, "config_failed", detail=str(e)[:200])
        finally:
            if opening:
                with self.lock:
                    s = self.sessions.get(tid)
                    if s is not None:
                        s["busy"] = False
                        s["last"] = self.clock()  # 유휴 정리(idle_sec)가 이 시각부터 센다
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None:
                s["user_set"] = dict(acp_clean_user_set(s.get("user_set")), **{kind: value})
                self._seen_choices(s)
        log.info("acp 설정 %s %s=%s", tid, kind, value)
        self.save()

    def _turn(self, tid, conn, sid, text):
        stop, error = self._prompt(tid, conn, sid, text)
        self._end_turn(tid, stop, error=error)

    def _prompt(self, tid, conn, sid, text):
        """session/prompt 하나 → (stopReason, 오류 문구 또는 None)."""
        stop = None
        error = None
        with self.lock:
            s = self.sessions.get(tid)
            skip = bool(s and s.get("cancel"))
        try:
            if skip:
                stop = "cancelled"
            else:
                conn.log_append({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
                    "sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": text}}}})
                res = conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
                stop = res.get("stopReason")
        except AcpError as e:
            log.warning("acp 턴 오류 %s: %s", tid, e)
            with self.lock:
                s = self.sessions.get(tid)
                cancelled = bool(s and s.get("cancel"))
            if not cancelled and str(e) not in ("closed", "connection closed"):
                error = str(e)
        return stop, error

    def _end_turn(self, tid, stop, error=None):
        """턴 끝(응답·오류·취소): 남은 승인 카드를 치우고 working이면 done으로 덮는다(취소는 끝남 알림을 내지 않는다).
        오류(prompt 오류 응답, Codex 기록의 턴 오류)는 done 상태 문구로 한 줄 보인다."""
        agent = sid = cwd = None
        with self.lock:
            s = self.sessions.get(tid)
            holds = []
            if s is not None:
                s["busy"] = False
                s["cancel"] = False
                s["last"] = self.clock()
                s["wall"] = self.wall()
                holds = list(s["holds"])
                agent, sid, cwd = s.get("agent", "agy"), s.get("sid"), s.get("cwd")
        for h in holds:
            self.app.hooks.finish(h, "gone")
        if agent and agent != "agy":
            # 훅이 없는(어댑터가 띄운 claude는 훅을 넘긴다) 세션도 24시간 안 쓴 세션 정리에 걸리지 않게 본 시각을 갱신한다
            self.app.hooks.touch(tid, agent, self._hook_body(tid, agent, sid, cwd), self.app.home)
        if error is None and agent == "codex" and stop != "cancelled":
            tp = self.transcript_path(tid)
            error = codex_turn_error(tp) if tp else None  # codex-acp는 모델 미지원도 end_turn으로 끝낸다(실측 2.13.0)
        if stop == "cancelled":
            with self.app.tracker.lock:
                self.app.tracker.done_armed[tid] = False
        self.app.hooks.end_agy_send(tid, reset_done=True)
        if error:
            self.app.hooks.set_done_msg(tid, "error: " + error)
        self.app._hook_observe(tid)
        self.save()
        log.info("acp 턴 끝 %s (%s)%s", tid, stop or "오류", (": " + error[:200]) if error else "")

    def cancel(self, tid):
        """진행 중인 턴을 멈춘다(session/cancel). 멈출 턴이 없으면 False."""
        with self.lock:
            s = self.sessions.get(tid)
            if not s or not s["busy"]:
                return False
            conn, sid, holds = s["conn"], s.get("sid"), list(s["holds"])
            s["cancel"] = True
        for h in holds:
            self.app.hooks.finish(h, "gone")  # 승인 대기 중이면 cancelled로 응답해 에이전트가 턴을 끝내게 한다
        if conn is not None:
            try:
                conn.notify("session/cancel", {"sessionId": sid})
            except AcpError:
                pass
        log.info("acp 취소 %s", tid)
        return True

    # --- 에이전트가 보낸 요청: 도구 권한
    def _on_request(self, conn, msg):
        if msg.get("method") == "session/request_permission":
            return {"result": {"outcome": self._permission(conn, msg.get("params") or {})}}
        return {"error": {"code": ACP_METHOD_NOT_FOUND, "message": "method not found"}}

    def _permission(self, conn, params):
        tid = conn.tid
        app = self.app
        with self.lock:
            s = self.sessions.get(tid)
            agent = s.get("agent", "agy") if s else "agy"
        tc = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        options = [o for o in (params.get("options") or []) if isinstance(o, dict)]
        tool = next((tc[k] for k in ("name", "title", "kind") if isinstance(tc.get(k), str) and tc[k]), "tool")
        title = tc.get("title") if isinstance(tc.get("title"), str) else None
        hold = acp_permission_hold(tool, acp_tool_input(agent, tc), options, title, agent=agent)
        with self.lock:
            s = self.sessions.get(tid)
            if s is None or s.get("cancel") or s["conn"] is not conn:
                return {"outcome": "cancelled"}
            s["holds"].append(hold)
        if app.hooks.add_hold(tid, hold):
            app._hook_observe(tid)
        log.info("acp 승인 붙잡기 %s %s", tid, tool)
        end = self.clock() + self.perm_sec
        timed_out = False
        while not hold.event.wait(HOOK_POLL):
            if conn.closed.is_set():
                if app.hooks.finish(hold, "gone"):
                    break
            elif self.clock() >= end:
                timed_out = True
                if app.hooks.finish(hold, "gone"):
                    break
        with self.lock:
            s = self.sessions.get(tid)
            if s is not None and hold in s["holds"]:
                s["holds"].remove(hold)
        app.hooks.pop_hold(tid, hold)
        app._hook_observe(tid)
        if hold.state == "decided":
            return acp_outcome(options, hold.result)
        if timed_out:
            return acp_outcome(options, hold.deny())  # 시간 초과: 거절
        return {"outcome": "cancelled"}

    # --- 정리
    def reap(self):
        """턴이 끝나고 idle_sec 넘게 안 쓴 연결의 프로세스를 끈다(세션은 목록에 남고 다음 글이 session/load로 연다).
        프로세스가 없고 훅 세션 목록에서도 빠진 항목은 지운다."""
        now = self.clock()
        stale = []
        with self.lock:
            idle = [(t, s) for t, s in self.sessions.items() if s["conn"] is None and not s["busy"] and not s["holds"]]
            for s in self.sessions.values():
                if s["conn"] is not None and not s["busy"] and not s["holds"] and now - s["last"] >= self.idle_sec:
                    stale.append(s["conn"])
        for conn in stale:
            log.info("acp 유휴 정리 %s", conn.tid)
            conn.close()
        gone = [t for t, _s in idle if not self.app.hooks.has(t)]
        if gone:
            with self.lock:
                dropped = []
                for t in gone:
                    s = self.sessions.get(t)
                    if s is not None and s["conn"] is None and not s["busy"] and not s["holds"]:
                        del self.sessions[t]
                        dropped.append(t)
            for t in dropped:
                self._drop_log(t)
            self.save()
        return len(stale)

    # --- 저장·복원(acp_sessions.json): 서버를 다시 띄워도 목록에 남고 다음 글이 session/load로 이어진다
    def save(self):
        """세션 등록(tid, agent, session_id, cwd, 제목, 마지막 시각)과 배운 Claude 맥락 창을 원자적으로 쓴다."""
        if not self.state_path:
            return
        # 쓰기 순서가 정해진 뒤 복사해야 늦게 끝난 저장이 해제한 권한을 되살리지 않는다.
        with self._save_lock:
            with self.lock:
                out = {t: dict(zip(("mode", "model"), self._seen(s)), agent=s.get("agent", "agy"), session_id=s["sid"],
                               cwd=s["cwd"], last=s.get("wall") or self.wall(), title=s.get("title"),
                               choices=self._seen_choices(s) or None, user_set=acp_clean_user_set(s.get("user_set")) or None)
                       for t, s in self.sessions.items() if s.get("sid") and s.get("cwd")}
            data = {"version": 1, "sessions": out, "claude_windows": dict(CLAUDE_CONTEXT_SEEN)}
            try:
                write_private(self.state_path, data)
            except OSError as e:
                log.warning("acp 세션 목록 저장 실패: %s", e)

    def restore(self):
        """저장된 세션을 프로세스 없이(conn None) 되살리고 훅 세션 목록에 다시 올린다. 깨진 파일·이상한 항목은 무시하고,
        목록 정리 기준(HOOK_STALE_SEC)보다 오래된 항목은 버린다. 반환: 되살린 수."""
        if not self.state_path:
            return 0
        try:
            with open(self.state_path, "rb") as f:
                data = json.loads(f.read(1 << 20).decode("utf-8"))
            sessions = data.get("sessions") if isinstance(data, dict) else None
            if not isinstance(sessions, dict):
                raise ValueError("no sessions")
        except FileNotFoundError:
            return 0
        except (OSError, ValueError, UnicodeDecodeError) as e:
            log.warning("acp 세션 목록을 못 읽음(새로 시작): %s", e)
            self.save()
            return 0
        wins = data.get("claude_windows")
        if isinstance(wins, dict):
            for m, v in list(wins.items())[:50]:
                if isinstance(m, str) and isinstance(v, int) and not isinstance(v, bool) and v > 0:
                    CLAUDE_CONTEXT_SEEN.setdefault(m, v)
        now = self.wall()
        app = self.app
        n = 0
        for tid, e in sessions.items():
            if not isinstance(e, dict):
                continue
            agent, sid, cwd, last = e.get("agent"), e.get("session_id"), e.get("cwd"), e.get("last")
            title = e.get("title") if isinstance(e.get("title"), str) and e["title"].strip() else None
            if title and isinstance(cwd, str) and title == (os.path.basename(cwd.rstrip("/\\")) or cwd):
                title = None  # 옛 파일은 폴더 이름을 제목으로 적었다
            if (agent not in ACP_AGENTS or not isinstance(sid, str) or not AGY_CID_RE.match(sid)
                    or hook_session_tid(sid) != tid or not isinstance(cwd, str) or not is_abs_path(cwd)
                    or not os.path.isdir(cwd) or not isinstance(last, (int, float)) or isinstance(last, bool)
                    or now - last > HOOK_STALE_SEC):
                continue
            with self.lock:
                if tid in self.sessions:
                    continue
                self.sessions[tid] = {"agent": agent, "conn": None, "sid": sid, "cwd": cwd, "busy": False,
                                      "last": self.clock(), "wall": last, "holds": [], "cancel": False,
                                      "transcript": None, "title": title,
                                      "seen_mode": e.get("mode"), "seen_model": e.get("model"),
                                      "seen_choices": acp_clean_choices(agent, e.get("choices")),
                                      "user_set": acp_clean_user_set(e.get("user_set"))}
            app.hooks.touch(tid, agent, self._hook_body(tid, agent, sid, cwd), app.home)
            with app.hooks.lock:
                hs = app.hooks.sessions.get(tid)
                if hs is not None:
                    hs["seen"] = last  # 목록 정리는 원래 마지막 시각 기준
            n += 1
        if n:
            log.info("acp 세션 %d개 되살림", n)
        self.save()  # 오래된·이상한 항목을 뺀 목록으로 다시 쓴다
        return n

    def shutdown(self):
        with self.lock:
            conns = [s["conn"] for s in self.sessions.values() if s["conn"] is not None]
        for conn in conns:
            conn.close()


AgyAcp = AcpManager  # 옛 이름(agy만 다루던 때)


def local_launch_url(env):
    """opencode-local 실행 환경(OPENCODE_CONFIG_CONTENT)의 모델 주소. 다른 실행이면 None."""
    try:
        conf = json.loads((env or {}).get("OPENCODE_CONFIG_CONTENT") or "null")
        url = conf["provider"][LOCAL_PROVIDER]["options"]["baseURL"]
    except (ValueError, TypeError, KeyError):
        return None
    return url if isinstance(url, str) else None


def acp_child_env(spec, cli, node):
    """ACP 자식 환경: 서버 환경에서 종량제 API 키를 빼고(구독 로그인을 쓴다), CLI 경로 환경을 넣고, node 폴더를 PATH
    앞에 둔다(launchd 서버의 PATH에는 Homebrew가 없을 수 있다: 어댑터는 `#!/usr/bin/env node`)."""
    env = dict(os.environ)
    for k in spec.get("drop_env", ()):
        env.pop(k, None)
    if cli and spec.get("exe_env"):
        env[spec["exe_env"]] = cli
    if node:
        env["PATH"] = os.path.dirname(node) + os.pathsep + env.get("PATH", "")
    return env


def hc_error_reason(e):
    """HcError → 앱·웹에 보일 짧은 이유(hc가 {"error":{"kind":...}}를 주면 kind)."""
    msg = str(e)
    try:
        kind = ((json.loads(msg) or {}).get("error") or {}).get("kind")
        if isinstance(kind, str) and kind:
            return kind[:60]
    except (ValueError, AttributeError, TypeError):
        pass
    m = re.search(r'"kind"\s*:\s*"([^"]{1,60})"', msg)
    if m:
        return m.group(1)
    return (msg.splitlines() or ["hc_failed"])[0][:120] or "hc_failed"


class MultiBackend:
    """App의 self.hc 자리. id가 훅 세션이면 HookBackend, 아니면 hc(동작 그대로).
    hc가 없는 설치(hc_path가 ""이거나 실행 파일이 없음)는 hc를 부르지 않고 훅 세션만 다룬다(경고는 한 번)."""

    def __init__(self, hc, hooks):
        self.hc = hc
        self.hooks = hooks
        self._warned = False

    def hc_enabled(self):
        if self.hc is None:
            ok = False
        else:
            path = getattr(self.hc, "path", None)
            if path is None:  # 경로가 없는 hc(테스트 가짜): 있다고 본다
                ok = True
            else:
                ok = bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
        if not ok and not self._warned:
            self._warned = True
            log.warning("hc가 없다(%s): herdr 터미널 없이 훅 세션만 다룬다",
                        getattr(self.hc, "path", None) or "hc_path 비어 있음")
        elif ok:
            self._warned = False
        return ok

    def _hc(self):
        if not self.hc_enabled():
            raise HcError("hc not available")
        return self.hc

    def ls(self):
        hooks = self.hooks.ls()
        if not self.hc_enabled():
            return hooks
        return list(self.hc.ls()) + hooks

    def ls_soft(self):
        """(목록, hc 오류 이유 또는 None). hc ls가 실패하면(소켓 경로 너무 김 등) hc를 없는 것처럼 훅·ACP 세션만 돌려준다."""
        hooks = self.hooks.ls()
        if not self.hc_enabled():
            return hooks, None
        try:
            return list(self.hc.ls()) + hooks, None
        except HcError as e:
            log.warning("hc ls 실패(훅 세션만 돌려준다): %s", e)
            return hooks, hc_error_reason(e)

    def get(self, tid):
        if self.hooks.has(tid):
            return self.hooks.get(tid)
        return self._hc().get(tid)

    def read(self, tid, lines=0):
        if self.hooks.has(tid):
            raise ApiError(409, "unsupported")
        return self._hc().read(tid, lines)

    def read_styled(self, tid):
        if self.hooks.has(tid):
            raise ApiError(409, "unsupported")
        return self._hc().read_styled(tid)

    def keys(self, tid, keys):
        if self.hooks.has(tid):
            raise ApiError(409, "unsupported")
        return self._hc().keys(tid, keys)

    def send(self, tid, text, force=False):
        if self.hooks.has(tid):
            raise ApiError(409, "unsupported")
        return self._hc().send(tid, text, force=force)

    def run_claude(self, cwd, prompt=None, exe=None):
        if not self.hc_enabled():
            raise ApiError(409, "unsupported")
        return self.hc.run_claude(cwd, prompt, exe=exe) if exe is not None else self.hc.run_claude(cwd, prompt)

    def run_agent(self, cwd, argv):
        if not self.hc_enabled():
            raise ApiError(409, "unsupported")
        return self.hc.run_agent(cwd, argv)

    def events_argv(self):
        return self.hc.events_argv()


# ---------------------------------------------------------------- 앱

PUSH_PROMPT_BUDGET = 0.3   # 푸시용 카드 읽기 상한(초). 넘으면 prompt_id 없이 보낸다(알림 속도 우선).
# Codex는 hc가 blocked로 알린 뒤 0.9초쯤 지나서야 승인 메뉴가 화면에 그려진다(맥미니 실측, 0.171.0).
# 그래서 Codex만 메뉴가 보일 때까지 이 시간 안에서 다시 읽는다. 끝내 없으면 prompt_id 없이 보낸다.
CODEX_PUSH_PROMPT_WAIT = 2.0
CODEX_PUSH_PROMPT_RETRY = 0.15
# Copilot ask_user 질문 상자는 blocked 이벤트 직후 수십 ms 늦게 그려질 때가 있다(맥북 실측 1.0.114, 4번 중 2번 카드 없이 감).
COPILOT_PUSH_PROMPT_WAIT = 1.0
# Qwen 시작 폴더 신뢰 상자는 blocked 이벤트 뒤 30~50ms 지나 그려진다(맥북 실측 0.28.3, 5번 중 5번).
QWEN_PUSH_PROMPT_WAIT = 1.0


# ---------------------------------------------------------------- 에이전트 표
# 에이전트마다 다른 것을 한 곳에 모은다. 새 에이전트는 항목 하나와 그 파서·기록 함수만 더한다.
#   match(info)            이 터미널이 그 에이전트인가(hc agent·status.app·앞 프로그램)
#   parse(lines, reader)   화면 줄 → 활성 메뉴 카드 또는 None(모르는 화면은 None: 카드·버튼 없음)
#   free_text(p, num, s)   카드의 직접 입력 답 → answer_steps 단계
#   transcript(info, home, runner=) → (session_id, 기록 경로) 또는 (None, None). 테스트가 모듈 함수를 바꿔
#                          끼우므로 호출 때 이름으로 찾는다
#   push_wait()            blocked 알림 카드를 읽을 시간(초). 메뉴가 늦게 그려지는 에이전트는 그 안에서 다시 읽는다
#   screen                 hc가 막힘으로 안 보는 화면을 서버가 화면으로 판정하는 방식:
#                          None, "overlay"(hc status를 쓰고, hc가 막힘으로 안 보는 메뉴만 화면으로 덧씌움: 아래 overlay),
#                          "full"(OSC 7501 상태를 안 보내 hc status가 없다: 화면 메뉴·터미널 제목으로 전부 판정)
#   overlay                "overlay"일 때 {states: 화면을 볼 hc state들, card(p): 덧씌울 카드인가,
#                          plan_mode_re: 메뉴는 없고 이 줄이 화면 끝이면 끝남을 잠깐 미룸(없으면 None),
#                          poll: 상태 이벤트 없이 뜨는 상자라 3초 화면 판정(screen_poll)에 넣는다}
#   send_guard             화면으로 판정한 막힘이면 메시지 보내기를 409로 막는다(hc는 그 상자를 몰라 글자가 들어간다)
#   title_blocked/title_working  "full"에서 터미널 제목으로 막힘·작업 중을 아는 정규식(없으면 None)
#   busy_re                "full"에서 제목이 없을 때 화면 끝 줄로 작업 중을 아는 정규식(없으면 None)
#   done_settle            (선택) "full"에서 막힘 뒤 바로 끝남으로 보일 때 SCREEN_SETTLE 뒤 한 번 더 본다(답 직후 작업 표시 전 장면)
#   idle_after_re          (선택) "full"에서 이 msg의 막힘(시작 화면) 뒤에는 끝남이 아니라 idle
#   dialog_re              "full"에서 카드를 못 읽어도 화면 끝 줄이 이 힌트면 막힘(제목으로 막힘을 모르는 에이전트, 없으면 None)
#   dialog_group(text)     (선택) 여러 질문 상자의 묶음 키(탭 라벨 등, 아니면 None). 막힘 중 같은 묶음의
#                          다른 탭 카드로 바뀌면 새 막힘이 아니다(알림 한 번, Claude·Qwen의 hc status와 같다).
#                          hc status 에이전트(Grok: msg가 지금 질문 문장)도 같은 상자면 처음 msg로 둔다
#   style_tabs(p, text, read)  (선택) 지금 탭·답한 탭이 색으로만 보이는 여러 질문 상자(OpenCode): 앱 카드(/prompt)만
#                          read()(hc attach 색 그림)로 tabs·title을 채운다. id는 그대로
#   pick(p, i)             (선택) 그 항목을 고르는 키 단계. None을 주면 숫자·커서 이동 기본 방식
#   multi(p, num, want)    (선택) 복수 선택 답(want: 고를 index 집합) → 키 단계. 없으면 숫자 토글 + right(Claude)
#   reject_keys(p)         (선택) reject_index가 없는 카드의 거절 키(기본 esc)
#   approve_keys           (선택) 카드 없이(prompt_id 없이) 승인할 때 "1" 대신 보낼 키. 함수면 지금 화면 카드(또는 None)로
#                          키를 정한다(None이면 409 needs_manual)
#   reject_status_keys     (선택) 카드 없이 거절할 때 esc 대신 보낼 키. None이면 거절을 앱에서 직접(409 needs_manual).
#                          함수면 approve_keys처럼 지금 화면 카드로 정한다
#   reject_status_steps(p) (선택) 카드 없이 거절할 때 지금 화면 카드로 정하는 키 단계(글 붙여넣기 포함, Copilot 3번 + 문구).
#                          None이면 기본(esc 또는 reject_status_keys)
#   read(path, sid, n)     (선택) 기록이 jsonl이 아닐 때 (turns, 잘렸는지). preview(path, sid)는 목록 미리보기
#                          (preview None: 미리보기 없음, 목록에서 기록 찾기도 부르지 않는다)
#   ask_reader(info, home, runner=)  (선택) 화면에 일부만 보이는 질문 상자를 채울 기록 속 질문 인자(Gemini ask_user).
#                          parse의 reader에 GEMINI_ASK_KEY를 주면 이걸 부른다(필요할 때만 기록을 읽는다)
#   card_status            (선택) hc가 막힘을 알지만 kind가 없을 때(Amp): 막힘 중 화면 카드가 읽히면 API 판정(effective_info)
#                          의 status를 카드로 바꾼다. 알림 판정(refresh)은 hc status 그대로
AGENTS = {
    "claude": {"match": is_claude, "parse": _parse_claude_lines, "free_text": _free_text_digit,
               "transcript": lambda info, home, runner=None: find_transcript(info, home, runner=runner),
               "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False,
               "screen": None},
    "codex": {"match": is_codex, "parse": _parse_codex_lines, "free_text": _free_text_codex,
              "transcript": lambda info, home, runner=None: find_codex_transcript(info, home, runner=runner),
              "push_wait": lambda: CODEX_PUSH_PROMPT_WAIT, "retry": True,
              "screen": "overlay",
              "overlay": {"states": ("done", "idle"), "card": lambda p: p["kind"] == "plan",
                          "plan_mode_re": CODEX_PLAN_MODE_RE, "poll": False}},
    "gemini": {"match": _named("gemini"), "parse": _parse_gemini_lines, "free_text": _free_text_gemini,
               "transcript": lambda info, home, runner=None: find_gemini_transcript(info, home, runner=runner),
               "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": "full",
               "title_blocked": GEMINI_TITLE_BLOCKED_RE, "title_working": GEMINI_TITLE_WORKING_RE, "busy_re": None,
               "pick": _pick_gemini, "multi": _multi_gemini, "dialog_group": _gemini_dialog_group,
               "ask_reader": lambda info, home, runner=None: gemini_pending_ask(info, home, runner=runner),
               "send_guard": True},
    # Copilot은 OSC 7501로 승인(permission)·질문·계획(question) 막힘을 보낸다. 폴더 신뢰(idle)·autopilot 권한(working)
    # 상자만 hc가 모른다(실측 1.0.114). 질문 상자는 blocked 직후 조금 늦게 그려질 때가 있어 다시 읽는다.
    "copilot": {"match": _named("copilot"), "parse": _parse_copilot_lines, "free_text": _free_text_copilot,
                "pick": _pick_copilot, "multi": _multi_copilot, "reject_status_steps": _copilot_status_reject,
                "transcript": lambda info, home, runner=None: find_copilot_transcript(info, home, runner=runner),
                "push_wait": lambda: COPILOT_PUSH_PROMPT_WAIT, "retry": True, "screen": "overlay",
                "overlay": {"states": ("idle", "working", "done"), "card": _copilot_overlay_card,
                            "plan_mode_re": None, "poll": True},
                "send_guard": True},
    # Qwen Code는 OSC 7501로 승인·계획(permission)·질문(question)·폴더 신뢰(permission "Approval needed")를 다 보낸다
    # (실측 0.28.3): 화면 덧씌우기가 필요 없다. 시작 신뢰 상자는 blocked 뒤 30~50ms 늦게 그려져 다시 읽는다.
    "qwen": {"match": is_qwen, "parse": _parse_qwen_lines, "free_text": _free_text_digit,
             "pick": _pick_qwen, "multi": _multi_qwen,
             "transcript": lambda info, home, runner=None: find_qwen_transcript(info, home, runner=runner),
             "push_wait": lambda: QWEN_PUSH_PROMPT_WAIT, "retry": True, "screen": None, "send_guard": True},
    # OpenCode는 OSC 7501을 안 보내고 제목도 "OC | <세션 제목>"으로 고정이다(실측 1.19.6): 막힘은 화면 대화 상자,
    # 작업 중은 맨 아래 "esc interrupt" 줄로만 안다. 기록은 SQLite(opencode.db).
    "opencode": {"match": _named("opencode"), "parse": _parse_opencode_lines, "free_text": _free_text_digit,
                 "transcript": lambda info, home, runner=None: find_opencode_transcript(info, home, runner=runner),
                 "read": lambda path, sid, n: read_opencode_transcript(path, sid, n),
                 "preview": lambda path, sid: opencode_preview(path, sid),
                 "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": "full",
                 "title_blocked": None, "title_working": None, "busy_re": OPENCODE_BUSY_RE,
                 "dialog_re": OPENCODE_DIALOG_RE, "dialog_group": _opencode_dialog_group,
                 "style_tabs": _opencode_style_tabs,
                 "pick": _pick_opencode, "multi": _multi_opencode,
                 "reject_keys": _reject_keys_opencode,
                 "approve_keys": ["enter"],
                 "send_guard": True},
    # Grok Build는 OSC 7501로 승인·계획·폴더 신뢰(permission)·질문(question)을 다 보낸다(실측 1.0.77): 덧씌우기 없음.
    # 메뉴는 blocked 감지 직후(≤0.25초) 이미 다 그려져 있다. Esc는 거절이 아니라 포커스 이동(그 뒤 숫자 키 무시)이라
    # 카드 없는 거절에 esc를 보내지 않는다.
    "grok": {"match": _named("grok"), "parse": _parse_grok_lines, "free_text": _free_text_grok,
             "transcript": lambda info, home, runner=None: find_grok_transcript(info, home, runner=runner),
             "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": None,
             "pick": _pick_grok, "multi": _multi_grok, "dialog_group": _grok_dialog_group,
             "reject_keys": _reject_keys_grok, "reject_status_keys": None, "send_guard": True},
    # Cursor Agent는 OSC 7501을 안 보내고 제목도 AI가 붙인 대화 제목으로 고정이다(실측 2026.11.19): 막힘은 화면 메뉴,
    # 작업 중은 입력줄 "ctrl+c to stop"·"Working" 줄로만 안다. 승인 메뉴는 글자 키라 카드 없는 답도 지금 화면 카드의
    # 키로 보낸다(esc는 거절이 아니라 "대신 할 말" 입력칸을 연다). 기록은 SQLite(store.db).
    "cursor": {"match": is_cursor, "parse": _parse_cursor_lines, "free_text": _free_text_cursor,
               "transcript": lambda info, home, runner=None: find_cursor_transcript(info, home, runner=runner),
               "read": lambda path, sid, n: read_cursor_transcript(path, sid, n),
               "preview": lambda path, sid: cursor_preview(path, sid),
               "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": "full",
               "title_blocked": None, "title_working": None, "busy_re": CURSOR_BUSY_RE,
               "dialog_re": CURSOR_DIALOG_RE, "dialog_group": _cursor_dialog_group,
               "pick": _pick_cursor, "multi": _multi_cursor, "reject_keys": _reject_keys_cursor,
               "approve_keys": _cursor_status_approve, "reject_status_keys": _cursor_status_reject,
               "done_settle": True, "idle_after_re": CURSOR_TRUST_MSG_RE, "send_guard": True},
    # Amp은 OSC 7501로 막힘·작업 중·끝남을 보내지만 막힘에 kind가 없다(msg "Input needed", 실측 0.0.1795233642):
    # hc status를 그대로 쓰고, 막힘일 때 화면 카드가 읽히면 API 판정용 status만 카드로 바꾼다(card_status. 알림 판정에는
    # 안 써서 PC에서 피드백 입력칸을 열어도 새 알림이 안 간다). 메뉴는 번호 없이 커서 이동 + enter. 대화 기록은 서버에만
    # 있어 대화 보기 때만 `amp threads export`를 부르고 목록 미리보기는 없다.
    "amp": {"match": _named("amp"), "parse": _parse_amp_lines, "free_text": _free_text_amp,
            "transcript": lambda info, home, runner=None: find_amp_transcript(info, home, runner=runner),
            "read": lambda path, sid, n: read_amp_transcript(path, sid, n),
            "preview": None,
            "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": None, "card_status": True,
            "approve_keys": _amp_status_approve, "reject_status_keys": _amp_status_reject, "send_guard": True},
    # Antigravity(앱 2.0·CLI agy)는 훅 세션으로만 붙는다(화면·hc 터미널 없음). 승인은 훅 붙잡기,
    # 제목은 conversation_summaries.db, 대화 보기·미리보기는 brain/<cid>/.system_generated/logs/transcript*.jsonl.
    "agy": {"match": _named("agy"), "parse": lambda lines, plan_reader=None: None, "free_text": _free_text_digit,
            "transcript": lambda info, home, runner=None: (None, None),
            "push_wait": lambda: PUSH_PROMPT_BUDGET, "retry": False, "screen": None, "send_guard": True},
}
AGENT_ORDER = ("claude", "codex", "gemini", "copilot", "qwen", "opencode", "grok", "cursor", "amp", "agy")
SCREEN_POLL_INTERVAL = 3.0  # "full" 에이전트 화면 판정 주기(초). 제목 이벤트가 먼저 오면 그때 바로 본다
# 제목으로 작업 중을 모르는 "full" 에이전트(OpenCode·Cursor)는 앱에서 보낸 순간을 작업 중으로 둔다(판정 주기보다 짧은
# 작업도 끝남 알림이 가게. hc events에는 화면 출력 이벤트가 없다, 실측 hc 0.1.21). 보낸 뒤 이 시간(초) 안에 본 화면은
# 아직 작업 표시가 그려지기 전일 수 있어 끝남으로 보지 않는다
SEND_SETTLE = 1.5
SCREEN_SETTLE = 0.6  # 제목은 막힘인데 메뉴를 못 읽었을 때 다시 볼 때까지(초)
PROMPT_STATUS_KINDS = {"approval": "permission", "confirm": "permission", "question": "question", "plan": "plan"}


def _card_status(p):
    """화면에서 읽은 카드로 만든 막힘 status(app 제외). 승인은 msg "approve <제목>", 질문은 질문 글."""
    msg = ("approve " + (p["title"] or "")).strip() if p["kind"] in ("approval", "confirm") \
        else (p["question"] or None if p["kind"] == "question" else None)
    return {"state": "blocked", "kind": PROMPT_STATUS_KINDS.get(p["kind"], "question"), "msg": msg[:200] if msg else None}


# ---------------------------------------------------------------- Live Activity

class LiveActivityStore:
    """기기별 Live Activity 토큰. 키는 앱의 일반 APNs 기기 토큰(DeviceStore와 같은 값).
    start_token: iOS 17.2+ push-to-start 토큰(앱이 꺼져 있어도 Activity를 시작시킨다).
    activity_token: 돌고 있는 Activity의 푸시 토큰(없으면 Activity가 없다)."""

    def __init__(self, path=None):
        self.path = path
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        if not self.path:
            return {}
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            return {k: v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}

    def _save(self):
        if self.path:
            write_private(self.path, self.data)

    def get(self, device):
        with self.lock:
            e = self.data.get(device)
            return dict(e) if e else None

    def items(self):
        with self.lock:
            return [(k, dict(v)) for k, v in self.data.items()]

    def set(self, device, **fields):
        """start_token·activity_token을 정한다. 값이 None이면 지운다. 둘 다 없어지면 항목을 지운다."""
        with self.lock:
            e = self.data.setdefault(device, {})
            for k in ("start_token", "activity_token"):
                if k in fields:
                    if fields[k] is None:
                        e.pop(k, None)
                    elif e.get(k) != fields[k]:
                        e[k] = fields[k]
                        if k == "activity_token":
                            e.pop("started_at", None)
            if not e.get("start_token") and not e.get("activity_token"):
                self.data.pop(device, None)
            self._save()

    def mark_started(self, device, wall):
        with self.lock:
            if device in self.data:
                self.data[device]["started_at"] = wall
                self._save()

    def clear_started(self, device):
        """막힘이 다 풀렸다. 다음 막힘에 다시 start할 수 있게 한다."""
        with self.lock:
            e = self.data.get(device)
            if e is not None and e.pop("started_at", None) is not None:
                self._save()

    def remove_device(self, device):
        with self.lock:
            if self.data.pop(device, None) is not None:
                self._save()
                return True
            return False


def live_activity_state(blocked, now_s):
    """막힘 목록 [(tid, 이름, msg, since_ms)]에서 content-state. 가장 오래 막힌 것이 대표.
    키 이름은 앱 확장의 SheltieActivityAttributes.ContentState와 같아야 한다(Date가 아니라 정수 초·ms)."""
    state = {"blockedCount": len(blocked), "oldestTerminal": "", "oldestName": "", "oldestSummary": "",
             "oldestSinceMs": 0, "updatedAt": int(now_s)}
    if blocked:
        tid, name, msg, since = min(blocked, key=lambda b: b[3])
        state.update(oldestTerminal=tid, oldestName=(name or tid)[:60], oldestSummary=(msg or "")[:120],
                     oldestSinceMs=int(since))
    return state


def live_activity_signature(state):
    """바뀌었는지 판단하는 값. updatedAt은 뺀다."""
    return (state["blockedCount"], state["oldestTerminal"], state["oldestName"], state["oldestSummary"])


def live_activity_action(entry, state, last_sig, last_at, now, min_gap=LIVE_ACTIVITY_MIN_GAP,
                         start_wait=LIVE_ACTIVITY_START_WAIT, refresh=LIVE_ACTIVITY_REFRESH):
    """이 기기에 지금 무엇을 보낼지. "start" | "update" | "end" | "wait"(최소 간격 때문에 미룸) | None(할 일 없음).
    now·last_at·entry["started_at"]은 같은 시계(초). 상태가 그대로여도 refresh초가 지나면 update(stale-date 연장)."""
    n = state["blockedCount"]
    if entry.get("activity_token"):
        if n == 0:
            action = "end"
        elif live_activity_signature(state) != last_sig:
            action = "update"
        elif last_at is not None and now - last_at >= refresh:
            action = "update"
        else:
            return None
    elif n > 0 and entry.get("start_token") and "started_at" not in entry:
        action = "start"
    else:
        return None
    if last_at is not None and now - last_at < min_gap:
        return "wait"
    return action


def live_activity_payload(action, state, now_s, pc_name=None, server=None):
    aps = {"timestamp": int(now_s), "event": action, "content-state": state}
    if action in ("start", "update"):
        # 서버가 end를 못 보내는 경우(앱이 Activity 토큰을 못 올림, 서버 꺼짐)에도 오래된 막힘이 새것처럼 남지 않게.
        aps["stale-date"] = int(now_s) + LIVE_ACTIVITY_STALE
    if action == "start":
        aps["attributes-type"] = LIVE_ACTIVITY_ATTRIBUTES_TYPE
        aps["attributes"] = {"pcName": pc_name or "", "serverTag": server or ""}
        # 이게 없으면 push로 시작된 Activity에 갱신·종료용 push token이 안 나와 서버가 end를 못 보낸다(실기기 확인).
        aps["input-push-token"] = 1
        aps["alert"] = {"title": pc_name or "Sheltie", "body": state["oldestName"] or "Input needed"}
    elif action == "end":
        aps["dismissal-date"] = int(now_s) + LIVE_ACTIVITY_END_LINGER
    return {"aps": aps}


class LiveActivityManager:
    """막힘 수가 바뀌면 등록된 Live Activity에 start/update/end를 APNs(또는 중계)로 보낸다.
    기기마다 최소 간격(5초) 안의 변화는 하나로 합치고, 간격이 지나면 그때 상태로 한 번 더 확인한다."""

    def __init__(self, tracker, store, devices, pusher, pc_name=None, server=None, wall=time.time,
                 later=None, min_gap=LIVE_ACTIVITY_MIN_GAP):
        self.tracker = tracker
        self.store = store
        self.devices = devices
        self.pusher = pusher
        self.pc_name = pc_name
        self.server = server
        self.wall = wall
        self.later = later or (lambda sec, fn: threading.Timer(sec, fn).start())
        self.min_gap = min_gap
        self.lock = threading.RLock()
        self.since = {}  # tid → 막힘이 처음 보인 시각(ms)
        self.sent = {}  # 기기 → (signature, 보낸 시각(초))
        self.timer_set = False

    def _blocked(self, now):
        now_ms = int(now * 1000)
        items = self.tracker.blocked_items()
        live = {i[0] for i in items}
        for tid in list(self.since):
            if tid not in live:
                del self.since[tid]
        return [(tid, name, msg, self.since.setdefault(tid, now_ms)) for tid, name, msg in items]

    def forget_device(self, dev):
        with self.lock:
            self.sent.pop(dev, None)

    def sync(self):
        """보낸 [(기기 짧은 id, action)]를 돌려준다(시험용)."""
        sent = []
        wait = None
        with self.lock:
            entries = self.store.items()
            now = self.wall()
            if not entries:
                self.sent.clear()
                self.since.clear()
                return sent
            state = live_activity_state(self._blocked(now), now)
            known = {d["token"]: d for d in self.devices.list()}
            for dev, entry in entries:
                d = known.get(dev)
                if d is None or d.get("env") not in APNS_ENVS:
                    self.store.remove_device(dev)
                    self.sent.pop(dev, None)
                    continue
                if state["blockedCount"] == 0 and "started_at" in entry and not entry.get("activity_token"):
                    # 토큰 없이 띄운 Activity는 서버가 못 끈다(stale-date·앱이 정리). 다음 막힘에 새로 start하게만 한다.
                    self.store.clear_started(dev)
                prev = self.sent.get(dev)
                act = live_activity_action(entry, state, prev[0] if prev else None, prev[1] if prev else None,
                                           now, min_gap=self.min_gap)
                if act == "wait":
                    left = self.min_gap - (now - prev[1]) + 0.05
                    wait = left if wait is None else max(wait, left)
                    continue
                if act is None:
                    continue
                self._send(dev, d, entry, act, state, now)
                sent.append((short_token(dev), act))
            if wait is not None and not self.timer_set:
                self.timer_set = True
                self.later(wait, self._trailing)
        return sent

    def _trailing(self):
        with self.lock:
            self.timer_set = False
        try:
            self.sync()
        except Exception:  # noqa: BLE001
            log.exception("Live Activity 합치기 발송 오류")

    def _send(self, dev, d, entry, act, state, now):
        token = entry["start_token"] if act == "start" else entry["activity_token"]
        payload = live_activity_payload(act, state, now, self.pc_name, self.server)
        send = getattr(self.pusher, "send_live_activity", None)
        if send is None:
            return
        self.sent[dev] = (live_activity_signature(state), now)  # 실패해도 최소 간격은 지킨다
        try:
            code, reason = send(d, token, payload, 10)
        except Exception as e:  # noqa: BLE001 - 한 기기 실패가 다른 기기를 막지 않게
            log.warning("Live Activity %s %s 실패: %s", short_token(dev), act, type(e).__name__)
            return
        if code == 200:
            log.info("Live Activity %s %s 200", short_token(dev), act)
            if act == "start":
                self.store.mark_started(dev, now)
            elif act == "end":
                self.store.set(dev, activity_token=None)
        elif code == 410 or reason in ("BadDeviceToken", "Unregistered", "ExpiredToken"):
            self.store.set(dev, **({"start_token": None} if act == "start" else {"activity_token": None}))
            log.info("Live Activity %s: %d %s, 토큰 삭제", short_token(dev), code, reason)
        elif reason == "relay:bad_sig":
            self.devices.mark_relay_sig_bad(d["token"], d.get("relay_sig"))
        else:
            log.warning("Live Activity %s %s: %d %s", short_token(dev), act, code, reason)


class App:
    def __init__(self, cfg, hc, devices, pusher, runner=None, clock=time.monotonic, push_log=None):
        self.cfg = cfg
        if not isinstance(hc, MultiBackend):
            hc = MultiBackend(hc, HookBackend(home=os.path.expanduser(cfg.get("home") or "~")))
        self.hc = hc  # hc 터미널과 훅 세션을 id로 나눠 준다
        self.hooks = hc.hooks
        self.hook_hold_sec = HOOK_HOLD_SEC
        self.hook_wait_sec = HOOK_WAIT_HOLD_SEC
        self.hook_send_wait = HOOK_SEND_WAIT
        self.hook_clock = time.monotonic  # 테스트가 바꾼다(붙잡기 시간 초과)
        self.devices = devices
        self.pusher = pusher
        self.runner = runner or subprocess.run
        self.clock = clock
        if push_log is None:
            push_log = getattr(pusher, "push_log", None)
        if push_log is None:
            push_log = PushLog(os.path.join(cfg["_dir"], PUSH_STATUS_FILE) if cfg.get("_dir") else None)
        self.push_log = push_log
        self._test_push_at = {}
        self._test_push_lock = threading.Lock()
        self.home = os.path.realpath(os.path.expanduser(cfg.get("home") or "~"))
        self.plan_reader = make_plan_reader(self.home)
        self.reminders = Reminders(reminder_intervals(cfg))
        self._later = lambda sec, fn: threading.Timer(sec, fn).start()  # 테스트가 바꾼다
        self._sleep = time.sleep  # 테스트가 바꾼다
        self._agent_kinds = {}  # tid → agent_kind(마지막 hc get). 알림 카드를 어느 화면으로 읽을지 정한다
        self._screen_state = {}  # "full" 에이전트: tid → 마지막으로 판정한 status
        self._screen_group = {}  # "full" 에이전트: tid → 막힘 중인 여러 질문 상자의 묶음 키(dialog_group)
        self._status_group = {}  # hc status 에이전트: tid → (묶음 키, 그 상자의 첫 msg)(dialog_group)
        self._screen_sent = {}  # 제목 규칙 없는 "full" 에이전트: tid → 앱에서 메시지를 보낸 시각(SEND_SETTLE)
        self._screen_turns = {}  # "full" 에이전트: tid → 끝남 횟수(Tracker의 turn 대신)
        self._card_states = {}  # card_status 에이전트: tid → 이번 막힘에서 마지막으로 읽은 카드 status
        self.tracker = Tracker(self._notify, prompt_for=self._prompt_for_push, reminders=self.reminders,
                               presence=IdleProbe(lambda: pc_idle_sec()),  # 테스트가 pc_idle_sec를 바꾼다
                               quiet_sec=presence_quiet_sec(cfg))
        self.blocked_since = BlockedSince()
        self.live_activity = LiveActivityStore(
            os.path.join(cfg["_dir"], LIVE_ACTIVITY_FILE) if cfg.get("_dir") else None)
        self.live_activity_mgr = LiveActivityManager(
            self.tracker, self.live_activity, devices, pusher, pc_name=machine_name(),
            server=server_tag(cfg.get("token")), later=lambda sec, fn: self._later(sec, fn))
        self.branches = BranchCache()
        self.agent_catalog = AgentCatalog(self.home)
        self.roles = RoleStore(os.path.join(cfg["_dir"], ROLES_FILE) if cfg.get("_dir") else None)
        self._refresh_lock = threading.Lock()
        self._term_locks = {}
        self._term_locks_guard = threading.Lock()
        self._screen_wait_lock = threading.Lock()
        self._screen_waiters = 0
        self._pending = []
        self._detected = None
        self._agy_popen = subprocess.Popen  # ACP 자식 프로세스(agy·Claude Code·Codex)를 띄우는 함수
        self.acp = AcpManager(self)
        self.agy_acp = self.acp  # 옛 이름
        self.acp.state_path = os.path.join(cfg["_dir"], ACP_STATE_FILE) if cfg.get("_dir") else None
        self.hooks.acp_titles = self.acp.title
        try:
            self.acp.restore()
        except Exception:  # noqa: BLE001 - 목록 복원 실패가 서버 시작을 막지 않는다
            log.exception("acp 세션 목록 복원 오류")
        self.stop = threading.Event()

    def _notify(self, payload):
        payload["server"] = server_tag(self.cfg.get("token"))
        # refresh 잠금 안에서 불리므로 모았다가 잠금 밖에서 보낸다. 감지 시각을 같이 둔다.
        self._pending.append((payload, self._detected if self._detected is not None else self.clock()))

    def sync_live_activity(self):
        try:
            self.live_activity_mgr.sync()
        except Exception:  # noqa: BLE001
            log.exception("Live Activity 오류")

    def _flush(self):
        pending, self._pending = self._pending, []
        for p, t0 in pending:
            try:
                self.pusher.push(p)
            except Exception:  # noqa: BLE001
                log.exception("푸시 오류")
            log.info("알림 %s %s %s 감지→발송 %dms", p["terminal"], p["state"], p["aps"]["category"],
                     int((self.clock() - t0) * 1000))
        self.sync_live_activity()

    def parse_screen(self, text, agent=None, tid=None, info=None):
        reader = self.plan_reader
        ask = agent_spec(agent).get("ask_reader")
        if ask and tid is not None:
            base = reader

            def reader(key):
                """GEMINI_ASK_KEY면 그 터미널 기록의 답을 기다리는 질문 인자(화면에 안 보이는 항목까지), 아니면 계획 파일."""
                if key != GEMINI_ASK_KEY:
                    return base(key)
                i = info
                if i is None:
                    try:
                        i = self.hc.get(tid)
                    except HcError:
                        return None
                try:
                    return ask(i, self.home, runner=self.runner)
                except Exception:  # noqa: BLE001 - 기록을 못 읽으면 카드 없음
                    log.exception("질문 인자 읽기 실패 %s", tid)
                    return None
        return parse_prompt(text, plan_reader=reader, agent=agent)

    def _prompt_for_push(self, tid):
        """blocked 알림용 카드: hc read 한 번 + 파싱, PUSH_PROMPT_BUDGET 안에 못 끝나면 None."""
        if self.hooks.has(tid):
            return self.hooks.current_prompt(tid)  # 훅 세션: 붙잡은 요청의 카드(시간 초과면 None)
        box = {}
        agent = self._agent_kinds.get(tid)
        spec = agent_spec(agent)
        budget = spec["push_wait"]()
        end = time.monotonic() + budget
        stop = threading.Event()

        def work():
            try:
                while True:
                    box["p"] = self.parse_screen((self.hc.read(tid, 0) or {}).get("text", ""), agent, tid=tid)
                    if box["p"] or not spec["retry"] or stop.is_set() \
                            or time.monotonic() + CODEX_PUSH_PROMPT_RETRY >= end:
                        return
                    time.sleep(CODEX_PUSH_PROMPT_RETRY)
            except Exception:  # noqa: BLE001 - 카드 실패가 알림을 막지 않게
                box["p"] = None
        th = threading.Thread(target=work, name="push-prompt", daemon=True)
        th.start()
        th.join(budget)
        stop.set()
        if th.is_alive():
            log.info("카드 읽기 %dms 초과 %s, prompt_id 없이 보낸다", int(budget * 1000), tid)
            return None
        return box.get("p")

    def _overlay_status(self, tid, info):
        """hc가 막힘으로 보지 않는 메뉴(Codex "Implement this plan?", Copilot 폴더 신뢰·autopilot 권한)가 화면 끝에
        살아 있으면 (막힘 status, True). 메뉴는 없고 플랜 모드면 (None, True). 그 밖에는 (None, False).
        훅 세션은 화면이 없어 보지 않는다."""
        if self.hooks.has(tid):
            return None, False
        kind = agent_kind(info)
        over = agent_spec(kind).get("overlay") if agent_spec(kind)["screen"] == "overlay" else None
        if not over:
            return None, False
        st = status_of(info)
        if st.get("state") not in over["states"]:
            return None, False
        try:
            text = (self.hc.read(tid, 0) or {}).get("text", "")
        except HcError:
            return None, False
        p = parse_prompt(text, agent=kind)
        if p and over["card"](p):
            return dict(st, **_card_status(p)), True
        mode_re = over.get("plan_mode_re")
        if not mode_re:
            return None, False
        tail = [ln for ln in screen_lines(text) if ln.strip()][-1:]
        return None, bool(tail and mode_re.search(tail[0]))

    def _screen_status(self, tid, info, commit=False, settle=False):
        """hc status가 없는 에이전트("full")의 status를 화면·제목으로 만든다.
        메뉴 카드가 읽히면 막힘(kind·msg는 카드에서), 제목이 막힘이면 카드 없는 막힘, 작업 중이면 working,
        작업·막힘 뒤에 멈추면 done(다음 작업까지 유지), 아니면 idle. commit이면 판정을 기억한다(refresh만).
        제목은 막힘인데 메뉴를 아직 못 읽었고 settle이 아니면 None(잠깐 뒤 다시 본다)."""
        kind = agent_kind(info)
        spec = agent_spec(kind)
        title = info.get("title") if isinstance(info.get("title"), str) else ""
        try:
            text = (self.hc.read(tid, 0) or {}).get("text", "")
        except HcError:
            text = ""
        p = self.parse_screen(text, kind, tid=tid, info=info) if text else None
        prev_st = self._screen_state.get(tid) or {}
        prev = prev_st.get("state")
        group = spec["dialog_group"](text) if p and text and spec.get("dialog_group") else None
        if p and group is not None and prev == "blocked" and self._screen_group.get(tid) == group:
            st = prev_st  # 여러 질문 상자의 다른 탭(답해서 다음 탭으로 넘어감): 같은 막힘
        elif p:
            st = dict({"app": kind}, **_card_status(p))
        elif spec.get("title_blocked") and spec["title_blocked"].search(title):
            if prev == "blocked":
                st = prev_st  # 같은 상자에서 PC나 앱이 고르는 중(직접 입력 칸 등): 새 막힘이 아니다
            elif not settle:
                return None
            else:
                st = {"app": kind, "state": "blocked", "kind": "dialog", "msg": None}
        elif spec.get("dialog_re") and text and any(
                spec["dialog_re"].search(ln) for ln in [x for x in screen_lines(text) if x.strip()][-4:]):
            # 카드로 못 읽는 대화 상자(여러 질문 등)나 PC에서 직접 입력 칸을 연 상자: 같은 상자면 그대로
            st = prev_st if prev == "blocked" else {"app": kind, "state": "blocked", "kind": "dialog", "msg": None}
        else:
            busy = bool(spec.get("title_working") and spec["title_working"].search(title))
            if not busy and spec.get("busy_re") and text:
                tail = [ln for ln in screen_lines(text) if ln.strip()][-8:]
                busy = any(spec["busy_re"].search(ln) for ln in tail)
            sent = self._screen_sent.get(tid)
            if busy:
                st = {"app": kind, "state": "working"}
            elif prev == "working" and sent is not None and self.clock() - sent < SEND_SETTLE:
                st = prev_st  # 앱에서 막 보냈다: 작업 표시가 아직 안 그려졌을 수 있다
            elif prev == "blocked" and spec.get("idle_after_re") \
                    and spec["idle_after_re"].search(prev_st.get("msg") or ""):
                st = {"app": kind, "state": "idle"}  # 시작 화면(폴더 신뢰)에 답한 뒤: 끝난 작업이 없다
            elif prev in ("working", "blocked", "done"):
                if prev == "blocked" and spec.get("done_settle") and commit and not settle:
                    # 답 직후 작업 표시가 그려지기 전 한 장면(실측 Cursor): 알림 판정만 잠깐 뒤 한 번 더 보고 끝남으로
                    return None
                st = {"app": kind, "state": "done"}
            else:
                st = {"app": kind, "state": "idle"}
        if commit:
            if st["state"] == "done" and prev != "done":
                self._screen_turns[tid] = self._screen_turns.get(tid, 0) + 1
            self._screen_state[tid] = st
            if st["state"] != "blocked":
                self._screen_group.pop(tid, None)
            elif p:
                self._screen_group[tid] = group
        return st

    def _card_state(self, tid, info, commit=False):
        """card_status 에이전트(Amp): hc 막힘 중 화면 카드로 만든 status(kind·msg를 카드에서). 카드가 안 보이면(PC에서
        피드백 입력칸을 열었다 등) 이 막힘에서 마지막으로 본 카드 status를 그대로 둬 새 알림이 안 가게 한다. 처음부터
        카드가 없으면 None(hc status 그대로). commit이면 기억한다(refresh만)."""
        if self.hooks.has(tid) or status_of(info).get("state") != "blocked":
            if commit:
                self._card_states.pop(tid, None)
            return None
        try:
            text = (self.hc.read(tid, 0) or {}).get("text", "")
        except HcError:
            text = ""
        p = self.parse_screen(text, agent_kind(info), tid=tid, info=info) if text else None
        if not p:
            return self._card_states.get(tid)
        st = dict(status_of(info), **_card_status(p))
        if commit:
            self._card_states[tid] = st
        return st

    def _group_status(self, tid, st):
        """hc status 에이전트(dialog_group, Grok): 여러 질문 상자에서 질문을 넘기면 hc msg가 다음 질문 문장으로 바뀐다.
        같은 상자 안이면 그 상자의 첫 msg로 둬 Tracker가 새 막힘으로 보지 않게 한다(알림·재알림 한 번)."""
        spec = agent_spec(self._agent_kinds.get(tid))
        if spec["screen"] == "full" or not spec.get("dialog_group"):
            return st
        if st.get("state") != "blocked":
            self._status_group.pop(tid, None)
            return st
        try:
            text = (self.hc.read(tid, 0) or {}).get("text", "")
        except HcError:
            text = ""
        group = spec["dialog_group"](text) if text else None
        prev = self._status_group.get(tid)
        if group is None:
            self._status_group.pop(tid, None)
            return st
        if prev and prev[0] == group:
            return dict(st, msg=prev[1])
        self._status_group[tid] = (group, st.get("msg"))
        return st

    def effective_info(self, tid, info):
        """화면으로 판정한 막힘이 있으면 status를 바꾼 사본(카드·답·목록이 막힘으로 다룬다).
        "overlay"(Codex 계획 실행 메뉴, Copilot 폴더 신뢰·autopilot 권한)는 그 메뉴만, hc status가 없는 에이전트("full")는
        status 전체. 훅 세션은 화면이 없어 그대로."""
        if self.hooks.has(tid):
            return info
        spec = agent_spec(agent_kind(info))
        if spec["screen"] == "full":
            st = self._screen_status(tid, info)
            info = dict(info)
            info["status"] = st or self._screen_state.get(tid) or {"app": agent_kind(info), "state": "idle"}
            return info
        if spec.get("card_status"):
            st = self._card_state(tid, info)
            if st:
                info = dict(info)
                info["status"] = st
            return info
        plan_st, _ = self._overlay_status(tid, info)
        if plan_st:
            info = dict(info)
            info["status"] = plan_st
        return info

    def refresh(self, tid, event_state=None, initial=False, name=None, detected=None, settle=False):
        """hc get으로 현재 상태를 다시 읽어 판정한다. event_state가 done이면 그것도 먼저 넣는다."""
        with self._refresh_lock:
            self._detected = detected if detected is not None else self.clock()
            try:
                info = self.hc.get(tid)
            except HcError as e:
                log.warning("hc get %s 실패: %s", tid, e)
                info = None
            if info is not None:
                name = info.get("name") or name
                if is_claude(info) and info.get("state") in (None, "live"):
                    self.tracker.mark_claude(tid, name)
                self._agent_kinds[tid] = agent_kind(info)
                turn = info.get("turn")
                st = status_of(info)
                if agent_spec(self._agent_kinds[tid])["screen"] == "full":
                    st = self._screen_status(tid, info, commit=True, settle=settle)
                    if st is None:  # 제목은 막힘인데 메뉴가 아직 안 그려졌다: 잠깐 뒤 한 번 더
                        self._later(SCREEN_SETTLE, lambda: self.refresh(tid, name=name, settle=True))
                        self._detected = None
                        return
                    turn = self._screen_turns.get(tid)
                    plan_st, plan_mode = None, False
                elif agent_spec(self._agent_kinds[tid]).get("card_status"):
                    plan_st, plan_mode = self._card_state(tid, info, commit=True), False
                    if plan_st is None and st.get("state") == "blocked" and not settle:
                        # hc는 막힘인데 상자가 아직 안 그려졌다(실측 Amp: blocked 직후 한 장면): 잠깐 뒤 한 번 더 본다.
                        # 바로 알리면 "Input needed" 알림 뒤 카드 알림이 한 번 더 간다
                        self._later(SCREEN_SETTLE, lambda: self.refresh(tid, name=name, settle=True))
                        self._detected = None
                        return
                else:
                    plan_st, plan_mode = self._overlay_status(tid, info)
                if plan_st:
                    st = plan_st  # 계획 실행 메뉴: 끝남 대신 막힘으로(끝남 알림을 따로 보내지 않는다)
                elif plan_mode and st.get("state") == "done" and not settle:
                    # 플랜 모드 턴이 끝났는데 메뉴가 아직 안 그려졌다(맥미니는 늦게 그린다): 끝남 판정을 잠깐 미룬다
                    self._later(CODEX_PLAN_SETTLE, lambda: self.refresh(tid, name=name, settle=True))
                    self._detected = None
                    return
                st = self._group_status(tid, st)
                if event_state == "done" and st.get("state") not in ("done", "blocked"):
                    self.tracker.observe(tid, {"state": "done"}, turn=turn, name=name)
                self.tracker.observe(tid, st, turn=turn, name=name, initial=initial)
            elif event_state == "done":
                self.tracker.observe(tid, {"state": "done"}, name=name)
            self._detected = None
        self._flush()

    def exited(self, tid, exit_code=None, detected=None):
        with self._refresh_lock:
            self._detected = detected if detected is not None else self.clock()
            if tid in self.tracker.known_claude():
                if exit_code is None:
                    try:
                        info = self.hc.get(tid)
                        if isinstance(info.get("exit_code"), int):
                            exit_code = info["exit_code"]
                    except (HcError, AttributeError):
                        pass
                self.tracker.exited(tid, exit_code=exit_code)
            self.tracker.forget(tid)
            self._detected = None
        self._flush()

    def poll(self, initial=False):
        self.hooks.prune()
        for tid, reason in self.hooks.bg_poll():
            log.info("훅 백그라운드 작업 끝 %s (%s)", tid, reason)
            self._hook_observe(tid)
        for tid in self.hooks.dead_sessions():
            self._hook_end(tid, "process_gone")
        try:
            terms = self.hc.ls()
        except HcError as e:
            log.warning("hc ls 실패: %s", e)
            return
        live = set()
        for t in terms:
            tid = t.get("address")
            if not isinstance(tid, str) or not ID_RE.match(tid):
                continue
            if t.get("state") not in (None, "live"):
                continue
            live.add(tid)
            if self.hooks.has(tid):
                continue  # 훅 세션은 이벤트로만 판정한다
            self.refresh(tid, initial=initial, name=t.get("name"))
        for tid in self.tracker.known() - live:
            self.tracker.forget(tid)
        for tid in set(self._agent_kinds) - live:
            self._agent_kinds.pop(tid, None)
            self._screen_state.pop(tid, None)
            self._screen_group.pop(tid, None)
            self._status_group.pop(tid, None)
            self._screen_turns.pop(tid, None)
            self._card_states.pop(tid, None)
        for tid in self.tracker.known_claude() - live:
            self.exited(tid)
        self.sync_live_activity()  # 사라진 터미널로 막힘 수가 줄었을 수 있다

    def check_reminders(self):
        """막힘이 계속된 터미널에 재알림. 카드는 그때 화면을 다시 읽어 새로 만든다."""
        due = self.reminders.due()
        if not due:
            return
        with self._refresh_lock:
            for tid, key, n, name in due:
                self._detected = self.clock()
                try:
                    info = self.hc.get(tid)
                except HcError as e:
                    log.warning("다시 알림 %s: hc get 실패: %s", tid, e)
                    continue
                info = self.effective_info(tid, info)
                st = status_of(info)
                if (st.get("state"), st.get("msg")) != key:
                    continue  # 그 사이 풀렸거나 바뀌었다: 다음 폴링이 판정한다
                self._agent_kinds[tid] = agent_kind(info)
                payload = build_payload(tid, info.get("name") or name, "blocked", st,
                                        prompt=self._prompt_for_push(tid))
                payload["reminder"] = n
                alert = payload["aps"]["alert"]
                alert["subtitle"] = "Reminder · " + alert["subtitle"]
                alert["subtitle-loc-key"] = alert["subtitle-loc-key"].replace("push.subtitle.", "push.subtitle.reminder.", 1)
                log.info("다시 알림 %s %d번째", tid, n)
                self._notify(payload)
            self._detected = None
        self._flush()

    def handle_event_line(self, line):
        t0 = self.clock()
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if not isinstance(ev, dict) or ev.get("method") != "event":
            return
        p = ev.get("params") or {}
        tid = p.get("terminal")
        if not isinstance(tid, str) or not ID_RE.match(tid):
            return
        typ = p.get("type")
        data = p.get("data") if isinstance(p.get("data"), dict) else {}
        if typ == "title":
            # hc status가 없는 에이전트는 제목(✋/✦/◇)이 바뀔 때 화면을 본다. 처음 보는 터미널은 한 번 판별한다.
            kind = self._agent_kinds.get(tid, "?")
            if kind == "?" or agent_spec(kind)["screen"] == "full":
                self.refresh(tid, detected=t0)
        elif typ in ("status", "turn"):
            st = data.get("status") if isinstance(data.get("status"), dict) else {}
            ev_state = st.get("state") or data.get("state")
            self.refresh(tid, event_state=ev_state, detected=t0)
        elif typ in ("finished", "removed"):
            code = data.get("exit_code")
            self.exited(tid, exit_code=code if isinstance(code, int) and not isinstance(code, bool) else None,
                        detected=t0)

    # --- 감시 스레드
    def events_loop(self, popen=None):
        popen = popen or subprocess.Popen
        backoff = 1
        while not self.stop.is_set():
            if not self.hc.hc_enabled():  # hc 없는 설치: 경고는 hc_enabled가 한 번만 남긴다
                self.stop.wait(EVENTS_MAX_BACKOFF)
                continue
            started = time.time()
            try:
                proc = popen(self.hc.events_argv(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, text=True, bufsize=1, shell=False,
                             **subprocess_kwargs(text=True))
                log.info("hc events 연결")
                for line in proc.stdout:
                    if self.stop.is_set():
                        break
                    try:
                        self.handle_event_line(line)
                    except Exception:  # noqa: BLE001
                        log.exception("이벤트 처리 오류")
                proc.kill()
                proc.wait(timeout=5)
            except Exception as e:  # noqa: BLE001
                log.warning("hc events 오류: %s", e)
            if time.time() - started > 60:
                backoff = 1
            log.info("hc events 끊김, %d초 뒤 재연결", backoff)
            self.stop.wait(backoff)
            backoff = min(backoff * 2, EVENTS_MAX_BACKOFF)

    def screen_poll(self):
        """hc status가 없는 에이전트("full")와 상태 이벤트 없이 상자가 뜨는 에이전트(overlay poll) 터미널만
        화면으로 다시 판정한다(제목 이벤트를 놓치거나 working 중에 상자가 떠도 잡히게)."""
        for tid, kind in list(self._agent_kinds.items()):
            if self.hooks.has(tid):
                continue  # 훅 세션(OpenCode 플러그인 등)은 화면이 없다: 이벤트로만 판정한다
            spec = agent_spec(kind) if kind else None
            if spec and (spec["screen"] == "full" or (spec.get("overlay") or {}).get("poll")):
                self.refresh(tid)

    def screen_poll_loop(self):
        while not self.stop.wait(SCREEN_POLL_INTERVAL):
            try:
                self.screen_poll()
            except Exception:  # noqa: BLE001
                log.exception("화면 판정 오류")

    def update_busy(self):
        """자동 업데이트를 미룰까: 승인·질문을 기다리는 터미널이나 붙잡힌 훅 요청이 있다."""
        with self.tracker.lock:
            quiet = set(self.tracker.suggest)
        if any(tid not in quiet for tid, _, _ in self.tracker.blocked_items()):
            return True
        with self.hooks.lock:
            return any(h.state == "waiting" for s in self.hooks.sessions.values() for h in s["holds"])

    def poll_loop(self):
        while not self.stop.wait(POLL_INTERVAL):
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                log.exception("폴링 오류")
            try:
                self.check_reminders()
            except Exception:  # noqa: BLE001
                log.exception("다시 알림 오류")
            try:
                self.acp.reap()
            except Exception:  # noqa: BLE001
                log.exception("acp 정리 오류")

    # --- 훅 세션
    def hook_event(self, agent, body, alive=lambda: True):
        """POST /hook/<agent> 한 건. 반환: 응답 JSON(dict), None(빈 본문), HOOK_NO_REPLY(이미 끊김)."""
        if agent not in HOOK_AGENTS:
            raise ApiError(404, "no_route")
        if agent == "agy":  # camelCase 본문을 Claude 훅 모양으로(FOREIGN_HOOK_KEYS의 hookEventName도 이 변환이 없앤다)
            body = agy_hook_body(body)
            if body is None:
                return None
            if not body:
                raise ApiError(400, "bad_hook")
        if any(k in body for k in FOREIGN_HOOK_KEYS):
            return None  # Claude 훅을 빌려 부르는 다른 에이전트(Grok 등): 등록·붙잡기 없이 넘긴다
        ev = body.get("hook_event_name")
        tid = hook_session_tid(body.get("session_id"))
        if not isinstance(ev, str) or tid is None or not ID_RE.match(tid):
            raise ApiError(400, "bad_hook")
        if ev not in HOOK_EVENTS:
            return None  # 우리가 등록하지 않은 이벤트: 세션을 만들지 않는다
        acp_owned = agent != "agy" and self.acp.target(tid) is not None
        if acp_owned and (ev == "SessionEnd" or (self.acp.manages(tid) and ev != "PermissionRequest"
                                                and ev != "PreToolUse")):
            # ACP로 연 세션(Qwen·OpenCode는 ACP 자식 안에서도 훅·플러그인이 돈다): 상태(작업 중·끝남)와 목록은 ACP가
            # 정한다. 프로세스를 끌 때 오는 SessionEnd로 목록에서 지우지 않고, 턴 중 UserPromptSubmit·Stop이 턴 수·끝남
            # 알림을 바꾸지 않게 넘긴다. 도구 승인 훅은 아래에서 {}로 넘긴다.
            return None
        if acp_owned and self.acp.manages(tid):
            return {}  # 도구 승인은 session/request_permission이 묻는다(opencode-local은 훅 이름이 opencode라 여기서)
        if ev in HOOK_TOOL_DONE_EVENTS:
            # 모든 도구마다 온다: 세션을 만들거나 건드리지 않고, 붙잡힌 같은 요청이 있을 때만 푼다. 출력은 없다.
            if agent == "claude" and self.hooks.release_tool(tid, body.get("tool_name"), body.get("tool_input")):
                log.info("훅 붙잡기 풀림 %s (%s %s: PC에서 답함)", tid, ev, body.get("tool_name"))
                self._hook_observe(tid)
            # 서브에이전트(agent_id)의 도구는 메인 턴의 활동이 아니다(백그라운드로 돌 수 있다)
            if agent == "claude" and not body.get("agent_id") and self.hooks.has(tid) and \
                    self.hooks.post_tool(tid, body.get("tool_name"), body.get("tool_input")):
                log.info("훅 새 활동 %s (%s): 다음 단계 카드 내림·진행 중", tid, body.get("tool_name"))
                self._hook_observe(tid)
            return None
        if self.hooks.has(tid) and self.hooks.get(tid)["agent"] != agent:
            raise ApiError(409, "agent_mismatch")
        if ev == "SessionEnd":
            if self.hooks.has(tid):
                self._hook_end(tid, body.get("reason"))
            return None
        new = self.hooks.touch(tid, agent, body, self.home)
        if new:
            self._hook_observe(tid)  # 기준선(idle): 알림 없음
        if ev in ("UserPromptSubmit", "Stop") and self.hooks.release(tid):
            # 붙잡힌 권한 요청이 남아 있는데 턴이 끝났거나 새 프롬프트가 왔다: PC(데스크톱 앱 등)에서 먼저 답해
            # 훅 프로세스가 살아 있는 채로 풀린 것이다. 막힘으로 남기지 않는다(PermissionRequest·PreToolUse로는
            # 풀지 않는다: 병렬 도구 요청이 줄 서 있을 수 있다).
            log.info("훅 붙잡기 풀림 %s (%s: PC에서 답함)", tid, ev)
        if ev == "UserPromptSubmit":
            # PC에서 새 프롬프트: 지난 Stop의 대기자(hook-wait)는 끝낸다. 그 프로세스가 아직 깨우기로 듣는지 모르니
            # 거기에 주지 않고, 이번 턴의 Stop이 새 대기자를 띄우면 그때 전달한다.
            self.hooks.end_waiter(tid, "new_turn")
            self.hooks.clear_ask(tid)
            self.hooks.set_base(tid, "working")
            if hook_prompt_is_user(body.get("prompt")):
                self.tracker.arm_done(tid)  # 사용자 말: 이 말 뒤 첫 끝남을 알린다(자동으로 깨운 프롬프트는 알리지 않는다)
            self._hook_observe(tid)
            return None
        if ev == "Stop":
            # 턴 하나가 끝났다. UserPromptSubmit 없이 Stop만 연달아 와도(Codex, 자동으로 깨어난 Claude 턴) 턴 id
            # (turn_id, Claude는 prompt_id)가 바뀌었으면 새 턴으로 보고 working을 먼저 넣는다. 사용자 말이 없던 턴이라
            # 끝남 알림은 HOOK_DONE_GATE_AGENTS면 Tracker가 막는다(arm_done을 하지 않는다). 같은 턴의 Stop이 또 오면
            # (다른 Stop 훅이 막아 이어 간 경우) Tracker가 같은 관측으로 무시한다.
            if self.hooks.new_stop(tid, body.get("turn_id") or body.get("prompt_id")):
                self.hooks.set_base(tid, "working")
                self._hook_observe(tid)
            # 남은 백그라운드 작업이 있으면 done 대신 working으로 보이고 끝남 알림도 작업이 끝날 때로 미룬다
            bg = hook_bg_tasks(body) if agent == "claude" else None
            self.hooks.set_bg(tid, bg, body.get(HOOK_PPID_KEY))
            self.hooks.end_turn_ask(tid)
            if bg:
                log.info("훅 턴 끝, 백그라운드 작업 남음 %s: %s", tid, ",".join(sorted(bg))[:200])
            self.hooks.set_base(tid, "done", new_turn=True)
            self._hook_observe(tid)
            return None
        if ev == "SessionStart":
            # 새로 띄웠거나 이어 열었다(압축·clear는 같은 프로세스): 지난 프로세스의 백그라운드 작업은 없다
            if body.get("source") in ("startup", "resume"):
                bg, ask = self.hooks.clear_bg(tid), self.hooks.clear_ask(tid)
                if bg or ask:
                    log.info("훅 백그라운드 작업·다음 단계 카드 거둠 %s (세션 다시 시작)", tid)
                    self._hook_observe(tid)
            return None
        tool = body.get("tool_name")
        if ev in ("PermissionRequest", "PreToolUse") and agent != "agy" and self.acp.manages(tid):
            # ACP로 연 세션: 도구 승인은 session/request_permission이 묻는다. 훅까지 붙잡으면 카드가 두 번 뜬다.
            return {}
        if ev == "PermissionRequest":
            if tool in HOOK_HOLD_TOOLS:
                return {}  # 질문·계획은 PreToolUse가 붙잡는다
            if agent == "qwen" and tool in QWEN_HOOK_INTERACTIVE:
                return {}  # allow를 줘도 Qwen이 대화상자를 띄운다: 터미널에서 답한다
            return self._hook_hold(tid, hook_permission_hold(agent, body), alive)
        if ev == "PreToolUse":
            hold = None
            if agent == "agy":
                if tool not in AGY_HOLD_TOOLS or self.acp.manages(tid):
                    return None  # 출력 없음 = 허용(`{}`는 거부다). ACP 세션의 승인은 session/request_permission이 묻는다
                res = self._hook_hold(tid, hook_permission_hold(agent, body), alive)
                return res if res != {} else {"decision": "ask"}  # 붙잡지 못했다: agy의 평소 승인 흐름
            if agent == "claude" and tool == "AskUserQuestion":
                hold = hook_question_hold(agent, body)
            elif agent == "claude" and tool == "ExitPlanMode":
                hold = hook_plan_hold(agent, body)
            if hold is None:
                return {}
            return self._hook_hold(tid, hold, alive)
        return None

    def hook_wait(self, agent, body, alive=lambda: True, write=None):
        """POST /hook/<agent>/wait: Stop 훅 asyncRewake의 hook-wait가 폰 글을 기다린다.
        반환: {"text"}는 write로 이미 썼으면 HOOK_WRITTEN, {"end": 이유}, {"again": true}(붙잡기 상한), HOOK_NO_REPLY.
        글은 세션이 일하는 중이 아닐 때만 준다. 응답 쓰기가 성공해야 전달 확정이고, 실패·끊김이면 줄 맨 앞으로 되돌린다."""
        if agent not in HOOK_AGENTS:
            raise ApiError(404, "no_route")
        if agent not in HOOK_WAKE_AGENTS:
            return {"end": "unsupported"}
        if any(k in body for k in FOREIGN_HOOK_KEYS):
            return {"end": "foreign"}
        tid = hook_session_tid(body.get("session_id"))
        if tid is None or not ID_RE.match(tid):
            raise ApiError(400, "bad_hook")
        if self.hooks.has(tid) and self.hooks.get(tid)["agent"] != agent:
            raise ApiError(409, "agent_mismatch")
        if self.acp.manages(tid):
            return {"end": "acp"}  # 폰 글은 ACP session/prompt로 간다: 깨우기 대기자는 필요 없다
        if self.hooks.touch(tid, agent, body, self.home):
            self._hook_observe(tid)  # 서버가 다시 뜬 뒤 처음 보는 세션: 기준선(idle)
        w = self.hooks.attach_waiter(tid, hook_wait_stamp(body))
        if w is None:
            log.info("hook-wait 거절 %s: 더 최근 Stop의 대기자가 있다", tid)
            return {"end": "superseded"}
        end = self.hook_clock() + self.hook_wait_sec
        try:
            while True:
                w.event.clear()
                if w.end:
                    return {"end": w.end}
                if not alive():
                    return HOOK_NO_REPLY
                item = self.hooks.take(tid, w)
                if item is not None:
                    return self._hook_deliver(tid, item, alive, write)
                if self.hook_clock() >= end:
                    return {"again": True}
                w.event.wait(HOOK_POLL)
        finally:
            self.hooks.detach_waiter(tid, w)

    def _hook_deliver(self, tid, item, alive, write):
        res = {"text": item["text"]}
        if write is None:  # 직접 부른 경우(테스트): 반환이 곧 전달
            ok = True
        elif not alive():
            ok = False
        else:
            try:
                write(res)
                ok = True
            except (OSError, ValueError):
                ok = False
        if not ok:
            self.hooks.requeue(tid, item)
            log.info("폰 글 전달 실패 %s: 다시 줄에 넣음", tid)
            return HOOK_NO_REPLY
        item["done"].set()
        self.hooks.clear_ask(tid)
        # 세션이 깨어나 이 글로 턴을 시작한다(UserPromptSubmit이 오지 않을 수 있다): 다음 Stop까지 작업 중.
        # 폰에서 보낸 글은 사용자 말이다: 이 턴의 끝남을 알린다.
        self.hooks.set_base(tid, "working")
        self.tracker.arm_done(tid)
        self._hook_observe(tid)
        log.info("폰 글 전달 %s (%d자)", tid, len(item["text"]))
        return res if write is None else HOOK_WRITTEN

    def _hook_observe(self, tid):
        """훅 세션의 지금 상태를 Tracker에 넣는다(막힘·끝남 알림, 재알림 일정)."""
        with self._refresh_lock:
            self._detected = self.clock()
            try:
                info = self.hooks.get(tid)
            except HcError:
                info = None
            if info is not None:
                if info["agent"] == "claude":
                    self.tracker.mark_claude(tid, info["name"])
                if info["agent"] in HOOK_DONE_GATE_AGENTS:
                    self.tracker.gate_done(tid)
                self.tracker.set_suggest(tid, self.hooks.ask_card(tid) is not None)
                self._agent_kinds[tid] = info["agent"]
                self.tracker.observe(tid, info["status"], turn=info["turn"], name=info["name"])
            self._detected = None
        self._flush()

    def _hook_end(self, tid, reason):
        """SessionEnd: 세션을 지우고, 붙잡힌 요청은 풀고, Claude가 끝난 것이면(/clear·/resume 제외) 종료 알림."""
        s = self.hooks.remove(tid)
        with self._refresh_lock:
            self._detected = self.clock()
            if reason not in ("clear", "resume") and tid in self.tracker.known_claude():
                self.tracker.exited(tid, name=(s or {}).get("name"))
            self.tracker.forget(tid)
            with self.tracker.lock:
                self.tracker.claude_seen.pop(tid, None)
            self._agent_kinds.pop(tid, None)
            self._detected = None
        self._flush()
        log.info("훅 세션 끝 %s (%s)", tid, reason)

    def _hook_push_reachable(self):
        """알림을 보낼 수 있는 등록 기기가 한 대라도 있는가. 없으면 붙잡아 봐야 PC만 최대 9분 기다린다."""
        can = getattr(self.pusher, "can_reach", None)
        for d in self.devices.list():
            try:
                if can is None or can(d):
                    return True
            except Exception:  # noqa: BLE001 - 판정 오류면 붙잡는 쪽(지금까지 동작)으로
                log.exception("알림 가능 판정 오류")
                return True
        return False

    def _hook_hold(self, tid, hold, alive):
        """폰 답·연결 끊김·시간 초과 중 먼저 오는 것까지 이 요청(스레드)을 붙잡는다.
        알림 받을 기기가 없으면 붙잡지 않고 바로 {}(터미널 대화상자)."""
        if not self._hook_push_reachable():
            log.info("훅 붙잡지 않음 %s %s: 알림 받을 기기 없음", tid, hold.event_name)
            return {}
        if self.hooks.add_hold(tid, hold):
            self._hook_observe(tid)
        log.info("훅 붙잡기 %s %s %s", tid, hold.event_name, hold.tool_name)
        end = self.hook_clock() + self.hook_hold_sec
        while not hold.event.wait(HOOK_POLL):
            if not alive():
                if self.hooks.finish(hold, "gone"):
                    break
            elif self.hook_clock() >= end:
                if self.hooks.finish(hold, "expired"):
                    break
        if hold.state == "expired":
            # 결정 없이 돌려준다 → 터미널 대화상자. 막힘은 그대로 두고(PC에서 답해야 한다) 폰 답은 needs_pc.
            log.info("훅 붙잡기 시간 초과 %s", tid)
            if self.hooks.queued(tid) > 1:  # 뒤에 기다리는 요청이 있으면 그것을 지금 카드로
                self.hooks.pop_hold(tid, hold)
                self._hook_observe(tid)
            return {}
        self.hooks.pop_hold(tid, hold)
        self._hook_observe(tid)
        if hold.state == "gone":
            log.info("훅 연결 끊김 %s (PC에서 답함)", tid)
            return HOOK_NO_REPLY
        return hold.result

    def _hook_active(self, tid, pid=None):
        """답할 붙잡기와 카드. guard: 없으면 not_blocked/prompt_changed, 시간 초과면 needs_pc, 카드 id가 다르면 prompt_changed."""
        hold = self.hooks.active(tid)
        if hold is None or hold.state == "gone":
            if pid is not None:
                raise ApiError(409, "prompt_changed", prompt=None)
            raise ApiError(409, "not_blocked")
        if hold.state == "expired":
            raise ApiError(409, "needs_pc")
        p = hold.prompt()
        if pid is not None and (p is None or p["id"] != pid):
            raise ApiError(409, "prompt_changed", prompt=p)
        return hold, p

    def _hook_decide(self, tid, hold, result):
        if not self.hooks.finish(hold, "decided", result):
            raise ApiError(409, "not_blocked")  # 그사이 PC에서 답했거나 시간이 지났다
        if hold.acp and result.get("reason") == "no_allow_once":
            raise ApiError(409, "no_allow_once")  # 거절을 확정한 뒤 카드와 알림 양쪽에 알린다
        if isinstance(result.get("decision"), str):  # agy
            log.info("훅 답 %s %s", tid, result["decision"])
        else:
            log.info("훅 답 %s %s", tid, result["hookSpecificOutput"].get("permissionDecision")
                     or result["hookSpecificOutput"]["decision"]["behavior"])

    def hook_api_answer(self, tid, body):
        """잠금화면 버튼(허락·계속 허용·거절). 키 대신 훅 결정으로 답한다."""
        action = body.get("action")
        pid = body.get("prompt_id")
        if pid is not None and (not isinstance(pid, str) or not PROMPT_ID_RE.match(pid)):
            raise ApiError(400, "bad_prompt_id")
        if pid is None and action == "always":
            raise ApiError(400, "needs_prompt_id")
        expect = body.get("expect_msg")
        if expect is not None and not isinstance(expect, str):
            raise ApiError(400, "bad_expect_msg")
        with self.term_lock(tid):
            hold, p = self._hook_active(tid, pid)
            msg = hold.status.get("msg")
            if expect is not None and expect != msg:
                raise ApiError(409, "changed", msg=msg)
            if action == "reject":
                result = hold.deny()
            elif hold.kind == "question":
                raise ApiError(409, "needs_manual", prompt=p)
            elif action == "always":
                if not hold.always_perms or (hold.agent not in HOOK_ALWAYS_AGENTS and not hold.acp):
                    raise ApiError(409, "no_always", prompt=p)
                result = hold.allow(perms=hold.always_perms)
            elif hold.kind == "plan":
                result = hold.allow(updated_input=hold.tool_input)
            else:
                result = hold.allow()
            self._hook_decide(tid, hold, result)
        return {"ok": True, "keys": [], "decision": "deny" if action == "reject" else "allow"}

    def hook_prompt_answer(self, tid, pid, oi, ois, text):
        """카드 답(선택지·복수 선택·자유 입력). 검사는 api_prompt_answer가 이미 했다."""
        if self.hooks.active(tid) is None and self.hooks.ask_card(tid) is not None:
            return self._hook_ask_answer(tid, pid, oi, ois, text)
        with self.term_lock(tid):
            hold, p = self._hook_active(tid, pid)
            n = len(p["options"])
            free = p.get("free_text_index")
            if text is not None:
                if free is None or p["multi_select"]:
                    raise ApiError(400, "no_free_text")
                if "\n" in text or "\t" in text:
                    raise ApiError(400, "bad_text")
            elif ois is not None:
                if not p["multi_select"]:
                    raise ApiError(400, "not_multi_select")
                if not ois or any(not 0 <= i < n for i in ois):
                    raise ApiError(400, "bad_option")
            else:
                if not 0 <= oi < n:
                    raise ApiError(400, "bad_option")
                if p["multi_select"]:
                    raise ApiError(400, "use_option_indices")
                if oi == free:
                    raise ApiError(400, "needs_text")
            if hold.kind == "question":
                if text is not None:
                    value = text
                elif ois is not None:
                    value = ", ".join(p["options"][i]["label"] for i in sorted(set(ois)))
                else:
                    value = p["options"][oi]["label"]
                if not self.hooks.advance_question(hold, p["question"], value):
                    log.info("훅 질문 %s %d/%d", tid, hold.qi, len(hold.prompts))
                    return {"ok": True}
                result = hold.allow(updated_input=dict(hold.tool_input, answers=dict(hold.answers)))
            elif hold.kind == "plan":
                if text is not None:
                    result = hold.deny(text)  # "Tell Claude what to change": 계획을 고치라는 말로 돌려준다
                elif oi == 0:
                    result = hold.allow(updated_input=hold.tool_input)
                else:
                    result = hold.deny()
            else:
                if text is not None:
                    raise ApiError(400, "no_free_text")
                if oi == p.get("reject_index"):
                    result = hold.deny()
                elif oi == p.get("always_index"):
                    if not hold.always_perms or (hold.agent not in HOOK_ALWAYS_AGENTS and not hold.acp):
                        raise ApiError(409, "no_always", prompt=p)
                    result = hold.allow(perms=hold.always_perms)
                else:
                    result = hold.allow()
            self._hook_decide(tid, hold, result)
        return {"ok": True}

    def _hook_ask_answer(self, tid, pid, oi, ois, text):
        """다음 단계 카드 답: 고른 라벨이나 친 글을 폰 글로 보낸다(전달되면 카드가 내려간다)."""
        p = self.hooks.current_prompt(tid)
        if p is None:
            raise ApiError(409, "unsupported")  # 글을 보낼 수 없는 세션: PC에서 답한다
        if p["id"] != pid:
            raise ApiError(409, "prompt_changed", prompt=p)
        free = p["free_text_index"]
        if text is not None:
            value = text
        elif ois is not None:
            raise ApiError(400, "not_multi_select")
        elif not 0 <= oi < len(p["options"]):
            raise ApiError(400, "bad_option")
        elif oi == free:
            raise ApiError(400, "needs_text")
        else:
            value = p["options"][oi]["label"]
        self._hook_send(tid, value)
        log.info("다음 단계 카드 답 %s", tid)
        return {"ok": True}

    def _hook_record(self, tid):
        """훅 세션 기록: (session_id, 경로, OpenCode SQLite인지). 경로는 쓸 때마다 다시 검사한다."""
        sid, path = self.hooks.transcript(tid)
        try:
            agent = self.hooks.get(tid)["agent"]
        except HcError:
            return sid, None, False
        if agent in HOOK_OPENCODE_AGENTS:
            return sid, hook_opencode_db(path, self.home), True
        tp = hook_transcript_path(path, self.home)
        if tp is None and agent == "agy":
            tp = agy_transcript_path(sid, self.home)
        elif tp is None:
            tp = self.acp.transcript_path(tid)  # ACP로 연 Claude Code·Codex(훅이 transcript_path를 주지 않았다)
        return sid, tp, False

    def _hook_preview(self, tid):
        sid, path, sqlite = self._hook_record(tid)
        if not path:
            return None
        return opencode_preview(path, sid) if sqlite else preview_for_path(path)

    # --- API
    def term_lock(self, tid):
        """터미널별 잠금: 화면 재확인부터 키 전송 끝까지 한 요청만."""
        with self._term_locks_guard:
            lk = self._term_locks.get(tid)
            if lk is None:
                lk = self._term_locks[tid] = threading.Lock()
            return lk

    def require_terminal(self, tid):
        if not isinstance(tid, str) or not ID_RE.match(tid):
            raise ApiError(400, "bad_id")
        if self.hooks.has(tid):
            for t in self.hooks.ls():
                if t.get("address") == tid:
                    return t
        try:
            terms = self.hc.ls()
        except HcError:
            raise ApiError(502, "hc_failed")
        for t in terms:
            if t.get("address") == tid:
                return t
        raise ApiError(404, "not_found")

    def get_info(self, tid):
        try:
            return self.hc.get(tid)
        except HcError:
            raise ApiError(502, "hc_failed")

    def require_claude(self, tid):
        """답·카드·대화 보기·키·메시지를 지원하는 에이전트(Claude Code, Codex)만. 오류 이름은 옛 앱 호환으로 not_claude."""
        self.require_terminal(tid)
        info = self.get_info(tid)
        if agent_kind(info) is None:
            raise ApiError(403, "not_claude")
        return info

    def api_terminals(self):
        terms, hc_error = self.hc.ls_soft()  # hc가 실패해도 훅·ACP 세션은 돌려준다(hc는 선택 사항)
        out = []
        for t in terms:
            tid = t.get("address")
            if not isinstance(tid, str) or not ID_RE.match(tid):
                continue
            item = {"id": tid, "name": t.get("name"), "cwd": live_cwd(t), "agent": t.get("agent"),
                    "state": t.get("state"), "status": None, "status_ms": None, "title": None,
                    "claude": agent_kind(t) is not None, "agent_kind": agent_kind(t), "preview": None,
                    "blocked_since": None}
            if t.get("pinned") is True:
                item["pinned"] = True  # 데스크톱 앱 사이드바에서 고정한 세션
            try:
                info = self.hc.get(tid)
            except HcError:
                info = None
            if isinstance(info, dict):
                info = self.effective_info(tid, info)
                for k in ("name", "agent", "state"):
                    if info.get(k) is not None:
                        item[k] = info.get(k)
                item["cwd"] = live_cwd(info) or item["cwd"]
                item["status"] = info.get("status") if isinstance(info.get("status"), dict) else None
                item["status_ms"] = info.get("status_ms")
                item["title"] = info.get("title")
                # "claude"는 앱이 대화 보기·막힘 구역을 켜는 기준이라 Codex도 true(옛 앱이 그대로 Codex를 지원한다).
                item["agent_kind"] = agent_kind(info)
                item["claude"] = item["agent_kind"] is not None
                if item["claude"]:
                    item["preview"] = (self._hook_preview(tid) if self.hooks.has(tid)
                                       else terminal_preview(info, self.home, self.runner))
            if self.hooks.has(tid):
                item["caps"] = ["send"] if self._hook_can_send(tid) else []
                if self.acp.busy(tid):
                    item["caps"].append("cancel")  # 폰 멈춤 버튼: ACP 턴(agy·Claude Code·Codex)이 진행 중일 때만
            else:
                item["caps"] = list(HOOK_CAPS)
            out.append(item)
        since = self.blocked_since.update(
            {i["id"]: (i["status"] or {}).get("state") == "blocked" for i in out})
        for i in out:
            i["blocked_since"] = since.get(i["id"])
            i["branch"] = self.branches.get(i.get("cwd"))
            i["cwd_rel"] = self.cwd_rel(i.get("cwd"))
        res = {"terminals": out}
        if hc_error:
            res["hc_error"] = hc_error
        return res

    def api_desktop_session(self, local_id):
        """GET /api/desktop-sessions/<local_…>: 데스크톱 앱 답의 세션 링크([제목](#local_<uuid>)) → 지금 목록의 터미널 id.
        {"terminal": "h…", "name": 목록 이름} 또는 그 세션이 목록에 없으면(보관·종료·모르는 id) {"terminal": null}. 앱 파일은 읽기만 한다."""
        if not isinstance(local_id, str) or not DESKTOP_LOCAL_RE.match(local_id):
            raise ApiError(400, "bad_id")
        titles = getattr(self.hooks, "titles", None)
        if titles is None:
            return {"terminal": None}
        try:
            live = {t.get("address"): t.get("name") for t in self.hc.ls_soft()[0]}
        except HcError:
            raise ApiError(502, "hc_failed")
        for fresh in (False, True):
            ids = titles.cli_ids(local_id, fresh=fresh)
            for cli in ids:
                tid = hook_session_tid(cli)
                if tid in live:
                    return {"terminal": tid, "name": live[tid] if isinstance(live[tid], str) else None}
            if ids:
                break  # 파일은 찾았는데 세션이 목록에 없다: 다시 훑어도 같다
        return {"terminal": None}

    def _read_screen(self, tid, n):
        try:
            r = self.hc.read(tid, n)
        except HcError:
            raise ApiError(502, "hc_failed")
        text = r.get("text", "")
        return {"text": text, "complete": r.get("complete"),
                "hash": hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]}

    def api_screen(self, tid, lines, since=None, wait=None):
        self.require_terminal(tid)
        try:
            n = int(lines) if lines not in (None, "") else 0
        except ValueError:
            raise ApiError(400, "bad_lines")
        if not 0 <= n <= 300:
            raise ApiError(400, "bad_lines")
        try:
            w = float(wait) if wait not in (None, "") else 0.0
        except ValueError:
            raise ApiError(400, "bad_wait")
        if not 0 <= w <= SCREEN_WAIT_MAX:
            raise ApiError(400, "bad_wait")
        res = self._read_screen(tid, n)
        if not since or res["hash"] != since:
            return res
        if w <= 0:
            return {"unchanged": True, "hash": since}
        # since와 같다: 바뀔 때까지 기다린다. 스레드 하나를 잡으므로 동시 수를 제한한다.
        with self._screen_wait_lock:
            if self._screen_waiters >= SCREEN_WAIT_SLOTS:
                return {"unchanged": True, "hash": since, "busy": True}
            self._screen_waiters += 1
        try:
            deadline = time.monotonic() + w
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"unchanged": True, "hash": since}
                time.sleep(min(SCREEN_WAIT_INTERVAL, left))
                res = self._read_screen(tid, n)
                if res["hash"] != since:
                    return res
        finally:
            with self._screen_wait_lock:
                self._screen_waiters -= 1

    def api_answer(self, tid, body):
        action = body.get("action")
        if action not in ("approve", "always", "reject"):
            raise ApiError(400, "bad_action")
        if self.hooks.has(tid):
            return self.hook_api_answer(tid, body)
        pid = body.get("prompt_id")
        if pid is not None:
            if not isinstance(pid, str) or not PROMPT_ID_RE.match(pid):
                raise ApiError(400, "bad_prompt_id")
            with self.term_lock(tid):
                info = self.require_claude(tid)
                p = self._same_prompt(tid, info, pid)
                self._check_answerable(p)
                if p["kind"] not in ("approval", "plan", "confirm"):
                    raise ApiError(409, "needs_manual", prompt=p)
                if p["kind"] == "plan" and action != "reject":
                    raise ApiError(409, "needs_manual", prompt=p)  # 계획 승인은 auto mode 등 갈림길이라 앱에서
                labels = [o["label"] for o in p["options"]]
                if action == "approve":
                    # 승인 글자가 Yes가 아닌 에이전트(Gemini "Allow once")는 파서가 approve_index를 정해 둔다
                    idx = p["approve_index"] if "approve_index" in p else approve_index(labels)
                    if idx is None:
                        raise ApiError(409, "needs_manual", prompt=p)
                elif action == "always":
                    idx = p.get("always_index")
                    if idx is None:
                        raise ApiError(409, "no_always", prompt=p)
                else:
                    idx = p.get("reject_index")
                if idx is None:
                    keys = agent_spec(p.get("agent")).get("reject_keys", lambda _p: ["esc"])(p)
                    self._keys(tid, keys)
                else:
                    keys = self._do_steps(tid, answer_steps(p, option_index=idx))
            log.info("answer %s %s (카드)", tid, action)
            return {"ok": True, "keys": keys}
        if action == "always":
            raise ApiError(400, "needs_prompt_id")
        expect = body.get("expect_msg")
        if expect is not None and not isinstance(expect, str):
            raise ApiError(400, "bad_expect_msg")
        with self.term_lock(tid):
            info = self.require_claude(tid)
            keys = decide_answer(self.effective_info(tid, info), action, expect)
            spec = agent_spec(agent_kind(info))
            if action == "reject" and "reject_status_steps" in spec:
                steps = spec["reject_status_steps"](self.current_prompt(tid, info))
                if steps is not None:  # esc가 턴 전체를 멈추는 에이전트(Copilot): 거절 항목 + 문구
                    keys = self._do_steps(tid, steps)
                    log.info("answer %s %s", tid, action)
                    return {"ok": True, "keys": keys}
            if action == "reject" and "reject_status_keys" in spec:
                keys = spec["reject_status_keys"]  # esc가 거절이 아닌 에이전트(Grok: 포커스만 옮긴다)
                if callable(keys):
                    keys = keys(self.current_prompt(tid, info))  # 글자 키 메뉴(Cursor): 지금 화면 카드의 거절 키
                if not keys:
                    raise ApiError(409, "needs_manual", msg=status_of(self.effective_info(tid, info)).get("msg"))
                keys = list(keys)
            if keys == ["1"]:
                ak = agent_spec(agent_kind(info)).get("approve_keys")
                if callable(ak):
                    ak = ak(self.current_prompt(tid, info))  # 글자 키 메뉴(Cursor): 지금 화면 카드의 승인 키
                    if not ak:
                        raise ApiError(409, "needs_manual", msg=status_of(self.effective_info(tid, info)).get("msg"))
                keys = list(ak or keys)  # 숫자 키를 무시하는 승인 메뉴
            self._keys(tid, keys)
        log.info("answer %s %s", tid, action)
        return {"ok": True, "keys": keys}

    # --- 메뉴 카드
    def current_prompt(self, tid, info, styled=False):
        """styled: 앱에 보낼 카드(/prompt)면 색으로만 보이는 탭 상태를 hc attach 색 그림으로 채운다(style_tabs)."""
        info = self.effective_info(tid, info)
        if status_of(info).get("state") != "blocked":
            return None
        try:
            r = self.hc.read(tid, 0)
        except HcError:
            raise ApiError(502, "hc_failed")
        text = (r or {}).get("text", "")
        kind = agent_kind(info)
        p = self.parse_screen(text, kind, tid=tid, info=info)
        style = agent_spec(kind).get("style_tabs") if styled and p else None
        if style:
            def read():
                try:
                    return self.hc.read_styled(tid)
                except (HcError, AttributeError) as e:
                    log.info("색 화면 못 읽음 %s: %s", tid, e)
                    return ""
            style(p, text, read)
        return p

    def _same_prompt(self, tid, info, pid):
        """키를 보내기 직전에 화면을 다시 읽어 같은 카드인지(힌트가 화면 끝에 살아 있는지) 확인."""
        p = self.current_prompt(tid, info)
        if p is None or p["id"] != pid:
            raise ApiError(409, "prompt_changed", prompt=p)
        return p

    @staticmethod
    def _check_answerable(p):
        if p["kind"] == "approval" and p.get("body") is None:
            # 패널(명령 내용)을 못 읽었으면 prompt_id가 무엇을 승인하는지 보장하지 못한다
            raise ApiError(409, "needs_manual", prompt=p)

    def _do_steps(self, tid, steps):
        sent = []
        for kind, val in steps:
            if kind == "keys":
                self._keys(tid, val)
                sent += val
            elif kind == "wait":
                self._sleep(val)  # 키로 연 입력칸이 그려질 때까지(Amp 피드백 칸)
            else:
                try:
                    self.hc.send(tid, val, force=True)
                except HcError as e:
                    raise ApiError(409, "hc_refused", detail=str(e)[:200])
                sent.append("<text>")
        return sent

    def api_prompt(self, tid):
        if self.hooks.has(tid):
            return {"prompt": self.hooks.current_prompt(tid)}
        info = self.require_claude(tid)
        return {"prompt": self.current_prompt(tid, info, styled=True)}

    def api_prompt_answer(self, tid, body):
        pid = body.get("prompt_id")
        if not isinstance(pid, str) or not PROMPT_ID_RE.match(pid):
            raise ApiError(400, "bad_prompt_id")
        given = [k for k in ("option_index", "option_indices", "text") if body.get(k) is not None]
        if len(given) != 1:
            raise ApiError(400, "bad_answer")
        oi = body.get("option_index")
        ois = body.get("option_indices")
        text = body.get("text")
        if oi is not None and (not isinstance(oi, int) or isinstance(oi, bool)):
            raise ApiError(400, "bad_option")
        if ois is not None:
            if (not isinstance(ois, list) or len(ois) > 20
                    or any(not isinstance(i, int) or isinstance(i, bool) for i in ois)):
                raise ApiError(400, "bad_option")
        if text is not None:
            validate_text(text)
        if self.hooks.has(tid):
            return self.hook_prompt_answer(tid, pid, oi, ois, text)
        with self.term_lock(tid):
            info = self.require_claude(tid)
            p = self._same_prompt(tid, info, pid)
            if ois is not None and any(not 0 <= i < len(p["options"]) for i in ois):
                raise ApiError(400, "bad_option")
            self._check_answerable(p)
            steps = answer_steps(p, option_index=oi, option_indices=ois, text=text)
            self._do_steps(tid, steps)
        log.info("prompt answer %s %s %s", tid, p["kind"], given[0])
        return {"ok": True}

    # --- 대화 기록
    def api_attachment(self, tid, ref):
        """GET /api/terminals/<id>/attachment?ref=: 이 대화 기록(jsonl)에 첨부로 나온 ref만.
        → ("fd", fd, 크기, 실제 경로) 또는 ("bytes", 바이트, 이름)."""
        if not isinstance(ref, str) or not ref:
            raise ApiError(400, "bad_ref")
        if self.hooks.has(tid):
            sid, path, sqlite = self._hook_record(tid)
            if sqlite:
                path = None
        else:
            info = self.require_claude(tid)
            sid, path = find_agent_transcript(info, self.home, runner=self.runner)
            if agent_spec(agent_kind(info)).get("read"):
                path = None
        if not path:
            raise ApiError(404, "not_found")
        try:
            lines = read_regular_file(path, TRANSCRIPT_TAIL, tail=True).decode("utf-8", "replace").split("\n")
        except OSError:
            raise ApiError(404, "not_found")
        turns, _ = parse_transcript(lines, 0)
        if ref not in transcript_refs(turns):
            raise ApiError(404, "not_found")
        if ref.startswith("img:"):
            found = find_inline_image(lines, ref)
            if not found or len(found[0]) > FILE_MAX:
                raise ApiError(404, "not_found")
            return ("bytes", found[0], "image." + found[1])
        fd, size, real = open_attachment_path(ref, self.home)
        return ("fd", fd, size, real)

    def api_transcript(self, tid, limit):
        out, agent, path = self._transcript(tid, limit)
        out["context"] = self._context(tid, agent, path)
        out["status"] = self._status(tid, agent, path)
        return out

    def _status(self, tid, agent, path):
        """상태 줄 {model, model_label, cache_hit, cache_hit_avg, permission_mode, effort, (choices)} 또는 None.
        ACP 세션의 권한 모드는 연결이 아는 값이 기록보다 맞다. choices는 ACP 세션에서 웹이 고를 수 있는 모델·노력·권한
        모드(acp_choices 모양, POST /config로 바꾼다). 읽기 실패가 대화 응답을 깨지 않는다."""
        try:
            st = None
            if path and agent == "claude":
                st = claude_status(path)
            elif path and agent == "codex":
                st = codex_status(path)
            live = self.acp.live_status(tid)  # ACP 세션(새 에이전트 포함): 연결이 아는 모드·모델
            if live["mode"] or live["model"] or live["choices"]:
                st = st or {"model": None, "model_label": None, "cache_hit": None, "cache_hit_avg": None,
                            "permission_mode": None, "effort": None}
                if live["mode"]:
                    st["permission_mode"] = live["mode"]
                if live["model"] and not st.get("model_label"):
                    st["model_label"] = live["model"]
                if live["choices"]:
                    st["choices"] = live["choices"]
            return st
        except Exception:  # noqa: BLE001
            log.debug("상태 줄 읽기 실패 %s", tid, exc_info=True)
            return None

    def _context(self, tid, agent, path):
        """맥락 크기 {used,size,agent} 또는 None. 읽기 실패가 대화 응답을 깨지 않는다."""
        try:
            live = self.acp.context(tid)  # ACP 세션: 에이전트가 알린 usage_update가 파일 계산보다 맞다
            if live is not None:
                if live["agent"] in (ACP_LOCAL_AGENT, "qwen"):
                    # 로컬 모델: OpenCode는 설정에 적은 창을, Qwen은 1,000,000을 알린다(실측 0.28.3) → 설정 context
                    lc = self.acp.local_cfg()
                    if lc and lc["context"]:
                        live["size"] = lc["context"]
                return live
            if agent not in ("claude", "codex") or not path:
                return None
            return claude_context(path, self.home) if agent == "claude" else codex_context(path)
        except Exception:  # noqa: BLE001
            log.debug("맥락 크기 읽기 실패 %s", tid, exc_info=True)
            return None

    def _transcript(self, tid, limit):
        """(응답 dict, 에이전트 이름, 기록 경로)."""
        try:
            n = int(limit) if limit not in (None, "") else 50
        except ValueError:
            raise ApiError(400, "bad_limit")
        if not 1 <= n <= 200:
            raise ApiError(400, "bad_limit")
        agent = "claude"
        if self.hooks.has(tid):
            sid, path, sqlite = self._hook_record(tid)
            try:
                agent = self.hooks.get(tid)["agent"]
            except HcError:
                agent = None
            if sqlite and path:
                turns, cut = read_opencode_transcript(path, sid, n)
                return {"session_id": sid, "turns": turns, "truncated": cut}, agent, None
        else:
            info = self.require_claude(tid)
            agent = agent_kind(info)
            sid, path = find_agent_transcript(info, self.home, runner=self.runner)
            reader = agent_spec(agent).get("read")  # 기록이 jsonl이 아닌 에이전트(OpenCode SQLite)
            if reader and path:
                turns, cut = reader(path, sid, n)
                return {"session_id": sid, "turns": turns, "truncated": cut}, agent, None
        if not path:
            return {"session_id": sid, "turns": [], "truncated": False}, agent, None
        try:
            turns, cut = read_transcript(path, n)
        except OSError:
            return {"session_id": sid, "turns": [], "truncated": False}, agent, None
        return {"session_id": sid, "turns": turns, "truncated": cut}, agent, path

    # --- 폴더·새 에이전트
    def api_folders(self, rel):
        p = resolve_home_path(rel or "", self.home)
        dirs = []
        try:
            with os.scandir(p) as it:
                for e in it:
                    if e.name.startswith(".") or (p == self.home and e.name in hidden_home_dirs()):
                        continue
                    try:
                        if not e.is_dir(follow_symlinks=True):
                            continue
                        if e.is_symlink() and rel_to_home(os.path.realpath(e.path), self.home) is None:
                            continue
                    except OSError:
                        continue
                    dirs.append(e.name)
        except OSError:
            raise ApiError(400, "bad_path")
        dirs.sort(key=lambda x: x.lower())
        recent = []
        try:
            terms = self.hc.ls()
        except HcError:
            terms = []
        for t in terms:
            cwd = live_cwd(t)
            if not isinstance(cwd, str):
                continue
            r = rel_to_home(os.path.realpath(cwd), self.home)
            # 홈 자체(빈 경로)는 "최근 폴더"로 쓸모가 없다(앱에 이름 없는 줄이 생긴다).
            if r and r not in recent and os.path.isdir(os.path.join(self.home, r)):
                recent.append(r)
        return {"path": rel_to_home(p, self.home) or "", "dirs": dirs[:500], "recent": recent[:20]}

    # --- 파일 보기·첨부
    def api_files(self, rel):
        return list_home_dir(rel or "", self.home)

    def api_file_raw(self, rel):
        return open_home_file(rel or "", self.home)

    def api_upload(self, name, length, rfile):
        return save_upload(self.home, name, length, rfile)

    def cwd_rel(self, cwd):
        """터미널 cwd의 홈 기준 상대 경로(파일 보기 시작 폴더). 홈 밖·숨김이면 None, 홈이면 ""."""
        if not isinstance(cwd, str) or not cwd or not is_abs_path(cwd):
            return None
        return rel_to_home(os.path.realpath(cwd), self.home)

    def api_agents(self, body):
        role = body.get("role")
        if role is not None and role not in AGENT_ROLES:
            raise ApiError(400, "bad_role")
        agent = body.get("agent")
        res = self._start_agent(body)  # 시작에 실패하면 여기서 예외: 역할은 저장하지 않는다
        if role is not None:
            self.roles.set(role, "claude" if agent is None else agent)
        return res

    def _start_agent(self, body):
        p = resolve_home_path(body.get("path", ""), self.home)
        prompt = body.get("prompt")
        if prompt is not None:
            if prompt == "":
                prompt = None
            else:
                validate_text(prompt)
        agent = body.get("agent")
        agent_id = "claude" if agent is None else agent
        if agent_id == ACP_LOCAL_AGENT and self.acp.local_cfg() is None:
            raise ApiError(400, "unknown_agent")
        if not isinstance(agent_id, str) or (agent_id not in AGENT_BY_ID and agent_id != ACP_LOCAL_AGENT):
            raise ApiError(400, "unknown_agent")
        if self._acp_route(agent_id, prompt):
            return self._acp_start(agent_id, p, prompt)
        if agent_id != "claude":
            argv = self.agent_catalog.launch_argv(agent_id, prompt)  # 400: not_installed·prompt_unsupported
        try:
            if agent_id == "claude":
                r = (self.hc.run_claude(p, prompt, exe=self.agent_catalog.executable("claude"))
                     if IS_WINDOWS else self.hc.run_claude(p, prompt))
            else:
                r = self.hc.run_agent(p, argv)
        except HcError as e:
            if agent_id in ACP_HC_AGENTS and prompt and "timeout" not in str(e):
                # hc를 부를 수 없다(꺼짐·실행 실패): ACP로 연다. 시간 초과는 hc가 이미 띄웠을 수 있어 넘기지 않는다
                log.warning("hc 실패, ACP로 시작 (%s): %s", agent_id, str(e)[:200])
                return self._acp_start(agent_id, p, prompt)
            raise ApiError(502, "hc_failed", detail=str(e)[:200])
        addr = (r or {}).get("address")
        if not isinstance(addr, str) or not ID_RE.match(addr):
            raise ApiError(502, "hc_failed")
        log.info("새 에이전트 %s (%s)", addr, agent_id)
        return {"id": addr}

    def _acp_route(self, agent_id, prompt):
        """이 에이전트를 지금 시작하면 ACP로 여는가. agy·opencode-local은 늘, hc 경로도 있는 에이전트는 설정 acp_agents·
        hc 없음·(hc가 첫 지시를 못 받는데 지시가 있음)일 때. 그 밖(amp)은 hc."""
        if agent_id in ("agy", ACP_LOCAL_AGENT):
            return True
        if agent_id not in ACP_HC_AGENTS:
            return False
        if agent_id in self._acp_config() or not self._hc_available():
            return True
        return bool(prompt) and agent_id != "claude" and not AGENT_BY_ID[agent_id][3]

    def _acp_config(self):
        """설정 acp_agents(예 ["claude","codex"]): hc가 있어도 ACP로 여는 에이전트."""
        v = self.cfg.get("acp_agents")
        return [a for a in v if a in ACP_HC_AGENTS] if isinstance(v, list) else []

    def _hc_available(self):
        """hc로 새 터미널을 띄울 수 있는가(MultiBackend: hc_path 실행 가능). hc_enabled가 없는 가짜 hc는 있다고 본다."""
        check = getattr(self.hc, "hc_enabled", None)
        return True if check is None else bool(check())

    def _acp_start(self, agent, path, prompt):
        """ACP로 새 세션(agy·Claude Code·Codex·Gemini·Copilot·Cursor·OpenCode·Qwen·Grok·opencode-local). ACP는 첫 지시가
        있어야 턴을 시작한다(지시가 없으면 어댑터 설치도 시작하지 않는다)."""
        if not prompt:
            raise ApiError(400, "prompt_required")
        launch = self.acp.launch(agent)  # 400: not_installed·installing
        tid = self.acp.start(agent, launch, path, prompt)
        log.info("새 에이전트 %s (%s, acp)", tid, agent)
        return {"id": tid}

    def api_agent_catalog(self):
        """에이전트 목록 + 구독 한도(이미 캐시된 값만: 외부 명령·네트워크를 부르지 않는다) + 역할별 마지막 에이전트."""
        subs = usage_subscriptions_cached()
        warm_subscriptions()  # 캐시가 비었거나 낡았으면 뒤에서 채운다: 다음 catalog부터 한도가 보인다
        roles = self.roles.get()
        agents = self.agent_catalog.entries()
        lc = self.acp.local_cfg()
        if lc is not None and self.agent_catalog.installed().get("opencode"):
            agents.append({"id": ACP_LOCAL_AGENT, "name": "OpenCode · 로컬", "installed": True, "prompt": True})
        hc = self._hc_available()
        for a in agents:
            # hc 없는 설치: ACP로 못 여는 에이전트는 시작할 수 없다. 옛 앱은 installed만 보고 숨기고, 새 앱은 needs_hc로
            # "herdr-core가 필요하다"를 보일 수 있다(실행 파일은 있는데 hc가 없을 때만 true).
            a["needs_hc"] = bool(not hc and a["id"] not in ACP_AGENTS and a["installed"])
            if a["needs_hc"]:
                a["installed"] = False
            # prompt: 첫 지시를 넘길 수 있는가(hc 인자 `-- 지시`가 확인됐거나 ACP로 열 수 있다). hc 실행 인자는
            # agent_argv가 AGENT_CATALOG 상수로만 정한다(ACP로 열 수 있다고 hc 인자에 지시를 붙이지 않는다).
            a["prompt"] = bool(a["prompt"] or a["id"] in ACP_AGENTS)
            # prompt_required: 지금 시작하면 ACP로 열려 첫 지시 없이는 400 prompt_required
            a["prompt_required"] = self._acp_route(a["id"], None)
            a["limit"] = agent_limit(a["id"], subs)
        order = [roles[r] for r in AGENT_ROLES if roles.get(r)] + ["claude", "codex", "agy"]
        ok = {a["id"]: a["installed"] and a["prompt"] and not (a["limit"] or {}).get("exhausted") for a in agents}
        for a in agents:
            a["fallback"] = None
            if (a["limit"] or {}).get("exhausted"):
                a["fallback"] = next((c for c in order if c != a["id"] and ok.get(c)), None)
        return {"agents": agents, "roles": roles}

    def api_keys(self, tid, body):
        keys = validate_keys(body.get("keys"))
        with self.term_lock(tid):
            self.require_claude(tid)
            self._keys(tid, keys)
        log.info("keys %s %s", tid, " ".join(keys))
        return {"ok": True}

    def api_cancel(self, tid):
        """폰에서 ACP 세션(agy·Claude Code·Codex)의 진행 중인 턴을 멈춘다(session/cancel). 앱의 키 막대는 훅 세션에
        없어 서버 API만 있다."""
        if not isinstance(tid, str) or not ID_RE.match(tid):
            raise ApiError(400, "bad_id")
        if not self.hooks.has(tid):
            raise ApiError(404, "not_found")
        if not self.acp.cancel(tid):
            raise ApiError(409, "not_running")
        return {"ok": True}

    def api_config(self, tid, body):
        """웹에서 ACP 세션의 모델·노력·권한 모드를 바꾼다. body {"kind": "model"|"effort"|"mode", "value": 원래 값}.
        mode에서 명시한 null·빈 문자열은 저장한 모드를 해제한다.
        → {"ok": true, "status": 갱신된 상태 줄}. 400 bad_value, 404, 409 unsupported·busy·not_running·acp_failed·
        config_failed."""
        if not isinstance(tid, str) or not ID_RE.match(tid):
            raise ApiError(400, "bad_id")
        kind, value = body.get("kind"), body.get("value")
        clear_mode = kind == "mode" and "value" in body and value in (None, "")
        if kind not in ACP_CHOICE_KINDS or (not clear_mode and not _choice_str(value)):
            raise ApiError(400, "bad_value")
        if not self.hooks.has(tid):
            raise ApiError(404, "not_found")
        with self.term_lock(tid):  # 이어 말하기(_hook_send)와 같은 잠금: 여는 동안 글이 프로세스를 하나 더 띄우지 않게
            target = self.acp.target(tid)
            if target is None:
                raise ApiError(409, "unsupported")
            agent = target[0]
            self.acp.set_config(tid, kind, value, lambda: self.acp.launch(agent))
        try:
            _sid, path, sqlite = self._hook_record(tid)
        except Exception:  # noqa: BLE001
            path, sqlite = None, False
        return {"ok": True, "status": self._status(tid, agent, None if sqlite else path)}

    def api_send(self, tid, body):
        text = validate_text(body.get("text"))
        if self.hooks.has(tid):
            return self._hook_send(tid, text)
        with self.term_lock(tid):
            info = self.require_claude(tid)
            if agent_spec(agent_kind(info)).get("send_guard") \
                    and status_of(self.effective_info(tid, info)).get("state") == "blocked":
                # hc는 이 에이전트의 대화 상자를 모른다: 그대로 보내면 메뉴에 글자가 들어간다
                raise ApiError(409, "hc_refused", detail="blocked")
            try:
                self.hc.send(tid, text)
            except HcError as e:
                raise ApiError(409, "hc_refused", detail=str(e)[:200])
        spec = agent_spec(agent_kind(info))
        if spec["screen"] == "full" and not spec.get("title_working"):
            self._mark_sent_working(tid, info)
        log.info("send %s (%d자)", tid, len(text))
        return {"ok": True}

    def _hook_can_send(self, tid):
        if self.acp.target(tid) is not None:
            return True
        if self.hooks.wake_ready(tid):
            return True
        return (self.hooks.agy_target(tid, home=self.home) is not None
                and self.agent_catalog.executable("agy") is not None)

    def _hook_send(self, tid, text):
        """훅 세션에 글 보내기: ACP로 연 세션(agy·Claude Code·Codex)은 ACP session/prompt로, 터미널 Claude는 hook-wait
        줄에 넣어 깨운다."""
        with self.term_lock(tid):
            self.require_claude(tid)
            target = self.acp.target(tid)
            if target is not None:
                agent, sid, cwd = target
                try:
                    launch = self.acp.launch(agent)
                except ApiError as e:
                    raise ApiError(409, "unsupported", detail=e.body.get("error"))
                err = self.hooks.begin_acp_send(tid)
                if err == "busy":
                    raise ApiError(409, "busy")
                if err:
                    raise ApiError(409, "unsupported")
                self.acp.send(tid, agent, launch, sid, cwd, text)
                log.info("send %s (%s acp, %d자)", tid, agent, len(text))
                return {"ok": True, "queued": False}
            if self.hooks.agy_target(tid, home=self.home) is not None:
                try:
                    launch = self.acp.launch("agy")
                except ApiError:
                    raise ApiError(409, "unsupported")
                sid, cwd, err = self.hooks.begin_agy_send(tid, home=self.home)
                if err == "busy":
                    raise ApiError(409, "busy")
                if err or not sid:
                    raise ApiError(409, "unsupported")
                self.acp.send(tid, "agy", launch, sid, cwd, text)
                log.info("send %s (agy acp, %d자)", tid, len(text))
                return {"ok": True, "queued": False}
            if not self.hooks.wake_ready(tid):
                raise ApiError(409, "unsupported")
            done = self.hooks.enqueue(tid, text)
        delivered = done.wait(self.hook_send_wait)
        log.info("send %s (훅, %d자, %s)", tid, len(text), "전달" if delivered else "대기")
        return {"ok": True, "queued": not delivered}

    def _mark_sent_working(self, tid, info):
        """제목으로 작업 중을 모르는 "full" 에이전트: 보낸 순간을 작업 중으로 판정해 둔다. 3초 판정 사이에 끝난 작업도
        다음 판정이 작업 중 → 끝남으로 보고 알린다(SEND_SETTLE)."""
        st = {"app": agent_kind(info), "state": "working"}
        with self._refresh_lock:
            self._screen_state[tid] = st
            self._screen_group.pop(tid, None)
            self._screen_sent[tid] = self.clock()
            self.tracker.observe(tid, st, turn=self._screen_turns.get(tid), name=info.get("name"))
        self._flush()

    def _keys(self, tid, keys):
        try:
            self.hc.keys(tid, keys)
        except HcError as e:
            raise ApiError(502, "hc_failed", detail=str(e)[:200])

    def api_add_device(self, body):
        tok = body.get("token")
        env = body.get("env")
        if env == FCM_ENV:
            # FCM 토큰은 hex가 아니고 대소문자를 가린다: 그대로 저장한다.
            if not isinstance(tok, str) or not FCM_TOKEN_RE.match(tok):
                raise ApiError(400, "bad_token")
        else:
            if not isinstance(tok, str) or not DEVICE_TOKEN_RE.match(tok):
                raise ApiError(400, "bad_token")
            if env not in APNS_ENVS:
                raise ApiError(400, "bad_env")
            tok = tok.lower()
        sig = body.get("relay_sig")
        if sig is not None and (not isinstance(sig, str) or not RELAY_SIG_RE.match(sig)):
            raise ApiError(400, "bad_relay_sig")
        rem = body.get("reminders", True)
        if not isinstance(rem, bool):
            raise ApiError(400, "bad_reminders")
        self.devices.add(tok, env, relay_sig=sig, reminders=rem)
        log.info("기기 등록 %s %s%s%s", short_token(tok), env, " (중계 서명 있음)" if sig else "",
                 "" if rem else " (다시 알림 끔)")
        return {"ok": True}

    def api_delete_device(self, body):
        tok = body.get("token")
        if not isinstance(tok, str) or not (DEVICE_TOKEN_RE.match(tok) or FCM_TOKEN_RE.match(tok)):
            raise ApiError(400, "bad_token")
        # APNs 토큰은 소문자로, FCM 토큰은 그대로 저장돼 있다.
        removed = self.devices.remove(tok) or self.devices.remove(tok.lower())
        self.live_activity.remove_device(tok.lower())
        return {"ok": True, "removed": removed}

    def api_live_activity(self, body):
        """앱이 Live Activity 토큰을 올린다. device: 앱의 일반 APNs 기기 토큰(먼저 /api/devices로 등록돼 있어야 한다),
        start_token: push-to-start 토큰, activity_token: 돌고 있는 Activity의 푸시 토큰. 키가 있고 null이면 지운다."""
        dev = body.get("device")
        if not isinstance(dev, str) or not DEVICE_TOKEN_RE.match(dev):
            raise ApiError(400, "bad_token")
        dev = dev.lower()
        fields = {}
        for k in ("start_token", "activity_token"):
            if k not in body:
                continue
            v = body[k]
            if v is None:
                fields[k] = None
            elif isinstance(v, str) and DEVICE_TOKEN_RE.match(v):
                fields[k] = v.lower()
            else:
                raise ApiError(400, "bad_token")
        if not fields:
            raise ApiError(400, "bad_request")
        d = next((x for x in self.devices.list() if x["token"] == dev), None)
        if d is None or d.get("env") not in APNS_ENVS:
            raise ApiError(404, "unknown_device")
        self.live_activity.set(dev, **fields)
        log.info("Live Activity 등록 %s %s", short_token(dev), ",".join(sorted(fields)))
        if fields.get("activity_token"):
            # 새 Activity가 바로 현재 상태를 보이게 한다(최소 간격 안이면 합쳐진다).
            self.live_activity_mgr.forget_device(dev)
        self.sync_live_activity()
        return {"ok": True}

    def api_delete_live_activity(self, body):
        """device만 주면 그 기기의 Live Activity 토큰을 모두, activity_token도 주면 그 Activity 토큰만 지운다."""
        dev = body.get("device")
        if not isinstance(dev, str) or not DEVICE_TOKEN_RE.match(dev):
            raise ApiError(400, "bad_token")
        dev = dev.lower()
        act = body.get("activity_token")
        if act is None:
            return {"ok": True, "removed": self.live_activity.remove_device(dev)}
        if not isinstance(act, str) or not DEVICE_TOKEN_RE.match(act):
            raise ApiError(400, "bad_token")
        e = self.live_activity.get(dev)
        if e is None or e.get("activity_token") != act.lower():
            return {"ok": True, "removed": False}
        self.live_activity.set(dev, activity_token=None)
        return {"ok": True, "removed": True}

    # --- 알림 상태(무음 실패 방지)
    def push_mode(self):
        if self.cfg.get("push_relay_url"):
            return "relay"
        if os.path.isfile(self.cfg.get("apns_key_path") or ""):
            return "apns"
        return "none"

    def push_health(self, did=None):
        """/api/health의 push. failing: 등록 기기가 있고 마지막 결과가 실패이며 그 실패가 24시간 안.
        did(기기 ID)를 주면 그 기기 기록으로만 판정한다(다른 기기의 실패로 경고가 뜨지 않게)."""
        s = self.push_log.summary()
        err, ok = s["last_error_at"], s["last_success_at"]
        if isinstance(did, str) and re.fullmatch(r"[0-9a-f]{16}", did):
            e = self.push_log.device(did) or {}
            err = (e.get("last_error") or {}).get("at")
            ok = e.get("last_success_at")
        failing = (err is not None and (ok is None or err > ok)
                   and self.push_log.now_ms() - err <= PUSH_FAILING_WINDOW_MS and bool(self.devices.list()))
        limited = s["relay_limited_at"]
        if limited is not None and ok is not None and limited < ok:
            limited = None  # 한도에 걸린 뒤 이미 성공했다: 지난 경고를 앱이 1시간 동안 띄우지 않게
        return {"last_success_at": ok, "relay_limited_at": limited, "failing": failing}

    @staticmethod
    def _device_id_arg(did):
        if not isinstance(did, str) or not DEVICE_ID_RE.match(did.lower()):
            raise ApiError(400, "bad_device")
        return did.lower()

    def api_push_status(self, did=None):
        devs = self.devices.list()
        s = self.push_log.summary()
        res = {"mode": self.push_mode(), "devices": len(devs), "last_success_at": s["last_success_at"],
               "relay_limited_at": s["relay_limited_at"], "reminder_after_sec": list(self.reminders.intervals),
               "device": None}
        if did is not None:
            did = self._device_id_arg(did)
            e = self.push_log.device(did) or {}
            dev = next((d for d in devs if device_id(d["token"]) == did), None)
            res["device"] = {"id": did, "registered": dev is not None,
                             "reminders": wants_reminders(dev) if dev is not None else None,
                             "last_success_at": e.get("last_success_at"), "last_attempt_at": e.get("last_attempt_at"),
                             "last_error": e.get("last_error")}
        return res

    def test_payload(self):
        return {
            "aps": {
                "alert": test_alert(),
                "sound": "default",
                "category": "HR_TEST",
                "thread-id": "sheltie-test",
            },
            "terminal": None,
            "state": "test",
            "category": "HR_TEST",
            "server": server_tag(self.cfg.get("token")),
        }

    def api_push_test(self, body):
        """기기 하나에 시험 알림을 동기로 보낸다. 결과는 PushLog에도 남는다."""
        did = self._device_id_arg(body.get("device"))
        dev = next((d for d in self.devices.list() if device_id(d["token"]) == did), None)
        # Android 기기는 APNs 모드와 상관없이 중계로 간다(중계가 꺼져 있으면 아래에서 실패로 기록·응답).
        if (dev is None or dev.get("env") != FCM_ENV) and self.push_mode() == "none":
            raise ApiError(409, "push_unavailable")
        if dev is None:
            raise ApiError(404, "device_not_registered")
        now = self.clock()
        with self._test_push_lock:
            last = self._test_push_at.get(did)
            if last is not None and now - last < PUSH_TEST_MIN_GAP:
                raise ApiError(429, "too_soon")
            self._test_push_at[did] = now
        t0 = self.clock()
        code, reason = self.pusher.push_device(dev, self.test_payload())
        elapsed = int((self.clock() - t0) * 1000)
        log.info("시험 알림 %s: %d %s %dms", did, code, reason, elapsed)
        return {"ok": code == 200, "code": code, "reason": reason, "elapsed_ms": elapsed}


# ---------------------------------------------------------------- 에이전트 목록 (새 작업에서 고르기)
# 새 작업에 쓸 수 있는 에이전트는 이 허용 목록(AGENT_CATALOG)에 있는 것뿐이다. 설치 감지 방식은 Ovis(MIT)
# server/agent-catalog-detect.ts를 따랐다: PATH에서 실행 파일을 찾고, 없으면 설치 프로그램이 흔히 쓰는 폴더도 본다.
# 임의 명령 실행 경로는 없다: 요청의 id는 허용 목록 키로만 쓰고, 실행 프로그램 이름은 상수에서 온다.
# prompt: 첫 지시를 `-- <지시>`로 넘기는 방식이 실제 --help로 확인된 것만 True(codex, gemini, grok).
# 확인 못 한 에이전트는 지시 없이 시작만 허용한다(지시를 보내면 400 prompt_unsupported).

AGENT_CATALOG = (
    # (id, 표시 이름, 실행 파일, 첫 지시 전달)
    ("claude", "Claude Code", "claude", True),
    ("codex", "Codex", "codex", True),
    ("gemini", "Gemini CLI", "gemini", True),
    ("grok", "Grok Build", "grok", True),
    ("cursor", "Cursor Agent", "cursor-agent", False),
    ("opencode", "OpenCode", "opencode", False),
    ("copilot", "GitHub Copilot", "copilot", False),
    ("amp", "Amp", "amp", False),
    ("qwen", "Qwen Code", "qwen", False),
    ("agy", "Antigravity", "agy", True),
)
AGENT_BY_ID = {a[0]: a for a in AGENT_CATALOG}
AGENT_EXTRA_DIRS_MAC = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.bun/bin", "~/.npm-global/bin",
                        "~/.volta/bin", "~/.cargo/bin", "~/.opencode/bin", "~/.grok/bin", "~/.cursor/bin")
# Windows: ~/는 홈, %APPDATA%·%LOCALAPPDATA%는 환경변수(없으면 건너뛴다)
AGENT_EXTRA_DIRS_WIN = ("~/.local/bin", "%APPDATA%/npm", "~/.bun/bin", "~/.cargo/bin", "~/.volta/bin",
                        "~/.npm-global", "~/.opencode/bin", "~/.grok/bin", "~/.cursor/bin",
                        "%LOCALAPPDATA%/Microsoft/WinGet/Links", "%LOCALAPPDATA%/Programs/cursor-agent")
AGENT_EXTRA_DIRS = AGENT_EXTRA_DIRS_WIN if IS_WINDOWS else AGENT_EXTRA_DIRS_MAC
WIN_EXEC_EXTS = (".exe", ".com", ".cmd", ".bat")  # .exe 우선(.cmd·.bat은 hc가 직접 못 띄울 수 있다: 미확인)
AGENT_CATALOG_TTL = 30.0


def find_executable(name, dirs):
    if IS_WINDOWS:
        # 확장자별로 모든 폴더를 훑는다: PATH 앞쪽의 .cmd보다 뒤쪽의 .exe를 고른다.
        exts = [""] if name.lower().endswith(WIN_EXEC_EXTS) else list(WIN_EXEC_EXTS)
    else:
        exts = [""]
    for ext in exts:
        for d in dirs:
            if not d or not is_abs_path(d):  # 상대 경로·빈 항목은 서버 작업 폴더의 파일을 실행하게 되므로 제외
                continue
            p = os.path.join(d, name + ext)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def agent_search_dirs(home, path_env=None, extra=AGENT_EXTRA_DIRS):
    path_env = os.environ.get("PATH", "") if path_env is None else path_env
    dirs = [d for d in path_env.split(os.pathsep) if d]
    for d in extra:
        if d.startswith("%"):
            var, _, rest = d[1:].partition("%")
            base = os.environ.get(var)
            if not base:
                continue
            d = os.path.join(base, rest.lstrip("/"))
        d = os.path.join(home, d[2:]) if d.startswith("~/") else d
        if d not in dirs:
            dirs.append(d)
    return dirs


def agent_argv(agent_id, prompt=None):
    """hc run 뒤에 붙일 argv. 프로그램 이름은 허용 목록 상수, 지시는 `--` 뒤라 옵션으로 읽히지 않는다."""
    _id, _name, binary, takes_prompt = AGENT_BY_ID[agent_id]
    argv = [binary]
    if prompt:
        if not takes_prompt:
            raise ApiError(400, "prompt_unsupported")
        argv += ["--", prompt]
    return argv


AGENT_ROLES = ("plan", "build")
ROLES_FILE = "roles.json"  # 설정 폴더: 역할(계획·구현)별로 마지막에 시작한 에이전트


class RoleStore:
    """roles.json: {"plan": "claude", "build": "codex"}. 깨진 파일·모르는 값은 null로 본다. 0600 원자적 쓰기."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _read(self):
        out = {r: None for r in AGENT_ROLES}
        if not self.path:
            return out
        try:
            with open(self.path, "rb") as f:
                data = json.loads(f.read(1 << 16).decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return out
        if isinstance(data, dict):
            for r in AGENT_ROLES:
                v = data.get(r)
                if isinstance(v, str) and v in AGENT_BY_ID:
                    out[r] = v
        return out

    def get(self):
        with self._lock:
            return self._read()

    def set(self, role, agent):
        with self._lock:
            data = self._read()
            data[role] = agent
            if not self.path:
                return
            try:
                write_private(self.path, data)
            except OSError as e:
                log.warning("roles.json 저장 실패: %s", e)


def usage_subscriptions_cached():
    """usage_subscriptions와 같은 모양이지만 이미 캐시에 있는 값만 쓴다(없으면 그 provider는 빠진다). 네트워크·명령 호출 없음."""
    out = []
    with _usage_limits_lock:
        v = _usage_limits_cache.get("value")
    if v:
        out.append({"provider": "claude", "windows": v.get("windows") or []})
    with _usage_sub_lock:
        for key in ("gemini", "codex"):
            c = _usage_sub_cache.get(key)
            if c and c.get("value"):
                out.append({"provider": key, "windows": c["value"].get("windows") or []})
    return out


_usage_warm_lock = threading.Lock()
_usage_warm = {"running": False}


def warm_subscriptions():
    """구독 한도 캐시를 뒤쪽 스레드에서 채운다(한 번에 하나). usage_subscriptions가 신선한 캐시는 다시 묻지 않는다."""
    with _usage_warm_lock:
        if _usage_warm["running"]:
            return
        _usage_warm["running"] = True

    def run():
        try:
            usage_subscriptions(False)
        except Exception as e:  # 뒤쪽 작업: 실패해도 catalog는 캐시 없이 동작한다
            log.warning("구독 한도 미리 읽기 실패: %s", str(e)[:200])
        finally:
            with _usage_warm_lock:
                _usage_warm["running"] = False

    threading.Thread(target=run, name="usage-warm", daemon=True).start()


_AGENT_LIMIT_PROVIDER = {"claude": ("claude", None), "codex": ("codex", None), "agy": ("gemini", "Gemini")}


def agent_limit(agent_id, subs):
    """에이전트의 구독 한도 {"exhausted", "resets_at"}. 한도를 모르면(창 없음 포함) None."""
    spec = _AGENT_LIMIT_PROVIDER.get(agent_id)
    if spec is None:
        return None
    provider, scope = spec
    wins = []
    for item in subs:
        if item.get("provider") == provider:
            wins = [w for w in item.get("windows") or [] if isinstance(w, dict) and (scope is None or w.get("scope") == scope)]
    wins = [w for w in wins if _usage_num(w.get("used_percent")) is not None]
    if not wins:
        return None
    full = [w for w in wins if _usage_num(w["used_percent"]) >= 100]
    ends = [(w["resets_at"], _usage_parse_ts(w["resets_at"])) for w in full if isinstance(w.get("resets_at"), str)]
    ends = [e for e in ends if e[1] is not None]
    return {"exhausted": bool(full), "resets_at": max(ends, key=lambda e: e[1])[0] if ends else None}


class AgentCatalog:
    def __init__(self, home, path_env=None, clock=time.monotonic, ttl=AGENT_CATALOG_TTL, extra_dirs=AGENT_EXTRA_DIRS):
        self.home = home
        self.extra_dirs = extra_dirs
        self.path_env = path_env
        self.clock = clock
        self.ttl = ttl
        self._cache = None
        self._paths = {}
        self._at = 0.0
        self._lock = threading.Lock()

    def _scan(self):
        now = self.clock()
        if self._cache is None or now - self._at >= self.ttl:
            dirs = agent_search_dirs(self.home, self.path_env, self.extra_dirs)
            self._paths = {a[0]: find_executable(a[2], dirs) for a in AGENT_CATALOG}
            self._cache = {k: v is not None for k, v in self._paths.items()}
            self._at = now

    def installed(self):
        with self._lock:
            self._scan()
            return dict(self._cache)

    def executable(self, agent_id):
        """찾은 실행 파일 절대 경로(없으면 None)."""
        with self._lock:
            self._scan()
            return self._paths.get(agent_id)

    def entries(self):
        inst = self.installed()
        return [{"id": a[0], "name": a[1], "installed": inst[a[0]], "prompt": a[3]} for a in AGENT_CATALOG]

    def launch_argv(self, agent_id, prompt=None):
        if not isinstance(agent_id, str) or agent_id not in AGENT_BY_ID:
            raise ApiError(400, "unknown_agent")
        if not self.installed()[agent_id]:
            raise ApiError(400, "not_installed")
        argv = agent_argv(agent_id, prompt)
        if IS_WINDOWS:  # hc 코어는 PATH를 띄운 환경에서 물려받아 이름만으로는 못 찾는다: 절대 경로로 넘긴다
            argv[0] = self.executable(agent_id) or argv[0]
        return argv


# ---------------------------------------------------------------- 사용량 (Usage)
# 한도(Claude OAuth usage API)와 토큰·비용(~/.claude/projects/**/*.jsonl 집계).
# 한도 쪽 로직은 Ovis(MIT) server/usage.ts의 Claude 부분을 옮겼다. 토큰은 로그·응답에 넣지 않는다.

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
USAGE_USER_AGENT = "sheltie"
USAGE_FRESH = 300.0         # 성공한 결과를 다시 쓰는 시간(초)
USAGE_MIN_REFRESH = 30.0    # refresh=1이어도 이 안에서는 다시 묻지 않는다
USAGE_RETRY = 60.0          # 실패한 뒤 다시 묻기까지
USAGE_CMD_TIMEOUT = 5.0
USAGE_MAX_READ = 1024 * 1024
USAGE_RANGES = {"today": 1, "7d": 7, "30d": 30}

# 가격 USD/MTok: (입력, 출력, 캐시 읽기, 캐시 쓰기(5분) = 입력의 1.25배). Anthropic 공식 API 가격
# (claude-api 스킬 모델 표, 2026-11-03 기준). 모르는 모델은 비용 0.
USAGE_PRICES = {
    "fable_52": (8.0, 40.0, 0.20, 10.0),     # Fable/Mythos 5.2 이상
    "fable_5": (10.0, 50.0, 1.0, 12.5),      # Fable/Mythos 5, 5.1
    "opus_55": (4.0, 20.0, 0.20, 5.0),       # Opus 5.5 이상
    "opus_new": (5.0, 25.0, 0.50, 6.25),     # Opus 4.5 ~ 5
    "opus_old": (15.0, 75.0, 1.50, 18.75),   # Opus 3, 4, 4.1
    "sonnet_55": (2.0, 10.0, 0.10, 2.5),     # Sonnet 5.5 이상
    "sonnet_5": (2.0, 10.0, 0.20, 2.5),      # Sonnet 5
    "sonnet": (3.0, 15.0, 0.30, 3.75),       # Sonnet 3.x ~ 4.6
    "haiku_55": (0.10, 0.50, 0.01, 0.125),   # Haiku 5.5 이상(10만 토큰 이하 프롬프트 가격)
    "haiku_45": (1.0, 5.0, 0.10, 1.25),      # Haiku 4.5
    "haiku_35": (0.80, 4.0, 0.08, 1.0),
    "haiku_3": (0.25, 1.25, 0.03, 0.30),
}
# 계열별 (이 버전 이상이면, 가격 키). 위에서부터 처음 맞는 것.
_USAGE_TIERS = {
    "fable": [((5, 2), "fable_52"), ((0, 0), "fable_5")],
    "mythos": [((5, 2), "fable_52"), ((0, 0), "fable_5")],
    "opus": [((5, 5), "opus_55"), ((4, 5), "opus_new"), ((0, 0), "opus_old")],
    "sonnet": [((5, 5), "sonnet_55"), ((5, 0), "sonnet_5"), ((0, 0), "sonnet")],
    "haiku": [((5, 5), "haiku_55"), ((4, 5), "haiku_45"), ((3, 5), "haiku_35"), ((0, 0), "haiku_3")],
}
_USAGE_NEW_RE = re.compile(r"(fable|mythos|opus|sonnet|haiku)-(\d{1,2})(?:-(\d{1,2}))?(?!\d)")
_USAGE_OLD_RE = re.compile(r"claude-(\d)(?:-(\d))?-(opus|sonnet|haiku)")


def usage_price_key(model):
    m = (model or "").lower()
    v = _USAGE_NEW_RE.search(m)
    if v:
        fam, ver = v.group(1), (int(v.group(2)), int(v.group(3) or 0))
    else:
        o = _USAGE_OLD_RE.search(m)
        if not o:
            return None
        fam, ver = o.group(3), (int(o.group(1)), int(o.group(2) or 0))
    for least, key in _USAGE_TIERS[fam]:
        if ver >= least:
            return key
    return None


def usage_cost(model, inp, out, cread, cwrite):
    key = usage_price_key(model)
    if key is None:
        return 0.0
    pi, po, pr, pw = USAGE_PRICES[key]
    return (inp * pi + out * po + cread * pr + cwrite * pw) / 1e6


def _usage_num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v


def _usage_iso(v):
    n = _usage_num(v)
    if n is not None and n > 0:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(n / 1000 if n >= 1e12 else n))
    if isinstance(v, str) and v.strip():
        ts = _usage_parse_ts(v.strip())
        if ts is not None:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    return None


def _usage_parse_ts(s):
    """ISO 8601 문자열 -> epoch 초. 못 읽으면 None."""
    import datetime
    try:
        t = s[:-1] + "+00:00" if s.endswith("Z") else s
        d = datetime.datetime.fromisoformat(t)
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return d.timestamp()
    except (ValueError, TypeError):
        return None


# ---- 한도: Claude OAuth

def _usage_sign_in(source):
    """키체인 값 또는 .credentials.json 본문 -> {token, expires_at(ms), plan} 또는 None."""
    try:
        oauth = (json.loads(source) or {}).get("claudeAiOauth") or {}
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(oauth, dict):
        return None
    tok = oauth.get("accessToken")
    if not isinstance(tok, str) or not tok.strip():
        return None
    plan = oauth.get("subscriptionType")
    return {"token": tok.strip(), "expires_at": _usage_num(oauth.get("expiresAt")),
            "plan": plan.strip() if isinstance(plan, str) and plan.strip() else None}


def _usage_keychain_read(service, account=None):
    """('found', 값) | ('missing', None) | ('locked', None). launchd 로그인 세션 우회는 옮기지 않았다."""
    argv = ["security", "find-generic-password", "-s", service] + (["-a", account] if account else []) + ["-w"]
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=USAGE_CMD_TIMEOUT)
    except subprocess.TimeoutExpired:
        return ("locked", None)  # 접근 허용 창이 떠서 멈춘 경우
    except (OSError, ValueError):
        return ("missing", None)
    if r.returncode == 0:
        return ("found", r.stdout.decode("utf-8", "replace").strip())
    if r.returncode == 44:  # errSecItemNotFound
        return ("missing", None)
    return ("locked", None)


def usage_find_credentials():
    """(sign_in 또는 None, 에러 코드 또는 None). 키체인과 파일 중 만료가 더 늦은 쪽."""
    home = os.path.expanduser("~")
    item, locked = None, False
    if sys.platform == "darwin":
        user = os.environ.get("USER")
        for acct in ([user, None] if user else [None]):
            st_, val = _usage_keychain_read("Claude Code-credentials", acct)
            if st_ == "locked":
                locked = True
                break
            if st_ == "found":
                item = _usage_sign_in(val)
                if item:
                    break
    file_si = None
    try:
        with open(os.path.join(home, ".claude", ".credentials.json"), "rb") as f:
            raw = f.read(USAGE_MAX_READ + 1)
        if len(raw) <= USAGE_MAX_READ:
            file_si = _usage_sign_in(raw.decode("utf-8", "replace"))
    except OSError:
        pass
    file_later = bool(file_si and item and file_si["expires_at"] is not None
                      and item["expires_at"] is not None and file_si["expires_at"] > item["expires_at"])
    if item and not file_later:
        return item, None
    if file_si:
        return file_si, None
    return None, ("keychain_locked" if locked else "no_credentials")


def _usage_window(value, kind, scope):
    if not isinstance(value, dict):
        return None
    used = _usage_num(value.get("utilization"))
    if used is None:
        return None
    return {"kind": kind, "scope": scope, "used_percent": round(min(100.0, max(0.0, float(used))), 1),
            "resets_at": _usage_iso(value.get("resets_at"))}


def usage_parse_oauth(body):
    wins = [_usage_window(body.get("five_hour"), "session", None),
            _usage_window(body.get("seven_day"), "week", None),
            _usage_window(body.get("seven_day_opus"), "week", "Opus"),
            _usage_window(body.get("seven_day_sonnet"), "week", "Sonnet")]
    return [w for w in wins if w]


def usage_fetch_oauth(token):
    """OAuth usage API 호출 -> body(dict). 실패는 ApiError 대신 (None, 에러 코드)."""
    import urllib.request
    import urllib.error
    req = urllib.request.Request(USAGE_URL, headers={
        "authorization": "Bearer " + token, "accept": "application/json",
        "anthropic-beta": "oauth-2025-04-20", "user-agent": USAGE_USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read(USAGE_MAX_READ + 1)
    except urllib.error.HTTPError as e:
        e.close()
        return None, "http_%d" % e.code
    except (urllib.error.URLError, OSError, ValueError):
        return None, "network"
    if len(raw) > USAGE_MAX_READ:
        return None, "network"
    try:
        body = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None, "http_200"
    return (body, None) if isinstance(body, dict) else (None, "http_200")


_usage_limits_cache = {"at": 0.0, "next": 0.0, "value": None}
_usage_limits_lock = threading.Lock()


def usage_limits(refresh=False, now=None):
    now = time.time() if now is None else now
    with _usage_limits_lock:
        c = _usage_limits_cache
        if c["value"] is not None:
            if refresh and now - c["at"] >= USAGE_MIN_REFRESH:
                pass
            elif now < c["next"]:
                return c["value"]
        si, err = usage_find_credentials()
        result = {"plan": None, "windows": [], "error": None}
        ok = False
        if si is None:
            result["error"] = err
        else:
            result["plan"] = si["plan"]
            if si["expires_at"] is not None and si["expires_at"] <= now * 1000:
                result["error"] = "expired"
            else:
                body, e = usage_fetch_oauth(si["token"])
                if body is None:
                    result["error"] = e
                else:
                    result["windows"] = usage_parse_oauth(body)
                    ok = True
        c["at"], c["value"] = now, result
        c["next"] = now + (USAGE_FRESH if ok else USAGE_RETRY)
        return result


# ---- 구독 한도 모음(subscriptions): claude(위 limits) + gemini(agy usage) + codex(세션 기록)

USAGE_SUB_FRESH = 60.0
USAGE_AGY_TIMEOUT = 15.0
USAGE_CODEX_FILES = 5
USAGE_CODEX_TAIL = 256 * 1024
_AGY_SCOPES = {"Gemini Models": "Gemini", "Claude and GPT models": "Claude·GPT"}
_usage_sub_cache = {}   # provider -> {"at", "next", "value"}
_usage_sub_lock = threading.Lock()


def _usage_sub_item(provider, name, plan, windows, as_of, error=None):
    return {"provider": provider, "name": name, "plan": plan, "windows": windows, "as_of": as_of, "error": error}


def _usage_agy_exe():
    return shutil.which("agy") or next((p for p in [os.path.expanduser("~/.local/bin/agy")] if os.path.exists(p)), "")


def usage_agy(run=None, exe=None):
    """`agy usage --json`(모델 호출 없음) -> 구독 항목. 실패·버킷 0개는 None."""
    exe = _usage_agy_exe() if exe is None else exe
    if not exe:
        return None
    try:
        p = (run or subprocess.run)([exe, "usage", "--json"], capture_output=True, text=True,
                                    timeout=USAGE_AGY_TIMEOUT, stdin=subprocess.DEVNULL)
        if p.returncode != 0:
            return None
        groups = json.loads(p.stdout)["command"]["data"]["groups"]
        wins = []
        for g in groups:
            gname = str(g.get("name") or "")
            scope = _AGY_SCOPES.get(gname) or re.sub(r"\s+[Mm]odels$", "", gname) or None
            for b in g.get("buckets") or []:
                kind = {"5h": "session", "weekly": "week"}.get(b.get("window"))
                rem = _usage_num(b.get("remaining_fraction"))
                if b.get("disabled") or kind is None or rem is None:
                    continue
                wins.append({"kind": kind, "scope": scope,
                             "used_percent": round(min(100.0, max(0.0, (1 - rem) * 100)), 1),
                             "resets_at": _usage_iso(b.get("reset_time"))})
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not wins:
        return None
    order = []
    for w in wins:
        if w["scope"] not in order:
            order.append(w["scope"])
    wins.sort(key=lambda w: (order.index(w["scope"]), w["kind"] != "session"))  # 그룹 순서 유지, 그룹 안은 5시간 먼저
    return _usage_sub_item("gemini", "Antigravity", None, wins,
                           time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


def _codex_rate_windows(rl, ts):
    wins = []
    for key in ("primary", "secondary"):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        used = _usage_num(w.get("used_percent"))
        if used is None:
            continue
        mins = _usage_num(w.get("window_minutes"))
        reset = _usage_iso(w.get("resets_at"))
        rin = _usage_num(w.get("resets_in_seconds"))
        if reset is None and rin is not None and ts is not None:
            reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts + rin))
        wins.append({"kind": "session" if mins is not None and mins <= 600 else "week", "scope": None,
                     "used_percent": round(min(100.0, max(0.0, float(used))), 1), "resets_at": reset})
    return wins


def usage_codex(home=None):
    """~/.codex/sessions 최근 파일 끝에서 마지막 rate_limits -> 구독 항목. 창이 없으면 None."""
    root = os.path.join(home or os.path.expanduser("~"), ".codex", "sessions")
    files = []
    try:
        for dp, _dn, fns in os.walk(root):
            for fn in fns:
                if fn.endswith(".jsonl"):
                    fp = os.path.join(dp, fn)
                    files.append((os.stat(fp).st_mtime, fp))
    except OSError:
        return None
    files.sort(reverse=True)
    for _m, fp in files[:USAGE_CODEX_FILES]:
        try:
            with open(fp, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - USAGE_CODEX_TAIL))
                tail = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        for ln in reversed(tail.splitlines()):
            if "rate_limits" not in ln:
                continue
            try:
                rec = json.loads(ln)
                rl = rec["payload"]["rate_limits"]
            except (ValueError, KeyError, TypeError):
                continue
            if not isinstance(rl, dict):
                continue
            ts_s = rec.get("timestamp")
            ts = _usage_parse_ts(ts_s) if isinstance(ts_s, str) else None
            wins = _codex_rate_windows(rl, ts)
            if wins:
                plan = rl.get("plan_type")
                return _usage_sub_item("codex", "Codex", plan if isinstance(plan, str) else None, wins,
                                       ts_s if isinstance(ts_s, str) else None)
    return None


def _usage_sub_cached(key, fn, refresh, now):
    with _usage_sub_lock:
        c = _usage_sub_cache.get(key)
        if c is not None and not (refresh and now - c["at"] >= USAGE_MIN_REFRESH) and now < c["next"]:
            return c["value"]
    try:
        value = fn()
    except Exception:  # 하나가 죽어도 나머지는 준다
        log.exception("usage %s failed", key)
        value = None
    with _usage_sub_lock:
        _usage_sub_cache[key] = {"at": now, "value": value,
                                 "next": now + (USAGE_SUB_FRESH if value else USAGE_RETRY)}
    return value


def usage_subscriptions(refresh=False, now=None, run=None, exe=None, home=None):
    now = time.time() if now is None else now
    lim = usage_limits(refresh)
    out = [_usage_sub_item("claude", "Claude", lim.get("plan"), lim.get("windows") or [],
                           time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_usage_limits_cache["at"] or now)),
                           lim.get("error"))]
    for key, fn in (("gemini", lambda: usage_agy(run=run, exe=exe)), ("codex", lambda: usage_codex(home=home))):
        v = _usage_sub_cached(key, fn, refresh, now)
        if v:
            out.append(v)
    return out


# ---- 토큰·비용: ~/.claude/projects/**/*.jsonl

_usage_file_cache = {}  # path -> {"mtime_ns", "size", "pos", "head_len", "head", "recs"}
_usage_file_lock = threading.Lock()   # 캐시 dict 접근
_usage_parse_lock = threading.RLock()  # 파일 읽기(요청·미리 읽기가 같은 파일을 두 번 읽지 않게)
_usage_cache_loaded = False
_usage_cache_saved_at = 0.0
_usage_cache_dirty = False
USAGE_CACHE_VERSION = 1
USAGE_CACHE_HEAD = 4096
USAGE_CACHE_KEEP_DAYS = 30
USAGE_CACHE_SAVE_EVERY = 60.0


def usage_cache_path():
    return os.path.join(os.path.dirname(config_path()), "usage-cache.json")


def _usage_int(v):
    n = _usage_num(v)
    return int(n) if n is not None and n > 0 else 0


def _usage_parse_line(line):
    """한 줄 -> 레코드 또는 None"""
    if b'"assistant"' not in line or b'"usage"' not in line:
        return None
    try:
        d = json.loads(line.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("type") != "assistant":
        return None
    msg = d.get("message")
    if not isinstance(msg, dict):
        return None
    usage = msg.get("usage")
    model = msg.get("model")
    if not isinstance(usage, dict) or not isinstance(model, str) or model.startswith("<"):
        return None
    ts = _usage_parse_ts(d["timestamp"]) if isinstance(d.get("timestamp"), str) else None
    if ts is None:
        return None
    mid, rid = msg.get("id"), d.get("requestId")
    key = (mid, rid) if isinstance(mid, str) and isinstance(rid, str) else None
    return (key, ts, model, _usage_int(usage.get("input_tokens")),
            _usage_int(usage.get("output_tokens")),
            _usage_int(usage.get("cache_read_input_tokens")),
            _usage_int(usage.get("cache_creation_input_tokens")))


def usage_parse_file(path, start=0):
    """start 바이트부터 assistant 줄 -> ([(dedupe키 또는 None, epoch, model, in, out, cache_read, cache_write)], 읽은 끝 위치).
    줄바꿈 없이 끝난 마지막 줄은 JSON으로 끝까지 읽히면 세고, 아니면(쓰다 만 줄) 그 앞까지만 읽은 것으로 친다."""
    recs = []
    try:
        with open(path, "rb") as f:
            f.seek(start)
            pos = start
            while True:
                ln = f.readline()
                if not ln:
                    break
                if not ln.endswith(b"\n"):
                    try:
                        json.loads(ln.decode("utf-8", "replace"))
                    except ValueError:
                        break  # 쓰다 만 줄
                pos += len(ln)
                r = _usage_parse_line(ln)
                if r is not None:
                    recs.append(r)
    except OSError:
        return None
    return recs, pos


def _usage_head(path, n):
    """파일 앞 n바이트 해시. 읽을 수 없거나 n바이트가 안 되면 None."""
    import hashlib
    try:
        with open(path, "rb") as f:
            b = f.read(n)
    except OSError:
        return None
    return hashlib.sha1(b).hexdigest() if len(b) == n else None


def _usage_read(path, stt):
    """캐시를 쓰거나 이어 읽어 path의 레코드를 돌려준다(읽을 수 없으면 None). _usage_parse_lock 안에서 부른다."""
    global _usage_cache_dirty
    sig = (stt.st_mtime_ns, stt.st_size)
    with _usage_file_lock:
        ent = _usage_file_cache.get(path)
    if ent and (ent["mtime_ns"], ent["size"]) == sig:
        return ent["recs"]
    start, base = 0, []
    if ent and ent["pos"] <= stt.st_size and _usage_head(path, ent["head_len"]) == ent["head"]:
        start, base = ent["pos"], ent["recs"]  # 커지기만 했다: 새 줄만 읽어 붙인다
    got = usage_parse_file(path, start)
    if got is None:
        return None
    new, end = got
    hl = min(USAGE_CACHE_HEAD, end)
    head = _usage_head(path, hl)
    if head is None:
        hl, head = 0, _usage_head(path, 0)
    recs = base + new if start else new
    with _usage_file_lock:
        _usage_file_cache[path] = {"mtime_ns": sig[0], "size": sig[1], "pos": end, "head_len": hl,
                                   "head": head, "recs": recs}
        _usage_cache_dirty = True
    return recs


def usage_cache_save(path=None, now=None):
    """파일별 캐시를 임시 파일에 쓴 뒤 rename한다. 30일 밖·사라진 파일은 뺀다."""
    global _usage_cache_dirty, _usage_cache_saved_at
    path = path or usage_cache_path()
    now = time.time() if now is None else now
    cutoff_ns = int((now - (USAGE_CACHE_KEEP_DAYS + 1) * 86400) * 1e9)
    with _usage_file_lock:
        items = [(p, e) for p, e in _usage_file_cache.items() if e["mtime_ns"] >= cutoff_ns]
    models, files = [], {}
    midx = {}
    for p, e in items:
        if not os.path.exists(p):
            continue
        rows = []
        for key, ts, model, i, o, cr, cw in e["recs"]:
            if model not in midx:
                midx[model] = len(models)
                models.append(model)
            rows.append([key[0] if key else None, key[1] if key else None, ts, midx[model], i, o, cr, cw])
        files[p] = {"mtime_ns": e["mtime_ns"], "size": e["size"], "pos": e["pos"],
                    "head_len": e["head_len"], "head": e["head"], "recs": rows}
    data = {"version": USAGE_CACHE_VERSION, "models": models, "files": files}
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, path)
    except OSError:
        log.warning("사용량 캐시 저장 실패", exc_info=True)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    with _usage_file_lock:
        _usage_cache_dirty = False
        _usage_cache_saved_at = time.time()
    return True


def usage_cache_load(path=None):
    """디스크 캐시를 _usage_file_cache에 채운다. 없거나 깨졌거나 버전이 다르면 무시한다."""
    global _usage_cache_loaded
    path = path or usage_cache_path()
    out = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("version") != USAGE_CACHE_VERSION:
            raise ValueError("version")
        models = data["models"]
        for p, e in data["files"].items():
            recs = []
            for mid, rid, ts, mi, i, o, cr, cw in e["recs"]:
                recs.append(((mid, rid) if mid is not None else None, float(ts), models[mi], int(i), int(o), int(cr), int(cw)))
            out[p] = {"mtime_ns": int(e["mtime_ns"]), "size": int(e["size"]), "pos": int(e["pos"]),
                      "head_len": int(e["head_len"]), "head": e["head"], "recs": recs}
    except FileNotFoundError:
        out = {}
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        log.warning("사용량 캐시가 깨져 무시한다")
        out = {}
    with _usage_file_lock:
        for p, e in out.items():
            _usage_file_cache.setdefault(p, e)
        _usage_cache_loaded = True
    return len(out)


def usage_cache_save_throttled():
    if _usage_cache_dirty and time.time() - _usage_cache_saved_at >= USAGE_CACHE_SAVE_EVERY:
        usage_cache_save()


def usage_prewarm():
    """서버 시작 뒤 한 번: 디스크 캐시를 불러오고 30d를 계산해 캐시를 데운 뒤 저장한다."""
    try:
        with _usage_parse_lock:
            if not _usage_cache_loaded:
                usage_cache_load()
        usage_totals("30d")
        usage_cache_save()
    except Exception:  # noqa: BLE001
        log.exception("사용량 미리 읽기 오류")


def _usage_files(root):
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            if fn.endswith(".jsonl"):
                yield os.path.join(dp, fn)


def usage_totals(range_name, now=None):
    import datetime
    days = USAGE_RANGES[range_name]
    now = time.time() if now is None else now
    today = datetime.datetime.fromtimestamp(now).date()
    first = today - datetime.timedelta(days=days - 1)
    start_ts = datetime.datetime.combine(first, datetime.time.min).timestamp()
    root = os.path.join(os.path.expanduser("~"), ".claude", "projects")
    seen = set()
    by_model = {}
    by_day = {(first + datetime.timedelta(days=i)).isoformat(): [0.0, 0] for i in range(days)}
    live = set()
    for path in sorted(_usage_files(root)):
        try:
            stt = os.stat(path)
        except OSError:
            continue
        live.add(path)
        if stt.st_mtime < start_ts:
            continue
        with _usage_parse_lock:
            if not _usage_cache_loaded:
                usage_cache_load()
            recs = _usage_read(path, stt)
        if recs is None:
            continue
        for key, ts, model, i, o, cr, cw in recs:
            if ts < start_ts:
                continue
            date = datetime.datetime.fromtimestamp(ts).date().isoformat()
            if date not in by_day:  # 미래 시각 등
                continue
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            cost = usage_cost(model, i, o, cr, cw)
            m = by_model.setdefault(model, [0, 0, 0, 0, 0.0])
            m[0] += i; m[1] += o; m[2] += cr; m[3] += cw; m[4] += cost
            by_day[date][0] += cost
            by_day[date][1] += i + o + cr + cw
    with _usage_file_lock:  # 지워진 파일 캐시 정리
        for p in [p for p in _usage_file_cache if p not in live]:
            del _usage_file_cache[p]
    models = [{"model": k, "input": v[0], "output": v[1], "cache_read": v[2], "cache_write": v[3],
               "cost_usd": round(v[4], 6)} for k, v in by_model.items()]
    models.sort(key=lambda r: (-r["cost_usd"], r["model"]))
    totals = {"input": sum(r["input"] for r in models), "output": sum(r["output"] for r in models),
              "cache_read": sum(r["cache_read"] for r in models), "cache_write": sum(r["cache_write"] for r in models),
              "cost_usd": round(sum(r["cost_usd"] for r in models), 6)}
    days_out = [{"date": d, "cost_usd": round(v[0], 6), "tokens": v[1]} for d, v in sorted(by_day.items())]
    return totals, models, days_out


def api_usage(query):
    """GET /api/usage?range=today|7d|30d&refresh=1"""
    rng = (query.get("range") or ["7d"])[0]
    if rng not in USAGE_RANGES:
        raise ApiError(400, "bad_range")
    refresh = (query.get("refresh") or [""])[0] == "1"
    totals, models, days = usage_totals(rng)
    usage_cache_save_throttled()
    return {"limits": usage_limits(refresh), "subscriptions": usage_subscriptions(refresh),
            "range": rng, "totals": totals,
            "by_model": models, "by_day": days}


# ---------------------------------------------------------------- HTTP

# ---------------------------------------------------------------- PC 웹 화면(정적 파일)
# 서버 파일 옆 web/ 폴더의 화면 파일을 토큰 없이 GET으로만 서빙한다(파일에 비밀이 없다). API는 지금처럼 Authorization 헤더만 받는다.
# 이름 규칙(WEB_FILE_RE)과 확장자(WEB_TYPES)에 맞는 파일만, 심볼릭 링크 없이. mock.js(시안용 가짜 데이터)는 서빙·설치·릴리스하지 않는다.
# 설치기·자동 업데이트는 web-install 명령으로 같은 규칙의 파일만 web/에 원자적으로 놓는다(web_files_from_dir·install_web).
WEB_DIR_NAME = "web"
WEB_FILE_RE = re.compile(r"^(?:(?:fonts|marks)/)?[A-Za-z0-9][A-Za-z0-9.-]{0,99}$")  # "_" 없음: 릴리스 자산 이름(web__…)과 안 겹친다
WEB_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}
WEB_EXCLUDE = frozenset(("mock.js",))
WEB_MAX_FILE = 4 * 1024 * 1024
WEB_MAX_FILES = 200
WEB_MANIFEST_PREFIX = "web/"
# 스크립트는 같은 출처 파일만(인라인·eval 없음). 화면 코드가 막대 너비를 style 속성으로 그려서 style만 'unsafe-inline'.
WEB_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
           "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
           "frame-ancestors 'none'")
WEB_MISSING_TEXT = ("Sheltie 웹 화면 파일이 없다(%s). 서버를 최신 버전으로 다시 설치하면 생긴다: "
                    "macOS sh install.sh, Windows install.ps1.\n")
_LOG_SECRET_RX = re.compile(r"(?i)([?&;][^=&\s]*(?:token|auth|key|secret|password)[^=&\s]*=)[^&\s\"]*")


def web_root():
    """서버 파일 옆 web/ 폴더(설치본 ~/.local/share/sheltie/web, 저장소 server/web)."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), WEB_DIR_NAME)


def web_rel_ok(rel):
    """web/ 안 상대 경로(슬래시)가 서빙·설치해도 되는 이름인가."""
    if not isinstance(rel, str) or not WEB_FILE_RE.match(rel) or ".." in rel:
        return False
    base = rel.rsplit("/", 1)[-1]
    # 대소문자 무시: macOS·Windows 파일 시스템에서는 /Mock.js가 mock.js를 연다
    return base.lower() not in WEB_EXCLUDE and os.path.splitext(base)[1] in WEB_TYPES


def web_asset_name(key):
    """매니페스트 이름(web/fonts/x.woff2) → 릴리스 자산 이름(web__fonts__x.woff2). 자산 이름에는 /를 못 쓴다."""
    return key.replace("/", "__")


def redact_log(text):
    """로그 줄의 쿼리에서 토큰처럼 보이는 값을 가린다(토큰은 URL로 받지 않지만, 잘못 넣은 것도 로그에 남기지 않는다)."""
    return _LOG_SECRET_RX.sub(r"\1***", text)


def web_files_from_dir(src):
    """폴더의 웹 파일 {상대 경로: bytes}. 규칙에 안 맞는 파일(mock.js, .DS_Store 등)은 건너뛰고,
    심볼릭 링크나 index.html 없음은 ValueError."""
    if not os.path.isdir(src) or os.path.islink(src):
        raise ValueError("웹 파일 폴더가 없다: %s" % src)
    out = {}
    for d, dirs, files in os.walk(src):
        for n in list(dirs) + files:
            if os.path.islink(os.path.join(d, n)):
                raise ValueError("웹 파일 폴더에 심볼릭 링크가 있다: %s" % os.path.join(d, n))
        for n in files:
            rel = os.path.relpath(os.path.join(d, n), src).replace(os.sep, "/")
            if not web_rel_ok(rel):
                continue
            p = os.path.join(d, n)
            if os.path.getsize(p) > WEB_MAX_FILE:
                raise ValueError("웹 파일이 너무 크다: %s" % rel)
            with open(p, "rb") as f:
                out[rel] = f.read()
            if len(out) > WEB_MAX_FILES:
                raise ValueError("웹 파일이 너무 많다(%d개 넘음)" % WEB_MAX_FILES)
    if "index.html" not in out:
        raise ValueError("웹 파일 폴더에 index.html이 없다: %s" % src)
    return out


def web_files_from_manifest(url, version=None, fetch=None, keys=None):
    """서명된 릴리스 매니페스트(url: https 또는 로컬 절대 경로)의 web/ 파일 {상대 경로: bytes}.
    서명(keys, 기본 UPDATE_PUBLIC_KEYS)·버전(기본 이 서버의 SERVER_VERSION과 같아야)·해시가 하나라도 틀리면 ValueError.
    매니페스트에 웹 파일이 없으면(예전 릴리스) None."""
    fetch = fetch or update_fetch
    version = version or SERVER_VERSION
    src = check_update_url(url)
    try:
        raw = fetch(src, UPDATE_MAX_MANIFEST)
        sig = fetch((src[0], src[1] + UPDATE_SIG_SUFFIX), UPDATE_MAX_SIG).decode("ascii")
    except (OSError, UnicodeDecodeError, http.client.HTTPException) as e:
        raise ValueError("매니페스트를 받지 못했다(%s): %s" % (src[1], e))
    if not verify_manifest_sig(raw, sig, keys):
        raise ValueError("매니페스트 서명이 맞지 않는다: %s" % src[1])
    v, files = parse_manifest(raw)
    if v != version:
        raise ValueError("매니페스트 버전(%s)이 이 서버 버전(%s)과 다르다" % (v, version))
    web = {k[len(WEB_MANIFEST_PREFIX):]: h for k, h in files.items() if k.startswith(WEB_MANIFEST_PREFIX)}
    if not web:
        return None
    out = {}
    for rel, h in sorted(web.items()):
        try:
            data = fetch(update_sibling(src, web_asset_name(WEB_MANIFEST_PREFIX + rel)), WEB_MAX_FILE)
        except (OSError, http.client.HTTPException) as e:
            raise ValueError("웹 파일을 받지 못했다(%s): %s" % (rel, e))
        if hashlib.sha256(data).hexdigest() != h:
            raise ValueError("웹 파일 해시가 매니페스트와 다르다: %s" % rel)
        out[rel] = data
    return out


def _replace_retry(replace, a, b, sleep, tries=5):
    """폴더 이름 바꾸기. Windows는 서버가 파일을 잠깐 열고 있으면 실패할 수 있어 몇 번 다시 한다."""
    for i in range(tries):
        try:
            return replace(a, b)
        except OSError:
            if i == tries - 1:
                raise
            sleep(0.2)


def install_web(dest, files, keep_prev=False, replace=None, sleep=time.sleep):
    """files {상대 경로: bytes}를 dest 폴더로 원자적으로 놓는다: 같은 부모 폴더의 임시 폴더에 다 쓴 뒤 이름만 바꾼다.
    쓰다 실패하면 임시 폴더만 지우고 dest는 그대로, 바꾸다 실패하면 이전 dest를 되돌린다.
    이전 dest는 keep_prev면 dest.prev로 남긴다(설치기·startup_guard가 서버를 되돌릴 때 같이 되돌린다), 아니면 지운다.
    keep_prev인데 이전 dest가 없었으면 빈 dest.prev를 둔다(되돌릴 때 dest를 지우라는 표시)."""
    replace = replace or os.replace
    if "index.html" not in files:
        raise ValueError("웹 파일에 index.html이 없다")
    if len(files) > WEB_MAX_FILES:
        raise ValueError("웹 파일이 너무 많다")
    for rel in files:
        if not web_rel_ok(rel):
            raise ValueError("웹 파일 이름 거부: %r" % (rel,))
    dest = os.path.abspath(dest)
    parent = os.path.dirname(dest)
    os.makedirs(parent, exist_ok=True)
    stage = os.path.join(parent, ".%s.new.%d.%s" % (os.path.basename(dest), os.getpid(), secrets.token_hex(4)))
    prev = dest + ".prev"
    had = False
    try:
        os.mkdir(stage, 0o755)
        for rel, data in sorted(files.items()):
            p = os.path.join(stage, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        if os.path.isdir(prev) and not os.path.islink(prev):
            shutil.rmtree(prev)
        elif os.path.lexists(prev):
            os.unlink(prev)
        had = os.path.lexists(dest)
        if had:
            _replace_retry(replace, dest, prev, sleep)
        try:
            _replace_retry(replace, stage, dest, sleep)
        except OSError:
            if had:
                _replace_retry(replace, prev, dest, sleep)
            raise
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    if had and not keep_prev:
        shutil.rmtree(prev, ignore_errors=True)
    elif keep_prev and not had:
        try:
            os.mkdir(prev, 0o755)
        except OSError:
            pass
    return sorted(files)


def web_prev_drop(web):
    """web.prev(업데이트 전 웹 파일)를 지운다."""
    prev = web + ".prev"
    try:
        if os.path.isdir(prev) and not os.path.islink(prev):
            shutil.rmtree(prev)
        elif os.path.lexists(prev):
            os.unlink(prev)
    except OSError as e:
        log.warning("이전 웹 화면 파일을 지우지 못했다(%s): %s", prev, e)


def web_rollback(web, replace=None, sleep=time.sleep):
    """서버를 이전 버전으로 되돌릴 때 웹 파일도: web.prev가 있으면 web/을 그것으로 원자적으로 바꾸고,
    빈 web.prev(업데이트 전에는 web/이 없었다)면 web/을 지운다. web.prev가 없으면(이번 업데이트가 웹 파일을 안 바꿨다)
    그대로 둔다. 바꿨으면 True. 실패하면 OSError(web/은 이전 상태로)."""
    replace = replace or os.replace
    prev = web + ".prev"
    if not os.path.isdir(prev) or os.path.islink(prev):
        return False
    aside = "%s.rollback.%d.%s" % (web, os.getpid(), secrets.token_hex(4))
    restore = bool(os.listdir(prev))
    had = os.path.lexists(web)
    if had:
        _replace_retry(replace, web, aside, sleep)
    if restore:
        try:
            _replace_retry(replace, prev, web, sleep)
        except OSError:
            if had:
                _replace_retry(replace, aside, web, sleep)
            raise
    else:
        try:
            os.rmdir(prev)
        except OSError:
            pass
    if had:
        shutil.rmtree(aside, ignore_errors=True)
    return True


def cmd_web_install(args, out=None, err=None):
    """sheltie.py web-install --dir <설치 폴더/web> (--from-dir <폴더> | --manifest <매니페스트 위치>) [--keep-prev]
    설치기가 부른다. 0 설치함, 3 매니페스트에 웹 파일 없음(그대로 둠), 1 실패(그대로 둠), 2 사용법."""
    out = out or sys.stdout
    err = err or sys.stderr
    opts = {}
    keep = False
    bad = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--keep-prev":
            keep = True
        elif a in ("--dir", "--from-dir", "--manifest") and i + 1 < len(args) and a not in opts:
            opts[a] = args[i + 1]
            i += 1
        else:
            bad = True
        i += 1
    if bad or "--dir" not in opts or ("--from-dir" in opts) == ("--manifest" in opts):
        print("사용법: sheltie.py web-install --dir <폴더> (--from-dir <폴더> | --manifest <매니페스트>) [--keep-prev]",
              file=err)
        return 2
    try:
        if "--from-dir" in opts:
            files = web_files_from_dir(opts["--from-dir"])
        else:
            files = web_files_from_manifest(opts["--manifest"])
            if files is None:
                print(tr("웹 화면 파일이 릴리스에 없어 그대로 둔다", "No web files in this release, left as is"), file=out)
                return 3
        install_web(opts["--dir"], files, keep_prev=keep)
    except (OSError, ValueError) as e:
        print(tr("웹 화면 파일을 두지 못했다(그대로 둠): %s", "Could not place the web files (left as is): %s") % e, file=err)
        return 1
    print(tr("웹 화면 파일 %d개: %s", "Web files: %d in %s") % (len(files), opts["--dir"]), file=out)
    return 0


def web_local_url(cfg):
    """이 PC 브라우저용 주소. 127.0.0.1에 열리면 localhost(웹 화면이 그 출처에 토큰을 저장한다)."""
    bind = cfg.get("bind") or "127.0.0.1"
    host = "localhost" if bind == "127.0.0.1" else bind
    return "http://%s:%d/" % (host, int(cfg.get("port") or 8790))


def cmd_web(out=None, cfg=None, runner=None):
    """웹 화면 주소 출력. 토큰은 출력하지 않는다(설정 파일 위치만)."""
    out = out or sys.stdout
    cfg = cfg or load_config()
    print(tr("PC 웹 화면: %s", "PC web view: %s") % web_local_url(cfg), file=out)
    try:
        remote = server_public_url(cfg, runner=runner)
    except Exception:  # noqa: BLE001  tailscale이 없거나 응답이 이상해도 로컬 주소는 보여 준다
        remote = None
    if remote:
        print(tr("다른 기기(Tailscale): %s/", "Other devices (Tailscale): %s/") % remote.rstrip("/"), file=out)
    print(tr("처음 열면 토큰을 붙여 넣는다: %s 의 token 값(폰 앱과 같은 토큰)",
             "On first open, paste the token: the token value in %s (same token as the phone app)")
          % (cfg.get("_path") or "~/.config/sheltie/config.json"), file=out)
    return 0


ROUTES = [
    ("GET", re.compile(r"^/api/health$"), "health"),
    ("GET", re.compile(r"^/api/terminals$"), "terminals"),
    ("GET", re.compile(r"^/api/terminals/([^/]+)/screen$"), "screen"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/answer$"), "answer"),
    ("GET", re.compile(r"^/api/terminals/([^/]+)/prompt$"), "prompt"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/prompt/answer$"), "prompt_answer"),
    ("GET", re.compile(r"^/api/terminals/([^/]+)/transcript$"), "transcript"),
    ("GET", re.compile(r"^/api/terminals/([^/]+)/attachment$"), "attachment"),
    ("GET", re.compile(r"^/api/desktop-sessions/([^/]+)$"), "desktop_session"),
    ("GET", re.compile(r"^/api/folders$"), "folders"),
    ("GET", re.compile(r"^/api/files$"), "files"),
    ("GET", re.compile(r"^/api/files/raw$"), "file_raw"),
    ("POST", re.compile(r"^/api/uploads$"), "upload"),
    ("GET", re.compile(r"^/api/agents/catalog$"), "agent_catalog"),
    ("POST", re.compile(r"^/api/agents$"), "agents"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/keys$"), "keys"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/send$"), "send"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/cancel$"), "cancel"),
    ("POST", re.compile(r"^/api/terminals/([^/]+)/config$"), "config"),
    ("POST", re.compile(r"^/api/devices$"), "add_device"),
    ("DELETE", re.compile(r"^/api/devices$"), "delete_device"),
    ("POST", re.compile(r"^/api/live-activity$"), "live_activity"),
    ("DELETE", re.compile(r"^/api/live-activity$"), "delete_live_activity"),
    ("GET", re.compile(r"^/api/usage$"), "usage"),
    ("GET", re.compile(r"^/api/push/status$"), "push_status"),
    ("POST", re.compile(r"^/api/push/test$"), "push_test"),
    ("POST", re.compile(r"^/hook/(claude|codex|qwen|opencode|agy)$"), "hook"),
    ("POST", re.compile(r"^/hook/(claude|codex|qwen|opencode|agy)/wait$"), "hook_wait"),
]


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "Sheltie"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 요청 줄만(헤더·본문 없음). 쿼리의 토큰 같은 값은 가린다
        log.info("%s %s", self.client_address[0], redact_log(fmt % args))

    def _static(self, path):
        """GET 정적 웹 파일(토큰 없음). 규칙에 맞는 이름만, web/ 밖(..·심볼릭 링크)은 404."""
        root = getattr(self.server, "web_dir", None) or web_root()
        rel = "index.html" if path == "/" else path[1:]
        hdr = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": WEB_CSP,
               "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}

        def plain(code, text):
            data = text.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in hdr.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        if not web_rel_ok(rel):
            return plain(404, "not found\n")
        try:
            real_root = os.path.realpath(root)
        except OSError:
            real_root = None
        if not real_root or not os.path.isdir(real_root):
            return plain(404, WEB_MISSING_TEXT % root if rel == "index.html" else "not found\n")
        full = os.path.join(real_root, *rel.split("/"))
        # 웹 폴더 안의 심볼릭 링크(파일·폴더)는 따라가지 않는다: 실제 경로가 이름 그대로여야 한다
        if os.path.normcase(os.path.realpath(full)) != os.path.normcase(full):
            return plain(404, "not found\n")
        try:
            fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        except OSError:
            return plain(404, "not found\n")
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > WEB_MAX_FILE:
                return plain(404, "not found\n")
            data = f.read(WEB_MAX_FILE + 1)
        etag = '"%x-%x"' % (len(data), st.st_mtime_ns)
        ext = os.path.splitext(rel)[1]
        cache = "no-cache" if ext in (".html", ".css", ".js") else "max-age=86400"
        not_modified = etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]
        self.send_response(304 if not_modified else 200)
        self.send_header("Content-Type", WEB_TYPES[ext])
        self.send_header("Content-Length", "0" if not_modified else str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", etag)
        for k, v in hdr.items():
            self.send_header(k, v)
        self.end_headers()
        if not not_modified:
            self.wfile.write(data)
        return None

    def _reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        expected = self.server.app.cfg.get("token") or ""
        h = self.headers.get("Authorization") or ""
        if not expected or not h.startswith("Bearer "):
            return False
        return hmac.compare_digest(h[7:].strip().encode("utf-8"), expected.encode("utf-8"))

    def _reply_empty(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _client_alive(self):
        """붙잡은 훅 요청의 클라이언트가 아직 붙어 있나. 훅 프로세스가 죽으면(PC에서 먼저 답함) 소켓이 EOF로 읽힌다."""
        sock = self.connection
        try:
            r, _, _ = select.select([sock], [], [], 0)
            if not r:
                return True
            return bool(sock.recv(1, socket.MSG_PEEK))
        except (OSError, ValueError):
            return False

    def _body(self, limit=MAX_BODY):
        cl = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "chunked_not_supported")
        if not cl:
            return {}
        try:
            n = int(cl)
        except ValueError:
            raise ApiError(400, "bad_length")
        if n < 0:
            raise ApiError(400, "bad_length")
        if n > limit:
            raise ApiError(413, "too_large")
        raw = self.rfile.read(n)
        if not raw:
            return {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "bad_json")
        if not isinstance(body, dict):
            raise ApiError(400, "bad_json")
        return body

    def _io_timeout(self):
        """업로드·다운로드 동안 소켓 timeout(진전 없는 시간). 이전 값을 돌려준다."""
        prev = self.connection.gettimeout()
        self.connection.settimeout(FILE_IO_TIMEOUT)
        return prev

    def _reply_bytes(self, data, name):
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _reply_file(self, fd, size, real):
        """파일 바이트를 그대로. 여는 사이 파일이 줄면 연결을 끊어 앱이 덜 받은 것을 알게 한다.
        헤더를 보낸 뒤의 오류(timeout·읽기 오류·앱이 닫음)는 JSON을 덧붙이지 않고 연결만 닫는다."""
        ctype = mimetypes.guess_type(os.path.basename(real))[0] or "application/octet-stream"
        prev = self._io_timeout()
        try:
            with os.fdopen(fd, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                left = size
                try:
                    while left > 0:
                        b = f.read(min(left, 1 << 20))
                        if not b:
                            self.close_connection = True
                            break
                        self.wfile.write(b)
                        left -= len(b)
                except (BrokenPipeError, ConnectionResetError):  # 앱이 받다가 닫음(미리보기 취소)
                    self.close_connection = True
                except Exception:  # noqa: BLE001  timeout·읽기 오류: 이미 200을 보냈으니 끊기만
                    log.warning("파일 전송 중단: %s", os.path.basename(real), exc_info=True)
                    self.close_connection = True
        finally:
            try:
                self.connection.settimeout(prev)
            except OSError:
                pass

    def _upload(self, app, query):
        """POST /api/uploads?name=: 본문이 파일 바이트. Content-Length 필수, FILE_MAX까지."""
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ApiError(400, "chunked_not_supported")
            cl = self.headers.get("Content-Length")
            if not cl:
                raise ApiError(411, "length_required")
            try:
                n = int(cl)
            except ValueError:
                raise ApiError(400, "bad_length")
            if n <= 0:
                raise ApiError(400, "empty")
            if n > FILE_MAX:
                raise ApiError(413, "too_large", max=FILE_MAX)
            prev = self._io_timeout()
            try:
                res = app.api_upload((query.get("name") or [""])[0], n, self.rfile)
            finally:
                try:
                    self.connection.settimeout(prev)
                except OSError:
                    pass
        except BaseException:
            # 안 읽은 본문이 다음 요청으로 읽히지 않게(ApiError·timeout·OSError 모두). 부분 파일은 save_upload가 지운다.
            self.close_connection = True
            raise
        return self._reply(200, res)

    def _handle(self, method):
        app = self.server.app
        try:
            if method == "GET":
                spath = self.path.split("?", 1)[0].split("#", 1)[0]  # urlsplit은 //로 시작하면 앞을 호스트로 읽는다
                if not spath.startswith(("/api/", "/hook/")) and spath not in ("/api", "/hook"):
                    return self._static(spath)  # 웹 화면 파일: 토큰 없이(비밀이 없다)
            if not self._authorized():
                self.close_connection = True
                return self._reply(401, {"error": "unauthorized"})
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)
            for m, rx, name in ROUTES:
                mt = rx.match(path)
                if not mt:
                    continue
                if m != method:
                    continue
                if name in ("hook", "hook_wait"):
                    # 훅은 이 PC의 에이전트만 보낸다: tailscale serve(폰 쪽 프록시)를 거쳐 온 요청은 거절
                    if any(self.headers.get(h) is not None for h in HOOK_PROXY_HEADERS):
                        self.close_connection = True
                        return self._reply(403, {"error": "forbidden"})
                    if name == "hook_wait":
                        res = app.hook_wait(mt.group(1), self._body(HOOK_MAX_BODY), self._client_alive,
                                            lambda obj: self._reply(200, obj))
                    else:
                        res = app.hook_event(mt.group(1), self._body(HOOK_MAX_BODY), self._client_alive)
                    if res is HOOK_WRITTEN:
                        return None
                    if res is HOOK_NO_REPLY:
                        self.close_connection = True
                        return None
                    if res is None:
                        return self._reply_empty()
                    return self._reply(200, res)
                if name == "upload":
                    return self._upload(app, query)
                if name == "file_raw":
                    fd, size, real = app.api_file_raw((query.get("path") or [""])[0])
                    return self._reply_file(fd, size, real)
                if name == "attachment":
                    res = app.api_attachment(urllib.parse.unquote(mt.group(1)), (query.get("ref") or [""])[0])
                    if res[0] == "bytes":
                        return self._reply_bytes(res[1], res[2])
                    return self._reply_file(res[1], res[2], res[3])
                body = self._body() if method in ("POST", "DELETE") else {}
                tid = urllib.parse.unquote(mt.group(1)) if mt.groups() else None
                if name == "health":
                    res = {"ok": True, "name": machine_name(), "started": round(PROCESS_STARTED, 3),
                           "server_version": SERVER_VERSION}
                    res.update(getattr(app, "hc_version", None) or {})
                    if app.cfg.get("push_relay_url"):
                        res["push_relay_url"] = app.cfg["push_relay_url"]
                    if app.cfg.get("fcm_relay_url"):
                        # Android 앱은 이 주소로 등록한다(APNs 직접 모드여도 fcm은 중계를 쓴다).
                        res["fcm_relay_url"] = app.cfg["fcm_relay_url"]
                    if app.cfg.get("push_relay_url") or app.cfg.get("fcm_relay_url"):
                        res["relay_resign"] = app.devices.relay_resign()
                    res["push"] = app.push_health((query.get("device") or [None])[0])
                elif name == "terminals":
                    res = app.api_terminals()
                elif name == "screen":
                    res = app.api_screen(tid, (query.get("lines") or [None])[0],
                                         (query.get("since") or [None])[0], (query.get("wait") or [None])[0])
                elif name == "answer":
                    res = app.api_answer(tid, body)
                elif name == "prompt":
                    res = app.api_prompt(tid)
                elif name == "prompt_answer":
                    res = app.api_prompt_answer(tid, body)
                elif name == "transcript":
                    res = app.api_transcript(tid, (query.get("limit") or [None])[0])
                elif name == "desktop_session":
                    res = app.api_desktop_session(tid)
                elif name == "folders":
                    res = app.api_folders((query.get("path") or [""])[0])
                elif name == "files":
                    res = app.api_files((query.get("path") or [""])[0])
                elif name == "agent_catalog":
                    res = app.api_agent_catalog()
                elif name == "agents":
                    res = app.api_agents(body)
                elif name == "keys":
                    res = app.api_keys(tid, body)
                elif name == "send":
                    res = app.api_send(tid, body)
                elif name == "cancel":
                    res = app.api_cancel(tid)
                elif name == "config":
                    res = app.api_config(tid, body)
                elif name == "add_device":
                    res = app.api_add_device(body)
                elif name == "live_activity":
                    res = app.api_live_activity(body)
                elif name == "delete_live_activity":
                    res = app.api_delete_live_activity(body)
                elif name == "usage":
                    res = api_usage(query)
                elif name == "push_status":
                    res = app.api_push_status((query.get("device") or [None])[0])
                elif name == "push_test":
                    res = app.api_push_test(body)
                else:
                    res = app.api_delete_device(body)
                return self._reply(200, res)
            # 경로 안에 슬래시가 더 있는 id(원격 machine/t7 등)는 여기서 걸린다.
            if path.startswith("/api/terminals/"):
                return self._reply(400, {"error": "bad_id"})
            return self._reply(404, {"error": "no_route"})
        except ApiError as e:
            if e.code == 413:
                self.close_connection = True
            return self._reply(e.code, e.body)
        except Exception:  # noqa: BLE001
            log.exception("요청 처리 오류")
            return self._reply(500, {"error": "internal"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # Windows의 SO_REUSEADDR는 다른 프로세스가 같은 포트를 같이 잡게 한다(포트 가로채기).
    allow_reuse_address = not IS_WINDOWS


def check_bind(bind):
    try:
        ip = ipaddress.ip_address(bind)
    except ValueError:
        raise ValueError("bind는 IP 주소여야 한다: %r" % bind)
    if ip == ipaddress.ip_address("127.0.0.1") or (ip.version == 4 and ip in TAILSCALE_NET):
        return ip
    raise ValueError("bind %s 거부: Tailscale(100.64.0.0/10) 또는 127.0.0.1만 허용" % bind)


def make_server(app, bind, port):
    check_bind(bind)
    srv = Server((bind, port), Handler)
    srv.app = app
    return srv


class PortTaken(Exception):
    """같은 설정(토큰)의 Sheltie 서버가 이미 그 포트에서 답한다."""


def sheltie_running(cfg, timeout=3):
    """같은 설정의 Sheltie 서버가 cfg의 주소·포트에서 /api/health에 답하면 True."""
    host = cfg["bind"] if cfg["bind"] not in ("", "0.0.0.0", "::") else "127.0.0.1"
    url = "http://%s:%d/api/health" % ("[%s]" % host if ":" in host else host, cfg["port"])
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + cfg["token"]})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
            return r.status == 200 and json.loads(r.read(4096) or b"{}").get("ok") is True
    except (OSError, ValueError, http.client.HTTPException):
        return False


def make_server_retry(app, bind, port, sleep=time.sleep, attempts=None, taken=None):
    """부팅 직후 Tailscale IP가 아직 없으면 bind가 실패하므로 10초마다 다시 시도한다.
    taken()이 True면(같은 설정의 서버가 이미 그 포트에서 답한다) 기다리지 않고 PortTaken: Windows 작업의 1분 반복 트리거나
    끝나지 않은 이전 실행이 띄운 두 번째 서버가 포트를 기다리다 옛 코드로 포트를 잡지 않게."""
    check_bind(bind)
    n = 0
    while True:
        try:
            return make_server(app, bind, port)
        except OSError as e:
            n += 1
            if taken is not None and taken():
                raise PortTaken("%s:%d" % (bind, port))
            if attempts is not None and n >= attempts:
                raise
            log.warning("bind %s:%d 실패(%s), %d초 뒤 재시도", bind, port, e.strerror or e, BIND_RETRY)
            sleep(BIND_RETRY)


# ---------------------------------------------------------------- 자동 업데이트
# 매니페스트(JSON {"version": "X.Y.Z", "files": {파일 이름: sha256}})를 보고 지금보다 높은 버전이면 파일을 받아
# 해시·문법·버전 줄을 확인한 뒤, 받은 설치기를 --update(Windows -Update)로 서버와 분리된 프로세스로 띄운다.
# 교체·재시작·되돌리기는 설치기가 하고 결과를 설정 폴더의 update_status.json에 남긴다. 서버는 그 파일을 읽어
# 실패한 버전을 update_state.json에 적고 다시 받지 않는다. 설정 auto_update가 false면 아무것도 하지 않는다.
UPDATE_MANIFEST_URL = "https://github.com/hyperfocuslab/sheltie/releases/latest/download/manifest.json"
UPDATE_FIRST_DELAY = 600  # 서버 시작 뒤 첫 확인까지(초)
UPDATE_INTERVAL = 24 * 3600  # 그 뒤 확인 간격(초). 여기에 간격의 5%까지 임의 지연을 더한다
UPDATE_BUSY_RETRY = 900  # 승인·질문 대기 세션이 있어 미뤘을 때 다시 볼 때까지(초)
UPDATE_ATTEMPT_GRACE = 3600  # 띄운 설치기가 결과 없이 이만큼 지나면 실패로 본다(서버가 다시 뜰 때는 바로 본다)
UPDATE_STATUS_FILE = "update_status.json"  # 설치기 --update가 쓰는 결과. install.sh·install.ps1과 같은 이름(테스트가 비교)
UPDATE_STATE_FILE = "update_state.json"  # 서버가 쓰는 상태(실패한 버전, 띄운 버전)
UPDATE_LOG_NAME = "sheltie-update.log"  # 설치기 출력(서버 로그 폴더)
UPDATE_FILE_NAMES = ("sheltie.py", "install.sh", "install.ps1")
UPDATE_MAX_MANIFEST = 64 * 1024
UPDATE_MAX_FILE = 8 * 1024 * 1024
UPDATE_TIMEOUT = 30
VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$")
SERVER_VERSION_LINE_RE = re.compile(r'^SERVER_VERSION = "([^"\r\n]*)"[ \t]*\r?$', re.M)  # CRLF 파일(Windows 체크아웃)도
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
# 매니페스트 서명(ed25519). 릴리스는 manifest.json 원문 바이트에 대한 서명을 manifest.json.sig(base64)로 같이 올린다
# (ops/sign_manifest.py, 개인키는 릴리스 맥의 키체인에만). 이 목록의 키 하나로라도 검증되면 받는다. 키를 바꿀 때는 새 키를
# 더한 릴리스를 먼저 내고, 모두 그 버전으로 바뀐 뒤 옛 키를 뺀다.
UPDATE_PUBLIC_KEYS = (
    "2cc041508a2085cce6834fab14e45679b2b13fc84a051fc70ac0e80469acd23e",
)
UPDATE_SIG_SUFFIX = ".sig"
UPDATE_MAX_SIG = 1024
UPDATE_TRANSIENT_TRIES = 3  # 일시적 실패(응답 시간 초과·포트 사용 중·쓰기 실패)를 이만큼 겪은 버전은 다시 받지 않는다
UPDATE_STARTS_FILE = "update_starts.json"  # 업데이트 직후 서버 시작 시각들(시작하자마자 죽는 릴리스 감지)
UPDATE_CRASH_STARTS = 3  # 업데이트 뒤 UPDATE_WATCH 안에, UPDATE_CRASH_WINDOW 동안 이만큼 시작하면 이전 버전으로 되돌린다
UPDATE_CRASH_WINDOW = 600
UPDATE_WATCH = 3600  # 업데이트 뒤 이만큼 무사하면 시작 기록을 지운다
UPDATE_CRASH_EXIT = 75  # 되돌린 뒤 끝낼 때 코드. 맥은 launchd KeepAlive, Windows는 작업의 1분 반복 트리거가 다시 띄운다


# ---- ed25519 검증·서명(RFC 8032 5.1, 표준 라이브러리만). 서명은 ops/sign_manifest.py가 쓴다.
_ED_P = 2 ** 255 - 19
_ED_Q = 2 ** 252 + 27742317777372353535851937790883648493
_ED_D = -121665 * pow(121666, _ED_P - 2, _ED_P) % _ED_P
_ED_SQRT_M1 = pow(2, (_ED_P - 1) // 4, _ED_P)


def _ed_add(a, b):
    p = _ED_P
    x = (a[1] - a[0]) * (b[1] - b[0]) % p
    y = (a[1] + a[0]) * (b[1] + b[0]) % p
    c = 2 * a[3] * b[3] * _ED_D % p
    d = 2 * a[2] * b[2] % p
    e, f, g, h = y - x, d - c, d + c, y + x
    return (e * f % p, g * h % p, f * g % p, e * h % p)


def _ed_mul(s, pt):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _ed_add(q, pt)
        pt = _ed_add(pt, pt)
        s >>= 1
    return q


def _ed_equal(a, b):
    p = _ED_P
    return (a[0] * b[2] - b[0] * a[2]) % p == 0 and (a[1] * b[2] - b[1] * a[2]) % p == 0


def _ed_recover_x(y, sign):
    p = _ED_P
    if y >= p:
        return None
    x2 = (y * y - 1) * pow(_ED_D * y * y + 1, p - 2, p) % p
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (p + 3) // 8, p)
    if (x * x - x2) % p:
        x = x * _ED_SQRT_M1 % p
    if (x * x - x2) % p:
        return None
    if (x & 1) != sign:
        x = p - x
    return x


_ED_GY = 4 * pow(5, _ED_P - 2, _ED_P) % _ED_P
_ED_GX = _ed_recover_x(_ED_GY, 0)
_ED_G = (_ED_GX, _ED_GY, 1, _ED_GX * _ED_GY % _ED_P)


def _ed_compress(pt):
    zi = pow(pt[2], _ED_P - 2, _ED_P)
    x, y = pt[0] * zi % _ED_P, pt[1] * zi % _ED_P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _ed_decompress(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _ed_recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _ED_P)


def _ed_hint(b):
    return int.from_bytes(hashlib.sha512(b).digest(), "little") % _ED_Q


def _ed_expand(secret):
    if len(secret) != 32:
        raise ValueError("ed25519 개인키는 32바이트")
    h = hashlib.sha512(secret).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def ed25519_public_key(secret):
    """32바이트 개인키(seed) → 32바이트 공개키."""
    return _ed_compress(_ed_mul(_ed_expand(secret)[0], _ED_G))


def ed25519_sign(secret, msg):
    a, prefix = _ed_expand(secret)
    pub = _ed_compress(_ed_mul(a, _ED_G))
    r = _ed_hint(prefix + msg)
    rs = _ed_compress(_ed_mul(r, _ED_G))
    s = (r + _ed_hint(rs + pub + msg) * a) % _ED_Q
    return rs + s.to_bytes(32, "little")


def ed25519_verify(public, msg, sig):
    """서명이 맞으면 True. 형식이 틀린 입력도 False(예외 없음)."""
    if not isinstance(public, bytes) or not isinstance(sig, bytes) or len(public) != 32 or len(sig) != 64:
        return False
    a = _ed_decompress(public)
    r = _ed_decompress(sig[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= _ED_Q:
        return False
    h = _ed_hint(sig[:32] + public + msg)
    return _ed_equal(_ed_mul(s, _ED_G), _ed_add(r, _ed_mul(h, a)))


def verify_manifest_sig(data, sig_text, keys=None):
    """manifest.json 원문(data)과 manifest.json.sig 내용(base64 한 줄)을 공개키 목록으로 검증한다. 맞으면 True."""
    try:
        sig = base64.b64decode(sig_text.strip(), validate=True)
    except (ValueError, TypeError):
        return False
    for k in (UPDATE_PUBLIC_KEYS if keys is None else keys):
        try:
            pub = bytes.fromhex(k)
        except (ValueError, TypeError):
            continue
        if ed25519_verify(pub, data, sig):
            return True
    return False


def parse_version(v):
    """"X.Y.Z" → (X, Y, Z). 형식이 다르면 None."""
    m = VERSION_RE.match(v) if isinstance(v, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def check_update_url(url):
    """매니페스트 위치 검사. https, 로컬 시험용 http://127.0.0.1·localhost, 또는 로컬 절대 경로만. 반환 (종류, 값)."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("update_url이 비었다")
    if "://" not in url:
        p = os.path.expanduser(url)
        if not is_abs_path(p):
            raise ValueError("update_url 거부: 로컬 파일은 절대 경로만: %r" % url)
        return ("file", p)
    u = urllib.parse.urlsplit(url)
    u.port  # 포트가 숫자가 아니면 ValueError
    ok = u.hostname and (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")))
    if not ok or u.username or u.password or u.query or u.fragment:
        raise ValueError("update_url 거부: https://만 허용(로컬 시험은 http://127.0.0.1·localhost, 로컬 절대 경로): %r" % url)
    return ("url", url)


def update_sibling(src, name):
    """매니페스트와 같은 곳의 파일 위치."""
    kind, loc = src
    if kind == "file":
        return (kind, os.path.join(os.path.dirname(loc), name))
    return (kind, urllib.parse.urljoin(loc, name))


class _UpdateRedirect(urllib.request.HTTPRedirectHandler):
    """https(로컬 시험 주소는 같은 http 호스트)로만 넘어간다. GitHub 릴리스는 https 저장소로 넘긴다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        old = urllib.parse.urlsplit(req.full_url)
        if not (new.scheme == "https" or (new.scheme == old.scheme == "http" and new.hostname == old.hostname
                                          and new.hostname in ("127.0.0.1", "localhost"))):
            raise urllib.error.HTTPError(req.full_url, code, "https가 아닌 곳으로 넘기기 거부: %s" % newurl,
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def update_fetch(src, limit):
    """src(check_update_url 모양)의 내용(bytes). limit보다 크면 ValueError."""
    kind, loc = src
    if kind == "file":
        with open(loc, "rb") as f:
            data = f.read(limit + 1)
    else:
        opener = urllib.request.build_opener(_UpdateRedirect)
        req = urllib.request.Request(loc, headers={"User-Agent": "sheltie-server/%s" % SERVER_VERSION})
        with opener.open(req, timeout=UPDATE_TIMEOUT) as r:
            data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("너무 크다(%d바이트 넘음): %s" % (limit, loc))
    return data


def parse_manifest(data):
    """매니페스트 bytes → (버전, {파일 이름: sha256}). 모르는 파일 이름은 버린다. 형식이 다르면 ValueError."""
    try:
        m = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("매니페스트가 JSON이 아니다")
    if not isinstance(m, dict):
        raise ValueError("매니페스트가 객체가 아니다")
    v = m.get("version")
    if parse_version(v) is None:
        raise ValueError("매니페스트 버전 형식이 다르다: %r" % (v,))
    files = m.get("files")
    if not isinstance(files, dict):
        raise ValueError("매니페스트에 files가 없다")
    out = {}
    # 웹 화면 파일(web/<경로>)은 이름 규칙에 맞는 것만. 예전 서버는 이 항목을 모르고 버린다(호환).
    names = list(UPDATE_FILE_NAMES) + sorted(
        k for k in files if isinstance(k, str) and k.startswith(WEB_MANIFEST_PREFIX)
        and web_rel_ok(k[len(WEB_MANIFEST_PREFIX):]))
    for name in names:
        if name not in files:
            continue
        h = files[name]
        if not isinstance(h, str) or not SHA256_RE.match(h):
            raise ValueError("매니페스트 해시 형식이 다르다: %s" % name)
        out[name] = h
    if sum(1 for k in out if k.startswith(WEB_MANIFEST_PREFIX)) > WEB_MAX_FILES:
        raise ValueError("매니페스트의 웹 파일이 너무 많다")
    return v, out


def installed_server_dir():
    """설치기가 서버 파일을 두는 폴더(install.sh DATA_DIR, install.ps1 $DATA)."""
    if IS_WINDOWS:
        return os.path.join(_local_appdata(), "sheltie")
    return os.path.expanduser("~/.local/share/sheltie")


def spawn_installer(installer, server_file, log_path, windows=None):
    """받은 설치기를 --update로 띄운다. 서버가 내려가도(launchd bootout·kickstart -k, 작업 스케줄러 /End) 살아남게
    맥은 새 세션(프로세스 그룹 밖), Windows는 새 프로세스 그룹 + 숨은 콘솔(+가능하면 작업 개체 밖)로. 출력은 log_path에.
    Windows: DETACHED_PROCESS로 띄운 powershell 5.1은 아무것도 안 하고 0으로 끝난다(7950 실측). CREATE_NO_WINDOW는 돌고,
    작업 스케줄러 작업은 밖으로 나가기(CREATE_BREAKAWAY_FROM_JOB)를 거부하지만 /End 뒤에도 이 자식은 산다(7950 실측)."""
    windows = IS_WINDOWS if windows is None else windows
    env = dict(os.environ)
    env["SHELTIE_SRC"] = server_file
    # 받은 웹 화면 파일(서버 파일 옆 web/, 해시 확인됨). 없으면(예전 매니페스트) 넘기지 않는다: 설치기가 릴리스에서 직접 받아 본다.
    env.pop("SHELTIE_WEB", None)
    web = os.path.join(os.path.dirname(server_file), WEB_DIR_NAME)
    if os.path.isdir(web):
        env["SHELTIE_WEB"] = web
    os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
    with open(log_path, "wb") as out:
        kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, close_fds=True,
                  cwd=os.path.dirname(installer), env=env)
        if windows:
            ps = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0",
                              "powershell.exe")
            argv = [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", installer, "-Update"]
            flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            try:
                return subprocess.Popen(argv, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
            except OSError:  # 작업 개체가 밖으로 나가기를 막으면(ERROR_ACCESS_DENIED) 그대로 띄운다
                return subprocess.Popen(argv, creationflags=flags, **kw)
        return subprocess.Popen(["/bin/sh", installer, "--update"], start_new_session=True, **kw)


def _cfg_seconds(v, default):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else default


class Updater:
    """자동 업데이트 확인기. check_once는 한 번 보고 결과 낱말을 돌려준다(시험용).
    startup_guard는 서버 시작 때 한 번: 업데이트 직후 짧은 시간에 여러 번 다시 뜨면(뜨자마자 죽는 릴리스) 이전 버전으로 되돌린다."""

    def __init__(self, cfg, busy=None, fetch=None, spawn=None, server_file=None, install_dir=None, log_path=None,
                 windows=None, version=None, rand=random.random, wall=time.time, public_keys=None):
        self.cfg_enabled = cfg.get("auto_update", True) is not False
        self.url = cfg.get("update_url") or UPDATE_MANIFEST_URL
        self.first_delay = _cfg_seconds(cfg.get("update_first_check_sec"), UPDATE_FIRST_DELAY)
        self.interval = _cfg_seconds(cfg.get("update_interval_sec"), UPDATE_INTERVAL)
        self.busy = busy or (lambda: False)
        self.fetch = fetch or update_fetch
        self.spawn = spawn or spawn_installer
        self.server_file = os.path.abspath(server_file or __file__)
        self.install_dir = install_dir or installed_server_dir()
        self.work = os.path.join(os.path.dirname(self.server_file), "update")
        self.log_path = log_path or os.path.join(
            os.path.dirname(os.path.expanduser(os.environ.get("SHELTIE_LOG") or default_log_path())), UPDATE_LOG_NAME)
        self.windows = IS_WINDOWS if windows is None else windows
        self.version = version or SERVER_VERSION
        self.rand = rand
        self.wall = wall
        self.public_keys = UPDATE_PUBLIC_KEYS if public_keys is None else tuple(public_keys)
        self.state_path = os.path.join(cfg["_dir"], UPDATE_STATE_FILE)
        self.status_path = os.path.join(cfg["_dir"], UPDATE_STATUS_FILE)
        self.starts_path = os.path.join(cfg["_dir"], UPDATE_STARTS_FILE)
        self.status_done = False  # 이 프로세스에서 시작 때 결과 파일을 이미 읽었다(startup_guard)

    def installed(self):
        """설치기가 깐 서버 파일인가. 저장소에서 바로 띄운 서버는 설치기가 바꾸는 파일이 아니라 업데이트하지 않는다."""
        nc = os.path.normcase
        return nc(os.path.realpath(os.path.dirname(self.server_file))) == nc(os.path.realpath(self.install_dir))

    def enabled(self):
        return self.cfg_enabled and self.installed()

    def load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        if not isinstance(st, dict):
            st = {}

        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        failed = st.get("failed")
        failed = [v for v in failed if parse_version(v)] if isinstance(failed, list) else []
        att = st.get("attempted")
        att = att if parse_version(att) else None
        retries = st.get("retries")
        retries = {k: v for k, v in retries.items() if parse_version(k) and isinstance(v, int) and not isinstance(v, bool)
                   and v > 0} if isinstance(retries, dict) else {}
        up = st.get("updated")
        up = ({"to": up["to"], "from": up.get("from") if parse_version(up.get("from")) else None, "at": up["at"]}
              if isinstance(up, dict) and parse_version(up.get("to")) and num(up.get("at")) is not None else None)
        fe = st.get("fetch_errors")
        fe = ({"day": fe["day"], "n": fe["n"], "warned": fe.get("warned") is True}
              if isinstance(fe, dict) and isinstance(fe.get("day"), str) and isinstance(fe.get("n"), int) else None)
        return {"failed": failed, "attempted": att, "attempted_at": num(st.get("attempted_at")) if att else None,
                "retries": retries, "updated": up, "fetch_errors": fe}

    def save_state(self, st):
        write_private(self.state_path, st)

    def _mark_failed(self, st, v):
        st["retries"].pop(v, None)
        if v not in st["failed"]:
            st["failed"].append(v)
            del st["failed"][:-50]

    def _transient(self, st, v, what):
        """일시적 실패 한 번. UPDATE_TRANSIENT_TRIES번째면 실패한 버전으로 적는다."""
        n = st["retries"].get(v, 0) + 1
        if n >= UPDATE_TRANSIENT_TRIES:
            log.warning("업데이트 %s: %s(%d번째). 이 버전은 다시 받지 않는다(설치기 출력: %s)", v, what, n, self.log_path)
            self._mark_failed(st, v)
        else:
            st["retries"][v] = n
            log.warning("업데이트 %s: %s(%d/%d번째). 다음 확인 때 다시 한다(설치기 출력: %s)", v, what, n,
                        UPDATE_TRANSIENT_TRIES, self.log_path)

    def _log_tail(self, n=20):
        try:
            with open(self.log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 8192))
                lines = f.read().decode("utf-8", "replace").splitlines()[-n:]
        except OSError:
            return
        for line in lines:
            log.warning("  설치기: %s", line)

    def _updated(self, st, v, frm, at):
        st["updated"] = {"to": v, "from": frm if parse_version(frm) else None, "at": at}
        st["retries"].pop(v, None)

    def process_status(self, startup=False):
        """설치기가 남긴 결과를 읽어 실패한 버전을 기록한다. 결과 없이 띄운 버전만 남았으면, 서버가 다시 떴을 때(startup)나
        띄운 지 UPDATE_ATTEMPT_GRACE가 지났을 때 지금 버전과 비교해 판단한다(아직 도는 설치기를 실패로 치지 않게).
        일시적 실패(transient: true, 결과 없이 끝남)는 UPDATE_TRANSIENT_TRIES번째에야 실패한 버전으로 적는다."""
        st = self.load_state()
        before = json.dumps(st, sort_keys=True)
        res = None
        if os.path.exists(self.status_path):
            try:
                with open(self.status_path, encoding="utf-8-sig") as f:
                    res = json.load(f)
            except (OSError, ValueError):
                res = None
            if not isinstance(res, dict):
                log.warning("업데이트 결과 파일을 읽지 못했다: %s", self.status_path)
                res = {}
            try:
                os.unlink(self.status_path)
            except OSError:
                pass
        if res is not None:
            v = res.get("version")
            if not parse_version(v):
                v = st["attempted"]
            if res.get("result") == "ok":
                log.info("업데이트 완료: %s → %s", res.get("from"), v)
                if v:
                    at = res.get("time")
                    at = at if isinstance(at, (int, float)) and not isinstance(at, bool) else self.wall()
                    self._updated(st, v, res.get("from"), at)
            elif res.get("transient") is True and v:
                self._transient(st, v, "설치기 일시적 실패(%s): %s" % (res.get("result"), res.get("reason")))
                self._log_tail()
            else:
                log.warning("업데이트 실패(%s): %s → %s, 이유: %s. 이 버전은 다시 받지 않는다(설치기 출력: %s)",
                            res.get("result"), res.get("from"), v, res.get("reason"), self.log_path)
                self._log_tail()
                if v:
                    self._mark_failed(st, v)
            st["attempted"] = st["attempted_at"] = None
        elif st["attempted"] and (startup or st["attempted"] == self.version or st["attempted_at"] is None
                                  or self.wall() - st["attempted_at"] > UPDATE_ATTEMPT_GRACE):
            if st["attempted"] == self.version:
                log.info("업데이트 완료: 지금 서버 %s", self.version)
                self._updated(st, self.version, None, self.wall())
            else:
                self._transient(st, st["attempted"], "설치기가 결과 없이 끝났다(지금 서버 %s)" % self.version)
                self._log_tail()
            st["attempted"] = st["attempted_at"] = None
        if json.dumps(st, sort_keys=True) != before:
            self.save_state(st)
        return st

    # ---- 뜨자마자 죽는 릴리스
    def _load_starts(self):
        try:
            with open(self.starts_path, encoding="utf-8") as f:
                v = json.load(f)
        except (OSError, ValueError):
            return []
        return [t for t in v if isinstance(t, (int, float)) and not isinstance(t, bool)] if isinstance(v, list) else []

    def _clear_starts(self):
        try:
            os.unlink(self.starts_path)
        except OSError:
            pass

    def _prev_version(self):
        """되돌릴 이전 서버 파일(.prev)의 SERVER_VERSION. 없거나 못 읽으면 None."""
        try:
            with open(self.server_file + ".prev", "rb") as f:
                m = SERVER_VERSION_LINE_RE.search(f.read().decode("utf-8-sig", "replace"))
        except OSError:
            return None
        return m.group(1) if m and parse_version(m.group(1)) else None

    def _watching(self, st):
        """업데이트로 지금 버전이 된 지 UPDATE_WATCH 안이고, 되돌릴 .prev가 지금보다 낮은 버전이면 그 기록.
        (.prev가 지금과 같은 버전이면 다음 업데이트를 시도하다 되돌아온 것이라 되돌릴 곳이 없다)"""
        up = st["updated"]
        if not (up and up["to"] == self.version and 0 <= self.wall() - up["at"] < UPDATE_WATCH):
            return None
        pv = parse_version(self._prev_version())
        return up if pv is not None and pv < parse_version(self.version) else None

    def startup_guard(self):
        """서버 시작 때 한 번. 되돌렸으면 True(호출한 쪽은 끝낸다: launchd KeepAlive·작업 스케줄러 1분 반복 트리거가 이전 버전으로 다시 띄운다)."""
        if not self.installed():
            return False
        st = self.process_status(startup=True)
        self.status_done = True
        up = self._watching(st)
        if not up:
            self._clear_starts()
            if st["updated"] and st["updated"].get("to") == self.version:
                # 지금 버전으로 온 업데이트의 감시가 끝났다(꺼져 있어 settle을 못 했다). 다른 버전 기록이면 지금 설치기가
                # 새 서버를 띄운 중일 수 있어 web.prev를 건드리지 않는다(설치기가 되돌릴 때 쓴다).
                web_prev_drop(self.web_dir())
            if st["updated"]:
                st["updated"] = None
                self.save_state(st)
            return False
        now = self.wall()
        starts = [t for t in self._load_starts() if 0 <= now - t < UPDATE_CRASH_WINDOW] + [now]
        if len(starts) < UPDATE_CRASH_STARTS:
            try:
                write_private(self.starts_path, starts)
            except OSError as e:
                log.warning("서버 시작 기록을 남기지 못했다: %s", e)
            return False
        prev = self.server_file + ".prev"
        log.warning("업데이트 %s 뒤 %d분 안에 서버가 %d번 시작했다(뜨자마자 죽는다). 이전 서버(%s)로 되돌리고 이 버전은 "
                    "다시 받지 않는다", self.version, UPDATE_CRASH_WINDOW // 60, len(starts), up["from"] or "?")
        tmp = "%s.rollback.%d" % (self.server_file, os.getpid())
        try:
            shutil.copy2(prev, tmp)
            os.replace(tmp, self.server_file)
        except OSError as e:
            log.error("이전 서버로 되돌리지 못했다(%s → %s): %s", prev, self.server_file, e)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        # 웹 파일도 업데이트 전으로(설치기가 web.prev를 감시가 끝날 때까지 남긴다). 실패해도 서버는 이미 되돌렸다.
        try:
            if web_rollback(self.web_dir()):
                log.warning("웹 화면 파일도 이전 것으로 되돌렸다: %s", self.web_dir())
        except OSError as e:
            log.error("이전 웹 화면 파일로 되돌리지 못했다(%s.prev): %s", self.web_dir(), e)
        self._mark_failed(st, self.version)
        st["updated"] = None
        st["attempted"] = st["attempted_at"] = None
        try:
            self.save_state(st)
        except OSError as e:
            log.warning("업데이트 상태를 남기지 못했다: %s", e)
        self._clear_starts()
        return True

    def web_dir(self):
        """설치된 서버 파일 옆 web/."""
        return os.path.join(os.path.dirname(self.server_file), WEB_DIR_NAME)

    def settle(self):
        """업데이트 뒤 UPDATE_WATCH 동안 무사했다: 시작 기록과 되돌릴 웹 파일(web.prev)을 지운다."""
        self._clear_starts()
        web_prev_drop(self.web_dir())
        st = self.load_state()
        if st["updated"]:
            st["updated"] = None
            self.save_state(st)

    # ---- 확인·받기
    def _fetch_failed(self, st, what, e):
        """받기 실패. 인증서 오류는 바로 warning, 그 밖의 실패는 같은 날 두 번째에 warning 한 번(나머지는 info)."""
        reason = getattr(e, "reason", None)
        if isinstance(e, ssl.SSLError) or isinstance(reason, ssl.SSLError):
            log.warning("업데이트 %s를 받지 못했다(인증서 확인 실패): %s. 맥에서 python.org 파이썬을 쓰면 "
                        "'Install Certificates.command'를 한 번 실행해야 한다", what, e)
            return
        day = time.strftime("%Y-%m-%d", time.localtime(self.wall()))
        fe = st["fetch_errors"] if st["fetch_errors"] and st["fetch_errors"]["day"] == day else \
            {"day": day, "n": 0, "warned": False}
        fe["n"] += 1
        if fe["n"] >= 2 and not fe["warned"]:
            fe["warned"] = True
            log.warning("업데이트 %s를 받지 못했다(오늘 %d번째): %s", what, fe["n"], e)
        else:
            log.info("업데이트 %s를 받지 못했다: %s", what, e)
        st["fetch_errors"] = fe
        try:
            self.save_state(st)
        except OSError:
            pass

    def check_once(self):
        if not self.cfg_enabled:
            return "disabled"
        if not self.installed():
            return "not_installed"
        st = self.process_status()
        if self.busy():
            log.info("업데이트 확인을 미룬다: 승인·질문을 기다리는 세션이 있다")
            return "busy"
        try:
            src = check_update_url(self.url)
        except ValueError as e:
            log.warning("업데이트 확인 안 함: %s", e)
            return "bad_url"
        try:
            raw = self.fetch(src, UPDATE_MAX_MANIFEST)
        except (OSError, ValueError, http.client.HTTPException) as e:
            self._fetch_failed(st, "매니페스트", e)
            return "download_error"
        # 서명: 같은 곳의 manifest.json.sig. 없거나 틀리면 오늘은 받지 않는다(영구 실패로 치지 않는다).
        sig_src = (src[0], src[1] + UPDATE_SIG_SUFFIX)
        try:
            sig = self.fetch(sig_src, UPDATE_MAX_SIG).decode("ascii")
        except (OSError, ValueError, UnicodeDecodeError, http.client.HTTPException) as e:
            log.warning("업데이트 거부: 매니페스트 서명을 받지 못했다(%s): %s", sig_src[1], e)
            return "bad_signature"
        if not verify_manifest_sig(raw, sig, self.public_keys):
            log.warning("업데이트 거부: 매니페스트 서명이 맞지 않는다(%s)", src[1])
            return "bad_signature"
        try:
            v, files = parse_manifest(raw)
        except ValueError as e:
            log.warning("업데이트 매니페스트 거부: %s", e)
            return "bad_manifest"
        cur, new = parse_version(self.version), parse_version(v)
        if new <= cur:
            if new < cur:
                log.info("매니페스트 버전 %s가 지금 서버(%s)보다 낮아 받지 않는다", v, self.version)
            return "up_to_date"
        if v in st["failed"]:
            log.info("업데이트 %s는 전에 실패해 받지 않는다", v)
            return "failed_version"
        inst = "install.ps1" if self.windows else "install.sh"
        missing = [n for n in ("sheltie.py", inst) if n not in files]
        if missing:
            log.warning("업데이트 매니페스트 거부: %s가 없다", ", ".join(missing))
            return "bad_manifest"
        dest = os.path.join(self.work, v)
        shutil.rmtree(self.work, ignore_errors=True)
        os.makedirs(dest)
        got = {}
        for name in ("sheltie.py", inst):
            try:
                data = self.fetch(update_sibling(src, name), UPDATE_MAX_FILE)
            except (OSError, ValueError, http.client.HTTPException) as e:
                shutil.rmtree(self.work, ignore_errors=True)
                self._fetch_failed(st, name, e)
                return "download_error"
            if hashlib.sha256(data).hexdigest() != files[name]:
                log.warning("업데이트 %s 거부: %s 해시가 매니페스트와 다르다", v, name)
                shutil.rmtree(self.work, ignore_errors=True)
                return "hash_mismatch"
            got[name] = os.path.join(dest, name)
            with open(got[name], "wb") as f:
                f.write(data)
        try:
            with open(got["sheltie.py"], "rb") as f:
                text = f.read().decode("utf-8-sig")
            compile(text, got["sheltie.py"], "exec")
            m = SERVER_VERSION_LINE_RE.search(text)
            if not m or m.group(1) != v:
                raise ValueError("SERVER_VERSION 줄(%s)이 매니페스트 버전과 다르다" % (m.group(1) if m else "없음"))
        except (SyntaxError, ValueError, UnicodeDecodeError) as e:
            log.warning("업데이트 %s 거부: 받은 서버 파일이 올바르지 않다(%s). 이 버전은 다시 받지 않는다", v, e)
            self._mark_failed(st, v)
            self.save_state(st)
            shutil.rmtree(self.work, ignore_errors=True)
            return "bad_server_file"
        # 웹 화면 파일: 매니페스트에 있으면 전부 받아 해시를 보고 받은 서버 옆 web/에 둔다(spawn_installer가 SHELTIE_WEB으로 넘긴다).
        # 하나라도 못 받거나 다르면 이번 업데이트 전체를 하지 않는다(서버만 바뀌고 화면이 옛것으로 남지 않게).
        for key in sorted(k for k in files if k.startswith(WEB_MANIFEST_PREFIX)):
            rel = key[len(WEB_MANIFEST_PREFIX):]
            try:
                data = self.fetch(update_sibling(src, web_asset_name(key)), WEB_MAX_FILE)
            except (OSError, ValueError, http.client.HTTPException) as e:
                shutil.rmtree(self.work, ignore_errors=True)
                self._fetch_failed(st, key, e)
                return "download_error"
            if hashlib.sha256(data).hexdigest() != files[key]:
                log.warning("업데이트 %s 거부: %s 해시가 매니페스트와 다르다", v, key)
                shutil.rmtree(self.work, ignore_errors=True)
                return "hash_mismatch"
            p = os.path.join(dest, WEB_DIR_NAME, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
        if self.busy():
            log.info("업데이트 적용을 미룬다: 승인·질문을 기다리는 세션이 있다")
            return "busy"
        st["attempted"] = v
        st["attempted_at"] = self.wall()
        # 다음 업데이트를 시작한다: 지난 업데이트의 시작 감시는 끝낸다(설치기가 서버를 다시 띄우는 것을 죽음으로 세지 않게)
        st["updated"] = None
        self._clear_starts()
        self.save_state(st)
        log.info("업데이트 시작: %s → %s (설치기 출력: %s)", self.version, v, self.log_path)
        try:
            self.spawn(got[inst], got["sheltie.py"], self.log_path, self.windows)
        except OSError as e:
            log.warning("업데이트 설치기를 띄우지 못했다: %s", e)
            st["attempted"] = st["attempted_at"] = None
            self.save_state(st)
            return "spawn_error"
        return "started"

    def next_delay(self, result):
        if result == "busy":
            return min(UPDATE_BUSY_RETRY, self.interval)
        return self.interval + self.rand() * self.interval * 0.05

    def run(self, stop, mono=time.monotonic):
        if not self.installed():
            log.info("자동 업데이트 안 함: 설치기로 깐 서버가 아니다(%s)", self.server_file)
            return
        st = None
        if not self.status_done:
            try:
                st = self.process_status(startup=True)
            except Exception:  # noqa: BLE001
                log.exception("업데이트 결과 읽기 오류")
        if st is None:
            st = self.load_state()
        # 업데이트 뒤 UPDATE_WATCH가 지나면 시작 기록을 지운다(꺼져 있어도: 그 전에 받은 업데이트일 수 있다)
        up = self._watching(st)
        settle_at = mono() + max(0.0, up["at"] + UPDATE_WATCH - self.wall()) if up else None
        if not self.cfg_enabled:
            log.info("자동 업데이트 꺼짐(설정 auto_update: false)")
        next_check = mono() + self.first_delay if self.cfg_enabled else None
        while settle_at is not None or next_check is not None:
            wait = min(t for t in (settle_at, next_check) if t is not None) - mono()
            if stop.wait(max(0.0, wait)):
                return
            now = mono()
            if settle_at is not None and now >= settle_at:
                settle_at = None
                try:
                    self.settle()
                except Exception:  # noqa: BLE001
                    log.exception("업데이트 시작 기록 정리 오류")
            if next_check is not None and now >= next_check:
                try:
                    r = self.check_once()
                except Exception:  # noqa: BLE001
                    log.exception("업데이트 확인 오류")
                    r = "error"
                next_check = mono() + self.next_delay(r)


# ---------------------------------------------------------------- 진입점

def build_app(cfg):
    devices = DeviceStore(os.path.join(cfg["_dir"], "devices.json"))
    push_log = PushLog(os.path.join(cfg["_dir"], PUSH_STATUS_FILE))
    if cfg.get("push_relay_url"):
        pusher = RelayPusher(cfg, devices, push_log=push_log)
    else:
        pusher = ApnsPusher(cfg, devices, push_log=push_log)
    home = cfg.get("home") or os.path.expanduser("~")
    hooks = HookBackend(home=home, titles=DesktopTitles(desktop_sessions_dirs()),
                        agy_titles=AgyTitles(agy_summary_dbs(home),
                                             agy_dir=os.path.join(home, ".gemini", "antigravity")))
    return App(cfg, MultiBackend(Hc(cfg["hc_path"]), hooks), devices, pusher, push_log=push_log)


# hc 버전: 설치기는 이 버전만 받는다(install.sh·install.ps1의 HC_PIN_VERSION과 같아야 한다, 테스트가 비교).
# 이미 깔린 hc는 덮어쓰지 않으므로 서버가 시작할 때 버전을 보고 범위 밖이면 경고만 한다.
HC_TESTED_VERSIONS = ("0.1.21",)


def parse_hc_version(text):
    m = re.search(r"\b(\d+\.\d+\.\d+)\b", text or "")
    return m.group(1) if m else None


def hc_version_check(path, runner=None, logger=None):
    """{"hc_version": "0.1.21"|None, "hc_tested": True|False|None}. hc가 없거나 버전을 못 읽으면 None."""
    logger = logger or log
    if not path or not os.path.isfile(path):
        return {"hc_version": None, "hc_tested": None}
    try:
        p = (runner or subprocess.run)([path, "--version"], capture_output=True, text=True, timeout=HC_TIMEOUT,
                                       shell=False, **subprocess_kwargs(text=True))
        ver = parse_hc_version(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        ver = None
    if not ver:
        logger.warning("hc 버전을 읽지 못했다: %s", path)
        return {"hc_version": None, "hc_tested": None}
    tested = ver in HC_TESTED_VERSIONS
    if not tested:
        logger.warning("hc %s는 시험한 버전(%s)이 아니다. 화면 판정·답 키가 다르게 동작할 수 있다",
                       ver, ", ".join(HC_TESTED_VERSIONS))
    return {"hc_version": ver, "hc_tested": tested}


def cmd_serve():
    try:
        cfg = load_config()
    except ValueError as e:
        log.error("설정 오류: %s", e)
        print("설정 오류: %s" % e, file=sys.stderr)
        return 2
    if not cfg.get("token") or len(cfg["token"]) < 20:
        log.error("토큰이 없거나 짧다. init을 먼저 돌려라")
        print(tr("토큰이 없거나 짧다. init을 먼저 돌려라", "The token is missing or too short. Run init first."), file=sys.stderr)
        return 2
    try:
        check_bind(cfg["bind"])
    except ValueError as e:
        log.error("%s", e)
        print(e, file=sys.stderr)
        return 2
    if sheltie_running(cfg):
        # Windows 작업의 1분 반복 트리거는 서버가 돌고 있어도 새로 띄울 때가 있다(7950 실측, 업데이트 뒤): 바로 끝낸다
        log.info("다른 Sheltie 서버가 이미 %s:%d에서 돈다. 이 프로세스는 끝낸다", cfg["bind"], cfg["port"])
        return 0
    app = build_app(cfg)
    app.hc_version = hc_version_check(cfg.get("hc_path"))
    app.pusher.available()
    try:
        srv = make_server_retry(app, cfg["bind"], cfg["port"], taken=lambda: sheltie_running(cfg))
    except PortTaken as e:
        log.info("다른 Sheltie 서버가 이미 %s에서 돈다. 이 프로세스는 끝낸다", e)
        return 0
    # 포트를 잡은 시작만 센다(포트를 못 잡고 끝난 두 번째 실행은 뜨자마자 죽는 릴리스가 아니다)
    updater = Updater(cfg, busy=app.update_busy)
    try:
        if updater.startup_guard():
            srv.server_close()
            return UPDATE_CRASH_EXIT
    except Exception:  # noqa: BLE001
        log.exception("업데이트 시작 점검 오류")
    log.info("시작 %s:%d (푸시: %s, 서버 %s)", cfg["bind"], cfg["port"], "중계" if cfg.get("push_relay_url") else "직접",
             SERVER_VERSION)
    log.info("웹 화면 %s (%s)", web_local_url(cfg),
             "파일 있음" if os.path.isfile(os.path.join(web_root(), "index.html")) else "파일 없음: " + web_root())
    app.poll(initial=True)
    threading.Thread(target=app.events_loop, name="events", daemon=True).start()
    threading.Thread(target=app.poll_loop, name="poll", daemon=True).start()
    threading.Thread(target=app.screen_poll_loop, name="screen-poll", daemon=True).start()
    threading.Thread(target=updater.run, args=(app.stop,), name="update", daemon=True).start()
    threading.Thread(target=usage_prewarm, name="usage-prewarm", daemon=True).start()
    if not IS_WINDOWS:
        # launchd·kill의 SIGTERM에도 finally를 돌린다: ACP 자식은 자기 프로세스 그룹이라 서버와 같이 끝나지 않는다
        def on_term(_sig, _frame):
            raise SystemExit(0)
        try:
            signal.signal(signal.SIGTERM, on_term)
        except ValueError:  # 메인 스레드가 아니다(테스트)
            pass
    try:
        srv.serve_forever()
    finally:
        app.stop.set()
        app.acp.shutdown()
    return 0


def cmd_test_push():
    try:
        cfg = load_config()
    except ValueError as e:
        print("설정 오류: %s" % e, file=sys.stderr)
        return 2
    app = build_app(cfg)
    if not app.pusher.available():
        if cfg.get("push_relay_url"):
            print("푸시 중계를 쓸 수 없다: %s" % cfg["push_relay_url"], file=sys.stderr)
        else:
            print("APNs 키 파일이 없다: %s (또는 설정에 push_relay_url)" % cfg["apns_key_path"], file=sys.stderr)
        return 1
    devs = app.devices.list()
    payload = build_payload("test", "Sheltie", "done", {})
    payload["aps"]["alert"] = test_alert()
    sent = app.pusher.push(payload, ttl=PUSH_TTL_TEST)
    print("시험 푸시: 기기 %d대 중 %d대 성공" % (len(devs), sent))
    return 0 if sent == len(devs) and devs else 1


def enable_windows_vt():
    """Windows 콘솔의 ANSI 처리(ENABLE_VIRTUAL_TERMINAL_PROCESSING 0x4)를 켠다. 켜졌으면 True."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetStdHandle.restype = wintypes.HANDLE
        h = k32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = wintypes.DWORD()
        if not h or not k32.GetConsoleMode(h, ctypes.byref(mode)):  # 콘솔이 아니면(리다이렉트) 실패
            return False
        return bool(k32.SetConsoleMode(h, mode.value | 0x4))
    except (OSError, ValueError, AttributeError, ImportError):
        return False


def _ensure_utf8(stream):
    """리다이렉트·cp949 파이프에서 █▀▄가 UnicodeEncodeError로 죽지 않게."""
    enc = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
    if enc not in ("utf-8", "utf8") and hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass


def cmd_pair(out=None, cfg=None, runner=None, enable_vt=None):
    out = out or sys.stdout
    ansi = True
    if IS_WINDOWS:
        _ensure_utf8(out)
        ansi = (enable_vt or enable_windows_vt)()
    cfg = cfg or load_config()
    tok = cfg.get("token") or ""
    if len(tok) < 20:
        print(tr("토큰이 없거나 짧다. init을 먼저 돌려라", "The token is missing or too short. Run init first."), file=sys.stderr)
        return 2
    url = server_public_url(cfg, runner=runner)
    if not url:
        print(tr("서버 주소를 못 정했다. 설정에 public_url을 넣거나 Tailscale을 켜라", "Could not work out the server address. Turn on Tailscale or set public_url in the config."), file=sys.stderr)
        return 1
    link = pair_url(url, tok)
    print(qr_halfblocks(qr_encode(link), ansi=ansi), file=out)
    print("", file=out)
    print(tr("폰의 Sheltie 앱(또는 iPhone 카메라)으로 QR을 찍거나 이 주소를 열어라(토큰이 들어 있다):", "Scan this QR with the Sheltie app on your phone (or the iPhone camera), or open this link. It contains your token:"), file=out)
    print(link, file=out)
    return 0


def cmd_hook(args, stdin=None, stdout=None, env=None, timeout=HOOK_CLIENT_TIMEOUT):
    """`sheltie.py hook <claude|codex|qwen|opencode|agy>`: 에이전트 훅(OpenCode는 플러그인)이 부른다. stdin의 훅 JSON을 로컬 서버에 넘기고
    서버 응답(JSON)을 그대로 stdout에 쓴다. herdr 안(HC_TERMINAL_ID)이거나 서버가 꺼져 있거나 어떤 오류든
    아무것도 쓰지 않고 0으로 끝난다 → 에이전트가 평소 터미널 대화상자를 띄운다. 로그 파일은 열지 않는다."""
    env = os.environ if env is None else env
    try:
        if env.get("HC_TERMINAL_ID"):
            return 0
        # Grok Build는 ~/.claude의 훅을 같이 읽어 부른다(1.0.77 실측). Claude 세션이 아니니 넘긴다.
        if any(env.get(k) for k in FOREIGN_HOOK_ENV) or headless_claude(env):
            return 0
        agent = args[0] if args else None
        if agent not in HOOK_AGENTS:
            return 0
        if agent == "claude" and claude_headless_parent():
            return 0  # `claude -p`: 상속된 CLAUDE_CODE_ENTRYPOINT=claude-desktop 때문에 env로는 못 거른다
        if agent == "agy" and agy_headless_parent():
            return 0  # `agy -p` 한 번 실행: 사람이 보는 세션이 아니다(headless_claude와 같은 이유)
        raw = (stdin if stdin is not None else sys.stdin.buffer).read(HOOK_MAX_BODY + 1)
        if not raw or len(raw) > HOOK_MAX_BODY:
            return 0
        if agent == "claude":
            raw = hook_add_ppid(raw)  # 서버가 백그라운드 작업이 남은 세션의 Claude가 살아 있는지 본다
        cfg = load_config()
        tok = cfg.get("token") or ""
        if not tok:
            return 0
        conn = http.client.HTTPConnection(cfg.get("bind") or "127.0.0.1", cfg["port"], timeout=timeout)
        try:
            conn.request("POST", "/hook/" + agent, body=raw,
                         headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
            resp = conn.getresponse()
            data = resp.read(HOOK_MAX_OUT)
        finally:
            conn.close()
        if resp.status != 200 or not data.strip():
            return 0
        if not isinstance(json.loads(data.decode("utf-8")), dict):
            return 0
        out = stdout if stdout is not None else sys.stdout.buffer
        out.write(data)
        out.flush()
    except Exception:  # noqa: BLE001 - 어떤 실패든 에이전트의 평소 흐름으로
        pass
    return 0


HOOK_PARENT_POLL_SEC = 2.0


def watch_parent(orig_ppid, stop, getppid=None, exit_fn=None, interval=HOOK_PARENT_POLL_SEC):
    """부모(claude)가 죽어 재부모되면(getppid가 바뀜) 아무것도 쓰지 않고 exit_fn(0)으로 끝낸다. 응답 대기 중에도 끝나도록
    별도 daemon 스레드에서 돈다. 시작부터 ppid가 1이면(launchd 직속 등) 감시하지 않는다. stop이 켜지면 멈춘다.
    Windows는 getppid가 부모가 죽어도 안 바뀌어 제외(기존 동작 유지). 감시 스레드를 돌려주거나, 안 돌리면 None."""
    if IS_WINDOWS or orig_ppid <= 1:
        return None
    getppid = getppid or os.getppid
    exit_fn = exit_fn or os._exit

    def loop():
        while not stop.wait(interval):
            if getppid() != orig_ppid:
                exit_fn(0)
                return

    th = threading.Thread(target=loop, name="hook-parent-watch", daemon=True)
    th.start()
    return th


def cmd_hook_wait(args, stdin=None, stderr=None, env=None, timeout=HOOK_CLIENT_TIMEOUT, sleep=time.sleep,
                  clock=time.monotonic, max_sec=HOOK_WAIT_MAX_SEC, down_sec=HOOK_WAIT_DOWN_SEC, started=None,
                  getppid=None, parent_exit=None, parent_poll=HOOK_PARENT_POLL_SEC):
    """`sheltie.py hook-wait claude`: Claude Code Stop 훅(asyncRewake)이 부른다. 로컬 서버의 POST /hook/claude/wait에
    붙어 폰에서 보낸 글을 기다린다. 글이 오면 stderr에 HOOK_WAKE_MARK 줄 + 글을 쓰고 2로 끝난다(세션이 깨어난다).
    끝(end)·빈 답·인증 오류·서버가 오래 안 닿음·herdr 안이면 아무것도 쓰지 않고 0. stdout에는 아무것도 쓰지 않는다.
    연결이 끊기거나 붙잡기 상한(again)이면 다시 붙는다. 로그 파일은 열지 않는다."""
    started = time.time() if started is None else started  # 프로세스 시작 때 한 번(재접속에도 같은 값)
    env = os.environ if env is None else env
    orig_ppid = (getppid or os.getppid)()
    try:
        if env.get("HC_TERMINAL_ID"):
            return 0  # herdr 안: hc 터미널로 보낸다(두 번 전달 방지)
        if any(env.get(k) for k in FOREIGN_HOOK_ENV) or headless_claude(env):
            return 0
        agent = args[0] if args else None
        if agent not in HOOK_WAKE_AGENTS:
            return 0
        if agent == "claude" and claude_headless_parent():
            return 0
        raw = (stdin if stdin is not None else sys.stdin.buffer).read(HOOK_MAX_BODY + 1)
        if not raw or len(raw) > HOOK_MAX_BODY:
            return 0
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            return 0
        # 이 프로세스의 표시: 재접속해도 같은 값. 서버는 더 늦게 뜬(최근 Stop의) 프로세스만 남긴다
        body[HOOK_WAIT_STAMP_KEY] = {"started": started, "pid": os.getpid()}
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        cfg = load_config()
        tok = cfg.get("token") or ""
        if not tok:
            return 0
        host, port = cfg.get("bind") or "127.0.0.1", cfg["port"]
    except Exception:  # noqa: BLE001
        return 0
    stop_watch = threading.Event()
    watch_parent(orig_ppid, stop_watch, getppid, parent_exit, parent_poll)
    try:
        return _hook_wait_loop(agent, raw, host, port, tok, timeout, sleep, clock, max_sec, down_sec, stderr)
    finally:
        stop_watch.set()


def _hook_wait_loop(agent, raw, host, port, tok, timeout, sleep, clock, max_sec, down_sec, stderr):
    start = clock()
    down_since = None
    fails = 0
    while clock() - start < max_sec:
        try:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            try:
                conn.request("POST", "/hook/%s/wait" % agent, body=raw,
                             headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
                resp = conn.getresponse()
                data = resp.read(HOOK_MAX_OUT)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - 서버 재시작·끊김·시간 초과·잘린 응답: 잠깐 쉬고 다시 붙는다
            down_since = clock() if down_since is None else down_since
            if clock() - down_since >= down_sec:
                return 0  # 계속 안 된다(서버 제거·멈춤)
            sleep(HOOK_WAIT_BACKOFF[min(fails, len(HOOK_WAIT_BACKOFF) - 1)])
            fails += 1
            continue
        down_since = None
        fails = 0
        if resp.status != 200 or not data.strip():
            return 0  # 인증 오류·옛 서버(라우트 없음)·잘못된 요청
        try:
            res = json.loads(data.decode("utf-8"))
        except ValueError:
            return 0
        if not isinstance(res, dict):
            return 0
        text = res.get("text")
        if isinstance(text, str) and text:
            try:
                err = stderr if stderr is not None else sys.stderr.buffer
                err.write((HOOK_WAKE_MARK + "\n" + text + "\n").encode("utf-8"))
                err.flush()
            except Exception:  # noqa: BLE001
                pass
            return 2
        if res.get("again"):
            continue
        return 0
    return 0


# ---------------------------------------------------------------- run (herdr 없이 평소 터미널에서)
# `sheltie run <agent> [args]`: hc(herdr-core) 터미널에 에이전트를 띄우고 이 터미널을 거기에 붙인다(ctrl+\ 분리).
# 서버는 평소처럼 hc를 보므로 9종 파서·답 키·대화 보기·메시지 보내기가 그대로 된다.
# `hc run` CLI는 부른 셸의 환경변수를 넘기지 않아(0.1.21 실측: 코어 환경으로 뜬다) API(`hc connect`, terminal.run의
# env·size)로 띄운다. 환경은 argv가 아니라 stdin으로 가므로 ps·hc get에 비밀이 안 보인다.

HC_INSTALL_HINT = ("설치: curl -fsSL https://releases.herdr.dev/core/install.sh | sh"
                   if not IS_WINDOWS else
                   '설치: powershell -c "irm https://releases.herdr.dev/core/install.ps1 | iex"')
HC_WITH_OPTION = "-WithHc" if IS_WINDOWS else "--with-hc"  # 설치기에서 herdr-core를 같이 까는 옵션
RUN_USAGE = "사용법: sheltie run [--name 이름] <에이전트> [에이전트 인자…]   (분리: ctrl+\\, 다시 붙기: hc attach <이름>)"
# 터미널 정체를 알리는 변수: hc가 자기 값(xterm-256color 등)을 쓰게 넘기지 않는다. HC_*는 코어가 새로 준다.
RUN_ENV_DROP = {"TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TERM_SESSION_ID", "TERMINFO", "COLORTERM",
                "LC_TERMINAL", "LC_TERMINAL_VERSION", "WT_SESSION", "WT_PROFILE_ID", "VTE_VERSION", "TMUX", "TMUX_PANE",
                "STY", "WINDOWID", "COLUMNS", "LINES", "PWD", "OLDPWD", "SHLVL", "_", "SESSIONNAME", "PROMPT"}
RUN_ENV_DROP_PREFIX = ("HC_", "ITERM_", "KITTY_", "GHOSTTY_", "WEZTERM_", "ALACRITTY_", "KONSOLE_")
RUN_NAME_MAX = 32
RUN_CONNECT_TIMEOUT = 20


def run_env(env):
    out = {}
    for k, v in env.items():
        ku = k.upper()
        if ku in RUN_ENV_DROP or ku.startswith(RUN_ENV_DROP_PREFIX):
            continue
        out[k] = v
    return out


def run_name(program, cwd, taken, win=None):
    """<프로그램>-<폴더> 이름(hc 규칙: 1-32자 a-z 0-9 - _ ., 글자·숫자로 시작, t7 같은 주소 모양 금지), 살아 있는 이름과 안 겹치게."""
    win = IS_WINDOWS if win is None else win
    pmod = ntpath if win else os.path
    base = pmod.basename(program).lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if win and base.endswith(ext):
            base = base[:-len(ext)]
    folder = pmod.basename(pmod.normpath(cwd)) if cwd else ""

    def clean(s):
        s = re.sub(r"[^a-z0-9_.-]+", "-", s.lower())
        return re.sub(r"-{2,}", "-", s).strip("-._")

    p, f = clean(base), clean(folder)
    name = "-".join(x for x in (p, f) if x)[:RUN_NAME_MAX - 3].rstrip("-._") or "run"
    if re.fullmatch(r"t[0-9]+[a-z0-9]*", name):
        name += "-run"
    cand, n = name, 2
    while cand in taken and n < 100:
        cand = "%s-%d" % (name, n)
        n += 1
    return cand


def run_hc_path(cfg, env, default=None):
    """쓸 hc: 설정의 hc_path → 기본 위치 → PATH. 실행할 수 없으면 None."""
    default = os.path.expanduser(default_hc_path()) if default is None else default
    for p in ((cfg or {}).get("hc_path") or "", default):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    for name in (("hc.exe", "herdr-core.exe") if IS_WINDOWS else ("hc",)):
        p = find_executable(name, [d for d in env.get("PATH", env.get("Path", "")).split(os.pathsep) if d])
        if p:
            return p
    return None


def _run_attach(argv):
    """이 터미널을 hc 터미널에 붙인다. 붙은 동안 ctrl+c는 에이전트 몫이라 이 프로세스는 SIGINT를 무시한다."""
    import signal
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        return subprocess.call(argv)
    finally:
        signal.signal(signal.SIGINT, old)


def cmd_run(args, runner=None, attach=None, env=None, cwd=None, hc_path="config", err=None, term_size=None):
    runner = runner or subprocess.run
    attach = attach or _run_attach
    env = dict(os.environ) if env is None else env
    err = err or sys.stderr
    args = list(args)
    name = None
    if args[:1] == ["--name"]:
        if len(args) < 2:
            print(RUN_USAGE, file=err)
            return 2
        name, args = args[1], args[2:]
    if not args or args[0] in ("-h", "--help"):
        print(RUN_USAGE, file=err)
        return 2 if not args else 0
    if hc_path == "config":
        try:
            cfg = load_config()
        except (OSError, ValueError):
            cfg = {}
        hc_path = run_hc_path(cfg, env)
    if not hc_path or not os.path.isfile(hc_path) or not os.access(hc_path, os.X_OK):
        print("sheltie run은 herdr-core(hc)가 필요하다. herdr-core 터미널 위에서 에이전트를 띄운다.", file=err)
        print("Sheltie 설치기를 %s로 다시 돌리면 같이 설치된다. 또는 %s" % (HC_WITH_OPTION, HC_INSTALL_HINT), file=err)
        return 1
    cwd = cwd or os.getcwd()
    prog = args[0]
    if os.sep in prog or (os.altsep and os.altsep in prog):
        exe = os.path.abspath(os.path.join(cwd, prog))
        exe = exe if os.path.isfile(exe) and os.access(exe, os.X_OK) else None
    else:  # 코어는 자기 PATH로 찾으므로 여기서 이 셸의 PATH로 절대 경로를 정한다(Windows는 .exe를 .cmd보다 먼저)
        exe = find_executable(prog, [d for d in env.get("PATH", env.get("Path", "")).split(os.pathsep) if d])
    if not exe:
        print("명령을 못 찾았다: %s" % prog, file=err)
        return 127

    def hc(*a, **kw):
        return runner([hc_path] + list(a), capture_output=True, text=True, shell=False,
                      timeout=kw.pop("timeout", HC_TIMEOUT), **kw, **subprocess_kwargs(text=True))

    if not name:
        taken = set()
        try:
            for t in (json.loads(hc("ls", "--json").stdout or "{}").get("terminals") or []):
                if isinstance(t, dict) and t.get("name"):
                    taken.add(t["name"])
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        name = run_name(prog, cwd, taken)
    if term_size is None:
        try:
            sz = os.get_terminal_size()
            term_size = (sz.columns, sz.lines)
        except OSError:
            term_size = None
    params = {"argv": [exe] + args[1:], "cwd": cwd, "env": run_env(env), "name": name, "no_parent": True}
    if term_size and term_size[0] > 0 and term_size[1] > 0:
        params["size"] = {"cols": int(term_size[0]), "rows": int(term_size[1])}
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "terminal.run", "params": params}) + "\n"
    try:
        p = hc("connect", input=req, timeout=RUN_CONNECT_TIMEOUT)
        resp = None
        for line in (p.stdout or "").splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("id") == 1:
                resp = d
                break
    except (OSError, subprocess.SubprocessError) as e:
        print("hc를 부르지 못했다: %s" % e, file=err)
        return 1
    if not resp or not isinstance(resp.get("result"), dict):
        e = (resp or {}).get("error") or {}
        msg = e.get("message") if isinstance(e, dict) else None
        print("터미널을 만들지 못했다: %s" % (msg or (p.stderr or "").strip()[:300] or "hc 응답 없음"), file=err)
        return 1
    addr = resp["result"].get("address") or name
    attach([hc_path, "attach", addr])
    try:
        info = json.loads(hc("get", addr, "--json").stdout or "{}")
    except (ValueError, OSError, subprocess.SubprocessError):
        info = {}
    if info.get("state") == "live":
        print("분리했다. 에이전트는 계속 돈다. 다시 붙기: hc attach %s   끄기: hc kill %s" % (name, name), file=err)
        return 0
    if info.get("state") != "finished":
        return 1
    try:
        hc("rm", addr)
    except (OSError, subprocess.SubprocessError):
        pass
    code = info.get("exit_code")
    if isinstance(code, int):
        return code & 0xFF if not IS_WINDOWS else code
    sig = info.get("signal")
    return 128 + sig if isinstance(sig, int) else 1


# ---- codex-trust: 설치기가 부른다. Codex(CLI·앱)는 config.toml [hooks.state."<key>"] trusted_hash 로 신뢰가
# 기록된 사용자 훅만 돌린다. 해시는 Codex 버전마다 계산법이 바뀔 수 있어 직접 만들지 않고 `codex app-server`
# (줄 단위 JSON-RPC)에 hooks/list 로 묻고, Codex TUI(/hooks, codex-rs/tui/src/hooks_rpc.rs)와 같은
# config/batchWrite 로 우리 훅(sheltie.py … hook codex)만 신뢰한다. 다른 훅은 건드리지 않는다.
CODEX_TRUST_TIMEOUT = 20.0
CODEX_HOOK_RE = re.compile(r"""sheltie\.py["'] hook codex(?![\w-])""")


def is_sheltie_codex_hook(cmd):
    return isinstance(cmd, str) and bool(CODEX_HOOK_RE.search(cmd))


def _release_key(path):
    """daemon releases/<ver>-<triple>/ 폴더 이름의 버전 숫자로 정렬한다(0.172.0 > 0.99.0)."""
    name = os.path.basename(os.path.dirname(os.path.dirname(path)))
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", name)
    return tuple(int(x) for x in m.groups()) if m else (-1, -1, -1)


def find_codex_bin(env=None):
    """신뢰를 물을 codex 실행 파일. SHELTIE_CODEX_BIN(테스트) > Codex 앱이 받아 둔 최신 daemon > PATH의 codex >
    ChatGPT 앱에 든 CLI. 없으면 None."""
    import glob
    env = os.environ if env is None else env
    over = env.get("SHELTIE_CODEX_BIN")
    if over:
        return over if os.path.isfile(over) else None
    exe = "codex.exe" if IS_WINDOWS else "codex"
    homes = []
    home = env.get("USERPROFILE" if IS_WINDOWS else "HOME") or os.path.expanduser("~")
    for h in (env.get("CODEX_HOME"), os.path.join(home, ".codex")):
        if h and h not in homes:
            homes.append(h)
    daemons = []
    for h in homes:
        daemons += [p for p in glob.glob(os.path.join(h, "packages", "app-server-daemon", "releases", "*", "bin", exe))
                    if os.path.isfile(p)]
    if daemons:
        return max(daemons, key=_release_key)
    path_env = env.get("PATH")
    for name in (("codex.exe", "codex.cmd", "codex") if IS_WINDOWS else ("codex",)):
        p = shutil.which(name, path=path_env)
        if p:
            return p
    if not IS_WINDOWS:
        app = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
        if os.path.isfile(app):
            return app
    return None


def _kill_tree(proc):
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=5, **subprocess_kwargs())
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


class _CodexRpcError(Exception):
    pass


def codex_trust_hooks(codex_bin, cwd, timeout=CODEX_TRUST_TIMEOUT, env=None):
    """우리 Codex 훅을 신뢰로 기록한다. 돌려준다: (새로 신뢰한 수, 이미 신뢰돼 있던 수). 실패는 _CodexRpcError(한 줄 이유).
    timeout 안에 끝나지 않으면 자식(codex app-server)을 죽이고 실패한다."""
    import queue
    deadline = time.monotonic() + timeout
    kw = subprocess_kwargs(text=True)
    if not IS_WINDOWS:
        kw = {"start_new_session": True, "encoding": "utf-8", "errors": "replace"}
    try:
        proc = subprocess.Popen([codex_bin, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, cwd=cwd, env=env, bufsize=1, **kw)
    except (OSError, ValueError) as e:
        raise _CodexRpcError("codex를 실행하지 못했다(%s): %s" % (codex_bin, e))
    lines = queue.Queue()

    def pump():
        try:
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        lines.put(None)

    pumper = threading.Thread(target=pump, daemon=True)
    pumper.start()

    ids = iter(range(1, 100))

    def next_id():
        return next(ids)

    def send(obj):
        try:
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise _CodexRpcError("codex app-server에 쓰지 못했다: %s" % e)

    def call(rid, method, params):
        send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise _CodexRpcError("codex app-server가 %d초 안에 답하지 않았다(%s)" % (timeout, method))
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise _CodexRpcError("codex app-server가 답 없이 끝났다(%s)" % method)
            try:
                msg = json.loads(line)
            except ValueError:
                continue  # 로그 같은 다른 줄
            if not isinstance(msg, dict) or "id" not in msg:
                continue  # 알림
            if "method" in msg:  # 서버가 묻는 요청: 받지 않는다고 답해 기다리게 두지 않는다
                send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
                continue
            if msg.get("id") != rid:
                continue
            if msg.get("error") is not None:
                e = msg["error"]
                raise _CodexRpcError("%s 실패: %s" % (method, (e.get("message") if isinstance(e, dict) else e)))
            return msg.get("result")

    def ours():
        res = call(next_id(), "hooks/list", {"cwds": [cwd]})
        data = res.get("data") if isinstance(res, dict) else None
        if not isinstance(data, list):
            raise _CodexRpcError("hooks/list 응답 형식이 낯설다")
        found = []
        for entry in data:
            hooks = entry.get("hooks") if isinstance(entry, dict) else None
            for h in hooks if isinstance(hooks, list) else []:
                if isinstance(h, dict) and is_sheltie_codex_hook(h.get("command")) \
                        and isinstance(h.get("key"), str) and isinstance(h.get("currentHash"), str):
                    found.append(h)
        return found

    try:
        call(next_id(), "initialize", {"clientInfo": {"name": "sheltie", "version": SERVER_VERSION}})
        send({"jsonrpc": "2.0", "method": "initialized"})
        hooks = ours()
        if not hooks:
            raise _CodexRpcError("Codex가 Sheltie 훅을 찾지 못했다")
        todo = {h["key"]: h["currentHash"] for h in hooks if h.get("trustStatus") in ("untrusted", "modified")}
        already = sum(1 for h in hooks if h.get("trustStatus") in ("trusted", "managed"))
        if todo:
            call(next_id(), "config/batchWrite", {
                "edits": [{"keyPath": "hooks.state",
                           "value": {k: {"trusted_hash": v} for k, v in todo.items()},
                           "mergeStrategy": "upsert"}],
                "filePath": None, "expectedVersion": None, "reloadUserConfig": True})
            left = [h["key"] for h in ours() if h["key"] in todo and h.get("trustStatus") not in ("trusted", "managed")]
            if left:
                raise _CodexRpcError("신뢰를 기록했지만 Codex가 아직 신뢰하지 않는다(%d개)" % len(left))
        return len(todo), already
    finally:
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        # 읽는 스레드가 끝났을 때만 닫는다(손자가 파이프를 쥐고 있으면 읽기 중 close가 멈출 수 있다)
        pumper.join(timeout=1)
        if not pumper.is_alive():
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass


def cmd_codex_trust(args, env=None, out=None, err=None, timeout=CODEX_TRUST_TIMEOUT):
    """sheltie.py codex-trust: 설치기가 Codex 훅을 쓴 뒤 부른다. 성공 0, 실패 1(이유 한 줄은 stderr)."""
    out = out or sys.stdout
    err = err or sys.stderr
    env = dict(os.environ) if env is None else env
    codex = find_codex_bin(env)
    if not codex:
        print("codex 실행 파일을 찾지 못했다", file=err)
        return 1
    try:
        added, already = codex_trust_hooks(codex, os.path.expanduser("~"), timeout=timeout, env=env)
    except _CodexRpcError as e:
        print(str(e).replace("\n", " ")[:300], file=err)
        return 1
    if added:
        print(tr("Codex 훅 신뢰 등록: %d개", "Codex hooks trusted: %d") % added, file=out)
    else:
        print(tr("Codex 훅이 이미 신뢰돼 있다(%d개)", "Codex hooks already trusted (%d)") % already, file=out)
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "serve"
    if cmd == "hook":  # 에이전트가 부른다: 로그 설정(파일 열기) 없이 빠르게
        return cmd_hook(argv[1:])
    if cmd == "hook-wait":  # Claude Code Stop 훅(asyncRewake)이 부른다: 로그 파일을 열지 않는다
        return cmd_hook_wait(argv[1:])
    if cmd == "run":  # 사용자 터미널: 서버 로그 파일을 열지 않는다
        return cmd_run(argv[1:])
    if cmd == "codex-trust":  # 설치기가 부른다
        return cmd_codex_trust(argv[1:])
    if cmd == "web-install":  # 설치기가 부른다(서버 로그 파일을 열지 않는다)
        return cmd_web_install(argv[1:])
    if cmd == "web":
        return cmd_web()
    setup_logging()
    if cmd == "init":
        init_config()
        return 0
    if cmd == "serve":
        return cmd_serve()
    if cmd == "test-push":
        return cmd_test_push()
    if cmd == "pair":
        return cmd_pair()
    print("사용법: sheltie.py [init|serve|test-push|pair|web|web-install|codex-trust|hook <claude|codex|qwen|opencode>|hook-wait claude|run <에이전트> [인자…]]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
