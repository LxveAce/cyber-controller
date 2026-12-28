"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

const origin = "https://workspace.invalid";
const listen = "/work/capture/listen";
const spectrum = "/work/scan/spectrum";

async function workspace(t, home) {
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_listen_proof", home],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(server, "close");
  const lines = createInterface({ input: server.stdout });
  const pending = new Map();
  let serial = 0;
  function send(message) {
    const key = ++serial;
    return new Promise((resolve, reject) => {
      pending.set(key, { resolve, reject });
      server.stdin.write(JSON.stringify({ key, ...message }) + "\n");
    });
  }
  lines.on("close", () => {
    for (const item of pending.values()) item.reject(new Error("Workspace client closed"));
  });
  const errors = [], calls = [];
  let browser;
  t.after(async () => {
    await browser?.close();
    server.stdin.end();
    assert.equal((await closed)[0], 0);
    assert.deepEqual(errors, []);
  });
  const [first] = await Promise.race([once(lines, "line"), closed.then(() => {
    throw new Error("Workspace client failed to start");
  })]);
  const { html, assets } = JSON.parse(first);
  lines.on("line", line => {
    const { key, ...reply } = JSON.parse(line);
    pending.get(key).resolve(reply);
    pending.delete(key);
  });
  browser = await chromium.launch({ channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"] });
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce" });
  page.setDefaultTimeout(10000);
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname === "/api/work/describe" ? url.pathname + url.search : url.pathname;
    if (url.origin !== origin) return route.abort();
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (["/api/work/commands", "/api/work/describe?page=listen"].includes(path)) return route.fulfill(await send({ path }));
    if (/^\/api\/sdr\/listen\/[a-f0-9]{32}\/pcm$/.test(path)) {
      const { pcm, ...reply } = await send({ path: path + url.search });
      return route.fulfill({ ...reply, body: Buffer.from(pcm, "base64") });
    }
    if (path !== "/api/work/invoke") return route.abort();
    const event = request.postDataJSON();
    if (!event.id.startsWith(home === listen ? "listen." : "spectrum.")) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const reply = await send({ path, event, headers });
    calls.push({ id: event.id, request: event.request, status: reply.status });
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const panel = home === listen ? page.getByRole("region", { name: "Live listening" }) :
    page.locator("#document .spectrum").filter({
      has: page.getByRole("button", { name: "Start sweep · WRITES", exact: true })
    });
  const button = name => panel.getByRole("button", { name, exact: true });
  const number = name => panel.getByRole("spinbutton", { name, exact: true });
  const dialog = page.locator("dialog[open]").filter({
    has: page.getByRole("heading", { name: home === listen ? "Start receiver" : "Start sweep" })
  });
  async function review(action = "Confirm", claim = false) {
    await button(home === listen ? "Start receiver · WRITES" : "Start sweep · WRITES").click();
    await dialog.waitFor();
    if (claim) await send({ claim: true });
    await dialog.getByRole("button", { name: action, exact: true }).click();
    if (claim) {
      await panel.getByText(/The receiver is in use\./).waitFor();
      await send({ claim: false });
    }
  }
  const notice = panel.getByRole("checkbox", {
    name: /Check local restrictions before listening, recording or sharing radio audio/
  });
  if (home === listen) await panel.getByText("Receiver available.", { exact: true }).waitFor();
  else await panel.getByText("No sweep running.", { exact: true }).waitFor();
  return { panel, notice, button, number, review, calls };
}

test("Listen requires the notice, respects another owner and plays reviewed audio", async t => {
  const { panel, notice, button, number, review, calls } = await workspace(t, listen);
  const start = button("Start receiver · WRITES");
  assert.ok(await notice.isVisible());
  assert.ok(!await notice.isChecked() && await start.isDisabled());
  await panel.getByRole("combobox", { name: "Mode", exact: true }).selectOption("am");
  await number("Frequency (Hz)").fill("99100000");
  assert.equal(await start.getAttribute("title"), "Acknowledge the notice first.");
  await notice.check();
  await review("Cancel");
  await notice.check();
  await review("Confirm", true);
  await notice.check();
  await review();
  await panel.getByText(/AM signal \d+% · Gate open/).waitFor();
  await panel.getByText(/am · Receiving 99100000 Hz\./).waitFor();
  await button("Stop receiver").click();
  await panel.getByText(/Receiver released\./).waitFor();
  const starts = calls.filter(call => call.id === "listen.start");
  assert.deepEqual(starts.map(call => call.status), [428, 428, 409, 428, 200]);
  assert.ok(starts.every(({ request }) => request.notice.startsWith("Check local restrictions") &&
    request.acknowledgedHz === 99100000 && request.acknowledgedMode === "am" &&
    request.mode === "am" && request.freq_hz === 99100000 && !("acknowledged" in request)));
});

test("Changing the listening request requires fresh acknowledgement", async t => {
  const { panel, notice, button, number, review, calls } = await workspace(t, listen);
  const start = button("Start receiver · WRITES");
  await notice.check();
  await number("Frequency (Hz)").fill("100100000");
  const afterFrequency = await notice.isChecked();
  await notice.check();
  await panel.getByRole("combobox", { name: "Mode", exact: true }).selectOption("nfm");
  const afterMode = await notice.isChecked();
  const canStart = await start.isEnabled();
  if (canStart) await review("Cancel");
  assert.deepEqual({
    afterFrequency, afterMode, canStart,
    reviews: calls.filter(call => call.id === "listen.start")
  }, { afterFrequency: false, afterMode: false, canStart: false, reviews: [] });
});

test("Spectrum rechecks ownership, cancels the selected sweep and measures a new band", async t => {
  const { panel, button, number, review, calls } = await workspace(t, spectrum);
  await button("Find receivers").click();
  const receiver = panel.getByRole("combobox", { name: "Receiver", exact: true });
  await receiver.selectOption({ index: 0 });
  const rtl = await receiver.inputValue();
  assert.match(rtl, /^RTL-SDR /);
  await number("From (Hz)").fill("99000000");
  await number("To (Hz)").fill("100000000");
  await number("Timeout (s)").fill("9");
  assert.ok(await button("Start sweep · WRITES").isDisabled());
  await number("Timeout (s)").fill("8");
  await review("Confirm", true);
  await review();
  await panel.getByText("Measuring on " + rtl, { exact: true }).waitFor();
  const job = await panel.getByRole("combobox", { name: "Running sweep" }).inputValue();
  assert.ok(job);
  await button("Stop sweep").click();
  await panel.getByText("Incomplete sweep. failed", { exact: true }).waitFor();
  assert.deepEqual(calls.filter(call => call.id === "spectrum.halt"),
    [{ id: "spectrum.halt", request: { job }, status: 200 }]);
  await receiver.selectOption({ index: 1 });
  const hack = await receiver.inputValue();
  assert.match(hack, /^HackRF /);
  await number("From (Hz)").fill("104000000");
  await number("To (Hz)").fill("106000000");
  await number("Bin (Hz)").fill("250000");
  await number("Timeout (s)").fill("3");
  await review();
  await panel.getByText("Sweep complete. Snapshot saved.", { exact: true }).waitFor();
  await panel.getByRole("heading", { name: /Latest · HackRF .*104000000 to 106000000 Hz/ }).waitFor();
  await panel.getByText("Peak 104125000 Hz · -15.5 dB", { exact: true }).waitFor();
  const measures = calls.filter(call => call.id === "spectrum.measure");
  assert.deepEqual(measures.map(call => call.status), [428, 409, 428, 200, 428, 200]);
  assert.deepEqual(measures.at(-1).request, { receiver: hack, start_hz: 104000000,
    stop_hz: 106000000, bin_hz: 250000, seconds: 3 });
});
