"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const {FakeNode, all} = require("../fake_dom.cjs");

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

function jobs() {
  const doc = {createElement: tag => new Element(doc, tag)};
  const host = doc.createElement("main");
  host.id = "document";
  const root = host.appendChild(doc.createElement("div"));
  const requests = {};
  const context = {documentId: "devices", revision: 1, connected: true, requests,
    registry: {reason: () => ""}, live: {connected: () => true, watch: () => () => {}}};
  mount(root, context);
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
  return {choose, requests, result};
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
