"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const path = "/work/settings/notifications";
const desk = page => page.locator("section:has(> h2:text-is('Notices'))");
const action = (page, name) => desk(page).locator('[data-command="notices.' + name + '"]:visible');
const confirm = page => page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true});

async function start(t) {
  const view = await open(t, {server: "tests.workspace.notices_shell", path, live: true, hasTouch: true,
    init: () => {
      window.tones = [];
      window.AudioContext = class {
        state = "running";
        currentTime = 0;
        async resume() {}
        async close() {}
        createGain() { return {gain: {}, connect() {}}; }
        createOscillator() {
          return {frequency: {}, connect() {}, stop() {}, start() { window.tones.push(this.frequency.value); }};
        }
      };
    }});
  t.after(() => {
    assert.deepEqual(view.errors, []);
    assert.deepEqual(view.requests.filter(url => !url.startsWith("/work/") && !url.startsWith("/api/work/") &&
      !["/api/alerts/prefs", "/api/alerts/lists", "/api/alerts/sounds"].includes(url)), []);
  });
  await action(view.page, "quiet").waitFor();
  return view;
}

test("tab sounds follow the feed outside Drive, independently of preview and quiet", async t => {
  const {page, tell} = await start(t);
  const group = desk(page).getByRole("group", {name: "Storage"});
  await group.getByRole("combobox").selectOption("low");
  await group.getByRole("button", {name: "Preview silently"}).tap();
  assert.deepEqual(await page.evaluate(() => window.tones), []);
  await group.getByRole("button", {name: "Test sound"}).tap();
  await tell({quiet: true, events: ["save_failed"]});
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await page.waitForFunction(() => window.tones.length === 2);
  assert.deepEqual(await page.evaluate(() => window.tones), [440, 440]);
  await page.reload();
  await group.getByRole("combobox").waitFor();
  assert.equal(await group.getByRole("combobox").inputValue(), "low");
  await page.getByText(/Quiet until \d\d:\d\d/).first().waitFor();
  assert.deepEqual(await page.evaluate(() => window.tones), []);
});

test("same words keep their own details until that notice leaves", async t => {
  const {page, tell, invokes} = await start(t);
  const panel = desk(page);
  assert.equal(await page.getByText("Quiet mode", {exact: true}).count(), 0);
  await tell({events: ["flock", "flock", "board"]});
  const rows = panel.locator("tr").filter({hasText: "Flock camera"});
  await rows.nth(1).getByRole("button", {name: "Details"}).tap();
  const selected = rows.locator("[aria-pressed=true]");
  await selected.waitFor();
  const id = invokes.find(item => item.id === "notices.read" && item.request.selected).request.selected;
  await panel.getByRole("button", {name: "Message", exact: true}).click();
  await panel.getByRole("searchbox", {name: "Filter History"}).fill("Flock");
  await tell({repeat: 0});
  await rows.filter({has: page.locator('td[title="2"]')}).waitFor();
  assert.equal(await selected.count(), 1);
  assert.equal(invokes.filter(item => item.id === "notices.read").at(-1).request.selected, id);
  await panel.getByRole("searchbox", {name: "Filter History"}).fill("");
  if (process.env.NOTICE_PROOF) for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
      await panel.evaluate(node => node.scrollIntoView({block: "start"}));
      const base = process.env.NOTICE_PROOF + "/" + width + "-" + size;
      await page.screenshot({path: base + ".png"});
      const history = panel.locator("table").first();
      await history.evaluate(node => node.scrollIntoView({block: "center"}));
      await page.screenshot({path: base + "-history.png"});
    }
  }
  await tell({drive: "stopped", next: true, events: ["flock"]});
  await panel.getByText(/This notice is no longer/).waitFor();
});

test("a reviewed quiet time reaches the other window and protects against an old press", async t => {
  const {page, tab, tell} = await start(t);
  const other = await tab(path);
  await action(other, "quiet").tap();
  await confirm(other).waitFor();
  await action(page, "quiet").tap();
  await tell({events: ["save_failed"]});
  await desk(page).getByText("Cannot save the recording.", {exact: true}).first().waitFor();
  await confirm(page).tap();
  await action(page, "resume").waitFor();
  await confirm(other).tap();
  await desk(other).getByText(/changed/i).first().waitFor();
  await action(other, "resume").waitFor();
  await other.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await other.getByText(/Quiet until \d\d:\d\d/).first().waitFor();
  await action(other, "resume").tap();
  await confirm(other).tap();
  await action(page, "quiet").waitFor();
});

test("an old reading disables the press, role loss leaves no access", async t => {
  const {page, hold, tell, invokes} = await start(t);
  const paused = hold(item => item.id === "notices.read");
  await paused.arrived;
  const panel = desk(page);
  await panel.locator('[data-result="notices.read"][data-stale=true]').waitFor();
  assert.ok(await action(page, "quiet").isDisabled());
  paused.release();
  await panel.locator('[data-result="notices.read"][data-stale=true]').waitFor({state: "detached"});
  await action(page, "quiet").tap();
  await confirm(page).waitFor();
  await tell({role: "viewer"});
  await confirm(page).tap();
  await page.waitForFunction(() => document.querySelector("#command-announcement").textContent.length > 0);
  assert.ok(!invokes.some(item => item.id === "notices.quiet" && item.decision && item.status === 200));
  await page.reload();
  await page.waitForFunction(() => window.workspace?.attempt != null);
  assert.equal(await action(page, "quiet").count(), 0);
});

test("a lost reply never repeats a write", async t => {
  const {page, invokes} = await start(t);
  await action(page, "quiet").tap();
  await confirm(page).waitFor();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const reply = await fetch(...args);
      if (args[1]?.headers && new Headers(args[1].headers).has("X-Workspace-Decision")) {
        window.fetch = fetch;
        throw new TypeError("lost");
      }
      return reply;
    };
  });
  await confirm(page).tap();
  await desk(page).getByText(/State unknown/).first().waitFor();
  await action(page, "resume").waitFor();
  assert.equal(invokes.filter(item => item.id === "notices.quiet" && item.decision).length, 1);
});
