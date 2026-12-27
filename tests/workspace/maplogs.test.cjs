"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a saved log, its map, analysis and one reviewed copy", async t => {
  const {page, errors, invokes, hold, requests} = await open(t, {
    path: "/work/capture/library", server: "tests.workspace.test_maplogs", hasTouch: true
  });
  const panel = page.locator("section:has(> h2:text-is('Saved recordings'))");
  const button = (key, row = panel) => row.locator('[data-command="library.' + key + '"]:visible').first();
  const recording = panel.locator("tr").filter({hasText: "River walk"});
  const part = panel.locator("tr").filter({hasText: "part.csv"});
  const original = panel.locator("tr").filter({hasText: "valley.csv"});
  const preview = panel.locator('[data-result="library.open"]');
  const analysis = panel.locator('[data-result="library.analyze"]');
  const review = page.locator("dialog[open]");
  const nodes = panel.getByRole("spinbutton", {name: /Nodes/});
  async function picture(area, width, size, target) {
    await target.evaluate(node => node.scrollIntoView({block: "center"}));
    const box = await target.boundingBox();
    assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1, JSON.stringify(box));
    if (process.env.MAP_PROOF) {
      await page.screenshot({path: process.env.MAP_PROOF + "/" + width + "-" + size + "-" + area + ".png"});
    }
  }
  try {
    await button("recording", recording).press("Enter");
    await button("open", part).waitFor();
    const held = hold(item => item.id === "library.open");
    await button("open", original).tap();
    await held.arrived;
    await button("open", part).tap();
    held.release();
    await preview.getByText("Coordinates (5000)").waitFor();
    await preview.locator('[data-state="ready"]').waitFor({state: "attached"});
    const path = await preview.locator("svg > path").getAttribute("d");
    assert.equal(path.match(/M/g).length, 5000);
    assert.ok(await preview.locator("svg g path").count());
    await preview.locator("summary").press("Enter");
    await preview.getByText("Next points").tap();
    assert.equal(await preview.locator("tbody td").first().textContent(), "501");
    await preview.locator("summary").tap();
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        await picture("files", width, size, button("open", part));
        await picture("map", width, size, preview.locator("svg"));
      }
    }
    await nodes.fill("2");
    await page.setViewportSize({width: 1280, height: 900});
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Capture", "Library"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    await page.getByRole("menu").getByRole("menuitem", {name: /^Analyze WiGLE CSV/}).click();
    await button("saveKML").waitFor();
    assert.match(await analysis.innerText(), /5000/);
    await nodes.fill("3");
    assert.equal(await button("saveKML").count(), 0);
    await button("analyze").press("Enter");
    await button("saveGPX").waitFor();
    await page.keyboard.press("Control+K");
    const palette = page.getByRole("combobox", {name: "Find a page or command"});
    await palette.fill("Save GPX");
    await palette.press("Enter");
    assert.match(await review.innerText(), /network names, addresses and locations/);
    await review.getByRole("button", {name: "Cancel", exact: true}).tap();
    await page.setViewportSize({width: 390, height: 900});
    await button("saveGeoJSON").tap();
    await review.getByRole("button", {name: "Confirm", exact: true}).tap();
    await panel.getByText(/Saved .*map-exports folder/).waitFor();
    assert.equal(invokes.filter(item => item.decision).length, 1);
    const late = hold(item => item.id === "library.analyze");
    await button("analyze").tap();
    await late.arrived;
    await button("open", original).tap();
    await preview.getByText("Coordinates (2)").waitFor();
    const reply = page.waitForResponse(response => response.request().postDataJSON()?.id === "library.analyze");
    late.release();
    await (await reply).finished();
    await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
    assert.equal(await button("saveGPX").count(), 0);
    const positions = async () => {
      const d = await preview.locator("svg > path").getAttribute("d");
      return Array.from(d.matchAll(/M([\d.]+)/g), match => Number(match[1]));
    };
    const [west, east] = await positions();
    assert.ok(west > 0 && east < 720 && east - west < 200);
    await preview.getByRole("button", {name: "World"}).tap();
    const [right, left] = await positions();
    assert.ok(right > 710 && left < 10);
    assert.equal(requests.some(path => /maps\/(import|convert)-file/.test(path)), false);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, invokes.map(entry => [entry.id, entry.status]), (await panel.innerText()).slice(-1100));
    throw error;
  }
});
