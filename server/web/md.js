/* Sheltie 웹 화면의 마크다운 변환. 글자는 전부 esc()를 거쳐서만 html 이 된다.
   링크는 http/https 만 <a>(새 탭, noopener noreferrer)로 만들고, 그 밖의 주소는 글자만 보인다. 코드 스팬 안은 바꾸지 않는다.
   node 시험: node --test server/tests/md.test.js */
(function (root) {
  "use strict";
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const TOKEN = /`([^`]+)`|\[([^\]\n]+)\]\(((?:[^()\s]|\([^()\s]*\))*)\)|(https?:\/\/[^\s<`]+)/g;
  // 코드·링크는 자리표시자로 빼 두고, 나머지만 esc 와 굵게를 거친 뒤 되돌린다.
  function inline(src, noLinks) {
    const hold = [];
    const put = (html) => "\u0000" + (hold.push(html) - 1) + "\u0000";
    let s = String(src).replace(/\u0000/g, "").replace(TOKEN, (m, code, text, url, bare) => {
      if (code != null) return put(`<code>${esc(code)}</code>`);
      if (text != null) {
        if (noLinks || !/^https?:\/\/[^\s]+$/i.test(url)) return put(inline(text, noLinks));
        return put(`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${inline(text, true)}</a>`);
      }
      if (noLinks) return put(esc(m));
      let u = bare, tail = "";
      for (;;) {
        const c = u.slice(-1);
        const open = (u.match(/\(/g) || []).length, close = (u.match(/\)/g) || []).length;
        if (/[.,;:!?'"\]*]/.test(c) || (c === ")" && close > open)) { tail = c + tail; u = u.slice(0, -1); } else break;
      }
      if (!/^https?:\/\/[^\s]/i.test(u)) return put(esc(m));
      return put(`<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(u)}</a>`) + esc(tail);
    });
    s = esc(s).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    return s.replace(/\u0000(\d+)\u0000/g, (m, n) => hold[Number(n)]);
  }

  const ITEM = /^( *)([-*]|\d{1,9}[.)]) +(.*)$/;
  const indentOf = (l) => l.length - l.trimStart().length;
  const isFence = (l) => l.trimStart().startsWith("```");
  // 문단 도중에 목록이 시작되는 줄: 번호는 1. 만(문장 속 "2024. " 같은 것을 목록으로 보지 않게).
  const startsList = (l) => { const m = ITEM.exec(l); return !!m && (/^[-*]$/.test(m[2]) || parseInt(m[2], 10) === 1); };

  function blocks(lines) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const l = lines[i];
      if (isFence(l)) {
        const ind = indentOf(l), lang = l.trim().slice(3).trim(), buf = [];
        i++;
        while (i < lines.length && !isFence(lines[i])) { buf.push(lines[i].slice(Math.min(ind, indentOf(lines[i])))); i++; }
        i++;
        out.push(`<pre>${lang ? `<span class="lang">${esc(lang)}</span>` : ""}<code>${esc(buf.join("\n"))}</code></pre>`);
      } else if (ITEM.test(l)) {
        i = list(lines, i, out);
      } else if (l.trim() === "") {
        i++;
      } else {
        const buf = [];
        while (i < lines.length && lines[i].trim() !== "" && !isFence(lines[i]) && !startsList(lines[i])) buf.push(lines[i++].trim());
        out.push(`<p>${inline(buf.join(" "))}</p>`);
      }
    }
    return out.join("");
  }

  // lines[i]에서 시작하는 목록 하나를 out 에 넣고 다음 줄 번호를 돌려준다.
  // 항목 본문 = 항목보다 더 들여 쓴 줄(사이 빈 줄 포함)과 들여 쓰지 않은 이어 쓰기 줄. 본문은 들여쓰기를 벗겨 blocks 로 다시 그린다(중첩).
  function list(lines, i, out) {
    const first = ITEM.exec(lines[i]);
    const ordered = /\d/.test(first[2]), base = first[1].length;
    const start = ordered ? parseInt(first[2], 10) : 1;
    const items = [];
    while (i < lines.length) {
      const m = ITEM.exec(lines[i]);
      if (!m || m[1].length < base || /\d/.test(m[2]) !== ordered) break;
      const ind = m[1].length;
      const rest = [];
      i++;
      while (i < lines.length) {
        if (lines[i].trim() === "") {
          let j = i;
          while (j < lines.length && lines[j].trim() === "") j++;
          if (j < lines.length && indentOf(lines[j]) > ind) { while (i < j) rest.push(lines[i++]); continue; }
          break;
        }
        if (indentOf(lines[i]) > ind) { rest.push(lines[i++]); continue; }
        if (ITEM.test(lines[i]) || isFence(lines[i])) break;
        rest.push(lines[i++]);
      }
      const deeper = rest.filter((x) => x.trim() !== "" && indentOf(x) > ind).map(indentOf);
      const cut = deeper.length ? Math.min.apply(null, deeper) : 0;
      items.push(`<li>${blocks([m[3]].concat(rest.map((x) => x.slice(Math.min(cut, indentOf(x))))))}</li>`);
    }
    const tag = ordered ? "ol" : "ul";
    out.push(`<${tag}${ordered && start !== 1 ? ` start="${start}"` : ""}>${items.join("")}</${tag}>`);
    return i;
  }

  const md = (src) => blocks(String(src).split("\n"));
  const api = { md, inline, esc };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.SheltieMd = api;
})(typeof window !== "undefined" ? window : globalThis);
