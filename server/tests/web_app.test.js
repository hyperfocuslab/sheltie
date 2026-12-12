const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const api = require("../web/api.js");

// app.js의 실제 폴링·렌더·클릭을 가짜 API와 카드 하나짜리 DOM에서 실행한다.
for (const [action, index, denied, same] of [
  ["approve", 0], ["always", 1], ["reject", 2], ["approve", 0, true],
  ["approve", 0, false, "approval"], ["pick", 0, false, "question"],
]) {
  const title = same ? `문구가 같아도 ID가 바뀌면 누르던 카드를 교체한다 (${same})`
              : denied ? "한 번 허용이 불가능해 거절되면 카드가 닫혀도 알린다"
                       : `다음 요청을 받았어도 아직 보이는 카드의 ID와 선택지로 답한다 (${action})`;
  test(title, async () => {
    const events = {}, nodes = {}, answers = [];
    let card;
    const document = {
      addEventListener(name, fn) { events[name] = fn; },
      getElementById() { return null; },
      querySelectorAll() { return []; },
      querySelector(s) {
        if (!["#app", "#auth", "#brand", "#limits", "#side", "#main"].includes(s)) return null;
        return nodes[s] ||= {
          dataset: {}, querySelectorAll: () => [], querySelector: (q) => q === ".card" ? card : null,
          set innerHTML(html) { this.html = html; if (s === "#main") card = {}; },
          get innerHTML() { return this.html; },
        };
      },
    };
    const prompts = [
      { id: "A", title: "first", kind: "approval", always_index: 1, reject_index: 2 },
      { id: "B", title: "second", kind: "approval", approve_index: 2, always_index: 0, reject_index: 1 },
    ];
    if (same) {
      prompts[1].title = prompts[0].title;
      for (const p of prompts) Object.assign(p, { kind: same, options: [{ index: 0, label: "yes" }] });
    }
    let release, now = 1000;
    const client = {
      hasToken: () => true, health: async () => ({}), catalog: async () => ({}), usage: async () => ({}),
      terminals: async () => ({ terminals: [{ id: "h1", status: { state: "blocked" }, caps: [] }] }),
      prompt: async () => ({ prompt: prompts.shift() }),
      transcript: async () => prompts.length ? {} : new Promise((r) => { release = r; }),
      answerPrompt: async (tid, pid, body) => {
        answers.push([tid, pid, body.option_index]);
        if (denied) throw new api.ApiError(409, "no_allow_once");
      },
    };
    const polls = [];
    const window = {
      innerWidth: 1000, addEventListener() {}, setInterval() {}, SheltieMd: {},
      SheltieApi: { ...api, createClient: () => client, makePoller(fn) { polls.push(fn); return { start() {} }; } },
    };
    vm.runInNewContext(fs.readFileSync(require.resolve("../web/app.js"), "utf8"),
                       { window, document, Date: { now: () => now }, setTimeout() {} });
    await polls[0]();
    await new Promise(setImmediate);
    now += 5000;
    const pending = polls[2]();
    await new Promise(setImmediate);
    assert.match(nodes["#main"].innerHTML, /<b>first<\/b>/);
    const pressed = card;
    const button = { dataset: { act: action, i: "0" }, closest: (q) => q === ".card" ? pressed : button };
    if (same) {
      release({});
      await pending;
      assert.notEqual(card, pressed);
      events.click({ target: button });
      assert.deepEqual(answers, [["h1", "A", index]]);
      return;
    }
    events.click({ target: button });
    release({});
    await pending;
    assert.deepEqual(answers, [["h1", "A", index]]);
    assert.match(nodes["#main"].innerHTML, /<b>second<\/b>/);
    if (denied) assert.match(nodes["#main"].innerHTML, /한 번 허용.*거부/);
  });
}
