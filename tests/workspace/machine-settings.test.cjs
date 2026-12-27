"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

test("no workspace script uses the retired Preferences port request", () => {
  const root = path.resolve(__dirname, "../../src/ui/web/workspace");
  for (const file of fs.readdirSync(root, {recursive: true}).filter(file => file.endsWith(".js"))) {
    const source = fs.readFileSync(path.join(root, file), "utf8");
    assert.ok(!source.includes("preferences.ports"), file);
    if (file.endsWith("preferences.js")) assert.ok(!source.includes('"ports"'), file);
  }
});

test("Refresh ports reads once per press on Preferences and Equipment", {timeout: 90000}, async t => {
  const path = "/work/settings/preferences";
  const {page, origin, invokes, tell, errors} = await open(t, {
    path, server: "tests.workspace.test_machine_settings", hasTouch: true
  });
  const button = page.locator("button[data-command='machine.ports']");
  const result = page.locator("[data-result='machine.ports']");
  const shown = message => result.getByText(message, {exact: true}).waitFor();
  await page.locator("section:has(> h2:text-is('This computer'))").filter({has: button}).waitFor();
  await button.waitFor();
  await page.setViewportSize({width: 390, height: 800});
  assert.equal(await tell(["COM10", "COM9"]), 0);
  await button.click();
  await shown("2 ports found.");
  const message = result.locator("[data-path='machine.ports.message']");
  assert.equal(await message.innerText(), "2 ports found.");
  const filter = result.getByRole("searchbox", {name: "Filter ports", exact: true});
  await result.getByText("Filter ports", {exact: true}).waitFor();
  assert.deepEqual(await result.locator("tbody tr td:first-child").allTextContents(), ["COM9", "COM10"]);
  await filter.fill("COM9");
  assert.deepEqual(await result.locator("tbody tr td:first-child").allTextContents(), ["COM9"]);
  await filter.fill("");
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "largest");
  await page.waitForFunction(() => {
    const cells = document.querySelectorAll("[data-result='machine.ports'] tbody td");
    return cells.length === 4 && Array.from(cells).every(td => td.scrollWidth <= td.clientWidth);
  });
  assert.ok(await page.locator("#document").evaluate(node => node.scrollWidth <= node.clientWidth));
  assert.equal(await tell([]), 1);
  await button.press("Enter");
  await shown("No serial port is plugged in.");
  assert.equal(await result.innerText(), "No serial port is plugged in.");
  assert.equal(await result.getByText("COM9").count(), 0);

  await page.goto(origin + path + "?pane=equipment");
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "largest");
  await button.waitFor();
  for (let index = 0; index < 3; index++) {
    const port = "USB-" + index;
    assert.equal(await tell([port]), index + 2);
    await button.tap();
    await result.getByText(port, {exact: true}).waitFor();
  }
  assert.ok(await result.evaluate(node => node.scrollWidth <= node.clientWidth));
  assert.equal(await message.innerText(), "1 port found.");
  await page.setViewportSize({width: 1280, height: 900});
  await page.locator("#workspace").evaluate(node => delete node.dataset.textSize);
  assert.equal(await tell([]), 5);
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Settings", "This computer", "Refresh ports"]) {
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  }
  await shown("No serial port is plugged in.");
  assert.equal(await tell(["COM5"]), 6);
  await page.locator("body").press("Control+K");
  const input = page.getByRole("combobox", {name: "Find a page or command"});
  await input.fill("Refresh ports");
  await page.getByRole("option", {name: /^Refresh ports\b/}).click();
  await input.press("Enter");
  await shown("1 port found.");
  assert.equal(await tell([]), 7);
  const reads = invokes.filter(entry => entry.id === "machine.ports");
  assert.equal(reads.length, 7);
  assert.ok(reads.every(entry => entry.status === 200 && !entry.decision));

  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const reply = await fetch(...args);
      if (reply.url.endsWith("/api/work/invoke")) {
        window.fetch = fetch;
        throw new TypeError("Lost reply");
      }
      return reply;
    };
  });
  await button.click();
  await page.locator("p[data-family='machine.ports']").getByText(/State unknown/).waitFor();
  assert.equal(await tell(["COM4"]), 8);
  await button.click();
  await result.getByText("COM4", {exact: true}).waitFor();
  assert.equal(await tell([]), 9);
  assert.deepEqual(errors, []);
});
