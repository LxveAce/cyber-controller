"use strict";

// A real server on this computer and a browser that holds the web password, as one does after a
// person typed it. The simulated boards are never reached.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const NOTE = "Signed out of this browser, every tab. Work that is running goes on. Sign in again to stop it.";
const WORK = "/work/devices/inventory";

// Two tabs each hold a poll open, so every request has a thread. The older pages look for ports.
const SERVER = `
import sys
from threading import Thread
from unittest.mock import patch
from werkzeug.serving import make_server
from tests.workspace.document_server import Quiet
from tests.workspace.test_dispatch import factory

with factory() as app, make_server("127.0.0.1", 0, app, threaded=True, request_handler=Quiet) as server:
    app.config["WORKSPACE_ENABLED"] = sys.argv[1:] != ["older"]
    with patch.object(app.extensions["cc_field"].device_manager, "scan_ports", return_value=[]):
        Thread(target=server.serve_forever, daemon=True).start()
        print(server.server_port, flush=True)
        sys.stdin.readline()
        server.shutdown()
`;

async function serve(t, ...pages) {
  const {chromium} = require("playwright-core");
  const password = "offline-test-only";
  const server = spawn("py", ["-3.12", "-c", SERVER, ...pages], {
    windowsHide: true, env: {...process.env, CC_WEB_USER: "admin", CC_WEB_PASS: password},
    stdio: ["pipe", "pipe", "inherit"]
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
  async function context(credentials) {
    const made = await browser.newContext({baseURL: origin, serviceWorkers: "block",
      viewport: {width: 1280, height: 800}, ...(credentials && {httpCredentials: {username: "admin", password}})});
    made.setDefaultTimeout(10000);
    made.setDefaultNavigationTimeout(30000);
    return made;
  }
  return {origin, context};
}

const button = page => page.getByRole("button", {name: "Sign out", exact: true});

test("Sign out ends every tab, says so and links back to the same page", {timeout: 120000}, async t => {
  const {origin, context} = await serve(t);
  const signed = await context(true);
  const page = await signed.newPage();
  await page.goto(WORK);
  await button(page).waitFor();
  // A tab that holds the cookie and no password, which the test browser would otherwise give at
  // once to every challenge.
  const copy = await context(false);
  await copy.addCookies(await signed.cookies());
  const other = await copy.newPage();
  const told = start => other.waitForResponse(async reply => reply.url().includes("/socket.io/")
    && (await reply.text()).split("\x1e").some(packet => packet.startsWith(start)));
  // A socket that has not joined yet is refused, not ended.
  const joined = told("40");
  await other.goto(WORK);
  await joined;
  const ended = told("41");
  if (process.env.CC_SHOTS) await page.screenshot({path: process.env.CC_SHOTS + "/workspace.png"});
  await page.setViewportSize({width: 390, height: 780});
  assert.ok(await button(page).isVisible());
  const box = await button(page).boundingBox();
  assert.ok(box.x >= 0 && box.x + box.width <= 390, JSON.stringify(box));
  assert.ok(await button(page).evaluate(shown => shown.scrollWidth <= shown.clientWidth));
  if (process.env.CC_SHOTS) await page.screenshot({path: process.env.CC_SHOTS + "/workspace-narrow.png"});
  await button(page).click();

  await page.getByText(NOTE, {exact: true}).waitFor();
  if (process.env.CC_SHOTS) await page.screenshot({path: process.env.CC_SHOTS + "/signed-out.png"});
  await ended;
  assert.equal((await copy.request.get("/api/version")).status(), 401);
  const again = page.getByRole("link", {name: "Sign in again", exact: true});
  assert.equal(await again.getAttribute("href"), origin + WORK);
  await again.click();
  await page.waitForURL(origin + WORK);
  // The first password after a sign-out is refused unread. When no request of the old page used
  // that up, a person is asked twice. This browser answers once for each page it opens.
  if (await page.getByText("Authentication required.", {exact: true}).count()) await page.reload();
  await button(page).waitFor();
});

for (const name of ["reform", "devices"]) {
  test(`The older ${name} page offers the same button`, {timeout: 120000}, async t => {
    const {context} = await serve(t, "older");
    const page = await (await context(true)).newPage();
    await page.goto("/" + name);
    if (name === "reform") await page.getByRole("button", {name: "Accept"}).click();
    await button(page).waitFor();
    if (process.env.CC_SHOTS) await page.screenshot({path: `${process.env.CC_SHOTS}/${name}.png`});
    await button(page).click();
    await page.getByText(NOTE, {exact: true}).waitFor();
  });
}

test("A session no password signed in is offered no button", {timeout: 120000}, async t => {
  const {context} = await serve(t);
  const page = await (await context(false)).newPage();
  assert.equal((await page.request.get("/desktop-auth?token=one-use", {maxRedirects: 0})).status(), 302);
  const asked = page.waitForResponse(reply => reply.url().endsWith("/api/sign-out"));
  await page.goto(WORK);
  assert.deepEqual(await (await asked).json(), {offered: false,
    why: "This window signed in without a password. Close the app to end it."});
  assert.equal(await button(page).count(), 0);
});

test("A refused sign-out says so and can be tried again", {timeout: 120000}, async t => {
  const {context} = await serve(t);
  const page = await (await context(true)).newPage();
  await page.goto(WORK);
  await button(page).waitFor();
  let refuse = true;
  await page.route("**/api/sign-out", route =>
    refuse ? route.fulfill({status: 500, json: {error: "No."}}) : route.continue());
  await button(page).click();
  const again = page.getByRole("button", {name: "Sign out failed. Try again", exact: true});
  await again.waitFor();
  refuse = false;
  await again.click();
  await page.getByText(NOTE, {exact: true}).waitFor();
});
