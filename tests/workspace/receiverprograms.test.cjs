"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("Receiver program review, native picker and pasted paths", async t => {
  const route = "/work/devices/receivers";
  const {page, errors, invokes, tell} = await open(t, {path: route,
    server: "tests.workspace.test_receiverprograms", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Receiver programs'))");
  const field = panel.getByLabel("Full local path");
  const program = panel.locator('select[data-field="name"]');
  const action = key => panel.locator('[data-command="receivers.' + key + '"]:visible').first();
  const browse = panel.getByRole("button", {name: "Browse"});
  const dialog = page.locator("dialog[open]");
  const decide = name => dialog.getByRole("button", {name, exact: true}).tap();
  try {
    const {path} = await tell("browser");
    await field.waitFor();
    await panel.getByText(/Copy its full path/).waitFor();
    assert.equal(await browse.count(), 0);
    await program.selectOption("rtl_test");
    await field.fill('"' + path + '"');
    const picture = async (width, suffix) => {
      if (process.env.RECEIVER_PROOF) {
        await page.screenshot({path: process.env.RECEIVER_PROOF + "/" + width + "-" + suffix + ".png"});
      }
    };
    await panel.evaluate(el => el.scrollIntoView({block: "start"}));
    await picture(1280, "programs");
    await action("save").press("Enter");
    assert.ok((await dialog.innerText()).includes(path));
    await picture(1280, "review");
    await decide("Cancel");
    await page.setViewportSize({width: 390, height: 844});
    await field.fill("");
    assert.ok(await action("save").isDisabled());
    await field.fill(path);
    await panel.evaluate(el => el.scrollIntoView({block: "start"}));
    await picture(390, "programs");
    await action("save").tap();
    await dialog.waitFor();
    assert.ok(await dialog.evaluate(el => [el, ...el.querySelectorAll("pre")]
      .every(node => node.scrollWidth <= node.clientWidth + 1)));
    await picture(390, "review");
    await dialog.getByRole("button", {name: /STOP ALL/i}).tap();
    await dialog.waitFor({state: "hidden"});
    const hide = page.getByRole("button", {name: "Hide", exact: true}).first();
    if (await hide.isVisible()) await hide.tap();
    assert.equal(invokes.filter(e => e.decision).length, 0);
    await action("save").tap();
    await decide("Confirm");
    await action("clear").waitFor();
    await action("clear").scrollIntoViewIfNeeded();
    const summary = panel.getByText("rtl_test · Found · not tested · " + path, {exact: true});
    assert.ok(await summary.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    await picture(390, "saved");
    await action("clear").tap();
    assert.match(await dialog.innerText(), /automatic lookup/);
    await decide("Confirm");
    await panel.getByText(/Automatic lookup restored/).first().waitFor();
    await panel.locator("summary").filter({hasText: "Raw"}).click();
    assert.ok(!(await panel.locator(".ws-raw").innerText()).includes("rtl_test.exe"));
    for (const host of ["webview", "qtwebengine"]) {
      await tell(host);
      await page.goto("https://workspace.invalid" + route);
      await field.waitFor();
      await page.evaluate(() => {
        window.ccbridge = {pick(kind, cb) { window.kind = kind; window.picked = cb; }};
        window.dispatchEvent(new Event("ccbridge-ready"));
      });
      if (host === "webview") {
        assert.equal(await browse.count(), 0);
        continue;
      }
      await program.selectOption("rtl_test");
      await browse.tap();
      assert.equal(await page.evaluate(() => window.kind), "receiver_program");
      await field.fill("draft");
      await page.evaluate(() => picked("late"));
      assert.equal(await field.inputValue(), "draft");
      await browse.tap();
      await page.evaluate(() => picked(""));
      assert.equal(await field.inputValue(), "draft");
      await browse.tap();
      await page.evaluate(path => picked(path), path);
      assert.equal(await field.inputValue(), path);
    }
    assert.deepEqual(errors, []);
  } catch (err) {
    t.diagnostic(JSON.stringify({errors, text: (await panel.allInnerTexts()).join(" ").slice(0, 1450)}));
    throw err;
  }
});
