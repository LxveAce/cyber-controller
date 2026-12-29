"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const {FakeNode, all, button} = require("../fake_dom.cjs");

const script = require.resolve("../../src/ui/web/workspace/pages/devices/firmware-jobs/wire-run.js");
let mount;
vm.runInNewContext(fs.readFileSync(script, "utf8"), {
  AbortController, queueMicrotask,
  WorkspaceRoutes: {registerExtension(page, name, run) { mount = run; }}
}, {filename: script});

class Element extends FakeNode {
  dataset = {};
  get options() { return this.children; }
  get selectedOptions() { return this.options.filter(option => option.value === this.value); }
  append(...items) { super.append(...items.filter(item => typeof item !== "string")); }
  closest(selector) {
    for (let node = this; node; node = node.parentNode) {
      if (selector === "#document" && node.id === "document") return node;
      if (selector === "[hidden]" && node.hidden) return node;
    }
    return null;
  }
}

function jobs(overrides = {}) {
  const doc = {createElement: tag => new Element(doc, tag)};
  const host = doc.createElement("main");
  host.id = "document";
  const root = host.appendChild(doc.createElement("div"));
  const requests = {};
  const context = {documentId: "devices", revision: 1, connected: true, requests,
    registry: {reason: () => ""}, live: {connected: () => true, watch: () => () => {}}, ...overrides};
  const panel = mount(root, context);
  const result = detail => host.fire("result", {detail});
  const field = label => all(root, node => node.getAttribute("aria-label") === label)[0];
  function choose(label, value) {
    const select = field(label);
    assert.ok(select.options.some(option => option.value === value), label);
    select.value = value;
    select.fire("change");
  }
  result({kind: "firmware-look", boards: [{port: "USB-A", id: "a", firmware: "marauder"}],
    firmware: [{name: "Marauder"}], update: "Marauder", notes: {modes: {}},
    files: [{name: "kept.bin"}], backups: [{name: "saved.bin"}]});
  choose("Write", "build");
  choose("Firmware", "Marauder");
  result({kind: "firmware-builds", profile: "Marauder", release: "v2.0.0",
    variants: [{name: "panel.bin"}]});
  choose("Build", "panel.bin");
  const click = name => button(root, name).listeners.click[0]();
  let revision = context.revision;
  const refresh = (documentId = context.documentId) => panel.update({...context, documentId, revision: ++revision});
  return {choose, requests, result, click, field, refresh, panel};
}

test("menus get only the selected write source and keep the other choices for later", () => {
  const {choose, requests} = jobs();
  const published = () => ["builds", "flashBuild", "flashFile", "restore", "backup", "erase"]
    .filter(name => requests["firmware-jobs." + name]);
  assert.deepEqual(published(), ["builds", "flashBuild", "backup", "erase"]);
  choose("Write", "file");
  choose("Kept file", "kept.bin");
  assert.deepEqual(published(), ["flashFile", "backup", "erase"]);
  choose("Write", "backup");
  choose("Backup", "saved.bin");
  assert.deepEqual(published(), ["restore", "backup", "erase"]);
  choose("Write", "build");
  assert.deepEqual(published(), ["builds", "flashBuild", "backup", "erase"]);
  assert.equal(requests["firmware-jobs.flashBuild"].variant, "panel.bin");
});

test("an update uses the selected build only while the build choice is visible", () => {
  const {choose, requests, result} = jobs();
  result({kind: "firmware-version", board: "a", running: "v1.0.0", reading: "current"});
  const update = () => requests["firmware-jobs.update"];
  assert.equal(update().variant, "panel.bin");
  choose("Write", "file");
  assert.equal(update().variant, "");
  assert.equal(update().reading, "current");
  choose("Write", "build");
  assert.equal(update().variant, "panel.bin");
});

const started = {state: "done", result: {kind: "firmware-start", job: "backup",
  port: "USB-A", work: "deadbeef"}};

for (const [reply, notice] of [
  [started, /Started backup on USB-A · job deadbeef/],
  [{state: "unknown"}, /The job may have started/],
  [{state: "refused"}, /Not started/]
]) {
  test("a refresh during review keeps the start reply when " + reply.state, async () => {
    const answer = Promise.withResolvers();
    const page = jobs({attempt: () => answer.promise});
    const label = page.field("Backup label (optional)");
    label.value = "Before update";
    label.fire("input");
    const review = page.click("Backup · WRITES");
    page.refresh();
    const duringReview = page.requests["firmware-jobs.backup"];
    answer.resolve(reply);
    await review;
    assert.match(page.field("Firmware work").textContent, notice);
    assert.equal(duringReview, undefined);
    assert.equal(page.requests["firmware-jobs.backup"].label, reply === started ? "" : "Before update");
  });
}

for (const when of ["before", "during"]) {
  test("a refresh " + when + " review reloads boards without hiding the start receipt", async () => {
    const answer = Promise.withResolvers();
    const reads = [];
    const page = jobs({attempt: () => answer.promise, invoke(id) { reads.push(id); return null; }});
    if (when === "before") page.refresh();
    const review = page.click("Backup · WRITES");
    if (when === "during") page.refresh();
    page.result({ports: [], observed_at: 1});
    await Promise.resolve();
    assert.deepEqual(reads, []);
    answer.resolve(started);
    await review;
    assert.deepEqual(reads, ["firmware-jobs.look"]);
    assert.match(page.field("Firmware work").textContent, /Started backup/);
    assert.match(page.field("Boards and firmware").textContent, /could not be read/);
  });
}

test("a deferred board reload waits for the newest job list when the page refreshes twice", async () => {
  const answer = Promise.withResolvers();
  const reads = [];
  const page = jobs({attempt: () => answer.promise, invoke(id) { reads.push(id); return {}; }});
  const review = page.click("Backup · WRITES");
  page.refresh();
  page.result({ports: [], observed_at: 1});
  await Promise.resolve();
  page.refresh();
  answer.resolve(started);
  await review;
  assert.deepEqual(reads, []);
  page.result({ports: [], observed_at: 2});
  await Promise.resolve();
  assert.deepEqual(reads, ["firmware-jobs.look"]);
});

test("a superseded read cannot unlock a newer review", async () => {
  const read = Promise.withResolvers();
  const answer = Promise.withResolvers();
  const page = jobs({invoke: () => read.promise, attempt: () => answer.promise});
  const old = page.click("Detect chip");
  page.refresh();
  const review = page.click("Backup · WRITES");
  read.resolve(null);
  await old;
  assert.equal(page.requests["firmware-jobs.backup"], undefined);
  assert.match(page.field("Firmware work").textContent, /Waiting for the review/);
  answer.resolve(started);
  await review;
  assert.match(page.field("Firmware work").textContent, /Started backup/);
});

test("a start reply cannot change a replacement document or an unmounted panel", async () => {
  for (const leave of [page => page.refresh("other"), page => page.panel.unmount()]) {
    const answer = Promise.withResolvers();
    const page = jobs({attempt: () => answer.promise});
    const notice = page.field("Firmware work");
    const review = page.click("Backup · WRITES");
    leave(page);
    const before = notice.textContent;
    answer.resolve(started);
    await review;
    assert.equal(notice.textContent, before);
  }
});

test("only a full write of separate files needs the board to report its flash size", () => {
  const {field, result} = jobs();
  const facts = field("On the board");
  const board = {kind: "firmware-board", board: "a", chip: "esp32"};
  result({...board, flashMb: null});
  assert.match(facts.textContent, /Flash size not reported.*full write of separate files/i);
  result({...board, flashMb: 4});
  assert.match(facts.textContent, /Chip esp32 · 4 MB flash/);
  assert.doesNotMatch(facts.textContent, /not reported/);
});
