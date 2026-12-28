"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Receivers shows measured results, refuses stale input and stops on request and exit", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_receiver_checks"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "exit");
  const pending = new Map();
  const errors = [];
  const calls = [];
  let number = 0;
  let mode = "normal";
  t.after(async () => {
    await browser.close();
    server.stdin.end();
    assert.equal((await closed)[0], 0);
    assert.deepEqual(errors, []);
  });
  createInterface({input: server.stdout}).on("line", line => {
    const {number, ...reply} = JSON.parse(line);
    pending.get(number)(reply);
    pending.delete(number);
  });

  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block", hasTouch: true});
  page.setDefaultNavigationTimeout(90000);
  page.setDefaultTimeout(15000);
  page.on("pageerror", error => errors.push(error.message));
  const invoke = "/api/work/invoke";
  const home = "/work/devices/receivers";
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, invoke, "/api/work/commands", "/api/work/query"].includes(path))) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["x-csrf-token", "content-type"].includes(key)));
    const data = request.postData();
    const reply = await new Promise(resolve => {
      pending.set(++number, resolve);
      server.stdin.write(JSON.stringify({number, mode, path, headers, data,
        method: request.method()}) + "\n");
    });
    if (path === invoke) {
      assert.doesNotMatch(reply.body, /private-/);
      calls.push({...JSON.parse(data), status: reply.status, reply: JSON.parse(reply.body)});
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Receiver checks"});
  const button = name => panel.getByRole("button", {name, exact: true});
  const find = button("Find receivers for checks");
  const start = button("Run receiver check");
  const stop = button("Stop receiver check");
  const receiver = panel.getByLabel("Receiver to check");
  const check = panel.getByLabel("Diagnostic type");
  const visible = pattern => panel.getByText(pattern).first().waitFor();
  async function select(index, type, input) {
    mode = input;
    await find.press("Enter");
    await receiver.locator("option").nth(2).waitFor({state: "attached"});
    await receiver.selectOption({index});
    await check.selectOption(type);
  }
  async function run(index, type, input = "normal") {
    await select(index, type, input);
    await start.press("Enter");
    await visible(/Release confirmed/);
  }

  await panel.waitFor();
  assert.ok(await start.isDisabled());
  await run(1, "health");
  await visible(/R820T.*16 bytes/);
  const first = await receiver.inputValue();
  await run(2, "health", "loss");
  await visible(/Loss events.*44 bytes/);
  assert.notEqual(await receiver.inputValue(), first);
  await run(1, "health", "mismatch");
  await visible(/serial number/);
  await run(1, "health");
  await run(1, "clock");
  await visible(/12 ppm.*6 readings/);
  await visible(/7 ppm/);
  const review = button("Review this correction");
  const diagnostics = page.getByRole("region", {name: "Receiver diagnostics"});
  const replace = diagnostics.getByRole("button", {name: /Replace correction/});
  const dialog = page.locator("dialog[open]");
  const writes = () => calls.filter(r => r.id === "receivers.diagnostics.replace");
  const picture = async (width, view) => {
    if (process.env.FEED_PROOF) {
      await page.screenshot({path: process.env.FEED_PROOF + "/" + width + "-" + view + ".png"});
    }
  };
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await page.evaluate(zoom => { document.querySelector("#document").style.zoom = zoom; },
      width === 390 ? "125%" : "");
    await panel.evaluate(node => node.closest("section").scrollIntoView({block: "start"}));
    if (width === 390) await review.evaluate(node => node.scrollIntoView({block: "end"}));
    await picture(width, "checks");
    if (width === 390) await review.tap();
    else await review.press("Enter");
    await diagnostics.getByText(/Estimate 12 ppm.*6 readings.*s old/).waitFor();
    assert.equal(await diagnostics.getByLabel("Cached receiver").inputValue(), first);
    assert.match(await diagnostics.innerText(), /Current 7 ppm/);
    assert.equal(await replace.isDisabled(), false);
    await picture(width, "report");
    const before = writes().length;
    if (width === 390) await replace.tap();
    else {
      await page.keyboard.press("Tab");
      assert.ok(await replace.evaluate(el => el === document.activeElement));
      await page.keyboard.press("Enter");
    }
    await dialog.waitFor();
    assert.equal(writes().length, before + 1);
    assert.ok((await dialog.innerText()).includes(first));
    assert.match(await dialog.innerText(), /7 ppm to 12 ppm/);
    assert.ok(await dialog.evaluate(el => [el, ...el.querySelectorAll("pre")].every(
      node => node.scrollWidth <= node.clientWidth + 1)));
    await picture(width, "review");
    if (width === 1280) {
      await page.keyboard.press("Escape");
      await diagnostics.getByText(/Cancelled or refused/).waitFor();
      assert.equal(writes().length, before + 1);
    } else {
      await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
      await diagnostics.getByText(/Saved 12 ppm/).waitFor();
      assert.equal(writes().length, before + 2);
      assert.ok(await replace.isDisabled());
      await picture(width, "saved");
    }
  }
  await page.evaluate(() => { document.querySelector("#document").style.zoom = ""; });
  await run(2, "clock", "drift");
  await visible(/drift exceeds/);
  assert.doesNotMatch(await panel.innerText(), /Estimate 7 ppm/);

  await select(1, "health", "normal");
  const line = panel.getByLabel("Diagnostic request");
  const data = JSON.parse(await line.inputValue());
  await line.fill(JSON.stringify({...data, ticket: "0".repeat(32)}));
  await start.click();
  await visible(/refused/i);
  assert.equal(calls.at(-1).status, 409);

  async function hold(index) {
    await select(index, "clock", "hold");
    await start.click();
    await visible(/Measuring.*6 readings/);
    assert.ok(await find.isDisabled() && await start.isDisabled());
    const response = page.waitForResponse(reply => {
      if (reply.url() !== origin + invoke) return false;
      const event = reply.request().postDataJSON();
      return event.id === "receivers.checks.progress" && event.request.after === -1;
    });
    await button("Read diagnostic progress").click();
    assert.equal((await response).status(), 200);
    await visible(/Measuring.*6 readings/);
  }
  await hold(1);
  await stop.tap();
  await visible(/Cancelled.*Release confirmed/);
  assert.ok(await stop.isDisabled());
  await hold(2);
  const lastTicket = JSON.parse(await line.inputValue()).ticket;
  const exit = page.waitForResponse(response => response.url() === origin + invoke &&
    response.request().postDataJSON().id === "receivers.checks.stop");
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  assert.equal((await exit).status(), 200);
  assert.equal(await panel.count(), 0);
  const stops = calls.filter(row => row.id === "receivers.checks.stop");
  assert.equal(stops.length, 2);
  assert.notEqual(stops[0].request.ticket, stops[1].request.ticket);
  assert.equal(stops[1].reply.result.cancelled, true);
  const released = await page.evaluate(async ticket => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    const registry = await (await fetch("/api/work/commands")).json();
    const reply = await fetch("/api/work/invoke", {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": boot.csrf},
      body: JSON.stringify({documentId: boot.documentId, registryRevision: registry.revision,
        revision: boot.revision, id: "receivers.checks.progress", request: {ticket, after: 6}})
    });
    return (await reply.json()).result;
  }, lastTicket);
  assert.equal(released.state, "released");
  assert.equal(released.cancelled, true);
  await page.reload();
  assert.doesNotMatch(await page.locator("body").innerText(), /Receiver stop/);
  await find.click();
  await visible(/Passed.*R820T/);
  assert.equal(calls.at(-1).reply.result.state, "ready");
  await page.route("**/api/work/invoke", route => {
    if (route.request().postDataJSON().id !== "receivers.checks.stop") return route.fallback();
    return route.fulfill({status: 503, json: {refused: true}});
  });
  const refused = page.waitForResponse(response => response.status() === 503);
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  await refused;
  await page.reload();
  await panel.waitFor();
  const warning = page.locator(".unseen-line").filter({hasText: /Stop receiver check.*result was not seen/});
  await warning.getByRole("button", {name: "Dismiss"}).click();
  await page.reload();
  await panel.waitFor();
  assert.equal(await warning.count(), 0);
});
