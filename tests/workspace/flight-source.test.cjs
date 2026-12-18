"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Aircraft reception in the signed-in shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_flight_source"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const closed = once(app, "close");
  t.after(async () => {
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const home = "/work/scan/aircraft";
  const invoke = "/api/work/invoke";
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.setDefaultTimeout(8000);
  const errors = [], calls = [];
  let input = "", stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname: path} = new URL(req.url());
    if (host !== origin || (![home, "/api/work/commands", invoke].includes(path) &&
        !path.startsWith("/work/assets/"))) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const message = {method: req.method(), path, headers};
    if (path === invoke) {
      message.json = req.postDataJSON();
      message.input = input;
      input = "";
      if (stale) {
        const data = message.json.request;
        if (data.viewer) data.viewer = "expired";
        else if (data.drive) data.drive = "expired";
        else message.json.revision = -1;
        stale = false;
      }
    }
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await lines.next();
    assert.ok(!reply.done);
    const response = JSON.parse(reply.value);
    if (path === invoke) calls.push({...message.json, code: response.status,
      result: JSON.parse(response.body).result});
    await route.fulfill(response);
  });

  const panel = page.getByRole("region", {name: "Aircraft reception", exact: true});
  const button = name => panel.getByRole("button", {name, exact: true});
  const status = panel.getByRole("status", {name: "Reception status"});
  const source = panel.getByRole("combobox", {name: "Viewer source"});
  const address = panel.getByRole("combobox", {name: "Aircraft address"});
  const refresh = "Refresh reception", start = "Start viewer", close = "Close viewer";
  const join = "Join Drive", stop = "Stop Drive locally";
  const latest = () => calls.at(-1).result;

  async function act(action, expected, change = "") {
    input = change;
    const reply = page.waitForResponse(r => r.url() === origin + invoke);
    if (typeof action === "string") await button(action).press("Enter");
    else await action();
    await reply;
    await status.filter({hasText: expected}).waitFor();
    await button(refresh).and(page.locator(":enabled")).waitFor();
  }

  async function refuse(action) {
    stale = true;
    await act(action, /refused/);
    assert.equal(calls.at(-1).code, 409);
  }

  await page.goto(origin + home);
  await button(refresh).waitFor();
  assert.equal(calls.length, 0);
  assert.ok(await button(close).isDisabled());
  await refuse(start);
  await act(refresh, /No listener/);

  await t.test("local feed, changing aircraft and rejected stale selection", async () => {
    await source.selectOption("external");
    await act(start, /Viewer only/);
    assert.equal(calls.at(-1).request.source, "external");
    await act(refresh, /Local feed/);
    assert.equal(latest().state, "system");
    assert.equal(latest().contacts.length, 2);
    await act(() => address.selectOption("ABC123"), /Local feed/);
    assert.equal(latest().summary.flight, "TEST");
    assert.match(await panel.innerText(), /11\.12 km/);
    await act(() => address.selectOption("DEF456"), /Local feed/);
    assert.match(await panel.innerText(), /DEF456 · OTHER/);
    assert.match(await panel.innerText(), /Unknown/);
    await refuse(() => address.selectOption("ABC123"));
    await act(refresh, /Local feed/);
    await refuse(close);
    await act(refresh, /Viewer only/);
    await act(close, /No listener/);
  });

  await t.test("stale input falls back to a real decoder path", async () => {
    await source.selectOption("auto");
    await act(start, /Viewer only/, "stale");
    await act(refresh, /Receiver fallback.*stale/);
    assert.match(await status.innerText(), /RTL-SDR · rtl_adsb/);
    assert.match(await panel.innerText(), /4840D6 · KLM1023/);
    await act(close, /No listener/);
    await source.selectOption("file");
    await refuse(start);
    await act(start, /Viewer only/);
    await act(refresh, /No fresh aircraft feed.*retry after 4 s/);
    await act(close, /No listener/);
    assert.equal(latest().retry, null);
  });

  await t.test("cancelling a retry leaves the other receiver owner alone", async () => {
    await source.selectOption("auto");
    await act(start, /Viewer only/, "busy");
    await act(refresh, /Receiver conflict.*retry after 10 s/);
    assert.equal(latest().state, "busy");
    await act(close, /No listener/);
    await act(refresh, /No listener/, "release");
    assert.equal(latest().state, "off");
  });

  await t.test("close the shared viewer and record later observations", async () => {
    await act(refresh, /No listener/, "fresh");
    await act(refresh, /Drive only/, "drive");
    assert.ok(await button(start).isDisabled());
    await refuse(join);
    await act(refresh, /Drive only/);
    const drive = latest().drive;
    await act(join, /Viewer and Drive/);
    assert.equal(latest().drive, drive);
    await act(close, /Drive only/);
    await act(() => address.selectOption("ABC123"), /Drive only/, "reports");
    assert.equal(latest().drive, drive);
    assert.equal(latest().summary.placements, 4);
    const visible = await panel.innerText();
    assert.match(visible, /Strongest signal\s+0\.0 dBFS/);
    assert.match(visible, /Weakest signal\s+-21\.0 dBFS/);
    assert.match(visible, /Nearest accepted point\s+0\.00 km · 52\.00000/);
    assert.match(visible, /Farthest accepted point\s+22\.24 km · 52\.20000/);
    await refuse(stop);
    await act(refresh, /Drive only/);
    await act(stop, /Drive saved locally.*No listener/);
  });

  await t.test("stopping Drive separately leaves the viewer listening", async () => {
    await act(refresh, /Drive only/, "drive");
    await act(join, /Viewer and Drive/);
    const viewer = latest().viewer;
    await act(stop, /Drive saved locally.*Viewer only/);
    assert.equal(latest().viewer, viewer);
    await act(close, /No listener/);
  });

  for (const key of ["reception", "listen", "share", "detachViewer", "endDrive"]) {
    const commands = calls.filter(call => call.id === "aircraft." + key);
    const requests = commands.filter(call => call.code === 200).map(c => JSON.stringify(c.request));
    assert.ok(new Set(requests).size >= 2, key);
    assert.ok(commands.some(call => call.code === 409), key);
  }
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  assert.deepEqual(errors, []);
});
