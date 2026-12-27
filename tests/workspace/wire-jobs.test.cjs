"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

function flask() {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_jobs"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const exit = once(child, "exit");
  let queue = Promise.resolve();
  return {
    request(data) {
      queue = queue.then(async () => {
        child.stdin.write(JSON.stringify(data) + "\n");
        const line = await lines.next();
        assert.ok(!line.done, "Flask client ended");
        return JSON.parse(line.value);
      });
      return queue;
    },
    async close() {
      child.stdin.end();
      assert.equal((await exit)[0], 0);
    }
  };
}

async function choose(page, labels) {
  await page.keyboard.press("F10");
  for (const name of labels) {
    await page.getByRole("menuitem", {name, exact: typeof name === "string"}).focus();
    await page.keyboard.press("Enter");
  }
}

test("review current work and request one safe stop through the mounted Jobs pane", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = flask();
  t.after(async () => {
    await browser.close();
    await app.close();
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  const origin = "https://workspace.invalid";
  const path = "/work/devices/firmware?pane=jobs";
  const posts = [];
  let last;
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const pagePath = url.pathname + url.search;
    const describe = pagePath === "/api/work/describe?page=firmware" && req.method() === "GET";
    if (url.origin !== origin || !(describe || url.pathname.startsWith("/work/assets/") ||
        [path, "/static/vendor/socket.io.min.js", "/api/work/commands", "/api/work/invoke"]
          .includes(pagePath))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const body = req.postData();
    const headers = req.headers();
    const response = await app.request({path: pagePath, headers, body});
    if (describe) assert.equal(response.status, 200);
    // Other panels on the Firmware page send their own reads; count only this panel's.
    const id = body && JSON.parse(body).id;
    if (["firmware-jobs.refresh", "firmware-jobs.stop", "firmware-jobs.cancel"].includes(id)) {
      posts.push({event: JSON.parse(body), headers, reply: JSON.parse(response.body)});
    }
    if (body) last = JSON.parse(response.body);
    await route.fulfill(response);
  }, {socket: true});

  const peer = await require("./jobs-peer.cjs")(page, origin, app);
  page.setDefaultNavigationTimeout(45000);
  page.setDefaultTimeout(10000);
  async function progress(percent) {
    const event = await app.request({progress: percent});
    peer.send("42" + JSON.stringify([event.name, ...event.args]));
    return event.args[0];
  }
  await page.goto(origin + path);
  // Replies are tables first; the raw reply is behind the Raw toggle.
  await page.locator(".ws-raw-toggle").click();
  const raw = page.locator(".work-results pre");
  const report = page.getByRole("table", {name: "Port review"});
  const jobs = page.locator(".firmware-jobs").filter({has: report});
  const events = page.getByLabel("Raw progress");
  const hint = page.getByRole("status").filter({hasText: /Progress connected/});
  await report.waitFor();
  await hint.first().waitFor();
  assert.equal(peer.connections, 1);
  assert.equal(await report.count(), 1);
  assert.equal(posts.length, 1);
  // The panel that starts work reads the boards and firmware beside this one. The raw reply
  // is the last reply the page drew.
  await page.getByRole("combobox", {name: "Board"}).locator("option", {hasText: "USB-A"})
    .waitFor({state: "attached"});
  assert.deepEqual(JSON.parse(await raw.textContent()), last.result);
  assert.deepEqual(posts[0].reply.result.ports.map(row => row.busy), [true, true, false]);
  assert.match(await report.textContent(), /reading.*WRITES.*ERASES/);
  assert.equal(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
    document.querySelector(".firmware-jobs").getBoundingClientRect().top), true);

  const first = await progress(37);
  await events.filter({hasText: /37/}).waitFor();
  const frame = JSON.parse(await events.textContent());
  assert.deepEqual(frame, {event: "flash_progress", data: {...first,
    message: "[withheld]", path: "[withheld]"}});
  assert.doesNotMatch(await page.locator("#document").textContent(), /private-/);
  const port = page.getByLabel("Job port");
  await port.selectOption("USB-B");
  const work = page.getByLabel("Job ID", {exact: true});
  assert.equal(await page.locator("#firmware-job-ids option").first().getAttribute("value"), first.flash);
  await work.fill("1234abcd");
  const button = page.getByRole("button", {name: /Request safe stop/});
  assert.equal(await button.isEnabled(), true);
  if (process.env.WIRE_JOBS_PROOF) await page.screenshot({path: process.env.WIRE_JOBS_PROOF});
  await choose(page, ["Run", "Devices", "Firmware", "Jobs", /^Request safe stop/]);
  await raw.filter({hasText: /cancel_requested/}).waitFor();
  assert.equal(posts.length, 2);
  const sent = posts[1];
  assert.equal(sent.event.id, "firmware-jobs.stop");
  assert.deepEqual(sent.event.request, {port: "USB-B", work: "1234abcd"});
  assert.deepEqual(JSON.parse(await raw.textContent()), sent.reply.result);
  assert.match(await jobs.textContent(), /Stop requested.*unknown/);
  const counts = await app.request({counts: true});
  assert.equal(counts.cancel, 1);
  assert.equal(counts.stop, true);
  const stale = await app.request({path: "/api/work/invoke", headers: sent.headers,
    body: JSON.stringify({...sent.event, documentId: "expired"})});
  assert.equal(stale.status, 409);
  assert.deepEqual(await app.request({counts: true}), counts);

  const exit = await progress(100);
  await events.filter({hasText: /verified/}).waitFor();
  assert.deepEqual(JSON.parse((await events.textContent()).split("\n")[1]).data,
    {...exit, message: "[withheld]", path: "[withheld]"});
  assert.match(await jobs.textContent(), /Board state unknown/);
  assert.equal(await button.isDisabled(), true);
  await progress(52);
  await events.filter({hasText: /"percent":52/}).waitFor();
  assert.equal(await button.isDisabled(), true);
  const burst = await app.request({burst: true});
  for (const event of burst) peer.send("42" + JSON.stringify([event.name, ...event.args]));
  await page.getByText("Dropped 1 earlier progress record").waitFor();
  const kept = (await events.textContent()).split("\n").map(line => JSON.parse(line));
  assert.equal(kept.length, 128);
  assert.equal(kept[0].data.done, true);
  assert.deepEqual(kept.slice(2).map(frame => frame.data), burst.map(event => event.args[0]));
  const state = jobs.locator(".fj-notice");
  assert.equal(await state.textContent(), "Board state unknown. Check the board before retrying.");
  const words = [
    "The tool was stopped. No write was observed; whether the board changed is not known.",
    "The tool was stopped. Whether the board changed is not known.",
    "The tool ended without a result. No write was observed; whether the board changed is not known.",
    "The tool ended without a result. Whether the board changed is not known.",
    "The app stopped a program the tool started. Whether the board changed is not known.",
    "The app could not see the tool end, and it may still hold the port. No write was observed so far; whether the board changed is not known.",
    "The app could not see the tool end, and it may still hold the port. Whether the board changed is not known.",
  ];
  const unknown = "Board state unknown. Check the board before retrying.";
  const results = [
    ...words.map(message => ["erase_progress", {started: null, message}, message]),
    ["erase_progress", {busy: true}, unknown],
    ["erase_progress", {started: false}, "Nothing was erased."],
    ["erase_progress", {started: true, success: true}, "Erase tool finished. Board contents unverified."],
    ["restore_progress", {wrote: null, message: words[0] + " /private-path"}, unknown],
    ["erase_progress", {started: null, message: words.at(-1) + " /private-path"}, unknown],
    ["flash_progress", {wrote: null, message: "[withheld]", masked: words[0]}, unknown],
    ["flash_file_progress", {wrote: null, message: "private-serial " + words[1]}, unknown],
    ["flash_progress", {wrote: true, message: "/private-path/abcd1234"}, unknown],
    ["flash_busy", {}, "Busy. This job did not start."],
    ["backup_progress", {success: true, message: "private-name"}, "Backup saved."],
    ["cyd_progress", {message: "Panel identified."}, "Panel identified."],
  ];
  const key = i => (0xabc00000 + i).toString(16);
  for (const [i, [channel, data]] of results.entries()) {
    const field = channel === "flash_progress" || channel === "flash_busy" ? "flash" : "work";
    peer.send("42" + JSON.stringify([channel, {port: "USB-B", [field]: key(i),
      done: channel !== "flash_busy", ...data}]));
  }
  await events.filter({hasText: key(results.length - 1)}).waitFor();
  for (const [i, [, , text]] of results.entries()) {
    await work.fill(key(i));
    assert.equal(await state.textContent(), text);
    assert.equal(await state.getAttribute("data-end"), "");
    assert.equal(await jobs.locator("[data-end-facts]").count(), 1);
    assert.equal(await button.isDisabled(), true);
  }
  assert.doesNotMatch(await events.textContent(), /private-|The tool|The app|Panel identified/);
  assert.match(await events.textContent(), /\[withheld\]/);
  assert.doesNotMatch(await page.locator("#document").innerText(), /private-/);
  await work.fill(key(0));
  peer.send("42" + JSON.stringify(["erase_progress", {port: "USB-B", work: key(0), percent: 98}]));
  await events.filter({hasText: /"percent":98}}$/}).waitFor();
  assert.equal(await state.textContent(), words[0]);
  await page.setViewportSize({width: 420, height: 680});
  assert.ok(await state.evaluate(node => node.scrollWidth <= node.clientWidth &&
    getComputedStyle(node).textOverflow !== "ellipsis"));
  await page.setViewportSize({width: 1280, height: 800});
  for (const event of burst) peer.send("42" + JSON.stringify([event.name, ...event.args]));
  await events.filter({hasText: /"timestamp":125}}$/}).waitFor();
  assert.doesNotMatch(await state.textContent(), /The tool/);
  await work.fill(key(results.length - 1));
  assert.equal(await state.textContent(), "Panel identified.");
  await peer.close();
  await page.getByText(/Progress lost/).first().waitFor();
  await hint.first().waitFor();
  assert.equal(peer.connections, 2);
  await app.request({replace: true});
  await page.getByRole("button", {name: "Refresh jobs"}).click();
  await raw.filter({hasText: /observed_at/}).waitFor();
  assert.equal(posts.length, 3);
  assert.notEqual(posts[2].reply.result.ports[1].id, posts[0].reply.result.ports[1].id);
  assert.equal(await work.inputValue(), "");
  assert.equal(await port.inputValue(), "");
  const remaining = (await events.textContent()).split("\n").map(line => JSON.parse(line));
  assert.doesNotMatch(await state.textContent(), /Panel identified/);
  assert.deepEqual(remaining.map(frame => frame.data), burst.map(event => event.args[0]));
  assert.equal(await button.isDisabled(), true);
  await button.evaluate(node => {
    const refresh = node.closest(".firmware-jobs").querySelector("button");
    window.workspace.destroy();
    refresh.click();
    node.click();
  });
  assert.equal(await report.count(), 0);
  assert.equal(posts.length, 3);
  assert.equal((await app.request({counts: true})).cancel, 1);
  assert.deepEqual(errors, []);
});
