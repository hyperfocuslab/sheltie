/* Sheltie 웹 화면. 상태 객체 S 하나를 그리고, api.js 가 서버(/api/…)로 S 를 채운다.
   서버·에이전트가 준 글은 esc()를 거쳐서만 html 에 들어간다(마크다운은 md.js 의 최소 변환). 토큰은 api.js 가 localStorage 와 Authorization 헤더로만 다룬다. */
(function () {
  "use strict";
  const A = window.SheltieApi;
  const $ = (s, r) => (r || document).querySelector(s);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let S = null;

  // ───────── 값 변환 ─────────
  const fmtK = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "K" : String(n));
  const level = (p) => (p >= 95 ? "high" : p >= 60 ? "mid" : "");
  const ago = (s) => (s < 60 ? "방금" : s < 3600 ? Math.floor(s / 60) + "분 전" : s < 86400 ? Math.floor(s / 3600) + "시간 전" : Math.floor(s / 86400) + "일 전");
  function resetText(iso) {
    const sec = (Date.parse(iso) - Date.now()) / 1000;
    if (!(sec > 0)) return "곧 초기화";
    const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
    if (d) return `${d}일 ${h}시간 뒤 초기화`;
    if (h) return `${h}시간 뒤 초기화`;
    return `${Math.max(m, 1)}분 뒤 초기화`;
  }
  function folderLabel(rel) {
    if (!rel || rel === "~") return "~";
    const p = rel.split("/");
    return p.slice(-2).join("/");
  }
  // catalog를 아직 못 받았을 때 쓰는 이름(서버 AGENT_CATALOG 이름과 같다)
  const AGENT_NAME = { claude: "Claude Code", agy: "Antigravity", codex: "Codex", gemini: "Gemini CLI", grok: "Grok Build",
    cursor: "Cursor Agent", opencode: "OpenCode", "opencode-local": "OpenCode · 로컬", copilot: "GitHub Copilot", amp: "Amp", qwen: "Qwen Code" };

  // ───────── 조각 ─────────
  const I = {
    x: '<svg class="ico" viewBox="0 0 16 16"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>',
    caret: '<svg class="ico" viewBox="0 0 16 16"><path d="M4 6l4 4 4-4"/></svg>',
    caretR: '<svg class="ico" viewBox="0 0 16 16"><path d="M6 4l4 4-4 4"/></svg>',
    plus: '<svg class="ico" viewBox="0 0 16 16"><path d="M8 3v10M3 8h10"/></svg>',
    up: '<svg class="ico" viewBox="0 0 16 16"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5"/></svg>',
    back: '<svg class="ico" viewBox="0 0 16 16"><path d="M10 3L5 8l5 5"/></svg>',
    stop: '<svg viewBox="0 0 10 10"><rect width="10" height="10" rx="2"/></svg>',
    check: '<svg class="ico" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></svg>',
  };
  // 에이전트 id → 마크. opencode-local 처럼 '-' 뒤가 붙은 id 는 앞부분의 마크. 단색(codex·cursor·copilot·grok)은 마스크로 그려 글자색을 따른다.
  const MARK_IMG = { claude: "agent-claude.svg", agy: "agent-agy.png", amp: "agent-amp.svg", gemini: "agent-gemini.svg", opencode: "agent-opencode.svg", qwen: "agent-qwen.svg" };
  const MARK_MASK = { codex: "agent-codex.svg", cursor: "agent-cursor.svg", copilot: "agent-copilot.svg", grok: "agent-grok.svg" };
  function mark(kind) {
    const base = String(kind || "").split("-")[0];
    const label = esc(agentName(kind));
    if (MARK_IMG[base]) return `<img class="mark" src="marks/${MARK_IMG[base]}" alt="${label}">`;
    if (MARK_MASK[base]) return `<span class="mark mask" data-m="marks/${MARK_MASK[base]}" role="img" aria-label="${label}"></span>`;
    return '<span class="mark mask" data-m="marks/agent-codex.svg" role="img" aria-label="Codex"></span>';
  }
  function agentName(id) {
    const e = (S.catalog || []).find((a) => a.id === id);
    return (e && e.name) || AGENT_NAME[id] || id || "";
  }
  const md = window.SheltieMd.md; // md.js


  // ───────── 화면에 그릴 때 쓰는 보조 ─────────
  // 너비·마스크 값은 문자열 style= 대신 data-* 로 적어 두고 그린 뒤 CSSOM 으로 넣는다.
  function applyDyn(root) {
    root.querySelectorAll("[data-w]").forEach((el) => { el.style.width = el.dataset.w + "%"; });
    root.querySelectorAll("[data-m]").forEach((el) => { el.style.setProperty("--m", "url(" + el.dataset.m + ")"); });
  }
  const skel = (ws) => ws.map((w) => `<div class="skel" data-w="${w}"></div>`).join("");
  function autosize(ta) {
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = (ta.id === "pp" ? Math.max(ta.scrollHeight, 120) : Math.min(ta.scrollHeight, 192)) + "px";
  }
  // 같은 html 이면 건드리지 않고, 다시 그릴 때 입력 중인 칸·스크롤을 지킨다.
  function swap(el, html, keepForm) {
    if (el._h === html) return false;
    const a = document.activeElement;
    const keep = keepForm && a && el.contains(a) && a.id ? { id: a.id, s: a.selectionStart, e: a.selectionEnd } : null;
    const vals = {};
    if (keepForm) el.querySelectorAll("input[id],textarea[id]").forEach((f) => { vals[f.id] = f.value; });
    const sc = el.querySelector("#scroll");
    const was = sc ? { top: sc.scrollTop, bottom: sc.scrollHeight - sc.scrollTop - sc.clientHeight < 40 } : null;
    el.innerHTML = html;
    el._h = html;
    applyDyn(el);
    Object.keys(vals).forEach((id) => { const f = el.querySelector("#" + id); if (f) { f.value = vals[id]; if (id === "msg" || id === "pp") autosize(f); } });
    const sc2 = el.querySelector("#scroll");
    if (sc2) sc2.scrollTop = !was || !keepForm || was.bottom ? sc2.scrollHeight : was.top;
    if (keep) { const f = el.querySelector("#" + keep.id); if (f) { f.focus(); try { f.setSelectionRange(keep.s, keep.e); } catch (_) { /* 선택 범위를 못 쓰는 칸 */ } } }
    return true;
  }
  const selected = () => S.sessions.find((x) => x.id === S.selected);
  const nowMs = () => Date.now();
  const sinceText = (t) => (t.since ? ago(Math.max(0, (nowMs() - t.since) / 1000)) : "");

  function statusOf(t) {
    if (t.state === "blocked") {
      const k = (S.prompts[t.id] && S.prompts[t.id].kind) || (t.ask === "permission" ? "approval" : t.ask);
      return { cls: "waiting", label: k === "approval" ? "권한 요청" : k === "question" ? "답변 요청" : "확인 요청" };
    }
    if (t.state === "working") return { cls: "working", label: "진행 중" };
    return { cls: "idle", label: "대기 중" };
  }

  // ───────── 위: 브랜드 + 구독 한도 ─────────
  function renderTop() {
    swap($("#brand"), `<img src="marks/sheltie-mark.png" alt=""><div><b>Sheltie</b><span>${esc(S.machine || "")}</span></div>`);
    const box = $("#limits");
    const subs = S.conn === "error" ? [] : S.usage;
    if (!subs.length) { swap(box, ""); return; }
    swap(box, subs.map((sub) => {
      const asOf = Date.parse(sub.as_of);
      const stale = asOf && (nowMs() - asOf) / 1000 > 600;
      const cells = (sub.windows || []).map((w) => {
        const kind = w.kind === "session" ? "5시간" : "주간";
        const label = w.scope ? `${w.scope} · ${kind}` : kind;
        const p = Math.round(Number(w.used_percent) || 0);
        return `<div class="lim"><div class="lim-row"><span>${esc(label)}</span><b>${p}%</b></div>
          <div class="bar ${level(p)}" role="meter" aria-valuenow="${p}" aria-valuemin="0" aria-valuemax="100" aria-label="${esc(label)}"><i data-w="${Math.min(p, 100)}"></i></div>
          <div class="lim-reset">${w.resets_at ? resetText(w.resets_at) : ""}</div></div>`;
      }).join("");
      return `<div class="lim-group"><div class="lim-name">${esc(sub.name)}${sub.plan ? `<i>${esc(sub.plan)}</i>` : ""}${stale ? `<i>${ago((nowMs() - asOf) / 1000)} 기준</i>` : ""}</div>
        <div class="lim-cells">${cells || '<span class="lim-none">값 없음</span>'}</div></div>`;
    }).join(""));
  }

  // ───────── 왼쪽: 목록 ─────────
  function renderSide() {
    let body;
    if (S.conn === "loading") {
      body = '<div class="list pad" aria-busy="true">' + skel([70, 54, 82, 60, 48]) + "</div>";
    } else if (S.conn === "error" || !S.sessions.length) {
      body = '<div class="list"></div>';
    } else {
      body = '<div class="list">' + A.groupSessions(S.sessions).map((g) => {
        const rel = g.rel == null ? "" : g.rel;
        const closed = S.collapsed[rel];
        return `<button class="grp-head" data-act="fold" data-rel="${esc(rel)}" aria-expanded="${!closed}">${closed ? I.caretR : I.caret}<span>${g.rel == null ? "기타" : esc(folderLabel(g.rel))}</span><em>${g.items.length}</em></button>` +
          (closed ? "" : g.items.map((t) => {
            const st = statusOf(t);
            const when = sinceText(t);
            return `<button class="row" data-act="select" data-id="${esc(t.id)}" aria-current="${!S.creating && S.selected === t.id}">
              ${mark(t.agent || t.agent_kind)}
              <div><div class="row-title">${esc(t.title)}</div><div class="row-meta"><span class="st-${st.cls}">${st.label}</span>${when ? " · " + when : ""}</div></div>
              ${A.isUnseen(t, S.seen) ? '<span class="unseen-dot" role="img" aria-label="새 답"></span>' : "<span></span>"}</button>`;
          }).join(""));
      }).join("") + "</div>";
    }
    const el = $("#side");
    const list = el.querySelector(".list");
    const top = list ? list.scrollTop : 0;
    if (swap(el, `<div class="side-head"><button class="btn block" data-act="new">${I.plus}새 세션</button></div>` + body)) {
      const l2 = el.querySelector(".list");
      if (l2) l2.scrollTop = top;
    }
  }

  // ───────── 오른쪽: 대화 ─────────
  function renderMain() {
    const el = $("#main");
    const key = (S.creating ? "new" : S.selected || "") + "|" + S.conn;
    const keepForm = S._mainKey === key;
    S._mainKey = key;
    let html = "";
    if (S.conn === "error") {
      swap(el, `<div class="center"><h2>서버에 연결할 수 없습니다</h2>
        <p>Sheltie 서버가 응답하지 않습니다. 서버가 꺼져 있거나 토큰이 바뀌었을 수 있습니다.</p>
        <div class="btn-row"><button class="btn primary" data-act="retry">다시 시도</button><button class="btn" data-act="retoken">토큰 다시 입력</button></div></div>`);
      return;
    }
    if (S.conn === "loading") {
      swap(el, `<div class="center skel-main" aria-busy="true">${skel([40, 90, 75, 82])}</div>`);
      return;
    }
    if (S.creating) { swap(el, newHtml(), keepForm); applyNewState(el); return; }
    const t = selected();
    if (!t) {
      swap(el, S.sessions.length
        ? '<div class="center"><h2>세션을 골라 주세요</h2><p>왼쪽 목록에서 세션을 열면 대화가 여기에 보입니다.</p></div>'
        : `<div class="center"><h2>아직 세션이 없습니다</h2><p>PC 터미널에서 Claude Code나 Codex를 띄우면 여기에 나타납니다.</p><button class="btn primary" data-act="new">${I.plus}새 세션</button></div>`);
      return;
    }
    const st = statusOf(t);
    const tr = S.transcripts[t.id] || { turns: [], context: null, loaded: false };
    const c = tr.context && tr.context.size > 0 ? tr.context : null;
    const cp = c ? Math.round((c.used / c.size) * 100) : 0;
    const prompt = t.state === "blocked" ? S.prompts[t.id] : null;
    const canStop = t.state === "working" && t.caps.includes("cancel");
    const canSend = t.caps.includes("send");

    html += `<div class="m-head"><button class="back" data-act="back" aria-label="목록">${I.back}</button>${mark(t.agent || t.agent_kind)}
      <div class="m-title"><h1>${esc(t.title)}</h1><div class="m-sub"><span class="st-${st.cls}">${st.label}</span><span class="sep">·</span>${esc(agentName(t.agent || t.agent_kind))}<span class="sep">·</span>${t.cwd_rel == null ? "기타" : esc(folderLabel(t.cwd_rel))}${t.branch ? `<span class="sep">·</span>${esc(t.branch)}` : ""}</div></div></div>`;
    // 상태 줄: 고를 수 있는 모델·노력·권한(ACP 세션의 status.choices)은 누르면 위로 메뉴가 열리는 칩, 나머지는 글자
    const sp = A.statusItems(tr.status);
    const menu = S.menu && S.menu.id === t.id ? sp.find((i) => i.kind === S.menu.kind) : null;
    if (S.menu && S.menu.id === t.id && !menu) S.menu = null;
    const chip = (i) => `<button class="chip-st" data-act="chip" data-kind="${i.kind}" aria-haspopup="menu" aria-expanded="${menu === i}"${S.cfgBusy ? " disabled" : ""}>${esc(i.text)}</button>`;
    const stLine = sp.length ? `<span class="ctx-st">${sp.map((i) => (i.kind ? chip(i) : esc(i.text))).join('<span class="sep">·</span>')}</span>` : "";
    const menuHtml = menu ? `<div class="cmenu" id="cmenu" role="menu" aria-label="${CHOICE_NAME[menu.kind]}">${menu.items.map((o) =>
      `<button role="menuitemradio" aria-checked="${o.checked}" data-act="cfg" data-kind="${menu.kind}" data-v="${esc(o.value)}"${o.danger ? ' class="danger"' : ""}>${I.check}<span>${esc(o.label)}</span></button>`).join("")}</div>` : "";
    const over = cp > 100 ? " over" : "";
    // 맥락·모델·권한 모드는 입력창 바로 아래 줄(Enter 안내는 그 줄 오른쪽)
    const ctxHtml = c ? `<div class="ctx"><span class="ctx-use${over}">맥락 <b>${fmtK(c.used)} / ${fmtK(c.size)}</b></span><div class="bar ${level(cp)}" role="meter" aria-valuenow="${cp}" aria-valuemin="0" aria-valuemax="100" aria-label="맥락 사용량"><i data-w="${Math.min(cp, 100)}"></i></div><span class="ctx-pct${over}">${cp}%</span>${stLine}</div>` : (stLine ? `<div class="ctx">${stLine}</div>` : "");

    html += '<div class="scroll" id="scroll"><div class="col">';
    if (!tr.loaded) html += `<div aria-busy="true">${skel([40, 90, 75])}</div>`;
    if (tr.truncated && (S.limits[t.id] || 50) < 200) html += '<button class="more" data-act="older">이전 대화 불러오기</button>';
    html += tr.turns.map((turn) => {
      const parts = turn.parts || [];
      if (turn.role === "user") {
        const imgs = parts.filter((p) => p.kind === "file" && p.media === "image");
        let txt = parts.filter((p) => p.kind === "text").map((p) => p.text).join("\n");
        if (imgs.length) txt = txt.replace(/\[Image #\d+\]/g, "").trim();
        const thumbs = imgs.map((p) => `<button class="thumb" data-act="zoom" data-ref="${esc(p.ref)}" aria-label="사진 확대"><img alt="${esc(p.name)}" data-ref="${esc(p.ref)}"></button>`).join("");
        return txt || thumbs ? `<div class="turn u"><div>${thumbs ? `<div class="thumbs">${thumbs}</div>` : ""}${txt ? esc(txt) : ""}</div></div>` : "";
      }
      const inner = parts.map((p) =>
        p.kind === "tool" ? `<div class="tool">${I.caretR}<b>${esc(p.name)}</b><code>${esc(p.summary)}</code></div>` :
        p.kind === "file" ? `<div class="tool">${I.caretR}<b>파일</b><code>${esc(p.name)}</code></div>` :
        p.kind === "text" ? md(p.text) : "").join("");
      return inner ? '<div class="turn a">' + inner + "</div>" : "";
    }).join("");
    if (t.state === "working") html += `<div class="run"><span></span>작업 중${t.since ? ` <em>${Math.max(0, Math.round((nowMs() - t.since) / 1000))}초</em>` : ""}</div>`;
    html += "</div></div>";

    html += '<div class="dock"><div class="dock-in">';
    if (prompt) html += cardHtml(prompt, t);
    html += `<div class="composer"><textarea id="msg" rows="1" placeholder="답장" aria-label="답장" autocomplete="off" autocorrect="off" spellcheck="false" writingsuggestions="false" data-gramm="false"></textarea>
      ${canStop ? `<button class="stop" data-act="stop" aria-label="멈춤">${I.stop}멈춤</button>` : ""}
      <button class="send" data-act="send" aria-label="보내기" disabled>${I.up}</button></div>
      ${S.notice ? `<div class="auth-err" role="alert">${esc(S.notice)}</div>` : ""}<div class="foot">${ctxHtml}${S.notice ? "" : `<div class="hint">${canSend ? "Enter 보내기 · Shift+Enter 줄바꿈" : "이 세션은 PC 터미널에서 직접 실행돼서 승인·질문 답만 할 수 있습니다."}</div>`}</div>${menuHtml}</div></div>`;
    const fa = document.activeElement, mfv = fa && fa.closest && fa.closest("#cmenu") ? fa.dataset.v : null;
    const changed = swap(el, html, keepForm);
    // 폴링 중 S.prompts가 먼저 바뀌어도 클릭한 카드의 ID와 선택지로 답한다.
    if (prompt) el.querySelector(".card")._prompt = prompt;
    placeMenu();
    if (changed && mfv != null) { const f = Array.from(document.querySelectorAll("#cmenu [data-v]")).find((x) => x.dataset.v === mfv); if (f) f.focus(); }  // 2~3초 다시 그리기에도 메뉴 포커스 유지
    hydrateImages(t.id);
    const ta = $("#msg");
    if (ta) {
      if (changed && !keepForm) ta.value = S.drafts[t.id] || "";
      if (changed) autosize(ta);
      const sb = $(".send");
      if (sb) sb.disabled = !ta.value.trim() || !canSend || !!S.busy;
    }
  }

  // 설정 메뉴는 누른 칩 바로 위에 띄운다(칩 줄은 넘치면 잘리니 메뉴는 그 밖에 둔다)
  const CHOICE_NAME = { model: "모델", effort: "노력", mode: "권한 모드" };
  function placeMenu() {
    const m = document.getElementById("cmenu");
    if (!m || !S.menu) return;
    const c = document.querySelector(`.chip-st[data-kind="${S.menu.kind}"]`);
    if (!c) return;
    const r = c.getBoundingClientRect(), host = m.offsetParent ? m.offsetParent.getBoundingClientRect() : { left: 0, bottom: window.innerHeight };
    const left = Math.max(8, Math.min(r.left, window.innerWidth - m.offsetWidth - 8));
    m.style.left = (left - host.left) + "px";
    m.style.bottom = (host.bottom - r.top + 4) + "px";
  }
  function closeMenu(focusChip) {
    if (!S.menu) return;
    const kind = S.menu.kind;
    S.menu = null; renderMain();
    if (focusChip) { const c = document.querySelector(`.chip-st[data-kind="${kind}"]`); if (c) c.focus(); }
  }
  function menuFocus(dir) {
    const items = Array.from(document.querySelectorAll("#cmenu [role=menuitemradio]"));
    if (!items.length) return;
    let i = items.indexOf(document.activeElement);
    if (dir === 0) i = Math.max(0, items.findIndex((b) => b.getAttribute("aria-checked") === "true"));
    else i = (i + dir + items.length) % items.length;
    items[i].focus();
  }
  window.addEventListener("resize", placeMenu);

  // 사진: Bearer fetch → blob URL. 세션·ref별로 한 번만 받고 다시 그려도 재사용한다.
  const imgCache = new Map();
  function hydrateImages(id) {
    document.querySelectorAll("#scroll img[data-ref]").forEach((img) => {
      const ref = img.dataset.ref, key = id + "\n" + ref;
      let e = imgCache.get(key);
      if (!e) {
        e = { url: null, failed: false };
        imgCache.set(key, e);
        client.attachment(id, ref).then((b) => { e.url = URL.createObjectURL(b); }).catch(() => { e.failed = true; }).then(() => { if (S.selected === id) hydrateImages(id); });
      }
      if (e.url && img.getAttribute("src") !== e.url) img.src = e.url;
      else if (e.failed) img.closest(".thumb").classList.add("bad");
    });
  }
  function closeZoom() { const z = document.getElementById("zoom"); if (z) z.remove(); }
  function openZoom(src) {
    closeZoom();
    const z = document.createElement("div");
    z.id = "zoom"; z.className = "zoom"; z.setAttribute("role", "dialog"); z.setAttribute("aria-modal", "true"); z.setAttribute("aria-label", "사진 보기");
    z.innerHTML = `<img alt=""><button class="zoom-x" data-act="unzoom" aria-label="닫기">${I.x}</button>`;
    z.querySelector("img").src = src;
    document.body.appendChild(z);
    z.querySelector("button").focus();
  }

  function cardHtml(p, t) {
    const waited = t.since && nowMs() - t.since >= 60000 ? `${Math.floor((nowMs() - t.since) / 60000)}분째 대기` : "방금";
    const err = S.cardError ? `<div class="auth-err" role="alert">${esc(S.cardError)}</div>` : "";
    const dis = S.busy ? " disabled" : "";
    if (p.kind === "approval") {
      const alw = p.always_index != null;
      return `<div class="card" data-prompt-id="${esc(p.id)}" role="group" aria-label="권한 요청">
        <div class="card-head"><span class="kind">권한 요청</span><b>${esc(p.title)}</b><em>${waited}</em></div>
        <div class="card-body">${esc(p.body || p.question || "")}</div>
        <div class="card-actions"><button class="btn primary" data-act="approve"${dis}>허용</button>${alw ? `<button class="btn" data-act="always"${dis}>이 세션 동안 허용</button>` : ""}<button class="btn danger" data-act="reject"${dis}>거부</button></div>${err}</div>`;
    }
    const multi = !!p.multi_select;
    const picks = S.picks[p.id] || [];
    const opts = (p.options || []).filter((o) => o.index !== p.free_text_index);
    const free = p.free_text_index != null && !multi;
    return `<div class="card" data-prompt-id="${esc(p.id)}" role="group" aria-label="답변 요청">
      <div class="card-head"><span class="kind">답변 요청</span>${p.title ? `<b>${esc(p.title)}</b>` : ""}<em>${waited}</em></div>
      ${p.body ? `<div class="card-body">${esc(p.body)}</div>` : ""}
      <div class="card-q">${esc(p.question)}</div>
      ${opts.map((o) => `<button class="opt" data-act="pick" data-i="${o.index}" ${multi ? `aria-pressed="${picks.includes(o.index)}"` : ""}${dis}>${esc(o.label)}${o.description ? `<small>${esc(o.description)}</small>` : ""}</button>`).join("")}
      ${multi ? `<div class="card-actions"><button class="btn primary" data-act="picks"${picks.length && !S.busy ? "" : " disabled"}>보내기</button></div>` : ""}
      ${free ? `<div class="free"><input class="field" id="ft" placeholder="직접 입력" autocomplete="off"><button class="btn" data-act="freetext"${dis}>보내기</button></div>` : ""}${err}</div>`;
  }

  const AGENT_NOTE = { claude: "구독 로그인", agy: "Gemini Pro 구독", codex: "ChatGPT 로그인" };
  // catalog 순서 그대로. 옛 서버(필드 없음)에서도 깨지지 않게 installed 만 본다.
  function newAgents() {
    return (S.catalog || []).filter((e) => e && e.id).map((e) => ({ id: e.id, name: e.name || e.id, note: e.note || AGENT_NOTE[e.id] || "", installed: !!e.installed }));
  }
  const ROLES = [["plan", "계획"], ["build", "구현"]];
  function limitWhen(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return null;
    return d.toLocaleString("ko-KR", { month: "long", day: "numeric", hour: "numeric", minute: "2-digit" });
  }
  function catalogEntry(id) { return (S.catalog || []).find((a) => a.id === id); }
  function roleHtml() {
    if (!S.roles) return "";
    const rows = ROLES.map(([id, name]) => `<button class="agent-row role-row" role="radio" aria-checked="${S.draftRole === id}" data-act="role" data-id="${id}"><b>${name}</b><span class="radio"></span></button>`).join("");
    return `<span class="lbl">역할</span><div role="radiogroup" aria-label="역할">${rows}</div>
      <p class="hint">역할마다 마지막으로 쓴 에이전트를 불러오고 이번 선택을 기억합니다.</p>`;
  }
  function limitWarnHtml() {
    const e = catalogEntry(S.draftAgent);
    if (!e || !e.limit || !e.limit.exhausted) return "";
    const when = e.limit.resets_at ? limitWhen(e.limit.resets_at) : null;
    const text = when ? `${e.name} 한도를 다 썼습니다. ${when}에 다시 채워집니다.` : `${e.name} 한도를 다 썼습니다.`;
    const fb = e.fallback ? catalogEntry(e.fallback) : null;
    return `<div class="limit-warn"><span class="auth-err" role="alert">${esc(text)}</span>${fb ? `<button class="btn" data-act="fallback" data-id="${esc(fb.id)}">대신 ${esc(fb.name)} 쓰기</button>` : ""}</div>`;
  }
  function noPromptHtml() {
    const e = catalogEntry(S.draftAgent);
    if (!e || e.prompt !== false) return "";
    return `<p class="hint np">${esc(e.name)}은(는) 첫 지시를 받지 못해요. 시작한 뒤 답장으로 보내 주세요.</p>`;
  }
  function newHtml() {
    const ag = newAgents().map((a) => `<button class="agent-row" role="radio" aria-checked="${S.draftAgent === a.id}" data-act="agent" data-id="${a.id}" ${a.installed ? "" : "disabled"}>
      ${mark(a.id)}<div><b>${esc(a.name)}</b>${a.note ? ` <small>${esc(a.note)}</small>` : ""}</div><span class="radio"></span></button>`).join("");
    const chips = (S.draftPath && S.dirs.length ? S.dirs.map((d) => S.draftPath + "/" + d) : S.recent.length ? S.recent : S.dirs).slice(0, 8);
    return `<div class="m-head"><button class="back" data-act="back" aria-label="목록">${I.back}</button></div>
      <div class="new-wrap"><div class="new-col"><h1>새 세션</h1>
      ${roleHtml()}
      <span class="lbl">에이전트</span><div role="radiogroup" aria-label="에이전트">${ag}</div>${limitWarnHtml()}
      <label class="lbl" for="np">폴더</label><input class="field mono" id="np" spellcheck="false" autocomplete="off">
      ${S.folderError ? `<div class="auth-err" role="alert">${esc(S.folderError)}</div>` : ""}
      <div class="chips">${chips.map((r) => `<button data-act="path" data-p="${esc(r)}">~/${esc(r)}</button>`).join("")}</div>
      <label class="lbl" for="pp">첫 프롬프트</label><textarea class="field" id="pp" autocomplete="off" autocorrect="off" spellcheck="false" writingsuggestions="false" data-gramm="false" placeholder="에이전트에게 맡길 일을 적어 주세요"></textarea>
      ${noPromptHtml()}
      ${S.newError ? `<div class="auth-err" role="alert">${esc(S.newError)}</div>` : ""}
      <div class="form-actions"><button class="btn primary" data-act="start" disabled>시작</button><button class="btn" data-act="cancelNew">취소</button></div></div></div>`;
  }
  function applyNewState(el) {
    const np = $("#np"), pp = $("#pp");
    if (!np || !pp) return;
    if (el._newInit !== S._newSeq) { el._newInit = S._newSeq; np.value = S.draftPath ? "~/" + S.draftPath : "~/"; pp.value = S.draftPrompt; autosize(pp); }
    updateStart();
  }
  function updateStart() {
    const b = $('[data-act="start"]'), pp = $("#pp");
    if (!b || !pp) return;
    b.disabled = !!S.busy || (((S.draftAgent === "agy") || (catalogEntry(S.draftAgent) || {}).prompt_required === true) && !pp.value.trim());
  }

  function renderAuth() {
    const a = $("#auth");
    a.hidden = S.auth !== "token";
    if (a.hidden) { a._h = null; return; }
    swap(a, `<div class="auth-box"><img src="marks/sheltie-mark.png" alt="">
      <h1>토큰을 붙여 넣어 연결합니다</h1>
      <p>이 PC에서 Sheltie 서버가 돌고 있습니다. 서버 설정 파일 <code>~/.config/sheltie/config.json</code>의 <code>token</code> 값을 복사해 아래에 붙여 넣으세요. 토큰은 주소창에 넣지 않고 이 브라우저에만 저장합니다.</p>
      <label class="lbl first" for="tk">토큰</label>
      <input class="field mono" id="tk" type="password" autocomplete="off" spellcheck="false" placeholder="토큰 붙여 넣기">
      ${S.authError ? `<div class="auth-err" role="alert">${esc(S.authError)}</div>` : ""}
      <button class="btn primary block" data-act="token"${S.busy ? " disabled" : ""}>연결</button>
      <div class="auth-foot">폰 앱과 같은 토큰입니다. 앱을 연결할 때 쓴 QR에도 들어 있습니다. 주소마다 따로 저장돼서 localhost와 원격 주소에서 각각 한 번씩 붙여 넣어야 합니다.</div></div>`, true);
  }

  function render() {
    // 좁은 창: 목록이 비었거나 연결이 끊기면 안내가 있는 오른쪽 화면을 보인다
    $("#app").dataset.view = S.conn === "error" || (S.conn === "ok" && !S.sessions.length) ? "chat" : S.view;
    renderAuth(); renderTop(); renderSide(); renderMain();
  }

  // ───────── 서버와 맞추기 ─────────
  const client = A.createClient({ onUnauthorized: () => { S.auth = "token"; S.authError = null; stopPolling(); render(); } });
  const failed = (e) => { if (e && e.unauthorized) return true; S.conn = "error"; return false; };
  const lastTr = {};   // 대화는 4초보다 자주 읽지 않는다
  let pollList, pollUsage, pollDetail;

  const LAST_KEY = "sheltie.lastSelected";
  function lastSelected() { try { return localStorage.getItem(LAST_KEY); } catch (_) { return null; } }
  function rememberSelected(id) { try { if (id) localStorage.setItem(LAST_KEY, id); } catch (_) {} }
  async function loadList() {
    try {
      const r = await client.terminals();
      S.sessions = (r.terminals || []).filter((t) => t.claude !== false).map(A.normalizeTerminal);
      S.conn = "ok";
      // 처음 받은 목록의 done 은 이미 지난 일이라 안 본 점으로 치지 않는다(서버 재시작 때 앱도 같게 한다)
      if (!S.baselined) { S.baselined = true; S.sessions.forEach((t) => { if (t.state === "done") S.seen[t.id] = t.status_ms; }); }
      let sel = selected();
      if (S.selected && !sel && !S.pendingSelect) S.selected = null;
      if (S.pendingSelect && sel) S.pendingSelect = false;
      let fresh = false;
      // 새로고침 뒤 처음 고를 세션: 마지막으로 본 세션, 없으면 목록 맨 위(서버 순서가 아니라 사이드바에 보이는 순서)
      if (!S.selected && S.sessions.length && !S.creating && window.innerWidth > 760) {
        const last = lastSelected();
        S.selected = (last && S.sessions.some((t) => t.id === last)) ? last : A.groupSessions(S.sessions)[0].items[0].id;
        sel = selected(); fresh = true;
      }
      if (sel && sel.state === "done") S.seen[sel.id] = sel.status_ms;
      if (fresh) loadDetail(true);
    } catch (e) { if (failed(e)) return; }
    render();
  }
  async function loadUsage() {
    try { const r = await client.usage(); S.usage = r.subscriptions || []; } catch (e) { if (e && e.unauthorized) return; }
    renderTop();
  }
  async function loadDetail(force) {
    const t = selected();
    if (!t || S.conn !== "ok") return;
    const id = t.id;
    const jobs = [];
    if (t.state === "blocked") {
      jobs.push(client.prompt(id).then((r) => { if (r.prompt) S.prompts[id] = r.prompt; else delete S.prompts[id]; }).catch(() => {}));
    } else if (S.prompts[id]) { delete S.prompts[id]; delete S.picks[id]; S.cardError = null; }
    if (force || !lastTr[id] || nowMs() - lastTr[id] >= 4000) {
      lastTr[id] = nowMs();
      jobs.push(client.transcript(id, S.limits[id] || 50).then((r) => {
        S.transcripts[id] = { turns: r.turns || [], truncated: !!r.truncated, context: r.context || null, status: r.status || null, loaded: true };
      }).catch((e) => { if (e && e.status === 404) delete S.transcripts[id]; }));
    }
    await Promise.all(jobs);
    if (S.selected === id) renderMain();
  }
  function startPolling() {
    const hidden = () => document.hidden;
    pollList = pollList || A.makePoller(loadList, 5000, { isHidden: hidden });
    pollUsage = pollUsage || A.makePoller(loadUsage, 60000, { isHidden: hidden });
    pollDetail = pollDetail || A.makePoller(() => loadDetail(false), 3000, { isHidden: hidden });
    pollList.start(); pollUsage.start(); pollDetail.start();
    if (!S.machine) client.health().then((h) => { S.machine = h.name || ""; renderTop(); }).catch(() => {});
    client.catalog().then((r) => { S.catalog = r.agents || []; S.roles = r.roles && typeof r.roles === "object" ? r.roles : null; pickAgent(); }).catch(() => {});
  }
  function stopPolling() { [pollList, pollUsage, pollDetail].forEach((p) => p && p.stop()); }
  function pickAgent() {
    const ok = newAgents().filter((a) => a.installed);
    if (!ok.find((a) => a.id === S.draftAgent) && ok.length) S.draftAgent = ok[0].id;
  }
  function refreshSoon(ms) { setTimeout(() => { if (pollList) pollList.now(); loadDetail(true); }, ms || 700); }

  // ───────── 동작 ─────────
  async function act(name, b) {
    const sel = selected();
    const card = b && b.closest(".card");
    const p = card && card._prompt;
    const approveIdx = (p) => (p.approve_index != null ? p.approve_index : 0);
    const answer = async (answerBody) => {
      if (!p) return;
      const clearPrompt = () => {
        if (S.prompts[sel.id]?.id === p.id) delete S.prompts[sel.id];
        delete S.picks[p.id];
      };
      S.busy = true; S.cardError = null; renderMain();
      try {
        await client.answerPrompt(sel.id, p.id, answerBody);
        clearPrompt();
        refreshSoon(400);
      } catch (e) {
        if (e.unauthorized) return;
        if (e.code === "no_allow_once") {
          clearPrompt();
          if (S.selected === sel.id) {
            const message = "한 번 허용을 지원하지 않아 요청을 거부했습니다.";
            S.notice = message;
            setTimeout(() => { if (S.notice === message) { S.notice = null; renderMain(); } }, 4000);
          }
          refreshSoon(400);
          return;
        }
        S.cardError = A.errorText(e);
        if (e.code === "prompt_changed" || e.code === "not_blocked") { clearPrompt(); refreshSoon(0); }
      } finally { S.busy = false; renderMain(); }
    };
    if (name === "token") {
      const v = $("#tk").value.trim();
      if (!v) { S.authError = A.errorText(new A.ApiError(401, "unauthorized")); return render(); }
      S.busy = true; render();
      try { await client.login(v); S.auth = "ok"; S.authError = null; S.conn = "loading"; startPolling(); }
      catch (e) { S.authError = A.errorText(e); }
      S.busy = false; return render();
    }
    if (name === "approve" && sel && p) return answer({ option_index: approveIdx(p) });
    if (name === "always" && sel && p) return answer({ option_index: p.always_index });
    if (name === "reject" && sel && p) return answer({ option_index: p.reject_index });
    if (name === "pick" && sel && p) {
      const i = Number(b.dataset.i);
      if (p.multi_select) { const a = S.picks[p.id] || (S.picks[p.id] = []); const k = a.indexOf(i); if (k >= 0) a.splice(k, 1); else a.push(i); return renderMain(); }
      return answer({ option_index: i });
    }
    if (name === "picks" && sel && p) return answer({ option_indices: (S.picks[p.id] || []).slice().sort((x, y) => x - y) });
    if (name === "freetext" && sel && p) { const v = (card.querySelector("#ft").value || "").trim(); if (v) return answer({ text: v }); return; }
    if (name === "send" && sel) {
      const ta = $("#msg"); const text = ta && ta.value.trim();
      if (!text) return;
      S.busy = true; S.notice = null; renderMain();
      try { await client.send(sel.id, text); S.drafts[sel.id] = ""; ta.value = ""; autosize(ta); refreshSoon(700); }
      catch (e) { if (e.unauthorized) return; S.notice = A.errorText(e); setTimeout(() => { S.notice = null; renderMain(); }, 4000); }
      S.busy = false; return renderMain();
    }
    if (name === "stop" && sel) {
      try { await client.cancel(sel.id); refreshSoon(500); }
      catch (e) { if (e.unauthorized) return; S.notice = A.errorText(e); setTimeout(() => { S.notice = null; renderMain(); }, 4000); renderMain(); }
      return;
    }
    if (name === "cfg" && sel) {
      const id = sel.id, kind = b.dataset.kind, value = b.dataset.v;
      S.menu = null; S.cfgBusy = true; S.notice = null; renderMain();
      try {
        const r = await client.setConfig(id, kind, value);
        if (S.transcripts[id] && r.status) S.transcripts[id].status = r.status;
      } catch (e) { if (e.unauthorized) return; S.notice = A.errorText(e); setTimeout(() => { S.notice = null; renderMain(); }, 4000); }
      S.cfgBusy = false; renderMain();
      const c = document.querySelector(`.chip-st[data-kind="${kind}"]`); if (c) c.focus();
      return;
    }
    if (name === "older" && sel) { S.limits[sel.id] = Math.min(200, (S.limits[sel.id] || 50) + 50); return loadDetail(true); }
    if (name === "start") {
      const prompt = ($("#pp").value || "").trim();
      const path = ($("#np").value || "").trim().replace(/^~\/?/, "").replace(/\/+$/, "");
      S.busy = true; S.newError = null; S.folderError = null; renderMain();
      try {
        const r = await client.createAgent(S.draftAgent, path, prompt, S.draftRole);
        if (S.draftRole && S.roles) S.roles[S.draftRole] = S.draftAgent;
        S.creating = false; S.draftPrompt = ""; S.selected = r.id; rememberSelected(r.id); S.pendingSelect = true; S.view = "chat"; S._newSeq++;
        refreshSoon(300);
      } catch (e) {
        if (e.unauthorized) return;
        if (e.code === "bad_path") S.folderError = A.errorText(e); else S.newError = A.errorText(e);
        if (e.code === "prompt_required") { const pp = $("#pp"); if (pp) pp.focus(); }
      }
      S.busy = false; return render();
    }
  }

  let folderTimer = null;
  function folderLookup() {
    clearTimeout(folderTimer);
    folderTimer = setTimeout(async () => {
      try {
        const r = await client.folders(S.draftPath);
        S.dirs = (r.dirs || []).slice(0, 12); if (!S.recent.length) S.recent = r.recent || []; S.folderError = null;
      } catch (e) { if (e.unauthorized) return; S.dirs = []; S.folderError = e.code === "bad_path" ? A.errorText(e) : null; }
      renderMain();
    }, 300);
  }
  async function openNew() {
    S.creating = true; S.view = "chat"; S.newError = null; S.folderError = null; S._newSeq++;
    S.draftPath = ""; S.dirs = [];
    try { const r = await client.folders(""); S.recent = r.recent || []; S.dirs = r.dirs || []; } catch (e) { if (e.unauthorized) return; }
    render();
  }

  document.addEventListener("click", (e) => {
    const zm = document.getElementById("zoom");
    if (zm && e.target.tagName !== "IMG") { closeZoom(); return; }
    const b = e.target.closest("[data-act]");
    if (S && S.menu && !e.target.closest("#cmenu") && !(b && b.dataset.act === "chip")) closeMenu(false);  // 바깥을 누르면 닫는다
    if (!b || !S || b.disabled) return;
    const act0 = b.dataset.act;
    if (act0 === "chip") {
      const open = S.menu && S.menu.id === S.selected && S.menu.kind === b.dataset.kind;
      S.menu = open ? null : { id: S.selected, kind: b.dataset.kind };
      renderMain();
      if (!open) menuFocus(0);
      return;
    }
    if (act0 === "zoom") { const im = b.querySelector("img"); if (im && im.src.startsWith("blob:")) openZoom(im.src); return; }
    if (act0 === "select") {
      S.selected = b.dataset.id; rememberSelected(S.selected); S.creating = false; S.view = "chat"; S.notice = null; S.cardError = null; S.menu = null;
      const t = selected(); if (t && t.state === "done") S.seen[t.id] = t.status_ms;
      render(); loadDetail(true); return;
    }
    if (act0 === "new") { openNew(); return; }
    if (act0 === "cancelNew") S.creating = false;
    else if (act0 === "back") { S.view = "list"; S.creating = false; }
    else if (act0 === "fold") S.collapsed[b.dataset.rel] = !S.collapsed[b.dataset.rel];
    else if (act0 === "role") {
      S.draftRole = S.draftRole === b.dataset.id ? null : b.dataset.id;
      const want = S.draftRole && S.roles && S.roles[S.draftRole], e = want && newAgents().find((a) => a.id === want);
      if (e && e.installed) S.draftAgent = want;
      S.newError = null;
    }
    else if (act0 === "fallback") { S.draftAgent = b.dataset.id; S.newError = null; }
    else if (act0 === "agent") { S.draftAgent = b.dataset.id; S.newError = null; }
    else if (act0 === "path") { S.draftPath = b.dataset.p; const np = $("#np"); if (np) np.value = "~/" + S.draftPath; S.dirs = []; folderLookup(); }
    else if (act0 === "retry") { S.conn = "loading"; render(); if (pollList) pollList.now(); return; }
    else if (act0 === "retoken") { stopPolling(); S.auth = "token"; S.authError = null; }
    else { act(act0, b); return; }
    render();
  });
  document.addEventListener("input", (e) => {
    const id = e.target.id;
    if (id === "pp") { S.draftPrompt = e.target.value; autosize(e.target); updateStart(); return; }
    if (id === "np") { S.draftPath = e.target.value.replace(/^~\/?/, "").replace(/\/+$/, ""); folderLookup(); return; }
    if (id !== "msg") return;
    const ta = e.target;
    autosize(ta);
    if (S.selected) S.drafts[S.selected] = ta.value;
    const t = selected();
    $(".send").disabled = !ta.value.trim() || !(t && t.caps.includes("send")) || !!S.busy;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && document.getElementById("zoom")) { e.preventDefault(); closeZoom(); return; }
    if (S && S.menu) {
      if (e.key === "Escape") { e.preventDefault(); closeMenu(true); return; }
      if (e.target.closest && e.target.closest("#cmenu")) {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); menuFocus(e.key === "ArrowDown" ? 1 : -1); return; }
        if (e.key === "Tab") { closeMenu(true); e.preventDefault(); return; }
      }
    }
    if (e.target.id === "msg" && e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); const s = $(".send"); if (!s.disabled) s.click(); }
    if (e.target.id === "tk" && e.key === "Enter") { e.preventDefault(); const s = $('[data-act="token"]'); if (s && !s.disabled) s.click(); }
    if (e.target.id === "ft" && e.key === "Enter" && !e.isComposing) { e.preventDefault(); act("freetext", e.target); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && S && S.auth === "ok") [pollList, pollUsage, pollDetail].forEach((p) => p && p.now()); });
  window.setInterval(() => { if (S && S.auth === "ok" && S.conn === "ok") renderTop(); }, 30000);

  S = {
    auth: client.hasToken() ? "ok" : "token", authError: null, conn: "loading", view: "list", creating: false,
    usage: [], sessions: [], selected: null, transcripts: {}, prompts: {}, picks: {}, drafts: {}, seen: {}, limits: {},
    catalog: null, roles: null, draftRole: null, recent: [], dirs: [], draftAgent: "claude", draftPath: "", draftPrompt: "", collapsed: {},
    machine: "", busy: false, notice: null, menu: null, cfgBusy: false, cardError: null, newError: null, folderError: null, pendingSelect: false, baselined: false, _newSeq: 0,
  };
  S.view = window.innerWidth > 760 ? "chat" : "list";
  render();
  if (S.auth === "ok") startPolling();
  window.Sheltie = { get state() { return S; } };
})();
