"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const mesh = "/work/devices/mesh";
const invoke = "/api/work/invoke";
const commands = "/api/work/commands";

test("keyboard reads saved topology, node status and withheld messages through Flask", async t => {
  let browser;
  try {
    const {chromium} = require("playwright-core");
    browser = await chromium.launch({headless: true, channel: "chrome",
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (/Cannot find module|distribution .*not found|executable doesn't exist|ENOENT/i.test(error.message)) {
      return t.skip("Headless Chrome or playwright-core unavailable.");
    }
    throw error;
  }
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_topology"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exited = once(child, "exit");
  const replies = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  async function flask(data) {
    child.stdin.write(JSON.stringify(data) + "\n");
    const reply = await replies.next();
    assert.equal(reply.done, false);
    return JSON.parse(reply.value);
  }

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  page.setDefaultTimeout(10000);
  const posts = [];
  const errors = [];
  let registry;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") || [mesh, commands, invoke].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(name)));
    const data = request.postData();
    const response = await flask({method: request.method(), path, headers, data});
    if (path === commands) registry = JSON.parse(response.body);
    if (path === invoke) posts.push({event: JSON.parse(data), status: response.status,
      csrf: headers["x-csrf-token"], result: JSON.parse(response.body).result});
    await route.fulfill(response);
  });

  await page.goto(origin + mesh);
  const panel = page.locator("#document .mesh-page");
  const recording = panel.getByRole("combobox", {name: "Recording"});
  const port = panel.getByRole("combobox", {name: "Meshtastic node"});
  const raw = page.locator(".work-results pre");
  await recording.locator("option").nth(2).waitFor({state: "attached"});
  const boot = JSON.parse(await page.locator("#workspace-config").textContent())[0];
  assert.equal(await panel.count(), 1);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].event.id, "mesh.choose");
  const evidence = await flask({evidence: true});
  assert.equal(evidence.reads, 0);

  async function read(id, action) {
    const count = posts.length;
    const received = page.evaluate(() => new Promise(resolve => {
      document.querySelector("#document").addEventListener("result", event => resolve(event.detail), {once: true});
    }));
    await action();
    const result = await received;
    assert.equal(posts.length, count + 1);
    const post = posts.at(-1);
    assert.equal(post.status, 200);
    assert.equal(post.csrf, boot.csrf);
    assert.equal(post.event.id, id);
    assert.equal(post.event.registryRevision, registry.revision);
    assert.equal(post.event.documentId, boot.documentId);
    assert.equal(post.event.revision, boot.revision);
    assert.deepEqual(result, post.result);
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.equal(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
      document.querySelector(".mesh-page").getBoundingClientRect().top), true);
    return result;
  }

  await recording.press("ArrowDown");
  const stale = await read("mesh.history", async () => {
    await page.keyboard.press("F10");
    for (const label of ["Tools", "Devices", "Mesh", "Read saved topology"]) {
      await page.getByRole("menuitem", {name: label, exact: true}).press("Enter");
    }
  });
  assert.deepEqual(stale.graph, evidence.graphs[0]);
  assert.equal(stale.packetLoss.unreadable, 1);
  const rows = panel.getByRole("table", {name: "Saved topology"}).locator("tbody tr");
  assert.equal(await rows.count(), 5);
  assert.match(await rows.filter({hasText: "00000004"}).innerText(), /Reported hops.*3600 s/s);
  for (const sender of ["00000002", "00000003", "00000005"]) {
    assert.equal(await rows.filter({hasText: sender}).locator("td").nth(2).textContent(), "Unknown");
  }
  assert.doesNotMatch(await page.locator("#document").innerText(), /private|a{64}/);
  const proof = await page.screenshot();
  await page.setViewportSize({width: 640, height: 640});
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  await page.setViewportSize({width: 1360, height: 900});
  await recording.press("ArrowDown");
  const open = panel.getByRole("button", {name: "Read saved topology"});
  const second = await read("mesh.history", () => open.press("Enter"));
  assert.deepEqual(second.graph, evidence.graphs[1]);
  assert.equal(await rows.count(), 4);
  assert.equal(await rows.filter({hasText: "00000004"}).count(), 0);
  assert.equal((await flask({evidence: true})).reads, 4);

  await port.press("ArrowDown");
  const status = await read("mesh.refresh", () => panel.getByRole("button", {name: "Refresh status"}).click());
  assert.equal(status.status.available, true);
  assert.match(await panel.innerText(), /Ridge.*Unknown/s);
  const inbox = await read("mesh.read", () => panel.getByRole("button", {name: "Read messages"}).press("Enter"));
  const original = evidence.inbox;
  assert.deepEqual(inbox.inbox.messages, original.messages.map(item => ({...item, text: "[withheld]"})));
  assert.equal(inbox.inbox.dropped, original.dropped);
  assert.match(await panel.innerText(), /2 kept · 1 dropped/);
  assert.doesNotMatch(await raw.textContent(), /private/);

  await flask({expire: true});
  await recording.press("ArrowUp");
  await open.click();
  await page.locator("#command-announcement").filter({hasText: /Refused.*Recording unavailable/})
    .waitFor({state: "attached"});
  assert.equal(posts.at(-1).status, 409);
  assert.equal(await raw.evaluate(node => node.previousElementSibling.textContent), "Previous raw output");
  assert.equal(await panel.getByRole("table").count(), 0);
  assert.equal((await flask({evidence: true})).reads, 4);
  await open.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await panel.count(), 0);
  assert.equal(posts.length, 6);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_TOPOLOGY_PROOF) await writeFile(process.env.WIRE_TOPOLOGY_PROOF, proof);
});
