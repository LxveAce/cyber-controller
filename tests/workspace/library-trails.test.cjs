"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a live snapshot, a saved trail and one reviewed save", {timeout: 90000}, async t => {
  const {page, errors, hold, invokes, requests} = await open(t, {
    path: "/work/capture/library", server: "tests.workspace.test_trails", hasTouch: true
  });
  page.setDefaultTimeout(10000);
  const panel = page.locator("section:has(> h2:text-is('Saved recordings'))");
  const button = (id, area = panel) => area.locator('[data-command="library.' + id + '"]:visible').first();
  const row = text => panel.locator("tr").filter({hasText: text});
  const snapshot = button("snapshot", row("River walk"));
  const preview = panel.locator('[data-result="library.snapshot"]');
  const saved = panel.locator('[data-result="library.trail"]');
  const name = panel.getByRole("textbox", {name: "Trail name"});
  const replace = panel.getByRole("checkbox", {name: "Replace existing"});
  const review = page.locator("dialog[open]");
  const frames = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  async function picture(label, area, width, size) {
    await area.evaluate(node => {
      node.scrollIntoView({block: "center", inline: "nearest"});
      const table = node.closest(".ct-scroll");
      if (table) table.scrollLeft = 0;
    });
    const box = await area.boundingBox();
    assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1, JSON.stringify(box));
    if (process.env.TRAIL_PROOF) {
      await page.screenshot({path: process.env.TRAIL_PROOF + "/" + width + "-" + size + "-" + label + ".png"});
    }
  }
  try {
    await snapshot.waitFor();
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Capture", "Library"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    await page.getByRole("menu").getByRole("menuitem", {name: /^List saved trails/}).click();
    const old = button("trail", row("Old_path.geojson"));
    await old.waitFor();
    const late = hold(item => item.id === "library.snapshot");
    await snapshot.press("Enter");
    await late.arrived;
    await old.tap();
    await saved.getByText("Coordinates (2)").waitFor();
    const reply = page.waitForResponse(r => r.request().postDataJSON()?.id === "library.snapshot");
    late.release();
    await (await reply).finished();
    await frames();
    assert.equal(await preview.locator("svg").count(), 0);
    await name.fill("Previous");
    await replace.check();
    await snapshot.tap();
    await preview.getByText("Coordinates (504)").waitFor();
    await preview.locator('[data-state="ready"]').waitFor({state: "attached"});
    assert.equal(await name.inputValue(), "");
    assert.equal(await replace.isChecked(), false);
    assert.equal(await panel.locator('svg[role="img"]').count(), 1);
    const line = area => area.locator("svg > path[fill=none]").getAttribute("d");
    const path = await line(preview);
    assert.equal(path.match(/M/g).length, 2);
    assert.equal(path.match(/L/g).length, 502);
    await preview.getByRole("button", {name: "World"}).tap();
    assert.equal((await line(preview)).match(/M/g).length, 3);
    await preview.getByRole("button", {name: "Fit points"}).tap();
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
        await frames();
        await picture("recordings", snapshot, width, size);
        await picture("map", preview.locator("svg"), width, size);
      }
    }
    await name.fill("North shore");
    await button("saveTrail").focus();
    await page.keyboard.press("Control+K");
    const palette = page.getByRole("combobox", {name: "Find a page or command"});
    await palette.fill("Save trail");
    await palette.press("Enter");
    assert.match(await review.innerText(), /504 displayed GPS points/);
    await review.getByRole("button", {name: "Cancel", exact: true}).tap();
    await button("saveTrail").tap();
    await review.getByRole("button", {name: "Confirm", exact: true}).tap();
    await panel.getByText(/Saved North_shore.geojson on this computer/).waitFor();
    assert.equal(invokes.filter(item => item.decision).length, 1);
    await button("list").tap();
    await button("trail", row("North_shore.geojson")).tap();
    await saved.getByText("Coordinates (504)").waitFor();
    assert.equal(await line(saved), path);
    assert.ok(!requests.some(path => /maps\/trails|geo\/tracks|tiles\//.test(path)));
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, invokes.map(entry => [entry.id, entry.status]), (await panel.innerText()).slice(0, 1300));
    throw error;
  }
});
