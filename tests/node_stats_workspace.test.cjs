"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const vm = require("node:vm");
const fs = require("node:fs");

test("the scanner count guide distinguishes an absent report from a measurement", () => {
  const path = "../src/ui/web/workspace/pages/devices/scanner-nodes/node-stats";
  const panel = require(path + ".json");
  let mount;
  vm.runInNewContext(fs.readFileSync(require.resolve(path + ".js"), "utf8"), {
    WorkspaceRoutes: {registerExtension(page, name, draw) {
      assert.equal(page, panel.extends);
      assert.equal(name, panel.name);
      mount = draw;
    }}
  });
  const host = {};
  const view = mount(host);
  view.update();
  assert.match(host.textContent, /Not reported/);
  assert.match(host.textContent, /damaged, unusable and unknown/);
  view.unmount();
  assert.equal(host.textContent, "");
});
