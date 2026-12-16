"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");

test("record, filter, stop and inspect a recording through the signed-in shell", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_capture"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  t.after(async () => {
    await page.close();
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const posts = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "http://localhost";
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || !/^\/(work\/|api\/work\/)/.test(url.pathname)) {
      errors.push(url.pathname);
      return route.abort();
    }
    const data = request.postData();
    if (url.pathname === "/api/work/invoke") {
      const event = request.postDataJSON();
      if (event.id.startsWith("capture-packets.") || event.id === "packets.liveOpen") {
        posts.push(event);
      }
    }
    client.stdin.write(JSON.stringify({path: url.pathname + url.search, method: request.method(),
      data, headers: request.headers()}) + "\n");
    const reply = await replies.next();
    assert.ok(!reply.done);
    await route.fulfill(JSON.parse(reply.value));
  });
  await page.goto(origin + "/work/capture/capture-packets");
  const panel = page.getByRole("region", {name: "Live capture"});
  await panel.getByText("Test Ethernet", {exact: false}).first().waitFor({state: "attached"});
  assert.doesNotMatch(await page.locator("body").innerText(), /synthetic capture fixture/i);
  const start = panel.getByRole("button", {name: "Start capture"});
  assert.ok(await start.isDisabled());
  await panel.getByLabel("Capture filter").fill("udp");
  await panel.getByRole("checkbox").check();
  await start.click();
  assert.match(await page.locator("dialog[open]").innerText(), /Test Ethernet/);
  await page.locator("dialog[open]").getByText("Confirm", {exact: true}).click();
  await panel.getByText(/5 packets/).waitFor();
  await panel.getByLabel("Display filter").fill("frame.number > 3");
  await panel.getByLabel("Display filter").press("Enter");
  await panel.locator(".cc-grid").getByText(/2 of 5/).first().waitFor();
  const cells = panel.getByRole("gridcell");
  assert.equal(await cells.first().innerText(), "5");
  await cells.first().click();
  await panel.getByRole("button", {name: "Filter by this value"}).click();
  await panel.locator(".cc-grid").getByText(/1 of 5/).first().waitFor();
  assert.equal(await panel.getByLabel("Display filter").inputValue(), "frame.number == 5");
  await panel.getByRole("button", {name: "Stop capture"}).click();
  await panel.getByRole("button", {name: /Analyze frames-1.pcap/}).click();
  await page.waitForURL(/analyze\/packets\?file=/);
  await page.getByLabel("Captured bytes", {exact: true}).first().waitFor();
  await page.goto(origin + "/work/capture/capture-packets");
  await panel.getByText(/Install Npcap/).waitFor();
  assert.ok(await start.isDisabled());
  assert.equal(posts.filter(e => e.id === "capture-packets.record").length, 2);
  assert.equal(posts.filter(e => e.id === "capture-packets.halt").length, 1);
  assert.equal(posts.filter(e => e.id === "packets.liveOpen").length, 1);
  assert.deepEqual(errors, []);
});
