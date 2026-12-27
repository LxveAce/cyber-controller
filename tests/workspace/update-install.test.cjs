"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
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
    const sent = page.waitForResponse(reply => reply.url() === view.origin + "/api/work/invoke" &&
      reply.request().headers()["x-workspace-decision"]);
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await dialog.waitFor({state: "detached"});
    await sent;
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

async function pictures(page, panel) {
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((root, size) => root.dataset.textSize = size, size);
      for (const block of ["start", "end"]) {
        await panel.evaluate((node, block) => node.scrollIntoView({block}), block);
        if (process.env.INSTALL_PICTURES) {
          await page.screenshot({path: path.join(process.env.INSTALL_PICTURES,
            width + "-" + size + "-" + block + ".png")});
        }
      }
      const overflow = await panel.evaluate(node => [...node.querySelectorAll("button, .ws-fact")]
        .filter(row => row.scrollWidth > row.clientWidth + 1).map(row => row.innerText));
      assert.deepEqual(overflow, []);
    }
  }
}

const download = /^Download and check update/;
const check = /v9\.1\.0 from GitHub.*restart is a separate step/;
const restart = /^Restart when safe/;

test("download, correct a bad sum, restart and wait for the flash", {timeout: 120000}, async t => {
  const {page, result, panel, button, tell, confirm, errors, invokes} = await updates(t);
  assert.equal(invokes.filter(event => event.id === "updates.installState").length, 1);
  assert.deepEqual(await tell("count"), [1, [], 0]);
  await confirm(download, check);
  await result.getByText("downloading", {exact: true}).waitFor();
  assert.match(await result.innerText(), /last update was not put in place/);
  assert.equal(await tell("bad sum"), "failed");
  await result.getByText(/checksum mismatch.*windows-x64\.exe/).first().waitFor();
  await confirm(download, check);
  await result.getByText("downloading", {exact: true}).waitFor();
  assert.equal(await tell("finish"), "staged");
  await result.getByText("staged", {exact: true}).waitFor();
  const reads = () => invokes.filter(event => event.id === "updates.installState").length;
  const afterDownload = reads();
  await pictures(page, panel);
  assert.equal(reads(), afterDownload);
  await confirm(restart, /Settings stay as they are.*next start/);
  await panel.getByText(/Flash.*writing/).first().waitFor();
  await confirm(/^Ask again to close/, /Ask again to close version/);
  assert.equal((await tell("count"))[2], 1);
  assert.equal((await tell("posts")).length, 4);
  assert.ok(await button(download).isDisabled());
  assert.deepEqual(errors, []);
});

test("a refusal stays across refresh and going back has a new question", async t => {
  const {page, result, panel, button, tell, confirm, errors, origin} = await updates(t);
  await confirm(download, check);
  await result.getByText("downloading", {exact: true}).waitFor();
  await tell("finish");
  await result.getByText("staged", {exact: true}).waitFor();
  await tell("busy");
  await confirm(restart, /Replace version/);
  const refusal = panel.getByText(/No space left on device/).first();
  await refusal.waitFor();
  const reading = page.waitForResponse(reply => reply.url() === origin + "/api/work/invoke" &&
    reply.request().postDataJSON().id === "updates.installState");
  await button(/^Refresh$/).tap();
  assert.equal((await reading).status(), 200);
  await refusal.waitFor();
  assert.equal((await tell("posts")).length, 2);
  const back = /^Go back to version 1\.9\.0/;
  await button(back).tap();
  await page.locator("dialog[open]").waitFor();
  await page.keyboard.press("Escape");
  await page.locator("dialog[open]").waitFor({state: "detached"});
  assert.equal((await tell("posts")).length, 2);
  await confirm(back, /Go back to version 1\.9\.0\?.*the one running now/);
  await result.getByText("going_back", {exact: true}).waitFor();
  assert.equal((await tell("posts")).length, 3);
  assert.deepEqual(errors, []);
});
