"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const server = "tests.workspace.readiness_shell";
const inventory = "/work/devices/inventory";
const report = "inventory.readiness";
const warning = "Old report. Read again before relying on it.";
const tab = page => page.getByRole("tab", {name: "Equipment health"});
const button = (page, name) => page.getByRole("button", {name, exact: true});
const reports = view => view.invokes.filter(row => row.id === report);

async function equipment(t, path, hasTouch = false) {
  const view = await open(t, {path, server, hasTouch});
  await tab(view.page).click();
  assert.equal(reports(view).length, 0);
  return view;
}

async function finish(view) {
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
}

async function picture(page, name) {
  if (process.env.READINESS_PROOF) {
    await page.screenshot({path: process.env.READINESS_PROOF + "/" + name + ".png"});
  }
}

test("Equipment health reads once from Inventory and keeps the dated result after a lost press", async t => {
  const view = await equipment(t, inventory, true);
  const {page} = view;
  const check = button(page, "Check equipment");
  await check.tap();
  const result = page.locator('[data-result="inventory.readiness"]');
  const stamp = result.getByText("Report UTC 1970-01-01T12:05:00Z");
  await stamp.waitFor();
  const table = result.getByRole("grid", {name: "Checks"});
  const rows = table.locator("tbody tr[data-path]");
  assert.equal(await rows.count(), 4);
  assert.deepEqual(await table.locator("th").evaluateAll(headers => headers.map(th => th.title)),
    ["Equipment", "State", "Check", "Look in", "Link", "App driver", "Host driver", "Observed UTC", "Age at report"]);
  assert.ok(await table.getByRole("columnheader", {name: "Look in"}).evaluate(th =>
    th.getBoundingClientRect().right <= window.innerWidth));
  await picture(page, "equipment");
  const state = table.getByRole("columnheader", {name: "State"});
  await state.click();
  assert.equal(await rows.first().locator("td").nth(1).innerText(), "Incomplete");
  await state.click();
  assert.equal(await rows.first().locator("td").nth(1).innerText(), "Reported");
  await table.getByRole("columnheader", {name: "Equipment"}).click();
  assert.match(await rows.first().innerText(), /RTL-SDR/);
  const filter = result.getByRole("searchbox", {name: "Filter Checks"});
  await filter.fill("iwlwifi");
  assert.equal(await rows.count(), 1);
  await filter.clear();
  await page.waitForTimeout(10200);
  assert.equal(reports(view).length, 1);
  await view.tell({elapsed: 599});
  await check.click();
  await result.getByText(warning).waitFor();
  assert.equal(await result.getAttribute("data-stale"), "true");
  assert.ok(await check.isEnabled());
  const loss = route => route.request().postDataJSON().id === report ? route.abort() : route.fallback();
  await page.route("**/api/work/invoke", loss);
  await check.click();
  await page.locator('p[data-family="inventory.readiness"]').filter({hasText: /Refused|unknown/i}).waitFor();
  assert.ok(await result.getByText("Report UTC 1970-01-01T12:09:59Z").isVisible());
  await page.unroute("**/api/work/invoke", loss);
  await view.tell({elapsed: 600});
  await check.click();
  await result.getByText("Report UTC 1970-01-01T12:10:00Z").waitFor();
  await result.getByText(warning).waitFor({state: "hidden"});
  await finish(view);
});

test("Health keeps its controls and a viewer can check empty equipment", async t => {
  const view = await equipment(t, inventory + "?pane=health");
  const {page} = view;
  assert.equal(await page.getByRole("tab", {name: "Top board and shared ports"}).count(), 1);
  await button(page, "Check equipment").click();
  await page.getByText(/Report UTC/).first().waitFor();
  await view.tell({viewer: true, empty: true});
  await page.reload();
  await tab(page).click();
  assert.equal(await page.locator("#workspace-config").evaluate(el => JSON.parse(el.textContent)[0].role), "viewer");
  await button(page, "Check equipment").click();
  await page.getByText("No equipment to show. Check the sources.").waitFor();
  await readHats(page).click();
  await hatResult(page).getByText(/No HAT report yet/).waitFor();
  await finish(view);
});

test("HAT reports wait for a press", async t => {
  const view = await equipment(t, inventory);
  await button(view.page, "Read HAT reports").click();
  await view.page.getByText(/No HAT report yet/).first().waitFor();
  await finish(view);
});

const hats = "inventory.hats";
const hatCalls = view => view.invokes.filter(row => row.id === hats);
const hatResult = page => page.locator('[data-result="inventory.hats"]');
const readHats = page => button(page, "Read HAT reports");
const board = (page, port) => hatResult(page).getByRole("row").filter({hasText: port});

async function twoBoards(view) {
  await view.tell({port: "USB-A", elapsed: 300, data: {vbus: false, batt: 0, clock: "00:00:00"}});
  await view.tell({port: "USB-A", elapsed: 303, data: {usb_mode: "hub"}});
  await view.tell({port: "USB-B", data: {usb_mode: "otg", batt: 85}});
  await readHats(view.page).click();
  await board(view.page, "USB-B").waitFor();
}

test("a later selection wins, lost repeats recover, and leaving stops the reads", async t => {
  const view = await equipment(t, inventory + "?pane=health", true);
  const {page} = view;
  const result = hatResult(page);
  await twoBoards(view);
  const a = board(page, "USB-A");
  const b = board(page, "USB-B");
  await a.focus();
  await a.press("Enter");
  await result.getByText("Mixed report times.").waitFor();
  await result.getByText("0%", {exact: true}).waitFor();
  assert.equal(await button(a, "Inspect").getAttribute("aria-pressed"), "true");
  const slow = view.hold(event => event.id === hats);
  t.after(slow.release);
  const first = await slow.arrived;
  assert.equal(first.request.hat, hatCalls(view)[1].request.hat);
  await button(b, "Inspect").tap();
  await result.getByText("85%").waitFor();
  slow.release();
  await page.waitForTimeout(300);
  assert.equal(await button(b, "Inspect").getAttribute("aria-pressed"), "true");

  let failed = false;
  const drop = async route => {
    if (route.request().postDataJSON().id !== hats || failed) return route.fallback();
    failed = true;
    await page.waitForTimeout(1800);
    await route.abort();
  };
  await page.route("**/api/work/invoke", drop);
  await result.getByText(warning).waitFor();
  assert.ok(await button(b, "Inspect").isDisabled());
  assert.ok(await button(result, "All boards").isDisabled());
  assert.ok(await readHats(page).isEnabled());
  assert.ok(await result.getByText("85%").isVisible());
  await page.getByText(/Asked again in 10 s/).waitFor();
  await view.tell({port: "USB-B", data: {batt: 86}});
  await result.getByText("86%").waitFor({timeout: 20000});
  assert.ok(await button(b, "Inspect").isEnabled());
  assert.ok(await result.getByText(warning).isHidden());
  await page.unroute("**/api/work/invoke", drop);
  await button(result, "All boards").tap();
  await result.getByText(/Choose Inspect/).waitFor();
  const count = hatCalls(view).length;
  await page.waitForTimeout(5300);
  assert.equal(hatCalls(view).length, count);
  assert.equal(hatCalls(view).at(-1).request.hat, null);

  await button(a, "Inspect").click();
  await result.getByText("Mixed report times.").waitFor();
  await page.goto(view.origin + "/work/operate/calculator");
  await page.goto(view.origin + inventory);
  await tab(page).click();
  await page.waitForTimeout(5300);
  assert.equal(hatCalls(view).length, count + 1);
  assert.equal(reports(view).length, 0);
  await finish(view);
});

test("a refused HAT read leaves the earlier list and equipment check available", async t => {
  const view = await equipment(t, inventory);
  const {page} = view;
  await twoBoards(view);
  await view.tell({available: false});
  await readHats(page).click();
  await page.getByText(/Refused. The accessory report is unavailable/).first().waitFor();
  assert.ok(await board(page, "USB-A").isVisible());
  await button(page, "Check equipment").click();
  await page.locator('[data-result="inventory.readiness"]').getByText(/Report UTC/).waitFor();
  await finish(view);
});

test("the dock fits desktop and narrow displays at normal and largest text", async t => {
  const view = await equipment(t, inventory);
  const {page} = view;
  await twoBoards(view);
  await button(board(page, "USB-A"), "Inspect").click();
  const fields = hatResult(page).getByRole("grid", {name: "Fields"});
  await fields.waitFor();
  for (const size of ["normal", "largest"]) {
    if (size === "largest") {
      await page.evaluate(() => localStorage.setItem("cc.display", JSON.stringify({size: "largest"})));
      await page.reload();
      await tab(page).click();
      await readHats(page).click();
      await button(board(page, "USB-A"), "Inspect").click();
      await fields.waitFor();
    }
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      await fields.scrollIntoViewIfNeeded();
      await page.waitForTimeout(200);
      await picture(page, "hat-" + width + "-" + size);
      assert.ok(await fields.isVisible());
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (width === 390) {
        await button(fields, "Field").focus();
        const state = button(fields, "State");
        for (let step = 0; step < 10 && !await state.evaluate(node => node.matches(":focus")); step++) {
          await page.keyboard.press("ArrowRight");
        }
        assert.ok(await state.evaluate(node => node.matches(":focus")));
        assert.ok((await state.boundingBox()).x < width);
        await picture(page, "ages-" + width + "-" + size);
      }
    }
  }
  await finish(view);
});
