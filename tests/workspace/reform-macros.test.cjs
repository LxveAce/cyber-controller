"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

const entry = {id: "plain:setup", store: "plain", name: "Setup", revision: "a".repeat(64),
  description: "", device_protocol: "marauder", steps: 3, variables: ["CMD"],
  dangerous: false, starter: false};
const changes = [{n: 2, change: "reset"}, {n: 3, change: "restart"}];
const lines = ["Step 2. This line resets the board's saved settings.",
  "Step 3. This line restarts the board. What it was doing ends."];

async function question(t) {
  const {page, origin, errors} = await open(t, "/reform");
  const posts = [];
  await page.route("**/api/macros", route => route.fulfill({json: {
    macros: [entry], skipped: [], recording: null, firmwares: [],
    store: {encrypting: false, unlocked: false},
  }}));
  await page.route("**/api/macros/run", route => {
    const body = route.request().postDataJSON();
    posts.push(body);
    return route.fulfill(body.confirm === true
      ? {status: 202, json: {status: "started", macro: entry.name, offensive: false}}
      : {status: 403, json: {error: "Confirm the changes to the board.", needs_confirm: true,
        danger: "", changes, label: lines.join("\n")}});
  });
  await page.goto(origin + "/reform");
  await page.locator("#railtab-operate").click();
  await page.locator("#subtab-operate-macros").click();
  await page.locator("#macro-device").selectOption("COM8");
  await page.locator("#macro-playback-speed").selectOption("2");
  await page.getByRole("button", {name: "Play “Setup”"}).click();
  await page.getByLabel("CMD", {exact: true}).fill("settings -r");
  await page.getByRole("button", {name: "Run", exact: true}).click();
  const dialog = page.locator("dialog.macro-dialog");
  await dialog.getByRole("button", {name: "Run macro"}).waitFor();
  assert.deepEqual(errors, []);
  assert.deepEqual(posts, [{id: entry.id, port: "COM8", speed: 2, consent: false,
    variables: {CMD: "settings -r"}}]);
  return {page, dialog, posts};
}

test("Play shows the selected board and numbered changes without the filled step", async t => {
  const {dialog} = await question(t);
  const text = await dialog.innerText();
  assert.match(text, /Setup/);
  assert.match(text, /COM8.*2x/);
  assert.doesNotMatch(text, /settings -r|reboot|CMD/);
  assert.deepEqual((await dialog.locator("#macro-dialog-text > div").allTextContents()).slice(1),
    lines);
});

test("Cancel has focus and the keyboard can dismiss the question without starting", async t => {
  const {page, dialog, posts} = await question(t);
  assert.equal(await dialog.locator("button:focus").innerText(), "Cancel");
  await page.keyboard.press("Enter");
  await dialog.waitFor({state: "detached"});
  assert.equal(posts.length, 1);
  assert.match(await page.locator("#macro-status").innerText(), /Nothing was sent/);
});

test("Run macro sends the original values and the displayed changes once", async t => {
  const {page, dialog, posts} = await question(t);
  await dialog.getByRole("button", {name: "Run macro"}).click();
  await page.locator("#macro-status").filter({hasText: "Started “Setup” on COM8"}).waitFor();
  assert.deepEqual(posts.slice(1), [{...posts[0], confirm: true, changes}]);
});
