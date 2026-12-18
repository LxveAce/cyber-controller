"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const vm = require("node:vm");
const {fakeDocument, FakeNode, tagged} = require("./fake_dom.cjs");
const {createHarness} = require("./workspace/harness.cjs");
const path = "../src/ui/web/workspace/pages/operate/messages/chat";
const {commands} = require(path + ".json");

function panel(reply) {
  const doc = fakeDocument();
  const events = new FakeNode(doc, "main");
  doc.addEventListener = events.addEventListener.bind(events);
  const root = doc.createElement("div");
  const raw = doc.createElement("pre");
  root.parentElement = doc.createElement("section");
  events.querySelector = () => raw;
  events.prepend = section => events.append(section);
  root.closest = () => events;
  const harness = createHarness({routes: {"POST /api/work/invoke": {body: reply}}});
  const context = {
    requests: {}, document: {}, connected: true, documentId: "one", revision: 1,
    registry: {commands, reason: () => ""},
    async invoke(id, data) {
      assert.equal(id, "messages.history");
      assert.deepEqual(Object.keys(data), []);
      const response = await harness.fetch("/api/work/invoke", {method: "POST"});
      const result = await response.json();
      raw.textContent = JSON.stringify(result);
      context.document.result = result;
      return result;
    }
  };
  let view;
  const WorkspaceRoutes = {registerExtension(slug, name, mount) {
    assert.equal(slug, "messages");
    assert.equal(name, "chat");
    view = mount(root, context);
  }};
  vm.runInNewContext(readFileSync(require.resolve(path + ".js"), "utf8"),
    {WorkspaceRoutes, AbortController});
  const [read] = tagged(root, "button");
  return {context, events, view, root, raw, harness, read};
}

const sample = {
  kind: "chat-history", phase: "listening", chat_session: "first", dropped: 0, read_at: 42,
  rows: [{time_utc: 3, sender: "<b>Hill</b>", text: "<img src=x>", network: "meshcore"}],
  outgoing: [{time_utc: 2, text: "Trail open", network: "meshtastic", state: "heard",
    repeat_status: "heard", repeats: 2, late_repeats: 1, duplicates: 3, elapsed_s: 42}]
};

test("offline harness renders literal text and clears both directions on stop", async () => {
  const {read, root, raw, harness, events, context, view} = panel(sample);
  assert.equal(read.textContent, commands[0].label);
  await read.onclick();
  assert.equal(harness.calls.length, 1);
  assert.equal(tagged(root, "img").length, 0);
  assert.match(root.textContent, /<b>Hill<\/b>/);
  assert.match(root.textContent, /<img src=x>/);
  assert.match(root.textContent, /2 distinct relays.*1 late.*3 duplicates/);
  assert.match(root.textContent, /42 s/);
  assert.match(root.textContent, /Delivery unconfirmed/);
  events.fire("stopRequested");
  assert.doesNotMatch(root.textContent + raw.textContent, /Trail open|Hill/);
  assert.equal(context.document.result, null);
  view.update({...context, connected: false, revision: 2});
  assert.ok(read.disabled);
  assert.match(root.textContent, /Offline/);
  view.unmount();
  assert.equal(root.textContent, "");
});

test("a delayed read cannot repopulate a new document revision", async () => {
  const {read, root, view, context, raw} = panel(sample);
  const pending = read.onclick();
  view.update({...context, revision: 2});
  await pending;
  assert.doesNotMatch(root.textContent + raw.textContent, /Trail open|Hill/);
  assert.equal(read.disabled, false);
});

test("local rejection, uncertainty and ambiguous reports stay distinct", async () => {
  const {root, read} = panel({...sample, outgoing: [
    {state: "failed", detail: "permission", text: "First"},
    {state: "unknown", text: "Second"},
    {state: "sent", repeat_status: "unknown", text: "Third"}
  ]});
  await read.onclick();
  assert.match(root.textContent, /Rejected/);
  assert.match(root.textContent, /Send result unknown/);
  assert.match(root.textContent, /Repeat count unknown/);
  assert.doesNotMatch(root.textContent, /delivered|No repeat|undefined/i);
});
