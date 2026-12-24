"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const proof = process.env.SAVED_HOSTS_PROOF;
const id = "hosts.saved";
const manifest = require("../../src/ui/web/workspace/pages/scan/hosts/wire-saved-hosts.json");

test("saved history replaces only the preview read", () => {
  const [item] = manifest.commands;
  assert.deepEqual(manifest.replaces, {[id]: "hosts.open"});
  assert.deepEqual(item.dangerClass, ["READ"]);
  assert.equal(item.confirmation, "none");
  assert.deepEqual(item.requestSchema, {runId: "string"});
});

test("keyboard and page read the signed-in document through Flask", {
  skip: !proof && !process.env.KIT_HEADLESS && "Set KIT_HEADLESS with playwright-core available"
}, async t => {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    return t.skip("Could not load playwright-core.");
  }
  let browser;
  try {
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (error.code === "ENOENT" || /not found|doesn't exist|ENOENT/i.test(error.message)) {
      return t.skip("Chrome is not installed.");
    }
    throw error;
  }
  t.after(() => browser.close());
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 850}});
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_saved_hosts"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const responses = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await responses.next();
    assert.ok(!line.done, "Test client closed");
    return JSON.parse(line.value);
  }

  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const invoke = "/api/work/invoke";
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    if (url.origin !== origin || !(path === "/work/scan/hosts" || path.startsWith("/work/assets/") ||
        path === "/api/work/commands" || path === invoke)) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const message = {method: req.method(), path, headers, data: req.postData()};
    const response = await send(message);
    if (path === invoke) posts.push({message, response});
    const {body, status, contentType} = response;
    await route.fulfill({body, status, contentType});
  });

  await page.goto(origin + "/work/scan/hosts");
  const open = page.getByRole("button", {name: "Open saved inventory"});
  await open.waitFor({timeout: 10000});
  const press = key => page.keyboard.press(key);
  await press("F10");
  await press("ArrowDown");
  const menu = page.locator(".ws-menu-panel");
  const items = await menu.getByRole("menuitem").allTextContents();
  const index = items.indexOf("Hosts & services");
  assert.ok(index >= 0);
  for (let i = 0; i < index; ++i) await press("ArrowDown");
  await press("ArrowRight");
  assert.equal(await page.locator(":focus").textContent(), "Open saved inventory");
  await press("Enter");
  const raw = page.locator('pre.hosts-saved[aria-label="Raw output"]');
  await raw.waitFor();
  assert.equal(await page.getByLabel("Current run output", {exact: true}).count(), 1);
  assert.equal(posts.length, 1);
  const {message, response} = posts[0];
  assert.equal(message.method, "POST");
  assert.ok(message.headers["x-csrf-token"]);
  const event = JSON.parse(message.data);
  assert.equal(event.id, id);
  assert.equal(event.documentId, message.headers["x-workspace-document"]);
  assert.equal(response.status, 200);
  const partial = JSON.parse(response.body).result;
  assert.equal(await raw.textContent(), partial.raw.text);
  assert.equal(await page.locator("#document pre:visible").first().textContent(), partial.raw.text);
  assert.match(await page.locator("#document").innerText(), /State unknown/);
  assert.match(await page.locator("#document").innerText(), /Withheld/);
  assert.match(await page.locator("#document").innerText(), /Sightings not kept · 2/);
  assert.equal(response.reads.filter(Array.isArray).length, 1);

  const select = page.getByLabel("Saved run", {exact: true});
  await select.selectOption("20250102-120000-0002");
  await open.press("Enter");
  await page.getByText("changed", {exact: true}).first().waitFor();
  assert.equal(posts.length, 2);
  const result = JSON.parse(posts[1].response.body).result;
  assert.equal(result.serviceCount, 2);
  assert.equal(result.findings[0].status, "changed");
  assert.equal(await raw.textContent(), "Résumé <http>\r\nSecond line\n");
  assert.equal(await page.locator("#document pre:visible").count(), 1);
  assert.equal(await select.inputValue(), result.run.id);
  if (proof) await page.screenshot({path: proof});
  await page.context().setOffline(true);
  await open.press("Enter");
  assert.match(await page.locator("#command-announcement").innerText(), /Offline/);
  assert.equal(posts.length, 2);
  await page.context().setOffline(false);

  await select.selectOption("20250101-120000-0001");
  await open.focus();
  await press("Control+k");
  const search = page.getByRole("combobox", {name: "Find a page or command"});
  await search.fill(id);
  await press("Enter");
  await page.getByText("First record", {exact: true}).waitFor();
  assert.equal(await raw.textContent(), "First record\n");
  assert.equal(posts.length, 3);
  const first = JSON.parse(posts[2].response.body).result;
  assert.equal(first.serviceCount, 1);
  assert.equal(first.findings[0].status, "compliant");
  await page.locator(".hosts-index summary").click();
  await page.getByRole("button", {name: result.run.id}).click();
  await page.getByText("changed", {exact: true}).first().waitFor();
  assert.equal(posts.length, 4);
  assert.equal(await raw.textContent(), result.raw.text);

  // Opening four more documents expires the original signed-in document.
  for (let i = 0; i < 4; ++i) {
    const fresh = await send({method: "GET", path: "/work/scan/hosts", headers: {}});
    assert.equal(fresh.status, 200);
  }
  const stale = await send(message);
  assert.equal(stale.status, 409);
  assert.deepEqual(stale.reads, posts[3].response.reads);

  await page.evaluate(({documentId, revision}) =>
    window.workspace.update({documentId, revision: revision + 1}), event);
  assert.equal(await raw.count(), 0);
  assert.equal(await select.inputValue(), "");
  await open.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await open.count(), 0);
  await press("F10");
  await press("Enter");
  assert.equal(posts.length, 4);
  assert.deepEqual(errors, []);
});
