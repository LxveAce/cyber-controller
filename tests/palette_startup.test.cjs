const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("./reform_views.cjs").scripts().get("palette.js");

function startup(storedView, hash = "") {
  const visits = [];
  const current = hash.slice(1) || "device";
  const pages = ["device", "hunt", "map", "settings"].map(view => ({
    dataset: { view },
    hidden: view === "hunt",
    classList: { contains: name => name === "on" && view === current },
  }));
  const storage = new Map();
  if (storedView) storage.set("cc.layout", JSON.stringify({ view: storedView, tabs: {} }));
  const window = {
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
  };
  let ready;
  const document = {
    getElementById: () => ({ addEventListener() {} }),
    querySelector: () => null,
    addEventListener(type, fn) {
      if (type === "DOMContentLoaded") ready = fn;
    },
  };
  vm.runInNewContext(source, { window, document, location: { hash } });
  window.CCPalette.mountWorkspace(pages, {}, page => {
    visits.push(page.dataset.view);
    window.CCPalette.selectView(page.dataset.view);
  }, () => {});
  ready();
  return { visits, view: JSON.parse(storage.get("cc.layout")).view };
}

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
