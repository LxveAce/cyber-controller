"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./workspace/panel-page.cjs");

test("Library reviews staged journals once and keeps completed companions", {timeout: 150000}, async t => {
  const {page, invokes, errors, tell, requests, hold} = await open(t, {path: "/work/capture/library",
    server: "tests.workspace.test_logimport", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Aircraft recovery'))");
  const pick = panel.getByRole("button", {name: "Preview recovery", exact: true});
  const input = panel.locator("input[type=file]");
  const save = panel.getByRole("button", {name: /Recover missing files/});
  const dialog = page.locator("dialog[open]");
  page.setDefaultTimeout(20000);
  try {
    await pick.waitFor();
    assert.equal(await panel.count(), 1);
    assert.equal(await input.count(), 1);
    assert.equal(await page.getByLabel("Journal and completed companions").count(), 0);
    const data = await tell("journal");
    const file = (name, text) => ({name, mimeType: "application/octet-stream", buffer: Buffer.from(text)});
    const journal = file(data.name, data.text);
    const files = [journal, file(data.csv, "complete"), file("bad.part", "{")];
    const chooser = page.waitForEvent("filechooser");
    await pick.press("Enter");
    await (await chooser).setFiles(Array(33).fill(journal));
    await panel.getByText(/Split larger groups/).waitFor();
    await input.setInputFiles([journal, journal]);
    await panel.getByText(/Resolve the conflicting names/).waitFor();
    assert.ok(await save.isHidden());
    await panel.getByRole("button", {name: "Clear selection"}).tap();
    assert.doesNotMatch(await panel.innerText(), /conflicting names/);
    const late = hold(event => event.id === "library.archivePreview");
    await input.setInputFiles([file("old.part", "{")]);
    await late.arrived;
    await input.setInputFiles(files);
    late.release();
    await save.waitFor();
    const inputs = panel.getByText("Selected files (3)", {exact: true});
    await inputs.press("Enter");
    assert.ok((await panel.innerText()).includes(data.name));
    await inputs.press("Enter");
    const text = await panel.innerText();
    assert.match(text, /Missing files to recover .*\n.*aircraft.json.gz/);
    assert.match(text, /Already present .*\n.*aircraft.csv/);
    assert.match(text, /Rejected fragments \(2\)/);
    assert.ok(text.includes(data.gz) && text.includes(data.csv));
    assert.match(text, /invalid rows 2, 3/);
    assert.match(text, /File 3 is not/);
    assert.doesNotMatch(text, /old.part|No installed handler/);
    assert.equal(invokes.filter(event => event.id === "library.archivePreview").at(-1).request.files.length, 3);
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
        await panel.evaluate(node => node.scrollIntoView({block: "start", inline: "nearest"}));
        assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
        if (process.env.ARCHIVE_PROOF)
          await page.screenshot({path: process.env.ARCHIVE_PROOF + "/" + width + "-" + size + "-recovery.png"});
      }
    }
    await save.press("Enter");
    assert.match(await dialog.innerText(), /1 missing file.*1 valid row/);
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    assert.equal(invokes.filter(row => row.decision).length, 0);
    await save.tap();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await panel.getByText(/Recovered as /).waitFor();
    assert.equal(invokes.filter(row => row.decision).length, 1);
    await page.reload();
    await page.getByText("Recovered aircraft", {exact: true}).first().waitFor();
    await input.setInputFiles(files);
    await panel.getByText(/No missing files to recover/).waitFor();
    assert.ok(await save.isHidden());
    assert.ok(!requests.some(path => path.includes("/import/archive/")));
    assert.deepEqual(errors, []);
  } catch (error) {
    console.error(errors, invokes.map(i => [i.id, i.status]), (await panel.allInnerTexts()).join("").slice(0, 1200));
    throw error;
  }
});
