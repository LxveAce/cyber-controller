"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {readFile} = require("node:fs/promises");
const {open} = require("./panel-page.cjs");

const path = "/work/reports/history";
const config = {server: "tests.workspace.test_history_page", path, init: () => {
  const listeners = new Map();
  window.io = () => ({
    connected: true, emit() {}, disconnect() {},
    on(name, fn) {
      if (!listeners.has(name)) listeners.set(name, new Set());
      listeners.get(name).add(fn);
    },
    off(name, fn) { listeners.get(name)?.delete(fn); },
  });
  window.fire = (name, event) => { for (const fn of listeners.get(name) || []) fn(event); };
  window.listening = () => listeners.get("target_discovered")?.size;
  const drop = URL.revokeObjectURL.bind(URL);
  window.revoked = [];
  URL.revokeObjectURL = url => { window.revoked.push(url); drop(url); };
}};

function controls(page) {
  const area = page.getByRole("region", {name: "Reports history", exact: true});
  const tab = name => area.getByRole("tab", {name, exact: true});
  const button = (name, inPanel = area) => inPanel.getByRole("button", {name, exact: true});
  const dialog = page.getByRole("dialog");
  const says = (text, scope = area) => scope.getByText(text).first().waitFor();
  const region = name => area.getByRole("region", {name, exact: true}).first();
  const fits = async () => assert.deepEqual(await area.evaluate(el =>
    [el, ...el.querySelectorAll("*")].filter(n => n.clientWidth && !n.closest(".cg-viewport") &&
      n.tagName !== "INPUT" && n.scrollWidth > n.clientWidth + 1)
      .map(n => [n.className || n.tagName, n.scrollWidth, n.clientWidth])), []);
  return {tab, button, area, region, says, fits, dialog,
    cancel: button("Cancel", dialog), confirm: button("Confirm", dialog)};
}

test("both device aliases, stream retention, gaps, keyboard and teardown", async t => {
  const view = await open(t, {...config, path: "/#subtab-xcomm-stream"});
  const {page} = view;
  const {tab, button, says, area} = controls(page);
  assert.equal(await tab("Stream").getAttribute("aria-selected"), "true");
  assert.equal(await page.evaluate(() => listening()), 1);
  await page.evaluate(() => {
    for (let n = 0; n < 201; n++) fire("target_discovered", {target_type: "WiFi", ssid: "Tree-" + n, rssi: 0});
    fire("device_connected", {port: "Demo A"});
    fire("disconnect");
    fire("connect");
    fire("device_disconnected", {port: "Demo A"});
  });
  await says(/200 retained · 0 hidden · 3 evicted/);
  assert.match(await area.innerText(), /number of missing events is unknown/);
  assert.match(await area.innerText(), /Disconnected · Demo A[\s\S]*Connected · Demo A[\s\S]*Tree-200 · 0 dBm/);
  await button("Clear view").click();
  await page.evaluate(() => fire("target_discovered", {target_type: "BLE", mac: "<i>mac</i>"}));
  await says(/199 hidden · 4 evicted/);
  await says(/<i>mac<\/i>/);
  assert.equal(await area.locator("i").count(), 0);
  await button("Show retained").click();
  await says(/0 hidden · 4 evicted/);
  await tab("Stream").press("ArrowRight");
  assert.ok(await tab("Activity Log").evaluate(n => n === document.activeElement));
  await tab("Activity Log").press("Home");
  await says(/Read 11/);
  await page.evaluate(() => workspace.destroy());
  assert.equal(await page.evaluate(() => listening()), 0);
  assert.equal(await area.count(), 0);
  const alias = await view.tab("/reform#xcomm-hist");
  assert.equal(await controls(alias).tab("History").getAttribute("aria-selected"), "true");
  assert.deepEqual(view.errors, []);
});

test("independent pages and filters survive refresh, late replies and rollback", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {tab, button, region, says, area, fits} = controls(page);
  const actions = region("Action history"), events = region("Target and rule events");
  await says(/Read 11/, actions);
  assert.match(await events.innerText(), /<b>Tree 11<\/b>.*0 dBm/);
  assert.equal(await events.locator("b").count(), 0);
  await button("Older", actions).click();
  await says(/11–12 of 12/, actions);
  await says(/1–10 of 12/, events);
  await button("Newer", actions).click();
  const grid = actions.getByRole("grid");
  await grid.locator('[role=gridcell][tabindex="0"]').focus();
  for (const key of ["ArrowRight", "ArrowRight", "Space", "/"]) await page.keyboard.press(key);
  const filter = actions.getByRole("textbox", {name: "Filter Action history"});
  assert.ok(await filter.evaluate(n => n === document.activeElement));
  await filter.fill("bad");
  await filter.press("Enter");
  await says(/Invalid filter/, actions);
  await filter.press("Escape");
  assert.equal(await filter.inputValue(), "");
  await filter.fill('action == "Read 11"');
  await filter.press("Enter");
  await says(/Read 11/, grid);
  await button("Refresh").click();
  await says(/Read 11/, grid);
  assert.equal(await filter.inputValue(), 'action == "Read 11"');
  await button("Clear", actions).click();
  await button("Clear view", actions).press("Enter");
  assert.ok(await button("Show retained", actions).evaluate(n => n === document.activeElement));
  await button("Clear view", events).click();
  const held = view.hold(row => row.id === "history.refresh");
  await button("Refresh").click();
  await held.arrived;
  await view.tell("arrive");
  await button("Refresh").click();
  await says("Later", actions);
  await says("New arrival", events);
  held.release();
  await button("Show retained", actions).click();
  await says(/13 retained · 0 hidden/, actions);
  await view.tell("rollback");
  await button("Refresh").click();
  await says(/0 removed/, events);
  await says(/1 retained · 0 hidden/, events);
  await page.setViewportSize({width: 512, height: 480});
  await fits();
  await tab("Activity Log").click();
  await says(/returned/);
  await fits();
  assert.doesNotMatch(await area.innerText(), /private-line/);
  assert.deepEqual(view.errors, []);
});

test("a changed board list retires the decision but keeps the document and stream", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {area, tab, button, says, dialog} = controls(page);
  await tab("Stream").click();
  await page.evaluate(() => {
    for (let n = 0; n < 201; n++) fire("target_discovered", {ssid: "Row " + n});
    fire("disconnect");
    fire("connect");
  });
  await says(/200 retained · 0 hidden · 1 evicted/);
  await button("Clear view").click();
  await tab("Activity Log").click();
  await says(/returned/);
  await view.tell("connect");
  await page.evaluate(() => fire("device_connected", {port: "USB-B"}));
  await button("Permanently clear activity log · ERASES · ADMIN").click();
  await says(/No change was sent.*The page changed/, area.getByRole("status", {name: "Activity change"}));
  assert.equal(await tab("Activity Log").getAttribute("aria-selected"), "true");
  assert.equal(await dialog.count(), 0);
  assert.deepEqual(view.invokes.filter(row => row.id === "history.clear").map(row => row.status), [409]);
  await tab("Stream").click();
  await says(/200 retained · 199 hidden · 2 evicted/);
  assert.match(await area.innerText(), /number of missing events is unknown/);
  await says(/Connected · USB-B/);
  await button("Show retained").click();
  await says(/Row 200/);
  await tab("Application Logs").click();
  const remove = button("Remove application log · ERASES");
  await remove.waitFor();
  await view.tell("disconnect");
  await page.evaluate(() => fire("device_disconnected", {port: "USB-B"}));
  await remove.click();
  await says(/No change was sent.*The page changed/, area.getByRole("status", {name: "Application log change"}));
  assert.equal(await tab("Application Logs").getAttribute("aria-selected"), "true");
  assert.equal(await dialog.count(), 0);
  assert.deepEqual(view.invokes.filter(row => row.id === "history.remove").map(row => row.status), [409]);
  await tab("Stream").click();
  await says(/200 retained · 0 hidden · 3 evicted/);
  await says(/Disconnected · USB-B/);
  assert.equal(await page.evaluate(() => listening()), 1);
  assert.deepEqual(view.errors, []);
});

test("the palette opens the same private export preview", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {area, tab, button, says} = controls(page);
  await says(/Read 11/);
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("combobox", {name: "Find a page or command"});
  await palette.fill("history.review");
  await palette.press("Enter");
  await button("Download JSON · SHARES").waitFor();
  assert.equal(await tab("Activity Log").getAttribute("aria-selected"), "true");
  const reviews = view.invokes.filter(row => row.id === "history.review");
  assert.equal(reviews.length, 1);
  assert.equal(await area.locator("pre").textContent(), reviews[0].reply.result.text);
  assert.doesNotMatch(await page.locator("#work-raw").textContent(), /digest|app_start/);
  await button("Cancel export").click();
  assert.equal(await area.locator("pre").count(), 0);
  const held = view.hold(row => row.id === "history.review");
  await button("Review export").click();
  await held.arrived;
  await tab("Stream").click();
  await page.evaluate(() => {
    document.getElementById("document").addEventListener("result", function shown({detail}) {
      if (detail?.kind !== "activityExport") return;
      this.removeEventListener("result", shown);
      window.exportArrived = true;
    });
  });
  held.release();
  await page.waitForFunction(() => window.exportArrived);
  assert.equal(await tab("Stream").getAttribute("aria-selected"), "true");
  assert.equal(await area.locator("pre").count(), 0);
  assert.doesNotMatch(await page.locator("#work-raw").textContent(), /digest|app_start/);
  assert.deepEqual(view.errors, []);
});

test("a sent clear and a failed recheck show their current states", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {area, tab, button, says, confirm} = controls(page);
  await tab("Activity Log").click();
  await says(/returned/);
  const check = button("Check the chain");
  await check.click();
  await says(/Chain intact/);
  await view.tell("check failed");
  await check.click();
  const chain = area.getByRole("status", {name: "Chain status"});
  await says(/Stale data/, chain);
  assert.equal(await chain.getAttribute("class"), "ws-warning");
  const held = view.hold(row => row.id === "history.clear" && row.decision);
  await button("Permanently clear activity log · ERASES · ADMIN").click();
  await confirm.click();
  await held.arrived;
  try {
    assert.match(await area.innerText(), /Sent.*waiting for/i);
    await tab("Application Logs").click();
    const remove = button("Remove application log · ERASES");
    await remove.waitFor();
    assert.ok(await remove.isDisabled());
    assert.match(await area.innerText(), /waiting for/i);
  } finally { held.release(); }
  await area.getByRole("status", {name: "Pending operation"}).waitFor({state: "hidden"});
  assert.ok(await button("Remove application log · ERASES").isEnabled());
  await tab("Activity Log").click();
  await says(/records removed/);
  assert.deepEqual(view.errors, []);
});

test("activity filters, chain and session checks, precise downloads and retained warnings", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {area, tab, button, region, says, cancel, confirm, dialog} = controls(page);
  await tab("Activity Log").click();
  const recent = region("Recent activity");
  await says(/returned/, recent);
  const local = await page.evaluate(() => {
    const date = new Date("2026-01-01T12:00:00Z");
    return new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  });
  await recent.getByRole("textbox", {name: "Action"}).fill("board_read");
  await recent.getByRole("textbox", {name: "Exact port"}).fill("Demo A");
  await recent.getByLabel("From (local)").fill(local);
  await recent.getByLabel("Through (local)").fill(local);
  await button("Apply filters").click();
  await says(/1 matching of/, recent);
  assert.equal(await recent.getByRole("listitem").count(), 1);
  assert.match(await recent.innerText(), /Demo A · 0 repeats/);
  for (const port of ["/dev/ttyUSB0", "/dev/cu.usbmodem01"]) {
    await recent.getByRole("textbox", {name: "Exact port"}).fill(port);
    await button("Apply filters").click();
    assert.equal(await recent.getByRole("listitem").count(), 1);
    assert.ok((await recent.innerText()).includes(port));
  }
  await recent.getByLabel("Through (local)").fill("2020-01-01T00:00");
  await button("Apply filters").click();
  await says(/end must be at or after/);
  await button("Reset filters").click();
  assert.equal(await recent.getByRole("listitem").count(), 10);
  await button("Older", recent).click();
  await says(/11–/, recent);

  const check = button("Check the chain");
  await check.click();
  await says(/Chain intact.*rewritten/);
  await view.tell("broken");
  await check.click();
  await says(/failed at record 2.*oldest/);
  await view.tell("incomplete");
  await check.click();
  await says(/Incomplete check/);
  await view.tell("restore");
  await button("Refresh activity").click();
  assert.doesNotMatch(await area.innerText(), /Incomplete check/);
  await button("Read session activity").click();
  await says(/0 writes recorded/);
  await view.tell("session loss");
  await button("Read session activity").click();
  await says(/Stale data/);
  assert.match(await area.innerText(), /0 writes recorded/);

  const review = button("Review export"), download = button("Download JSON · SHARES");
  await review.click();
  await button("Cancel export").click();
  assert.equal(await download.count(), 0);
  await review.click();
  await download.click();
  await cancel.waitFor();
  assert.ok(await cancel.evaluate(n => n === document.activeElement));
  await cancel.click();
  await download.waitFor({state: "detached"});
  await review.click();
  await download.waitFor();
  const text = view.invokes.findLast(row => row.id === "history.review").reply.result.text;
  assert.equal(await area.locator("pre").textContent(), text);
  assert.doesNotMatch(text, /private-line|Demo A/);
  assert.equal(JSON.parse(text).records[0].action, "app_start");
  await view.tell("arrive");
  await download.click();
  await confirm.waitFor();
  assert.doesNotMatch(await dialog.innerText(), /"records":/);
  const [file] = await Promise.all([page.waitForEvent("download"), confirm.click()]);
  assert.equal(file.suggestedFilename(), "activity-log.json");
  assert.deepEqual(await readFile(await file.path()), Buffer.from(text));
  await button("Cancel export").click();
  assert.equal(await page.evaluate(() => revoked.length), 1);
  await view.tell("missing");
  await button("Refresh activity").click();
  await says(/unknown number of records were not written/);
  await view.tell("unavailable");
  await button("Refresh activity").click();
  await says(/Stale data/, area.getByRole("status", {name: "Activity status"}));
  assert.match(await area.innerText(), /unknown number of records were not written/);
  assert.deepEqual(view.errors, []);
});

test("operator reviews, refusals and permanent changes affect only disposable logs", async t => {
  const view = await open(t, config);
  const {page} = view;
  const {tab, area, button, says, cancel, confirm, dialog, fits} = controls(page);
  const clear = button("Permanently clear activity log · ERASES · ADMIN");
  const oldest = button("Delete oldest activity file · ERASES · ADMIN");
  const remove = button("Remove application log · ERASES");
  const proof = area.getByLabel(/Current admin password/);
  await tab("Activity Log").click();
  await proof.fill("private-answer");
  await oldest.click();
  await cancel.waitFor();
  assert.match(await dialog.innerText(), /audit\.1\.jsonl/);
  assert.doesNotMatch(await dialog.innerText(), /private-answer/);
  assert.equal(await proof.inputValue(), "");
  await cancel.click();
  await says(/Cancelled/);
  await oldest.click();
  await confirm.click();
  await says(/1 record removed.*written/);
  await oldest.waitFor({state: "detached"});
  assert.match(await area.innerText(), /audit\.jsonl/);
  await clear.click();
  await cancel.click();
  await says(/Cancelled/);
  for (const [state, words] of [["busy", /Nothing was removed/], ["partial", /only in part/],
    ["restore", /records removed.*written/]]) {
    await view.tell(state);
    await clear.click();
    await confirm.waitFor();
    assert.match(await dialog.innerText(), /including hidden records.*before confirmation/);
    await confirm.click();
    await says(words);
  }
  await says(/log_cleared/);
  await tab("Application Logs").click();
  await remove.click();
  await cancel.waitFor();
  assert.match(await dialog.innerText(), /cyber-controller-1.log/);
  await cancel.click();
  await says(/Cancelled/);
  await remove.click();
  await confirm.waitFor();
  await view.tell("change log");
  await confirm.click();
  await says(/Decision expired or changed/);
  await says(/11 bytes/);
  await remove.click();
  await confirm.click();
  await says(/Removed cyber-controller-1.log/);
  await remove.waitFor({state: "detached"});
  assert.match(await area.innerText(), /cyber-controller\.log.*Current/s);
  await page.setViewportSize({width: 512, height: 480});
  await fits();
  await tab("Activity Log").click();
  await says(/log_file_delete/);
  await fits();
  assert.equal(view.invokes.filter(row => row.id === "history.clear" && row.decision).length, 3);
  assert.equal(view.invokes.filter(row => row.id === "history.delete" && row.decision).length, 1);
  assert.equal(view.invokes.filter(row => row.id === "history.remove" && row.decision).length, 2);
  await button("Review export").click();
  await button("Download JSON · SHARES").waitFor();
  await proof.fill("draft");
  await clear.click();
  await confirm.waitFor();
  await page.evaluate(() => {
    const boot = JSON.parse(document.getElementById("workspace-config").textContent)[0];
    workspace.update({documentId: boot.documentId, revision: boot.revision, role: "viewer"});
  });
  await dialog.waitFor({state: "detached"});
  assert.equal(await area.locator("pre").count(), 0);
  assert.equal(await page.evaluate(() => listening()), 1);
  await tab("Activity Log").click();
  await says(/returned/);
  assert.equal(await proof.inputValue(), "");
  assert.ok(await proof.isDisabled());
  assert.ok(await clear.isDisabled());
  assert.deepEqual(view.errors, []);
});
