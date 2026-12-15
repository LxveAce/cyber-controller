const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");
const { fakeDocument } = require("./fake_dom.cjs");

const script = readFileSync(require.resolve("../src/ui/web/static/views/map-flock.js"), "utf8");
const fix = { has_fix: true, lat: 10, lon: 20 };

function mount() {
  const document = fakeDocument(), window = {}, nodes = {}, requests = [];
  document.getElementById = id => nodes[id] ||= document.createElement("div");
  document.createElementNS = (_, tag) => document.createElement(tag);
  let tick;
  vm.runInNewContext(script, {
    window, document,
    setInterval(fn) { tick = fn; return 1; },
    clearInterval() { tick = null; }
  });
  window.CCViews["map-flock"]({
    getJSON(url) {
      return new Promise(resolve => requests.push({ url, resolve }));
    }
  });
  function take(path) {
    const request = requests.shift();
    assert.ok(request, "Expected a request to " + path);
    assert.equal(request.url.split("?")[0], path);
    return async data => {
      request.resolve(data);
      await setImmediate();
    };
  }
  return {
    follow: nodes["flock-follow"], gps: nodes["flock-gps"], count: nodes["flock-count"],
    requests, poll: () => tick(), take
  };
}

test("a GPS fix arriving after Stop cannot request cameras or change the GPS label", async () => {
  const { follow, gps, requests, take } = mount();
  follow.click();
  const finishGps = take("/api/gps");
  follow.click();
  const stopped = gps.textContent;
  await finishGps(fix);
  assert.equal(requests.length, 0);
  assert.equal(gps.textContent, stopped);
});

test("restarting follow ignores old fixes and keeps the new camera request in flight", async () => {
  const { follow, count, requests, poll, take } = mount();
  follow.click();
  await take("/api/gps")(fix);
  const oldCameras = take("/api/flock");
  poll();
  const oldGps = take("/api/gps");

  follow.click();
  follow.click();
  const newGps = take("/api/gps");
  await oldGps(fix);
  assert.equal(requests.length, 0);
  await newGps(fix);
  const newCameras = take("/api/flock");
  await oldCameras({ cameras: [fix] });
  assert.equal(count.textContent, "");
  poll();
  await take("/api/gps")(fix);
  assert.equal(requests.length, 0);
  await newCameras({ cameras: [] });
  assert.equal(count.textContent, "0 ALPR nearby");
});
