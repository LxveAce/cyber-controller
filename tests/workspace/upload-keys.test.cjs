"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const path = "/work/settings/preferences";
const server = "tests.workspace.test_upload_keys";
const labels = ["WiGLE", "WDG Wars", "Wardrift"];
const inFile = "Key saved, in the settings file, not encrypted. " +
  "Set a password or key in Access to lock it.";
const old = "old-J7zP", fresh = "new-T9xW", other = "other-G4qN", fault = "error-F2uR";

function clean(value, control) {
  const text = JSON.stringify(value);
  assert.ok(text.includes(control), "missing control " + control);
  for (const marker of [old, fresh, other, fault]) {
    assert.ok(!text.includes(marker) && !text.includes(marker.slice(-4)), "private text escaped");
  }
}

function inspectPanel() {
  let kit;
  Object.defineProperty(window, "CCPanel", {configurable: true, get: () => kit, set(value) {
    kit = {...value, mounter(description, slug, name) {
      const mount = value.mounter(description, slug, name);
      return (host, context) => {
        if (name === "upload-keys") window.keyContext = context;
        return mount(host, context);
      };
    }};
  }});
}

const section = page => page.locator("section:has(> h2:text-is('Upload keys'))");
const button = (page, name) => section(page).getByRole("button", {name: new RegExp("^" + name)});
const keyLabel = "New key, for the service whose button you press";
const box = page => section(page).getByLabel(keyLabel, {exact: true});
const dialog = page => page.locator("dialog[open]");
const choose = (page, name) => dialog(page).getByRole("button", {name, exact: true}).click();

test("the shared key field precedes all services, including a damaged key", async t => {
  const {page, tell, errors} = await open(t, {path, server});
  const panel = section(page);
  await panel.locator("input[type=password]").waitFor();
  assert.equal(await box(page).count(), 1);
  await tell("damaged");
  await button(page, "Reload").click();
  await panel.getByText("The saved key could not be read.", {exact: true}).waitFor();
  await button(page, "Replace the WDG Wars key").waitFor();
  await button(page, "Forget the WDG Wars key").waitFor();
  clean(await panel.innerHTML(), keyLabel);
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 844});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
      const input = await box(page).boundingBox();
      const title = await panel.locator("h3").first().boundingBox();
      assert.ok(input.y + input.height <= title.y);
      assert.ok(input.x >= 0 && input.x + input.width <= width);
    }
  }
  assert.deepEqual(errors, []);
});

test("save and replace one upload key at a time", {timeout: 120000}, async t => {
  const {page, errors, invokes} = await open(t, {path, server, hasTouch: true, init: inspectPanel});
  const panel = section(page), key = box(page);
  const logs = [];
  page.on("console", entry => logs.push(entry.text()));
  await page.evaluate(() => {
    console.info("checkpoint");
    localStorage.setItem("check", "localCheckpoint");
    sessionStorage.setItem("check", "sessionCheckpoint");
  });
  await panel.waitFor();
  assert.equal(await key.getAttribute("type"), "password");
  assert.equal(await key.getAttribute("autocomplete"), "off");
  assert.deepEqual(await panel.locator("h3").allTextContents(), [...labels, "Upload on its own"]);
  assert.equal(await panel.locator("input[type=password]").count(), 1);
  await button(page, "Save a WiGLE key").tap();
  assert.ok(await key.evaluate(node => document.activeElement === node));
  assert.ok(!invokes.some(entry => entry.id === "uploadKeys.save"));
  for (const label of labels) {
    const save = button(page, "Save a " + label + " key");
    const replace = button(page, "Replace the " + label + " key");
    await key.fill(label === "WiGLE" ? old : other);
    await save.tap();
    await dialog(page).waitFor();
    clean(await dialog(page).innerText(), "[withheld]");
    assert.equal(await key.inputValue(), "");
    await choose(page, "Confirm");
    await replace.waitFor();
    assert.match(await panel.innerText(), /in the settings file, not encrypted/);
    await page.reload();
    await replace.waitFor();
    for (const action of ["Cancel", "Confirm"]) {
      await key.fill("  " + fresh + "  ");
      const requests = await page.evaluate(() => window.keyContext.requests);
      clean(requests, "uploadKeys.read");
      assert.ok(!("uploadKeys.save" in requests));
      await replace.click();
      await dialog(page).waitFor();
      clean(await dialog(page).innerText(), "Replace the saved " + label);
      assert.equal(await key.inputValue(), "");
      await choose(page, action);
      await dialog(page).waitFor({state: "hidden"});
      if (action === "Confirm") await panel.getByText("Saved.", {exact: true}).waitFor();
      assert.equal(await key.inputValue(), "");
    }
    await panel.locator(".ws-raw summary").click();
    const raw = panel.locator(".ws-raw pre");
    await raw.getByText(/uploadKeys/).waitFor();
    clean(await raw.innerText(), "results");
    clean(await panel.innerHTML(), "Upload keys");
    await panel.locator(".ws-raw summary").click();
  }
  await key.fill("  " + fresh + "  ");
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Settings", "Upload keys"]) {
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  }
  clean(await page.getByRole("menu").allTextContents(), "Save key");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", {name: "Find a page or command"});
  await search.fill("Save key");
  await page.getByRole("option", {name: /^Save key/}).first().waitFor();
  clean(await page.getByRole("option").allTextContents(), "Save key");
  await page.keyboard.press("Escape");
  clean(await page.evaluate(() => ({...sessionStorage})), "sessionCheckpoint");
  clean(await page.evaluate(() => ({...localStorage})), "localCheckpoint");
  clean(logs, "checkpoint");
  clean(invokes.map(entry => entry.reply), "withheld");
  assert.throws(() => clean([fresh.slice(-4)], "["), /private text escaped/);
  assert.deepEqual(errors, []);
});

test("a lost reply leaves the key saved and no private text in the pending record", async t => {
  const {page, errors} = await open(t, {path, server});
  await box(page).fill("  " + fresh + "  ");
  await button(page, "Save a WiGLE key").click();
  await dialog(page).waitFor();
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = async (...args) => {
      const reply = await fetch(...args);
      if (reply.url.endsWith("/api/work/invoke")) {
        window.fetch = fetch;
        window.pending = {...sessionStorage};
        throw new TypeError("Lost reply");
      }
      return reply;
    };
  });
  await choose(page, "Confirm");
  await section(page).locator("p[data-family='uploadKeys.save']").getByText(/State unknown/).waitFor();
  clean(await page.evaluate(() => window.pending), "Save key");
  await page.reload();
  await button(page, "Replace the WiGLE key").waitFor();
  clean(await page.locator("body").innerText(), inFile);
  assert.deepEqual(errors, []);
});

test("cancel or confirm Forget with a touch on a narrow screen", {timeout: 90000}, async t => {
  const {page, errors, invokes} = await open(t, {path, server, hasTouch: true});
  await page.setViewportSize({width: 390, height: 844});
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "largest");
  for (const label of labels) {
    const save = button(page, "Save a " + label + " key");
    const forget = button(page, "Forget the " + label + " key");
    await box(page).fill(old);
    await save.tap();
    await choose(page, "Confirm");
    await forget.waitFor();
    const state = section(page).getByText(inFile, {exact: true});
    await state.scrollIntoViewIfNeeded();
    assert.ok(await state.evaluate(node => {
      const text = document.createRange();
      text.selectNodeContents(node);
      return [...text.getClientRects()].every(line =>
        node.contains(document.elementFromPoint(line.right - 2, line.top + line.height / 2)));
    }), "The action column covered the end of the saved state");
    for (const action of ["Cancel", "Confirm"]) {
      await forget.tap();
      await dialog(page).waitFor();
      clean(await dialog(page).innerText(), "It stays valid at " + label);
      await choose(page, action);
      await dialog(page).waitFor({state: "hidden"});
    }
    await save.waitFor();
    clean(await section(page).innerHTML(), "No key.");
  }
  const confirmed = invokes.filter(item => item.id === "uploadKeys.forget" && item.decision);
  assert.equal(confirmed.length, 3);
  for (const entry of confirmed) assert.deepEqual(Object.keys(entry.request), ["service"]);
  clean(invokes.map(entry => entry.reply), "Forget the saved");
  assert.deepEqual(errors, []);
});

test("move an old key into locked storage, then replace it there", {timeout: 90000}, async t => {
  const {page, tell, errors, invokes} = await open(t, {path, server, hasTouch: true});
  const panel = section(page);
  await button(page, "Save a WiGLE key").waitFor();
  assert.equal(await tell("locked"), true);
  await button(page, "Reload").click();
  await panel.getByText("Key saved, in the settings file, not encrypted.", {exact: true}).waitFor();
  await page.setViewportSize({width: 390, height: 844});
  const move = button(page, "Move the WiGLE key");
  for (const action of ["Cancel", "Confirm"]) {
    await move.tap();
    await dialog(page).waitFor();
    clean(await dialog(page).innerText(), "A wipe after wrong passwords destroys the key");
    await choose(page, action);
    await dialog(page).waitFor({state: "hidden"});
  }
  const kept = panel.getByText("Key saved, in locked storage.", {exact: true});
  await kept.waitFor();
  assert.equal(await move.count(), 0);
  await box(page).fill(fresh);
  await button(page, "Replace the WiGLE key").tap();
  await dialog(page).waitFor();
  clean(await dialog(page).innerText(), "It goes into locked storage.");
  await choose(page, "Confirm");
  await panel.getByText("Saved.", {exact: true}).first().waitFor();
  await kept.waitFor();
  assert.equal(await tell("trace"), false);
  clean(await panel.innerHTML(), "Upload keys");
  clean(invokes.map(entry => entry.reply), "Move the saved");
  assert.deepEqual(errors, []);
});

test("let ended drives upload on their own, and stop it again", {timeout: 90000}, async t => {
  const {page, errors, invokes} = await open(t, {path, server, hasTouch: true});
  const panel = section(page);
  await page.setViewportSize({width: 390, height: 844});
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "largest");
  const fits = async () => assert.ok(await page.locator("#document").evaluate(
    node => node.scrollWidth <= node.clientWidth), "The page scrolls sideways");
  await panel.getByText("Off.", {exact: true}).waitFor();
  await fits();
  await box(page).fill(fresh);
  await button(page, "Save a Wardrift key").tap();
  await choose(page, "Confirm");
  await button(page, "Forget the Wardrift key").waitFor();
  const on = button(page, "Upload on its own");
  for (const action of ["Cancel", "Confirm"]) {
    await on.tap();
    await dialog(page).waitFor();
    const words = await dialog(page).innerText();
    assert.match(words, /its finished files go to Wardrift, without asking again/);
    assert.match(words, /This app cannot take an upload back/);
    await choose(page, action);
    await dialog(page).waitFor({state: "hidden"});
  }
  await panel.getByText("On, for Wardrift.", {exact: true}).waitFor();
  assert.equal(await on.count(), 0);
  await fits();
  await button(page, "Upload only by hand").tap();
  await choose(page, "Confirm");
  await panel.getByText("Off.", {exact: true}).waitFor();
  const confirmed = invokes.filter(item => item.id === "uploadKeys.auto" && item.decision);
  assert.deepEqual(confirmed.map(item => item.request), [{choice: "on"}, {choice: "off"}]);
  assert.deepEqual(errors, []);
});

test("a refused write and a field error stay private", async t => {
  const {page, tell, invokes, errors} = await open(t, {path, server, init: inspectPanel});
  const panel = section(page), key = box(page);
  const logs = [];
  page.on("console", entry => logs.push(entry.text()));
  await page.evaluate(() => console.info("checkpoint"));
  await button(page, "Save a WiGLE key").waitFor();
  assert.equal(await tell("fail"), true);
  await button(page, "Reload").click();
  const replace = button(page, "Replace the WiGLE key");
  await replace.waitFor();
  await key.fill(fresh + " invalid");
  await replace.click();
  await panel.getByText(/4 to 200 characters/).waitFor();
  assert.equal(await key.getAttribute("aria-invalid"), "true");
  await key.fill("  " + fresh + "  ");
  await replace.click();
  await dialog(page).waitFor();
  clean(await dialog(page).innerText(), "[withheld]");
  await choose(page, "Confirm");
  await panel.getByText(/earlier choice holds/).waitFor();
  await panel.locator(".ws-raw summary").click();
  await panel.locator(".ws-raw pre").getByText(/results/).waitFor();
  clean(await panel.innerHTML(), "earlier choice holds");
  clean(await page.evaluate(() => window.keyContext.requests), "uploadKeys.read");
  clean(await page.evaluate(() => ({...sessionStorage})), "workspace.unseen");
  clean(logs, "checkpoint");
  clean(invokes.map(entry => entry.reply), "earlier choice holds");
  assert.deepEqual(errors, []);
});
