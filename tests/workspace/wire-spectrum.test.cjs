"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/scan/spectrum";
const invoke = "/api/work/invoke";
const commands = "/api/work/commands";
const center = 100000000;

test("Spectrum reopens sweeps and measures changed tones across a sample gap offline", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_spectrum"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "close");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(8000);
  const errors = [], posts = [];
  page.on("pageerror", error => errors.push(error.message));
  let registry, queue = Promise.resolve(), deny = false;
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname: path} = new URL(req.url());
    if (host !== origin || !([home, commands, invoke].includes(path) ||
        path.startsWith("/work/assets/"))) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    if (deny) headers["x-csrf-token"] = "invalid";
    const request = {path, method: req.method(), headers};
    if (path === invoke) request.json = req.postDataJSON();
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(request) + "\n");
      const line = await replies.next();
      assert.ok(!line.done, "desktop closed before answering");
      const reply = JSON.parse(line.value);
      if (path === commands) registry = JSON.parse(reply.body);
      if (path === invoke) posts.push({event: request.json, code: reply.status, body: JSON.parse(reply.body)});
      await route.fulfill(reply);
    });
    await queue;
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Saved spectrum analysis"});
  const live = page.locator("#document .spectrum");
  const button = label => panel.getByRole("button", {name: label, exact: true});
  const raw = page.locator("#work-raw");
  const boot = await page.evaluate(() => JSON.parse(document.getElementById("workspace-config").textContent)[0]);
  await live.getByText("No sweep running.").waitFor();
  await panel.waitFor();
  assert.ok(await button("Rank peaks").isDisabled());
  assert.ok(await button("Measure reference").isDisabled());
  await page.locator("#document .ws-raw-toggle").click();

  async function read(control, command, code = 200) {
    const count = posts.length;
    const answer = page.waitForResponse(r => r.url() === origin + invoke);
    await control.click();
    assert.equal((await answer).status(), code);
    assert.equal(posts.length, count + 1);
    const {event, body} = posts.at(-1);
    assert.equal(event.id, "spectrum." + command);
    assert.equal(event.registryRevision, registry.revision);
    assert.equal(event.documentId, boot.documentId);
    if (code !== 200) {
      await panel.getByRole("status").filter({hasText: /Refused/}).waitFor();
      return;
    }
    assert.equal(event.revision, boot.revision);
    await page.waitForFunction(result => {
      const text = document.querySelector("#work-raw").textContent;
      return text && JSON.stringify(JSON.parse(text)) === JSON.stringify(result);
    }, body.result);
    assert.deepEqual(JSON.parse(await raw.textContent()), body.result);
    assert.ok(await raw.isVisible());
    assert.doesNotMatch(await raw.textContent(), /private|sigmf-data|sigmf-meta/);
    return body.result;
  }

  const saved = name => live.getByRole("button", {name, exact: true});
  const picker = live.getByLabel("Saved snapshot");
  await read(saved("Saved sweeps"), "library");
  async function rank(name, slot) {
    await picker.selectOption(name);
    const sweep = await read(saved("Open " + slot), "snapshot");
    assert.equal(sweep.id, name);
    assert.equal(sweep.peaks.length, name === "full" || name === "other" ? 1 : 0);
    const data = await read(button("Rank peaks"), "rank");
    assert.equal(data.id, name);
    return data;
  }
  const hole = await rank("hole", "A");
  assert.equal(hole.withheld, 1);
  await panel.getByText(/Incomplete sweep.*20 Hz uncovered.*1 bin withheld/).waitFor();
  assert.equal((await rank("empty", "B")).quality, "missing");
  await panel.getByText(/No measurement.*0 bins/).waitFor();
  await rank("other", "B");
  const full = await rank("full", "A");
  await live.getByText(/B minus A · 90 Hz · -40.0 dB/).waitFor();
  assert.deepEqual(full.peaks.map(p => p.freq_hz), [105, 125, 195, 185, 175, 165, 155, 145]);
  await panel.getByText("8. 145 Hz · -56 dB", {exact: true}).waitFor();
  await panel.getByText("10 Hz bin · ±2.887 Hz", {exact: true}).first().waitFor();

  const list = button("List IQ recordings"), measure = button("Measure reference");
  const first = await read(list, "recordings");
  assert.equal(first.recordings.length, 3);
  await panel.getByText(/3 IQ recordings · 1 unavailable/).waitFor();
  const second = await read(list, "recordings");
  assert.equal(second.recordings.length, 4);
  await panel.getByText(/4 IQ recordings/).waitFor();
  const iq = panel.getByRole("combobox");
  const reference = panel.getByRole("spinbutton");
  async function analyze(index, hz) {
    await iq.selectOption(second.recordings[index].record);
    await reference.fill(String(hz));
    const data = await read(measure, "reference");
    assert.equal(data.referenceHz, hz);
    assert.equal(data.record, second.recordings[index].record);
    return data;
  }
  const a = await analyze(0, center);
  await panel.getByText(/100000030 Hz · error 30 Hz/).waitFor();
  const b = await analyze(1, center + 30);
  assert.notDeepEqual(a.average.power_db, b.average.power_db);
  await panel.getByText(/100000060 Hz · error 30 Hz/).waitFor();
  const partial = await analyze(3, center);
  assert.equal(partial.average, null);
  await panel.getByText(/No measurement. No complete frame/).waitFor();
  assert.equal(await panel.getByRole("img").count(), 0);
  const c = await analyze(2, center);
  assert.ok(b.average.power_db[515] > -4 && c.average.power_db[515] < -100);
  assert.equal(c.average.peak.bin_index, 521);
  assert.equal(c.average.segment, 1);
  assert.equal(c.dropped, 1);
  assert.equal(c.withheldSamples, 2048);
  await panel.getByText(/37 missing samples.*Averaging reset/).waitFor();
  await panel.getByText(/100000090 Hz · error 90 Hz.*standard uncertainty ±2\.887/).waitFor();
  await panel.getByText(/1024 bins · 10 Hz per bin/).waitFor();
  await panel.getByRole("img", {name: /Averaged bin power/}).waitFor();
  await page.locator("#document .ws-raw-toggle").click();
  await panel.scrollIntoViewIfNeeded();
  if (process.env.WIRE_SPECTRUM_PROOF) await page.screenshot({path: process.env.WIRE_SPECTRUM_PROOF});

  deny = true;
  for (const [control, action] of [[button("Rank peaks"), "rank"], [list, "recordings"], [measure, "reference"]]) {
    await read(control, action, 403);
  }
  deny = false;
  await page.evaluate(boot => window.workspace.update({
    documentId: boot.documentId, revision: boot.revision + 1
  }), boot);
  assert.ok(await measure.isDisabled());
  assert.ok(await button("Rank peaks").isDisabled());
  await read(list, "recordings", 409);
  await panel.getByText(/selection changed/).waitFor();
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  assert.deepEqual(errors, []);
});
