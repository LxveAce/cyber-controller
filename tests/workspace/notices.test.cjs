"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");
const {pick} = require("../../src/ui/web/workspace/kit/frame.js");

test("eligibility by kind, age, state and quiet", () => {
  for (const [kind, severity, state, age, quiet, expected] of [
    ["detection", "notice", "new", 30, false, true],
    ["detection", "notice", "shown", 31, false, false],
    ["detection", "notice", "shown", 1, false, true],
    ["detection", "notice", "dismissed", 1, false, false],
    ["detection", "notice", "silenced", 1, false, false],
    ["detection", "notice", "new", 1, true, false],
    ["detection", "notice", "new", 1, "tomorrow", false],
    ["save_failed", "urgent", "acknowledged", 100, true, true],
    ["save_failed", "urgent", "ended", 1, false, false],
    ["save_failed", "urgent", "cleared", 30, true, true],
    ["save_failed", "urgent", "cleared", 31, false, false],
    ["board_lost", "urgent", "new", 3600, true, true],
    ["storage", "warning", "new", 900, true, true],
    ["storage", "warning", "acknowledged", 1, false, false],
    ["stop", "notice", "new", 1, false, false],
    ["flood", "notice", "new", 1, false, false]
  ]) {
    const row = {kind, severity, state, at: 5000 - age, last: 5000 - age, id: "row"};
    const alerts = {value: [row], temporary: quiet === true, scheduled_until: typeof quiet === "string" ? quiet : null};
    assert.equal(pick(alerts, {now: 5000, dismissed: () => false}), expected ? row : null, JSON.stringify(row));
    assert.equal(pick(alerts, {now: 5000, dismissed: id => id === row.id}), null);
  }
});

const path = "/work/operate/calculator";
const banner = page => page.locator("#field-banner-root");
const pane = page => page.locator("#dock-tab-alerts-pane");
const action = (page, name = "Dismiss here") => banner(page).getByRole("button", {name, exact: true});
const showing = (page, text) => banner(page).filter({hasText: text}).waitFor();
const safety = page => page.locator("#field-safety-root").filter({hasText: "No stop observed"}).waitFor();

async function read(page) {
  const response = page.waitForResponse(r => r.url().endsWith("/api/work/status"));
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const status = await (await response).json();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  return status.alerts;
}

async function start(t, init) {
  const view = await open(t, {server: "tests.workspace.notices_shell", path, live: true, hasTouch: true, init});
  await pane(view.page).getByText("No current alerts").waitFor({state: "attached"});
  assert.equal(await banner(view.page).locator("button").count(), 2);
  t.after(() => {
    assert.deepEqual(view.errors, []);
    assert.deepEqual(view.requests.filter(url => !url.startsWith("/work/") && ![
      "/api/work/describe", "/api/work/status", "/api/work/commands", "/api/work/outcomes",
      "/api/work/outcomes/seen", "/api/work/invoke", "/api/work/routes"
    ].includes(url)), []);
  });
  view.change = async data => { await view.tell(data); return read(view.page); };
  return view;
}

test("priority, repeats, focus across ten updates, both placements and sizes", async t => {
  const view = await start(t);
  const {page, change} = view;
  await change({running: true, events: ["flock", "airtag"], placement: "top"});
  await showing(page, "Flock camera");
  assert.equal(await banner(page).evaluate(el => el.nextElementSibling.id), "document");
  const initial = await banner(page).getAttribute("data-id");
  await change({repeat: 1});
  assert.equal(await banner(page).getAttribute("data-id"), initial);
  const data = await change({events: ["flock"], placement: "bottom"});
  const id = data.value[0].id;
  assert.notEqual(id, initial);
  assert.equal(await banner(page).getAttribute("data-id"), id);
  assert.equal(await banner(page).evaluate(el => el.nextElementSibling.id), "dock");
  await action(page, "Details").click();
  for (let i = 0; i < 10; i++) {
    await change({repeat: 2});
    assert.equal(await page.evaluate(() => document.activeElement.dataset.id), id);
  }
  assert.match(await pane(page).innerText(), /3 notices, 0 held, 14 reports/);
  assert.match(await pane(page).innerText(), /UTC/);
  await change({events: ["stop_all", "board", ...Array(100).fill("airtag"), "save_failed"]});
  await showing(page, "Cannot save");
  await change({events: ["stop"], quiet: true});
  await showing(page, "Cannot save");
  await safety(page);
  assert.match(await page.locator("#drive").innerText(), /Urgent.*103 notices.*Quiet/);
  for (const width of [1280, 390, 360]) {
    await page.setViewportSize({width, height: width === 1280 ? 900 : 844});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((el, value) => el.dataset.textSize = value, size);
      assert.ok(await page.locator("#stop-all").evaluate(el => {
        const r = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(r.x + 5, r.y + 5));
      }));
      assert.ok(await banner(page).evaluate(el => el.scrollWidth <= el.clientWidth));
      assert.ok(await page.locator("#document").evaluate(el => el.offsetHeight >= 90),
        await page.locator(".ws-dock").evaluate(el => el.style.cssText + " " + el.offsetHeight));
      if (process.env.NOTICE_PICTURES && width !== 360) {
        await page.screenshot({path: process.env.NOTICE_PICTURES + "/notices-" + width + "-" + size + ".png"});
      }
    }
  }
  await change({drive: "stopped"});
  assert.match(await page.locator("#drive").innerText(), /Last drive 103 notices/);
  await change({drive: "stopped", next: true});
  assert.match(await pane(page).textContent(), /This drive.*0 notices[^]*Last drive.*103 notices/);
  await change({drive: "discarded"});
  assert.match(await pane(page).textContent(), /Recording discarded\nLast drive.*103 notices/);
});

test("dismissal, undo, reload, another tab, access loss and a new instance", async t => {
  const {page, change, tab} = await start(t);
  await change({running: true, events: ["board", "stop_all"], age: 3600});
  await showing(page, "STOP ALL requested");
  await action(page).tap();
  await showing(page, "Board disconnected");
  const other = await tab(path);
  await showing(other, "STOP ALL requested");
  await page.reload();
  await showing(page, "Board disconnected");
  await action(page, "Details").click();
  await pane(page).getByRole("button", {name: "Show again"}).click();
  await showing(page, "STOP ALL requested");
  await action(page).click();
  await action(page).click();
  await banner(page).waitFor({state: "hidden"});
  assert.equal(await page.evaluate(() => document.activeElement.id), "dock-tab-alerts");
  await action(other).tap();
  await showing(other, "Board disconnected");
  await action(other).tap();
  await safety(page);
  await safety(other);
  await change({restart: true});
  await showing(page, "STOP ALL requested");
  await action(page).tap();
  await change({events: ["stop_all"]});
  await showing(page, "STOP ALL requested");
  await action(page).tap();
  await change({role: "viewer"});
  assert.match(await pane(page).textContent(), /Local operator access required/);
  await banner(page).waitFor({state: "hidden"});
  assert.doesNotMatch(await pane(page).textContent(), /This drive|Board disconnected/);
  await safety(page);
  await change({role: "operator"});
  await showing(page, "STOP ALL requested");
  await change({fail: true});
  await showing(page, "Last known");
  await safety(page);
  assert.ok(await action(page).isDisabled());
});

test("quiet, acknowledgements and recovery apply across tabs, storage refused", async t => {
  const {page, change, tab} = await start(t, () => {
    Object.defineProperty(window, "sessionStorage", {get() { throw new Error("storage refused"); }});
  });
  await change({events: ["flock"], quiet: true});
  assert.ok(await banner(page).isHidden());
  await change({events: ["storage"]});
  await showing(page, "Storage low");
  const other = await tab(path);
  await showing(other, "Storage low");
  await change({events: ["storage"], state: "acknowledged"});
  await read(other);
  await banner(other).waitFor({state: "hidden"});
  await change({events: ["save_failed"], state: "acknowledged"});
  await read(other);
  await showing(other, "Cannot save");
  await change({events: ["save_failed"], state: "cleared"});
  await showing(page, "Cleared.");
  await showing(page, "Dismissal lasts on this page.");
  await action(page).click();
  await change({quiet: false});
  await showing(page, "Flock camera");
});

test("a swapped row cannot take the press, and shortcuts respect the focused control", async t => {
  const {page, change} = await start(t);
  await change({events: ["storage"]});
  await showing(page, "Storage low");
  await action(page).evaluate(el => {
    window.presses = [];
    for (const type of ["pointerdown", "click"]) el.addEventListener(type, () => window.presses.push(type));
  });
  const center = async () => {
    const box = await action(page).boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  };
  await center();
  await page.mouse.down();
  await change({events: ["save_failed"]});
  await showing(page, "Cannot save");
  await center();
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => window.presses), ["pointerdown", "click"]);
  assert.match(await banner(page).innerText(), /Cannot save/);
  await page.keyboard.press("Shift+F8");
  await showing(page, "Cannot save");
  const seenAt = await page.evaluate(() => performance.now());
  await page.waitForFunction(start => performance.now() - start > 1050, seenAt);
  await page.evaluate(() => {
    function key(target, extra = {}) {
      target.dispatchEvent(new KeyboardEvent("keydown", {key: "F8", shiftKey: true, bubbles: true, ...extra}));
    }
    for (const extra of ["repeat", "isComposing", "altKey", "ctrlKey", "metaKey"]) key(document.body, {[extra]: true});
    for (const [tag, attribute, value] of [
      ["input"], ["select"], ["textarea"], ["div", "contenteditable"], ["div", "data-terminal"],
      ["div", "role", "grid"], ["div", "role", "menu"], ["dialog", "open"],
      ["div", "role", "terminal"], ["div", "role", "combobox"]
    ]) {
      const holder = document.createElement(tag);
      if (attribute) holder.setAttribute(attribute, value || "");
      document.body.append(holder);
      key(holder);
      holder.remove();
    }
  });
  await showing(page, "Cannot save");
  await page.keyboard.press("Shift+F8");
  await showing(page, "Storage low");
  await action(page).tap();
  await banner(page).waitFor({state: "hidden"});

  await change({events: ["stop_all"]});
  await showing(page, "STOP ALL requested");
  const box = await action(page).boundingBox();
  const point = {x: box.x + box.width / 2, y: box.y + box.height / 2};
  const touch = await page.context().newCDPSession(page);
  const dispatch = (type, touchPoints) => touch.send("Input.dispatchTouchEvent", {type, touchPoints});
  await dispatch("touchStart", [point]);
  await change({events: ["stop_all"]});
  const id = await banner(page).getAttribute("data-id");
  await dispatch("touchEnd", []);
  await page.waitForFunction(() => window.presses.at(-1) === "click");
  assert.equal(await banner(page).getAttribute("data-id"), id);
  await action(page).tap();
  await banner(page).waitFor({state: "hidden"});
});

test("a stale reading keeps the row, and denied access clears the tab", async t => {
  const {page, change, tell} = await start(t);
  await change({events: ["board", "stop_all"]});
  await action(page).click();
  await showing(page, "Board disconnected");
  await change({stale: true});
  await showing(page, "Last known · notices unavailable");
  assert.ok(await action(page).isDisabled());
  assert.match(await pane(page).textContent(), /Board disconnected/);
  await change({stale: false});
  await showing(page, "Board disconnected");
  await tell({denied: true});
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await banner(page).waitFor({state: "hidden"});
  assert.doesNotMatch(await pane(page).textContent(), /Board disconnected/);
  await change({denied: false});
  await showing(page, "STOP ALL requested");
});

test("one announcement per id waits for the dialog, menu and first use", async t => {
  const {page, change} = await start(t);
  await page.evaluate(() => {
    window.said = [];
    const line = document.querySelector("#notice-announcement");
    new MutationObserver(() => { if (line.textContent) window.said.push(line.textContent); })
      .observe(line, {childList: true});
  });
  await page.locator("#lamp").click();
  await change({events: ["storage"]});
  await showing(page, "Storage low");
  assert.ok(await action(page).isDisabled());
  assert.deepEqual(await page.evaluate(() => window.said), []);
  await page.locator("#cancel").click();
  await page.waitForFunction(() => window.said.length === 1);
  await page.locator("#menus button").first().click();
  await change({events: ["stop_all"]});
  assert.ok(await action(page).isDisabled());
  await page.keyboard.press("Escape");
  await page.waitForFunction(() => window.said.length === 2);
  await action(page).click();
  await showing(page, "Storage low");
  assert.equal(await page.evaluate(() => window.said.length), 2);
  await change({gate: true, events: ["save_failed"]});
  await page.reload();
  await page.locator("#first-use[open]").waitFor();
  await showing(page, "Cannot save");
  assert.ok(await action(page).isDisabled());
});
