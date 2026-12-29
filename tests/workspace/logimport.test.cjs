"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

function log(index) {
  const name = "recon_20261201-1200" + String(index).padStart(2, "0") + ".jsonl";
  const row = {time: 1800000000 + index, transport: "wifi", address: "device", category: "other",
    confidence: "low", alert: true};
  return {name, mimeType: "application/octet-stream", buffer: Buffer.from(JSON.stringify(row) + "\nbroken\n")};
}

test("a folder, a replaced list and a reviewed recording", {timeout: 180000}, async t => {
  const {page, invokes, errors, hold} = await open(t, {path: "/work/capture/library",
    server: "tests.workspace.test_logimport", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Import logs'))");
  const pick = panel.getByRole("button", {name: "Choose files", exact: true});
  const input = panel.locator('input[type=file]').first();
  const list = panel.locator(".ws-checks");
  const name = panel.getByRole("textbox", {name: "Session name"});
  const save = panel.getByRole("button", {name: /^Save selected/});
  const clear = panel.getByRole("button", {name: "Clear preview"});
  const dialog = page.locator("dialog[open]");
  const wait = async () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
  page.setDefaultTimeout(20000);
  try {
    await pick.waitFor();
    await page.locator("#menus").getByRole("menuitem", {name: "File", exact: true}).click();
    for (const text of ["Capture", "Library", "Choose files"]) {
      await page.getByRole("menu").getByText(text, {exact: true}).click();
    }
    assert.ok(await pick.evaluate(node => node === document.activeElement));
    await page.keyboard.press("Control+K");
    const palette = page.getByRole("combobox", {name: "Find a page or command"});
    await palette.fill("Choose files");
    await palette.press("Enter");
    const choose = page.waitForEvent("filechooser");
    await pick.press("Enter");
    await (await choose).setFiles(Array.from({length: 101}, (_, i) => log(i)));
    await panel.getByRole("status").filter({hasText: /Split larger groups/}).waitFor();
    const late = hold(event => event.id === "library.choose");
    await input.setInputFiles([log(1)]);
    await late.arrived;
    await clear.tap();
    late.release();
    await panel.getByText("Preview cleared.", {exact: true}).waitFor();
    assert.ok(await save.isHidden());
    const folder = panel.locator('input[type=file]').last();
    assert.ok(await folder.evaluate(input => input.webkitdirectory));
    await folder.evaluate((input, data) => {
      const transfer = new DataTransfer();
      for (const relative of ["logs/", "logs/nested/"]) {
        const file = new File([data], "recon_20261201-120001.jsonl");
        Object.defineProperty(file, "webkitRelativePath", {value: relative + file.name});
        transfer.items.add(file);
      }
      input.files = transfer.files;
      input.dispatchEvent(new Event("change"));
    }, log(1).buffer.toString());
    await panel.getByText(/Subfolders skipped.*1 of 1 files ready/).waitFor();
    await list.getByText(/1 selected/).waitFor();
    assert.equal(invokes.at(-1).id, "library.folder");
    await input.setInputFiles([log(4), {...log(5), buffer: Buffer.alloc(0)}]);
    await panel.getByRole("button", {name: "Continue without failed files"}).tap();
    await list.getByText(/120004.jsonl/).waitFor();
    assert.equal(await list.locator("input").count(), 1);
    await page.route("**/api/work/stage", route => route.abort(), {times: 1});
    await input.setInputFiles([log(2), log(3)]);
    await panel.getByText(/120002.jsonl.*did not arrive/).waitFor();
    await panel.getByRole("button", {name: "Retry failed files"}).tap();
    await list.getByText(/2 selected/).waitFor();
    await name.fill("Old name");
    await page.route("**/api/work/stage", route => route.fulfill({status: 429, json: {error: "Rate limited."}}), {times: 1});
    await input.setInputFiles(Array.from({length: 40}, (_, i) => log(i)));
    await panel.getByText(/Waiting to resume/).waitFor();
    await list.getByText(/40 selected/).waitFor({timeout: 60000});
    assert.equal(await name.inputValue(), "");
    assert.equal(await list.locator("input").count(), 40);
    await panel.locator("summary:text-is('Raw')").click();
    const keys = invokes.filter(i => i.id === "library.choose").at(-1).request.files;
    assert.equal(keys.length, 40);
    const raw = await panel.textContent();
    assert.ok(!keys.some(key => raw.includes(key)));
    await panel.locator("summary:text-is('Raw')").click();
    await panel.getByRole("checkbox", {name: /Save changed/}).check();
    await list.locator("input").first().uncheck();
    assert.ok(!await panel.getByRole("checkbox", {name: /Save changed/}).isChecked());
    await name.fill("June trip");
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
        for (const [label, area] of [["files", panel], ["selection", list]]) {
          await area.evaluate(node => node.scrollIntoView({block: "start", inline: "nearest"}));
          await wait();
          const box = await area.boundingBox();
          assert.ok(box.x >= -1 && box.x + box.width <= width + 1, JSON.stringify({width, size, box}));
          if (process.env.IMPORT_PROOF)
            await page.screenshot({path: process.env.IMPORT_PROOF + "/" + width + "-" + size + "-" + label + ".png"});
        }
      }
    }
    // The app takes 60 requests in ten seconds, and the 40 files just used most of them.
    await page.waitForTimeout(10000);
    await save.tap();
    assert.match(await dialog.innerText(), /39 files.*39 unreadable rows/);
    await dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
    await save.tap();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await panel.getByText(/Imported as /).waitFor();
    assert.equal(invokes.filter(row => row.decision).length, 1);
    await page.reload();
    await page.getByText("June trip", {exact: true}).first().waitFor();
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, invokes.map(i => [i.id, i.status]), (await panel.innerText()).slice(0, 600));
    throw error;
  }
});
