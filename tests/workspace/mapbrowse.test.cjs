"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const csv = "WigleWifi-1.4,appRelease=1\n" +
  "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,AltitudeMeters,AccuracyMeters,Type\n" +
  "AA:BB:CC:DD:EE:01,Home,[ESS],2020,6,-42,47.6,-122.3,0,0,WIFI\n" +
  "AA:BB:CC:DD:EE:02,West,[ESS],2020,6,-53,47.7,-122.2,0,0,WIFI\n";

test("desktop Browse maps one selection and retires a stopped or cleared read", async t => {
  const {page, errors, invokes, hold} = await open(t, {
    path: "/work/capture/library", server: "tests.workspace.test_mapbrowse", hasTouch: true
  });
  page.setDefaultTimeout(30000);
  const panel = page.locator("section:has(> h2:text-is('Saved recordings'))");
  const field = panel.locator(".ws-file");
  const preview = panel.locator('[data-result="library.browse"]');
  const analyze = panel.getByRole("button", {name: /Analyze WiGLE CSV/});
  const pick = async (name, text = csv) => {
    const choosing = page.waitForEvent("filechooser");
    await field.getByRole("button").first().press("Enter");
    await (await choosing).setFiles({name, mimeType: "text/plain", buffer: Buffer.from(text)});
  };
  try {
    await field.waitFor();
    assert.ok(!(await panel.innerText()).includes("default way"));
    await page.locator("#menus").getByRole("menuitem", {name: "File", exact: true}).click();
    for (const label of ["Capture", "Library", "Browse…"])
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    assert.ok(await field.getByRole("button").first().evaluate(node => node === document.activeElement));
    for (const name of ["Clear", "Stop reading", "STOP ALL"]) {
      const held = hold(item => item.id === "library.browse");
      await pick("before.csv");
      await held.arrived;
      if (name === "STOP ALL") await page.locator("#stop-all").tap();
      else await field.getByRole("button", {name, exact: true}).tap();
      held.release();
      await field.getByText(/cleared|stopped/i).waitFor();
      assert.ok(await analyze.isHidden());
    }
    for (const gone of [false, true]) {
      const held = hold(item => item.id === "library.browse");
      await pick("earlier.csv");
      await held.arrived;
      await page.evaluate(missing => {
        const read = File.prototype.arrayBuffer;
        File.prototype.arrayBuffer = async function () {
          File.prototype.arrayBuffer = read;
          if (missing) throw new DOMException("private-folder", "NotReadableError");
          return new TextEncoder().encode("changed").buffer;
        };
      }, gone);
      held.release();
      await field.getByText(/changed or disappeared/).waitFor();
      assert.ok(await analyze.isHidden());
      assert.ok(!(await panel.textContent()).includes("private-folder"));
    }
    await pick("overlay.kml", '<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark>' +
      "<Point><coordinates>-122.3,47.6</coordinates></Point></Placemark></kml>");
    await preview.getByText("Coordinates (1)").waitFor();
    assert.ok(await analyze.isHidden());
    await pick("river.csv");
    await preview.getByText("Coordinates (2)").waitFor();
    await preview.locator('[data-state="ready"]').waitFor({state: "attached"});
    for (const width of [390, 1280]) {
      await page.setViewportSize({width, height: 900});
      await field.evaluate(node => node.scrollIntoView({block: "start"}));
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      for (const target of [field, preview, analyze]) {
        const box = await target.boundingBox();
        assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1, JSON.stringify(box));
      }
      if (process.env.MAP_PROOF)
        await page.screenshot({path: process.env.MAP_PROOF + "/browse-" + width + ".png"});
    }
    await panel.locator("summary:text-is('Raw')").click();
    const raw = await panel.locator(".ws-raw pre").textContent();
    assert.ok(!raw.includes(invokes.filter(item => item.id === "library.browse").at(-1).request.file));
    assert.doesNotMatch(raw, /fakepath|private-folder|AA:BB|,Home/);
    await panel.locator("summary:text-is('Raw')").click();
    await analyze.tap();
    await panel.getByRole("button", {name: /Save KML/}).waitFor();
    await field.getByRole("button", {name: "Clear"}).tap();
    assert.ok(await panel.getByRole("button", {name: /Save KML/}).isHidden());
    assert.equal(invokes.filter(item => item.id === "library.browse").length, 7);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, invokes.map(entry => [entry.id, entry.status]), (await panel.innerText()).slice(-1200));
    throw error;
  }
});
