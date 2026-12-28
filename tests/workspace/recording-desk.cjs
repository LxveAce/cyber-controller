"use strict";

const assert = require("node:assert/strict");
const { deskClient, settles: settled } = require("./desk-client.cjs");

async function mount(t, hz, options = {}) {
  const { first: { html, assets }, send, page } =
    await deskClient(t, "tests.workspace.test_parity_audio_recording");
  await page.clock.install({ time: 1799999900000 });
  await page.clock.pauseAt(1800000000000);
  page.setDefaultTimeout(8000);
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  let stale;
  await page.addInitScript(() => {
    window.audioStarts = 0;
    window.AudioContext = class {
      constructor() { window.audioStarts++; }
      state = "running";
      currentTime = 0;
      createGain() { return { gain: {}, connect() {} }; }
      createBuffer(_, n) { return { duration: n / 24000, getChannelData: () => new Float32Array(n) }; }
      createBufferSource() { return { connect() {}, start() {} }; }
      close() {}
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
    if (path.startsWith("/api/sdr/listen/")) {
      if (options.interrupt) return route.abort();
      const { pcm, ...reply } = await send({ path: path + url.search });
      return route.fulfill({ ...reply, body: Buffer.from(pcm, "base64") });
    }
    if (["/api/work/commands", "/api/work/describe?page=listen"].includes(path)) {
      return route.fulfill(await send({ path, headers: request.headers() }));
    }
    if (path !== "/api/work/invoke") return route.abort();
    const json = request.postDataJSON();
    if (!json.id.startsWith("listen.")) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const meant = json.id === stale;
    if (meant) {
      json.request.runId = "0".repeat(32);
      stale = null;
    }
    if (json.id === "listen.retune" && options.stale && headers["x-workspace-decision"]) {
      json.revision = -1;
    }
    if (json.id === "listen.logAudio" ||
        (json.id === "listen.watch" && calls.some(c => c.id === "listen.start" && c.status === 200) &&
          !calls.some(call => call.result?.changes?.targets.length))) {
      await send({ input: "fresh" });
    }
    const reply = await send({ path, method: request.method(), headers, json });
    calls.push({ ...json, meant, status: reply.status, result: reply.json.result });
    if (json.id === "listen.retune" && reply.status === 200 && options.lose) return route.abort();
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const live = page.getByRole("region", { name: "Live listening" });
  await live.getByText("Receiver available.", { exact: true }).waitFor();
  if (options.gate) await live.getByRole("combobox", { name: "Mode", exact: true }).selectOption("am");
  await live.getByLabel("Frequency (Hz)").fill(String(hz));
  await live.getByLabel("I understand", { exact: false }).check();
  const dialog = page.getByRole("dialog");
  const confirm = () => dialog.getByRole("button", { name: "Confirm" }).press("Enter");
  await live.getByRole("button", { name: "Start receiver · WRITES" }).click();
  await confirm();

  const pane = page.getByRole("region", { name: "Audio recording", exact: true });
  const button = name => pane.getByRole("button", { name, exact: true });
  async function press(name) {
    const enabled = button(name).and(page.locator(":enabled"));
    await enabled.waitFor();
    await enabled.press("Enter");
  }
  async function succeed(id, name) {
    const asked = page.waitForRequest(request => request.url().endsWith("/api/work/invoke") &&
      request.postDataJSON().id === "listen." + id);
    await press(name);
    assert.equal((await (await asked).response()).status(), 200);
  }
  const line = text => pane.getByRole("status").filter({ hasText: text });
  const see = text => line(text).waitFor();
  const settles = text => settled(page, line(text));
  async function refuse(id, name) {
    stale = "listen." + id;
    await press(name);
    await see("Refused");
    assert.equal(calls.findLast(c => c.id === "listen." + id).status, 409);
  }
  await see(String(hz));
  await settled(page, live.getByRole("status").filter({ hasText: "Receiving " + hz + " Hz." }));
  const field = live.getByLabel("Frequency (Hz)");
  await field.fill(String(hz + 100000));
  assert.ok(await button(begin).isDisabled());
  await field.fill(String(hz));
  assert.ok(await button(begin).isDisabled());
  await live.getByLabel("I understand", { exact: false }).check();
  return { live, field, page, pane, calls, errors, send, see, settles, dialog, press, succeed, button, confirm, refuse };
}

const begin = "Start recording · WRITES";

module.exports = { mount };
