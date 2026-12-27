"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("Flipper care on USB, with touch and keyboard", async t => {
  const {page, errors, invokes, hold, tell} = await open(t, {path: "/work/devices/accessories",
    server: "tests.workspace.test_flippercare", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Flipper Zero'))");
  const action = key => panel.locator('[data-command="accessories.flipper.' + key + '"]:visible').first();
  const dialog = page.locator("dialog[open]");
  const decide = name => dialog.getByRole("button", {name, exact: true}).tap();
  try {
    await action("backup").waitFor();
    const warning = panel.getByText(/Disconnect other Flippers/);
    assert.ok((await warning.boundingBox()).y < (await action("update").boundingBox()).y);
    assert.equal(await action("restore").count(), 0);
    await action("wipe").press("Enter");
    assert.match(await dialog.innerText(), /All MCU flash.*microSD card stays.*No finished backup/s);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    await action("backup").tap();
    await decide("Confirm");
    await panel.getByText("Tool finished.", {exact: true}).first().waitFor();
    await action("restore").waitFor();
    assert.equal(invokes.filter(e => e.id === "accessories.flipper.backups").length, 2);
    assert.doesNotMatch(await panel.innerText(), /private-|private log/);
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
        await panel.evaluate(node => node.scrollIntoView({block: "start"}));
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const cells = panel.locator("tbody tr").first().locator("td");
        assert.deepEqual((await cells.allTextContents()).slice(1, 3), ["5 B", "Finished"]);
        const bounds = await cells.evaluateAll(nodes => nodes.map(node => {
          const {left, right} = node.getBoundingClientRect();
          return {left, right, overflow: node.scrollWidth - node.clientWidth};
        }));
        assert.ok(bounds.every(({left, overflow}, i) => overflow <= 1 && (!i || bounds[i - 1].right <= left + 1)),
          JSON.stringify({width, size, bounds}));
        if (process.env.FLIPPER_PROOF) {
          await page.screenshot({path: process.env.FLIPPER_PROOF + "/" + width + "-" + size + ".png"});
        }
        for (const key of ["install", "update", "backup", "backups", "restore", "erase", "wipe"]) {
          await action(key).scrollIntoViewIfNeeded();
          const box = await action(key).boundingBox();
          assert.ok(box.x >= 0 && box.x + box.width <= width + 1, JSON.stringify({key, width, size, box}));
        }
      }
    }
    await action("restore").tap();
    assert.match(await dialog.innerText(), /overwrite files/);
    await decide("Cancel");
    await action("erase").tap();
    assert.match(await dialog.innerText(), /Firmware stays.*Last finished backup/s);
    await dialog.getByRole("button", {name: /STOP ALL/i}).tap();
    await dialog.waitFor({state: "hidden"});
    assert.deepEqual(invokes.filter(e => e.decision).map(e => e.id), ["accessories.flipper.backup"]);
    await page.setViewportSize({width: 1280, height: 900});
    const late = hold(e => e.id === "accessories.flipper.update" && e.decision);
    await page.locator("#workspace").evaluate(node => delete node.dataset.textSize);
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Devices", "Accessories", "Flipper Zero"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    await page.getByRole("menuitem", {name: /^Update\/Repair/}).click();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
    await late.arrived;
    late.release();
    await panel.locator('[data-result="accessories.flipper.update"]').getByText(/Tool finished/).waitFor();
    assert.equal(invokes.filter(e => e.id === "accessories.flipper.update" && e.decision).length, 1);
    await page.locator("body").press("Control+K");
    const input = page.getByRole("combobox", {name: "Find a page or command"});
    await input.fill("Wipe MCU flash");
    await page.getByRole("option", {name: /^Wipe MCU flash/}).first().click();
    await input.press("Enter");
    assert.match(await dialog.innerText(), /Last finished backup/);
    await decide("Cancel");
    assert.ok(!invokes.some(e => e.id === "accessories.flipper.wipe" && e.decision));
    await page.locator("#hide-results").click();
    await tell("disconnect");
    await action("restore").tap();
    await decide("Confirm");
    const result = panel.locator('[data-result="accessories.flipper.restore"]');
    await result.getByText(/USB disconnected/).waitFor();
    assert.match(await result.innerText(), /Device state unknown/);
    assert.doesNotMatch(await result.innerText(), /private/);
    assert.equal(await panel.getByText("Done.", {exact: true}).count(), 0);
    assert.deepEqual(await result.getByRole("listitem").allTextContents(),
      ["USB disconnected", "Cannot read <path>"]);
    const restoreProof = process.env.FLIPPER_RESTORE_PROOF || process.env.FLIPPER_PROOF;
    if (restoreProof) {
      await panel.evaluate(node => node.scrollIntoView({block: "start"}));
      await page.screenshot({path: restoreProof + "/1280-restore.png"});
    }
    const lost = [];
    await page.route("**/api/work/invoke", route => {
      const request = route.request();
      if (!request.headers()["x-workspace-decision"]) return route.fallback();
      lost.push(request.postDataJSON().id);
      return route.fulfill({status: 503, json: {}});
    });
    await action("backup").tap();
    await decide("Confirm");
    await panel.getByText(/Backup unconfirmed.*Refresh backups/).waitFor();
    await tell("missing");
    await action("install").tap();
    await decide("Confirm");
    await panel.getByText(/Installation unconfirmed.*Check qFlipper/).waitFor();
    assert.deepEqual(lost, ["accessories.flipper.backup", "accessories.flipper.install"]);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(e => [e.id, e.status, e.reply.error]),
      (await page.locator("#document").innerText()).slice(0, 1100));
    throw error;
  }
});
