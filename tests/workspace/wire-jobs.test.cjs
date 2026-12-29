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

async function openJobs(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = flask();
  t.after(async () => {
    await browser.close();
    await app.close();
  });
  const page = await browser.newPage({hasTouch: true, serviceWorkers: "block", viewport: {width: 1280, height: 800}});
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

  return {app, page, peer, posts, raw, report, jobs, events, hint, errors, progress};
}

test("review current work and request one safe stop through the mounted Jobs pane", async t => {
  const {app, page, peer, posts, raw, report, jobs, events, hint, errors, progress} = await openJobs(t);
  await jobs.locator("summary").filter({hasText: "Raw progress"}).click();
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
    ["cyd_progress", {message: "Panel identified."},
      "Panel identification is inconclusive. Firmware change unknown. Choose the panel manually."],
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
  assert.equal(await state.textContent(), results.at(-1)[2]);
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

test("CYD progress belongs to the reviewed job even without a final report", async t => {
  const {page, peer, jobs, events, errors, app, posts, report} = await openJobs(t);
  const state = jobs.locator(".fj-notice");
  const stop = jobs.getByRole("button", {name: /Request safe stop/});
  const port = "USB-B";
  const work = "bead0001";
  const send = (data, event = "cyd_progress") =>
    peer.send("42" + JSON.stringify([event, {port, work, done: true, ...data}]));
  const snapshot = posts[0].reply.result;
  snapshot.ports[1].jobs = [{kind: "cyd-detect", phase: "writing", consequence: "Firmware changes"}];
  await page.evaluate(snapshot => {
    const root = document.querySelector("#document");
    root.dispatchEvent(new CustomEvent("result", {detail: snapshot}));
  }, snapshot);
  assert.match(await report.textContent(), /cyd-detect · writing · WRITES · ERASES/);
  await page.evaluate(detail => document.querySelector("#document").dispatchEvent(
    new CustomEvent("result", {detail})), {
    kind: "firmware-start", job: "cyd-detect", port, work, deviceId: snapshot.ports[1].id
  });
  await state.filter({hasText: /No final result.*Firmware change unknown/}).waitFor();
  assert.ok(await stop.isDisabled());
  await send({work: "bead0002", status: "not_cyd", firmware_changed: true});
  await send({port: "USB-A", status: "not_cyd", firmware_changed: true});
  await send({success: true}, "backup_progress");
  await send({done: false, percent: 42});
  await events.filter({hasText: /"percent":42/}).waitFor({state: "attached"});
  assert.match(await state.textContent(), /Detecting.*Firmware change unknown/);
  assert.ok(await stop.isDisabled());
  await peer.close();
  await page.getByText(/Progress lost/).first().waitFor();
  assert.match(await state.textContent(), /No final result.*Firmware change unknown/);
  const changes = [[true, /Firmware changed.*working firmware/],
    [false, /Firmware did not change/], [undefined, /Firmware change unknown/]];
  const outcomes = [
    [{status: "cyd", variant: "cyd_2432S028"}, /ILI9341/],
    [{status: "not_cyd"}, /no CYD display/],
    [{status: "unknown"}, /inconclusive/],
    [{status: "unknown", message: "Port busy. Detection did not start."}, /Port busy/],
    [{status: "unknown", message: "Another program holds the port. The firmware state is unknown. " +
      "Check the board before retrying."}, /Another program holds the port/],
    [{status: "unknown", message: "Detection failed. The firmware state is unknown; check the board before retrying."}, /Detection failed/],
    [{status: "cyd", variant: "private-variant"}, /inconclusive/]
  ];
  let n = 0;
  const input = page.getByLabel("Job ID", {exact: true});
  for (const [data, summary] of outcomes) for (const [firmware_changed, effect] of changes) {
    const key = (0xdeed0000 + n++).toString(16);
    await send({...data, firmware_changed, work: key, label: "private-label"});
    await events.filter({hasText: key}).waitFor({state: "attached"});
    await input.fill(key);
    const text = await state.textContent();
    assert.match(text, summary);
    assert.match(text, effect);
    assert.doesNotMatch(text, /private/);
    assert.ok(await stop.isDisabled());
  }
  await input.fill(work);
  await send({status: "not_cyd", firmware_changed: false});
  await state.filter({hasText: /no CYD display.*Firmware did not change/}).waitFor();
  await send({status: "cyd", variant: "cyd_2432S028", firmware_changed: true});
  for (const event of await app.request({burst: true})) peer.send("42" + JSON.stringify([event.name, ...event.args]));
  await events.filter({hasText: /"timestamp":125}}$/}).waitFor({state: "attached"});
  assert.match(await state.textContent(), /no CYD display.*Firmware did not change/);
  assert.ok(await stop.isDisabled());
  assert.equal((await app.request({counts: true})).cancel, 0);
  assert.deepEqual(errors, []);
});

test("selected job follows, searches and exports only its masked lines", async t => {
  const {page, peer, jobs, posts, errors, events, app} = await openJobs(t);
  const port = page.getByLabel("Job port");
  const work = page.getByLabel("Job ID", {exact: true});
  const log = jobs.getByLabel("Tool output", {exact: true});
  const save = jobs.getByRole("button", {name: "Save flash log"});
  const find = jobs.getByLabel("Find", {exact: true});
  const stop = jobs.getByRole("button", {name: /Request safe stop/});
  const state = jobs.locator(".fj-notice");
  const id = "1abc1234";
  const send = (masked, extra = {}) => peer.send("42" + JSON.stringify(["flash_progress",
    {port: "USB-B", flash: id, message: "private-message", masked, ...extra}]));
  await port.selectOption("USB-B");
  await work.fill(id);
  await send(undefined, {percent: 5});
  await state.filter({hasText: /5%/}).waitFor();
  assert.equal(await log.innerText(), "No tool lines received.");
  assert.ok(await save.isDisabled());
  assert.ok(await stop.isEnabled());
  assert.ok(await events.isHidden());
  await send("Connecting to board");
  await send("wrong port", {port: "USB-A"});
  await send("wrong job", {flash: "00001111"});
  await send("Waiting for response");
  await log.filter({hasText: "Waiting"}).waitFor();
  assert.equal(await log.innerText(), "Connecting to board\nWaiting for response");
  await peer.close();
  await jobs.getByText(/Progress lost/).waitFor();
  await jobs.getByText("Progress connected").waitFor();
  const gap = "Connection lost here. Lines may be missing.";
  const error = "A fatal error occurred: No serial data received.";
  await send(error);
  await send("[hint] Check the USB cable and board connection.");
  await send("[exit 2]", {done: true, wrote: false, success: false, message: "Flash failed."});
  await state.filter({hasText: /Flash failed/}).waitFor();
  await log.filter({hasText: "[exit 2]"}).waitFor();
  const lines = ["Connecting to board", "Waiting for response", gap, error,
    "[hint] Check the USB cable and board connection.", "[exit 2]"];
  assert.equal(await log.innerText(), lines.join("\n"));
  assert.ok(await stop.isDisabled());
  assert.doesNotMatch(await events.textContent(), /masked|fatal error|private-/);
  assert.doesNotMatch(await page.locator("#document").textContent(), /private-/);
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: width === 390 ? 1024 : 900});
    await stop.evaluate(node => node.parentElement.scrollIntoView({block: "start"}));
    assert.ok(await log.evaluate(node => node.scrollWidth <= node.clientWidth));
    if (process.env.JOBLOG_PROOF) {
      await page.screenshot({path: process.env.JOBLOG_PROOF + "/failed-" + width + ".png"});
    }
  }
  await find.fill("BOARD");
  for (const [key, number] of [["Enter", 2], ["Enter", 1], ["Shift+Enter", 2]]) {
    await find.press(key);
    assert.equal(await jobs.getByText(number + " of 2").count(), 1);
    assert.equal((await log.locator("mark").innerText()).toLowerCase(), "board");
  }
  await find.fill("[EXIT 2]");
  assert.equal(await log.locator("mark").innerText(), "[exit 2]");
  await find.fill("missing value");
  await jobs.getByText("No matches").waitFor();
  const downloading = page.waitForEvent("download");
  await save.tap();
  const download = await downloading;
  assert.equal(download.suggestedFilename(), "flash-" + id + ".txt");
  assert.equal(require("node:fs").readFileSync(await download.path(), "utf8"),
    ["Port USB-B", "Job ID " + id, "0 earlier lines dropped", ...lines, await state.innerText(), ""].join("\n"));
  await work.fill("00001111");
  assert.equal(await log.innerText(), "wrong job\n" + gap);
  await port.selectOption("USB-A");
  await work.fill(id);
  assert.equal(await log.innerText(), "wrong port\n" + gap);
  await port.selectOption("USB-B");
  await work.fill("11111111");
  const more = masked => send(masked, {flash: "11111111"});
  for (let i = 0; i < 50; i++) more(i % 2 ? "Writing " + i : "Waiting " + i);
  await log.filter({hasText: "Writing 49"}).waitFor();
  await find.fill("Waiting");
  for (const message of ["Still running", "Checking"]) {
    await log.evaluate(node => { node.scrollTop = 420; });
    if (message === "Checking") await jobs.getByRole("button", {name: "Pause scroll"}).tap();
    await more(message);
    await log.filter({hasText: message}).waitFor();
    assert.equal(await log.evaluate(node => node.scrollTop), 420);
  }
  await find.press("Enter");
  assert.equal(await log.evaluate(node => node.scrollTop), 0);
  await work.fill("22222222");
  const line = (masked, extra) => send(masked, {flash: "22222222", ...extra});
  for (let i = 0; i < 300; i++) line("Writing at 0x" + i.toString(16) + " " + i + "%");
  await log.filter({hasText: "299%"}).waitFor();
  assert.equal(await log.innerText(), "Writing at 0x12b 299%");
  const different = i => "Row " + i + (i % 2 ? " odd" : " even");
  for (let i = 1; i <= 1001; i++) line(different(i));
  await log.filter({hasText: different(1001)}).waitFor();
  assert.deepEqual((await log.innerText()).split("\n"), Array.from({length: 1000}, (_, i) => different(i + 2)));
  await jobs.getByText("2 earlier lines dropped").waitFor();
  assert.equal((await events.textContent()).split("\n").length, 128);
  await jobs.getByRole("button", {name: "Pause scroll"}).tap();
  await log.evaluate(node => { node.scrollTop = 300; });
  const held = await log.evaluate(node => node.scrollTop);
  await line("<b>café</b>", {done: true, success: false, wrote: false});
  await jobs.getByText("1 new line", {exact: true}).waitFor();
  assert.equal(await log.locator("b").count(), 0);
  assert.ok(await stop.isDisabled());
  assert.ok(await log.evaluate((node, top) => node.scrollTop <= top && node.scrollTop > 0, held));
  await jobs.getByRole("button", {name: "Resume scroll"}).tap();
  assert.ok(await log.evaluate(node => node.scrollTop + node.clientHeight >= node.scrollHeight - 1));
  const full = page.waitForEvent("download");
  await save.press("Enter");
  const bytes = require("node:fs").readFileSync(await (await full).path());
  assert.ok(bytes.includes(Buffer.from("3 earlier lines dropped\n" + different(3) + "\n")));
  assert.ok(bytes.includes(Buffer.from("\n<b>café</b>\n" + await state.innerText() + "\n")));
  assert.equal(posts.length, 1);
  await app.request({replace: true});
  await jobs.getByRole("button", {name: "Refresh jobs"}).click();
  await log.filter({hasText: "No tool lines received."}).waitFor();
  await port.selectOption("USB-B");
  await work.fill(id);
  assert.ok(await save.isDisabled());
  await peer.send("42" + JSON.stringify(["restore_progress", {
    port: "USB-B", work: id, masked: "Read backup\r\nCheck contents", message: "private-path"
  }]));
  await log.filter({hasText: "Check contents"}).waitFor();
  assert.equal(await log.innerText(), "Read backup\nCheck contents");
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await log.count(), 0);
  assert.deepEqual(errors, []);
});
