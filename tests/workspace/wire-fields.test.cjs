"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

function desktop(t, ...args) {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_fields", ...args], {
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

async function viewer(t, ...args) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const send = desktop(t, ...args);
  const {path} = await send({});
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const address = url.pathname + url.search;
    const asset = url.pathname.startsWith("/work/assets/") && !url.search;
    if (url.origin !== origin ||
        !(asset || [path, path + "&pane=protocols", "/api/work/commands",
          "/api/work/invoke", "/api/work/query"].includes(address))) {
      errors.push(address);
      return route.abort();
    }
    const headers = request.headers();
    const body = request.postData();
    const response = await send({path: address, headers, body});
    if (body && address === "/api/work/invoke") {
      posts.push({event: JSON.parse(body), status: response.status,
        reply: JSON.parse(response.body), csrf: Boolean(headers["x-csrf-token"])});
    }
    await route.fulfill(response);
  });

  return {page, origin, path, posts, send, errors};
}

test("A scrollbar jump shows the frame at that position", async t => {
  const {page, origin, path} = await viewer(t, "large");
  await page.goto(origin + path);
  const grid = page.getByRole("grid", {name: "Packets", exact: true});
  await grid.getByRole("gridcell").first().waitFor();
  await grid.evaluate(el => { el.scrollTop = el.scrollHeight * 0.45; });
  await page.waitForFunction(() => {
    const row = document.querySelector('.packet-list [role=row]:has([role=gridcell])');
    return Number(row?.ariaRowIndex) > 130;
  });
  const row = grid.getByRole("row").filter({has: page.getByRole("gridcell")}).first();
  assert.equal(Number(await row.getByRole("gridcell").first().innerText()),
    Number(await row.getAttribute("aria-rowindex")) - 1);
});

test("The selected frame distinguishes captured bytes from bytes shown", async t => {
  const {page, origin, path} = await viewer(t, "large");
  await page.goto(origin + path);
  await page.getByRole("gridcell", {name: "1", exact: true}).first().click();
  await page.locator(".packet-dump").getByText("0ff0", {exact: true}).waitFor();
  assert.match(await page.locator(".packet-details h2").last().innerText(), /904 bytes not shown/);
});

test("Protocols shows a selected frame of the authorized capture", async t => {
  const {page, origin, path, posts, errors} = await viewer(t);
  const response = await page.goto(origin + path + "&pane=protocols");
  assert.equal(response.status(), 200);
  await page.getByRole("button", {name: "Show frames", exact: true}).click();
  await page.getByRole("button", {name: "Frame 2", exact: true}).click();
  const pane = page.getByRole("region", {name: "Protocols", exact: true});
  await pane.getByText(/Frame 2 .* bytes captured/).waitFor();
  await pane.getByRole("treeitem", {name: /ipv4\.src/}).click();
  assert.equal(await pane.getByRole("gridcell", {selected: true}).count(), 4);
  assert.match(await pane.locator(".protocols-selection").innerText(), /10\.0\.0\.3/);
  assert.ok(posts.every(post => post.csrf && post.status === 200));
  assert.deepEqual(errors, []);
});

test("Decoded fields follow the display filter and link each field to its bytes", async t => {
  const {page, origin, path, posts, send, errors} = await viewer(t);
  const show = page.getByRole("button", {name: "Show frames", exact: true});
  const list = page.getByRole("table", {name: "Frames with decoded fields"});
  const filter = page.getByLabel("Display filter");
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const listed = () => list.locator("tbody tr").evaluateAll(rows => rows.map(row => row.dataset.frame));
  const rawMatches = async index =>
    assert.deepEqual(JSON.parse(await raw.textContent()), posts[index].reply.result);

  await page.goto(origin + path);
  await show.waitFor();
  assert.equal(posts.length, 0);
  await show.focus();
  await page.keyboard.press("Enter");
  await list.waitFor();
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].event.request, {expression: "", cursor: "", frame: 0});
  assert.ok(posts[0].csrf && posts[0].status === 200);
  await rawMatches(0);
  assert.deepEqual(await listed(), ["1", "2", "3"]);
  assert.match(await page.locator("#document").textContent(), /Frames 1–3 of 3 matching/);

  await filter.fill("udp.dst_port == 123");
  await filter.press("Enter");
  await page.waitForFunction(() => document.querySelectorAll('[aria-label="Frames with decoded fields"] tbody tr').length === 1);
  assert.equal(posts[1].event.id, "context.filter");
  await rawMatches(1);
  assert.deepEqual(await listed(), ["2"]);
  await filter.fill("udp.dst_port == 53");
  await filter.press("Enter");
  await page.waitForFunction(() => document.querySelector('[aria-label="Frames with decoded fields"] tbody tr')?.dataset.frame === "1");
  assert.equal(posts.length, 3);
  assert.notDeepEqual(posts[2].reply.result.page, posts[1].reply.result.page);

  await filter.fill("udp.dst_port ==");
  await filter.press("Enter");
  const diagnostic = page.locator("#wire-fields-diagnostic");
  await diagnostic.getByText(/At character 16/).waitFor();
  assert.equal(posts.length, 4);
  assert.equal(posts[3].reply.result.valid, false);
  assert.equal(await filter.getAttribute("aria-invalid"), "true");
  assert.deepEqual(await filter.evaluate(input => [input.selectionStart, input.selectionEnd]), [15, 15]);
  assert.match(await diagnostic.textContent(), /Showing results for udp\.dst_port == 53/);
  assert.deepEqual(await listed(), ["1"]);

  await list.getByRole("button", {name: "Frame 1"}).focus();
  await page.keyboard.press("Enter");
  const source = page.getByRole("treeitem", {name: /ipv4\.src/});
  await source.waitFor();
  assert.equal(posts.length, 5);
  assert.deepEqual(posts[4].event.request, {expression: "udp.dst_port == 53", cursor: "", frame: 1});
  await rawMatches(4);
  await source.click();
  const marked = page.locator('[aria-label="Bytes in hex and ASCII"] [aria-selected="true"]');
  assert.deepEqual(await marked.allTextContents(), ["0a", "00", "00", "01"]);
  assert.equal((await send({})).calls, 2);
  const proof = await page.screenshot();

  await filter.fill("udp.dst_port == 65535");
  await filter.press("Enter");
  await page.getByText(/No frames match .* in the capture/).waitFor();
  assert.equal(await source.count(), 0);
  assert.equal(await marked.count(), 0);

  await send({retire: true});
  await show.press("Enter");
  await page.getByText("Fields unavailable. Open the capture again from Packets.").waitFor();
  assert.equal(posts.length, 7);
  assert.equal(posts[6].status, 403);
  assert.equal((await send({})).calls, 2);

  await show.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await list.count(), 0);
  assert.equal(posts.length, 7);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_FIELDS_PROOF) await writeFile(process.env.WIRE_FIELDS_PROOF, proof);
});
