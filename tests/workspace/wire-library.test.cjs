"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");

const address = "/work/capture/library";
const invoke = "/api/work/invoke";
const origin = "https://workspace.invalid";
const proof = process.env.WIRE_LIBRARY_PROOF;

test("Library uses one local read with classified file inputs", () => {
  const root = "../../src/ui/web/workspace/";
  const [item] = require(root + "pages/capture/library/wire-library.json").commands;
  const [binding] = require(root + "handlers/wire_library.json").bindings;
  assert.equal(binding.id, item.id);
  assert.deepEqual(item.dangerClass, ["READ"]);
  assert.deepEqual(item.roles, ["operator"]);
  assert.deepEqual(binding.freeText, Object.keys(item.requestSchema)
    .filter(key => item.requestSchema[key] === "string"));
});

test("one keyboard delivery, new evidence per selection, stale refusal and teardown", async t => {
  let browser;
  try {
    const {chromium} = require("playwright-core");
    browser = await chromium.launch({headless: true, channel: "chrome",
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (!proof && /Cannot find module|not installed|doesn't exist|ENOENT/.test(error.message)) {
      return t.skip("Headless Chrome and playwright-core are required.");
    }
    throw error;
  }
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_library"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    const reply = await lines.next();
    assert.ok(!reply.done);
    return JSON.parse(reply.value);
  }

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        [address, "/api/work/commands", invoke, "/api/work/query"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const message = {method: request.method(), path, headers, data: request.postData()};
    const {reads, ...reply} = await send(message);
    if (path === invoke) posts.push({message, reads, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });

  await page.goto(origin + address);
  // Replies are tables first; the raw reply is behind the Raw toggle.
  await page.locator(".ws-raw-toggle").click();
  const open = page.getByRole("button", {name: "Index local files", exact: true});
  await open.waitFor();
  const boot = await page.locator("#workspace-config").evaluate(el => JSON.parse(el.textContent)[0]);
  const press = key => page.keyboard.press(key);
  await press("F10");
  await press("ArrowDown");
  const menu = page.locator(".ws-menu-panel");
  const items = await menu.getByRole("menuitem").allTextContents();
  const index = items.indexOf("Index local files");
  assert.ok(index >= 0);
  for (let i = 0; i < index; i++) await press("ArrowDown");
  assert.equal(await page.locator(":focus").textContent(), "Index local files");
  await press("Enter");

  const raw = page.locator("#document pre:visible").first();
  async function check(count) {
    await page.getByText(count + " accepted", {exact: true}).waitFor();
    assert.equal(posts.length, count);
    const {message, reads, result} = posts.at(-1);
    const event = JSON.parse(message.data);
    assert.equal(reads, count);
    assert.equal(message.method, "POST");
    assert.equal(message.headers["x-csrf-token"], boot.csrf);
    assert.equal(event.id, "library.index");
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.ok(event.registryRevision);
    assert.equal(result.survey.accepted, count);
    assert.equal(await raw.textContent(), JSON.stringify(result, null, 2));
    assert.equal(await raw.evaluate(el => Boolean(el.compareDocumentPosition(
      document.querySelector("#document table")) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
    const text = await page.locator("#document").innerText();
    assert.match(text, /Row 4.*missing.field/i);
    assert.match(text, /Sample rate mismatch/);
    assert.match(text, /3 dropped/);
    assert.match(text, /Withheld/);
    assert.match(text, /State unknown/);
    assert.doesNotMatch(text, /private-text|private label|private log/);
  }
  await check(1);
  const select = page.getByLabel("Saved survey", {exact: true});
  await select.selectOption(posts[0].result.files[1].ref);
  await open.press("Enter");
  await check(2);
  assert.equal(posts[1].result.survey.name, "south.csv");
  const screenshot = proof && await page.screenshot();

  const stale = posts[0].message;
  const event = JSON.parse(stale.data);
  const reply = await send({...stale, data: JSON.stringify({...event, revision: event.revision + 1})});
  assert.equal(reply.status, 409);
  assert.equal(reply.reads, 2);

  const upload = page.getByLabel("Local survey", {exact: true});
  await upload.setInputFiles({name: "sample.json", mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify({session: {app_version: "1"}, observations: [{}]}))});
  await page.getByText(/sample.json.*ready/i).waitFor();
  await open.press("Enter");
  await page.getByText("0 accepted", {exact: true}).waitFor();
  assert.equal(posts.length, 3);
  assert.equal(posts[2].result.survey.format, "recorder_json");

  await page.evaluate(({documentId, revision}) =>
    window.workspace.update({documentId, revision: revision + 1}), event);
  assert.equal(await page.locator('.work-results pre[aria-label="Result"]').textContent(), "");
  assert.equal(await select.inputValue(), "");
  await open.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  await press("F10");
  await press("Enter");
  assert.equal(await open.count(), 0);
  assert.equal(posts.length, 3);
  assert.deepEqual(errors, []);
  if (proof) await writeFile(proof, screenshot, {flag: "wx"});
});
