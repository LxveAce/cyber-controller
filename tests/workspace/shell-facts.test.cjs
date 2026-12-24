"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {workspace} = require("./served.cjs");

const calculator = "/work/operate/calculator";

test("served workspace", async t => {
  const page = await workspace(t, "shell");
  assert.ok(page);
  page.setDefaultNavigationTimeout(90000);
  await page.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      if (location.pathname !== "/work/operate/calculator") return;
      const config = document.getElementById("workspace-config");
      const data = JSON.parse(config.textContent);
      data[0].safety = null;
      config.textContent = JSON.stringify(data);
      const mount = CCCalculator.mount;
      CCCalculator.mount = (host, context) => {
        window.pageContext = context;
        return mount(host, context);
      };
    }, {once: true});
  });

  await t.test("the lamp reads on boot with a null value and keeps evidence across updates", async () => {
    let reads = 0;
    await page.route("**/api/safety-state", route => {
      ++reads;
      return route.fulfill({json: {armed: false, sure: true}});
    });
    await page.goto(calculator);
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const lamp = page.locator("#lamp");
    assert.equal(reads, 1);
    await lamp.filter({hasText: "SAFE"}).waitFor();
    await page.evaluate(() => workspace.update({documentId: pageContext.documentId,
      revision: pageContext.revision + 1, safety: null}));
    assert.equal(await lamp.textContent(), "SAFE");
    assert.equal(reads, 1);
    await lamp.click();
    assert.match(await page.locator("#evidence").innerText(), /safety-state.*\d+ s ago/);
  });

  await t.test("a page can refresh the safety reading and unknown events fail loudly", async () => {
    let reads = 0;
    await page.route("**/api/safety-state", route => {
      ++reads;
      return route.fulfill({status: 503, json: {}});
    });
    await page.goto(calculator);
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const before = reads;
    await page.evaluate(() => pageContext.emit({type: "refreshSafety"}));
    assert.equal(reads, before + 1);
    assert.match(await page.locator("#lamp").getAttribute("title"), /503/);
    const errors = [];
    page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
    await assert.rejects(page.evaluate(() => pageContext.emit({type: "misspelled"})), /misspelled/);
    assert.ok(errors.some(text => text.includes("misspelled")));
  });

  await t.test("Calculate reads actual lengths on the served page", async () => {
    await page.route("**/api/antenna?*", route => route.continue());
    await page.goto(calculator);
    const button = page.locator(".op-calculator button");
    await button.waitFor();
    assert.ok(await button.isEnabled(), await page.locator("#calculator-status").textContent());
    assert.doesNotMatch(await page.locator('a[href="/work/operate/calculator"]').first().textContent(),
      /not connected/);
    await page.getByPlaceholder("433 or 2.4 GHz").fill("2.4 GHz");
    await button.click();
    await page.locator("#calculator-status").filter({hasText: /Wavelength 12\.\d+ cm/}).waitFor();
  });

  await t.test("the shell displays the failure reference from a command", async () => {
    await page.goto("/work/devices/inventory");
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const failed = page.waitForResponse(reply => reply.url().endsWith("/api/work/invoke") &&
      reply.request().postDataJSON().id === "context.filter" && reply.status() === 503);
    await page.evaluate(() => workspace.attempt("context.filter", {expression: "connected == true"}));
    const {reference, error} = await (await failed).json();
    assert.match(reference, /^[a-f0-9]{8}$/);
    assert.ok(error.startsWith("Command failed.") && error.includes(reference));
    assert.equal(await page.locator("#command-announcement").textContent(), error);
  });

  await t.test("History opens its legacy view while it has only fixture commands", async () => {
    await page.route("**/reform?workspace=legacy", route => route.continue());
    await page.goto("/work/reports/history");
    await page.waitForURL("**/reform?workspace=legacy#device", {timeout: 15000});
    assert.equal(await page.locator("#subtab-xcomm-hist").textContent(), "History");
  });
});
