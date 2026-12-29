"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const path = "/work/capture/library";
const server = "tests.workspace.test_device_past";

test("switch linking on, find one address and go on to the older drives", {timeout: 90000}, async t => {
  const {page, tell, errors} = await open(t, {path, server, hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Device history'))");
  const button = name => panel.getByRole("button", {name: new RegExp("^" + name)});
  const table = panel.getByRole("grid").or(panel.locator("table")).first();
  await panel.getByText("Off. Each drive is read alone.", {exact: true}).waitFor();
  await panel.getByRole("radio", {name: "Bluetooth LE"}).check();
  await panel.getByLabel(/^Address/).fill("02:00:00:00:00:07");
  await button("Search").first().tap();
  await panel.getByText("Linking devices across drives is off.").waitFor();
  assert.equal(await tell("opens"), 0);

  await button("Link devices across drives").tap();
  const review = page.locator("dialog[open]");
  assert.match(await review.innerText(), /nothing leaves this computer/);
  await review.getByRole("button", {name: "Confirm", exact: true}).tap();
  await panel.getByText("On.", {exact: true}).waitFor();
  assert.equal(await tell("opens"), 0);

  await button("Search").first().tap();
  await panel.getByText(/^Read 2 drives, Drive 300/).waitFor();
  await panel.getByText(/A device makes this address up/).waitFor();
  await panel.getByText(/Older drives were not reached/).waitFor();
  assert.equal(await tell("opens"), 2);
  assert.match(await table.innerText(), /Drive 300/);
  await panel.getByRole("columnheader", {name: /Signal/}).getByRole("button")
    .or(panel.getByRole("columnheader", {name: /Signal/})).first().click();
  await panel.getByText(/^Read 2 drives/).waitFor();
  assert.equal(await tell("opens"), 2, "Sorting the table opened a drive");
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 844});
    const box = await button("Search older drives").boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width);
  }
  await button("Search older drives").tap();
  await panel.getByText(/^Read 1 drive, Drive 100/).waitFor();
  assert.equal(await button("Search older drives").count(), 0);
  assert.equal(await tell("opens"), 3);
  assert.deepEqual(errors, []);
});
