"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("keyboard and button read retained history once, then refuse a stale document", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_air_log"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await exit)[0], 0);
  });

  async function flask(message) {
    client.stdin.write(JSON.stringify(message) + "\n");
    const reply = await replies.next();
    assert.equal(reply.done, false);
    return JSON.parse(reply.value);
  }

  const origin = "https://workspace.invalid";
  const home = "/work/scan/lora-packets";
  const commands = "/api/work/commands";
  const invoke = "/api/work/invoke";
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  page.setDefaultTimeout(10000);
  const posts = [], errors = [];
  let registry;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") || [home, commands, invoke].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["content-type", "x-workspace-document", "x-csrf-token"].includes(key)));
    const {reads, ...response} = await flask({path, method: request.method(), headers, data: request.postData()});
    if (path === commands) registry = JSON.parse(response.body);
    if (path === invoke) posts.push({reads, headers, method: request.method(), event: request.postDataJSON(),
      status: response.status, reply: JSON.parse(response.body)});
    await route.fulfill(response);
  });

  await page.goto(origin + home);
  const panel = page.locator("#document .lora-packets");
  const label = "Read recent packets";
  const button = panel.getByRole("button", {name: label});
  const table = panel.getByRole("table", {name: "Recent LoRa packets"});
  const raw = page.locator("#work-raw");
  await button.waitFor();
  const [boot] = JSON.parse(await page.locator("#workspace-config").textContent());
  assert.equal(boot.host, "webview");
  assert.equal(await panel.count(), 1);
  assert.equal(await panel.getByRole("button").count(), 1);
  assert.equal(posts.length, 0);
  assert.ok(!boot.capabilities.fixture);

  async function verify(count, expected, age) {
    await table.getByRole("row").filter({hasText: "North"}).getByText(age, {exact: true}).waitFor();
    assert.equal(posts.length, count);
    const post = posts.at(-1);
    assert.equal(post.status, 200);
    assert.equal(post.reads, count);
    assert.equal(post.method, "POST");
    assert.equal(post.headers["x-csrf-token"], boot.csrf);
    assert.equal(post.headers["x-workspace-document"], boot.documentId);
    assert.deepEqual(post.event, {id: "lora.history", request: {}, registryRevision: registry.revision,
      revision: boot.revision, documentId: boot.documentId});
    assert.deepEqual(post.reply.result.history, expected);
    assert.deepEqual(JSON.parse(await raw.textContent()), post.reply.result);
    assert.ok(await raw.isVisible());
    assert.ok(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
      document.querySelector("#document .lora-packets").getBoundingClientRect().top));
    assert.match(await raw.textContent(), /\[withheld\]/);
    assert.doesNotMatch(await page.locator("#document").textContent(), /private/);
    assert.deepEqual(await table.locator("th").allTextContents(), ["Network", "Kind", "Source", "Signal", "Age"]);
    assert.equal(await table.locator("tbody tr").count(), 4);
    assert.deepEqual(await table.locator("tbody tr").filter({hasText: "MeshCore"}).locator("td").allTextContents(),
      ["MeshCore", "Advert", "0000000000000002", "-104 dBm · 0 dB SNR", "Unknown"]);
    assert.match(await panel.innerText(), /1 malformed · [01] duplicates? · 1 missing time · 1 dropped/);
    assert.match(await panel.innerText(), /Meshtastic 2/);
    assert.match(await panel.innerText(), /LoRaWAN 1/);
    assert.match(await panel.innerText(), /MeshCore 1/);
  }

  const first = await flask({changed: false});
  await page.keyboard.press("F10");
  for (const name of ["View", "Scan", "LoRa packets", label]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  await table.waitFor();
  await page.locator(".ws-raw-toggle").click();
  await verify(1, first, "45 s");
  assert.match(await panel.innerText(), /0 duplicate/);

  const second = await flask({changed: true});
  await button.press("Enter");
  await verify(2, second, "2 s");
  assert.match(await panel.innerText(), /1 duplicate/);
  assert.match(await table.locator("tbody tr").first().innerText(), /North/);
  assert.equal(posts[1].reply.result.summary.duplicates, 1);
  assert.notDeepEqual(posts[0].reply.result.summary, posts[1].reply.result.summary);
  if (process.env.WIRE_AIR_LOG_PROOF) await page.screenshot({path: process.env.WIRE_AIR_LOG_PROOF});
  await page.setViewportSize({width: 640, height: 640});
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  await page.setViewportSize({width: 1360, height: 900});

  await flask({expire: true});
  await button.click();
  await panel.getByText(/History unavailable/).waitFor();
  assert.match(await panel.innerText(), /previous reply/);
  assert.equal(posts.length, 3);
  assert.equal(posts[2].status, 409);
  assert.equal(posts[2].reply.refused, true);
  assert.equal(posts[2].reads, 2);
  assert.equal(await table.count(), 0);
  assert.ok(await page.evaluate(({documentId, revision}) =>
    window.workspace.update({documentId, revision: revision + 1, connected: false}), boot));
  assert.ok(await button.isDisabled());
  await button.evaluate(node => {
    window.workspace.destroy();
    node.disabled = false;
    node.click();
  });
  assert.equal(await panel.count(), 0);
  assert.equal(posts.length, 3);
  assert.deepEqual(errors, []);
});
