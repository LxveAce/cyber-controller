"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("the desktop reads a controller log once per choice and refuses a closed document", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_bluetooth"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(child, "close");
  t.after(async () => {
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const replies = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  async function receive() {
    const line = await replies.next();
    assert.ok(!line.done, "Desktop client stopped before replying");
    return JSON.parse(line.value);
  }
  const samples = await receive();
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  await page.clock.install({time: new Date("2025-01-01T00:00:00Z")});
  await page.clock.pauseAt(new Date("2025-01-01T00:01:00Z"));
  const origin = "https://workspace.invalid";
  const errors = [], reads = [];
  let registry, expire = false;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const {origin: site, pathname: path} = new URL(req.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/scan/ble", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = req.postData();
    const event = path === "/api/work/invoke" && JSON.parse(body);
    const read = event?.id === "ble.readControllerLog";
    child.stdin.write(JSON.stringify({path, method: req.method(), headers: req.headers(),
      body, expire: read && expire}) + "\n");
    const reply = await receive();
    if (path === "/api/work/commands") registry = JSON.parse(reply.body);
    if (read) {
      assert.equal(req.method(), "POST");
      assert.equal(event.registryRevision, registry.revision);
      reads.push({event, status: reply.status, ...JSON.parse(reply.body)});
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + "/work/scan/ble");
  const panel = page.locator(".controller-log");
  const picker = panel.getByLabel("H4 btsnoop file");
  const button = panel.getByRole("button", {name: "Read controller log"});
  const raw = panel.locator("pre");
  const intervals = panel.getByRole("table", {name: "Session intervals"});
  await picker.waitFor();
  const boot = await page.evaluate(() => JSON.parse(document.getElementById("workspace-config").textContent)[0]);
  assert.equal(boot.host, "qtwebengine");
  assert.equal(await button.isDisabled(), true);
  const file = buffer => ({name: "synthetic.btsnoop", mimeType: "application/octet-stream", buffer});
  await picker.setInputFiles(file(Buffer.alloc(48001)));
  assert.match(await panel.getByRole("status").innerText(), /48,000/);
  assert.equal(reads.length, 0);

  async function choose(index) {
    await picker.setInputFiles(file(Buffer.from(samples[index], "base64")));
    await panel.locator("button:enabled").waitFor();
    assert.equal(await raw.count(), 0);
  }

  async function verify(index) {
    await intervals.waitFor();
    assert.equal(reads.length, index + 1);
    const {event, status, result} = reads[index];
    assert.equal(status, 200);
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.equal(event.request.content, samples[index]);
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), result);
    assert.equal(await raw.evaluate(node => node.parentElement.querySelector("pre, table") === node), true);
    assert.match(await panel.innerText(), /dropped[\s\S]*unobserved/);
    assert.match(await panel.innerText(), /3 reports checked/);
    const first = intervals.locator("tbody tr").first();
    assert.deepEqual(await first.locator("td").allTextContents(), ["peer-1", "2025-01-01 00:00:00.000001",
      String(1000 * (index + 1)), "2", String(index + 1)]);
  }

  await choose(0);
  await page.locator("main").focus();
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("combobox", {name: "Find a page or command"});
  await palette.fill("Read controller log");
  await palette.press("Enter");
  await verify(0);
  await choose(1);
  await button.click();
  await verify(1);
  const end = reads.map(r => BigInt(r.result.capture.intervals[0].end_ns));
  assert.equal(end[1] - end[0], 1000000000n);
  await panel.evaluate(node => node.parentElement.scrollIntoView({block: "start"}));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  if (process.env.BLUETOOTH_PROOF) await page.screenshot({path: process.env.BLUETOOTH_PROOF});

  expire = true;
  await choose(0);
  await button.click();
  await panel.getByRole("status").filter({hasText: /Refused/}).waitFor();
  assert.equal(await intervals.count(), 0);
  assert.deepEqual(reads.map(read => read.status), [200, 200, 409]);
  assert.equal(reads[2].refused, true);
  await button.evaluate(node => {
    window.workspace.destroy();
    node.disabled = false;
    node.click();
  });
  assert.equal(await picker.count(), 0);
  assert.equal(reads.length, 3);
  assert.deepEqual(errors, []);
});
