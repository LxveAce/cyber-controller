"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {webcrypto} = require("node:crypto");
const {fakeDocument, button, tagged} = require("./fake_dom.cjs");
const {createHarness} = require("./workspace/harness.cjs");
const {mount} = require("../src/ui/web/workspace/pages/analyze/trails/compass.js");

const review = "trails.reviewBeacon";
const reset = "trails.resetBeacon";
const recording = "0,-44,0,0,0\n8,-65,0.0001,0,8";
const track = {segments: [[[0, 0], [0, .0001]]], count: 2, walked_m: 11.12,
  unplaced: 0, stale: 0, gaps: 0, peak: {lat: 0, lon: 0, rssi: -44, support: 1,
    radius_m: 0, range_m: 11.12, bearing_deg: 180, confidence: "Low"}};

function setup() {
  const harness = createHarness({routes: {
    "POST /review": {body: track}, "POST /reset": {body: {count: 2, duration_s: 8}}
  }});
  const doc = fakeDocument();
  doc.createElementNS = (_, name) => doc.createElement(name);
  const started = Promise.withResolvers();
  const returned = Promise.withResolvers();
  doc.defaultView = {crypto: webcrypto, navigator: {locks: {
    async request(key, options, callback) {
      started.resolve({key, options});
      try {
        await callback({name: key});
      } finally {
        setImmediate(returned.resolve);
      }
    }
  }}};
  const root = doc.createElement("div");
  const context = {requests: {}, registry: {reason: () => null}, revision: 1,
    async invoke(id, data) {
      assert.deepEqual(data, {recording});
      const path = id === review ? "/review" : "/reset";
      return (await harness.fetch(path, {method: "POST"})).json();
    }};
  const view = mount(root, context);
  const input = tagged(root, "textarea")[0];
  input.value = recording;
  input.fire("input");
  return {root, input, view, context, harness, started, returned};
}

test("review owns the recording until reset and restores input and focus", async () => {
  const {root, input, context, harness, returned, started} = setup();
  const ready = Promise.withResolvers();
  const invoke = context.invoke;
  context.invoke = async (...args) => {
    const result = await invoke(...args);
    ready.resolve();
    return result;
  };
  button(root, "Review trail").click();
  const {key, options} = await started.promise;
  assert.ok(!key.includes(recording) && options.ifAvailable);
  await ready.promise;
  await new Promise(resolve => setImmediate(resolve));
  assert.match(root.textContent, /180°/);
  assert.match(root.textContent, /Low/);
  assert.equal(tagged(root, "svg").length, 1);
  assert.deepEqual(context.requests[reset], {recording});
  button(root, "Reset trail").click();
  await returned.promise;
  assert.equal(input.ownerDocument.activeElement, input);
  assert.equal(input.value, recording);
  assert.equal(tagged(root, "svg").length, 0);
  assert.deepEqual(harness.calls.map(c => c.key), ["POST /review", "POST /reset"]);
});

test("a newer document revision releases the old review and ignores late results", async () => {
  const {root, view, context, returned} = setup();
  const pending = Promise.withResolvers();
  const requested = Promise.withResolvers();
  context.invoke = () => { requested.resolve(); return pending.promise; };
  button(root, "Review trail").click();
  await requested.promise;
  view.update({...context, revision: 2, registry: {reason: () => "Access changed."}});
  pending.resolve(track);
  await returned.promise;
  assert.match(root.textContent, /Access changed/);
  assert.equal(tagged(root, "svg").length, 0);
  assert.equal(context.requests[review], undefined);
  view.unmount();
  assert.equal(root.textContent, "");
});

test("failed review returns to the same edit and can be retried", async () => {
  const {root, context, input, returned} = setup();
  context.invoke = async () => { throw Error("offline"); };
  button(root, "Review trail").click();
  await returned.promise;
  assert.match(root.textContent, /Review unavailable/);
  assert.equal(input.value, recording);
  assert.equal(button(root, "Review trail").disabled, false);
});
