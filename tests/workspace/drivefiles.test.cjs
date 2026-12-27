"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");
const server = "tests.workspace.test_drivefiles";
const path = "/work/capture/library";
const action = (root, name) => root.locator('[data-command="library.' + name + '"]:visible').first();
const panelOf = page => page.locator("section:has(> h2:text-is('Saved recordings'))");

test("touch selects one export, then Save checks and requests it once", async t => {
  const {page, errors, invokes, origin} = await open(t, {path, server, hasTouch: true});
  const panel = panelOf(page);
  const requests = [];
  await page.route(origin + "/api/drive/sessions/**", async route => {
    requests.push(route.request().method());
    if (route.request().method() === "HEAD") {
      return route.fulfill({status: 200, headers: {"X-Drive-Damaged-Rows": "1"}});
    }
    return route.fulfill({status: 204});
  });
  try {
    await action(panel, "recording").tap();
    await action(panel, "file").waitFor();
    await panel.locator("tr").filter({hasText: "GPX"}).getByRole("button", {name: /^Download/}).tap();
    const review = page.locator("dialog[open]");
    assert.match(await review.innerText(), /places and network names/);
    await review.getByRole("button", {name: "Confirm", exact: true}).tap();
    const save = panel.getByRole("button", {name: "Save to computer"});
    await save.waitFor();
    assert.deepEqual(requests, []);
    const navigation = page.waitForRequest(req => req.isNavigationRequest());
    await save.tap();
    assert.match((await navigation).url(), /export\?format=gpx$/);
    await panel.getByText(/skipped 1 unreadable row\. Download requested/).waitFor();
    assert.deepEqual(requests, ["HEAD", "GET"]);
    assert.equal(invokes.filter(entry => entry.id === "library.download" && entry.decision).length, 1);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(entry => [entry.id, entry.status, entry.reply.error]), await panel.innerText());
    throw error;
  }
});

function mount() {
  let start;
  global.CCPanel = {view(name, fn) { start = fn; }};
  require("../../src/ui/web/workspace/pages/capture/library/drive-download.view.js");
  delete global.CCPanel;
  let timer, release;
  const calls = [], nodes = [], visits = [];
  const win = {
    location: {assign: value => visits.push(value)},
    addEventListener() {}, removeEventListener() {},
    setTimeout(fn, ms) { assert.equal(ms, 30000); timer = fn; },
    clearTimeout() {},
    fetch(url, options) {
      assert.equal(options.method, "HEAD");
      assert.equal(options.mode, "same-origin");
      return new Promise((resolve, reject) => calls.push({url, signal: options.signal,
        fail: () => reject(new Error()), reply: (count, status = 200) =>
          resolve({ok: status === 200, status, headers: {get: () => count}})}));
    }
  };
  const host = {ownerDocument: {...win, defaultView: win}, isConnected: true, closest: () => null,
    append(...children) { nodes.push(...children); }};
  const view = start(host, {el(tag, props) {
    return {...props, addEventListener(name, fn) { this.press = fn; }};
  }, release(fn) { release = fn; }});
  return {nodes, visits, calls, release, timeout: () => timer(), draw: value => view.update(value, {displayRevision: 1})};
}

test("only a current press navigates, and errors distinguish HTTP from lost checks", async () => {
  const {nodes: [save, retry, skip, status], visits, calls, release, timeout, draw} = mount();
  const url = "/api/drive/sessions/1/export?format=wigle";
  draw(url);
  draw(url);
  assert.deepEqual(visits, []);
  const first = save.press();
  assert.equal(status.textContent, "Checking export...");
  assert.equal(calls.length, 1);
  draw(url + "&part=1");
  assert.ok(calls[0].signal.aborted);
  calls[0].reply("9");
  await first;
  assert.deepEqual(visits, []);
  const part = save.press();
  calls.at(-1).reply(null);
  await part;
  assert.equal(status.textContent, "Download requested.");
  draw(url);
  for (const count of ["0", "2", null, "-1"]) {
    const done = save.press();
    calls.at(-1).reply(count);
    await done;
    assert.match(status.textContent, count === "0" ? /^Download requested/ :
      count === "2" ? /skipped 2 unreadable rows/ : /count unavailable/);
  }
  const refused = save.press();
  calls.at(-1).reply(null, 409);
  await refused;
  assert.ok(!retry.hidden && skip.hidden && status.textContent.includes("409"));
  const network = retry.press();
  calls.at(-1).fail();
  await network;
  assert.ok(!skip.hidden && !retry.hidden);
  const timed = retry.press();
  timeout();
  calls.at(-1).fail();
  await timed;
  assert.match(status.textContent, /timed out/);
  skip.press();
  const late = save.press();
  draw("/api/drive/sessions/1/files/parts/example.csv");
  calls.at(-1).reply("1");
  await late;
  assert.equal(visits.length, 6);
  const before = calls.length;
  draw("/api/drive/sessions/1/files/parts/example.csv");
  await save.press();
  assert.equal(calls.length, before);
  assert.equal(visits.length, 7);
  draw(url);
  const gone = save.press();
  release();
  calls.at(-1).reply("0");
  await gone;
  assert.equal(visits.length, 7);
});
