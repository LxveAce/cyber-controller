const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const mount = require("../src/ui/web/static/lora_panel.js");

const settle = () => new Promise(resolve => setImmediate(resolve));
const permission = { ok: true, danger: "lab-only", used_s: 0.5, allowed_s: 36 };
const page = { rows: [], next_cursor: 7, dropped: 0, permissions: { meshtastic: permission } };

function openChat(replies) {
  const doc = fakeDocument();
  const nodes = {};
  doc.getElementById = id => nodes[id] ||= doc.createElement("div");
  doc.addEventListener = () => {};
  doc.getElementById("view-lora").className = "on";
  doc.getElementById("subpanel-lora-chat").className = "on";
  const env = {
    CSRF_TOKEN: "test",
    setTimeout(fn) { this.next = fn; },
    clearTimeout() { this.next = null; },
    async fetch(url, options) {
      const path = url.slice("/api/lora/".length);
      if (path === "state" || path === "identity") return { ok: true, json: () => ({ available: true }) };
      const data = await replies(path, options);
      return { status: data.status || 200, ok: !data.status, json: () => data };
    }
  };
  const panel = mount(doc, env);
  return { root: nodes["lora-chat-root"], env, panel, doc };
}

test("a pending message changes state without new incoming rows or replacing the draft", async () => {
  const paths = [];
  const { root, env } = openChat(path => {
    paths.push(path);
    return { ...page, outgoing: [{ id: "mine-1", mine: true, network: "meshcore", time_utc: 1,
      text: "<img src=x>", state: paths.length === 1 ? "sending" : "sent" }] };
  });
  await settle();
  assert.match(root.textContent, /sending<img src=x>/);
  assert.equal(tagged(root, "img").length, 0);
  const draft = tagged(root, "textarea")[0];
  draft.value = "next";
  await env.next();
  assert.match(paths[1], /cursor=7/);
  assert.match(root.textContent, /sent<img src=x>/);
  assert.equal(tagged(root, "textarea")[0].value, "next");
});

test("send forwards CSRF and retries the same message only after explicit consent", async () => {
  const sent = [];
  const { root, env } = openChat((path, options) => {
    if (!options) return page;
    sent.push({ path, csrf: options.headers["X-CSRF-Token"], ...JSON.parse(options.body) });
    return sent.length === 1 ? { status: 409, level: "lab-only", error: "confirm_required" }
      : { ok: true, state: "sent" };
  });
  await settle();
  env.confirm = text => text.includes("lab-only") && text.includes("hello");
  const draft = tagged(root, "textarea")[0];
  draft.value = "hello";
  draft.fire("input");
  button(root, "Send").click();
  await settle();
  const body = { path: "chat", csrf: "test", network: "meshtastic", text: "hello" };
  assert.deepEqual(sent, [body, { ...body, confirm: true }]);
  assert.equal(draft.value, "");
});

test("leaving the view ignores a late chat poll and stops the timer", async () => {
  let finish;
  const { root, env, doc, panel } = openChat(() => new Promise(resolve => { finish = resolve; }));
  await settle();
  doc.getElementById("view-lora").className = "";
  panel.syncVisibility();
  finish({ ...page, rows: [{ text: "stale" }] });
  await settle();
  assert.doesNotMatch(root.textContent, /stale/);
  assert.equal(env.next, null);
});

test("a drive shows its current turn and keeps control of the listener", async () => {
  const { doc, env, panel } = openChat(() => page);
  await settle();
  doc.getElementById("subpanel-lora-chat").className = "";
  doc.getElementById("subpanel-lora-radio").className = "on";
  const turn = { network: "meshcore", label: "Public", freq_hz: 910525000 };
  const state = { available: true, running: true, session_id: "drive", turns: [turn], current: turn };
  env.fetch = async url => ({ ok: true, json: () => url.endsWith("/state") ? state : { rows: [] } });
  panel.syncVisibility();
  await settle();
  const root = doc.getElementById("lora-radio-root");
  assert.match(root.textContent, /Drive listening/);
  assert.match(root.textContent, /Now · MeshCore · Public/);
  assert.ok(button(root, "Listen").disabled);
  assert.ok(button(root, "Stop listening").disabled);
});
