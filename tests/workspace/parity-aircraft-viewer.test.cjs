"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Aircraft viewer in the signed-in shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_aircraft_viewer"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "close");
  t.after(async () => {
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const responses = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const home = "/work/scan/aircraft";
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.setDefaultTimeout(6000);
  const errors = [], requests = [];
  let change = "", hold;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname: path} = new URL(req.url());
    if (host !== origin || (![home, "/api/work/commands", "/api/work/invoke"].includes(path) &&
        !path.startsWith("/work/assets/"))) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-workspace-refresh", "x-csrf-token", "content-type"].includes(key)));
    const invoke = path === "/api/work/invoke";
    app.stdin.write(JSON.stringify({path, method: req.method(), headers, data: req.postData(),
      change: invoke ? change : ""}) + "\n");
    if (invoke) change = "";
    const response = await responses.next();
    assert.ok(!response.done);
    const reply = JSON.parse(response.value);
    if (invoke) {
      const event = req.postDataJSON();
      assert.equal(event.id, "aircraft.inspect");
      const output = JSON.parse(reply.body);
      requests.push({input: event.request, result: output.result, status: reply.status});
      if (hold) await hold();
    }
    await route.fulfill(reply);
  });

  const panel = page.getByRole("region", {name: "Aircraft evidence"});
  const button = name => panel.getByRole("button", {name, exact: true});
  const refresh = button("Refresh aircraft");
  const detach = button("Detach viewer");
  const source = panel.getByRole("combobox", {name: "Evidence", exact: true});
  const order = panel.getByRole("combobox", {name: "Order", exact: true});
  const contacts = panel.getByRole("listbox", {name: "Contacts"});
  const positions = panel.getByRole("listbox", {name: "Positions"});
  const status = panel.getByRole("status");
  const match = text => status.filter({hasText: text}).waitFor();
  const option = (list, name) => list.getByRole("option", {name});
  const active = list => list.locator('[aria-selected="true"]');
  const heading = text => panel.getByRole("heading", {name: text}).waitFor();
  const chart = panel.getByRole("img");
  const fact = label => panel.locator("dt").filter({hasText: new RegExp("^" + label + "$")})
    .locator("..").locator("dd").innerText();
  const latest = () => requests.at(-1).result;
  async function update(action = "") {
    change = action;
    await refresh.press("Enter");
    await match(/Shared with drive recorder|expired|refused/);
  }

  await page.goto(origin + home);
  await refresh.waitFor();
  assert.equal(await detach.isDisabled(), true);
  await update();
  assert.equal(latest().rows.length, 12);
  const sources = latest().sources;
  const saved = label => sources.find(s => s.label === label).key;

  await t.test("confirmed replies and independent overload counts", async () => {
    await source.selectOption(saved("Mode S"));
    await match(/Saved Mode S/);
    assert.match(await panel.innerText(), /Checked replies 2000 · Rejected 1 · Dropped 3/);
    assert.equal(await contacts.getByRole("option").count(), 3);
    assert.doesNotMatch(await contacts.innerText(), /40621D/);
    await option(contacts, /4840D6/).click();
    await heading(/KLM1023/);
    assert.equal(await fact("Emergency status"), "1");
    assert.equal(await fact("Squawk"), "1200");
    await contacts.press("End");
    await heading(/A05F21/);
    assert.equal(await fact("Magnetic heading"), "244.0°");
    assert.equal(await fact("Course"), "Unknown");
    assert.equal(await fact("Climb"), "-2304 ft/min");
  });

  await t.test("saved positions stay aligned with the trail through keyboard paging", async () => {
    await source.selectOption(saved("Track"));
    await match(/Saved track/);
    await contacts.press("Enter");
    await positions.waitFor();
    assert.match(await positions.innerText(), /0 s.*252 ft.*22\.\d+ km/s);
    const trail = latest().trail;
    const marker = () => chart.locator(".av-marker").getAttribute("data-time");
    assert.equal(await marker(), String(trail[252].time));
    await positions.press("PageDown");
    assert.equal(await marker(), String(trail[244].time));
    assert.match(await active(positions).innerText(), /244 ft/);
    await positions.press("ArrowDown");
    assert.equal(await marker(), String(trail[243].time));
    await positions.press("End");
    assert.equal(await marker(), String(trail[0].time));
    assert.match(await active(positions).innerText(), /\b0 ft/);
    await button("Previous").last().press("Enter");
    assert.equal(await marker(), String(trail[12].time));
    await button("Next").last().press("Enter");
    assert.equal(await marker(), String(trail[4].time));
    assert.match(await panel.innerText(), /Gaps 1/);
    assert.equal((await chart.locator(".av-path").getAttribute("d")).split("M").length, 3);
    assert.equal(await chart.locator("circle[r='144']").count(), 1);
    assert.equal(await fact("Magnetic heading"), "Unknown");
  });

  await t.test("contact selection follows the address through reordering and paging", async () => {
    await source.selectOption("current");
    await match(/Shared with drive recorder/);
    await contacts.press("Home");
    await heading(/ABC123/);
    assert.equal(await fact("Course"), "91.0°");
    assert.equal(await fact("Magnetic heading"), "0.0°");
    assert.equal(await fact("Ground speed"), "0.0 kt");
    assert.equal(await fact("Strongest signal"), "0.0 dBFS");
    assert.equal(await fact("Geometric altitude"), "Unknown");
    assert.equal(await fact("First heard"), new Date((latest().now - 330) * 1000).toISOString().replace("T", " "));
    assert.equal(await fact("Bearing"), "N");
    assert.equal(await chart.locator('path[transform$="rotate(0)"]').count(), 1);
    await update("reorder");
    assert.match(await contacts.getByRole("option").first().innerText(), /DELTA/);
    assert.match(await active(contacts).innerText(), /ABC123/);
    await order.selectOption("nearest");
    await match(/Shared with drive recorder/);
    assert.ok(requests.at(-1).input.nearest);
    assert.match(await active(contacts).innerText(), /ABC123/);
    await button("Previous").first().press("Enter");
    assert.equal(await active(contacts).count(), 0);
    await heading(/ABC123/);
    await button("Next").first().press("Enter");
    assert.match(await active(contacts).innerText(), /ABC123/);
    await order.selectOption("latest");
    await match(/Shared with drive recorder/);
    assert.equal(requests.at(-1).input.nearest, false);
    assert.match(await active(contacts).innerText(), /ABC123/);
  });

  await t.test("position expiry, missing receiver and contact expiry", async () => {
    await update("jump");
    assert.equal(latest().rejected, 1);
    assert.equal(latest().trail.length, 253);
    assert.match(await fact("Last position"), /^52\.20000/);
    await update("stale");
    assert.match(await panel.innerText(), /Stale position\. Current range/);
    assert.equal(await fact("Message age"), "0 s");
    assert.equal(await fact("Position age"), "73 s");
    assert.equal(await fact("Range"), "Unknown");
    assert.equal(await fact("Bearing"), "Unknown");
    await update("noFix");
    assert.match(await panel.innerText(), /No viewer fix\. Centered on last position/);
    const path = await chart.locator(".av-path").getAttribute("d");
    assert.equal(path.split("M").length, 3);
    assert.ok(path.split("L").length < 240);
    await update("expire");
    await match(/ABC123 expired/);
    assert.equal(await chart.count(), 0);
    assert.equal(await active(contacts).count(), 0);
  });

  await t.test("detach cancels pending reads and stale documents cannot refresh", async () => {
    let release, ready;
    const held = new Promise(resolve => { ready = resolve; });
    hold = () => new Promise(resolve => { release = resolve; ready(); });
    await refresh.click();
    await held;
    await detach.press("Enter");
    await match(/Viewer detached/);
    const returned = page.waitForResponse(r => r.url().endsWith("/api/work/invoke"));
    hold = null;
    release();
    await returned;
    assert.equal(await contacts.count(), 0);
    await update("revision");
    await match(/refused/);
    assert.equal(requests.at(-1).status, 409);
    assert.equal(await chart.count(), 0);
    assert.equal(await contacts.count(), 0);
    await page.evaluate(() => window.workspace.destroy());
    assert.equal(await panel.count(), 0);
    assert.deepEqual(errors, []);
  });
});
