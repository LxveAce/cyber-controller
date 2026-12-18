"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { createInterface } = require("node:readline");
const { once } = require("node:events");
const test = require("node:test");
const { chromium } = require("playwright-core");

test("the mounted viewer follows one drive, detaches and refuses stale input", async t => {
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_lo_ra_listener"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(python, "close");
  t.after(() => python.stdin.end());
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const reply = await lines.next();
    assert.ok(!reply.done, "Flask test client closed unexpectedly");
    return JSON.parse(reply.value);
  }
  const { html, assets } = await receive();
  function send(message) {
    python.stdin.write(JSON.stringify(message) + "\n");
    return receive();
  }
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1280, height: 920 } });
  page.setDefaultTimeout(6500);
  const errors = [], replies = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/devices/lora";
  await page.route("**/*", async route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const path = request.url().slice(origin.length);
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) {
      return route.fulfill({ body: assets[path],
        contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      message.event = request.postDataJSON();
      message.csrf = headers["x-csrf-token"];
    }
    const reply = await send(message);
    if (message.event?.id === "lora.viewer") replies.push(reply);
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  await page.getByText(/Listening on lora:2-4/).waitFor();
  const panel = page.getByRole("region", { name: "Mesh listener", exact: true });
  const check = panel.getByRole("button", { name: "Check listener" });
  const view = panel.getByRole("combobox", { name: "Attach viewer" });
  const records = panel.getByRole("region", { name: "Listener records" });
  const status = panel.getByRole("status");
  const shown = regex => records.getByText(regex).first().waitFor();
  const state = regex => status.filter({ hasText: regex }).waitFor();
  assert.equal(await view.isDisabled(), true);
  await check.press("Enter");
  await state(/Viewer detached.*decoding off/);
  assert.match(await panel.innerText(), /lora:2-4.*Drive outing.*lora-listener/);
  assert.match(await panel.innerText(), /US Meshtastic LongFast/);
  const first = replies.at(-1).json.result.listener;
  await view.press("ArrowDown");
  await shown(/Ridge.*CLIENT_MUTE/);
  await send({ step: "reports" });
  await shown(/Sender only.*00000055.*Relayed/);
  await shown(/Remote.*Forwarded via MQTT/);
  await shown(/Reported position -1.234, 5.62/);
  await view.selectOption("chat");
  await state(/Viewer attached.*decoding active/);
  await send({ step: "chat" });
  await shown(/Meshtastic.*Ridge.*Lunch at noon/);
  await view.selectOption("packets");
  await shown(/Ridge.*CLIENT_MUTE/);
  assert.doesNotMatch(await records.innerText(), /Lunch at noon/);
  await send({ step: "announcements" });
  await shown(/Valley.*Signature verified/);
  await shown(/Unverified announcement/);
  assert.doesNotMatch(await records.innerText(), /Impostor/);
  await view.selectOption("nodes");
  await shown(/Ridge.*Reported position/);
  await shown(/Valley.*REPEATER.*Signature verified/);
  assert.doesNotMatch(await records.innerText(), /Remote|Impostor/);
  await state(/decoding off/);
  await view.selectOption("chat");
  await state(/Viewer attached.*decoding active/);
  await send({ step: "public" });
  await shown(/Public.*Trail.*<b>Tea\?<\/b>/);
  assert.equal(await records.locator("b").count(), 0);
  assert.equal(replies.at(-1).json.result.total, 2);
  await view.press("Escape");
  await state(/Viewer detached/);
  assert.equal(await records.count(), 0);
  assert.equal(await view.inputValue(), "status");
  assert.ok(replies.every(reply => reply.json.result.listener === first));

  await view.selectOption("packets");
  await shown(/Valley/);
  assert.doesNotMatch(await records.innerText(), /Tea\?|Lunch at noon/);
  assert.deepEqual(await send({ step: "loss" }), ["2-1"]);
  await state(/Reception lost/);
  assert.equal(replies.at(-1).status, 409);
  assert.equal(await view.isDisabled(), true);
  assert.equal(await records.count(), 0);
  await check.click();
  await panel.getByText(/lora:2-4.*paused.*Drive outing.*Losses 1/).waitFor();
  assert.equal(await view.isDisabled(), true);

  assert.deepEqual(await send({ step: "replace" }), ["2-1", "2-2"]);
  await check.click();
  await state(/Viewer detached.*decoding active/);
  assert.match(await panel.innerText(), /lora:2-9.*Standalone/);
  assert.match(await panel.innerText(), /869.525 MHz/);
  assert.notEqual(replies.at(-1).json.result.listener, first);
  await view.selectOption("nodes");
  await shown(/Ridge/);
  assert.doesNotMatch(await records.innerText(), /Valley|Remote/);
  await send({ step: "cancel" });
  await state(/ownership changed or cancelled/);
  assert.equal(replies.at(-1).status, 409);
  await send({ step: "expire" });
  await check.click();
  await state(/Refused.*Reopen page/);
  assert.equal(replies.at(-1).status, 409);
  assert.equal(replies.at(-1).json.refused, true);
  assert.equal(await view.isDisabled(), true);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  python.stdin.end();
  assert.equal((await closed)[0], 0);
  assert.deepEqual(errors, []);
});
