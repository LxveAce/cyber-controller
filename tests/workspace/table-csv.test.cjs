"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const of = record(field("id", "string"), field("name", "string", {label: "Name"}),
    field("value", "integer", {label: "Value", unit: "ms"}), field("private", "string", {hidden: true}),
    field("chart", "string", {view: "preview"}), field("open", "offer"), field("task", "run"));
  CCPanel.view("preview", node => ({update(value) { node.textContent = value; }}));
  const key = {name: "key", type: "key", hidden: true};
  mount([command("read", [{name: "sift", type: "sift"}],
    {type: "paged", of}), command("open", [key])]);
  context.registry.commands[0].label = "  My / Results! ";
  window.rows = Array.from({length: 60}, (_, i) => ({id: "omit" + i, name: "Item " + i, value: -i,
    private: "omit", chart: "omit", open: offer("open", {key: "omit"}), task: {$run: "omit", state: "Running"}}));
  window.draw = (total = 230) => show({rows, total, all: 230, next: offer("open", {key: "next"})});
  window.revoked = [];
  const revoke = URL.revokeObjectURL;
  URL.revokeObjectURL = url => { revoked.push(url); revoke(url); };
  draw();
}

const csv = page => page.locator(".ct-line button").filter({hasText: /^CSV/});
async function download(page, expected) {
  const [file] = await Promise.all([page.waitForEvent("download"), csv(page).click()]);
  assert.equal(file.suggestedFilename(), "my-results.csv");
  const chunks = [];
  for await (const chunk of await file.createReadStream()) chunks.push(chunk);
  assert.deepEqual(Buffer.concat(chunks), Buffer.from(expected, "utf8"));
  await page.clock.runFor(1001);
  assert.equal(await page.evaluate(url => revoked.includes(url), file.url()), true);
}

test("CSV of a result table", async t => {
  const check = await fixture(t, setup);
  await check("all loaded matches, even outside the window, without following Next", async page => {
    assert.equal(await csv(page).count(), 1);
    assert.equal(await csv(page).innerText(), "CSV (60 of 230 rows)");
    assert.ok(await page.locator("tbody tr").count() < 60);
    await page.evaluate(() => { rows[0].name = '=雪, "a"\nb'; draw(); });
    const expected = Array.from({length: 60}, (_, i) => i ? "Item " + i + "," + -i : '"\'=雪, ""a""\nb",0');
    await download(page, ["Name,Value (ms)", ...expected].join("\r\n"));
    const notice = page.locator(".ct-status");
    assert.match(await notice.innerText(), /1 view column/);
    await page.evaluate(() => draw());
    assert.match(await notice.innerText(), /1 view column/);
    assert.deepEqual(await page.evaluate(() => sent), []);
  });

  await check("held order skips a gone row in the downloaded bytes", async page => {
    await page.evaluate(() => { rows.length = 3; draw(3); });
    await page.locator("tbody tr").nth(1).hover();
    await page.evaluate(() => { window.rows = [rows[2], {...rows[0], name: "Fresh"}]; draw(2); });
    assert.equal(await page.locator(".ct-gone td").first().textContent(), "Item 1");
    assert.equal(await csv(page).innerText(), "CSV (2 rows)");
    await download(page, "Name,Value (ms)\r\nFresh,0\r\nItem 2,-2");
    assert.deepEqual(await page.evaluate(() => sent), []);
  });

  await check("one row uses a singular label", async page => {
    await page.evaluate(() => { rows.length = 1; draw(1); });
    assert.equal(await csv(page).innerText(), "CSV (1 row)");
    await page.evaluate(() => draw(230));
    assert.equal(await csv(page).innerText(), "CSV (1 of 230 rows)");
  });

  await check("a new reply clears the instruction to wait for a read", async page => {
    await page.getByRole("searchbox").fill("Item");
    await csv(page).click();
    const notice = page.locator(".ct-status");
    assert.match(await notice.innerText(), /Wait for the read/);
    await page.evaluate(() => draw());
    assert.doesNotMatch(await notice.innerText(), /Wait for the read/);
  });

  await check("refused search keeps the local matches, warning and previous counts", async page => {
    assert.equal(await csv(page).count(), 1);
    await page.evaluate(() => { window.respond = () => ({state: "refused", reason: "Try later."}); });
    const input = page.getByRole("searchbox");
    await input.fill("Item 5");
    await csv(page).click();
    const box = page.locator(".cc-table");
    assert.match(await box.textContent(), /Wait for the read to finish, then press again\./);
    await page.clock.runFor(301);
    assert.doesNotMatch(await box.textContent(), /Wait for the read/);
    assert.match(await box.textContent(), /Showing 15 of 230.*reach the 60 rows held/);
    assert.equal(await csv(page).innerText(), "CSV (15 of 230 rows)");
    await page.locator("th button").nth(1).click();
    await page.locator("[data-result=read]").evaluate(el => { el.dataset.stale = "true"; });
    const values = [59, 58, 57, 56, 55, 54, 53, 52, 51, 50, 45, 35, 25, 15, 5];
    await download(page, ["Name,Value (ms)", ...values.map(i => "Item " + i + "," + -i)].join("\r\n"));
    assert.match(await box.textContent(), /Try later\./);
    const warning = /The saved or copied rows are from before the last change\./;
    const notice = box.locator(".ct-status");
    assert.match(await notice.innerText(), warning);
    await page.evaluate(() => { rows[5].name = "Item 5 refreshed"; draw(); });
    assert.equal(await page.locator("[data-result=read]").getAttribute("data-stale"), null);
    assert.ok(await box.getByText("Item 5 refreshed", {exact: true}).isVisible());
    assert.match(await notice.innerText(), warning);
    await input.fill("x".repeat(201));
    await csv(page).click();
    assert.match(await box.textContent(), /Shorten the filter first\./);
    assert.deepEqual(await page.evaluate(() => [sent.length, revoked.length]), [2, 1]);
  });

  await check("no rows or no data columns, and a failed handoff", async page => {
    assert.equal(await csv(page).count(), 1);
    await page.evaluate(() => { HTMLAnchorElement.prototype.click = () => { throw Error("Unavailable"); }; });
    await csv(page).click();
    await page.clock.runFor(1001);
    assert.equal(await page.evaluate(() => revoked.length), 1);
    assert.match(await page.locator(".cc-table").innerText(), /could not request/i);
    await page.evaluate(() => show({rows: [], total: 0}));
    assert.equal(await page.locator(".ct-line button:visible").count(), 0);
    await page.evaluate(() => {
      panel.unmount();
      mount([command("read", [], {type: "list", of: record(field("chart", "string", {view: "preview"}))})]);
      show([{id: "hidden", chart: "omit"}]);
    });
    assert.ok(await csv(page).isDisabled());
    assert.deepEqual(await page.evaluate(() => sent), []);
  });
});
