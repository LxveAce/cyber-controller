"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("pick, preview, review and save a firmware copy once", async t => {
  const {page, errors, invokes, requests} = await open(t, {path: "/work/devices/firmware?pane=files",
    server: "tests.workspace.test_filefield", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Saved files'))");
  const field = panel.locator(".ws-file");
  const pick = field.getByRole("button", {name: "Choose a firmware file"});
  const preview = panel.locator('[data-result="firmware-files.choose"]');
  const keep = preview.getByRole("button", {name: /Bring in file/});
  const dialog = page.locator("dialog[open]");
  const decide = name => dialog.getByRole("button", {name, exact: true}).tap();
  const drop = name => field.evaluate((node, name) => {
    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(new File(["test image"], name));
    node.dispatchEvent(new DragEvent("drop", {dataTransfer, bubbles: true, cancelable: true}));
  }, name);
  try {
    await pick.waitFor();
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Devices", "Firmware", "Files", "Your firmware files", "Choose a firmware file"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    assert.ok(await pick.evaluate(node => document.activeElement === node));
    await page.locator("body").press("Control+K");
    const search = page.getByRole("combobox", {name: "Find a page or command"});
    await search.fill("Choose a firmware file");
    await page.getByRole("option", {name: /^Choose a firmware file/}).first().click();
    await search.press("Enter");
    assert.ok(await pick.evaluate(node => document.activeElement === node));
    let resume;
    const gate = new Promise(resolve => { resume = resolve; });
    await page.route("**/api/work/stage", async route => { await gate; await route.abort(); }, {times: 1});
    const started = page.waitForRequest("**/api/work/stage");
    await drop("cancel.bin");
    await started;
    await field.getByRole("button", {name: "Cancel"}).tap();
    resume();
    assert.match(await field.innerText(), /Upload cancelled/);
    await drop("first.bin");
    await keep.waitFor();
    await field.getByRole("button", {name: "Clear"}).tap();
    assert.ok(await keep.isHidden());
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
        const name = "controller-" + width + "-" + size + ".bin";
        const choosing = page.waitForEvent("filechooser");
        await field.locator("button").first().press("Enter");
        await (await choosing).setFiles({name, mimeType: "application/octet-stream", buffer: Buffer.from("test image")});
        await preview.getByText(name, {exact: true}).waitFor();
        await keep.waitFor();
        await field.evaluate(node => node.scrollIntoView({block: "start"}));
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        if (process.env.FILEFIELD_PROOF) {
          await page.screenshot({path: process.env.FILEFIELD_PROOF + "/" + width + "-" + size + ".png"});
        }
        for (const control of [field, preview, keep]) {
          const box = await control.boundingBox();
          assert.ok(box.x >= 0 && box.x + box.width <= width + 1, JSON.stringify({width, size, box}));
        }
        const key = invokes.filter(i => i.id === "firmware-files.choose").at(-1).request.file;
        await panel.locator("summary:text-is('Raw')").click();
        assert.ok(!(await panel.textContent()).includes(key));
        await panel.locator("summary:text-is('Raw')").click();
        await keep.tap();
        await dialog.waitFor();
        assert.ok(!(await dialog.innerText()).includes(key));
        assert.match(await dialog.innerText(), /10 bytes, SHA-256/);
        await decide("Cancel");
        await keep.waitFor();
      }
    }
    await keep.tap();
    await decide("Confirm");
    await pick.waitFor();
    await panel.locator('[data-result="firmware-files.files"]').getByText(/controller-390-largest/).first().waitFor();
    assert.equal(invokes.filter(i => i.id === "firmware-files.keep" && i.decision).length, 1);
    assert.equal(requests.filter(p => p === "/api/work/stage").length, 5);
    assert.equal(invokes.filter(i => i.id === "firmware-files.choose").length, 5);
    await drop("stop.bin");
    await keep.waitFor();
    await keep.tap();
    await decide("STOP ALL");
    await dialog.waitFor({state: "hidden"});
    assert.equal(invokes.filter(i => i.id === "firmware-files.keep" && i.decision).length, 1);
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(e => [e.id, e.status, e.reply.error]),
      await field.allInnerTexts(), (await preview.allInnerTexts()).join("").slice(0, 500));
    throw error;
  }
});

test("a dropped folder, a lost upload and an expired selection explain what to do", async t => {
  const {page, errors, requests} = await open(t, {path: "/work/devices/firmware?pane=files",
    server: "tests.workspace.test_filefield"});
  const field = page.locator(".ws-file");
  const status = field.getByRole("status");
  await field.evaluate(node => node.scrollIntoView({block: "center"}));
  const box = await field.boundingBox();
  const client = await page.context().newCDPSession(page);
  for (const type of ["dragEnter", "dragOver", "drop"]) {
    await client.send("Input.dispatchDragEvent", {type, x: box.x + 10, y: box.y + 10,
      data: {items: [], files: [__dirname], dragOperationsMask: 1}});
  }
  await client.detach();
  assert.equal(await status.textContent(), "Choose one file with a simple name.");
  assert.ok(!requests.includes("/api/work/stage"));

  const file = {name: "sample.bin", mimeType: "application/octet-stream", buffer: Buffer.from("abc")};
  const input = field.locator("input");
  await page.route("**/api/work/stage", route => route.abort(), {times: 1});
  await input.setInputFiles(file);
  await field.getByText("The file did not arrive. Choose it again.").waitFor();

  await page.clock.install();
  await input.setInputFiles(file);
  const preview = page.locator('[data-result="firmware-files.choose"]');
  await preview.getByRole("button", {name: /Bring in file/}).waitFor();
  assert.equal(await preview.getByText("not stated", {exact: true}).count(), 3);
  await page.clock.fastForward(600000);
  assert.equal(await status.textContent(), "The selection expired after ten minutes. Choose the file again.");
  assert.equal(await preview.textContent(), "");
  assert.deepEqual(errors, []);
});
