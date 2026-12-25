"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {workspace} = require("./served.cjs");

const path = "/work/settings/notifications";
const ready = page => page.waitForFunction(() => typeof window.workspace?.attempt === "function");

test("safety reads on arrival and on a page refresh", async t => {
  const page = await workspace(t);
  await page.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      const mount = CCCalculator.mount;
      CCCalculator.mount = (host, context) => {
        window.context = context;
        return mount(host, context);
      };
    });
  });
  let reads = 0;
  await page.route(/\/api\/(safety-state|work\/status)$/, route => {
    const value = ++reads === 1 ? {armed: false, sure: true} : {armed_rules: ["test"]};
    const safety = {value, at: Date.now() / 1000, good_for: 30};
    return route.fulfill({json: route.request().url().endsWith("status")
      ? {revision: reads, safety} : value});
  });
  await page.goto("/work/operate/calculator");
  await ready(page);
  const lamp = page.locator("#lamp");
  await lamp.filter({hasText: "SAFE"}).waitFor();
  assert.equal(await page.locator("dialog[open]").count(), 0);
  await page.evaluate(() => context.emit({type: "refreshSafety"}));
  assert.equal(await lamp.textContent(), "ARMED");
});

async function feed(t, url = path) {
  const page = await workspace(t);
  await page.clock.install();
  await page.addInitScript(() => {
    const handlers = {};
    window.io = options => window.testSocket = {
      options, connected: false, on(event, fn) { (handlers[event] ??= []).push(fn); },
      off() {}, emit(event) { this.requested = event; }, disconnect() {}
    };
    window.eventForTest = (name, data) => {
      return Promise.all((handlers[name] || []).map(fn => fn(data)));
    };
    window.pushStatus = (revision, value, fields = {}) => {
      const at = Date.now() / 1000;
      eventForTest("workspace_status", {revision, at, safety: {at, good_for: 30, value}, ...fields});
    };
  });
  await page.route("**/api/work/status", route => route.fulfill({json: {
    revision: 1, safety: {at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}}
  }}));
  await page.goto(url);
  await ready(page);
  return page;
}

test("a pending command and its review survive live readings", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await lamp.filter({hasText: "SAFE"}).waitFor();
  let release, started;
  const hold = new Promise(resolve => { release = resolve; });
  const sent = new Promise(resolve => { started = resolve; });
  await page.route("**/api/work/invoke", async route => {
    if (route.request().postDataJSON().id !== "driveNotices.apply") return route.continue();
    if (!route.request().headers()["x-workspace-confirm"]) {
      return route.fulfill({status: 428, json: {decision: "review", consequences: "Check notices."}});
    }
    started();
    await hold;
    return route.fulfill({status: 409, json: {}});
  });
  await page.evaluate(() => {
    window.command = workspace.attempt("driveNotices.apply", {mode: "quiet", stamp: "test"});
  });
  const review = page.locator("body > dialog[open]").filter({hasText: "Check notices."});
  await review.waitFor();
  await page.evaluate(() => {
    for (let revision = 2; revision <= 4; ++revision) pushStatus(revision, {armed_rules: ["test"]});
    pushStatus(4, {armed: false, sure: true});
    pushStatus(2, {armed: false, sure: true});
  });
  assert.equal(await lamp.textContent(), "ARMED");
  await review.getByText("Confirm", {exact: true}).click();
  await sent;
  await page.evaluate(() => pushStatus(5, {armed: false, sure: true}));
  assert.equal(await lamp.textContent(), "SAFE");
  release();
  await page.evaluate(() => window.command);
  await page.clock.fastForward(31000);
  assert.equal(await lamp.textContent(), "NOT SURE");
});

test("partial counts and each reading expire without a document change", async t => {
  const page = await feed(t);
  await page.evaluate(() => {
    const at = Date.now() / 1000;
    const count = (n, complete, good_for) => ({value: {n, complete}, at, good_for});
    pushStatus(7, {armed: false, sure: true}, {
      transmitting: count(1, false, 2), recordings: count(2, false, 9),
      jobs: {value: [{kind: "flash"}], at, good_for: 4}
    });
  });
  const activity = page.locator("#activity");
  assert.equal(await page.locator("#tx").textContent(), "TX 1+");
  assert.match(await activity.innerText(), /2\+ recording.*1 running.*TX 1\+/);
  await page.clock.fastForward(3000);
  assert.equal(await page.locator("#tx").textContent(), "TX Unknown");
  assert.match(await activity.innerText(), /2\+ recording/);
  await page.clock.fastForward(8000);
  assert.match(await activity.innerText(), /Unknown recording.*Unknown running.*TX Unknown/);
  await page.evaluate(() => {
    const at = Date.now() / 1000;
    pushStatus(8, {}, {
      transmitting: {value: {n: 0, complete: false}, at, good_for: 10},
      recordings: {value: {n: 0, complete: true}, at, good_for: 10}
    });
  });
  assert.equal(await page.locator("#tx").textContent(), "TX Unknown");
  assert.match(await activity.innerText(), /0 recording/);
});

test("dock readings expire and a task stop uses the page command and receipt", async t => {
  const page = await feed(t, "/work/scan/wifi");
  const tasks = page.locator("#dock-tab-tasks-pane");
  await page.evaluate(() => {
    const reading = value => ({value, at: Date.now() / 1000, good_for: 10});
    pushStatus(9, {}, {
      jobs: reading([{kind: "Survey", stop: {id: "wifi.stop", request: {runId: "sample"}}},
        {kind: "Writing", must_finish: true}]),
      alerts: reading([{message: "Drive alert", severity: "high"}]),
      log: reading(["App ready"])
    });
    pushStatus(9, {}, {jobs: reading([])});
  });
  assert.match(await tasks.textContent(), /Survey.*Writing/);
  assert.match(await page.locator("#dock-tab-log-pane").textContent(), /App ready/);
  assert.match(await page.locator("#dock-tab-alerts-pane").textContent(), /Drive alert/);
  await page.locator("#dock-tab-tasks").click();
  const calls = [];
  await page.route("**/api/work/invoke", route => {
    const data = route.request().postDataJSON();
    if (data.id !== "wifi.stop") return route.continue();
    calls.push(data);
    return route.fulfill({json: {...data, result: {kind: "wifiStop", runId: "sample"}}});
  });
  await tasks.getByRole("button", {name: /Stop/}).click();
  await page.waitForFunction(() => document.getElementById("work-raw").textContent.includes("wifiStop"));
  assert.deepEqual(calls.map(row => row.request), [{runId: "sample"}]);
  await page.clock.fastForward(11000);
  assert.match(await tasks.textContent(), /Unknown/);
  assert.doesNotMatch(await page.locator("#dock-tab-log-pane").textContent(), /App ready/);
  assert.equal(await tasks.locator("button").count(), 0);
});

test("a delayed poll cannot overwrite a push and polling resumes on disconnect", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await lamp.filter({hasText: "SAFE"}).waitFor();
  const transport = await page.evaluate(async () => {
    const fetch = window.fetch;
    window.fetch = (url, options) => url === "/api/work/status"
      ? new Promise(resolve => { window.releasePoll = resolve; }) : fetch(url, options);
    const read = eventForTest("safety_changed");
    testSocket.connected = true;
    await eventForTest("connect");
    pushStatus(2, {armed_rules: ["new"]});
    releasePoll(Response.json({revision: 3, safety: {
      at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}
    }}));
    await read;
    window.fetch = fetch;
    return [testSocket.options.transports, testSocket.options.upgrade, testSocket.requested];
  });
  assert.deepEqual(transport, [["polling"], false, "watch_workspace_status"]);
  assert.equal(await lamp.textContent(), "ARMED");
  await page.route("**/api/work/status", route => route.fulfill({json: {
    revision: 4, safety: {at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}}
  }}));
  await page.evaluate(() => {
    testSocket.connected = false;
    return eventForTest("disconnect");
  });
  assert.equal(await lamp.textContent(), "SAFE");
});
