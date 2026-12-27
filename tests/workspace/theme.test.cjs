"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {create} = require("../../src/ui/web/workspace/kit/theme.js");

test("a preview follows the latest profile or browser without writing either", () => {
  const win = new EventTarget();
  const doc = {body: {dataset: {}}, defaultView: win};
  const life = new AbortController();
  let stored = "invalid";
  let denied = false;
  const storage = {
    getItem() { return stored; },
    setItem(key, value) {
      assert.equal(key, "cc.appearance.theme");
      if (denied) throw Error("denied");
      stored = value;
    }
  };
  const theme = create(doc, null, {storage, signal: life.signal});
  const surface = doc.body.dataset;
  assert.deepEqual(surface, {theme: "dark", density: "default"});
  const seen = [];
  const off = theme.subscribe(state => seen.push(state.theme));
  assert.deepEqual(seen, ["dark"]);
  assert.equal(theme.save("light"), true);
  theme.profile({theme: "dark", density: "compact"}, 5);
  assert.deepEqual(surface, {theme: "light", density: "compact"});
  theme.preview("workspace");
  assert.equal(surface.theme, "dark");
  theme.profile({theme: "light", density: "touch"}, 6);
  theme.profile({theme: "dark", density: "default"}, 5);
  assert.deepEqual(surface, {theme: "light", density: "touch"});
  const sync = key => win.dispatchEvent(Object.assign(new Event("storage"), {key}));
  stored = "dark";
  sync("cc.appearance.theme");
  assert.equal(surface.theme, "light");
  theme.preview(null);
  assert.equal(surface.theme, "dark");
  off();
  const count = seen.length;
  denied = true;
  theme.preview("light");
  assert.equal(theme.save("light"), false);
  assert.equal(surface.theme, "dark");
  stored = null;
  sync(null);
  assert.equal(surface.theme, "light");
  assert.equal(seen.length, count);
  life.abort();
  stored = "dark";
  sync("cc.appearance.theme");
  assert.equal(surface.theme, "light");
  Object.defineProperty(win, "localStorage", {get() { throw Error("unavailable"); }});
  const blocked = create(doc, {theme: "light", density: "touch"});
  assert.equal(blocked.read().saved, null);
  assert.equal(blocked.save("dark"), false);
  assert.equal(surface.theme, "light");
});
