/* 시안용 가짜 데이터. 모양은 server/sheltie.py 의 API 응답 그대로다.
   GET /api/terminals → {terminals:[{id,name,cwd,cwd_rel,agent_kind,state,status:{state},title,preview,caps,branch,blocked_since}]}
   GET /api/terminals/<id>/transcript → {session_id, turns:[{role, parts:[{kind:text|tool, ...}]}], truncated, context:{used,size,agent}, status:{model,model_label,cache_hit,cache_hit_avg,permission_mode,effort}|null}
   GET /api/terminals/<id>/prompt → {prompt:{id,kind:approval|question,title,question,body,options}}
   GET /api/usage → {subscriptions:[{provider,name,plan,windows:[{kind:session|week,scope,used_percent,resets_at}],as_of,error}]}
   시안에서만 쓰는 필드: age_s(상태가 바뀐 지 몇 초, 구현 때는 blocked_since·status_ms 로 계산), unseen(안 본 새 답: 구현 때는 화면이 마지막으로 본 턴 수와 비교). */
(function () {
  const now = Date.now();
  const iso = (sec) => new Date(now + sec * 1000).toISOString();

  const subscriptions = [
    { provider: "claude", name: "Claude", plan: "max", as_of: iso(-60), error: null,
      windows: [{ kind: "week", scope: null, used_percent: 3, resets_at: iso(3 * 86400 + 2 * 3600) }] },
    { provider: "gemini", name: "Antigravity", plan: null, as_of: iso(-120), error: null,
      windows: [
        { kind: "session", scope: "Gemini", used_percent: 18, resets_at: iso(3 * 3600) },
        { kind: "week", scope: "Gemini", used_percent: 85, resets_at: iso(4 * 86400 + 4 * 3600) },
        { kind: "week", scope: "Claude·GPT", used_percent: 100, resets_at: iso(4 * 86400 + 4 * 3600) }] },
    { provider: "codex", name: "Codex", plan: "plus", as_of: iso(-3 * 3600), error: null,
      windows: [
        { kind: "session", scope: null, used_percent: 5, resets_at: iso(600) },
        { kind: "week", scope: null, used_percent: 31, resets_at: iso(5 * 86400) }] },
  ];

  const T = (id, title, agent_kind, state, cwd_rel, age_s, extra) => Object.assign({
    id, name: title, title, agent_kind, agent: agent_kind, state, status: { state }, cwd: "/Users/me/" + cwd_rel, cwd_rel,
    claude: true, preview: null, caps: ["send"], branch: null, blocked_since: null, age_s, unseen: false }, extra || {});

  // state: blocked(권한·답변 요청, 요청 종류는 prompt.kind) / working / idle
  const sessions = [
    T("h1a", "상단바 메뉴 숨기기 요청", "claude", "blocked", "Documents/github/hq-dashboard", 140, { branch: "main", ask: "approval" }),
    T("h2b", "HFL 스튜디오 I2I I2V 기능 추가", "agy", "blocked", "Documents/github/hq-dashboard", 660, { branch: "studio-i2v", ask: "question", caps: ["send", "cancel"] }),
    T("h3c", "이전 세션 확인", "claude", "idle", "Documents/github", 720, { branch: null }),
    T("h4d", "링크로 쇼츠 만들기 진행 확인", "agy", "working", "Documents/github", 45, { unseen: false, caps: ["send", "cancel"] }),
    T("h5e", "7950 프로젝트 작업실 확인", "codex", "idle", "~", 3 * 3600, { unseen: true }),
  ];

  const text = (t) => ({ kind: "text", text: t });
  const tool = (name, summary) => ({ kind: "tool", name, summary, input: {}, output: null });
  const U = (t) => ({ role: "user", parts: [text(t)] });
  const A = (...parts) => ({ role: "assistant", parts });

  const longAnswer = [
    "원인은 세 군데로 갈렸다. 하나씩 적는다.",
    "",
    "**1. 한도 표시가 새로고침 때마다 사라진다**",
    "",
    "`/api/usage` 응답은 캐시에서 오는데, 웹 화면이 `refresh=1`을 매번 붙여서 서버가 30초 안에는 다시 묻지 않고 이전 값을 비워 둔다. 그래서 두 번째 호출부터 `subscriptions`가 빈 배열로 왔다.",
    "",
    "- 화면은 `refresh=1`을 처음 한 번만 보낸다",
    "- 값이 비어 오면 직전 값을 그대로 둔다(칸만 흐리게)",
    "- 서버가 `as_of`를 주니 \"3시간 전 기준\"으로 보여 준다",
    "",
    "**2. 긴 경로가 오른쪽 열을 밀어낸다**",
    "",
    "예를 들어 이런 경로 하나가 줄바꿈 없이 들어오면 말풍선이 화면 밖으로 나간다.",
    "",
    "```",
    "/Users/me/Documents/github/hq-dashboard/.next/server/app/(studio)/projects/[projectId]/shots/[shotId]/variants/i2v/route.js.nft.json",
    "```",
    "",
    "`overflow-wrap: anywhere`를 대화 열 전체에 걸었다. 코드 블록은 가로 스크롤이다.",
    "",
    "**3. 같은 세션을 두 번 열면 입력이 덮인다**",
    "",
    "Claude 데스크톱 앱과 Sheltie 웹을 동시에 열면 마지막 `send`가 이긴다. 막지는 않고, 다른 쪽이 쓰는 중이면 입력창 위에 \"다른 곳에서 작업 중\"을 보여 주는 쪽으로 정했다.",
    "",
    "```ts",
    "export async function sendPrompt(id: string, text: string) {",
    "  const res = await api(`/api/terminals/${id}/send`, { method: \"POST\", body: { text } });",
    "  if (res.status === 409) throw new Busy(res.detail);",
    "  return res.json();",
    "}",
    "```",
    "",
    "남은 일은 두 가지다. 웹 화면의 `새 세션` 흐름과, 한도가 100%일 때 시작을 막을지 안내만 할지다. 후자는 5단계 신호를 보고 정하자는 쪽으로 적어 뒀다.",
    "",
    "- 새 세션: 에이전트·폴더·첫 프롬프트 세 칸, 에이전트가 설치돼 있지 않으면 비활성",
    "- 한도 100%: 시작은 막지 않고 입력창 위에 한 줄 안내",
    "- 같은 폴더의 세션이 이미 있으면 목록 맨 위로 올려 준다",
  ].join("\n");

  const transcripts = {
    h3c: { session_id: "6a1c…", truncated: false, context: { used: 428000, size: 1000000, agent: "claude" }, status: { model: "claude-opus-5-5", model_label: "Opus 5.5", cache_hit: 99, cache_hit_avg: 98, permission_mode: "bypassPermissions", effort: "medium" }, turns: [
      U("이전 세션 확인해줘. 어디까지 했지?"),
      A(tool("Bash", "git log --oneline -8"), tool("Read", "docs/plans/acp-direct.md"),
        text("마지막 세션은 어제 저녁이다. Sheltie 쪽 작업이었고 계획 파일 기준으로 1단계(구독 한도 한 화면)까지 끝났다.\n\n- 서버 `/api/usage`에 `subscriptions` 추가, 아이폰에서 Claude·Antigravity 확인\n- Android는 빌드·단위 테스트까지, 폰이 접혀 있어 화면 확인이 남음\n- 2단계(맥락 크기)는 서버·iOS·Android가 병렬로 진행 중이었다")),
      U("그럼 3단계 조사한 거 있었지? 결과만 알려줘"),
      A(text("있다. Claude Code는 `@agentclientprotocol/claude-agent-acp`(Apache-2.0, 구독 로그인), Codex는 `@agentclientprotocol/codex-acp`다. 두 CLI 자체에는 ACP 모드가 없어서 어댑터를 거친다.\n\n세션 id가 jsonl id와 같은지는 실제로 돌려 봐야 한다.")),
    ] },
    h1a: { session_id: "b27d…", truncated: false, context: { used: 214000, size: 200000, agent: "claude" }, status: { model: "claude-sonnet-5-5", model_label: "Sonnet 5.5", cache_hit: 87, cache_hit_avg: 91, permission_mode: "default", effort: null }, turns: [
      U("상단바 메뉴 숨기기. 스크롤 내리면 접히고 올리면 다시 나오게"),
      A(tool("Read", "src/components/TopBar.tsx"), tool("Edit", "src/components/TopBar.tsx"),
        text("`TopBar`에 스크롤 방향 훅을 붙였다. 내리면 `translateY(-100%)`, 올리면 원위치다. 이제 테스트를 돌려서 기존 레이아웃 테스트가 깨지지 않는지 본다.")),
    ] },
    h4d: { session_id: "agy-77", truncated: false, context: { used: 17000, size: 1000000, agent: "agy" }, turns: [
      U("링크로 쇼츠 만들기 파이프라인 어디까지 됐는지 확인해줘"),
      A(tool("Bash", "ls shorts-engine/out/"), text("영상 받기와 자막 뽑기까지는 돌아가고, 지금은 장면 나누기 단계를 확인하는 중이다.\n\n"), tool("Bash", "python3 -m shorts.scenes --dry-run")),
    ] },
    h2b: { session_id: "agy-81", truncated: false, context: { used: 52000, size: 1000000, agent: "agy" }, turns: [
      U("HFL 스튜디오에 I2I, I2V 버튼 추가해줘"),
      A(text("버튼은 컷 상세 화면 오른쪽에 둘 계획이다. 먼저 하나만 물어볼게.")),
    ] },
    h5e: { session_id: "cdx-3", truncated: false, context: { used: 38000, size: 272000, agent: "codex" }, status: { model: "gpt-6-sol", model_label: "gpt-6-sol", cache_hit: 75, cache_hit_avg: 50, permission_mode: "on-request", effort: "high" }, turns: [
      U("7950 프로젝트 작업실 상태 확인"),
      A(text("작업실 폴더 4개 중 3개가 최신이고, `taste-feed`는 어제 이후 변경이 없다.")),
    ] },
  };
  transcripts.long = { session_id: "6a1c…", truncated: true, context: { used: 428000, size: 1000000, agent: "claude" }, turns: [
    U("왜 웹 화면에서 한도가 사라졌다가 나타나?"), A(text(longAnswer)),
  ] };

  const prompts = {
    h1a: { id: "p-bash", kind: "approval", title: "Bash", question: "이 명령을 실행할까요?", body: "npm test -- --watch=false",
      options: [{ index: 0, label: "허용" }, { index: 1, label: "이 세션 동안 허용" }, { index: 2, label: "거부" }] },
    h1a_write: { id: "p-write", kind: "approval", title: "Write", question: "이 파일을 쓸까요?", body: "src/app/page.tsx\n\nexport default function Page() {\n  return <Shell topbar=\"auto-hide\" />;\n}",
      path: "src/app/page.tsx", options: [] },
    h2b: { id: "p-q", kind: "question", title: "질문", question: "I2I와 I2V 버튼을 컷 카드에 둘까요, 상세 화면에 둘까요?", body: null,
      options: [{ index: 0, label: "컷 카드", description: "목록에서 바로 누를 수 있다" }, { index: 1, label: "상세 화면", description: "한 컷씩 보면서 고른다" }] },
  };

  const base = () => ({
    auth: "ok",             // token | ok
    conn: "ok",             // ok | loading | error
    view: "chat",           // list | chat (좁은 창에서만 의미 있음)
    creating: false,
    usage: JSON.parse(JSON.stringify(subscriptions)),
    sessions: JSON.parse(JSON.stringify(sessions)),
    selected: "h3c",
    transcripts: JSON.parse(JSON.stringify(transcripts)),
    prompts: JSON.parse(JSON.stringify(prompts)),
    agents: [{ id: "claude", name: "Claude Code", installed: true, note: "구독 로그인" }, { id: "agy", name: "Antigravity", installed: true, note: "Gemini Pro 구독" },
             { id: "codex", name: "Codex", installed: true, note: "ChatGPT 로그인" }],
    // 5단계: catalog 응답의 새 필드(옛 서버는 roles 없음, 에이전트에 limit·fallback 없음)
    roles: { plan: "claude", build: "codex" },
    limits: { claude: { exhausted: true, resets_at: iso(6 * 86400) }, agy: null, codex: null },
    fallbacks: { claude: "codex" },
    recent: ["Documents/github/hq-dashboard", "Documents/github", "~"],
    draftAgent: "claude", draftPath: "Documents/github/hq-dashboard", draftPrompt: "",
  });

  const scenarios = {
    default: () => base(),
    token: () => Object.assign(base(), { auth: "token" }),
    tokenError: () => Object.assign(base(), { auth: "token", authError: "토큰이 맞지 않아요. 다시 확인해 주세요." }),
    permission: () => Object.assign(base(), { selected: "h1a" }),
    permissionWrite: () => { const s = Object.assign(base(), { selected: "h1a" }); s.prompts.h1a = s.prompts.h1a_write; return s; },
    question: () => Object.assign(base(), { selected: "h2b" }),
    working: () => Object.assign(base(), { selected: "h4d" }),
    empty: () => Object.assign(base(), { sessions: [], selected: null, usage: base().usage }),
    error: () => Object.assign(base(), { conn: "error", sessions: [], selected: null, usage: [] }),
    loading: () => Object.assign(base(), { conn: "loading", sessions: [], selected: null, usage: [] }),
    long: () => Object.assign(base(), { selected: "h3c", longMode: true }),
    newSession: () => Object.assign(base(), { creating: true, selected: null }),
    list: () => Object.assign(base(), { view: "list" }),
  };
  window.SheltieMock = { scenarios };
})();
