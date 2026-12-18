"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/devices/receivers";
const invoke = "/api/work/invoke";
const saved = "Read saved inputs";
const refresh = "Refresh Wi-Fi hardware";
const compare = "Compare lap groups";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_host_inputs"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1024, height: 768}});
  const errors = [];
  const calls = [];
  let stage = "normal";
  let held;
  t.after(async () => {
    held?.release();
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", invoke].includes(path))) return route.abort();
    const body = request.postData();
    const event = path === invoke && JSON.parse(body);
    if (event && !event.id.startsWith("receivers.inputs.")) return route.abort();
    app.stdin.write(JSON.stringify({path, headers: request.headers(), body, stage}) + "\n");
    const line = await replies.next();
    assert.ok(!line.done, "Desktop closed before answering");
    const reply = JSON.parse(line.value);
    if (event) {
      calls.push({...event, ...JSON.parse(reply.body), status: reply.status});
      if (held) await held.wait;
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Host Wi-Fi and saved laps"});
  const button = name => panel.getByRole("button", {name, exact: true});
  await button(saved).waitFor();

  async function run(label, input = "normal", status = 200) {
    stage = input;
    const before = calls.length;
    const reply = page.waitForResponse(origin + invoke);
    await button(label).press("Enter");
    await reply;
    await panel.locator("button").filter({hasText: label}).waitFor();
    assert.equal(calls.length, before + 1);
    const call = calls.at(-1);
    assert.equal(call.status, status);
    if (status === 200) {
      assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), call.result);
    } else {
      assert.ok(call.refused);
      assert.match(await panel.getByRole("status").textContent(), /Refused/);
    }
    return call;
  }

  async function cancel(label, input, key) {
    stage = input;
    let release;
    const wait = new Promise(resolve => { release = resolve; });
    held = {release, wait};
    const submitted = page.waitForRequest(origin + invoke);
    const response = page.waitForResponse(origin + invoke);
    await button(label).click();
    await submitted;
    const stop = button("Cancel wait");
    if (key) await stop.press(key);
    else await stop.click();
    release();
    await (await response).finished();
    held = null;
    assert.equal(calls.at(-1).status, 200);
    assert.match(await panel.getByRole("status").textContent(), /Wait cancelled/);
  }
  return {page, panel, run, cancel, button};
}

test("Host Wi-Fi shows recorded and refreshed evidence, filters USB and refuses expired reads", async t => {
  const {panel, button, run, cancel} = await mount(t);
  const filter = panel.getByLabel("Show adapters");
  const first = await run(saved);
  assert.equal(first.request.usbOnly, false);
  assert.match(await panel.innerText(), /No inventory/);
  const all = await run(refresh);
  assert.equal(all.request.usbOnly, false);
  assert.equal(all.result.inventory.total, 2);
  assert.match(await panel.innerText(), /Hardware refresh.*2 shown of 2/s);
  assert.match(await panel.innerText(), /wifi1.*Enabled bands 2.4 \/ 5 GHz/s);
  assert.match(await panel.innerText(), /wifi0.*Supported bands unknown.*radio is off/s);
  assert.ok(await button(refresh).evaluate(node => document.activeElement === node));
  await filter.press("ArrowDown");
  const cached = await run(saved);
  assert.equal(cached.request.usbOnly, true);
  assert.equal(cached.result.inventory.checkedAt, all.result.inventory.checkedAt);
  assert.match(await panel.innerText(), /Saved inventory.*s old at read.*1 shown of 2/s);
  assert.doesNotMatch(await panel.innerText(), /wifi0/);
  await cancel(refresh, "empty", "Escape");
  assert.match(await panel.innerText(), /wifi1/);
  const missing = await run(refresh, "empty");
  assert.equal(missing.request.usbOnly, true);
  assert.match(await panel.innerText(), /0 shown of 0.*Check USB power/s);
  await cancel(saved, "normal");
  await run(saved, "expired", 409);
});

test("Hardware refresh refuses a stale document before discovery", async t => {
  const {run, panel} = await mount(t);
  await run(refresh, "expired", 409);
  assert.doesNotMatch(await panel.innerText(), /inventory refreshed/);
});

test("Saved groups show band samples, missing intervals and revised medians through the desktop", async t => {
  const {page, panel, run, cancel} = await mount(t);
  const {result} = await run(saved);
  assert.equal(result.laps.length, 4);
  assert.match(await panel.innerText(), /age unknown/);
  const groups = result.laps.slice().reverse().map(lap => panel.getByLabel("Group for " + lap.record, {exact: true}));
  await groups[0].press("ArrowDown");
  await groups[1].selectOption("a");
  await groups[2].selectOption("b");
  await groups[3].selectOption("b");
  const first = await run(compare);
  assert.equal(first.result.bands[0].a.interval.medianSeconds, 106);
  assert.match(await panel.innerText(), /Wi-Fi rows excluded · A 1 · B 0/);
  assert.match(await panel.innerText(), /2.4 GHz · 2 shared of 2/);
  assert.match(await panel.innerText(), /Median delay 6 s \(3 samples\).*Median interval 106 s \(1 sample\) · 1 missing/s);
  assert.match(await panel.innerText(), /Median interval unknown \(0 samples\) · 2 missing/);
  assert.match(await panel.innerText(), /5 GHz · 1 shared.*Median delay 7.5 s \(2 samples\)/s);
  assert.match(await panel.innerText(), /6 GHz · 0 shared.*Median delay unknown \(0 samples\)/s);
  await groups[1].selectOption("b");
  await groups[2].selectOption("a");
  await cancel(compare, "normal", "Escape");
  assert.doesNotMatch(await panel.innerText(), /Median delay/);
  const second = await run(compare);
  assert.notEqual(first.request.a, second.request.a);
  assert.notEqual(first.request.b, second.request.b);
  assert.equal(second.result.bands[0].a.delay.medianSeconds, 4.5);
  assert.match(await panel.innerText(), /Median delay 4.5 s \(4 samples\)/);
  await run(compare, "changed", 409);
  assert.match(await page.locator("#command-announcement").textContent(), /Saved laps changed/);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});
