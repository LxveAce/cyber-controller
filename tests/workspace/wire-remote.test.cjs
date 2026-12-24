"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

function desktop(t) {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_remote"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  return async message => {
    child.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "The signed-in client exited early.");
    return JSON.parse(line.value);
  };
}

async function chooseView(page) {
  await page.keyboard.press("F10");
  for (const label of ["Go", "Devices", "Remote", "View remote devices"]) {
    const item = page.getByRole("menuitem", {name: label, exact: true});
    const [index, bar] = await item.evaluate(node =>
      [Array.from(node.parentElement.children).indexOf(node),
        node.parentElement.getAttribute("role") === "menubar"]);
    await page.keyboard.press("Home");
    for (let n = 0; n < index; n++) await page.keyboard.press(bar ? "ArrowRight" : "ArrowDown");
    assert.ok(await item.evaluate(node => node === document.activeElement), label);
    await page.keyboard.press("Enter");
  }
}

test("Remote reads once per keyboard action and discards expired device status", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const send = desktop(t);
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const path = "/work/devices/remote";
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || url.search || !(url.pathname.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = request.headers();
    const body = request.postData();
    const response = await send({path: url.pathname, headers, body});
    if (body) posts.push({event: JSON.parse(body), status: response.status,
      csrf: Boolean(headers["x-csrf-token"])});
    await route.fulfill(response);
  });

  const view = page.locator("#document .remote");
  const read = view.getByRole("button", {name: "View remote devices"});
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  await page.goto(origin + path);
  await read.waitFor();
  assert.equal(await view.count(), 1);
  assert.equal(posts.length, 0);
  await chooseView(page);
  await view.getByText("Hardware not verified", {exact: true}).waitFor();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].event.id, "remote.view");
  assert.deepEqual(posts[0].event.request, {});
  assert.ok(posts[0].csrf);
  assert.equal(posts[0].status, 200);
  const first = await send({expected: "operator"});
  assert.equal(first.calls, 2);
  assert.deepEqual(JSON.parse(await raw.textContent()), first.result);
  assert.equal(await view.locator("article").count(), 2);
  assert.equal(await view.getByText("Disconnected", {exact: true}).count(), 1);
  assert.match(await view.textContent(), /Operator.*Read only/);
  assert.equal(await view.locator("input, textarea, dialog").count(), 0);
  assert.ok(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
    document.querySelector("#document .remote").getBoundingClientRect().top));
  const proof = await page.screenshot();

  await send({health: "alive"});
  await read.press("Enter");
  await view.getByText("Ready", {exact: true}).waitFor();
  const second = await send({expected: "operator"});
  assert.equal(posts.length, 2);
  assert.equal(second.calls, 4);
  assert.notDeepEqual(second.result, first.result);
  assert.deepEqual(JSON.parse(await raw.textContent()), second.result);

  await page.setExtraHTTPHeaders({"X-Forwarded-For": "192.0.2.1"});
  await page.reload();
  await read.waitFor();
  await chooseView(page);
  await view.getByText("Ready", {exact: true}).waitFor();
  const viewer = await send({expected: "viewer"});
  assert.equal(posts.length, 3);
  assert.equal(viewer.calls, 6);
  assert.deepEqual(JSON.parse(await raw.textContent()), viewer.result);
  assert.match(await view.textContent(), /Viewer.*Read only.*Port names are hidden/);
  assert.doesNotMatch(await view.textContent(), /USB-/);
  assert.equal(await view.locator("article").count(), 2);
  assert.equal(await view.locator("a, input, textarea, dialog").count(), 0);
  assert.equal(await view.getByRole("button").count(), 1);

  await send({replace: true});
  await chooseView(page);
  await view.getByText(/Status unavailable/).waitFor();
  assert.equal(posts[3].status, 409);
  assert.equal(await raw.textContent(), "");
  assert.equal(await view.locator("article").count(), 0);
  assert.equal((await send({expected: "viewer"})).calls, 6);

  const {documentId, revision} = posts[2].event;
  await page.evaluate(update => window.workspace.update(update), {documentId, revision: revision + 1});
  assert.equal(await raw.textContent(), "");
  await read.click();
  await view.getByText(/Status unavailable/).waitFor();
  assert.equal(posts[4].status, 409);
  assert.equal((await send({expected: "viewer"})).calls, 6);
  assert.equal(await view.locator("article").count(), 0);
  await read.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await view.count(), 0);
  assert.equal(posts.length, 5);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_REMOTE_PROOF) {
    await writeFile(process.env.WIRE_REMOTE_PROOF, proof);
  }
});
