"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

test("LoRa peer details in the mounted workspace", async t => {
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_lo_ra_peer_detail"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(python, "close");
  t.after(() => python.stdin.end());
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const reply = await lines.next();
    assert.ok(!reply.done, "Flask test client closed early");
    return JSON.parse(reply.value);
  }
  const { html, assets } = await receive();
  function send(message) {
    python.stdin.write(JSON.stringify(message) + "\n");
    return receive();
  }
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce" });
  page.setDefaultTimeout(7000);
  const errors = [], reads = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/devices/lora";
  let hold;
  await page.route("**/*", async route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const path = request.url().slice(origin.length);
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      message.event = request.postDataJSON();
      message.csrf = headers["x-csrf-token"];
    }
    const reply = await send(message);
    if (message.event?.id === "lora.peer") {
      reads.push({ request: message.event.request, ...reply });
      if (hold) await hold;
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + home);
  await page.getByText(/Listening on lora:2-4/).waitFor();
  const panel = page.getByRole("region", { name: "Node details", exact: true });
  const refresh = panel.getByRole("button", { name: "Refresh node details" });
  const select = panel.getByRole("combobox", { name: "Reported node" });
  const detail = panel.getByRole("region", { name: "Selected node" });
  const shown = regex => detail.getByText(regex).first().waitFor();
  const status = regex => panel.getByRole("status").filter({ hasText: regex }).waitFor();
  const ridge = "meshtastic:0000002a", relay = "meshtastic:00000055", unknown = "meshtastic:00000066";
  const radios = page.getByRole("button", { name: "Refresh radios and peers", exact: true });

  await t.test("an unopened picker leaves the radio report in place", async () => {
    await radios.click();
    await page.getByRole("table", { name: "Reported peers" }).getByText(/Ridge/).waitFor();
    assert.equal(reads.length, 0);
    const report = JSON.parse(await page.locator("#work-raw").textContent());
    assert.equal(report.peers.rows[0].node_id, "0000002a");
  });

  await t.test("Enter loads choices and the keyboard opens the reported node", async () => {
    await refresh.press("Enter");
    await status(/1 of 1/);
    await select.press("ArrowDown");
    await shown(/Ridge.*0000002a/);
    assert.equal(reads.at(-1).request.peer, ridge);
    const first = reads.at(-1).json.result.detail.first;
    assert.ok((await detail.innerText()).includes(new Date(first * 1000).toISOString()));
    await shown(/CLIENT_MUTE/);
    await shown(/0 .*direct/i);
    await shown(/Reported position.*Unknown/);
    await shown(/Receiver.*19, 29/);
  });

  await t.test("both refresh paths keep the key and label older reports", async () => {
    await send({ step: "reports" });
    await refresh.click();
    await shown(/Reported position.*-1.234, 5.62/);
    assert.equal(await select.inputValue(), ridge);
    assert.equal(await select.locator("option").nth(1).getAttribute("value"), unknown);
    await send({ step: "reorder" });
    await radios.click();
    await shown(/Reported position.*Stale/);
    await shown(/Hops.*earlier/i);
    assert.equal(await select.inputValue(), ridge);
    assert.equal(await select.locator("option").nth(1).getAttribute("value"), ridge);
    assert.equal(reads.at(-1).json.result.detail.heard, 3);
  });

  await t.test("one relay and unknown hops stay distinct", async () => {
    await select.selectOption(relay);
    await shown(/Hops.*1 relay/);
    assert.equal(reads.at(-1).request.peer, relay);
    assert.doesNotMatch(await detail.innerText(), /Ridge|-1.234|CLIENT_MUTE/);
    await select.selectOption(unknown);
    await shown(/Hops.*Unknown/);
    await shown(/Role.*Unknown/);
    assert.equal(reads.at(-1).request.peer, unknown);
    assert.doesNotMatch(await detail.innerText(), /direct|relay|Stale/i);
  });

  await t.test("Escape cancels a pending selection even when the reply succeeds", async () => {
    let release;
    hold = new Promise(resolve => { release = resolve; });
    const response = page.waitForResponse(r => r.url().endsWith("/api/work/invoke"));
    await page.evaluate(() => {
      window.readFinished = new Promise(resolve =>
        document.getElementById("document").addEventListener("result", () => resolve(true), { once: true }));
    });
    try {
      await select.selectOption(ridge);
      await status(/Reading/);
      await select.press("Escape");
      await status(/closed/i);
    } finally {
      release();
      hold = null;
    }
    await (await response).finished();
    await page.evaluate(() => window.readFinished);
    assert.equal(reads.at(-1).status, 200);
    assert.equal(await page.locator("#work-raw").textContent(), "");
    assert.equal(await detail.count(), 0);
    assert.equal(await select.inputValue(), "");
    assert.equal(await select.evaluate(node => node === document.activeElement), true);
  });

  await t.test("a new listener with the same node and a closed document refuse old reads", async () => {
    await select.selectOption(ridge);
    await shown(/CLIENT_MUTE/);
    await send({ step: "restart" });
    await refresh.press("Enter");
    await status(/expired/i);
    assert.equal(reads.at(-1).status, 409);
    assert.equal(await detail.count(), 0);
    assert.equal(await select.inputValue(), "");
    await refresh.click();
    await status(/1 of 1/);
    await send({ step: "expire" });
    await select.selectOption(ridge);
    await status(/Reopen page/);
    assert.equal(reads.at(-1).status, 409);
    assert.equal(reads.at(-1).json.refused, true);
    assert.equal(await detail.count(), 0);
  });
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  python.stdin.end();
  assert.equal((await closed)[0], 0);
  assert.deepEqual(errors, []);
});
