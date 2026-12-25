"use strict";

// Opens the signed-in Broadcast page of tests/workspace/panel_shell.py in headless Chrome.
// Every request goes to that app; nothing is answered here but the status feed. Each invoke
// is recorded with its request id, and a test can hold one reply back until it releases it.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

const origin = "https://workspace.invalid";

async function open(t, {path = "/work/operate/broadcast", init = null} = {}) {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    t.skip("Playwright unavailable");
    return null;
  }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.panel_shell"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const invokes = [];
  const errors = [];
  const holds = [];
  page.on("pageerror", error => errors.push(error.message));
  const consoled = [];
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
    const body = request.postData();
    child.stdin.write(JSON.stringify({path: url.pathname + url.search, method: request.method(),
      headers: request.headers(), body}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask client closed");
    const response = JSON.parse(line.value);
    if (url.pathname === "/api/work/invoke") {
      const event = JSON.parse(body);
      const headers = request.headers();
      const reply = (() => { try { return JSON.parse(response.body); } catch { return {}; } })();
      const entry = {id: event.id, request: event.request, requestId: headers["x-workspace-request"],
        decision: headers["x-workspace-decision"] || null, status: response.status, reply};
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
  }, {seen: true});

  // Holds the reply of the first invoke that matches. Gives {arrived, release()}.
  function hold(match) {
    let release, held;
    const arrived = new Promise(resolve => { held = resolve; });
    const released = new Promise(resolve => { release = resolve; });
    holds.push({match, held, release: released});
    return {arrived, release};
  }

  if (init) await page.addInitScript(init);
  await page.goto(origin + path);
  await page.waitForFunction(() => !!window.workspace);
  return {page, origin, invokes, errors, consoled, hold};
}

module.exports = {open, origin};
