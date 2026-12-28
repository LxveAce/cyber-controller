const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { setImmediate } = require("node:timers/promises");
const vm = require("node:vm");
const { fakeDocument } = require("./fake_dom.cjs");

const read = name => readFileSync(require.resolve("../src/ui/web/static/" + name), "utf8")
  .replace(/\r\n/g, "\n");
const page = read("reform.js"), view = read("views/map-flock.js");
const from = page.indexOf("  function getJSON(url) {");
const helper = page.slice(from, page.indexOf("\n  }\n", from) + 5);
const TOO_LARGE = "The area is too large. Zoom in to 2 degrees or less on each side before importing cameras.";

function mount(status, body) {
  const document = fakeDocument(), nodes = {}, asked = [];
  document.getElementById = id => nodes[id] ||= document.createElement("div");
  document.createElementNS = (_, tag) => document.createElement(tag);
  const context = vm.createContext({
    window: {}, document, setInterval() {}, clearInterval() {},
    fetch(url) {
      asked.push(url);
      return Promise.resolve({ ok: status === 200, status, json: async () => JSON.parse(body) });
    }
  });
  vm.runInContext(helper + view + "\nwindow.CCViews['map-flock']({ getJSON });", context);
  return { nodes, asked, getJSON: context.getJSON };
}

async function press(status, body) {
  const { nodes, asked } = mount(status, body);
  nodes["flock-bbox"].value = "33,-112,35.5,-111";
  nodes["flock-load"].click();
  for (let turn = 0; turn < 3; turn++) await setImmediate();
  assert.deepEqual(asked, ["/api/flock?bbox=33%2C-112%2C35.5%2C-111"]);
  assert.equal(nodes["flock-load"].disabled, false);
  return nodes["flock-msg"].textContent;
}

test("an area the server refuses shows the server's own words", async () => {
  assert.equal(await press(400, JSON.stringify({ error: TOO_LARGE })), TOO_LARGE);
});

test("a refusal that cannot be read and a failed fetch still say the import failed", async () => {
  const failed = "import failed (offline or rate-limited)";
  assert.equal(await press(400, "<html>"), failed);
  assert.equal(await press(400, "null"), failed);
  assert.equal(await press(502, JSON.stringify({ error: "Overpass fetch failed" })), failed);
});

test("a signed-out import says so, and no other failure is put down to the network", async () => {
  const body = JSON.stringify({ error: "words" });
  for (const status of [401, 403]) {
    assert.equal(await press(status, body), "Sign in again to import cameras.");
  }
  for (const status of [404, 429, 500]) {
    assert.equal(await press(status, body), "import failed (HTTP " + status + ")");
  }
});

test("every other refusal keeps its status, which the sign-in messages compare", async () => {
  for (const status of [401, 403, 404]) {
    const { getJSON } = mount(status, JSON.stringify({ error: "words" }));
    await assert.rejects(getJSON("/api/devices"), error => error === status);
  }
});
