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
    const path = url.pathname === "/api/work/describe" ? url.pathname + url.search : url.pathname;
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (path === "/api/sdr/listen/playing/pcm") {
      const offset = Number(url.searchParams.get("cursor"));
      return route.fulfill({ body: Buffer.alloc(960), contentType: "application/octet-stream",
        headers: { "X-Next-Cursor": String(offset + 960), "X-Level": "0.4" } });
    }
    if (!["/api/work/commands", "/api/work/invoke", "/api/work/describe?page=listen"].includes(path)) return route.abort();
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
  await panel.getByLabel("Keep running when I leave").check();
  await page.reload();
  await panel.getByRole("button", { name: "Stop audio on RTL-SDR #2" }).waitFor();
  assert.equal(commands.filter(c => c.id === "listen.discover").length, 2);
  await page.locator("#stop-all").click();
  await panel.getByRole("status").filter({ hasText: "Stopped." }).waitFor();
  await panel.getByRole("combobox", { name: "Mode" }).selectOption("rtl_433");
  await click("Refresh receivers");
  await panel.getByRole("button", {name: /Refresh receivers/}).and(page.locator(":enabled")).waitFor();
  await panel.getByLabel("I understand", { exact: false }).check();
  await click("Start receiver · WRITES");
  await confirm();
  await page.locator('[data-result="listen.watch"]').getByText("Weather", {exact: true}).first().waitFor();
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

test("STOP ALL during failed entry discovery leaves Refresh usable", async t => {
  const {page, invokes, errors} = await require("./panel-page.cjs").open(t, {
    path: "/work/capture/listen", server: "tests.workspace.listen_keep_shell", hasTouch: true,
    init: () => {
      const send = window.fetch;
      window.fetch = (url, options) => {
        if (!window.failEntry && String(url).endsWith("/api/work/invoke") &&
            JSON.parse(options.body).id === "listen.discover") {
          return new Promise(resolve => {
            window.failEntry = () => resolve(new Response("Unavailable", {status: 503}));
          });
        }
        return send(url, options);
      };
    }
  });
  const live = page.getByRole("region", {name: "Live listening"});
  const refresh = live.getByRole("button", {name: "Refresh receivers"});
  await page.waitForFunction(() => !!window.failEntry);
  await page.locator("#stop-all").tap();
  await page.evaluate(() => window.failEntry());
  await refresh.and(page.locator(":enabled")).waitFor();
  assert.match(await live.innerText(), /Receiver status unavailable\. Refresh to check\./);
  assert.ok(await live.getByRole("button", {name: /Start receiver/}).isDisabled());
  await refresh.tap();
  await live.getByText("Receiver available.").waitFor();
  assert.equal(invokes.filter(entry => entry.id === "listen.discover").length, 1);
  assert.deepEqual(errors, []);
});

test("the listener shows receiver progress during confirmation", async t => {
  const view = await require("./panel-page.cjs").open(t, {
    path: "/work/capture/listen", server: "tests.workspace.listen_keep_shell"
  });
  const {page} = view;
  const live = page.getByRole("region", {name: "Live listening"});
  const dialog = page.getByRole("dialog");
  await live.getByText("Receiver available.").waitFor();
  await live.getByLabel(/I understand/).check();
  await live.getByRole("button", {name: /Start receiver/}).click();
  await dialog.getByText("Confirm", {exact: true}).click();
  await live.getByText(/Receiving 99500000/).waitFor();
  await live.getByLabel("Frequency (Hz)").fill("99600000");
  await live.getByLabel(/I understand/).check();
  await live.getByRole("button", {name: "Tune · WRITES", exact: true}).click();
  await dialog.waitFor();
  const next = view.hold(entry => entry.id === "listen.watch");
  const reply = await next.arrived;
  await page.evaluate(() => {
    document.addEventListener("listen-state", event => { window.readSequence = event.detail.sequence; });
  });
  next.release();
  await page.waitForFunction(n => window.readSequence >= n, reply.reply.result.changes.sequence);
  assert.equal(reply.reply.result.runs[0].freq_hz, 99500000);
  assert.ok(await dialog.isVisible());
  await dialog.getByText("Confirm", {exact: true}).click();
  await live.getByRole("status").filter({hasText: /(?:Requested|Receiving) 99600000 Hz/}).waitFor();
  assert.equal(view.invokes.filter(row => row.id === "listen.retune" && row.decision).length, 1);
  assert.deepEqual(view.errors, []);
});
