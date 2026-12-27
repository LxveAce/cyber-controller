"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

async function updates(t) {
  const view = await open(t, {path: "/work/settings/updates",
    server: "tests.workspace.test_update_install_panel", hasTouch: true});
  const {page} = view;
  const panel = page.locator("section:has(> h2:text-is('Install or go back'))");
  const result = panel.locator("[data-result='updates.installState']");
  const dialog = page.locator("dialog[open]");
  await result.getByText("v9.1.0", {exact: true}).first().waitFor();
  const button = name => panel.getByRole("button", {name});

  async function confirm(name, review) {
    await button(name).tap();
    await dialog.waitFor();
    assert.match(await dialog.innerText(), review);
    assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), "Cancel");
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await dialog.waitFor({state: "detached"});
  }

  return {...view, panel, result, button, confirm};
}

test("the release address is a reviewed link and the notice needs a separate decision", async t => {
  const {panel, button, confirm, errors, tell} = await updates(t);
  assert.deepEqual(await tell("posts"), []);
  assert.equal(await panel.locator("a").count(), 0);
  await confirm(/^What's new on GitHub/, /GitHub sees your visit.*https:.*\/releases\/tag\/v9.1.0/);
  const link = panel.getByRole("link", {name: "Open on GitHub"});
  assert.equal(await link.getAttribute("target"), "_blank");
  assert.equal(await link.getAttribute("rel"), "noopener noreferrer");
  const url = await link.getAttribute("href");
  assert.match(url, /^https:\/\/github\.com\/LxveAce\/cyber-controller\/releases\/tag\/v9\.1\.0$/);
  await panel.getByText(url, {exact: true}).waitFor();
  assert.deepEqual(await tell("posts"), []);
  await confirm(/^Dismiss this notice/, /Only the notice goes/);
  await panel.getByText("Notice dismissed.").waitFor();
  await button(/^Dismiss this notice/).waitFor({state: "detached"});
  assert.deepEqual(await tell("posts"), [["/api/updates/install/notice", {}]]);
  assert.deepEqual(errors, []);
});
