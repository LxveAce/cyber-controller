const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("./reform_views.cjs").scripts().get("palette.js");

function startup(storedView, hash = "", {simple, modal, tabs = {}} = {}) {
  const visits = [];
  const current = hash.startsWith("#subtab-") ? "device" : hash.slice(1) || "device";
  const status = {hidden: true};
  const clicks = [];
  const pages = ["device", "hunt", "map", "settings"].map(view => ({
    dataset: { view },
    hidden: view === "hunt",
    classList: { contains: name => name === "on" && view === current },
  }));
  const storage = new Map();
  if (storedView) storage.set("cc.layout", JSON.stringify({ view: storedView, tabs }));
  const window = {
    addEventListener() {},
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
  };
  let ready;
  const document = {
    getElementById: id => id === "subtab-status" ? status : { hidden: true, addEventListener() {} },
    querySelector: () => modal,
    addEventListener(type, fn) {
      if (type === "DOMContentLoaded") ready = fn;
    },
  };
  class MutationObserver {
    observe(target) { assert.equal(target, modal); }
  }
  vm.runInNewContext(source, { window, document, MutationObserver, location: { hash }, history: {replaceState() {}} });
  function group(view, name, values, parent) {
    const bar = {
      dataset: {tabs: name},
      closest: selector => selector === ".view" ? {dataset: {view}} : parent && {dataset: {sub: parent}},
    };
    const buttons = values.map((sub, i) => ({
      id: "subtab-" + name + "-" + sub, dataset: {sub}, textContent: sub === "rules" ? "Rules" : sub,
      classList: {contains: key => key === "on" && i === 0},
      click: () => clicks.push(name + "-" + sub),
    }));
    window.CCPalette.addTabs(bar, buttons, button => !simple || button.dataset.sub !== "rules");
  }
  group("device", "device", ["fw", "dash"]);
  group("device", "xcomm", ["pool", "rules"], "dash");
  group("map", "map", ["layers", "offline"]);
  window.CCPalette.mountWorkspace(pages, {}, page => {
    visits.push(page.dataset.view);
    window.CCPalette.selectView(page.dataset.view);
  }, () => {});
  ready();
  const saved = JSON.parse(storage.get("cc.layout"));
  if (hash.startsWith("#subtab-")) return {visits, clicks, status, ...saved};
  return { visits, view: saved.view };
}

test("an explicit tab wins over a saved view and tab", () => {
  const result = startup("settings", "#subtab-map-offline", {tabs: {map: "layers"}});
  assert.deepEqual(result.visits, ["map"]);
  assert.deepEqual(result.clicks, ["map-offline"]);
});

test("a nested tab opens its parent first", () => {
  const result = startup("map", "#subtab-xcomm-rules");
  assert.deepEqual(result.visits, ["device"]);
  assert.deepEqual(result.clicks, ["device-dash", "xcomm-rules"]);
});

test("a hidden tab opens its parent and explains how to open it", () => {
  const result = startup("map", "#subtab-xcomm-rules", {simple: true});
  assert.deepEqual(result.visits, ["device"]);
  assert.deepEqual(result.clicks, ["device-dash"]);
  assert.equal(result.tabs.device, "dash");
  assert.equal(result.tabs.xcomm, "pool");
  assert.equal(result.status.hidden, false);
  assert.equal(result.status.textContent, "Rules is a Pro tab. Switch to Pro to open it.");
});

test("an unknown tab or an open dialog leaves the current view alone", () => {
  for (const result of [startup("map", "#subtab-unknown"), startup("map", "#subtab-map-offline", {modal: true})]) {
    assert.deepEqual(result.visits, []);
    assert.equal(result.view, "device");
    assert.equal(result.status.hidden, true);
  }
});

test("a hidden saved tool never opens, even briefly", () => {
  assert.deepEqual(startup("hunt"), { visits: [], view: "device" });
});

test("a visible saved tool opens once", () => {
  assert.deepEqual(startup("map"), { visits: ["map"], view: "map" });
});

test("a deep link takes precedence over both hidden and visible saved tools", () => {
  for (const saved of ["hunt", "map"]) {
    assert.deepEqual(startup(saved, "#settings"), { visits: [], view: "settings" });
  }
});

test("without a saved selection the workspace opens on Device", () => {
  assert.deepEqual(startup(), { visits: [], view: "device" });
});
