"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

test("a reviewed sweep can be stopped, saved and compared in the Spectrum panel", async t => {
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_spectrum_live"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(server, "close");
  t.after(() => server.stdin.end());
  const lines = createInterface({ input: server.stdout });
  const [first] = await once(lines, "line");
  const { html, assets } = JSON.parse(first);
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce" });
  page.setDefaultTimeout(10000);
  const errors = [], calls = [], waiting = new Map();
  page.on("pageerror", error => errors.push(error.message));
  lines.on("line", line => {
    const { key, status, json } = JSON.parse(line);
    waiting.get(key)({ status, json });
    waiting.delete(key);
  });
  let serial = 0;
  await page.route("**/*", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (path === "/work/scan/spectrum") return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const key = ++serial, headers = request.headers();
    const event = path === "/api/work/invoke" && request.postDataJSON();
    if (event && !event.id.startsWith("spectrum.")) return route.abort();
    if (event) calls.push(event.id);
    const reply = new Promise(resolve => waiting.set(key, resolve));
    server.stdin.write(JSON.stringify({ key, path, event, headers: Object.fromEntries(
      Object.entries(headers).filter(([name]) => name.startsWith("x-"))) }) + "\n");
    return route.fulfill(await reply);
  });
  await page.goto(origin + "/work/scan/spectrum");
  const panel = page.locator("#document .spectrum");
  const click = name => panel.getByRole("button", { name, exact: true }).click();
  await panel.getByText("No sweep running.").waitFor();
  await click("Find receivers");
  await panel.getByText(/No RTL-SDR or HackRF found/).waitFor();
  assert.ok(await panel.getByRole("button", { name: "Start sweep · WRITES" }).isDisabled());
  await click("Find receivers");
  async function measure() {
    await click("Start sweep · WRITES");
    await page.getByRole("dialog").getByRole("button", { name: "Confirm" }).click();
  }
  for (const stop of ["Stop sweep", "STOP ALL"]) {
    await measure();
    await panel.getByText(/Measuring on/).waitFor();
    if (stop === "STOP ALL") await page.locator("#stop-all").click();
    else await click(stop);
    await panel.getByText(/Incomplete sweep/).first().waitFor();
  }
  for (let index = 0; index < 2; ++index) {
    await measure();
    await panel.getByText(/Sweep complete/).waitFor();
  }
  await panel.locator(".cc-grid").getByText("-22.5", { exact: true }).first().waitFor();
  await click("Saved sweeps");
  await click("Open A");
  await panel.getByText(/A · /).first().waitFor();
  await panel.getByLabel("Saved snapshot").selectOption({ index: 1 });
  await click("Open B");
  await panel.getByText(/B minus A/).waitFor();
  assert.equal(await panel.getByRole("img", { name: "Relative power by frequency in Hz" }).count(), 3);
  assert.equal(calls.filter(id => id === "spectrum.halt").length, 2);
  assert.equal(calls.filter(id => id === "spectrum.measure").length, 8);
  assert.doesNotMatch(await panel.textContent(), /private-id|fixture|synthetic/i);
  assert.deepEqual(errors, []);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  server.stdin.end();
  assert.equal((await closed)[0], 0);
});

test("the sweep list updates during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/scan/spectrum", read: "spectrum.live",
    act: "spectrum.measure", request: {receiver: "C", start_hz: 99000000,
      stop_hz: 100000000, bin_hz: 100000, seconds: 2},
    ready: "Measuring on A", drawn: "Measuring on B", delay: 650,
    reply(id, reviewing) {
      if (id === "spectrum.live") return {kind: "sweepLive",
        operations: [{id: "sweep", receiver: reviewing ? "B" : "A"}]};
    }
  });
});
