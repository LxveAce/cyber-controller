"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {readFile} = require("node:fs/promises");
const {open} = require("./panel-page.cjs");

const password = "Pass word/42+x";

test("Orbic checks, reports and installation, with touch and keyboard", async t => {
  const {page, errors, invokes, hold, tell} = await open(t, {path: "/work/devices/accessories",
    server: "tests.workspace.test_orbiccare", hasTouch: true});
  const id = name => "accessories.orbic." + name;
  const panel = page.locator("section:has(> h2:text-is('Orbic / rayhunter'))");
  const action = name => panel.locator('[data-command="' + id(name) + '"]:visible').first();
  const result = name => panel.locator('[data-result="' + id(name) + '"]');
  const dialog = page.locator("dialog[open]");
  const sent = name => invokes.filter(entry => entry.id === id(name));
  try {
    await action("status").waitFor();
    assert.deepEqual(invokes.filter(entry => entry.id.startsWith(id(""))), []);
    assert.equal(await panel.locator('[data-command="' + id("refresh") + '"]').count(), 0);

    await action("status").tap();
    await result("status").getByText("Running", {exact: true}).waitFor();
    assert.match(await result("status").innerText(), /192\.168\.1\.1[\s\S]*No conflict found[\s\S]*Answers[\s\S]*0\.13\.0/);
    await tell("conflict");
    await action("refresh").tap();
    await result("refresh").getByText(/Conflict\. Home Ethernet/).waitFor();
    assert.doesNotMatch(await result("status").innerText(), /No conflict found/);

    await action("snapshot").press("Enter");
    const rows = panel.locator("tbody tr");
    await rows.nth(2).waitFor();
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      await result("snapshot").evaluate(node => node.scrollIntoView({block: "start"}));
      if (process.env.ORBIC_PROOF) await page.screenshot({path: process.env.ORBIC_PROOF + "/" + width + "-live.png"});
      for (const name of ["status", "snapshot", "dashboard", "report", "export", "install"]) {
        await action(name).scrollIntoViewIfNeeded();
        const box = await action(name).boundingBox();
        assert.ok(box.x >= 0 && box.x + box.width <= width + 1, JSON.stringify({name, width, box}));
      }
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const size = rows.nth(1).getByText("9 B", {exact: true});
      await size.evaluate(node => node.scrollIntoView({inline: "nearest", block: "nearest"}));
      const seen = await size.evaluate(node => {
        const {left, right, top, bottom} = node.getBoundingClientRect();
        return left >= 0 && right <= innerWidth && node.contains(document.elementFromPoint((left + right) / 2,
          (top + bottom) / 2));
      });
      assert.ok(seen, "size is out of reach at " + width);
    }

    await rows.nth(1).locator('[data-command="' + id("report") + '"]').tap();
    await result("report").getByText("Complete", {exact: true}).waitFor();
    assert.match(await result("report").innerText(), /High\s+1[\s\S]*Skipped rows\s+1[\s\S]*The list has no recording from/);
    if (process.env.ORBIC_PROOF) {
      await result("report").evaluate(node => node.scrollIntoView({block: "start"}));
      await page.screenshot({path: process.env.ORBIC_PROOF + "/390-report.png"});
    }
    await page.setViewportSize({width: 1280, height: 900});
    const late = hold(entry => entry.id === id("report"));
    await rows.nth(2).locator('[data-command="' + id("report") + '"]').tap();
    await late.arrived;
    await action("status").tap();
    await result("status").getByText("Running", {exact: true}).waitFor();
    late.release();
    await action("snapshot").tap();
    await rows.nth(2).waitFor();
    assert.equal(await result("report").innerText(), "");
    await rows.nth(1).locator('[data-command="' + id("report") + '"]').tap();
    await result("report").locator('[data-command="' + id("export") + '"]').waitFor();
    await result("report").locator('[data-command="' + id("export") + '"]').tap();
    const save = result("export").getByRole("button", {name: "Download HTML"});
    await save.waitFor();
    const [download] = await Promise.all([page.waitForEvent("download"), save.tap()]);
    assert.equal(download.suggestedFilename(), "rayhunter-1767232800.html");
    const text = await readFile(await download.path(), "utf8");
    assert.match(text, /&lt;b&gt;cell&lt;\/b&gt;[\s\S]*digest sha256/);
    assert.doesNotMatch(text, /private-observation/);
    await result("export").getByText("Download requested.", {exact: true}).waitFor();
    await page.evaluate(() => { URL.createObjectURL = () => { throw new Error("blocked"); }; });
    await save.press("Enter");
    await result("export").getByText(/Download failed\. Nothing was saved/).waitFor();
    assert.equal(await result("export").getByText("Download requested.").count(), 0);

    await action("dashboard").tap();
    const link = result("dashboard").getByRole("link", {name: "Open dashboard"});
    await link.waitFor();
    assert.equal(await link.getAttribute("href"), "http://192.168.1.1:8080");
    assert.match(await link.getAttribute("rel"), /noopener/);
    assert.match(await result("dashboard").innerText(), /http:\/\/192\.168\.1\.1:8080/);

    await tell("gone");
    await rows.nth(1).locator('[data-command="' + id("report") + '"]').tap();
    await result("report").getByText(/last sample was/).waitFor();
    assert.equal(await panel.locator('[data-command="' + id("report") + '"]').count(), 0);
    assert.equal(await panel.locator('[data-command="' + id("export") + '"]').count(), 0);
    await tell("back");

    const field = panel.getByLabel("Orbic admin password");
    assert.equal(await field.getAttribute("type"), "password");
    assert.equal(await action("install").isDisabled(), true);
    await field.fill(password);
    await action("install").tap();
    assert.match(await dialog.innerText(), /RC400L[\s\S]*Conflict[\s\S]*restarts it[\s\S]*process argument/);
    assert.ok(!(await page.locator("body").innerText()).includes(password));
    for (const width of [390, 1280]) {
      await page.setViewportSize({width, height: 900});
      const hidden = await dialog.locator("pre").evaluateAll(nodes => nodes.map(node =>
        node.scrollWidth - node.clientWidth));
      assert.ok(hidden.every(over => over <= 0), JSON.stringify({width, hidden}));
      const {x, width: wide} = await dialog.boundingBox();
      assert.ok(x >= 0 && x + wide <= width, JSON.stringify({x, wide, width}));
      if (process.env.ORBIC_PROOF) await page.screenshot({path: process.env.ORBIC_PROOF + "/" + width + "-review.png"});
    }
    await dialog.getByRole("button", {name: /STOP ALL/i}).tap();
    await dialog.waitFor({state: "hidden"});
    assert.equal(sent("install").filter(entry => entry.decision).length, 0);

    async function install() {
      await field.fill(password);
      await action("install").press("Enter");
      await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
    }
    await action("status").tap();
    await result("status").getByText("Running", {exact: true}).waitFor();
    await install();
    await result("install").getByText(/The installer finished/).waitFor();
    assert.equal(await result("status").innerText(), "");
    assert.equal(await field.inputValue(), "");
    await result("install").locator('[data-command="' + id("refresh") + '"]').tap();
    await result("refresh").getByText("Running", {exact: true}).waitFor();

    await tell("failing");
    await install();
    await result("install").getByText(/Device state unknown/).waitFor();
    const [heard, ended, ...more] = await result("install").getByRole("listitem").allTextContents();
    assert.deepEqual([heard, more], ["Login failed", []]);
    assert.match(ended, /exit 2/);
    if (process.env.ORBIC_PROOF) {
      await result("install").evaluate(node => node.scrollIntoView({block: "center"}));
      await page.screenshot({path: process.env.ORBIC_PROOF + "/1280-failed.png"});
    }

    await page.route("**/api/work/invoke", route => route.request().headers()["x-workspace-decision"]
      ? route.fulfill({status: 503, json: {}}) : route.fallback());
    const before = sent("install").length;
    await install();
    await panel.getByText(/Device state unknown\. Reconnect and check status before retrying/).waitFor();
    assert.equal(sent("install").length, before + 1);
    const kept = await page.evaluate(() => document.documentElement.outerHTML
      + JSON.stringify({...sessionStorage}) + JSON.stringify({...localStorage}));
    assert.ok(!kept.includes(password));

    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const label of ["Devices", "Accessories", "Orbic / rayhunter"]) {
      await page.getByRole("menu").getByText(label, {exact: true}).click();
    }
    const checks = sent("refresh").length;
    await page.getByRole("menuitem", {name: "Check again"}).click();
    await result("refresh").getByText("Running", {exact: true}).waitFor();
    assert.equal(sent("refresh").length, checks + 1);
    await page.locator("body").press("Control+K");
    const input = page.getByRole("combobox", {name: "Find a page or command"});
    await input.fill("Live view");
    await page.getByRole("option", {name: /^Live view/}).first().click();
    await input.press("Enter");
    await rows.nth(2).waitFor();
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(e => [e.id, e.status, e.reply.error]),
      await page.locator("section:has(> h2)").allInnerTexts());
    throw error;
  }
});
