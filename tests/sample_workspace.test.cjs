"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { writeFile } = require("node:fs/promises");
const kit = "../src/ui/web/workspace/kit/";
const contract = require(kit + "contract.json");
const layouts = require(kit + "layouts.js");

test("the sample covers every kit state and symbol without publishing a specimen address", () => {
  const states = groups => groups.map(group => [group.id, group.samples.map(row => row[0])]);
  assert.deepEqual(states(layouts.fixtures.groups), states(contract.groups));
  assert.deepEqual(layouts.fixtures.symbols, contract.symbols);
  assert.ok(!JSON.stringify(layouts.fixtures).includes(contract.route));
  assert.deepEqual(require(kit + "layouts.json").commands, []);
});

async function appearance(t) {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_appearance"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const ended = once(client, "exit");
  t.after(async () => {
    await browser.close();
    client.stdin.end();
    assert.equal((await ended)[0], 0);
  });
  const lines = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, serviceWorkers: "block"});
  const errors = [];
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const path = "/work/settings/appearance";
  let pending = Promise.resolve();
  let preview = false;
  await page.route("**/*", route => {
    const req = route.request();
    const url = new URL(req.url());
    if (preview || url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke", "/api/work/development"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["content-type", "x-csrf-token"].includes(key) || key.startsWith("x-workspace-")));
    pending = pending.then(async () => {
      client.stdin.write(JSON.stringify({path: url.pathname, method: req.method(),
        headers, data: req.postData()}) + "\n");
      const line = await lines.next();
      assert.ok(!line.done);
      await route.fulfill(JSON.parse(line.value));
    });
    return pending;
  });
  await page.goto(origin + path);
  await page.getByText("Workspace revision 0.", {exact: false}).waitFor();
  assert.deepEqual(errors, []);
  await page.locator("#appearance-page").selectOption("inventory");
  await page.locator("#appearance-setting").selectOption("details");
  await page.locator("#appearance-size").fill("38");
  await page.locator("#appearance-size").locator("xpath=ancestor::section[1]")
    .getByRole("button", {name: /^Save page layout/}).click();
  await page.getByRole("button", {name: "Confirm", exact: true}).click();
  await page.getByText("Workspace revision 1.", {exact: false}).waitFor();
  await page.reload();
  await page.getByText("Workspace revision 1.", {exact: false}).waitFor();
  await page.locator("#appearance-page").selectOption("inventory");
  await page.locator("#appearance-setting").selectOption("details");
  assert.equal(await page.locator("#appearance-size").inputValue(), "38");
  await page.locator("#appearance-size").fill("42");
  preview = true;
  await page.evaluate(() => {
    window.calls = [];
    for (const key of ["localStorage", "sessionStorage", "indexedDB", "caches"]) {
      Object.defineProperty(window, key, {get() { calls.push(key); throw Error(key); }});
    }
    for (const key of ["serial", "bluetooth", "usb", "hid", "mediaDevices", "clipboard",
      "getGamepads", "sendBeacon"]) {
      Object.defineProperty(navigator, key, {get() { calls.push(key); throw Error(key); }});
    }
    for (const key of ["fetch", "open", "showSaveFilePicker"]) {
      window[key] = () => { calls.push(key); throw Error(key); };
    }
    HTMLAnchorElement.prototype.click = () => calls.push("download");
    document.querySelector(".work-results pre").textContent = "Private record";
  });
  return {page, errors};
}

async function fit(page) {
  assert.deepEqual(await page.evaluate(() => {
    const nodes = [document.documentElement, document.querySelector("main"),
      ...document.querySelectorAll(".layout-preview, .layout-preview *")];
    return nodes.filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)
      .map(node => node.id || node.className || node.tagName);
  }), []);
  assert.ok(await page.locator("#stop-all").isVisible());
}

test("Settings opens a keyboard preview with no calls and returns to the same draft", {
  skip: !process.env.CC_ISO_HOME && "Requires an isolated desktop test home"
}, async t => {
  const {page, errors} = await appearance(t);
  const open = page.getByRole("button", {name: "Sample preview", exact: true});
  await open.press("Enter");
  const sample = page.locator(".layout-preview");
  const active = () => page.evaluate(() => document.activeElement.textContent);
  assert.equal(await active(), "Narrow");
  await page.keyboard.press("Enter");
  const width = () => sample.locator(".kit-page").evaluate(el => el.clientWidth);
  assert.ok(await width() <= 640);
  await fit(page);
  const rows = sample.locator("tbody tr");
  assert.equal(await rows.count(), 3);
  for (const row of await rows.all()) assert.match(await row.innerText(), /Sample/);
  await page.keyboard.press("Tab");
  assert.equal(await active(), "Large desktop");
  await page.keyboard.press("Space");
  assert.ok(await width() > 980);
  assert.equal(await sample.locator(".kit-symbols svg").count(), contract.symbols.flat().length);
  assert.ok(!(await sample.innerText()).includes("Private record"));
  await fit(page);
  const proof = await page.screenshot();
  await rows.first().press("End");
  assert.equal(await rows.last().getAttribute("aria-selected"), "true");
  const state = sample.locator(".kit-preview select");
  for (const value of await state.locator("option").allTextContents()) {
    await state.selectOption({label: value});
    await fit(page);
  }
  await state.selectOption({label: "Ready"});
  assert.match(await rows.last().innerText(), /Sample/);
  const review = sample.getByRole("button", {name: /Review sample/});
  await review.press("Enter");
  assert.equal(await active(), "Cancel");
  await page.keyboard.press("Escape");
  await sample.locator("dialog").waitFor({state: "hidden"});
  assert.match(await active(), /Review sample/);
  await review.press("Enter");
  await sample.getByText("Simulate replacement").press("Enter");
  await sample.locator(".kit-toolbar button").first().press("Enter");
  assert.match(await sample.locator(".kit-result").innerText(), /Simulated stop/);
  await sample.locator(".kit-toolbar select").first().selectOption({label: "Light"});
  await sample.locator(".kit-toolbar select").last().selectOption({label: "Touch"});
  assert.equal(await rows.first().evaluate(el => el.offsetHeight), 44);
  await page.setViewportSize({width: 512, height: 384});
  await page.emulateMedia({forcedColors: "active", reducedMotion: "reduce"});
  await fit(page);
  await sample.getByText("Narrow", {exact: true}).press("Escape");
  assert.equal(await active(), "Sample preview");
  assert.equal(await page.locator("#appearance-size").inputValue(), "42");
  assert.equal(await page.locator("body").getAttribute("data-theme"), "dark");
  assert.ok(!await sample.count());
  assert.deepEqual(await page.evaluate(() => window.calls), []);
  assert.deepEqual(errors, []);
  if (process.env.LAYOUTS_PROOF) await writeFile(process.env.LAYOUTS_PROOF, proof, {flag: "wx"});
});
