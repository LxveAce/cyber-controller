"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

async function mount(t) {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_trip"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(7000);
  const origin = "https://workspace.invalid";
  const errors = [];
  const posts = [];
  const driveReads = new Set();
  const network = {denied: false, hold: null};
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) {
      errors.push(url.origin);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    if (network.denied) headers.Forwarded = "for=192.0.2.1";
    const data = req.postData();
    const event = url.pathname === "/api/work/invoke" ? JSON.parse(data) : null;
    if (event && !driveReads.has(event.id)) {
      errors.push("Unexpected command: " + event.id);
      return route.abort();
    }
    app.stdin.write(JSON.stringify({path: url.pathname, method: req.method(), headers, data}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, event?.id || url.pathname);
    const response = JSON.parse(line.value);
    if (url.pathname === "/api/work/commands") {
      for (const {id, page: owner, dangerClass} of JSON.parse(response.body).commands) {
        if (owner === "drive" && dangerClass.length === 1 && dangerClass[0] === "READ") {
          driveReads.add(id);
        }
      }
    } else if (event) {
      posts.push({event, reply: JSON.parse(response.body), status: response.status});
    }
    if (event?.id === "drive.summary" && network.hold) await network.hold(JSON.parse(response.body));
    await route.fulfill(response);
  });

  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Saved positions", exact: true})});
  const row = name => page.getByRole("gridcell", {name, exact: true});
  const report = page.getByRole("button", {name: "Open drive report", exact: true});
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const checks = () => posts.filter(post => post.event.id === "drive.positions");
  async function verified(text) {
    await panel.getByRole("status").filter({hasText: text}).waitFor();
    const {event, reply, status} = checks().at(-1);
    assert.equal(status, 200);
    const result = JSON.parse(await raw.textContent());
    assert.deepEqual(result, reply.result);
    assert.equal(result.record, event.request.record);
    assert.equal(await panel.getByRole("listitem").count(), result.rows.length);
    return result;
  }
  // The first load waits for the app to start, which a busy machine makes slow.
  await page.goto(origin + "/work/capture/drive", {timeout: 30000});
  await page.getByText(/USB-A is ready/).waitFor();
  assert.equal(await report.count(), 1);
  const picker = page.getByRole("group", {name: "Saved drives"}).getByRole("combobox");
  const record = name => picker.locator("option").filter({hasText: name}).getAttribute("value");
  return {page, panel, row, report, raw, checks, verified, picker, record, posts, errors, network,
    driveReads};
}

test("Drive checks two saved board streams, gaps, interruption and refusal without starting", async t => {
  const {page, panel, row, report, raw, checks, verified, picker, record, posts, errors, network,
    driveReads} = await mount(t);
  async function menu() {
    const response = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
      r.request().postDataJSON().id === "drive.positions");
    await page.keyboard.press("F10");
    for (const name of ["Tools", "Capture", "Drive", "Check saved positions"]) {
      await page.getByRole("menuitem", {name, exact: true}).focus();
      await page.keyboard.press("Enter");
    }
    return (await response).status();
  }

  await row("Interrupted drive").click();
  const interrupted = await verified("2 unplaced");
  assert.ok(interrupted.recordingInterrupted && interrupted.partial);
  assert.equal(await page.locator("#command-announcement").textContent(), "");
  assert.match(await panel.innerText(), /Recording interrupted/);
  assert.equal(await panel.getByText("Unplaced · No fix", {exact: true}).count(), 2);
  assert.equal(await menu(), 200);
  assert.equal(checks().at(-1).event.request.record, interrupted.record);

  await row("Return leg").click();
  const second = await verified("2 placed");
  assert.equal(second.partial, false);
  assert.match(await panel.innerText(), /10, 15/);
  assert.equal(await menu(), 200);
  assert.equal(checks().at(-1).event.request.record, second.record);

  const crossing = await record("River crossing");
  await picker.selectOption(crossing);
  await report.click();
  const first = await verified("5 placed");
  assert.equal(first.record, crossing);
  assert.equal(posts.find(p => p.event.id === "drive.summary").reply.result.state, "withheld");
  assert.equal(first.boards, 2);
  assert.deepEqual(first.rows.map(r => r.reason), ["placed", "placed", "poor_accuracy", "stale",
    "gap", "placed", "placed", "no_position", "placed"]);
  assert.deepEqual([first.dropped, first.damaged, first.withheld], [2, 1, 1]);
  assert.ok(first.rows[1].segment < first.rows[5].segment);
  assert.ok(first.rows[5].segment < first.rows[8].segment);
  for (const s of ["Partial journey", "Board 1", "Board 2", "Stale fix", "Track gap",
    "Poor or unknown accuracy", "Position lost", "2 dropped", "1 damaged", "1 withheld"]) {
    assert.ok((await panel.innerText()).includes(s), s);
  }
  assert.doesNotMatch(await raw.textContent(), /private-name|02:01:02/);
  await page.locator(".ws-raw-toggle").click();
  assert.ok(await raw.isVisible());
  assert.ok(await raw.evaluate((node, panel) => node.compareDocumentPosition(panel) &
    Node.DOCUMENT_POSITION_FOLLOWING, await panel.elementHandle()));
  await page.locator(".ws-raw-toggle").click();
  await panel.scrollIntoViewIfNeeded();
  const proof = await page.screenshot();

  network.denied = true;
  assert.equal(await menu(), 403);
  await panel.getByText(/Positions unavailable/).waitFor();
  assert.equal(await raw.textContent(), "");
  assert.equal(await panel.getByRole("listitem").count(), 0);
  const previous = checks().length;
  const refused = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
    r.request().postDataJSON().id === "drive.positions");
  await row("Return leg").click();
  assert.equal((await refused).status(), 403);
  assert.equal(checks().length, previous + 1);
  await panel.getByText(/Positions unavailable/).waitFor();
  assert.equal(await panel.getByRole("listitem").count(), 0);
  assert.equal(await raw.textContent(), "");
  assert.equal(checks().at(-1).status, 403);
  assert.ok(checks().at(-1).reply.refused);
  assert.equal(posts.filter(p => p.event.id === "drive.summary").length, 1);
  if (driveReads.has("drive.power")) {
    assert.equal(posts.find(p => p.event.id === "drive.power")?.reply.result?.kind, "powerReview");
  }
  assert.ok(!posts.some(p => p.event.id === "drive.begin" || p.event.id === "drive.protect"));
  assert.deepEqual(errors, []);
  if (process.env.WIRE_TRIP_PROOF) await writeFile(process.env.WIRE_TRIP_PROOF, proof, {flag: "wx"});
});

test("A late drive report leaves the drive chosen after it in place", async t => {
  const {page, panel, row, report, raw, checks, verified, picker, record, errors, network} = await mount(t);
  const summary = page.getByRole("group", {name: "Saved drives"}).locator("p");
  const positions = panel.getByRole("status");
  const path = ["File", "Capture", "Drive", "Open drive report"];
  const item = name => page.getByRole("menuitem", {name, exact: true});
  const routes = {
    "the page button": () => report.click(),
    "the menu by keyboard": async () => {
      await page.keyboard.press("F10");
      for (const name of path) {
        await item(name).focus();
        await page.keyboard.press("Enter");
      }
    },
    "the menu by mouse": async () => {
      for (const name of path) await item(name).click();
    },
    "the command palette": async () => {
      await page.locator("body").press("Control+K");
      await page.getByRole("combobox", {name: "Find a page or command"}).fill("Open drive report");
      await page.getByRole("option", {name: /Open drive report/}).waitFor();
      await page.keyboard.press("Enter");
    }
  };
  const crossing = await record("River crossing");
  const back = await record("Return leg");

  async function late(ask, key, state, choose) {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const arrived = new Promise(resolve => {
      network.hold = async ({result}) => {
        resolve(result);
        await gate;
      };
    });
    try {
      await picker.selectOption(key);
      const asked = page.waitForRequest(r => r.url().endsWith("/api/work/invoke") &&
        r.postDataJSON().id === "drive.summary");
      await ask();
      await asked;
      const held = await arrived;
      assert.deepEqual([held.record, held.state], [key, state]);
      await choose();
      const before = [await positions.innerText(), checks().length];
      release();
      // Every panel has heard a reply once it is in Raw, and a new check would already say so.
      await raw.filter({hasText: '"driveReport"'}).waitFor({state: "attached"});
      assert.deepEqual([await positions.innerText(), checks().length], before);
    } finally {
      network.hold = null;
      release();
    }
  }

  for (const [name, ask] of Object.entries(routes)) {
    await t.test("asked for with " + name, async () => {
      await late(ask, crossing, "withheld", async () => {
        await row("Interrupted drive").click();
        await verified("2 unplaced");
      });
      assert.match(await summary.innerText(), new RegExp(crossing));
      await ask();
      assert.equal((await verified("5 placed")).record, crossing);

      await late(ask, back, "ok", async () => {
        await row("River crossing").click();
        await verified("5 placed");
      });
      assert.match(await summary.innerText(), new RegExp(back));
      await ask();
      assert.equal((await verified("2 placed")).record, back);

      await late(ask, back, "ok", () => picker.selectOption(crossing));
      assert.equal(await summary.textContent(), "");
    });
  }
  assert.deepEqual(errors, []);
});
