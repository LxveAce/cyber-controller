"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

test("Listen plays audio, retunes, shows decoder rows and handles STOP ALL", async t => {
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_listen_live"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(server, "close");
  t.after(() => server.stdin.end());
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The test client closed early");
    return JSON.parse(line.value);
  }
  const { html, assets } = await receive();
  const browser = await chromium.launch({ channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"] });
  t.after(() => browser.close());
  const page = await browser.newPage({ serviceWorkers: "block" });
  const errors = [], commands = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(6000);
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  await page.addInitScript(() => {
    const play = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args) {
      window.played = this.buffer.sampleRate;
      return play.apply(this, args);
    };
  });
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (path === "/api/sdr/listen/playing/pcm") {
      const offset = Number(url.searchParams.get("cursor"));
      return route.fulfill({ body: Buffer.alloc(960), contentType: "application/octet-stream",
        headers: { "X-Next-Cursor": String(offset + 960), "X-Level": "0.4" } });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const message = { path, headers, method: request.method() };
    if (path === "/api/work/invoke") {
      message.json = request.postDataJSON();
      if (!message.json.id.startsWith("listen.")) return route.abort();
      commands.push(message.json);
    }
    server.stdin.write(JSON.stringify(message) + "\n");
    return route.fulfill(await receive());
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", { name: "Live listening" });
  const click = name => panel.getByRole("button", { name, exact: true }).click();
  const confirm = () => page.getByRole("dialog").getByText("Confirm", { exact: true }).click();
  await panel.getByRole("status").filter({ hasText: "Receiver available." }).waitFor();
  await panel.getByRole("combobox", { name: "Receiver", exact: true }).selectOption({ label: "RTL-SDR #2" });
  await panel.getByLabel("I understand", { exact: false }).check();
  await click("Start receiver · WRITES");
  await confirm();
  await page.waitForFunction(() => window.played === 24000);
  await panel.getByLabel("Frequency (Hz)").fill("99600000");
  await panel.getByLabel("I understand", { exact: false }).check();
  await click("Tune · WRITES");
  await confirm();
  await panel.getByRole("status").filter({ hasText: "99600000" }).waitFor();
  await page.reload();
  await panel.getByRole("button", { name: "Stop audio on RTL-SDR #2" }).waitFor();
  assert.equal(commands.filter(c => c.id === "listen.discover").length, 2);
  await page.locator("#stop-all").click();
  await panel.getByRole("status").filter({ hasText: "Stopped." }).waitFor();
  await panel.getByRole("combobox", { name: "Mode" }).selectOption("rtl_433");
  await click("Refresh receivers");
  await panel.getByRole("status").filter({ hasText: "Receiver available." }).waitFor();
  await panel.getByLabel("I understand", { exact: false }).check();
  await click("Start receiver · WRITES");
  await confirm();
  await panel.getByRole("gridcell").filter({ hasText: "Weather" }).waitFor();
  assert.doesNotMatch(await panel.innerText(), /private-/);
  await page.locator("#stop-all").click();
  await panel.getByRole("status").filter({ hasText: "stopping" }).waitFor();
  assert.deepEqual(commands.filter(c => c.id === "listen.halt").map(c => c.request.runId),
    ["playing", "decoding"]);
  assert.deepEqual(errors, []);
  await page.close();
  server.stdin.end();
  assert.equal((await closed)[0], 0);
});

test("the listener shows receiver progress during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/capture/listen", read: "listen.follow",
    act: "listen.exportClip", request: {record: "audio", start: 0, end: 1},
    ready: "Receiver available.", drawn: /17 records/, delay: 1000,
    start: {started: true, runId: "sample", decoder: true, mode: "rtl_433", freq_hz: 433920000},
    reply(id) {
      if (id === "listen.discover") return {receivers: [{label: "Receiver", key: "one"}], gains: ["auto"]};
      if (id === "listen.follow") return {runId: "sample", records: 17, rows: [], dropped: 0};
    }
  });
});
