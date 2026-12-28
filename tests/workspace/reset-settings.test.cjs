"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const id = "preferences.reset";
const options = {path: "/work/settings/preferences", server: "tests.workspace.test_reset_settings",
  hasTouch: true};
const panelOf = page => page.locator("section:has(> h2:text-is('Reset settings'))")
  .filter({has: page.locator('[data-command="preferences.reset"]')});
const speed = (page, text) => page.locator('[data-result="machine.read"]').getByText(text, {exact: true});
const button = page => panelOf(page).locator('button[data-command="preferences.reset"]');
const dialog = page => page.locator("body > dialog[open]");

function clean(value, control) {
  const text = JSON.stringify(value);
  assert.ok(text.includes(control), "Missing " + control);
  assert.doesNotMatch(text, /-marker/);
}

async function picture(page, name) {
  if (process.env.RESET_PROOF) {
    await page.screenshot({path: path.join(process.env.RESET_PROOF, name + ".png")});
  }
}

test("review, cancel, confirm once and reopen the saved choices", {timeout: 180000}, async t => {
  const {page, errors, invokes, tell} = await open(t, options);
  const logs = [];
  page.on("console", entry => logs.push(entry.text()));
  const resets = () => invokes.filter(entry => entry.id === id);
  for (const width of [390, 1280]) for (const size of ["normal", "largest"]) {
    const name = width + "-" + size;
    const start = resets().length;
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    assert.equal(await tell("seed"), 0);
    await page.reload();
    await speed(page, "230400, your choice.").waitFor();
    await page.locator("#preferences-size").selectOption(size);
    const read = command => invokes.filter(entry => entry.id === command).length;
    const keys = read("uploadKeys.read");
    await page.evaluate(() => console.info("reset checkpoint"));
    await button(page).focus();
    await page.keyboard.press("Enter");
    const review = dialog(page);
    await review.waitFor();
    const words = await review.innerText();
    clean(words, "Keep the WiGLE token");
    for (const part of ["ERASES", "ADMIN", "scanner boards", "receiver corrections",
      "Reset settings to defaults?", "Wardrift key", "handheld log import folder",
      "LoRa transmit power", "this computer's Wi-Fi and Bluetooth scan switches",
      "aircraft source and range", "Confirm dangerous commands", "Suppress all safety warnings",
      "Connect boards when they arrive", "Identify boards as soon as they connect", "Encrypt saved macros",
      "Reset the GPS service address", "Automatic uploads turn off.", "Update checks turn on.",
      "settings.unreadable-*.json", "Reset turns off encryption for new macros.", "Existing macros stay as they are."]) {
      assert.ok(words.includes(part), part);
    }
    assert.doesNotMatch(words, /will be lost|unsaved edits|clears the WiGLE token/);
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    await picture(page, name + "-review");
    assert.ok(await review.evaluate(node => {
      const content = node.querySelector("pre");
      const box = node.getBoundingClientRect();
      return node.scrollTop === 0 && box.left >= 0 && box.right <= innerWidth &&
        node.scrollWidth <= node.clientWidth && content.scrollWidth <= content.clientWidth &&
        content.scrollHeight <= content.clientHeight && box.bottom <= innerHeight;
    }), "Show the full review and its controls at " + name);
    await page.keyboard.press("Enter");
    await review.waitFor({state: "hidden"});
    assert.deepEqual(resets().slice(start).map(entry => entry.status), [428]);
    await speed(page, "230400, your choice.").waitFor();
    await button(page).tap();
    await review.getByRole("button", {name: "Confirm", exact: true}).tap();
    await review.waitFor({state: "hidden"});
    const panel = panelOf(page);
    await panel.getByText("Settings reset.", {exact: true}).waitFor();
    await speed(page, "115200, the default.").waitFor();
    await page.getByRole("button", {name: /^Replace the WiGLE key/}).waitFor();
    assert.ok(read("uploadKeys.read") > keys);
    const sent = resets().slice(start);
    assert.deepEqual(sent.map(entry => entry.status), [428, 428, 200]);
    assert.equal(sent.filter(entry => entry.decision).length, 1);
    assert.deepEqual(sent[2].request, {});
    clean(sent, "Settings reset.");
    await panel.scrollIntoViewIfNeeded();
    await picture(page, name + "-result");
    await panel.locator(".ws-raw summary").tap();
    const raw = panel.locator(".ws-raw pre").filter({hasText: id});
    await raw.waitFor();
    clean(await raw.innerText(), "Settings reset.");
    clean(await page.locator("body").innerText(), "Settings reset.");
    await page.reload();
    await speed(page, "115200, the default.").waitFor();
    await page.getByRole("button", {name: /^Replace the WiGLE key/}).waitFor();
    assert.equal(resets().length, start + 3);
  }
  clean(logs, "reset checkpoint");
  assert.deepEqual(errors, []);
});

test("a successful retry clears the reset refusal in the panel and at the top", async t => {
  const {page, tell, hold} = await open(t, options);
  const confirm = dialog(page).getByRole("button", {name: "Confirm", exact: true});
  const announcement = page.locator("#command-announcement");
  const message = panelOf(page).locator("p[data-family='preferences.reset']");
  await button(page).tap();
  await dialog(page).waitFor();
  await tell("seed");
  await confirm.tap();
  await message.filter({hasText: "Refused."}).waitFor();
  const refused = await message.textContent();
  assert.equal(await announcement.textContent(), refused);

  const storage = await page.evaluate(() => window.workspace.attempt("preferences.bleStorage"));
  assert.equal(storage.state, "done");
  assert.equal(await announcement.textContent(), refused);
  await button(page).tap();
  await dialog(page).waitFor();
  assert.equal(await announcement.textContent(), refused);
  const heldRefreshes = ["machine.read", "uploadKeys.read"].map(name => hold(entry => entry.id === name));
  try {
    await confirm.tap();
    await panelOf(page).getByText("Settings reset.", {exact: true}).waitFor();
    assert.equal(await message.textContent(), "");
    assert.equal(await announcement.textContent(), "");
  } finally {
    for (const read of heldRefreshes) read.release();
  }
});

test("a lost answer reloads the settings without a second reset", {timeout: 90000}, async t => {
  const {page, errors, invokes, tell} = await open(t, options);
  await tell("seed");
  await page.reload();
  await speed(page, "230400, your choice.").waitFor();
  await button(page).tap();
  await dialog(page).waitFor();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const response = await fetch(...args);
      if (response.url.endsWith("/api/work/invoke")) {
        window.fetch = fetch;
        window.pending = {...sessionStorage};
        throw new TypeError("Lost reply");
      }
      return response;
    };
  });
  await dialog(page).getByRole("button", {name: "Confirm", exact: true}).tap();
  await panelOf(page).getByText("Reset could not be confirmed. Reload settings to check.").waitFor();
  clean(await page.evaluate(() => window.pending), "Reset settings");
  await speed(page, "115200, the default.").waitFor();
  assert.deepEqual(invokes.filter(entry => entry.id === id).map(entry => entry.status), [428, 200]);
  assert.deepEqual(errors, []);
});
