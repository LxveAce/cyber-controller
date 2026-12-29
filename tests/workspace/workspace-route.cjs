"use strict";

function status() {
  const at = Date.now() / 1000;
  const reading = value => ({value, at, good_for: 30});
  return {instance: "offline", revision: 1, at, safety: reading({sure: false}),
    jobs: {...reading([]), complete: true}, alerts: reading([]), log: reading([])};
}

// These offline peers serve only their panel endpoints. The shell also reads status and acknowledges results.
module.exports = function workspaceRoute(target, origin, handle, {socket = false, seen = false, live = false} = {}) {
  return target.route("**/*", route => {
    const request = route.request();
    if (request.method() === "GET") {
      const file = ["/static/firmware_end.js", "/static/sign_out.js"].find(name => request.url() === origin + name);
      if (file) {
        return route.fulfill({path: require("node:path").join(__dirname, "../../src/ui/web" + file),
          contentType: "application/javascript"});
      }
      if (request.url() === origin + "/api/sign-out") return route.fulfill({json: {offered: false, why: null}});
      if (!socket && request.url() === origin + "/static/vendor/socket.io.min.js") return route.abort();
      if (!live && request.url() === origin + "/api/work/status") return route.fulfill({json: status()});
    }
    if (!seen && request.method() === "POST" && request.url() === origin + "/api/work/outcomes/seen") {
      const {requestIds} = request.postDataJSON();
      return route.fulfill({json: {seen: [...new Set(requestIds)]}});
    }
    if (request.method() === "POST" && request.url() === origin + "/api/desktop-close/status") {
      return route.fulfill({json: {requested: false, waiting: false, may_close: false, error: "", work: []}});
    }
    return handle(route);
  });
};
module.exports.status = status;

async function drivePage(t) {
  const assert = require("node:assert/strict");
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const server = require("node:child_process").spawn("py",
    ["-3.12", "-u", "-m", "tests.workspace.test_wire_drive_live"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = require("node:events").once(server, "exit");
  t.after(async () => {
    await browser.close();
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = require("node:readline").createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(8000);
  await module.exports(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    server.stdin.write(JSON.stringify({path: url.pathname, method: req.method(),
      data: req.postData(), headers: req.headers()}) + "\n");
    await route.fulfill(JSON.parse((await lines.next()).value));
  });
  return {page, origin};
}

module.exports.pollDuringReview = async function pollDuringReview(t, {
  path, read, act, request, reply, ready, start, delay, drawn
}) {
  const assert = require("node:assert/strict");
  const {page, origin} = path === "/work/capture/drive" ? await drivePage(t) :
    await require("./serial-peer.cjs").open(t, path);
  await page.clock.install({time: new Date("2025-01-01T00:00:00Z")});
  await page.clock.pauseAt(new Date("2025-01-01T00:01:00Z"));
  const errors = [], decisions = [], reads = [];
  page.on("pageerror", error => errors.push(error.message));
  let reviewing = false;
  await page.route("**/api/work/invoke", route => {
    const post = route.request();
    const {id, request, documentId, revision} = post.postDataJSON();
    if (id === act) {
      const decision = post.headers()["x-workspace-decision"];
      if (!decision) return route.fulfill({status: 428, json: {
        decision: "sample", consequences: "Confirm this change."
      }});
      decisions.push({decision, request, confirm: post.headers()["x-workspace-confirm"]});
    }
    if (reviewing && id === read) reads.push(request);
    const result = id === act ? {} : reply(id, reviewing, request);
    if (!result) return route.fulfill({status: 403, json: {refused: true}});
    return route.fulfill({json: {id, documentId, revision, result}});
  });
  await page.goto(origin + path);
  const panel = page.locator("#document > :not(.work-results)");
  await panel.getByText(ready).first().waitFor();
  await page.waitForFunction(() => !!window.workspace);
  await page.evaluate(({act, request}) => {
    window.outcome = workspace.attempt(act, request);
  }, {act, request});
  const dialog = page.locator("dialog[open]").filter({hasText: "Confirm this change."});
  await dialog.waitFor();
  reviewing = true;
  if (start) await page.locator("#document").evaluate((host, detail) => {
    host.dispatchEvent(new CustomEvent("result", {detail}));
  }, start);
  await page.clock.fastForward(delay);
  await panel.getByText(drawn).first().waitFor({timeout: 3000}).catch(error => {
    assert.ok(reads.length, read + " did not arrive during confirmation");
    throw error;
  });
  assert.equal(reads.length, 1, read);
  assert.ok(await dialog.isVisible());
  assert.deepEqual(decisions, []);
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  assert.equal(await page.evaluate(async () => (await window.outcome).state), "done");
  assert.deepEqual(decisions, [{decision: "sample", request, confirm: "true"}]);
  assert.deepEqual(errors, []);
};
