"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");
const {settles} = require("./desk-client.cjs");

async function desktop(t) {
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_audio_recording"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "close");
  let browser;
  t.after(async () => {
    await browser?.close();
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function read() {
    const line = await lines.next();
    assert.ok(!line.done);
    return JSON.parse(line.value);
  }
  const {html, assets} = await read();
  let pending = Promise.resolve();
  function send(message) {
    pending = pending.then(() => {
      app.stdin.write(JSON.stringify(message) + "\n");
      return read();
    });
    return pending;
  }
  browser = await chromium.launch({channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"]});
  const page = await browser.newPage({serviceWorkers: "block"});
  await page.clock.install({time: 1799999900000});
  await page.clock.pauseAt(1800000000000);
  page.setDefaultTimeout(8000);
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  let stale;
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname === "/api/work/describe" ? url.pathname + url.search : url.pathname;
    if (path === home) return route.fulfill({contentType: "text/html", body: html});
    if (Object.hasOwn(assets, path)) return route.fulfill({body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript"});
    if (["/api/work/commands", "/api/work/describe?page=listen"].includes(path)) return route.fulfill(await send({path}));
    if (path.startsWith("/api/sdr/listen/")) {
      const {pcm, ...reply} = await send({path: path + url.search});
      return route.fulfill({...reply, body: Buffer.from(pcm, "base64")});
    }
    if (path !== "/api/work/invoke") return route.abort();
    const json = request.postDataJSON();
    if (!json.id.startsWith("listen.")) return route.abort();
    if (json.id === "listen.logAudio") await send({input: "samples"});
    if (json.id === stale) {
      json.request.runId = "unknown";
      stale = null;
    }
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const reply = await send({path, method: request.method(), headers, json});
    calls.push({...json, status: reply.status, result: reply.json.result});
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const pane = page.getByRole("region", {name: "WAV gap log", exact: true});
  const button = name => pane.getByRole("button", {name, exact: true});
  const press = name => button(name).and(page.locator(":enabled")).press("Enter");
  async function refuse(name, id) {
    stale = id;
    await press(name);
    await pane.getByText(/Refused\./).waitFor();
    assert.equal(calls.findLast(call => call.id === id).status, 409);
  }
  return {page, pane, button, press, refuse, send, calls, errors};
}

const begin = "Record with gap log · WRITES";
const finish = "Finish logged WAV";
const list = "Show gap logs";

for (const [hz, blocks] of [[99500000, 2], [100100000, 4]]) {
  test("Listen records " + blocks + " generated blocks at " + hz + " Hz", async t => {
    const {page, pane, button, press, refuse, send, calls, errors} = await desktop(t);
    const live = page.getByRole("region", {name: "Live listening", exact: true});
    await live.getByText("Receiver available.", {exact: true}).waitFor();
    assert.ok(await button(begin).isDisabled());
    await live.getByLabel("Frequency (Hz)").fill(String(hz));
    await live.getByLabel("I understand", {exact: false}).check();
    const dialog = page.getByRole("dialog");
    const confirm = () => dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await live.getByRole("button", {name: "Start receiver · WRITES"}).click();
    await confirm();
    await pane.getByText("Ready at " + hz + " Hz", {exact: false}).waitFor();
    await settles(page, live.getByRole("status").filter({hasText: /Receiving /}));
    const field = live.getByLabel("Frequency (Hz)");
    await field.fill(String(hz + 100000));
    assert.ok(await button(begin).isDisabled());
    await field.fill(String(hz));
    assert.ok(await button(begin).isDisabled());
    await live.getByLabel("I understand", {exact: false}).check();
    await refuse(begin, "listen.logAudio");
    await press(begin);
    await dialog.waitFor();
    assert.match(await dialog.innerText(), new RegExp(hz + " Hz"));
    assert.equal(await page.locator(":focus").innerText(), "Cancel");
    await page.keyboard.press("Escape");
    await pane.getByText(/cancelled/i).waitFor();
    await press(list);
    await pane.getByText("No gap logs found.").waitFor();
    assert.ok(!calls.some(c => c.id === "listen.logAudio" && c.status === 200));
    await press(begin);
    await confirm();
    await pane.getByText(/Recording · .* Hz/).waitFor();
    await refuse(finish, "listen.finishLoggedAudio");
    for (let i = 0; i < blocks; i += 2) await send({input: "samples"});
    await press(finish);
    const saved = blocks * 480 + " samples saved";
    await settles(page, pane.getByText(new RegExp("Closed.*" + hz + "Hz_.*" + saved)));
    await refuse(list, "listen.audioGaps");
    await press(list);
    await pane.getByText(/Sample offsets/).waitFor();
    const success = id => calls.findLast(c => c.id === id && c.status === 200);
    const started = success("listen.logAudio"), stopped = success("listen.finishLoggedAudio");
    const logged = success("listen.audioGaps").result.logs[0];
    assert.equal(started.request.freq_hz, hz);
    assert.equal(started.request.runId, logged.runId);
    assert.equal(stopped.request.record, logged.record);
    assert.equal(logged.saved, blocks * 480);
    assert.ok(await button(finish).isDisabled());
    assert.deepEqual(errors, []);
    await page.close();
  });
}
