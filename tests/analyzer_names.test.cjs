"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {controls} = require("./workspace_controls.cjs");

const offline = global.CCOffline = require("../src/ui/web/workspace/pages/analyze/offline.js");
const recovery = require("../src/ui/web/workspace/pages/analyze/recovery.js");
const panels = {};
global.WorkspaceRoutes = {registerExtension(page, id, mount) { panels[id] = mount; }};
require("../src/ui/web/workspace/pages/analyze/offline/inspect.js");
require("../src/ui/web/workspace/pages/analyze/offline/remote-id.js");

for (const stem of ["CONIN$", "conout$"]) {
  test(stem + " is rejected by offline preview", async () => {
    const file = {name: stem + ".pcap", size: 1};
    assert.equal((await offline.analyze("pcap", "", [file])).status, "unsupported");
  });
  test(stem + " is rejected by the recovery picker", () => {
    assert.ok(recovery.preview({name: stem + ".cap", size: 1}, "capture").error);
  });
  for (const id of ["inspect", "remote-id"]) {
    test(id + " refuses " + stem + " before reading any bytes", async () => {
      const {root, nodes} = controls();
      panels[id](root, {requests: {}, registry: {reason() {}}});
      const input = nodes.find(n => n.type === "file");
      let reads = 0;
      const sample = {size: 1, async arrayBuffer() { reads++; return new ArrayBuffer(1); }};
      for (const name of [stem + ".json", "valid.json"]) {
        input.files = [{name, ...sample}];
        await input.onchange();
        assert.equal(reads, Number(name === "valid.json"));
      }
    });
  }
}
