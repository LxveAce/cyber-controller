"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

async function workspace(t, fixture) {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    t.skip("Playwright unavailable");
    return;
  }
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.document_server", ...(fixture ? [fixture] : [])], {
    windowsHide: true, env: {...process.env, CC_WEB_USER: "admin", CC_WEB_PASS: "offline-test-only"}, stdio: ["pipe", "pipe", "inherit"]
  });
  const done = once(server, "exit");
  let browser;
  t.after(async () => {
    await browser?.close();
    server.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const origin = "http://127.0.0.1:" + (await lines.next()).value;
  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  const context = await browser.newContext({baseURL: origin, serviceWorkers: "block"});
  context.setDefaultTimeout(5000);
  context.setDefaultNavigationTimeout(30000);
  const page = await context.newPage();
  const auth = await page.request.get("/desktop-auth?token=one-use", {maxRedirects: 0});
  assert.equal(auth.status(), 302);
  await context.route("**/*", route => {
    const url = new URL(route.request().url());
    return url.origin === origin && /^\/(work|api\/work)\//.test(url.pathname)
      ? route.continue() : route.abort();
  });
  return page;
}

module.exports = {workspace};
