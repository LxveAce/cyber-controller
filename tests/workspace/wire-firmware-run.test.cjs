"use strict";

// Devices / Firmware / Jobs: a person chooses a board and a build, reads the board, and starts a
// reviewed flash that then shows in the job list with its Stop. The app runs in a Python process
// with its flash engine faked at the boundary: no tool starts and no board is written.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const MINE = new Set(["firmware-jobs.look", "firmware-jobs.builds", "firmware-jobs.chip",
  "firmware-jobs.version", "firmware-jobs.backup", "firmware-jobs.erase",
  "firmware-jobs.flashBuild", "firmware-jobs.update", "firmware-jobs.flashFile",
  "firmware-jobs.restore", "firmware-jobs.detect"]);

function flask() {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_firmware_run"], {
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

async function jobs(t, {viaFiles = 0, loseReceipt = false} = {}) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = flask();
  t.after(async () => {
    await browser.close();
    await app.close();
  });
  const page = await browser.newPage({serviceWorkers: "block", hasTouch: true,
    viewport: {width: viaFiles || 1280, height: 900}});
  const origin = "https://workspace.invalid";
  const path = "/work/devices/firmware?pane=jobs";
  const files = "/work/devices/firmware?pane=files";
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const pagePath = url.pathname + url.search;
    const describe = pagePath === "/api/work/describe?page=firmware" && req.method() === "GET";
    if (url.origin !== origin || !(describe || url.pathname.startsWith("/work/assets/") ||
        [path, files, "/static/vendor/socket.io.min.js", "/api/work/commands", "/api/work/invoke"]
          .includes(pagePath))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const body = req.postData();
    const headers = req.headers();
    const response = await app.request({path: pagePath, headers, body});
    if (describe) assert.equal(response.status, 200);
    // The job list beside this panel sends its own reads; count only this panel's.
    if (body && MINE.has(JSON.parse(body).id)) {
      posts.push({event: JSON.parse(body), headers, status: response.status,
        reply: JSON.parse(response.body)});
      if (posts.at(-1).reply.result?.job === "cyd-detect") {
        if (loseReceipt) return route.abort();
        const events = await app.request({panelEnd: true});
        for (const event of events) await peer.send("42" + JSON.stringify([event.name, ...event.args]));
        const work = posts.at(-1).reply.result.work;
        await page.getByLabel("Raw progress").filter({hasText: work}).waitFor({state: "attached"});
      }
    }
    await route.fulfill(response);
  }, {socket: true});
  const peer = await require("./jobs-peer.cjs")(page, origin, app);
  page.setDefaultNavigationTimeout(90000);
  if (viaFiles) {
    await page.goto(origin + files);
    const link = page.getByRole("link", {name: /Detect CYD panel in Jobs/});
    await link.waitFor();
    assert.deepEqual(await app.request({asked: true}), []);
    await link.tap();
    await page.waitForURL(origin + path);
  } else await page.goto(origin + path);
  const panel = page.locator(".firmware-jobs").filter({has: page.getByLabel("Board", {exact: true})});
  const board = page.getByLabel("Board", {exact: true});
  await board.locator("option", {hasText: "USB-A"}).waitFor({state: "attached"});
  assert.deepEqual(posts.map(post => post.event.id), ["firmware-jobs.look"]);
  const look = posts[0].reply.result;
  assert.deepEqual(look.boards.map(item => item.port), ["USB-A", "USB-B"]);
  assert.doesNotMatch(JSON.stringify(look), /private-number/);

  return {app, page, posts, errors, board, panel};
}

for (const width of [390, 1280]) {
  test("review CYD detection from Files and Jobs with keys and touch at " + width, async t => {
    const {app, page, board, panel, posts, errors} = await jobs(t, {viaFiles: width});
    await page.getByText("Progress connected", {exact: true}).first().waitFor();
    const button = panel.getByRole("button", {name: /^Detect CYD panel · WRITES · ERASES/});
    assert.ok(await button.isDisabled());
    await board.selectOption("USB-A");
    const dialog = page.getByRole("dialog");
    await button.press("Enter");
    await dialog.waitFor();
    await dialog.getByRole("button", {name: "Cancel"}).tap();
    await panel.getByText("Not started.", {exact: true}).waitFor();
    assert.deepEqual(await app.request({asked: true}), []);
    await button.tap();
    await dialog.waitFor();
    await dialog.getByRole("button", {name: "Cancel"}).press("Enter");
    await panel.getByText("Not started.", {exact: true}).waitFor();
    assert.deepEqual(await app.request({asked: true}), []);
    await page.keyboard.press("F10");
    for (const name of ["Tools", "Devices", "Firmware", "Jobs", /^Detect CYD panel/]) {
      await page.getByRole("menuitem", {name, exact: typeof name === "string"}).press("Enter");
    }
    await dialog.waitFor();
    const review = await dialog.innerText();
    assert.match(review, /WRITES · ERASES.*USB-A.*marauder.*overwrites.*working firmware.*separately/s);
    assert.doesNotMatch(review, /private-number/);
    assert.ok(await dialog.evaluate(node => [node, ...node.querySelectorAll("pre")]
      .every(part => part.scrollWidth <= part.clientWidth && part.scrollHeight <= part.clientHeight)));
    assert.doesNotMatch(review, /[0-9a-f]{64}/);
    const proof = process.env.CYD_PROOF;
    if (proof) await page.screenshot({path: proof + "/review-" + width + ".png"});
    await app.request({panelError: true});
    const confirm = dialog.getByRole("button", {name: "Confirm"});
    if (width === 390) await confirm.tap();
    else await confirm.press("Enter");
    const state = page.getByRole("status").filter({hasText: /Detection failed.*Firmware change unknown/});
    await state.waitFor();
    assert.deepEqual(await app.request({asked: true}), [["detect", "USB-A"]]);
    const calls = posts.filter(post => post.event.id === "firmware-jobs.detect");
    assert.deepEqual(calls.map(post => post.status), [428, 428, 428, 200]);
    assert.deepEqual(calls.at(-1).event.request, calls.at(-2).event.request);
    assert.equal(calls.at(-1).event.request.board, posts[0].reply.result.boards[0].panelId);
    assert.equal(await page.getByLabel("Job ID", {exact: true}).inputValue(), calls.at(-1).reply.result.work);
    assert.equal(await page.getByLabel("Job port").inputValue(), "USB-A");
    assert.ok(await page.getByRole("button", {name: /Request safe stop/}).isDisabled());
    assert.ok(await state.evaluate(node => node.scrollWidth <= node.clientWidth));
    assert.deepEqual(errors, []);
    await state.evaluate(node => node.scrollIntoView({block: "center"}));
    if (proof) await page.screenshot({path: proof + "/uncertain-" + width + ".png"});
    await page.getByRole("button", {name: "Choose firmware manually"}).tap();
    assert.ok(await panel.getByLabel("Firmware", {exact: true}).evaluate(el => el === document.activeElement));
    assert.deepEqual(await app.request({asked: true}), [["detect", "USB-A"]]);
  });
}

test("switching boards keeps an in-flight chip reading with its original board", async t => {
  const {app, page, board, errors} = await jobs(t);
  const chip = page.getByRole("button", {name: "Detect chip"});
  const facts = page.getByRole("status", {name: "On the board"});
  await board.selectOption("USB-A");
  await page.route("**/api/work/invoke", async route => {
    if (route.request().postDataJSON().id === "firmware-jobs.chip") await board.selectOption("USB-B");
    await route.fallback();
  });
  await chip.click();
  await page.waitForFunction(button => !button.disabled, await chip.elementHandle());
  assert.equal(await board.inputValue(), "USB-B");
  assert.doesNotMatch(await facts.textContent(), /esp32|4 MB flash/);
  await board.selectOption("USB-A");
  assert.match(await facts.textContent(), /Chip esp32 · 4 MB flash/);
  assert.doesNotMatch(await page.getByRole("status", {name: "Firmware work"}).textContent(), /Not read/);
  assert.deepEqual(await app.request({asked: true}), [["board", "USB-A"]]);
  assert.deepEqual(errors, []);
});

test("no automatic retry when the CYD start reply is lost", async t => {
  const {app, page, board, panel, posts, errors} = await jobs(t, {loseReceipt: true});
  await board.selectOption("USB-A");
  const detect = panel.getByRole("button", {name: /^Detect CYD panel/});
  await detect.click();
  const review = page.getByRole("dialog");
  await review.waitFor();
  await board.selectOption("USB-B", {force: true});
  await review.waitFor({state: "hidden"});
  assert.deepEqual(await app.request({asked: true}), []);
  const label = page.getByLabel("Backup label (optional)");
  await label.fill("Before update");
  await detect.click();
  await review.getByRole("button", {name: "Confirm"}).click();
  await panel.getByText(/No receipt.*Firmware change unknown/).waitFor();
  assert.equal(await label.inputValue(), "");
  await app.request({panelEnd: true});
  assert.deepEqual(await app.request({asked: true}), [["detect", "USB-B"]]);
  assert.deepEqual(posts.filter(post => post.event.id === "firmware-jobs.detect")
    .map(post => post.status), [428, 428, 200]);
  assert.equal(await detect.isDisabled(), true);
  assert.deepEqual(errors, []);
});

test("choose a board and a build, read the board, and start a reviewed flash that shows in the job list", async t => {
  const {app, page, posts, errors, board, panel} = await jobs(t);
  // Nothing can start before a board and a firmware are chosen, and each start says why.
  const flash = page.getByRole("button", {name: /^Flash build/});
  assert.equal(await flash.isDisabled(), true);
  const reasons = page.getByRole("list", {name: "Why a command cannot run"});
  assert.match(await reasons.textContent(), /Backup: Choose a board\./);
  assert.equal(await page.getByRole("button", {name: /^Update Marauder/}).isHidden(), true);

  await board.selectOption("USB-A");
  const facts = page.getByRole("status", {name: "On the board"});
  assert.match(await facts.textContent(), /Known as marauder · Not connected/);
  await page.getByRole("button", {name: "Detect chip"}).click();
  await facts.filter({hasText: "Chip esp32 · 4 MB flash"}).waitFor();

  // Detect chip says first that it closes the app's connection to the board.
  assert.match(await panel.textContent(), /Detect chip closes the app's connection to the board/);

  // A firmware keeps the danger label the existing card shows.
  const firmware = page.getByRole("combobox", {name: "Firmware", exact: true});
  for (const marked of [/^POSEIDON · illegal-tx/, /^M5Gotchi · lab-only/,
    /^MinigotchiV3 · lab-only/]) {
    assert.equal(await firmware.locator("option", {hasText: marked}).count(), 1, String(marked));
  }

  // A build that its own tool writes to a drive is listed, marked and not offered here.
  const build = page.getByLabel("Build", {exact: true});
  await firmware.selectOption("Meshtastic");
  await page.getByRole("button", {name: "Look up builds"}).click();
  const rak = build.locator("option", {hasText: "RAK4631 · written by its own tool"});
  await rak.waitFor({state: "attached"});
  assert.equal(await rak.evaluate(option => option.disabled), true);
  assert.equal(await build.locator("option", {hasText: /^T-Beam$/}).evaluate(option => option.disabled), false);

  await firmware.selectOption("ESP32 Marauder");
  await page.getByRole("button", {name: "Look up builds"}).click();
  await build.locator("option", {hasText: "Old hardware"}).waitFor({state: "attached"});
  await build.selectOption("esp32_marauder_v1_22_0_old_hardware.bin");
  await page.getByLabel("Mode").selectOption("app");
  assert.match(await panel.textContent(), /App only leaves the boot files in place/);
  assert.match(await panel.textContent(), /hold BOOT, tap EN\/RST once/);

  // The board answers no version: no update is offered.
  await page.getByRole("button", {name: "Read running version"}).click();
  const offer = page.getByLabel("Marauder update");
  await offer.filter({hasText: "Version not read."}).waitFor();
  assert.equal(await page.getByRole("button", {name: /^Update Marauder/}).isHidden(), true);

  // An erase reviewed and then cancelled starts nothing.
  await page.getByRole("button", {name: /^Erase Flash/}).click();
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  assert.match(await dialog.textContent(), /Erase everything on the board\. It cannot be taken back\./);
  await dialog.getByRole("button", {name: "Cancel"}).click();
  const notice = page.getByRole("status", {name: "Firmware work"});
  await notice.filter({hasText: "Not started."}).waitFor();
  assert.deepEqual(await app.request({asked: true}), [["board", "USB-A"]]);

  // The board connects and answers its version: an update is offered from that reading, and the
  // update names it.
  await app.request({connect: "USB-A"});
  await page.getByRole("button", {name: "Read running version"}).click();
  await offer.filter({hasText: "Running v1.0.0, older than the listed release v1.22.0."}).waitFor();
  const update = page.getByRole("button", {name: /^Update Marauder/});
  assert.equal(await update.isHidden(), false);
  const read = posts.filter(post => post.event.id === "firmware-jobs.version").at(-1);
  assert.match(read.reply.result.reading, /^[0-9a-f]{32}$/);
  await update.click();
  await dialog.waitFor();
  assert.match(await dialog.textContent(), /Update Marauder on the board to build/);
  await dialog.getByRole("button", {name: "Cancel"}).click();
  await notice.filter({hasText: "Not started."}).waitFor();
  const offered = posts.filter(post => post.event.id === "firmware-jobs.update");
  assert.deepEqual(offered.map(post => post.status), [428]);
  assert.equal(offered[0].event.request.reading, read.reply.result.reading);

  // Reading the chip closes that connection: the chip stays, and the update offer goes with it.
  await page.getByRole("button", {name: "Detect chip"}).click();
  await offer.filter({hasText: "Running v1.0.0 when last read."}).waitFor();
  assert.equal(await update.isHidden(), true);
  await facts.filter({hasText: "Chip esp32 · 4 MB flash"}).waitFor();
  assert.deepEqual(await app.request({asked: true}), [["board", "USB-A"], ["board", "USB-A"]]);

  // Another board arrives: the next start is refused as stale and the page refreshes, but what
  // was read of the board and what was chosen stay, and the board list gains the new board.
  await app.request({plug: "USB-C"});
  assert.equal(await flash.isEnabled(), true);
  await flash.click();
  await page.getByText("Refused. The page changed.").waitFor({state: "attached"});
  await board.locator("option", {hasText: "USB-C"}).waitFor({state: "attached"});
  assert.equal(posts.filter(post => post.event.id === "firmware-jobs.look").length, 2);
  await facts.filter({hasText: "Chip esp32 · 4 MB flash"}).waitFor();
  assert.equal(await board.inputValue(), "USB-A");
  assert.equal(await firmware.inputValue(), "ESP32 Marauder");
  assert.equal(await build.inputValue(), "esp32_marauder_v1_22_0_old_hardware.bin");
  assert.equal(await page.getByLabel("Mode").inputValue(), "app");
  await offer.filter({hasText: "Running v1.0.0 when last read."}).waitFor();

  assert.equal(await flash.isEnabled(), true);
  await flash.click();
  await dialog.waitFor();
  const review = await dialog.textContent();
  assert.match(review, /WRITES · ERASES/);
  assert.match(review, /Board: USB-A, known to the app as marauder\./);
  assert.match(review, /Flash ESP32 Marauder, build esp32_marauder_v1_22_0_old_hardware\.bin\./);
  assert.match(review, /Keep the board connected.*unable to boot.*hold BOOT/s);
  await dialog.getByRole("button", {name: "Confirm"}).click();
  await notice.filter({hasText: /^Started flash on USB-A · job [0-9a-f]{8}\./}).waitFor();

  const all = posts.filter(post => post.event.id === "firmware-jobs.flashBuild");
  assert.deepEqual(all.map(post => post.status), [409, 428, 200]);
  assert.equal(all[0].reply.stale, true);
  const starts = all.slice(1);
  assert.deepEqual(starts[1].event.request, {port: "USB-A", profile: "ESP32 Marauder",
    variant: "esp32_marauder_v1_22_0_old_hardware.bin", mode: "app", preBackup: false,
    unproven: false});
  assert.deepEqual(starts[1].event.request, starts[0].event.request);
  assert.ok(starts[1].headers["x-workspace-decision"]);
  const work = starts[1].reply.result.work;

  // The job list selects the job it started, with its Stop.
  await page.waitForFunction(id => document.querySelector(".firmware-jobs input.ws-data")?.value === id, work);
  assert.equal(await page.getByLabel("Job port").inputValue(), "USB-A");
  assert.match(await page.getByRole("table", {name: "Port review"}).textContent(), /flash/);
  assert.equal(await page.getByRole("button", {name: /Request safe stop/}).isEnabled(), true);
  assert.equal(await facts.filter({hasText: "Chip esp32"}).count(), 0);

  // The confirmed request replayed with its decision is refused, and nothing more starts.
  const replay = await app.request({path: "/api/work/invoke", headers: starts[1].headers,
    body: JSON.stringify(starts[1].event)});
  assert.equal(replay.status, 403);
  assert.equal(JSON.parse(replay.body).error, "Decision expired or changed.");
  const asked = await app.request({asked: true});
  assert.deepEqual(asked, [["board", "USB-A"], ["board", "USB-A"], ["flash", "USB-A", "ESP32 Marauder",
    "esp32_marauder_v1_22_0_old_hardware.bin", "app", false]]);
  if (process.env.WIRE_FIRMWARE_RUN_PROOF) {
    await page.screenshot({path: process.env.WIRE_FIRMWARE_RUN_PROOF, fullPage: true});
  }
  await app.request({release: true});
  assert.deepEqual(errors, []);
});

test("a second board starts from the same form while the first job still runs", async t => {
  const {app, page, posts, errors, board} = await jobs(t);
  const firmware = page.getByRole("combobox", {name: "Firmware", exact: true});
  const build = page.getByLabel("Build", {exact: true});
  const profile = "ESP32 Marauder";
  const variant = "esp32_marauder_v1_22_0_old_hardware.bin";
  const flash = page.getByRole("button", {name: /^Flash build/});
  const dialog = page.getByRole("dialog");
  const confirm = dialog.getByRole("button", {name: "Confirm"});
  const notice = page.getByRole("status", {name: "Firmware work"});

  await board.selectOption("USB-A");
  await firmware.selectOption(profile);
  await page.getByRole("button", {name: "Look up builds"}).click();
  await build.locator("option", {hasText: "Old hardware"}).waitFor({state: "attached"});
  await build.selectOption(variant);
  await flash.click();
  await dialog.waitFor();
  assert.match(await dialog.textContent(), /Board: USB-A/);
  await confirm.click();
  const startedA = /^Started flash on USB-A · job ([0-9a-f]{8})\./;
  await notice.filter({hasText: startedA}).waitFor();
  const first = startedA.exec(await notice.textContent())[1];

  await board.selectOption("USB-B");
  assert.equal(await firmware.inputValue(), profile);
  assert.equal(await build.inputValue(), variant);
  assert.equal(await flash.isEnabled(), true);
  assert.equal(await flash.getAttribute("title"), "");
  await flash.click();
  await dialog.waitFor();
  const review = await dialog.textContent();
  assert.match(review, /Board: USB-B/);
  assert.doesNotMatch(review, /USB-A/);
  await confirm.click();
  const startedB = /^Started flash on USB-B · job ([0-9a-f]{8})\./;
  await notice.filter({hasText: startedB}).waitFor();
  const second = startedB.exec(await notice.textContent())[1];
  assert.notEqual(second, first);

  const calls = posts.filter(post => post.event.id === "firmware-jobs.flashBuild");
  assert.deepEqual(calls.map(post => post.status), [428, 200, 428, 200]);
  assert.equal(calls[1].reply.result.work, first);
  assert.equal(calls[3].reply.result.work, second);
  assert.equal(calls[1].event.request.port, "USB-A");
  assert.deepEqual(calls[3].event.request, {...calls[1].event.request, port: "USB-B"});

  const table = page.getByRole("table", {name: "Port review"});
  await table.getByRole("row", {name: /^USB-B\b.*\bBusy flash\b/}).waitFor();
  assert.ok(await table.getByRole("row", {name: /^USB-A\b.*\bBusy flash\b/}).isVisible());
  const asked = await app.request({asked: true});
  assert.deepEqual(asked.map(call => call.slice(0, 4)), [
    ["flash", "USB-A", profile, variant], ["flash", "USB-B", profile, variant]
  ]);
  const work = page.getByLabel("Job ID", {exact: true});
  const port = page.getByLabel("Job port");
  const stop = page.getByRole("button", {name: /Request safe stop/});
  assert.equal(await work.inputValue(), second);
  assert.equal(await port.inputValue(), "USB-B");
  assert.ok(await stop.isEnabled());

  await port.selectOption("USB-A");
  assert.equal(await work.inputValue(), "");
  assert.ok(await stop.isDisabled());
  await work.fill(first);
  assert.equal(await port.inputValue(), "USB-A");
  assert.equal(await work.inputValue(), first);
  assert.ok(await stop.isEnabled());

  const link = page.getByRole("link", {name: "Existing pages", exact: true});
  assert.ok(await link.isVisible());
  assert.equal(await link.getAttribute("href"), "/reform?workspace=legacy");
  await app.request({release: true});
  assert.deepEqual(errors, []);
});

test("a board reload keeps the cursor in the backup label", async t => {
  const {page, board} = await jobs(t);
  await board.selectOption("USB-A");
  const label = page.getByLabel("Backup label (optional)");
  await label.fill("Before update");
  await label.press("Home");
  const old = await board.locator("option", {hasText: "USB-A"}).elementHandle();
  // Refresh without a pointer press that would move focus to the button itself.
  await page.getByRole("button", {name: "Reload boards and firmware"}).evaluate(button => button.click());
  await page.waitForFunction(option => !option.isConnected, old);
  assert.ok(await label.evaluate(input => input === document.activeElement));
  await page.keyboard.type("Lab: ");
  assert.equal(await label.inputValue(), "Lab: Before update");
});

test("a backup label survives reload, choice and restore review", async t => {
  const {app, page, board, posts, errors} = await jobs(t);
  const label = page.getByLabel("Backup label (optional)");
  assert.equal(await label.count(), 1);
  assert.equal(await label.getAttribute("maxlength"), "80");
  await board.selectOption("USB-A");
  const name = "Before field update";
  await label.fill(name);
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    await label.evaluate(el => el.scrollIntoView({block: "center"}));
    const box = await label.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width + 1);
    if (process.env.LABEL_PROOF) {
      await page.screenshot({path: process.env.LABEL_PROOF + "/label-" + width + ".png"});
    }
  }
  const longLabel = name.padEnd(80, "W");
  await label.fill(longLabel);
  await page.getByRole("button", {name: /^Backup ·/}).tap();
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  assert.equal(posts.at(-1).event.request.label, longLabel);
  await dialog.getByRole("button", {name: "Confirm"}).tap();
  await page.getByRole("status", {name: "Firmware work"}).filter({hasText: "Started backup"}).waitFor();
  assert.equal(await app.request({waitForBackup: true}), true);
  assert.equal(await label.inputValue(), "");
  await page.reload();
  await board.selectOption("USB-A");
  await page.getByLabel("Write", {exact: true}).selectOption("backup");
  const backup = page.getByLabel("Backup", {exact: true});
  await backup.selectOption("new.bin");
  assert.match(await backup.locator("option:checked").innerText(), /Before field update/);
  await page.getByRole("button", {name: /^Restore backup/}).focus();
  await page.keyboard.press("Enter");
  await dialog.waitFor();
  assert.ok((await dialog.innerText()).includes(longLabel));
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    if (process.env.LABEL_PROOF) {
      await page.screenshot({path: process.env.LABEL_PROOF + "/restore-" + width + ".png"});
    }
    assert.ok(await dialog.evaluate(box => [box, ...box.querySelectorAll("pre")].every(
      node => node.scrollWidth <= node.clientWidth + 1)), "Review overflows at " + width);
  }
  assert.deepEqual(errors, []);
});

for (const change of ["backup", "reconnect", "replacement"]) {
  test("the board facts and update offer after a " + change, async t => {
    const {app, page, board, errors} = await jobs(t);
    page.setDefaultTimeout(5000);
    const facts = page.getByRole("status", {name: "On the board"});
    const update = page.getByRole("button", {name: /^Update Marauder/});
    const offer = page.getByLabel("Marauder update");
    const read = page.getByRole("button", {name: "Read running version"});
    async function refresh() {
      const old = await board.locator("option", {hasText: "USB-A"}).elementHandle();
      await page.getByRole("button", {name: "Reload boards and firmware"}).click();
      await page.waitForFunction(option => !option.isConnected, old);
    }

    await board.selectOption("USB-A");
    await page.getByRole("button", {name: "Detect chip"}).click();
    await facts.filter({hasText: "Chip esp32 · 4 MB flash"}).waitFor();
    await app.request({connect: "USB-A"});
    await page.getByRole("combobox", {name: "Firmware", exact: true}).selectOption("ESP32 Marauder");
    await page.getByRole("button", {name: "Look up builds"}).click();
    await page.getByLabel("Build", {exact: true}).locator("option", {hasText: "Old hardware"})
      .waitFor({state: "attached"});
    await read.click();
    await update.waitFor();
    await refresh();
    assert.equal(await update.isVisible(), true);
    assert.match(await facts.textContent(), /Chip esp32 · 4 MB flash/);

    if (change === "backup") {
      await page.getByRole("button", {name: /^Backup/}).click();
      await page.getByRole("dialog").getByRole("button", {name: "Confirm"}).click();
      await page.getByRole("status", {name: "Firmware work"}).filter({hasText: "Started backup"}).waitFor();
      assert.equal(await update.isHidden(), true);
      assert.match(await facts.textContent(), /Not connected · Chip esp32/);
      await app.request({release: true});
    } else if (change === "reconnect") {
      await app.request({connect: "USB-A"});
      await refresh();
      assert.equal(await update.isHidden(), true);
      assert.match(await facts.textContent(), /Connected · Chip esp32/);
      assert.match(await offer.textContent(), /when last read/);
      await read.click();
      await update.waitFor();
    } else {
      await app.request({plug: "USB-A"});
      await refresh();
      assert.doesNotMatch(await facts.textContent(), /esp32|4 MB|v1\.0\.0/);
      assert.equal(await offer.textContent(), "");
      assert.equal(await update.isHidden(), true);
    }
    assert.deepEqual(errors, []);
  });
}
