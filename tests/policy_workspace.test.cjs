"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const manifest = require("../src/ui/web/workspace/pages/settings/notifications/policy.json");
const script = fs.readFileSync(require.resolve("../src/ui/web/workspace/pages/settings/notifications/policy.js"), "utf8");

test("Notifications discovers a policy extension with classified commands", () => {
  assert.equal(manifest.extends, "notifications");
  assert.equal(manifest.name, "policy");
  assert.deepEqual(manifest.commands.map(command => command.dangerClass),
    [["READ"], ["READ"], ["WRITES"]]);
  const registrations = [];
  vm.runInNewContext(script, {
    WorkspaceRoutes: { registerExtension: (...args) => registrations.push(args) },
    AbortController,
  });
  assert.equal(registrations.length, 1);
  assert.equal(registrations[0][0], "notifications");
  assert.equal(registrations[0][1], "policy");
  assert.equal(typeof registrations[0][2], "function");
});
