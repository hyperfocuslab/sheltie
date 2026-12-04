// PC 웹 화면의 server/web/api.js 최소 시험: node --test server/tests/web_api.test.js
const test = require("node:test");
const assert = require("node:assert");
const A = require("../web/api.js");

function mem() { const m = {}; return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, removeItem: (k) => { delete m[k]; }, m }; }
function fakeFetch(handler) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init });
    const r = await handler(url, init);
    return { status: r.status, ok: r.status >= 200 && r.status < 300, json: async () => r.body };
  };
  f.calls = calls;
  return f;
}

test("토큰은 인증 API가 200일 때만 저장하고 URL에는 넣지 않는다", async () => {
  const storage = mem();
  const f = fakeFetch((url, init) => ({ status: init.headers.Authorization === "Bearer good" ? 200 : 401, body: { terminals: [] } }));
  const c = A.createClient({ fetch: f, storage });
  await assert.rejects(() => c.login("bad"), (e) => e.unauthorized);
  assert.equal(storage.getItem(A.TOKEN_KEY), null);
  await c.login("  good  ");
  assert.equal(storage.getItem(A.TOKEN_KEY), "good");
  assert.ok(f.calls.every((x) => !x.url.includes("good") && !x.url.includes("bad")));
  assert.equal(f.calls[1].init.headers.Authorization, "Bearer good");
});

test("이후 401이면 저장된 토큰을 지우고 콜백을 부른다", async () => {
  const storage = mem();
  storage.setItem(A.TOKEN_KEY, "old");
  let called = 0;
  const c = A.createClient({ fetch: fakeFetch(() => ({ status: 401, body: { error: "unauthorized" } })), storage, onUnauthorized: () => called++ });
  assert.ok(c.hasToken());
  await assert.rejects(() => c.terminals(), (e) => e.unauthorized);
  assert.equal(storage.getItem(A.TOKEN_KEY), null);
  assert.equal(called, 1);
});

test("첨부 사진은 Bearer 헤더로 받고 토큰은 URL에 없다", async () => {
  const calls = [];
  const f = async (url, init) => { calls.push({ url, init }); return { status: 200, ok: true, blob: async () => "BLOB" }; };
  const st = { getItem: () => "tok", setItem() {}, removeItem() {} };
  const c = A.createClient({ fetch: f, storage: st });
  assert.equal(await c.attachment("h1", "img:ab/c"), "BLOB");
  const last = calls[calls.length - 1];
  assert.equal(last.url, "/api/terminals/h1/attachment?ref=img%3Aab%2Fc");
  assert.equal(last.init.headers.Authorization, "Bearer tok");
  assert.ok(!last.url.includes("tok"));
  const bad = A.createClient({ fetch: async () => ({ status: 404, ok: false }), storage: st });
  await assert.rejects(() => bad.attachment("h1", "x"), (e) => e.status === 404);
});

test("요청 모양: 한도·대화·카드 답·새 세션", async () => {
  const f = fakeFetch(() => ({ status: 200, body: {} }));
  const c = A.createClient({ fetch: f, storage: mem() });
  await c.usage(); await c.transcript("h1", 50); await c.answerPrompt("h1", "pid", { option_index: 1 });
  await c.createAgent("agy", "Documents/x", "hi"); await c.cancel("h1");
  const got = f.calls.map((x) => `${x.init.method} ${x.url}`);
  assert.deepEqual(got, [
    "GET /api/usage?range=today", "GET /api/terminals/h1/transcript?limit=50", "POST /api/terminals/h1/prompt/answer",
    "POST /api/agents", "POST /api/terminals/h1/cancel"]);
  assert.deepEqual(JSON.parse(f.calls[2].init.body), { prompt_id: "pid", option_index: 1 });
  assert.deepEqual(JSON.parse(f.calls[3].init.body), { agent: "agy", path: "Documents/x", prompt: "hi" });
});

test("오류 코드는 폰 앱과 같은 뜻의 한국어로", async () => {
  const mk = (status, error) => A.createClient({ fetch: fakeFetch(() => ({ status, body: { error } })), storage: mem() });
  const text = async (status, error) => { try { await mk(status, error).createAgent("agy", "", ""); } catch (e) { return A.errorText(e); } };
  assert.match(await text(400, "installing"), /설치하는 중/);
  assert.match(await text(400, "prompt_required"), /첫 지시/);
  assert.match(await text(502, "acp_failed"), /시작하지 못했습니다/);
  assert.match(await text(400, "not_installed"), /설치돼 있지 않습니다/);
  assert.equal(await text(500, "internal"), "서버 오류");
  assert.equal(await text(409, "hc_refused"), "처리하지 못했습니다.");
  const down = A.createClient({ fetch: async () => { throw new TypeError("x"); }, storage: mem() });
  await assert.rejects(() => down.terminals(), (e) => e.network && A.errorText(e) === "연결에 실패했습니다.");
});

test("목록: 요청 대기 폴더가 위, 새 답은 안 본 done 만", () => {
  const T = (id, state, rel, ms) => A.normalizeTerminal({ id, title: id, state, status: { state }, cwd_rel: rel, status_ms: ms, caps: ["send"] });
  const list = [T("a", "idle", "x"), T("b", "working", "y"), T("c", "blocked", "z"), T("d", "blocked", "y")];
  const g = A.groupSessions(list);
  assert.deepEqual(g.map((x) => x.rel), ["y", "z", "x"]);
  assert.deepEqual(g[0].items.map((t) => t.id), ["d", "b"]);
  const done = T("e", "done", "x", 5);
  assert.ok(A.isUnseen(done, {}));
  assert.ok(!A.isUnseen(done, { e: 5 }));
  assert.ok(!A.isUnseen(T("f", "idle", "x", 5), {}));
});

test("폴링은 겹치지 않고 숨겨진 탭은 건너뛴다", async () => {
  const q = []; let hidden = false, runs = 0, release;
  const p = A.makePoller(() => { runs++; return new Promise((r) => { release = r; }); }, 1000, { setTimeout: (f) => { q.push(f); return q.length; }, clearTimeout: () => {}, isHidden: () => hidden });
  p.start(); p.start();
  assert.equal(runs, 1);
  p.now();                       // 진행 중이면 새로 시작하지 않는다
  assert.equal(runs, 1);
  release(); await new Promise((r) => setImmediate(r));
  assert.equal(q.length, 1);
  hidden = true; await q.shift()();
  assert.equal(runs, 1);         // 숨겨진 동안은 호출 안 함
  hidden = false; await (async () => { const f = q.shift(); f(); })();
  assert.equal(runs, 2);
  p.stop();
});

test("statusParts: 모델·노력·캐시·권한 모드, 모르는 값과 없는 값은 뺀다", () => {
  assert.deepStrictEqual(A.statusParts({ model_label: "Opus 5.5", cache_hit: 99, cache_hit_avg: 98.4, permission_mode: "bypassPermissions", effort: "medium" }),
    ["Opus 5.5", "노력 중간", "캐시 99% (평균 98%)", "권한 무시"]);
  assert.deepStrictEqual(A.statusParts({ model_label: "gpt-6-sol", cache_hit: null, cache_hit_avg: 50, permission_mode: "on-request", effort: null }),
    ["gpt-6-sol", "캐시 평균 50%", "상황별 묻기"]);
  assert.deepStrictEqual(A.statusParts({ cache_hit: 99, cache_hit_avg: 99.2, permission_mode: "default", effort: "xhigh" }), ["노력 최상", "캐시 99%", "매번 묻기"]);
  assert.deepStrictEqual(A.statusParts({ model_label: null, cache_hit: 0, permission_mode: "toString", effort: "__proto__" }), ["캐시 0%"]);
  assert.deepStrictEqual(A.statusParts({ cache_hit: 120, permission_mode: "weird" }), []);
  assert.deepStrictEqual(A.statusParts(null), []);
  assert.deepStrictEqual(A.statusParts(undefined), []);
});

test("setConfig: POST /config 에 kind·value, bad_value 는 한국어", async () => {
  const f = fakeFetch(() => ({ status: 200, body: { ok: true, status: { permission_mode: "plan" } } }));
  const c = A.createClient({ fetch: f, storage: mem() });
  const r = await c.setConfig("h1", "mode", "https://x/#plan");
  assert.equal(`${f.calls[0].init.method} ${f.calls[0].url}`, "POST /api/terminals/h1/config");
  assert.deepEqual(JSON.parse(f.calls[0].init.body), { kind: "mode", value: "https://x/#plan" });
  assert.equal(r.status.permission_mode, "plan");
  const bad = A.createClient({ fetch: fakeFetch(() => ({ status: 400, body: { error: "bad_value" } })), storage: mem() });
  await assert.rejects(() => bad.setConfig("h1", "mode", "x"), (e) => A.errorText(e) === "고를 수 없는 값입니다.");
});

test("statusItems: 고를 수 있는 종류는 칩(한국어 라벨, 권한 무시는 danger), 나머지는 글자", () => {
  const st = { model_label: "Opus 5.5", cache_hit: 90, permission_mode: "default", effort: null, choices: {
    model: { current: "default", options: [{ value: "default", label: "Opus 5.5 (기본)" }, { value: "sonnet", label: "Sonnet" }] },
    effort: { current: "high", options: [{ value: "high", label: "High" }, { value: "turbo", label: "Turbo" }] },
    mode: { current: "x#agent", options: [{ value: "x#agent", view: "default", label: "Agent" }, { value: "x#auto", view: "bypassPermissions", label: "Autopilot" }, { value: "y", view: "y", label: "Odd" }] } } };
  const it = A.statusItems(st);
  assert.deepStrictEqual(it.map((i) => [i.kind || null, i.text]), [["model", "Opus 5.5"], ["effort", "노력 높음"], [null, "캐시 90%"], ["mode", "매번 묻기"]]);
  assert.deepStrictEqual(it[1].items.map((o) => o.label), ["높음", "Turbo"]);
  assert.deepStrictEqual(it[3].items.map((o) => [o.label, o.checked, o.danger]), [["매번 묻기", true, false], ["권한 무시", false, true], ["Odd", false, false]]);
  assert.deepStrictEqual(A.statusParts(st), ["캐시 90%"]);
  // 선택지가 1개뿐이면 칩이 아니라 지금처럼 글자
  assert.deepStrictEqual(A.statusParts({ model_label: "M", choices: { model: { current: "a", options: [{ value: "a", label: "A" }] } } }), ["M"]);
});

test("groupSessions: 최근 활동순(폴더·세션), 대기 폴더는 맨 위, 시각 없는 세션은 뒤", () => {
  const T = (id, state, rel, ms) => A.normalizeTerminal({ id, title: id, state, status: { state }, cwd_rel: rel, status_ms: ms, caps: [] });
  const list = [T("old", "idle", "x", 1000), T("new", "done", "y", 5000), T("mid", "idle", "x", 3000), T("none", "idle", "x"),
    T("w", "working", "z", 100), T("b", "blocked", "q", 50)];
  const g = A.groupSessions(list);
  assert.deepEqual(g.map((x) => x.rel), ["q", "y", "x", "z"]);
  assert.deepEqual(g[2].items.map((t) => t.id), ["mid", "old", "none"]);
  assert.deepEqual(A.groupSessions([T("a", "idle", "x"), T("b", "idle", "x")])[0].items.map((t) => t.id), ["a", "b"]);
});

test("groupSessions: 데스크톱 앱 scratch 대화는 폴더마다 따로가 아니라 '기타' 하나로", () => {
  const T = (id, rel) => A.normalizeTerminal({ id, title: id, state: "idle", status: { state: "idle" }, cwd_rel: rel, caps: [] });
  const s = "Library/Application Support/Claude/scratch-workspaces/55359f8c/scratch-2026-12-03-";
  const g = A.groupSessions([T("a", s + "8ee3a7"), T("b", s + "893f23"), T("c", null), T("d", "github/novel-desk")]);
  assert.deepEqual(g.map((x) => [x.rel, x.items.map((t) => t.id)]), [[null, ["a", "b", "c"]], ["github/novel-desk", ["d"]]]);
  assert.ok(A.isScratch("C:\\Users\\x\\scratch-workspaces\\u\\s"));
  assert.ok(!A.isScratch("github/scratch-workspacesX"));
});
