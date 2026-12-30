"use strict";

// Opens the signed-in Broadcast page of tests/workspace/panel_shell.py in headless Chrome.
// With live, the status feed goes to the app too. Each invoke
// is recorded with its request id, and a test can hold one reply back until it releases it.
//
// `second` adds the described panel of second_panel.py. `view.describe` is what becomes of a
// description on its way: null leaves it alone, "fail" answers 500, "hold" keeps it until
// `view.letDescribe()`, and a function gives the one to send in its place.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

const origin = "https://workspace.invalid";

async function open(t, {server = "tests.workspace.panel_shell",
                        path = "/work/operate/broadcast", init = null, second = false, describe = null,
                        hasTouch = false, live = false} = {}) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-X", "utf8", "-m", server,
    ...(second ? ["--second"] : [])], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const context = await browser.newContext({serviceWorkers: "block", hasTouch, viewport: {width: 1280, height: 900}});
  context.setDefaultTimeout(10000);
  context.setDefaultNavigationTimeout(60000);
  const invokes = [];
  const errors = [];
  const holds = [];
  const waiting = [];
  async function exchange(message) {
    child.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask client closed");
    return JSON.parse(line.value);
  }
  const view = {tab, tell: value => exchange({tell: value}), origin, invokes, errors, hold, describe, described: 0,
    letDescribe() { for (const go of waiting.splice(0)) go(); }};
  const consoled = [];
  view.requests = [];
  async function tab(path) {
    const page = await context.newPage();
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "error") consoled.push(message.text());
    });
    await require("./workspace-route.cjs")(page, origin, async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) {
        errors.push("outside: " + request.url());
        return route.abort();
      }
      view.requests.push(url.pathname);
      const body = request.postData();
      const response = await exchange({path: url.pathname + url.search, method: request.method(),
        headers: request.headers(), body});
      if (url.pathname === "/api/work/describe") {
        view.described++;
        if (view.describe === "fail") return route.fulfill({status: 500, body: "{}"});
        if (view.describe === "hold") await new Promise(resolve => waiting.push(resolve));
        if (typeof view.describe === "function") {
          response.body = JSON.stringify(view.describe(JSON.parse(response.body)));
        }
      }
      if (url.pathname === "/api/work/invoke") {
        const event = JSON.parse(body);
        const headers = request.headers();
        const reply = (() => { try { return JSON.parse(response.body); } catch { return {}; } })();
        const entry = {id: event.id, request: event.request, documentId: event.documentId,
          requestId: headers["x-workspace-request"], decision: headers["x-workspace-decision"] || null,
          status: response.status, reply};
        invokes.push(entry);
        const hold = holds.findIndex(item => item.match(entry));
        if (hold >= 0) {
          const [item] = holds.splice(hold, 1);
          item.held(entry);
          await item.release;
        }
      }
      try { await route.fulfill(response); }
      catch { /* The page went away while its reply was held. */ }
    }, {seen: true, live});
    if (init) await page.addInitScript(init);
    await page.goto(origin + path);
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    return page;
  }

  // Holds the reply of the first invoke that matches. Gives {arrived, release()}.
  function hold(match) {
    let release, held;
    const arrived = new Promise(resolve => { held = resolve; });
    const released = new Promise(resolve => { release = resolve; });
    holds.push({match, held, release: released});
    return {arrived, release};
  }

  return Object.assign(view, {page: await tab(path), consoled});
}

module.exports = {open, origin};
