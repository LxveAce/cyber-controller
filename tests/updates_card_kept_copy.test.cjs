"use strict";

/* The Updates card offers one way back to the kept copy. */
const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");

const source = readFileSync(require.resolve("../src/ui/web/static/updates_card.js"), "utf8");
const card = require("../src/ui/web/static/updates_card.js");

const KEEPS = "Installing an update replaces the program on this computer. The program it replaces is kept " +
  "beside the new one as CyberController.previous.exe, in the place of the copy kept by the update before.";
const KEPT = "Version 2.0.1 of the program is kept beside it as CyberController.previous.exe.";
const UNNAMED = "A copy of the program is kept beside it as CyberController.previous.exe: the copy kept from " +
  "before the last update. The app has no record of which version it is, so it does not put it back itself.";
const QUESTION = "Go back to version 2.0.1? It takes the place of version 2.1.0-beta.1, the one running now, " +
  "and version 2.1.0-beta.1 is kept beside it in its turn. Settings stay as they are. The app closes when no " +
  "work would be cut, and starts again.";
const OFFER = { from: "2.1.0-beta.1", to: "2.0.1" };
const WINDOWS = { build: "onefile", in_place: true, not_in_place: null, replaces: KEEPS, phase: "idle", said: null,
  last_update_not_applied: null, not_applied: null, kept: null, go_back: null };
const WITH_A_COPY = { ...WINDOWS, kept: { name: "CyberController.previous.exe", version: "2.0.1", said: KEPT },
  go_back: OFFER };

/* Kept copy messages */

test("a copy that installs updates is told what an update keeps", () => {
  assert.equal(card.review(WINDOWS), KEEPS);
});

for (const [kind, why, copy] of [
  ["a copy run from source", "This copy runs from source. Update it from its source, or download a build from the release page.",
    "This copy runs from source. The app replaces no program here, and keeps no copy of one."],
  ["a copy the installer put in a folder", "This copy was installed by the installer. Download the new installer from the release page.",
    "The app keeps no copy of the program a new installer replaces."],
  ["another system", "On this system the app does not replace itself yet. Download the new build from the release page.",
    "On this system the app keeps no copy of a program an update replaces."],
]) {
  test(kind + " is told why it installs nothing, and that no copy is kept", () => {
    const value = { ...WINDOWS, in_place: false, not_in_place: why, replaces: copy };
    assert.equal(card.review(value), why + " " + copy);
    assert.equal(card.keptNotice(value), "");
    assert.equal(card.goBack(value), null);
  });
}

test("a read that says nothing readable says the status is unavailable", () => {
  for (const value of [null, undefined, 7, "text", [], {}, { not_in_place: 7, replaces: {} }, { replaces: "  " }]) {
    assert.equal(card.review(value), "Update installation status unavailable.");
  }
});

test("a kept copy is named with its version, or as the copy from before the last update", () => {
  assert.equal(card.keptNotice(WITH_A_COPY), KEPT);
  const unnamed = { ...WINDOWS, kept: { name: "CyberController.previous.exe", version: null, said: UNNAMED } };
  assert.equal(card.keptNotice(unnamed), UNNAMED);
  assert.doesNotMatch(card.keptNotice(unnamed), /\d/);
  for (const kept of [null, undefined, "text", 7, [], {}, { said: 7 }, { said: "" }]) {
    assert.equal(card.keptNotice({ ...WINDOWS, kept }), "");
  }
});

test("the question names the version to go back to and the one running", () => {
  assert.deepEqual(card.goBack(WITH_A_COPY), { ...OFFER, question: QUESTION });
});

test("going back is not offered unless the app offers it with two versions that can be shown", () => {
  for (const go_back of [null, undefined, true, "2.0.1", [], {}, { from: "2.1.0" }, { to: "2.0.1" },
    { from: "2.1.0", to: "" }, { from: "", to: "2.0.1" }, { from: 2, to: 1 }, { from: "2.1.0", to: "<b>2.0.1</b>" },
    { from: "2.1.0", to: "2.0.1 " }, { from: "2.1.0", to: "the copy kept from before the last update" },
    { from: "2.1.0", to: "2".repeat(121) }]) {
    assert.equal(card.goBack({ ...WITH_A_COPY, go_back }), null, JSON.stringify(go_back));
  }
  assert.equal(card.goBack(null), null);
});

const NOT_PUT = "The last update was not put in place: the program could not be replaced. The program in place is " +
  "the one from before the update.";

test("an update that did not apply is said in the app's words, alone and beside a later step", () => {
  const left = { ...WINDOWS, last_update_not_applied: "update did not apply - a stand-in", not_applied: NOT_PUT };
  assert.equal(card.outcome(left), NOT_PUT);
  assert.equal(card.updateNotice(left), NOT_PUT);
  assert.equal(card.outcome({ ...left, phase: "staged", said: "v9.9.9 is downloaded and checked. It is not installed yet." }),
    NOT_PUT + " v9.9.9 is downloaded and checked. It is not installed yet.");
  assert.equal(card.outcome({ ...left, not_applied: null }), "The previous update failed to apply.");
  assert.equal(card.outcome(WINDOWS), "");
  assert.equal(card.outcome({ ...WINDOWS, phase: "going_back" }),
    "Check the running version after restart to confirm the change.");
  assert.equal(card.outcome(null), "Update installation status unavailable.");
});

/* Restore controls */

class Element {
  hidden = false;
  disabled = false;
  text = "";
  events = {};
  link = null;
  addEventListener(name, fn) { this.events[name] = fn; }
  querySelector() { return this.link; }
  set textContent(value) { this.text = String(value); }
  get textContent() { return this.text; }
  set innerHTML(value) { throw new Error("Expected plain text"); }
  press() { assert.equal(this.hidden || this.disabled, false, "a control that is not shown was pressed"); return this.events.click(); }
}

const IDS = ["set-update-install-review", "set-update-install-result", "set-update-install", "set-update-restart",
  "set-update-status", "set-update-kept", "set-update-go-back", "set-update-go-back-ask",
  "set-update-go-back-question", "set-update-go-back-yes", "set-update-go-back-no"];

/* The fake page takes read replies from held.read and POST replies from held.post. */
async function page(read, { without = [] } = {}) {
  const nodes = new Map(IDS.filter(id => !without.includes(id)).map(id => [id, new Element()]));
  nodes.get("set-update-install").hidden = nodes.get("set-update-restart").hidden = true;
  if (nodes.has("set-update-go-back")) nodes.get("set-update-go-back").hidden = true;
  if (nodes.has("set-update-go-back-ask")) nodes.get("set-update-go-back-ask").hidden = true;
  const sent = [], held = { read, status: 200, post: null, changed: null };
  const settle = async () => { for (let turn = 0; turn < 20; turn++) await new Promise(resolve => setImmediate(resolve)); };
  runInNewContext(source, {
    document: { getElementById: id => nodes.get(id) || null },
    window: { CSRF_TOKEN: "a-token", addEventListener() {} },
    setTimeout: () => 0, clearTimeout() {},
    MutationObserver: class { constructor(fn) { held.changed = fn; } observe() {} },
    async fetch(path, options) {
      sent.push({ path, method: options.method || "GET", headers: { ...options.headers },
        body: options.body === undefined ? undefined : JSON.parse(options.body) });
      const answer = options.method === "POST" ? held.post : { status: held.status, body: held.read };
      return { ok: answer.status === 200, json: async () => answer.body };
    },
  });
  await settle();
  const at = name => nodes.get("set-update-" + name);
  return { at, sent, held, settle, posts: () => sent.filter(request => request.method === "POST"),
    shown: () => ({ back: !at("go-back").hidden, ask: !at("go-back-ask").hidden, question: at("go-back-question").text }) };
}

test("a kept copy is shown with its version and one control to go back to it", async () => {
  const p = await page(WITH_A_COPY);
  assert.equal(p.at("kept").text, KEPT);
  assert.equal(p.at("install-review").text, KEEPS);
  assert.deepEqual(p.shown(), { back: true, ask: false, question: "" });
  assert.deepEqual(p.sent.map(request => [request.method, request.path]), [["GET", "/api/updates/install"]]);
});

test("the control asks first, with both versions, and sends nothing until the answer is yes", async () => {
  const p = await page(WITH_A_COPY);
  p.at("go-back").press();
  assert.deepEqual(p.shown(), { back: false, ask: true, question: QUESTION });
  p.at("go-back-no").press();
  assert.deepEqual(p.shown(), { back: true, ask: false, question: "" });
  assert.deepEqual(p.posts(), []);
});

test("a yes sends the two versions that were confirmed, once, and shows what the app then says", async () => {
  const p = await page(WITH_A_COPY);
  const going = { ...WITH_A_COPY, go_back: null, phase: "going_back",
    said: "Version 2.0.1, the kept copy, is put in place when Cyber Controller closes, and the app starts again." };
  p.held.post = { status: 200, body: going };
  p.held.read = going;
  p.at("go-back").press();
  p.at("go-back-yes").press();
  await p.settle();
  assert.deepEqual(p.posts(), [{ path: "/api/updates/install/go-back", method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": "a-token" },
    body: { confirm: "go-back", from: "2.1.0-beta.1", to: "2.0.1" } }]);
  assert.deepEqual(p.shown(), { back: false, ask: false, question: "" });
  assert.equal(p.at("install-result").text, going.said);
  assert.equal(p.at("install").hidden, true);
  assert.equal(p.at("kept").text, KEPT);
});

test("a going back the app refuses says why, and the control is offered again", async () => {
  const p = await page(WITH_A_COPY);
  const why = "The kept version could not be handed over: a stand-in. The program you are running was not changed. You can try again.";
  p.held.post = { status: 409, body: { error: "not_handed_over", message: why } };
  p.at("go-back").press();
  p.at("go-back-yes").press();
  await p.settle();
  assert.equal(p.at("install-result").text, why);
  assert.deepEqual(p.shown(), { back: true, ask: false, question: "" });
  assert.equal(p.posts().length, 1);
});

for (const [name, value] of [
  ["no copy kept yet", WINDOWS],
  ["a copy with no recorded version", { ...WINDOWS, kept: { name: "CyberController.previous.exe", version: null, said: UNNAMED } }],
  ["a copy run from source", { ...WINDOWS, build: "source", in_place: false, not_in_place: "This copy runs from source.",
    replaces: "This copy runs from source. The app replaces no program here, and keeps no copy of one." }],
  ["a browser, where the app does not offer it", { ...WITH_A_COPY, in_place: false, go_back: null,
    not_in_place: "An update is installed from the app's own window." }],
  ["a going back already handed over", { ...WITH_A_COPY, go_back: null, phase: "going_back" }],
  ["a version that cannot be shown", { ...WITH_A_COPY, go_back: { from: "2.1.0", to: "<img src=x>" } }],
]) {
  test("going back is not offered with " + name, async () => {
    const p = await page(value);
    assert.deepEqual(p.shown(), { back: false, ask: false, question: "" });
    p.at("go-back").events.click();
    p.at("go-back-yes").events.click();
    await p.settle();
    assert.deepEqual(p.shown(), { back: false, ask: false, question: "" });
    assert.deepEqual(p.posts(), []);
  });
}

test("a question is withdrawn when the app no longer offers what it named", async () => {
  const p = await page(WITH_A_COPY);
  p.at("go-back").press();
  p.held.read = { ...WITH_A_COPY, kept: { ...WITH_A_COPY.kept, version: "2.0.0" }, go_back: { ...OFFER, to: "2.0.0" } };
  p.held.changed();
  await p.settle();
  assert.deepEqual(p.shown(), { back: true, ask: false, question: "" });
  p.at("go-back-yes").events.click();
  await p.settle();
  assert.deepEqual(p.posts(), []);
});

test("a read that fails withdraws the question, offers nothing and names no kept copy", async () => {
  const p = await page(WITH_A_COPY);
  p.at("go-back").press();
  p.held.status = 401;
  p.held.read = { message: "Sign in again." };
  p.held.changed();
  await p.settle();
  assert.equal(p.at("install-review").text, "Sign in again.");
  assert.equal(p.at("kept").text, "");
  assert.deepEqual(p.shown(), { back: false, ask: false, question: "" });
  p.at("go-back-yes").events.click();
  await p.settle();
  assert.deepEqual(p.posts(), []);
});

test("the card's template holds each place once, with the control and its question hidden until offered", () => {
  const template = readFileSync(require.resolve("../src/ui/web/templates/views/settings-updates.html"), "utf8");
  for (const id of IDS) assert.equal(template.split('id="' + id + '"').length, 2, id);
  assert.match(template, /<button class="btn sm" id="set-update-go-back" hidden>Go back to the kept version<\/button>/);
  assert.match(template, /<div id="set-update-go-back-ask" hidden>/);
  assert.equal(template.split("<button").length - 1, 6);
});

test("without the kept copy's places on the page the card does nothing", async () => {
  const p = await page(WITH_A_COPY, { without: ["set-update-kept"] });
  assert.deepEqual(p.sent, []);
});
