"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const {open} = require("./panel-page.cjs");
const config = {server: "tests.workspace.scanner_shell", path: "/work/devices/scanner-nodes", hasTouch: true};
const press = (page, key) => page.locator('button[data-command="scanners.' + key + '"][data-offer]').first();
const table = (page, key) => page.locator('[data-path="scanners.list.' + key + '"]');
const confirm = page => page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true});

async function review(page, key, words) {
  await press(page, key).tap();
  await confirm(page).waitFor();
  assert.match(await page.locator("dialog[open]").textContent(), words);
  await confirm(page).tap();
}

async function ready(t) {
  const view = await open(t, config);
  const {page} = view;
  page.setDefaultTimeout(9000);
  const link = page.getByRole("link", {name: "Open Firmware jobs"});
  assert.equal(await link.getAttribute("href"), "/work/devices/firmware?pane=jobs");
  await view.tell("attach");
  await press(page, "open").waitFor();
  assert.equal(await link.count(), 0);
  await page.reload();
  await press(page, "open").waitFor();
  return view;
}

async function shots(page) {
  if (!process.env.SCANNER_SHOTS) return;
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 800});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
      await page.screenshot({path: path.join(process.env.SCANNER_SHOTS, width + "-" + size + ".png")});
    }
  }
  await page.setViewportSize({width: 1280, height: 800});
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "normal");
}

test("a touch review, changed document, live details and a lost board", async t => {
  const view = await ready(t);
  const {page} = view;
  await review(page, "open", /Opens COM7/);
  const ports = table(page, "ports");
  await ports.getByText("Ready", {exact: true}).waitFor();
  await press(page, "list").tap();
  await press(page, "identify").waitFor();
  assert.ok(await press(page, "identify").isDisabled());
  await shots(page);
  const filter = ports.locator("input");
  await filter.fill("COM7");
  const sort = ports.locator("th button").first();
  await sort.tap();
  await press(page, "close").tap();
  await page.getByText(/The page changed\. Check the updated selection/).first().waitFor();
  assert.equal(await filter.inputValue(), "COM7");
  assert.equal(await sort.locator("..").getAttribute("aria-sort"), "ascending");
  assert.ok(await press(page, "identify").isVisible());
  await review(page, "close", /Closes COM7/);
  await page.getByText(/That board is no longer listed/).first().waitFor();
  await page.reload();
  await review(page, "open", /Opens COM7/);
  await press(page, "close").waitFor();
  await page.goto(view.origin + "/work/devices/health");
  await page.goto(view.origin + config.path);
  await press(page, "close").waitFor();
  await view.tell("unplug");
  await page.getByText("COM7 was closed or unplugged.", {exact: true}).waitFor();
  await press(page, "open").waitFor();
  assert.deepEqual(view.errors, []);
});

async function tabTo(page, target) {
  await target.waitFor();
  for (let n = 0; n < 120; n++) {
    if (await target.evaluate(el => el === document.activeElement)) {
      assert.ok(await target.evaluate(el => {
        const r = el.getBoundingClientRect();
        return r.top < innerHeight && r.bottom > 0 && r.left < innerWidth && r.right > 0;
      }));
      return;
    }
    await page.keyboard.press("Tab");
  }
  assert.fail("Cannot tab to " + target);
}

test("keyboard on a narrow screen", async t => {
  const view = await ready(t);
  const {page} = view;
  await page.setViewportSize({width: 360, height: 800});
  const ports = table(page, "ports");
  await tabTo(page, ports.locator("tbody tr[data-path]").first());
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await tabTo(page, confirm(page));
  await page.keyboard.press("Enter");
  await press(page, "close").waitFor();
  assert.ok(await ports.evaluate(el => el.contains(document.activeElement)), "focus returns to Ports");
  const boards = table(page, "boards");
  await tabTo(page, boards.locator("tbody tr[data-path]").first());
  await page.keyboard.press("Enter");
  await press(page, "identify").waitFor();
  for (const table of [ports, boards]) {
    const scroll = table.locator(".ct-scroll");
    await scroll.evaluate(el => { el.scrollLeft = el.scrollWidth; });
    assert.ok(await scroll.evaluate(el => {
      const r = el.getBoundingClientRect();
      return ["td", "td button"].every(selector => {
        const cell = el.querySelector("tr[data-path] " + selector).getBoundingClientRect();
        return cell.left >= r.left && cell.right <= r.right;
      });
    }));
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const close = async () => {
    await tabTo(page, ports.locator("tbody tr[data-path]").first());
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("Enter");
  };
  await close();
  await page.getByText(/The page changed/).first().waitFor();
  await close();
  await tabTo(page, confirm(page));
  await page.keyboard.press("Enter");
  await press(page, "open").waitFor();
  assert.deepEqual(view.errors, []);
});
