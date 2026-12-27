"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const audio = require("../../src/ui/web/workspace/kit/notice-audio.js");

function tab({saved = new Map(), blocked = false, session = "login"} = {}) {
  const starts = [], stops = [], timers = new Map();
  const doc = new EventTarget();
  doc.hidden = true;
  const win = doc.defaultView = {
    setTimeout(fn, ms) { assert.equal(ms, 250); timers.set(fn, fn); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
    get sessionStorage() {
      if (!saved) throw Error("no storage");
      return {getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value)};
    },
    AudioContext: class {
      state = blocked ? "suspended" : "running";
      currentTime = 1;
      async close() { this.state = "closed"; }
      async resume() { if (blocked) throw Error("blocked"); this.state = "running"; }
      createGain() { return {gain: {}, connect() { assert.equal(this.gain.value, 0.05); }}; }
      createOscillator() {
        return {frequency: {}, connect() {}, start() { starts.push(this.frequency.value); },
          stop(at) { stops.push(at); }};
      }
    }
  };
  const player = audio.mount(doc, session);
  assert.equal(audio.forDocument(doc), player);
  let state;
  player.subscribe(value => state = value);
  return {player, starts, stops, saved, win, doc,
    state: () => state,
    press() { blocked = false; doc.dispatchEvent(new Event("keydown")); },
    tick() { for (const task of [...timers.keys()]) { timers.delete(task); task(); } },
    read(...value) { player.accept({value, complete: true, temporary: true}, "one"); }};
}

const fault = (id, kind = "storage", age = 0) => ({id, kind, at: Date.now() / 1000 - age, state: "new"});
const storage = fault("disk"), position = fault("gps", "fix_lost");

function choose(tab) {
  tab.read();
  tab.player.set("storage", "low");
  tab.player.set("position", "high");
}

test("one per channel, storage first, even hidden in quiet", () => {
  const t = tab();
  choose(t);
  t.read(position, storage, fault("b", "save_failed"));
  assert.deepEqual(t.starts, [440]);
  t.read(position, storage);
  t.tick();
  assert.deepEqual(t.starts, [440, 880]);
  assert.deepEqual(t.stops, [1.18, 1.18]);
  t.read(position, storage);
  t.tick();
  assert.equal(t.starts.length, 2);
  t.player.accept(null);
  assert.equal(t.stops.length, 4);
  t.read(position, storage);
  assert.equal(t.starts.length, 2);
  t.player.destroy();
});

test("a closed second fault, access loss and destruction cancel delayed sound", () => {
  for (const action of ["closed", "lost", "destroy"]) {
    const t = tab();
    choose(t);
    t.read(storage, position);
    if (action === "closed") t.read(storage, {...position, state: "cleared"});
    if (action === "lost") t.player.accept(null);
    if (action === "destroy") t.player.destroy();
    t.tick();
    assert.deepEqual(t.starts, [440]);
  }
});

test("seen while silent, on reload and across pages", () => {
  const t = tab();
  t.read(storage);
  t.player.set("storage", "high");
  t.read(storage);
  assert.deepEqual(t.starts, []);
  t.player.destroy();
  const next = tab(t);
  next.read(storage);
  assert.deepEqual(next.starts, []);
  next.read({...storage, state: "acknowledged"}, fault("next", "battery_failed"));
  assert.deepEqual(next.starts, [880]);
  next.player.accept({value: [], complete: false}, "one");
  next.read(storage);
  assert.deepEqual(next.starts, [880]);
  next.read();
  next.read(storage);
  assert.deepEqual(next.starts, [880, 880]);
  assert.equal(tab({...t, session: "other"}).player.choices().storage, "silent");
});

test("old, resolved and unrelated notices stay silent", () => {
  const t = tab();
  choose(t);
  t.read(fault("old", "storage", 16), {...position, state: "acknowledged"},
    fault("d", "detection"), fault("s", "battery_saved"));
  t.tick();
  assert.deepEqual(t.starts, []);
  for (const kind of ["save_failed", "start_failed", "evidence_failed", "battery_failed"]) {
    t.read({...fault(kind, kind), dismissed: true});
  }
  assert.deepEqual(t.starts, [440, 440, 440, 440]);
});

test("preview never consumes a fault, settings are checked separately", async () => {
  const t = tab({saved: new Map([["workspace.drive.sounds",
    JSON.stringify({session: "login", storage: "high", position: "invalid"})]])});
  t.read();
  assert.deepEqual(t.player.choices(), {storage: "high", position: "silent"});
  await t.player.preview("position", true);
  assert.match(t.state().message, /Silent selected/);
  await t.player.preview("storage", false);
  assert.deepEqual(t.starts, []);
  await t.player.preview("storage", true);
  t.read(storage);
  assert.deepEqual(t.starts, [880, 880]);
});

test("after a blocked sound the first key releases only future faults", async () => {
  const t = tab({blocked: true, saved: null});
  choose(t);
  t.read(storage);
  await Promise.resolve();
  assert.match(t.state().message, /Sound unavailable/);
  assert.match(t.state().message, /only until the page reloads/);
  t.press();
  await Promise.resolve();
  t.read(storage);
  assert.deepEqual(t.starts, []);
  t.read(fault("fresh"));
  assert.deepEqual(t.starts, [440]);
  t.player.accept(null);
  await t.player.preview("storage", true);
  assert.deepEqual(t.starts, [440]);
});
