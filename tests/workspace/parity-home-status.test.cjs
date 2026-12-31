"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const home = "/work/devices/inventory";
const drive = "/work/capture/drive";
const command = "inventory.homeStatus";
const tested = new Set([command, "drive.monitor", "drive.preflight", "drive.begin"]);
const origin = "https://workspace.invalid";

async function shell(t) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_home_status"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  const calls = [];
  const errors = [];
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  page.setDefaultTimeout(10000);
  page.on("pageerror", error => errors.push(error.message));
  const inputs = [];
  const reads = new Set();
  await page.clock.install({time: 1799999900000});
  await page.clock.pauseAt(1800000000000);
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: site, pathname: path, search} = new URL(req.url());
    if (site !== origin || !(path + search === "/api/work/describe?page=inventory" ||
        path.startsWith("/work/assets/") ||
        [home, drive, "/api/work/commands", "/api/work/invoke"].includes(path))) {
      return route.abort();
    }
    const body = req.postData();
    const event = path === "/api/work/invoke" && JSON.parse(body);
    if (event && !tested.has(event.id)) {
      // Sibling panels read on mount. Never ignore an unknown command or a possible write.
      if (!reads.has(event.id)) errors.push("Unexpected command " + event.id);
      return route.abort();
    }
    const input = event.id === command ? inputs.shift() : undefined;
    child.stdin.write(JSON.stringify({path: path + search, headers: req.headers(), body, input}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "The desktop client closed");
    const reply = JSON.parse(line.value);
    if (path === "/api/work/commands") {
      const snapshot = JSON.parse(reply.body);
      reads.clear();
      for (const {id, dangerClass} of (snapshot.registry ?? snapshot).commands) {
        if (dangerClass.length === 1 && dangerClass[0] === "READ") reads.add(id);
      }
    }
    if (event) {
      calls.push({...event, status: reply.status});
      assert.doesNotMatch(reply.body, /private-/);
    }
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const tab = page.getByRole("tab", {name: "Home status"});
  await tab.focus();
  await page.keyboard.press("Enter");
  const panel = page.getByRole("tabpanel", {name: "Home status"});
  await panel.getByText("Drive recordings · 0", {exact: true}).waitFor();
  return {page, panel, calls, inputs};
}

function recorder(page) {
  return page.getByRole("group", {name: "Record observations from a connected board"});
}

async function disclose(panel, title, evidence) {
  const summary = panel.getByText(title, {exact: true});
  await summary.press("Enter");
  const details = summary.locator("..");
  assert.match(await details.innerText(), evidence);
  await summary.press("Space");
  assert.equal(await details.getAttribute("open"), null);
}

test("Home status links both samples to records and refuses expired reads", async t => {
  const {page, panel, calls, inputs} = await shell(t);
  await disclose(panel, "Drive recordings · 0", /No Drive recording/);
  await disclose(panel, "Jobs · 1", /Backup/);
  await disclose(panel, "Receivers in use · 0", /No receiver/);
  await disclose(panel, "Uploads · 0 waiting", /Manual.*Idle/);
  await disclose(panel, "Storage · 128 MiB free", /134217728 bytes/);
  await disclose(panel, "Launcher faults · 3", /Browser did not open.*Desktop.*2 occurrences/s);
  inputs.push("busy");
  await panel.getByLabel("Launcher history").selectOption("5");
  await panel.getByRole("button", {name: "Refresh home status"}).press("Enter");
  await panel.getByText("Drive recordings · 1", {exact: true}).waitFor();
  await disclose(panel, "Drive recordings · 1", /waiting.*123 s old/s);
  await disclose(panel, "Jobs · 4", /Background work.*Must finish before closing.*Drive alert watch.*Drive session/s);
  await disclose(panel, "Receivers in use · 1", /rtlsdr.*2 leases/);
  await disclose(panel, "Uploads · 1 waiting", /wigle.*pending/);
  await disclose(panel, "Storage · 64 MiB free", /67108864 bytes/);
  await disclose(panel, "Launcher faults · 5", /Desktop.*4 occurrences.*pywebview.*details withheld/s);
  assert.deepEqual(calls.map(c => c.request.limit), [20, 5]);
  await page.clock.fastForward(75000);
  inputs.push("expired");
  await panel.getByRole("button", {name: "Refresh home status"}).click();
  await panel.getByText(/Refresh failed/).waitFor();
  assert.equal(calls.at(-1).status, 409);
  assert.match(await panel.innerText(), /Stale.*75 s old/);
  assert.equal(await panel.getByRole("button", {name: "Review Drive setup"}).isDisabled(), true);
  await disclose(panel, "Storage · 64 MiB free", /67108864 bytes/);
  await panel.press("Escape");
  assert.equal(await panel.isVisible(), false);
});

test("The palette opens the dock with a new sample and Drive uses the new storage reading", async t => {
  const {page, panel, calls, inputs} = await shell(t);
  await panel.press("Escape");
  inputs.push("more");
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", {name: "Find a page or command"}).fill("Refresh home status");
  await page.keyboard.press("Enter");
  await panel.getByText("Storage · 96 MiB free", {exact: true}).waitFor();
  await disclose(panel, "Launcher faults · 9", /8 occurrences/);
  assert.equal(calls.length, 2);
  await panel.getByRole("button", {name: "Review Drive setup"}).click();
  await page.waitForURL(origin + drive);
  const inputsCheck = recorder(page).getByRole("button", {name: "Check drive inputs"});
  await inputsCheck.waitFor();
  // Another Drive panel can ask for its own read while the recorder is mounting.
  const extra = page.waitForRequest(req => new URL(req.url()).pathname === "/api/work/invoke" &&
    req.postDataJSON().id === "drive.summary");
  await page.evaluate(() => window.workspace.invoke("drive.summary", {record: "", choice: 0}));
  await extra;
  await inputsCheck.click();
  await page.getByText(/Free space 96 MiB/).first().waitFor();
  assert.ok(calls.some(c => c.id === "drive.preflight" && c.status === 200));
  assert.ok(calls.every(c => [command, "drive.monitor", "drive.preflight"].includes(c.id)));
});

test("Drive navigation reads setup and cancellation keeps the recorder idle", async t => {
  const {page, panel, calls} = await shell(t);
  await panel.getByRole("button", {name: "Review Drive setup"}).press("Enter");
  await page.waitForURL(origin + drive);
  await recorder(page).getByRole("button", {name: "Check drive inputs"}).press("Enter");
  await page.getByText(/USB-A is ready.*Free space 128 MiB/).first().waitFor();
  assert.ok(calls.some(c => c.id === "drive.preflight" && c.status === 200));
  assert.ok(calls.every(c => [command, "drive.monitor", "drive.preflight"].includes(c.id)));
  await recorder(page).getByRole("button", {name: "Start drive · TX · WRITES"}).press("Enter");
  const dialog = page.getByRole("dialog").filter({hasText: "Start drive"});
  await dialog.waitFor();
  assert.equal(calls.at(-1).status, 428);
  await dialog.getByRole("button", {name: "Cancel"}).click();
  await dialog.waitFor({state: "hidden"});
  assert.equal(calls.filter(c => c.id === "drive.begin").length, 1);
  assert.equal(calls.some(c => c.id === "drive.finish"), false);
});
