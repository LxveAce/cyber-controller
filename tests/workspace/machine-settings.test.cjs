"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

test("no workspace script uses a retired machine setting", () => {
  const root = path.resolve(__dirname, "../../src/ui/web/workspace");
  for (const file of fs.readdirSync(root, {recursive: true}).filter(file => file.endsWith(".js"))) {
    const source = fs.readFileSync(path.join(root, file), "utf8");
    assert.doesNotMatch(source, /\b(?:preferences\.(?:ports|load|restore|browse)|equipment\.(?:reload|choose|full|apply|browse|touch|reset|save|token)|appearance\.(?:folders|edit|browse|folder)|updates\.auto|health\.preferPort)\b/, file);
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
    return cells.length === 6 && Array.from(cells).every(td => td.scrollWidth <= td.clientWidth);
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

test("review and confirm machine settings on a narrow screen", {timeout: 90000}, async t => {
  const {page, origin, invokes, tell, errors} = await open(t, {
    path: "/work/settings/preferences?pane=equipment", server: "tests.workspace.test_machine_settings",
    hasTouch: true
  });
  await page.setViewportSize({width: 390, height: 844});
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "largest");
  const panel = page.locator("section:has(> h2:text-is('This computer'))")
    .filter({has: page.locator("[data-result='machine.read']")});
  const current = panel.locator("[data-result='machine.read']");
  const dialog = page.locator("dialog[open]");
  const choose = async name => {
    await dialog.getByRole("button", {name, exact: true}).tap();
    await dialog.waitFor({state: "hidden"});
  };
  const press = name => panel.getByRole("button", {name}).tap();
  const shown = value => current.getByText(value, {exact: true}).waitFor();
  await shown("115200, the default.");
  assert.equal(await tell(["COM5"]), 0);
  await press(/^Refresh ports/);
  await press(/^Set /);
  await dialog.getByText(/Preferred port: COM5 instead of None/).waitFor();
  await choose("Cancel");
  assert.equal(await tell(["COM5"]), 1);
  await press(/^Set /);
  await choose("Confirm");
  await shown("COM5");
  assert.equal(await tell([]), 2);
  await press(/^No preference/);
  await choose("Confirm");
  await shown("None.");
  await panel.locator("[data-family='machine.serial'] select").selectOption("230400");
  await press(/^Change serial speed/);
  await dialog.getByText(/230400 instead of 115200/).waitFor();
  await choose("Confirm");
  await shown("230400, your choice.");
  await panel.locator("[data-family='machine.flash'] select").selectOption("460800");
  await press(/^Change flash speed/);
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
  await choose("Confirm");
  await panel.locator("p[data-family='machine.flash']").getByText(/State unknown/).waitFor();
  await press(/^Reload$/);
  await shown("460800, your choice.");
  assert.deepEqual(invokes.filter(x => x.id === "machine.port").map(x => x.status), [428, 428, 200, 428, 200]);
  assert.equal(await tell([]), 2);
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));

  await page.goto(origin + "/work/settings/updates");
  const automatic = page.locator("section:has(> h2:text-is('Automatic checks'))");
  await automatic.getByText("On.", {exact: true}).waitFor();
  await automatic.getByRole("button", {name: /^Turn off/}).tap();
  await dialog.getByText(/Automatic checks: Off instead of On/).waitFor();
  await choose("Confirm");
  await automatic.getByText("Off.", {exact: true}).waitFor();
  await automatic.getByRole("button", {name: /^Turn on/}).tap();
  await dialog.getByText(/network address/).waitFor();
  await choose("Cancel");
  assert.deepEqual(invokes.filter(x => x.id === "updateChecks.set").map(x => x.status), [428, 200, 428]);
  assert.deepEqual(errors, []);
});
