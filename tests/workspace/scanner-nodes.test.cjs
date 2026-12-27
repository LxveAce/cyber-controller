"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const vm = require("node:vm");
const fs = require("node:fs");
const folder = "../../src/ui/web/workspace/pages/devices/scanner-nodes";

test("the component leaves all controls to the panels", () => {
  const source = fs.readFileSync(require.resolve(folder + ".js"), "utf8");
  const shell = {};
  vm.runInNewContext(source, shell);
  assert.equal(shell.CCScannerNodes.version, 1);
  const page = shell.CCScannerNodes.mount();
  page.update();
  page.destroy();
  assert.doesNotMatch(source, /scanners\./);
});

test("the remaining menu items need no fixture and the folder stays local", () => {
  const items = require(folder + ".json").commands;
  for (const item of items) {
    assert.deepEqual(item.prerequisites.map(p => p.capability),
      item.id === "scanners.folder" ? ["local"] : []);
  }
});
