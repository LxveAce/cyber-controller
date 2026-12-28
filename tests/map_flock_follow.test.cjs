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
      return new Promise((resolve, reject) => requests.push({ url, resolve, reject }));
    }
  });
  function take(path) {
    const request = requests.shift();
    assert.ok(request, "Expected a request to " + path);
    assert.equal(request.url.split("?")[0], path);
    const answer = async data => {
      request.resolve(data);
      await setImmediate();
    };
    answer.refuse = async reason => {
      request.reject(reason);
      await setImmediate();
    };
    answer.box = new URLSearchParams(request.url.split("?")[1]).get("bbox")?.split(",").map(Number);
    return answer;
  }
  return {
    load: nodes["flock-load"], area: nodes["flock-bbox"], credit: nodes["flock-attr"],
    follow: nodes["flock-follow"], gps: nodes["flock-gps"], count: nodes["flock-count"],
    message: nodes["flock-msg"], markers: nodes["flock-markers"],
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

const REFUSED = "The area is too large.";

async function follow(at) {
  const page = mount();
  page.follow.click();
  await page.take("/api/gps")(at);
  page.moveTo = async place => {
    page.poll();
    await page.take("/api/gps")({ has_fix: true, ...place });
  };
  return page;
}

test("a refusal while following shows its words, keeps the results and goes with the next answer",
  async () => {
    const page = await follow(fix);
    await page.take("/api/flock")({ cameras: [fix] });
    const drawn = page.markers.children.length;
    await page.moveTo({ lat: 10.5, lon: 20 });
    await page.take("/api/flock").refuse(REFUSED);
    assert.equal(page.message.textContent, REFUSED);
    assert.equal(page.count.textContent, "1 ALPR nearby");
    assert.equal(page.markers.children.length, drawn);

    await page.moveTo({ lat: 10.5, lon: 20 });
    await page.take("/api/flock")({ cameras: [] });
    assert.equal(page.message.textContent, "");
  });

test("a failed import while following says so", async () => {
  const page = await follow(fix);
  await page.take("/api/flock").refuse(502);
  assert.equal(page.message.textContent, "import failed (HTTP 502)");
});

test("a refusal that arrives after Stop is not shown", async () => {
  const page = await follow(fix);
  const cameras = page.take("/api/flock");
  page.follow.click();
  await cameras.refuse(REFUSED);
  assert.equal(page.message.textContent, "");
});

test("Stop takes away the words of the last refusal", async () => {
  const page = await follow(fix);
  await page.take("/api/flock").refuse(REFUSED);
  page.follow.click();
  assert.equal(page.message.textContent, "");
});

const boxes = page => [page.take("/api/flock"), page.take("/api/flock")];
const near = (box, expected) => box.forEach((side, at) =>
  assert.ok(Math.abs(side - expected[at]) < 1e-9, box + " is not " + expected));

for (const lon of [179.99, -179.99]) {
  test("following at longitude " + lon + " asks for both sides of 180 and draws them together",
    async () => {
      const page = await follow({ has_fix: true, lat: 10, lon });
      const [west, east] = boxes(page);
      near(west.box, [9.98, lon > 0 ? 179.97 : 179.99, 10.02, 180]);
      near(east.box, [9.98, -180, 10.02, lon > 0 ? -179.99 : -179.97]);
      await west({ cameras: [{ lat: 10, lon: 179.997 }] });
      assert.equal(page.count.textContent, "");
      await east({ cameras: [{ lat: 10, lon: -179.997 }] });
      assert.equal(page.count.textContent, "1 ALPR nearby");

      const there = lon > 0 ? -179.999 : 179.999;
      await page.moveTo({ lat: 10, lon: there });
      for (const half of boxes(page)) await half.refuse(REFUSED);
      assert.equal(page.message.textContent, REFUSED);
      assert.equal(page.count.textContent, "1 ALPR nearby");
    });
}

test("cameras on both sides of 180 are drawn inside the view, either side of the operator",
  async () => {
    const page = await follow({ has_fix: true, lat: 10, lon: 180 });
    const [west, east] = boxes(page);
    await west({ cameras: [{ lat: 10, lon: 179.996 }] });
    await east({ cameras: [{ lat: 10, lon: -179.996 }] });
    assert.equal(page.count.textContent, "2 ALPR nearby");
    const across = page.markers.children.map(mark => Number(mark.getAttribute("cx")));
    [277.8, 277.8, 722.2, 722.2, 500, 500].forEach((x, at) =>
      assert.ok(Math.abs(across[at] - x) < 0.1, across.join()));
  });

test("a short move over 180 asks for nothing new", async () => {
  const page = await follow({ has_fix: true, lat: 10, lon: 179.999 });
  for (const half of boxes(page)) await half({ cameras: [] });
  await page.moveTo({ lat: 10, lon: -179.999 });
  assert.equal(page.requests.length, 0);
});

test("one refused side of 180 is a refusal of the whole import", async () => {
  const page = await follow({ has_fix: true, lat: 10, lon: 179.99 });
  const [west, east] = boxes(page);
  await west({ cameras: [{ lat: 10, lon: 179.99 }] });
  await east.refuse(REFUSED);
  assert.equal(page.message.textContent, REFUSED);
  assert.equal(page.count.textContent, "");
});

test("following beside a pole asks for no latitude past it", async () => {
  for (const [lat, south, north] of [[89.99, 89.97, 90], [-89.99, -90, -89.97]]) {
    const page = await follow({ has_fix: true, lat, lon: 20 });
    near(page.take("/api/flock").box, [south, 19.98, north, 20.02]);
  }
});

test("going back where the results are takes away the words of a refusal elsewhere", async () => {
  const page = await follow(fix);
  await page.take("/api/flock")({ cameras: [fix] });
  await page.moveTo({ lat: 10.5, lon: 20 });
  await page.take("/api/flock").refuse(REFUSED);
  await page.moveTo({ lat: 10, lon: 20 });
  assert.equal(page.requests.length, 0);
  assert.equal(page.message.textContent, "");
  assert.equal(page.count.textContent, "1 ALPR nearby");
});

test("results from before the 180 line are kept after it", async () => {
  const page = await follow({ has_fix: true, lat: 10, lon: 179.99 });
  const [west, east] = boxes(page);
  await west({ cameras: [{ lat: 10, lon: 179.997 }] });
  await east({ cameras: [] });
  await page.moveTo({ lat: 10, lon: -179.995 });
  for (const half of boxes(page)) await half({ cameras: [] });
  assert.equal(page.count.textContent, "1 ALPR nearby");
});

const LATE = { count: 7, cameras: [fix], attribution: "(c) contributors" };
const lateAnswers = {
  "an answer": late => late(LATE),
  "a refusal": late => late.refuse("bbox values must be numbers")
};

for (const [what, arrive] of Object.entries(lateAnswers)) {
  test(what + " to an import by hand that arrives during Follow changes nothing", async () => {
    const page = mount();
    page.area.value = "33,-112,34,-111";
    page.load.click();
    const byHand = page.take("/api/flock");
    page.follow.click();
    await page.take("/api/gps")(fix);
    await page.take("/api/flock").refuse(REFUSED);
    await arrive(byHand);
    assert.equal(page.message.textContent, REFUSED);
    assert.equal(page.count.textContent, "");
    assert.equal(page.credit.textContent, "");
    assert.equal(page.markers.children.length, 0);
    assert.equal(page.load.disabled, true);
  });
}

test("an import by hand from before Follow does not answer the one after it", async () => {
  const page = mount();
  page.area.value = "33,-112,34,-111";
  page.load.click();
  const older = page.take("/api/flock");
  page.follow.click();
  page.follow.click();
  page.requests.length = 0;
  page.load.click();
  const newer = page.take("/api/flock");
  await older(LATE);
  assert.equal(page.count.textContent, "");
  assert.equal(page.load.disabled, true);
  await newer({ count: 1, cameras: [fix], attribution: "" });
  assert.equal(page.count.textContent, "1 ALPR cameras");
  assert.equal(page.load.disabled, false);
});

for (const [reason, words] of [
  [401, "Sign in again to import cameras."],
  [403, "import failed (HTTP 403)"],
  [new TypeError("x"), "import failed"]
]) {
  test("an import that ends in " + reason + " while following says: " + words, async () => {
    const page = await follow(fix);
    await page.take("/api/flock").refuse(reason);
    assert.equal(page.message.textContent, words);
  });
}
