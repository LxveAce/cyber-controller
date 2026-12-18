"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/devices/receivers";
const invoke = "/api/work/invoke";
const label = "Review reader status";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_listener_status"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.on("pageerror", error => errors.push(error.message));
  let stage = "free";
  let hold;
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", invoke].includes(path))) return route.abort();
    const body = request.postData();
    app.stdin.write(JSON.stringify({path, body, headers: request.headers(), stage}) + "\n");
    const line = await replies.next();
    assert.ok(!line.done);
    const reply = JSON.parse(line.value);
    if (path === invoke && hold) await hold;
    await route.fulfill(reply);
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Optional Wi-Fi readers"});
  const role = panel.getByRole("combobox", {name: "Reader role"});
  const button = panel.getByRole("button", {name: label});
  await button.waitFor();
  assert.equal(await panel.getByRole("button").count(), 1);

  async function review(input, selection, status = 200) {
    stage = input;
    const sent = page.waitForResponse(origin + invoke);
    await button.press("Enter");
    const response = await sent;
    assert.equal(response.status(), status);
    const event = response.request().postDataJSON();
    assert.equal(event.id, "receivers.listenerStatus");
    assert.deepEqual(event.request, {role: selection});
    await button.waitFor();
    const reply = await response.json();
    if (status === 200) {
      assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), reply.result);
      assert.equal(reply.result.role, selection);
    } else {
      assert.ok(reply.refused);
      assert.match(await panel.getByRole("status").innerText(), /Refused/);
    }
    return reply.result;
  }

  async function cancel(key) {
    stage = "drive";
    let release;
    hold = new Promise(resolve => { release = resolve; });
    const sent = page.waitForRequest(origin + invoke);
    const reply = page.waitForResponse(origin + invoke);
    await button.press("Enter");
    await sent;
    const cancel = panel.getByRole("button", {name: "Cancel wait"});
    try {
      assert.equal(await role.isDisabled(), true);
      await cancel.press(key);
      await button.waitFor();
    } finally {
      release();
      hold = null;
    }
    const response = await reply;
    assert.equal((await response.json()).result.inputs[0].state, "Conflict");
    await response.finished();
    assert.match(await panel.getByRole("status").innerText(), /cancelled/);
  }
  return {page, panel, role, button, review, cancel};
}

test("Keyboard review distinguishes a held sweep, conflicting reader and missing tool", async t => {
  const {page, panel, role, button, review} = await mount(t);
  const first = await review("free", "deep");
  assert.equal(first.inputs[0].state, "Available");
  assert.match(await panel.innerText(), /wifi1.*Available.*wifi0.*Rejected.*Built-in/s);
  assert.match(await panel.innerText(), /0 active.*limit 3/i);
  assert.match(await panel.innerText(), /Previous.*7 frames.*2 dropped.*could not parse/s);
  await review("drive", "deep");
  assert.match(await panel.innerText(), /wifi1.*Conflict.*Drive/s);
  await role.press("ArrowDown");
  assert.doesNotMatch(await panel.innerText(), /Conflict/);
  await role.press("Tab");
  assert.ok(await button.evaluate(node => document.activeElement === node));
  await review("drive", "sweep");
  assert.match(await panel.innerText(), /wifi1.*Held.*Drive.*wifi0.*Available/s);
  assert.match(await panel.innerText(), /No local radio service configured.*Desktop/s);
  await role.press("ArrowUp");
  await review("missing", "deep");
  assert.match(await panel.innerText(), /Rejected.*tshark is unavailable/s);
  await review("expired", "deep", 409);
  assert.doesNotMatch(await panel.innerText(), /tshark is unavailable/);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});

test("Escape and button cancellation discard late results in the shell", async t => {
  const {page, panel, role, review, cancel} = await mount(t);
  const first = await review("free", "deep");
  for (const key of ["Escape", "Enter"]) {
    await cancel(key);
    assert.doesNotMatch(await panel.innerText(), /Conflict/);
    assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), first);
  }
  await role.press("ArrowDown");
  await review("expired", "sweep", 409);
});
