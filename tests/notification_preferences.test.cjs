"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {setImmediate: flush} = require("node:timers/promises");
const notices = require("../src/ui/web/workspace/pages/settings/notifications.js");

const {controls} = require("./workspace_controls.cjs");

test("saving placement preserves audio saved after the page loaded", async () => {
  const {root, nodes} = controls();
  const prefs = {enabled: true, tones: true, volume: "medium", placement: "bottom",
    categories: ["one"], sounds: {}, mute: [], recon_display_min: "low", recon_alert_min: "medium"};
  const data = {prefs: {prefs, kinds: [{key: "one", label: "First", default: true}]},
    lists: {watch: [], skip: []}, sounds: {rows: []}, state: {}};
  const save = {id: "notifications.save", menuPath: ["Save"], confirmation: "required", dangerClass: []};
  let posted;
  const view = notices.mount(root, {
    csrf: "test", stopAll() {},
    registry: {commands: [save], reason() {}, resolve({id}) {
      return {...save, handler: id, page: "notifications"};
    }},
    async fetch(url, init) {
      if (init.method === "POST") {
        posted = JSON.parse(init.body);
        return Response.json({ok: true});
      }
      return Response.json(data[url.split("/").pop()]);
    }
  });
  await view.ready;
  Object.assign(prefs, {volume: "low", tones: false, mute: ["one"], sounds: {one: "ping"}});
  nodes.find(n => n["aria-label"] === "Placement").value = "top";
  nodes.find(n => n.dataset.command === save.id).onclick();
  await flush();
  nodes.findLast(n => n.textContent === "Save").onclick();
  await flush();
  assert.deepEqual(posted, {...prefs, placement: "top"});
  view.destroy();
});

const panels = {};
global.WorkspaceRoutes = {
  confirmationSignal: require("../src/ui/web/workspace/kit/routes.js").confirmationSignal,
  registerExtension(page, id, mount) { panels[id] = mount; }
};
require("../src/ui/web/workspace/pages/settings/notifications/parity-alert-audio.js");

test("saving an audio choice keeps the volume just saved on the page", async () => {
  const {root, nodes} = controls();
  const prefs = {stamp: "first", enabled: true, volume: "medium", survey: false,
    categories: [{category: "one", muted: false, choice: "", level: 0}],
    tones: ["ping"], levels: [], clips: [], volumes: {medium: 45, low: 20}};
  let posted;
  panels["parity-alert-audio"](root, {
    registry: {reason() {}},
    async attempt(id, request) {
      if (id === "alertAudio.save") posted = request;
      return {state: "done", result: structuredClone(prefs)};
    }
  });
  const click = id => nodes.find(n => n.dataset.command === "alertAudio." + id).onclick();
  nodes.find(n => n["aria-label"] === "Alert category").value = "one";
  await click("load");
  Object.assign(prefs, {volume: "low", stamp: "second"});
  nodes.find(n => n["aria-label"] === "Alert sound").value = "ping";
  await click("save");
  assert.equal(posted.choice, "ping");
  assert.equal(posted.volume, "low");
  assert.equal(posted.stamp, "second");
});
