"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const path = "/work/reports/diagnostics";
const action = "Preview local report";

function desktop(t) {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_diagnostics"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const closed = once(child, "close");
  const responses = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    child.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  return async message => {
    child.stdin.write(JSON.stringify(message) + "\n");
    const line = await responses.next();
    assert.ok(!line.done, "Flask test client closed");
    return JSON.parse(line.value);
  };
}

async function chooseReport(page) {
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Reports", "Diagnostics", action]) {
    const item = page.getByRole("menuitem", {name, exact: true});
    const steps = await item.evaluate(node => Array.from(node.parentNode.children).indexOf(node));
    await page.keyboard.press("Home");
    for (let i = 0; i < steps; i++) {
      await page.keyboard.press(name === "Tools" ? "ArrowRight" : "ArrowDown");
    }
    assert.ok(await item.evaluate(node => node === document.activeElement), name);
    await page.keyboard.press("Enter");
  }
}

async function diagnostics(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const send = desktop(t);
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 1000}});
  page.setDefaultTimeout(10000);
  const errors = [];
  const posts = [];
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
    const response = await send({path: url.pathname, method: request.method(), headers, body});
    if (url.pathname === "/api/work/invoke") {
      posts.push({event: JSON.parse(body), csrf: Boolean(headers["x-csrf-token"]),
        status: response.status, result: JSON.parse(response.body).result});
    }
    await route.fulfill(response);
  });
  return {page, send, posts, errors};
}

test("one local report per action, raw evidence first, changed, missing and stale boards", async t => {
  const {page, send, posts, errors} = await diagnostics(t);
  const time = await send({time: true});
  await page.goto(origin + path);
  const read = page.getByRole("button", {name: action, exact: true});
  const expected = page.getByRole("textbox", {name: "Expected builds"});
  const observed = page.getByRole("textbox", {name: "Observed builds"});
  const raw = page.locator("#work-raw");
  const report = page.getByRole("region", {name: "Local report"});
  const fleet = page.getByRole("region", {name: "Fleet comparison"});
  await read.waitFor();
  assert.equal(await read.count(), 1);
  assert.equal(posts.length, 0);
  await expected.fill("A relay 2.0 1.1\nB relay 2.0 -");
  await observed.fill("A relay 2.0 - " + time + " verified\nB relay 2.0 - " + time + " verified");
  await read.focus();
  await chooseReport(page);
  await fleet.getByText("No differences", {exact: true}).waitFor();
  assert.equal(posts.length, 1);
  assert.ok(posts[0].csrf && posts[0].event.registryRevision && posts[0].event.documentId);
  assert.equal(posts[0].event.id, "diagnostics.summary");
  assert.equal(posts[0].event.request.observed, await observed.inputValue());
  assert.deepEqual(JSON.parse(await raw.textContent()), posts[0].result);
  assert.equal(await report.locator("pre").textContent(), posts[0].result.report.text);
  await observed.fill("A relay 2.1 - " + time + " verified");
  assert.equal(await raw.textContent(), "");
  assert.equal(await fleet.count(), 0);
  await read.press("Enter");
  await fleet.getByText(/Expected 2\.0.*Observed 2\.1/).waitFor();
  assert.match(await fleet.textContent(), /Missing/);
  assert.match(await fleet.textContent(), /Radio revision.*Unknown/);
  assert.equal(posts.length, 2);
  assert.deepEqual(await send({counts: true}), [2, 2]);
  assert.notDeepEqual(posts[0].result.fleet, posts[1].result.fleet);
  assert.deepEqual(JSON.parse(await raw.textContent()), posts[1].result);
  assert.equal(await report.locator("pre").textContent(), posts[1].result.report.text);
  assert.doesNotMatch(await page.locator("#document").textContent(), /private-example|USB-/);
  assert.ok(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Fleet comparison"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  assert.ok(await report.isVisible() && await fleet.isVisible());
  if (process.env.WIRE_DIAGNOSTICS_PROOF) {
    await page.screenshot({path: process.env.WIRE_DIAGNOSTICS_PROOF});
  }
  await expected.fill("private-example relay 2.0 -");
  await observed.fill("private-example private-example private-example - " + time + " verified");
  await read.click();
  await fleet.getByText(/Values withheld/).waitFor();
  assert.deepEqual(JSON.parse(await raw.textContent()), posts[2].result);
  assert.match(await raw.textContent(), /\[withheld\]/);
  for (const output of [raw, report, fleet]) {
    assert.doesNotMatch(await output.textContent(), /private-example/);
  }
  assert.deepEqual(await send({counts: true}), [3, 3]);
  await send({change: true});
  await read.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /Refused/})
    .waitFor({state: "attached"});
  assert.deepEqual(posts.map(p => p.status), [200, 200, 200, 409]);
  assert.deepEqual(await send({counts: true}), [3, 3]);
  assert.equal(await raw.textContent(), "");
  assert.equal(await fleet.count(), 0);
  await read.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await read.count(), 0);
  assert.equal(posts.length, 4);
  assert.deepEqual(errors, []);
});

test("blank builds show feed readers and refresh their counts once per preview", async t => {
  const {page, send, posts, errors} = await diagnostics(t);
  await page.goto(origin + path);
  const read = page.getByRole("button", {name: action, exact: true});
  const feed = page.getByRole("region", {name: "Feed readers"});
  const fleet = page.getByRole("region", {name: "Fleet comparison"});
  const report = page.getByRole("region", {name: "Local report"});
  const raw = page.locator("#work-raw");
  const expected = page.getByRole("textbox", {name: "Expected builds"});

  async function preview(number) {
    await read.focus();
    if (number === 1) await chooseReport(page);
    else await read.press("Enter");
    await fleet.getByText("Enter expected builds to compare reports.", {exact: true}).waitFor();
    assert.equal(posts.length, number);
    const {event, result} = posts.at(-1);
    assert.deepEqual(event.request, {expected: "", observed: ""});
    assert.deepEqual(result.fleet.boards, []);
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.equal(await report.locator("pre").textContent(), result.report.text);
    assert.equal(await feed.count(), 1);
    assert.ok(await feed.isVisible());
    return result.feed;
  }

  assert.equal(await preview(1), null);
  assert.deepEqual(await feed.locator("p").allTextContents(), [
    "Feed unavailable. The app could not read its feed counts."
  ]);
  await send({readers: []});
  assert.deepEqual((await preview(2)).handlers, []);
  assert.deepEqual(await feed.locator("p").allTextContents(), [
    "No feed readers. A reader is listed while the work that reads the feed runs."
  ]);
  const inline = {name: "inline", queue: 0, at_close: null, raw: false, waiting: 0,
    waiting_bytes: 0, dropped: 0, raw_dropped: 0, late: 3, lost: 0, calls: 2, failed: 0,
    in_flight: 0, slowest_ms: 4};
  const mailbox = {...inline, name: "road", queue: 8, at_close: "drop", raw: true, waiting: 7,
    waiting_bytes: 12345, dropped: 6, raw_dropped: 5, lost: 4, calls: 21, failed: 2,
    in_flight: 1, slowest_ms: 12.36};
  const held = {...inline, name: "<b>held</b>", queue: 1, at_close: "drain", late: 0,
    calls: 1, in_flight: 1, slowest_ms: 0};
  const readers = [mailbox, inline, held];
  await send({readers});
  assert.deepEqual(await preview(3), {mailbox_bytes: 8388608, handlers: readers});
  assert.equal(await feed.locator("p.ws-secondary").textContent(),
    "Counts are since each reader started listening. A reader that was closed stays " +
    "listed until its last call returns. Preview again to refresh.");
  assert.deepEqual(await feed.locator("dl dt").allTextContents(), readers.map(row => row.name));
  assert.equal(await feed.locator("b").count(), 0);
  const descriptions = feed.locator("dl dd");
  const warning = "Lost records or failed calls";
  const lines = [
    [warning, "Mailbox · 7 of 8 records · 12345 of 8388608 bytes counted · drops at close",
      "Calls · 21 started · 1 running · 2 failed · slowest 12.4 ms",
      "Records let go for want of room · 6", "Records for a closed session · 3",
      "Records never handed over at close · 4", "Lines left out, record still handed over · 5"],
    ["Inline, no mailbox", "Calls · 2 started · 0 running · 0 failed · slowest 4 ms",
      "Records let go for want of room · 0", "Records for a closed session · 3",
      "Records never handed over at close · 0", "Lines left out, record still handed over · 0"],
    ["Mailbox · 0 of 1 records · 0 of 8388608 bytes counted · drains at close",
      "Calls · 1 started · 1 running · 0 failed · none finished yet",
      "Records let go for want of room · 0", "Records for a closed session · 0",
      "Records never handed over at close · 0", "Lines left out, record still handed over · 0"]
  ];
  assert.deepEqual(await descriptions.allTextContents(), lines.map(row => row.join("\n")));
  assert.deepEqual(await feed.locator("dd.ws-warning").allTextContents(), [lines[0].join("\n")]);

  await expected.fill("A");
  assert.equal(await feed.count(), 0);
  assert.equal(await raw.textContent(), "");
  await expected.fill("");
  const changed = ["dropped", "lost", "raw_dropped", "failed"].map(key => ({
    ...mailbox, dropped: 0, lost: 0, raw_dropped: 0, failed: 0, [key]: 1
  }));
  await send({readers: changed});
  assert.deepEqual((await preview(4)).handlers, changed);
  assert.equal(await feed.locator("dd.ws-warning").count(), 4);
  const refreshed = await descriptions.allTextContents();
  assert.ok(refreshed.every(text => text.startsWith(warning + "\n")));
  assert.match(refreshed[0], /Records let go for want of room · 1\n/);
  assert.match(refreshed[1], /Records never handed over at close · 1\n/);
  assert.match(refreshed[2], /Lines left out, record still handed over · 1$/);
  assert.match(refreshed[3], /1 failed · slowest 12.4 ms/);
  assert.deepEqual(await send({counts: true}), [4, 4]);
  assert.deepEqual(errors, []);
});
