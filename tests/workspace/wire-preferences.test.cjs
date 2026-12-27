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

test("review display changes in the shell and restore only the signed-in profile", async t => {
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
  async function open(profile, remote = false) {
    const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 1060}});
    page.setDefaultTimeout(10000);
    const posts = [];
    const storage = [];
    const opened = [];
    page.on("pageerror", error => errors.push(error.message));
    await require("./workspace-route.cjs")(page, origin, async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
          [path, "/api/work/commands", "/api/work/invoke", "/api/work/describe"].includes(url.pathname))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
        ["content-type", "x-csrf-token"].includes(name) || name.startsWith("x-workspace-")));
      const sent = {confirmed: headers["x-workspace-confirm"]};
      if (req.method() === "POST") {
        const event = sent.event = req.postDataJSON();
        const log = event.id === "preferences.bleStorage" ? storage :
          ["machine.read", "uploadKeys.read"].includes(event.id) ? opened : posts;
        log.push(sent);
      }
      const reply = await request({profile, path: url.pathname + url.search, method: req.method(),
        environ_overrides: remote ? {REMOTE_ADDR: "192.0.2.1"} : {},
        data: req.postData(), headers});
      if (sent.event) {
        assert.ok(headers["x-csrf-token"]);
        const {event} = sent;
        Object.assign(sent, {status: reply.status, body: JSON.parse(reply.body)});
        if (profile === 1 && event.id === "preferences.bleStorage") {
          // Deliver the storage read last on the second profile.
          await page.getByRole("status").filter({hasText: "Revision 0."}).first().waitFor();
        }
      }
      await route.fulfill(reply);
    });
    await page.goto(origin + path);
    const panel = page.getByRole("region", {name: "Display preferences", exact: true});
    const theme = panel.getByRole("combobox", {name: "Theme"});
    const density = panel.getByRole("combobox", {name: "Row density"});
    const reload = panel.getByRole("button", {name: "Reload preferences"});
    const readOnce = (...ids) => assert.deepEqual(
      opened.map(p => [p.event.id, p.event.request, p.status, p.confirmed]).sort(),
      ids.map(id => [id, {}, 200, undefined]));
    if (remote) {
      await panel.getByRole("status").filter({hasText: "Command unavailable."}).waitFor();
      assert.ok(await theme.isDisabled() && await density.isDisabled() && await reload.isDisabled());
      assert.equal(await panel.getByRole("button", {name: /Save Settings/}).count(), 0);
      assert.deepEqual(posts, []);
      assert.deepEqual(storage, []);
      await page.getByText("Settings file", {exact: true}).waitFor();
      readOnce("machine.read");
      return {readOnce};
    }
    const save = panel.getByRole("button", {name: /Save Settings.*WRITES.*ADMIN/});
    const dialog = page.getByRole("dialog").filter({hasText: "Save Settings"});
    const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
    const output = page.locator("#document > .work-results");
    const raw = output.locator("pre[aria-label=Result]");
    async function check(revision, colour, spacing) {
      await panel.getByRole("status").filter({hasText: "Revision " + revision + "."}).waitFor();
      const result = posts.at(-1).body.result;
      const stored = JSON.parse((await request({profile, path: state})).body);
      assert.deepEqual(result, {kind: "displayPreferences", revision: stored.revision,
        theme: stored.state.theme, density: stored.state.density});
      assert.equal(await raw.textContent(), JSON.stringify(result, null, 2));
      assert.ok(await raw.isVisible());
      assert.ok(await raw.evaluate(node => node.nextElementSibling.matches(".ws-result-grids")));
      assert.equal(await theme.inputValue(), colour);
      assert.equal(await density.inputValue(), spacing);
      assert.equal(await page.locator("body").getAttribute("data-theme"), colour);
      assert.equal(await page.locator("body").getAttribute("data-density"), spacing);
    }
    async function review(keyboard = false) {
      if (keyboard) {
        await page.locator("main").focus();
        await page.keyboard.press("Control+k");
        const palette = page.getByRole("combobox", {name: "Find a page or command"});
        await palette.fill("preferences.save");
        await palette.press("Enter");
      } else {
        await save.press("Enter");
      }
      await dialog.waitFor();
      assert.equal(posts.at(-1).status, 428);
      assert.equal(posts.at(-1).event.id, "preferences.save");
      assert.equal(await page.locator(":focus").textContent(), "Cancel");
      const summary = await dialog.innerText();
      for (const value of ["WRITES", "ADMIN", await theme.inputValue(), await density.inputValue()]) {
        assert.ok(summary.includes(value));
      }
    }
    await panel.getByRole("status").filter({hasText: "Revision 0."}).waitFor();
    await page.waitForFunction(() => !document.querySelector("#ble-storage-mode").disabled);
    assert.deepEqual(storage.map(p => [p.status, p.confirmed]), [[200, undefined]]);
    await page.getByRole("button", {name: /^Save a WiGLE key/}).waitFor();
    await page.getByText("Settings file", {exact: true}).waitFor();
    readOnce("machine.read", "uploadKeys.read");
    await output.getByRole("button", {name: "Raw", exact: true}).click();
    await check(0, "dark", "default");
    assert.deepEqual(posts.map(p => p.event.id), ["preferences.discard"]);
    return {page, panel, theme, density, reload, review, confirm, dialog, posts, storage, check, readOnce};
  }

  const a = await open(0);
  await a.theme.selectOption("light");
  await a.density.selectOption("compact");
  await a.review(true);
  await a.page.keyboard.press("Enter");
  await a.dialog.waitFor({state: "detached"});
  await a.review();
  await a.density.selectOption("touch", {force: true});
  await a.dialog.waitFor({state: "detached"});
  assert.deepEqual(a.posts.map(p => p.status), [200, 428, 428]);
  await a.density.selectOption("compact");
  await a.review(true);
  await a.confirm.press("Enter");
  await a.check(1, "light", "compact");
  assert.deepEqual(a.posts.map(p => p.status), [200, 428, 428, 428, 200]);
  assert.equal(a.posts.at(-1).confirmed, "true");
  assert.deepEqual(a.posts.at(-1).event, a.posts.at(-2).event);
  if (process.env.WIRE_PREFERENCES_PROOF) {
    await a.panel.scrollIntoViewIfNeeded();
    await a.page.screenshot({path: process.env.WIRE_PREFERENCES_PROOF});
  }

  const b = await open(1);
  await b.density.selectOption("touch");
  await b.review();
  await b.confirm.click();
  await b.check(1, "dark", "touch");
  assert.deepEqual(b.posts.map(p => p.status), [200, 428, 200]);

  await a.theme.selectOption("dark");
  await a.density.selectOption("default");
  await a.review();
  const current = JSON.parse((await request({profile: 0, path: state})).body);
  current.state.density = "touch";
  const csrf = await a.page.evaluate(() =>
    JSON.parse(document.getElementById("workspace-config").textContent)[0].csrf);
  const rival = await request({profile: 0, path: state, method: "PUT", headers: {"X-CSRF-Token": csrf},
    json: {version: current.version, revision: current.revision, state: current.state}});
  assert.equal(rival.status, 200);
  await a.confirm.click();
  await a.page.locator("#command-announcement").filter({hasText: /Reload preferences/}).waitFor();
  assert.equal(await a.page.locator("body").getAttribute("data-theme"), "light");
  await a.reload.press("Enter");
  await a.check(2, "light", "touch");
  assert.deepEqual(a.posts.slice(-3).map(p => p.status), [428, 409, 200]);
  await a.theme.selectOption("dark");
  await a.density.selectOption("default");
  await a.review();
  await a.confirm.click();
  await a.check(3, "dark", "default");
  assert.equal(a.posts.filter(p => p.confirmed && p.status === 200).length, 2);
  await b.check(1, "dark", "touch");
  const before = a.posts.length;
  await a.reload.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await a.panel.count(), 0);
  assert.equal(a.posts.length, before);
  assert.equal(a.storage.length, 1);
  assert.equal(b.storage.length, 1);
  const viewer = await open(0, true);
  viewer.readOnce("machine.read");
  for (const page of [a, b]) page.readOnce("machine.read", "uploadKeys.read");
  assert.deepEqual(errors, []);
});
