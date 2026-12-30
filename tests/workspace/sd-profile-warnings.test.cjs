"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const {fakeDocument, tagged} = require("../fake_dom.cjs");

test("the SD list shows each profile's own warning beside its name", () => {
  const script = require.resolve("../../src/ui/web/workspace/pages/devices/os-images/wire-disks.js");
  let mount;
  vm.runInNewContext(fs.readFileSync(script, "utf8"), {
    AbortController, CCFirmwareDisplay: {display() {}},
    WorkspaceRoutes: {registerExtension(page, name, run) { mount = run; }}
  }, {filename: script});
  const doc = fakeDocument();
  const host = doc.createElement("main");
  const raw = host.appendChild(doc.createElement("pre"));
  raw.before = node => host.append(node);
  host.querySelector = () => raw;
  const root = host.appendChild(doc.createElement("div"));
  root.closest = () => host;
  root.parentElement = host;
  const requests = {};
  mount(root, {registry: {commands: [], reason: () => ""}, requests, document: {}});
  host.fire("result", {detail: {
    generation: requests["os-images.choices"].generation, images: [], targets: [], catalog: [],
    profiles: [{name: "First", danger: "test warning"}, {name: "Second", danger: ""}]
  }});
  assert.equal(tagged(root, "details")[0].children.at(-1).textContent,
    "SD profiles · First · test warning, Second");
});
