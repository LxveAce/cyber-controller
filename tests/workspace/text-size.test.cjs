"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {openWorkspace} = require("./menu-cleanup.test.cjs");

function entry(page, name) {
  return page.getByRole("menuitem", {name: new RegExp("^" + name)});
}

async function view(page) {
  await page.getByRole("menuitem", {name: "View", exact: true}).click();
}

async function open(page, path = "settings/preferences") {
  await page.goto("/work/" + path);
  await page.waitForFunction(() => typeof window.workspace?.invoke === "function");
}

test("View and Preferences share one saved text size, including both ends and failed writes", async t => {
  const {page, errors} = await openWorkspace(t, "webview", "operator");
  await open(page);
  const size = page.getByLabel("Text size", {exact: true});
  const font = () => page.locator("#menus button").first().evaluate(el => parseFloat(getComputedStyle(el).fontSize));
  const current = () => page.evaluate(() => JSON.parse(localStorage.getItem("cc.display")));
  await page.evaluate(() => localStorage.setItem("cc.display", JSON.stringify({touch: true, size: "normal"})));
  await open(page);
  assert.equal(await size.count(), 1, "Preferences should expose Text size");
  assert.equal(await size.inputValue(), "normal");
  const normal = await font();
  await view(page);
  const larger = entry(page, "Larger text");
  const smaller = entry(page, "Smaller text");
  assert.ok(await smaller.isDisabled());
  assert.equal(await smaller.getAttribute("aria-description"), "Text is at its smallest.");
  await larger.click();
  assert.equal(await size.inputValue(), "large");
  const large = await font();
  assert.ok(large > normal);
  await view(page);
  await larger.click();
  assert.equal(await size.inputValue(), "largest");
  assert.deepEqual(await current(), {touch: true, size: "largest"});
  const largest = await font();
  assert.ok(largest > large);
  await open(page, "devices/inventory");
  assert.equal(await font(), largest);
  await view(page);
  assert.ok(await larger.isDisabled());
  assert.equal(await larger.getAttribute("aria-description"), "Text is at its largest.");
  await smaller.click();
  assert.equal(await font(), large);
  await open(page);
  assert.equal(await size.inputValue(), "large");
  await view(page);
  await smaller.click();
  assert.equal(await size.inputValue(), "normal");
  assert.equal(await font(), normal);
  await size.selectOption("large");
  assert.equal(await font(), large);
  await page.evaluate(() => {
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key === "cc.display") throw new DOMException("Storage full", "QuotaExceededError");
      return write.call(this, key, value);
    };
  });
  await view(page);
  await larger.click();
  assert.equal(await font(), large);
  assert.equal(await size.inputValue(), "large");
  assert.deepEqual(await current(), {touch: true, size: "large"});
  assert.match(await page.locator("body").innerText(), /text size was not saved/i);
  await size.selectOption("normal");
  assert.equal(await size.inputValue(), "large");
  assert.equal(await font(), large);
  assert.deepEqual(errors, []);
});

for (const host of ["webview", "qtwebengine", "browser"]) {
  test(host + " leaves zoom keys to their owner", async t => {
    const {page, errors} = await openWorkspace(t, host, "operator");
    await open(page);
    await page.evaluate(() => {
      window.handled = [];
      window.addEventListener("keydown", event => {
        if (event.ctrlKey && ["+", "=", "-"].includes(event.key)) handled.push(event.defaultPrevented);
      });
    });
    const size = page.getByLabel("Text size", {exact: true});
    assert.equal(await size.count(), 1, "Preferences should expose Text size");
    for (const [key, step] of [["Control+=", "large"], ["Control+Shift+Equal", "largest"],
      ["Control+-", "large"], ["Control+-", "normal"]]) {
      await page.keyboard.press(key);
      assert.equal(await size.inputValue(), host === "webview" ? step : "normal");
    }
    assert.deepEqual(await page.evaluate(() => handled), Array(4).fill(host === "webview"));
    await page.locator(".palette-trigger").click();
    const field = page.locator(".ws-palette input");
    await field.press("Shift+Equal");
    assert.equal(await field.inputValue(), "+");
    await field.fill("Larger text");
    const options = page.locator(".palette-option").filter({hasText: "Larger text"});
    if (host === "browser") assert.equal(await options.count(), 0);
    else {
      await field.press("Enter");
      assert.equal(await size.inputValue(), "large");
    }
    assert.deepEqual(errors, []);
  });
}

test("a viewer cannot change the operator's display choice", async t => {
  const {page, errors} = await openWorkspace(t, "webview", "viewer");
  await open(page);
  await view(page);
  assert.equal(await entry(page, "Larger text").count(), 0);
  assert.equal(await entry(page, "Smaller text").count(), 0);
  await page.keyboard.press("Escape");
  await page.keyboard.press("Control+=");
  assert.equal(await page.evaluate(() => localStorage.getItem("cc.display")), null);
  assert.deepEqual(errors, []);
});
