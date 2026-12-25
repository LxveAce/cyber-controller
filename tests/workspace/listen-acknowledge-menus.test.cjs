"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

const hint = "Choose a receiver and frequency in Listen and acknowledge its notice.";
const HZ = 99500000;

async function mount(t) {
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_audio_recording"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(app, "close");
  let browser, page;
  // The page asks the receiver for its state until it closes. A request in flight gets its
  // reply before the client is told to end.
  t.after(async () => {
    try {
      if (page && !page.isClosed()) await page.unrouteAll({ behavior: "wait" });
      if (browser) await browser.close();
    } finally {
      app.stdin.end();
    }
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({ input: app.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop test client stopped");
    return JSON.parse(line.value);
  }
  const { html, assets } = await receive();
  let queue = Promise.resolve();
  function send(message) {
    queue = queue.then(() => {
      app.stdin.write(JSON.stringify(message) + "\n");
      return receive();
    });
    return queue;
  }

  browser = await chromium.launch({ channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"] });
  page = await browser.newPage({ serviceWorkers: "block" });
  // A receiver refresh supersedes pending workspace reviews. Advance it between commands.
  await page.clock.install({ time: 1799999900000 });
  await page.clock.pauseAt(1800000000000);
  page.setDefaultTimeout(8000);
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (path.startsWith("/api/sdr/listen/")) {
      const { pcm, ...reply } = await send({ path: path + url.search });
      return route.fulfill({ ...reply, body: Buffer.from(pcm, "base64") });
    }
    if (path === "/api/work/commands") return route.fulfill(await send({ path }));
    if (path !== "/api/work/invoke") return route.abort();
    const json = request.postDataJSON();
    if (!json.id.startsWith("listen.")) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const reply = await send({ path, method: request.method(), headers, json });
    calls.push({ ...json, status: reply.status, result: reply.json.result });
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const live = page.getByRole("region", { name: "Live listening" });
  await live.getByText("Receiver available.", { exact: true }).waitFor();
  const notice = live.getByLabel("I understand", { exact: false });
  const field = live.getByLabel("Frequency (Hz)");
  await field.fill(String(HZ));
  const sent = id => calls.filter(call => call.id === id);
  const confirm = () => page.getByRole("dialog").getByRole("button", { name: "Confirm" }).press("Enter");

  async function palette(id) {
    await page.locator(".palette-trigger").click();
    await page.locator(".ws-palette input").fill(id);
    return page.locator(".palette-option[aria-selected=true]");
  }

  async function menu(name) {
    await page.keyboard.press("F10");
    for (const label of ["Run", "Capture", "Listen"]) {
      await page.getByRole("menuitem", { name: label, exact: true }).focus();
      await page.keyboard.press("Enter");
    }
    return page.getByRole("menuitem", { name }).first();
  }

  async function withheld(id, name) {
    const choice = await palette(id);
    assert.match(await choice.innerText(), new RegExp(hint.replace(/\./g, "\\.")));
    assert.ok(await choice.isDisabled());
    await page.locator(".ws-palette input").press("Enter");
    await page.keyboard.press("Escape");
    const item = await menu(name);
    assert.equal(await item.getAttribute("aria-description"), hint);
    assert.ok(await item.isDisabled());
    await item.click({ force: true });
    await page.keyboard.press("Escape");
    assert.deepEqual(sent(id), []);
  }

  async function runs(id, name, from) {
    const before = sent(id).length;
    if (from === "palette") {
      const choice = await palette(id);
      assert.doesNotMatch(await choice.innerText(), /acknowledge its notice/);
      await page.locator(".ws-palette input").press("Enter");
    } else {
      const item = await menu(name);
      assert.notEqual(await item.getAttribute("aria-description"), hint);
      await item.press("Enter");
    }
    await confirm();
    for (let i = 0; i < 50 && !sent(id).slice(before).some(c => c.status === 200); i++) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    assert.ok(sent(id).slice(before).some(c => c.status === 200), id + " from " + from);
  }

  return { page, live, notice, field, errors, calls, sent, withheld, runs, send };
}

for (const from of ["menu", "palette"]) {
  test("Start from the " + from + " waits for the notice, then runs", async t => {
    const { notice, errors, withheld, runs } = await mount(t);
    await withheld("listen.start", /^Start receiver/);
    await notice.check();
    await runs("listen.start", /^Start receiver/, from);
    assert.deepEqual(errors, []);
  });
}

test("Tune and Start recording from the menu and the palette wait for the notice", async t => {
  const { page, live, notice, field, errors, withheld, runs, send } = await mount(t);
  await notice.check();
  await live.getByRole("button", { name: "Start receiver · WRITES" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Confirm" }).press("Enter");
  const pane = page.getByRole("region", { name: "Audio recording", exact: true });
  await pane.getByRole("status").filter({ hasText: String(HZ) }).waitFor();

  await field.fill(String(HZ + 100000));
  assert.ok(!await notice.isChecked());
  await withheld("listen.retune", /^Tune/);
  await withheld("listen.beginAudio", /^Start recording/);
  await field.fill(String(HZ));
  await notice.check();
  for (const from of ["menu", "palette"]) {
    await send({ input: "samples" });
    await runs("listen.beginAudio", /^Start recording/, from);
    await pane.getByRole("button", { name: "Finish recording", exact: true }).click();
    await pane.getByRole("status").filter({ hasText: "Closed" }).waitFor();
  }
  for (const [from, hz] of [["menu", HZ + 100000], ["palette", HZ + 200000]]) {
    await field.fill(String(hz));
    await notice.check();
    await runs("listen.retune", /^Tune/, from);
  }
  assert.deepEqual(errors, []);
});
