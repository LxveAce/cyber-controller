"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createHarness, contrast } = require("./harness.cjs");
const { fixtures } = require("./fixtures.cjs");

test("fixture requests return independent snapshots and record simulated time", async () => {
  const harness = createHarness(fixtures);
  const read = async () => (await harness.fetch("/fixtures/inventory")).json();
  const snapshot = await read();
  assert.equal(snapshot.sections.length, 11);
  snapshot.devices[0].state = "Changed";
  harness.advance(1234);
  assert.equal((await read()).devices[0].state, "Uncertain write");
  const reply = await harness.fetch("/fixtures/stop", { method: "post" });
  assert.deepEqual(await reply.json(), { message: "Simulated stop requested" });
  assert.deepEqual(harness.calls, [
    { key: "GET /fixtures/inventory", at: 0 },
    { key: "GET /fixtures/inventory", at: 1234 },
    { key: "POST /fixtures/stop", at: 1234 },
  ]);
  assert.deepEqual(createHarness(fixtures).calls, []);
});

test("wrong methods, unregistered routes and external addresses cannot fall through", async () => {
  const harness = createHarness(fixtures);
  await assert.rejects(harness.fetch("/fixtures/stop"), /No synthetic response/);
  await assert.rejects(harness.fetch("/missing"), /No synthetic response/);
  for (const path of ["https://example.invalid", "//example.invalid", "/\\host", "file:///test"]) {
    await assert.rejects(harness.fetch(path), /local fixture path/);
  }
  assert.deepEqual(harness.calls, []);
});

test("error replies are fixtures too", async () => {
  const routes = { "GET /state": { status: 503, body: { message: "Unavailable" } } };
  const harness = createHarness({ routes });
  routes["GET /state"].status = 200;
  const reply = await harness.fetch("/state");
  assert.equal(reply.ok, false);
  assert.equal(reply.status, 503);
  assert.deepEqual(await reply.json(), { message: "Unavailable" });
});

test("clock runs due timers in order including cancellation, ties and nested work", () => {
  const clock = createHarness({ start: 10 });
  const events = [];
  const record = name => events.push([name, clock.now()]);
  const cancelled = clock.setTimeout(() => record("cancelled"), 6);
  clock.setTimeout(() => record("first at 15"), 5);
  clock.setTimeout(() => {
    record("first");
    clock.clearTimeout(cancelled);
    clock.setTimeout(() => record("second at 15"), 3);
  }, 2);
  clock.advance(1);
  assert.deepEqual(events, []);
  clock.advance(6);
  assert.deepEqual(events, [["first", 12], ["first at 15", 15], ["second at 15", 15]]);
  assert.equal(clock.now(), 17);
});

test("advancing from a callback never rewinds the clock", () => {
  const clock = createHarness();
  clock.setTimeout(() => clock.advance(10), 1);
  clock.advance(2);
  assert.equal(clock.now(), 11);
});

test("bad delays and unbounded immediate rescheduling cannot hang the driver", () => {
  const clock = createHarness();
  for (const delay of [-1, NaN, Infinity, 0.5]) {
    assert.throws(() => clock.advance(delay), RangeError);
    assert.throws(() => clock.setTimeout(() => {}, delay), RangeError);
  }
  const repeat = () => clock.setTimeout(repeat);
  repeat();
  assert.throws(() => clock.advance(0), /Too many timers/);
});

test("contrast uses linear light and is independent of foreground order", () => {
  const canvas = [16, 21, 27];
  const text = [228, 235, 242];
  assert.equal(contrast(canvas, canvas), 1);
  assert.equal(contrast(text, canvas), contrast(canvas, text));
  assert.ok(contrast(text, canvas) > 15 && contrast(text, canvas) < 16);
  assert.ok(contrast([54, 65, 78], canvas) < 3);
});
