"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {test} = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const path = "/work/settings/preferences";
const state = "/api/work/state";

test("Preferences links to Appearance and keeps local text size without a second profile writer", async t => {
  assert.ok(process.env.CC_ISO_HOME, "Needs an isolated home");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_preferences"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "exit");
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  let queue = Promise.resolve();
  function request(item) {
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(item) + "\n");
      const line = await lines.next();
      assert.ok(!line.done, "Flask test client stopped");
      return JSON.parse(line.value);
    });
    return queue;
  }

  const errors = [];
  async function open(profile, remote = false, equipment = false) {
    const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 1060}});
    page.setDefaultTimeout(10000);
    const posts = [];
    const storage = [];
    const opened = [];
    const safety = [];
    page.on("pageerror", error => errors.push(error.message));
    await require("./workspace-route.cjs")(page, origin, async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
          [path, "/work/settings/appearance", "/api/work/development", "/api/work/commands", "/api/work/invoke", "/api/work/describe"].includes(url.pathname))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
        ["content-type", "x-csrf-token"].includes(name) || name.startsWith("x-workspace-")));
      const sent = {confirmed: headers["x-workspace-confirm"]};
      if (req.method() === "POST") {
        const event = sent.event = req.postDataJSON();
        const log = event.id === "safety.read" ? safety : event.id === "preferences.bleStorage" ? storage :
          ["machine.read", "uploadKeys.read"].includes(event.id) ? opened : posts;
        log.push(sent);
      }
      const reply = await request({profile, path: url.pathname + url.search, method: req.method(),
        environ_overrides: remote ? {REMOTE_ADDR: "192.0.2.1"} : {},
        data: req.postData(), headers});
      if (sent.event) {
        assert.ok(headers["x-csrf-token"]);
        Object.assign(sent, {status: reply.status, body: JSON.parse(reply.body)});
      }
      await route.fulfill(reply);
    });
    await page.goto(origin + path + (equipment ? "?pane=equipment" : ""));
    const panel = page.getByRole("region", {name: "Display preferences", exact: true});
    const link = panel.getByRole("link", {name: "Choose theme and row density in Appearance"});
    await link.waitFor();
    assert.equal(await link.getAttribute("href"), "/work/settings/appearance");
    assert.equal(await panel.getByRole("button").count(), 0);
    assert.equal(await panel.getByLabel("Theme", {exact: true}).count(), 0);
    assert.deepEqual(posts, []);
    const readOnce = () => {
      assert.deepEqual(opened.map(p => [p.event.id, p.event.request, p.status, p.confirmed]).sort(),
        (remote ? ["machine.read"] : ["machine.read", "uploadKeys.read"]).map(id => [id, {}, 200, undefined]));
      assert.deepEqual(storage.map(p => [p.status, p.confirmed]), remote ? [] : [[200, undefined]]);
    };
    if (!equipment) {
      const size = panel.getByLabel("Text size");
      assert.equal(await size.isDisabled(), remote);
      if (!remote) {
        await size.selectOption("largest");
        assert.equal(await page.locator("body").getAttribute("data-text-size"), "largest");
        assert.equal(JSON.parse((await request({profile, path: state})).body).revision, 0);
        await page.waitForFunction(() => !document.querySelector("#ble-storage-mode").disabled);
        await page.getByRole("button", {name: /^Save a WiGLE key/}).waitFor();
      }
      for (const id of ["machine.read", "safety.read"]) {
        await page.locator('[data-result="' + id + '"]').getByText("Settings file", {exact: true}).waitFor();
      }
      assert.ok(safety.length);
      for (const read of safety) {
        assert.deepEqual([read.event.request, read.confirmed], [{}, undefined]);
        if (read.status) assert.equal(read.status, 200);
      }
      assert.equal(safety[0].status, 200);
      readOnce();
    }
    await link.press("Enter");
    await page.locator("#appearance-theme").waitFor();
    assert.equal(await page.locator("#appearance-theme").count(), 1);
    assert.equal(await page.locator("#appearance-density").count(), 1);
    assert.ok(posts.every(item => item.event.id === "appearance.reload"));
    if (!equipment) readOnce();
    await page.close();
  }

  await open(0);
  await open(1, true);
  await open(0, false, true);
  assert.deepEqual(errors, []);
});
