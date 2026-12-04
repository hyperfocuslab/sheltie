/* Sheltie 웹 화면의 서버 통신. DOM을 모르는 순수 코드라 node 로 시험한다(server/tests/web_api.test.js).
   토큰은 이 출처의 localStorage 에만 두고 Authorization 헤더로만 보낸다(URL·쿠키 금지). */
(function (root) {
  "use strict";
  const TOKEN_KEY = "sheltie.token";

  class ApiError extends Error {
    constructor(status, code, body) {
      super(code || "error");
      this.status = status;      // HTTP 상태. 0이면 서버에 닿지 못함
      this.code = code || null;  // 서버의 {"error": ...}
      this.body = body || null;
    }
    get network() { return this.status === 0; }
    get unauthorized() { return this.status === 401; }
  }

  // 폰 앱(Api.kt)과 같은 뜻의 한국어. 모르는 코드는 "서버 오류".
  const MESSAGES = {
    installing: "PC가 에이전트를 설치하는 중입니다. 잠시 뒤에 다시 시도해 주세요.",
    prompt_unsupported: "이 에이전트는 첫 지시를 받지 못해요. 칸을 비우고 시작한 뒤 메시지로 보내 주세요.",
    prompt_required: "이 PC에서는 첫 지시가 있어야 시작할 수 있습니다.",
    acp_failed: "에이전트를 시작하지 못했습니다. PC의 로그인과 설치를 확인해 주세요.",
    not_installed: "PC에 이 에이전트가 설치돼 있지 않습니다.",
    unauthorized: "토큰이 맞지 않습니다. 다시 확인해 주세요.",
    not_blocked: "이미 처리됐습니다.",
    prompt_changed: "요청이 바뀌었습니다. 다시 골라 주세요.",
    changed: "화면이 바뀌어서 아무것도 보내지 않았습니다.",
    needs_manual: "직접 선택해야 합니다.",
    no_always: "'이 세션 동안 허용' 항목이 없습니다.",
    not_running: "이미 멈춘 상태입니다.",
    unsupported: "PC 터미널에서 직접 실행한 세션이라 승인·질문 답만 할 수 있습니다.",
    bad_path: "홈 폴더 안의 폴더만 쓸 수 있습니다.",
    hc_refused: "처리하지 못했습니다.",
    bad_value: "고를 수 없는 값입니다.",
    config_failed: "에이전트가 설정을 바꾸지 못했습니다.",
    network: "연결에 실패했습니다.",
  };
  function errorText(err) {
    if (!err) return MESSAGES.hc_refused;
    if (err.network) return MESSAGES.network;
    if (err.unauthorized) return MESSAGES.unauthorized;
    if (err.status === 409 && !MESSAGES[err.code]) return MESSAGES.hc_refused;
    return MESSAGES[err.code] || "서버 오류";
  }

  function createClient(opts) {
    opts = opts || {};
    const doFetch = opts.fetch || ((...a) => root.fetch(...a));
    let storage = opts.storage;
    if (storage === undefined) { try { storage = root.localStorage; } catch (_) { storage = null; } }
    const onUnauthorized = opts.onUnauthorized || (() => {});
    let token = null;
    try { token = (storage && storage.getItem(TOKEN_KEY)) || null; } catch (_) { token = null; }

    function save(t) { token = t; try { if (storage) { if (t) storage.setItem(TOKEN_KEY, t); else storage.removeItem(TOKEN_KEY); } } catch (_) { /* 저장 못 해도 이 탭에서는 계속 쓴다 */ } }

    async function call(method, path, body, o) {
      o = o || {};
      const t = o.token !== undefined ? o.token : token;
      const headers = { Authorization: "Bearer " + t };
      const init = { method, headers, cache: "no-store" };
      if (body !== undefined) { headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
      let res;
      try { res = await doFetch(path, init); } catch (_) { throw new ApiError(0, "network"); }
      let data = null;
      try { data = await res.json(); } catch (_) { data = null; }
      if (res.status === 401) {
        if (o.token === undefined) { save(null); onUnauthorized(); }
        throw new ApiError(401, "unauthorized", data);
      }
      if (!res.ok) throw new ApiError(res.status, data && data.error, data);
      return data || {};
    }

    const q = (v) => encodeURIComponent(v);
    return {
      get token() { return token; },
      hasToken: () => !!token,
      forget: () => save(null),
      /** 붙여 넣은 토큰을 인증이 필요한 API 하나로 확인하고, 200일 때만 저장한다. */
      async login(candidate) {
        const t = String(candidate || "").trim();
        if (!t) throw new ApiError(401, "unauthorized");
        await call("GET", "/api/terminals", undefined, { token: t });
        save(t);
      },
      health: () => call("GET", "/api/health"),
      usage: () => call("GET", "/api/usage?range=today"),
      terminals: () => call("GET", "/api/terminals"),
      transcript: (id, limit) => call("GET", `/api/terminals/${q(id)}/transcript?limit=${limit || 50}`),
      /** 대화 첨부 바이트를 Bearer 헤더로 받아 Blob으로 준다(<img>에는 토큰을 못 넣는다). */
      async attachment(id, ref) {
        let res;
        try { res = await doFetch(`/api/terminals/${q(id)}/attachment?ref=${q(ref)}`, { method: "GET", headers: { Authorization: "Bearer " + token }, cache: "no-store" }); } catch (_) { throw new ApiError(0, "network"); }
        if (res.status === 401) { save(null); onUnauthorized(); throw new ApiError(401, "unauthorized"); }
        if (!res.ok) throw new ApiError(res.status, "attachment");
        return res.blob();
      },
      prompt: (id) => call("GET", `/api/terminals/${q(id)}/prompt`),
      answerPrompt: (id, promptId, answer) => call("POST", `/api/terminals/${q(id)}/prompt/answer`, Object.assign({ prompt_id: promptId }, answer)),
      send: (id, text) => call("POST", `/api/terminals/${q(id)}/send`, { text }),
      cancel: (id) => call("POST", `/api/terminals/${q(id)}/cancel`),
      /** ACP 세션의 모델·노력·권한 모드 바꾸기. kind: model|effort|mode, value: status.choices의 원래 값. → {ok, status} */
      setConfig: (id, kind, value) => call("POST", `/api/terminals/${q(id)}/config`, { kind, value }),
      catalog: () => call("GET", "/api/agents/catalog"),
      folders: (path) => call("GET", "/api/folders?path=" + q(path || "")),
      createAgent: (agent, path, prompt, role) => call("POST", "/api/agents", role ? { agent, path, prompt, role } : { agent, path, prompt }),
    };
  }

  // ───────── 목록 가공 ─────────
  /** 서버 터미널 한 줄 → 화면용. state 는 status.state(blocked|working|done|idle). */
  function normalizeTerminal(t) {
    const st = (t.status && t.status.state) || t.state || "idle";
    const ms = t.status_ms;
    const since = st === "blocked" && typeof t.blocked_since === "number" ? t.blocked_since : (typeof ms === "number" && ms > 1.5e12 ? ms : null);
    return {
      id: t.id, title: (t.title || t.name || t.id), agent_kind: t.agent_kind || "claude", agent: t.agent || null, state: st,
      ask: (t.status && t.status.kind) || null, cwd_rel: typeof t.cwd_rel === "string" ? t.cwd_rel : null, branch: t.branch || null,
      caps: Array.isArray(t.caps) ? t.caps : [], since, status_ms: ms == null ? null : ms,
    };
  }
  const RANK = { blocked: 0, working: 1 };
  /** Claude 데스크톱 앱이 폴더 없이 연 대화(…/scratch-workspaces/…). 폰 앱(TerminalTree.isScratch)처럼 '기타'로 묶는다. */
  function isScratch(rel) { return typeof rel === "string" && rel.split(/[\\/]/).includes("scratch-workspaces"); }
  /** 폴더별 묶음. 요청 대기가 있는 폴더가 위, 나머지 폴더는 가장 최근에 움직인 세션 순. 묶음 안은 대기 → 진행 → 나머지,
   *  같은 등급은 최근 활동(status_ms) 순, 시각이 없으면 뒤로(서로는 서버 순서). */
  function groupSessions(list) {
    const groups = [];
    list.forEach((t, i) => {
      const rel = isScratch(t.cwd_rel) ? null : t.cwd_rel;
      let g = groups.find((x) => x.rel === rel);
      if (!g) groups.push((g = { rel, items: [], order: i }));
      g.items.push([t, i]);
    });
    const rank = (t) => (t.state in RANK ? RANK[t.state] : 2);
    const when = (t) => (typeof t.status_ms === "number" && isFinite(t.status_ms) ? t.status_ms : -Infinity);
    const byRecent = (a, b) => (when(b) > when(a) ? 1 : when(b) < when(a) ? -1 : 0);
    groups.forEach((g) => { g.items = g.items.sort((a, b) => rank(a[0]) - rank(b[0]) || byRecent(a[0], b[0]) || a[1] - b[1]).map((x) => x[0]); });
    const blocked = (g) => (g.items.some((t) => rank(t) === 0) ? 0 : 1);
    const latest = (g) => ({ status_ms: Math.max(...g.items.map(when)) });
    return groups.sort((a, b) => blocked(a) - blocked(b) || byRecent(latest(a), latest(b)) || a.order - b.order)
      .map((g) => ({ rel: g.rel, items: g.items }));
  }
  /** 새 답 점: 상태가 done 이고 이 화면이 그 시각을 아직 안 봤을 때. */
  function isUnseen(t, seen) { return t.state === "done" && seen[t.id] !== t.status_ms; }

  /** 겹치지 않는 주기 호출. fn 이 끝난 뒤 ms 가 지나야 다음이 돈다. 탭이 숨겨졌으면 건너뛴다. */
  function makePoller(fn, ms, o) {
    o = o || {};
    const st = o.setTimeout || ((f, d) => root.setTimeout(f, d));
    const ct = o.clearTimeout || ((h) => root.clearTimeout(h));
    const hidden = o.isHidden || (() => false);
    let timer = null, running = false, stopped = true;
    async function tick() {
      timer = null;
      if (stopped) return;
      if (!hidden()) { running = true; try { await fn(); } catch (_) { /* 오류는 fn 이 화면에 반영한다 */ } running = false; }
      if (!stopped) timer = st(tick, ms);
    }
    return {
      start() { if (!stopped) return; stopped = false; tick(); },
      stop() { stopped = true; if (timer != null) { ct(timer); timer = null; } },
      now() { if (!running && !stopped) { if (timer != null) { ct(timer); timer = null; } tick(); } },
      get running() { return running; },
    };
  }

  // 대화 화면 상태 줄. 서버 transcript 응답의 status {model_label, cache_hit, cache_hit_avg, permission_mode, effort}
  // (값이 없으면 null, 옛 서버는 status 자체가 없다) → 보여 줄 짧은 조각 배열. 모르는 모드·노력 id는 내부 값이라 뺀다.
  const PERMISSION_MODES = {
    default: "매번 묻기", acceptEdits: "편집만 자동", plan: "계획 전용", bypassPermissions: "권한 무시",
    dontAsk: "목록만 허용", auto: "자동 판단",
    "on-request": "상황별 묻기", untrusted: "안전만 자동", "on-failure": "실패 때 묻기", never: "격리 자동",
    "read-only": "읽기 전용", agent: "제한 자동", "agent-full-access": "권한 무시",
  };
  const EFFORTS = { default: "기본", minimal: "최소", low: "낮음", medium: "중간", high: "높음", xhigh: "최상", max: "최대" };
  const has = (o, k) => typeof k === "string" && Object.prototype.hasOwnProperty.call(o, k);
  const isPct = (n) => typeof n === "number" && isFinite(n) && n >= 0 && n <= 100;
  // 권한을 묻지 않는 모드(메뉴에서 색으로만 구분한다)
  const BYPASS_VIEWS = { bypassPermissions: true, "agent-full-access": true };
  /** status.choices 의 한 종류 → 메뉴 항목 [{value, label, checked, danger}]. 노력·권한은 한국어, 모르는 값은 에이전트 이름. */
  function choiceItems(kind, c) {
    if (!c || !Array.isArray(c.options)) return [];
    return c.options.filter((o) => o && typeof o.value === "string").map((o) => {
      const view = typeof o.view === "string" ? o.view : o.value;
      const label = kind === "effort" && has(EFFORTS, o.value) ? EFFORTS[o.value]
        : kind === "mode" && has(PERMISSION_MODES, view) ? PERMISSION_MODES[view] : (o.label || o.value);
      return { value: o.value, label, checked: o.value === c.current, danger: kind === "mode" && has(BYPASS_VIEWS, view) };
    });
  }
  /** 상태 줄 조각을 순서대로(모델·노력·캐시·권한). 고를 수 있는 종류(status.choices)는 {kind, text, items}, 나머지는 {text}. */
  function statusItems(st) {
    if (!st || typeof st !== "object") return [];
    const ch = st.choices && typeof st.choices === "object" ? st.choices : {};
    const pick = (kind) => { const items = choiceItems(kind, ch[kind]); return items.length > 1 ? items : null; };
    const cur = (items) => items.find((i) => i.checked) || null;
    const out = [];
    const mi = pick("model");
    const model = typeof st.model_label === "string" && st.model_label ? st.model_label : null;
    // 고른 모델이 "default"가 아니면 그 이름을 바로(기록의 model_label은 다음 턴에야 바뀐다)
    if (mi) { const c = cur(mi); out.push({ kind: "model", text: (c && c.value !== "default" ? c.label : model || (c ? c.label : "모델")), items: mi }); }
    else if (model) out.push({ text: model });
    const ei = pick("effort");
    if (ei) { const c = cur(ei); out.push({ kind: "effort", text: "노력 " + (c ? c.label : "-"), items: ei }); }
    else if (has(EFFORTS, st.effort)) out.push({ text: "노력 " + EFFORTS[st.effort] });
    const hit = isPct(st.cache_hit) ? Math.round(st.cache_hit) : null, avg = isPct(st.cache_hit_avg) ? Math.round(st.cache_hit_avg) : null;
    if (hit != null) out.push({ text: `캐시 ${hit}%` + (avg != null && avg !== hit ? ` (평균 ${avg}%)` : "") });
    else if (avg != null) out.push({ text: `캐시 평균 ${avg}%` });
    const pi = pick("mode");
    if (pi) {
      const c = cur(pi);
      out.push({ kind: "mode", text: c ? c.label : has(PERMISSION_MODES, st.permission_mode) ? PERMISSION_MODES[st.permission_mode] : "권한", items: pi });
    } else if (has(PERMISSION_MODES, st.permission_mode)) out.push({ text: PERMISSION_MODES[st.permission_mode] });
    return out;
  }
  /** 글자 조각만(고를 수 있는 종류는 뺀다). */
  function statusParts(st) { return statusItems(st).filter((i) => !i.kind).map((i) => i.text); }

  const api = { createClient, ApiError, errorText, MESSAGES, normalizeTerminal, groupSessions, isScratch, isUnseen, makePoller, TOKEN_KEY, statusParts, statusItems, choiceItems, PERMISSION_MODES };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SheltieApi = api;
})(typeof window !== "undefined" ? window : globalThis);
