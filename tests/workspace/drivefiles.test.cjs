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
  let timer;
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
  }});
  return {nodes, visits, calls, release: view.destroy, timeout: () => timer(), draw: value => view.update(value, {displayRevision: 1})};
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

test("a tap reviews the selected files and resume returns the recording link", async t => {
  const {page, errors, invokes, consoled} = await open(t, {path, server, hasTouch: true});
  const panel = panelOf(page);
  const review = page.locator("dialog[open]");
  const choose = name => review.getByRole("button", {name, exact: true}).tap();
  await action(panel, "recording").tap();
  await action(panel, "eraseFile").tap();
  assert.match(await review.innerText(), /Rows imported from it stay/);
  await choose("Cancel");
  await action(panel, "erase").tap();
  assert.match(await review.innerText(), /The whole folder goes/);
  await choose("Cancel");
  assert.equal(invokes.filter(item => item.decision).length, 0);
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
      await panel.evaluate(node => {
        node.scrollIntoView({block: "start"});
        for (const table of node.querySelectorAll(".ct-scroll")) table.scrollLeft = 0;
      });
      const box = await panel.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width + 1, JSON.stringify(box));
      if (process.env.DRIVE_PROOF) {
        await page.screenshot({path: process.env.DRIVE_PROOF + "/" + width + "-" + size + ".png"});
      }
    }
  }
  await action(panel, "resume").tap();
  assert.match(await review.innerText(), /An active scan sends probe requests/);
  await choose("Confirm");
  const link = panel.getByRole("link", {name: "Open Drive"});
  await link.waitFor();
  const sent = invokes.filter(item => item.id === "library.resume" && item.decision);
  assert.equal(sent.length, 1);
  assert.equal(await link.getAttribute("href"), "/work/capture/drive?run=" + sent[0].request.session);
  await page.evaluate(() => window.workspace.destroy());
  assert.deepEqual(consoled.filter(message => message.includes("View cleanup failed")), []);
  assert.deepEqual(errors, []);
});

test("a lost resume reply asks for a refresh without starting twice", async t => {
  const {page, errors, invokes} = await open(t, {path, server});
  const panel = panelOf(page);
  await action(panel, "resume").click();
  const confirm = page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true});
  await confirm.waitFor();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const reply = await fetch(...args);
      if (reply.url.endsWith("/api/work/invoke")) {
        window.fetch = fetch;
        throw new TypeError("Lost reply");
      }
      return reply;
    };
  });
  await confirm.click();
  await panel.getByText("Start unconfirmed. Refresh before you try again.", {exact: true}).waitFor();
  assert.equal(invokes.filter(item => item.id === "library.resume" && item.decision).length, 1);
  assert.deepEqual(errors, []);
});

test("a confirmed file removal refreshes the selected recording", async t => {
  const {page, errors, invokes} = await open(t, {path, server, hasTouch: true});
  const panel = panelOf(page);
  await action(panel, "recording").tap();
  await action(panel, "eraseFile").tap();
  await page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).tap();
  await panel.getByText("File removed.", {exact: true}).waitFor();
  await panel.locator('[data-result="library.recording"] tr').filter({hasText: "North & west"}).waitFor({state: "detached"});
  assert.equal(invokes.filter(item => item.id === "library.eraseFile" && item.decision).length, 1);
  assert.deepEqual(errors, []);
});
