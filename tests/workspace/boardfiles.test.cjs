"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("check and review a saved file from the Files pane with touch", async t => {
  const {page, errors, invokes} = await open(t, {path: "/work/devices/firmware?pane=files",
    server: "tests.workspace.test_boardfiles", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Saved files'))");
  const action = key => panel.locator('[data-command="firmware-files.' + key + '"]:visible').first();
  const dialog = page.locator("dialog[open]");
  const decide = name => dialog.getByRole("button", {name, exact: true}).tap();
  const first = panel.locator("tbody tr").first();
  try {
    await action("check").waitFor();
    assert.doesNotMatch(await panel.textContent(), /private-label|private-port/);
    assert.match(await first.locator("td").first().innerText(), /^#[a-f0-9]{9}$/);
    assert.match(await first.innerText(), /2026-10-05/);
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        if (process.env.BOARDFILES_PROOF) {
          await page.screenshot({path: process.env.BOARDFILES_PROOF + "/" + width + "-" + size + "-files.png"});
        }
        for (const control of [action("files"), first.locator("td").first(), action("check"), action("delete")]) {
          const box = await control.boundingBox();
          assert.ok(box.x >= 0 && box.x + box.width <= width + 1 && box.y >= 0 && box.y + box.height <= 900,
            JSON.stringify({width, size, box}));
        }
        assert.ok(await first.locator("td").first().evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        const check = await action("check").boundingBox();
        if (width === 1280) {
          const when = first.locator("td").nth(2);
          assert.equal(await when.innerText(), "2026-10-05 12:00");
          const note = first.locator("td").nth(3);
          assert.match(await note.innerText(), /Estimated capacity.*incomplete/s);
          const bounds = await when.boundingBox();
          assert.ok(bounds.x + bounds.width <= check.x);
          assert.ok(await when.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        }
        assert.match(await panel.innerText(), /Backups with estimated capacity may be incomplete\./);
        assert.doesNotMatch(await panel.innerText(), /See Note/);
        const erase = await action("delete").boundingBox();
        if (width === 390) assert.ok(erase.y >= check.y + check.height - 1);
        else assert.ok(erase.x >= check.x + check.width - 1);
      }
    }
    await action("forget").waitFor();
    assert.equal(await action("downloads").innerText(), "Refresh downloads");
    assert.match(await panel.innerText(), /Offline flashing uses kept downloads\./);
    assert.ok(invokes.some(e => e.id === "firmware-files.downloads"));
    assert.ok(!invokes.some(e => e.id === "firmware-files.updates"));
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
        await panel.locator('[data-result="firmware-files.downloads"]').evaluate(node =>
          node.scrollIntoView({block: "center", inline: "nearest"}));
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        if (process.env.BOARDFILES_PROOF) {
          await page.screenshot({path: process.env.BOARDFILES_PROOF + "/" + width + "-" + size + "-downloads.png"});
        }
        const name = panel.locator('[data-result="firmware-files.downloads"] tbody td').first();
        assert.equal(await name.innerText(), "sample.bin");
        const item = await name.boundingBox();
        const button = await action("forget").boundingBox();
        assert.ok(item.x >= 0 && item.x + item.width <= button.x && button.x + button.width <= width + 1);
      }
    }
    await action("updates").tap();
    assert.match(await dialog.innerText(), /sample.bin.*Ask GitHub/s);
    await decide("Cancel");
    await action("updates").tap();
    await decide("Confirm");
    await panel.getByText(/latest release, asked/).first().waitFor();
    await action("forget").tap();
    assert.match(await dialog.innerText(), /need to download it again/);
    await decide("Confirm");
    await panel.getByText("No kept downloads.", {exact: true}).first().waitFor();
    await action("check").tap();
    await panel.getByText("Matches the saved SHA-256.", {exact: true}).waitFor();
    await action("delete").tap();
    assert.match(await dialog.innerText(), /Delete the backup and its record/);
    await decide("Cancel");
    await action("remove").tap();
    assert.match(await dialog.innerText(), /Remove this local copy/);
    await decide("Confirm");
    await panel.getByText("Removed display.bin.", {exact: true}).waitFor();
    await action("delete").tap();
    await decide("Confirm");
    await panel.getByText(/No saved backups.*No stored firmware files/).first().waitFor();
    await page.setViewportSize({width: 1280, height: 900});
    await page.locator("#workspace").evaluate(node => delete node.dataset.textSize);
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Devices", "Firmware", "Files", "Your firmware files", "Check offline firmware coverage"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    await panel.locator('[data-result="firmware-files.coverage"] tbody tr').first().waitFor();
    await page.locator("body").press("Control+K");
    const input = page.getByRole("combobox", {name: "Find a page or command"});
    await input.fill("Refresh files");
    await page.getByRole("option", {name: /^Refresh files\b/}).first().click();
    const sent = page.waitForResponse(r => r.url().endsWith("/api/work/invoke"));
    await input.press("Enter");
    await sent;
    assert.equal(invokes.at(-1).id, "firmware-files.files");
    assert.deepEqual(invokes.filter(e => e.decision).map(e => e.id),
      ["firmware-files.updates", "firmware-files.forget", "firmware-files.remove", "firmware-files.delete"]);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(e => [e.id, e.status, e.reply.error]),
      (await page.locator("#document").innerText()).slice(0, 1200));
    throw error;
  }
});
