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
  await picture(page, "equipment");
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
  await finish(view);
});
