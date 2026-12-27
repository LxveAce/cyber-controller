"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {gunzipSync} = require("node:zlib");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const address = "/work/capture/library";
const invoke = "/api/work/invoke";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_radio_log_files"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exited = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exited)[0], 0);
    assert.deepEqual(errors, []);
  });

  async function send(message) {
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await lines.next();
    assert.ok(!reply.done);
    return JSON.parse(reply.value);
  }

  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  const posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        [address, invoke, "/api/work/query", "/api/work/commands", "/api/work/describe"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["content-type", "x-csrf-token"].includes(key)));
    const data = request.postData();
    const response = await send({method: request.method(), path: path + url.search, headers, data});
    if (path === invoke && request.postDataJSON().id !== "library.recordings") {
      assert.ok(headers["x-csrf-token"]);
      posts.push({id: JSON.parse(data).id, headers, status: response.status, ...JSON.parse(response.body)});
    }
    await route.fulfill(response);
  });
  await page.goto(origin + address);
  const panel = page.getByRole("region", {name: "Aircraft and mesh logs"});
  const file = panel.getByLabel("Radio files");
  const recording = panel.getByLabel("Saved recording ID");
  const check = panel.getByRole("button", {name: "Preview radio logs"});
  const save = panel.getByRole("button", {name: /Save radio pair .* WRITES/});
  const status = pattern => panel.getByRole("status").filter({hasText: pattern}).waitFor();
  const dialog = page.getByRole("dialog");
  const last = () => posts.at(-1);
  async function pick(input, index, duplicate = false) {
    const {name, data} = await send({input, index});
    const upload = {name, mimeType: "application/octet-stream", buffer: Buffer.from(data, "base64")};
    await file.setInputFiles(duplicate ? [upload, upload] : [upload]);
    await status(/Ready to preview/);
    await file.focus();
    await page.keyboard.press("Tab");
    assert.ok(await recording.evaluate(input => input === document.activeElement));
    await page.keyboard.press("Tab");
    assert.ok(await check.evaluate(button => button === document.activeElement));
    await page.keyboard.press("Enter");
  }
  async function review() {
    await save.press("Enter");
    await dialog.waitFor();
    assert.equal(last().id, "library.saveRadio");
    assert.equal(last().status, 428);
    assert.match(await dialog.innerText(), /Originals stay unchanged/);
    assert.match(await dialog.innerText(), /\[withheld\]/);
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
  }
  const confirm = () => dialog.getByRole("button", {name: "Confirm"}).press("Enter");
  async function reopen(key) {
    await recording.fill(key);
    await check.press("Enter");
  }
  return {page, panel, file, check, save, status, last, send, posts, pick, review, confirm, reopen};
}

for (const family of ["aircraft", "mesh"]) {
  test(family + " preview, cancel, save and reopen through Library", async t => {
    const ui = await mount(t);
    for (const index of [1, 2]) {
      await ui.pick(family, index);
      await ui.status(/Ready to save/);
      const plan = ui.last().result;
      assert.equal(ui.last().id, "library.previewRadio");
      assert.equal(plan.count, 1);
      assert.equal(plan.duplicates, 1);
      const text = await ui.panel.innerText();
      assert.match(text, /Missing CSV and compressed JSON/);
      if (family === "aircraft") {
        assert.ok(text.includes("Closest " + index + " km"));
        assert.ok(text.includes("Furthest " + index * 10 + " km"));
        assert.match(text, /Weakest -22 dBFS/);
        assert.match(text, /omits distances/);
        assert.match(text, /1 rejected/);
      } else {
        assert.match(text, /Observed networks · meshtastic/);
        assert.match(text, /Interrupted journal/);
        assert.ok(text.includes("meshcore · ") && text.includes("00:00:0" + index + ".000Z · Quiet"));
        assert.equal(plan.periods[0].heard, 0);
      }
      await ui.review();
      const before = ui.posts.length;
      await ui.page.keyboard.press("Escape");
      await ui.status(/Cancelled or refused/);
      assert.equal(ui.posts.length, before);
      await ui.review();
      await ui.confirm();
      await ui.status(/Saved CSV and compressed JSON/);
      const {session, hashes} = ui.last().result;
      assert.equal(ui.last().headers["x-workspace-confirm"], "true");
      assert.deepEqual(hashes, plan.hashes);
      assert.ok((await ui.panel.innerText()).includes(session));
      const saved = await ui.send({saved: session});
      const csv = Buffer.from(saved[family + "_csv"], "base64").toString();
      const doc = JSON.parse(gunzipSync(Buffer.from(saved[family + "_gz"], "base64")));
      assert.equal(csv.trim().split("\n").length, 2);
      if (family === "aircraft") {
        assert.match(csv, /ClosestKm.*FurthestKm/);
        assert.ok(csv.includes("," + index * 10 + ".00,"));
        assert.equal(doc.aircraft[0].lat, 41);
      } else {
        assert.match(csv, /Network,NodeID/);
        assert.equal(doc.nodes[0].heard, index);
        assert.deepEqual(doc.periods, plan.periods);
      }
      await ui.page.reload();
      await ui.reopen(session);
      await ui.status(/Verified both files/);
      assert.equal(ui.last().result.existing, session);
      assert.deepEqual(ui.last().result.hashes, hashes);
      assert.match(await ui.panel.innerText(), /Complete pair/);
      if (family === "mesh") {
        await ui.file.setInputFiles({name: "table-" + index + ".mesh.csv", mimeType: "text/csv",
          buffer: Buffer.from(csv)});
        await ui.status(/Ready to preview/);
        await ui.check.press("Enter");
        await ui.status(/Ready to save/);
        assert.match(await ui.panel.innerText(), /Listening history · Unknown/);
        assert.deepEqual(ui.last().result.observed, ["meshtastic"]);
        assert.deepEqual(ui.last().result.periods, []);
      }
      await ui.pick(family, index);
      await ui.status(/Verified both files/);
      assert.equal(ui.last().result.existing, session);
      assert.equal(await ui.save.count(), 0);
    }
    await ui.page.evaluate(() => window.workspace.destroy());
    assert.equal(await ui.panel.count(), 0);
  });
}

test("Library refuses conflicting files and a stale review", async t => {
  const ui = await mount(t);
  await ui.reopen("unknown");
  await ui.status(/Cancelled or refused/);
  assert.equal(ui.last().status, 403);
  await ui.pick("aircraft", 1, true);
  await ui.status(/Cancelled or refused/);
  assert.equal(ui.last().status, 409);
  assert.equal(await ui.save.count(), 0);
  await ui.pick("mesh", 2);
  await ui.status(/Ready to save/);
  await ui.review();
  await ui.send({change: true});
  const refused = ui.page.waitForResponse(response => response.url().endsWith(invoke));
  await ui.confirm();
  assert.equal((await refused).status(), 409);
  await ui.page.getByText(/Refused\. The page changed/).waitFor();
  assert.equal(ui.last().status, 409);
  assert.equal(ui.last().stale, true);
  assert.equal(ui.last().id, "library.saveRadio");
});
