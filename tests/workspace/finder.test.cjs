"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const TAG = "A4:C1:38:0B:22:7F", KEYS = "A4:C1:38:0B:22:80", SHED = "00:0C:42:01:02:03";
const PAGE = {server: "tests.workspace.finder_shell", path: "/work/analyze/evidence"};

async function finder(t) {
  const view = await open(t, PAGE);
  const {page} = view;
  const panel = page.locator("section:has(> h2:text-is('Finder'))");
  const grid = panel.getByRole("grid", {name: "Heard in the last minute"});
  const row = address => grid.getByRole("row").filter({hasText: address});
  const button = name => panel.getByRole("button", {name, exact: true});
  const says = words => panel.getByText(words).first().waitFor();
  const tag = (rssi, more = {}) => ({address: TAG, name: "Beacon", rssi, ...more});
  const shot = async name => {
    if (process.env.FINDER_SHOTS) await page.screenshot({path: process.env.FINDER_SHOTS + "/" + name + ".png", fullPage: true});
  };
  await panel.waitFor();
  return {...view, panel, grid, row, button, says, tag, shot,
    addresses: () => grid.locator("tbody tr[data-path] td:first-child").allTextContents(),
    async quiet() {
      assert.equal((await view.tell({})).errors, 0);
      assert.deepEqual(view.errors, []);
    }};
}

test("a person picks a device, follows it to the end and gets the list back", async t => {
  const view = await finder(t);
  const {page, panel, grid, row, button, says, tell, tag, shot, invokes} = view;
  await says(/Choose a device to follow\. Nothing heard since \d\d:\d\d:\d\d UTC\. Finder starts no radio\./);
  await shot("empty");
  await tell({advertise: [tag(-60), {address: KEYS, name: "Keys", rssi: -80}], wifi: {}});
  await row(SHED).waitFor();
  await grid.getByRole("button", {name: /^Signal/}).click();
  await assert.doesNotReject(grid.locator("th[aria-sort=ascending]").waitFor());
  assert.equal((await view.addresses())[0], KEYS);
  const filter = panel.getByRole("searchbox", {name: /Heard in the last minute/});
  await filter.fill("bluetooth");
  await row(SHED).waitFor({state: "detached"});
  await shot("heard");

  const address = panel.getByRole("textbox", {name: "Address"});
  await panel.getByRole("radio", {name: "Bluetooth"}).check();
  await address.fill(KEYS.slice(0, 8));
  await address.evaluate(input => input.setSelectionRange(3, 3));
  await row(TAG).getByRole("button", {name: "Start"}).click();
  await panel.getByText("HOT, 5 of 7", {exact: true}).waitFor();
  assert.equal(await address.inputValue(), KEYS.slice(0, 8));
  assert.equal(await address.evaluate(input => input.selectionStart), 3);
  await grid.waitFor({state: "hidden"});
  for (const rssi of [-49, -48, -49, -48, -49, -48]) await tell({advertise: [tag(rssi)]});
  await panel.getByText(/^(VERY HOT, 6|HOLY MOLY!, 7) of 7$/).waitFor();
  await shot("hunt");

  await address.fill(KEYS);
  await button("Start at address").click();
  await says("Finder is following " + TAG + ". Stop it first.");
  await address.fill("A4:C1");
  await button("Start at address").click();
  await says("Enter 12 hex digits, such as A4:C1:38:0B:22:7F.");
  assert.equal(await address.inputValue(), "A4:C1");

  await button("Meter colder").click();
  await panel.getByText("-4 dB", {exact: true}).waitFor();
  const peak = () => panel.locator(".ws-fact").filter({hasText: "Peak"}).last().innerText();
  const before = await peak();
  for (const rssi of [-70, -71, -72, -73, -74, -75]) await tell({advertise: [tag(rssi)]});
  await button("Reset peak").click();
  await page.waitForFunction(([selector, text]) => ![...document.querySelectorAll(selector)]
    .some(node => node.innerText === text), [".ws-fact", before]);

  await page.locator('a[href="/work/analyze/map"]').first().click();
  await panel.waitFor({state: "detached"});
  await page.goBack();
  await panel.getByText(TAG).first().waitFor();
  assert.equal((await tell({})).running, true);

  const source = panel.getByRole("grid", {name: "Sources"}).getByRole("row").filter({hasText: "host_ble:default"});
  await source.getByRole("gridcell", {name: "Running", exact: true}).or(source.getByText("Running", {exact: true})).first().waitFor();
  await tell({scan: "stop"});
  await source.getByText("Idle", {exact: true}).waitFor();
  assert.match(await source.innerText(), /Leading|host_ble/);
  await tell({advertise: [], wifi: {}});
  await button("Stop").click();
  await says(/^Choose a device to follow\./);
  assert.equal((await tell({})).running, false);
  await row(TAG).getByRole("button", {name: "Start"}).waitFor();
  assert.deepEqual(invokes.filter(entry => entry.id === "finder.start").map(entry => entry.status), [200, 409, 400]);
  await view.quiet();
});

test("the list keeps its sort through a hunt", async t => {
  const view = await finder(t);
  await view.tell({advertise: [view.tag(-60), {address: KEYS, name: "Keys", rssi: -80}], wifi: {rssi: -70}});
  await view.row(SHED).waitFor();
  await view.grid.getByRole("button", {name: /^Signal/}).click();
  assert.deepEqual(await view.addresses(), [KEYS, SHED, TAG]);
  await view.row(KEYS).getByRole("button", {name: "Start"}).click();
  await view.panel.getByText("WARM, 3 of 7", {exact: true}).waitFor();
  await view.button("Stop").click();
  await view.says(/^Choose a device to follow\./);
  await view.row(SHED).waitFor();
  assert.deepEqual(await view.addresses(), [KEYS, SHED, TAG]);
  await view.quiet();
});

test("keys alone start and stop a hunt on a narrow screen", async t => {
  const view = await finder(t);
  const {page, panel, grid, row, button, tell, tag, shot} = view;
  await page.setViewportSize({width: 360, height: 800});
  await tell({advertise: [tag(-60), {address: KEYS, name: "Keys", rssi: -80}]});
  await row(TAG).waitFor();
  const seen = async () => {
    const state = await page.evaluate(() => {
      const node = document.activeElement, box = node.getBoundingClientRect(), style = getComputedStyle(node);
      return {name: node.innerText || node.type, inside: box.top >= 0 && box.bottom <= innerHeight && box.left >= 0 && box.left < innerWidth,
        ring: node.matches(":focus-visible") && (style.outlineStyle !== "none" || style.boxShadow !== "none"),
        page: document.documentElement.scrollWidth <= innerWidth};
    });
    assert.ok(state.inside && state.ring && state.page, JSON.stringify(state));
    return state.name;
  };
  const until = async (key, done) => {
    for (let presses = 0; presses < 40; presses++) {
      await page.keyboard.press(key);
      const name = await seen();
      if (await page.evaluate(done)) return name;
    }
    assert.fail("not reached with " + key);
  };
  await panel.getByRole("searchbox", {name: /Heard in the last minute/}).focus();
  await until("Tab", () => !!document.activeElement.closest("tbody"));
  await until("ArrowRight", () => document.activeElement.innerText === "Start");
  await shot("narrow-heard");
  const chosen = await page.evaluate(() => document.activeElement.closest("tr").cells[0].innerText);
  await page.keyboard.press("Enter");
  await panel.getByText(/, \d of 7$/).first().waitFor();
  await shot("narrow-hunt");
  await until("Shift+Tab", () => document.activeElement.innerText === "Stop" && !!document.activeElement.dataset.command);
  await page.keyboard.press("Enter");
  // The table holds a hunt's old rows, greyed, for a while, so a row alone does not show the end.
  await view.says(/^Choose a device to follow\./);
  assert.equal((await tell({})).running, false);
  await page.waitForFunction(address => [...document.querySelectorAll("tr[data-path]:not(.ct-gone)")]
    .some(tr => tr.innerText.includes(address) && [...tr.querySelectorAll("button")].some(button => !button.disabled)), chosen);

  await row(chosen).scrollIntoViewIfNeeded();
  const pinned = await grid.evaluate(table => {
    const port = table.parentElement;
    port.scrollLeft = port.scrollWidth;
    const edge = port.getBoundingClientRect();
    return [...table.tBodies[0].querySelector("tr[data-path]").cells].slice(0, 2).map(cell => {
      const box = cell.getBoundingClientRect();
      return box.left >= edge.left - 1 && box.right <= edge.right + 1;
    });
  });
  await shot("narrow-last-column");
  assert.deepEqual(pinned, [true, true]);
  await view.quiet();
});

test("the mounted meter clears the last reading during silence and announces its return", async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  await page.evaluate(() => {
    window.CCPanel = {view(name, mount) {
      if (name === "finder-meter") window.meter = mount(document.body, {
        el: (tag, props) => Object.assign(document.createElement(tag), props)
      });
    }};
  });
  await page.addScriptTag({path: require.resolve(
    "../../src/ui/web/workspace/pages/analyze/evidence/finder-meter.view.js")});
  const readings = await page.evaluate(() => {
    const status = document.querySelector("[role=status]");
    const changes = new MutationObserver(() => {});
    changes.observe(status, {childList: true, characterData: true, subtree: true});
    function draw(graph) {
      window.meter.update(graph);
      return {words: status.textContent, changed: changes.takeRecords().length > 0,
        path: document.querySelector("svg path")?.getAttribute("d") ?? null};
    }
    const live = {level: 0, word: "VERY COLD, 1 of 7", smoothed: -90, points: [{age: 0, dbm: -90}]};
    const silent = age => ({level: null, word: null, smoothed: null,
      points: age <= 30 ? [{age, dbm: -90}] : []});
    return [draw(live), draw({...live, smoothed: -89}), draw(silent(13)), draw(silent(90)),
      draw(live), draw(null)];
  });
  const words = "VERY COLD, 1 of 7, minus 90 dBm";
  assert.deepEqual(readings.map(row => row.words), [words, words, "", "", words, ""]);
  assert.equal(readings[1].changed, false);
  assert.match(readings[2].path, /^M340\.0 /);
  assert.equal(readings[3].path, "");
  assert.equal(readings[4].changed, true);
  assert.equal(readings[5].path, null);
});

test("the last seconds grow in place, and a lookalike is followed", async t => {
  const view = await finder(t);
  const {page, panel, row, button, tell, tag, shot} = view;
  await tell({advertise: [tag(-80)]});
  await row(TAG).getByRole("button", {name: "Start"}).click();
  const history = panel.getByRole("grid", {name: "History, last 30 seconds"});
  const rows = history.locator("tbody tr[data-path]");
  const line = panel.getByRole("img", {name: "Smoothed signal over the last 30 seconds"}).locator("path");
  const xs = async () => (await line.getAttribute("d")).match(/L[\d.]+/g).map(step => Number(step.slice(1)));
  await rows.first().waitFor();
  await history.getByRole("button", {name: /^Reading/}).click();
  for (const rssi of [-70, -62, -56, -50, -50, -50]) await tell({advertise: [tag(rssi), tag(rssi + 1)]});
  await page.waitForFunction(() => /[67] of 7/.test(document.querySelector("section [role=status].ws-secondary")?.textContent));
  assert.ok(await rows.count() > 5);
  assert.match(await rows.first().innerText(), /-80 dBm/);
  await history.locator("th[aria-sort=ascending]").filter({hasText: "Reading"}).waitFor();
  const drawn = await xs();
  assert.deepEqual(drawn, [...drawn].sort((a, b) => a - b));
  await history.getByRole("button", {name: /^Reading/}).click();
  await history.locator("th[aria-sort=descending]").filter({hasText: "Reading"}).waitFor();
  const turned = await xs();
  assert.deepEqual(turned, [...turned].sort((a, b) => a - b));

  await button("Reset peak").click();
  await history.getByText("Peak reset", {exact: true}).waitFor();
  await shot("graph");

  await panel.getByText("No other device has this name and maker.").waitFor();
  await tell({advertise: [{address: KEYS, name: "Beacon", rssi: -70}]});
  await panel.getByText("1 other device has this name and maker.").waitFor();
  await shot("lookalikes");
  await button("Follow this one").click();
  await history.getByText("Address changed to " + KEYS, {exact: true}).waitFor();
  await panel.locator(".ws-fact").filter({hasText: "Address"}).filter({hasText: KEYS}).first().waitFor();

  await page.setViewportSize({width: 360, height: 800});
  await line.scrollIntoViewIfNeeded();
  await shot("narrow-graph");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await button("Stop").click();
  await line.waitFor({state: "detached"});
  await panel.getByText("No hunt is running.").waitFor();
  await view.quiet();
});
