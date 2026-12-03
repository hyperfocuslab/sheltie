// PC 웹 화면 마크다운 변환(server/web/md.js) 시험: node --test server/tests/md.test.js
const test = require("node:test");
const assert = require("node:assert");
const { md } = require("../web/md.js");

test("들여 쓴 하위 목록은 중첩 ul 이 된다", () => {
  const h = md("- **공개 저장소 README** (`c75d074`): 설명\n  - 그때 되는 것: a\n  - herdr-core가 있어야 되는 것: b\n- **홈페이지**: c");
  assert.equal(h, "<ul><li><p><strong>공개 저장소 README</strong> (<code>c75d074</code>): 설명</p><ul><li><p>그때 되는 것: a</p></li><li><p>herdr-core가 있어야 되는 것: b</p></li></ul></li><li><p><strong>홈페이지</strong>: c</p></li></ul>");
  assert.ok(!h.includes("- "));
});

test("4칸 들여쓰기, * 마커, 3단 중첩", () => {
  assert.equal(md("* a\n    * b\n        * c\n* d"), "<ul><li><p>a</p><ul><li><p>b</p><ul><li><p>c</p></li></ul></li></ul></li><li><p>d</p></li></ul>");
});

test("번호 목록과 그 안의 하위 목록, 시작 번호", () => {
  assert.equal(md("1. 하나\n   - 가\n   - 나\n2. 둘"), "<ol><li><p>하나</p><ul><li><p>가</p></li><li><p>나</p></li></ul></li><li><p>둘</p></li></ol>");
  assert.ok(md("3. x\n4. y").startsWith('<ol start="3">'));
  assert.equal(md("- a\n  1. b\n  2. c"), "<ul><li><p>a</p><ol><li><p>b</p></li><li><p>c</p></li></ol></li></ul>");
});

test("항목 다음 줄 이어 쓰기와 들여 쓴 문단", () => {
  assert.equal(md("- 첫 줄\n  이어서\n- 둘"), "<ul><li><p>첫 줄 이어서</p></li><li><p>둘</p></li></ul>");
  assert.equal(md("- 항목\n\n  들여 쓴 문단\n- 다음"), "<ul><li><p>항목</p><p>들여 쓴 문단</p></li><li><p>다음</p></li></ul>");
});

test("목록 뒤 일반 문단, 문단 사이 목록, 코드 블록", () => {
  assert.equal(md("가\n- a\n- b\n\n나"), "<p>가</p><ul><li><p>a</p></li><li><p>b</p></li></ul><p>나</p>");
  assert.equal(md("- a\n  ```js\n  x < 1\n  ```\n- b"), "<ul><li><p>a</p><pre><span class=\"lang\">js</span><code>x &lt; 1</code></pre></li><li><p>b</p></li></ul>");
  assert.equal(md("```\n- not list\n```"), "<pre><code>- not list</code></pre>");
});

test("문장 속 2024. 같은 번호는 목록이 아니다", () => {
  assert.equal(md("올해는\n2024. 12월"), "<p>올해는 2024. 12월</p>");
});

test("http/https 링크는 새 탭 링크", () => {
  assert.equal(md("[글](https://a.com/x?a=1&b=2)"), '<p><a href="https://a.com/x?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">글</a></p>');
  assert.ok(md("[x](http://a.com)").includes('rel="noopener noreferrer"'));
});

test("http 외 주소는 글자만 보인다(javascript:, data:, #, 상대 경로)", () => {
  for (const u of ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "#local_91b7", "/a/b", "../x", "vbscript:x"]) {
    assert.equal(md(`[ACP 세션](${u})`), "<p>ACP 세션</p>", u);
  }
  assert.ok(!md("[x](javascript:alert(1))").includes("href"));
});

test("링크 글자·주소의 html 은 이스케이프된다", () => {
  const h = md('[<img src=x onerror=alert(1)>](https://a.com/"onmouseover="x)');
  assert.ok(!h.includes("<img"));
  assert.ok(h.includes('href="https://a.com/&quot;onmouseover=&quot;x"'));
  assert.ok(!md("<script>alert(1)</script>").includes("<script"));
  assert.ok(!md("- <b onclick=x>").includes("<b "));
});

test("코드 스팬 안의 링크·URL·굵게는 바꾸지 않는다", () => {
  assert.equal(md("`[a](https://x.com)` 와 `https://y.com` 와 `**z**`"), "<p><code>[a](https://x.com)</code> 와 <code>https://y.com</code> 와 <code>**z**</code></p>");
});

test("맨 URL은 링크로 만들고 끝 문장부호는 뺀다", () => {
  assert.equal(md("봐: https://a.com/x."), '<p>봐: <a href="https://a.com/x" target="_blank" rel="noopener noreferrer">https://a.com/x</a>.</p>');
  assert.ok(md("(https://a.com/x)").includes('href="https://a.com/x"'));
  assert.ok(md("https://a.com/w_(x),").includes('href="https://a.com/w_(x)"'));
  assert.ok(md("https://a.com?a=1&b=2").includes("a=1&amp;b=2"));
});

test("링크 글자 안의 URL은 중첩 링크가 되지 않고 굵게는 된다", () => {
  const h = md("[https://a.com](https://a.com) [**진하게**](https://b.com)");
  assert.equal((h.match(/<a /g) || []).length, 2);
  assert.ok(h.includes("<strong>진하게</strong></a>"));
});

test("입력에 든 NUL 자리표시자로 코드를 위조할 수 없다", () => {
  assert.equal(md("a\u00000\u0000b `x`"), "<p>a0b <code>x</code></p>");
});
