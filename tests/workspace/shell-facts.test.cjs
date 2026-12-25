"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {workspace} = require("./served.cjs");

const calculator = "/work/operate/calculator";

function status(value = {armed: false, sure: true}, revision = 1) {
  const at = Date.now() / 1000;
  return {instance: "shell", revision, at, safety: {at, good_for: 30, value}};
}

test("served workspace", async t => {
  const page = await workspace(t, "shell");
  assert.ok(page);
  page.setDefaultNavigationTimeout(90000);
  await page.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      if (location.pathname !== "/work/operate/calculator") return;
      const mount = CCCalculator.mount;
      CCCalculator.mount = (host, context) => {
        window.pageContext = context;
        return mount(host, context);
      };
    }, {once: true});
  });

  await page.clock.install();
  await page.route("**/static/vendor/socket.io.min.js", route => route.abort());
  await t.test("a newer revision and STOP ALL supersede the reading until a fresh reply", async () => {
    let reads = 0, resume;
    const held = new Promise(resolve => { resume = resolve; });
    await page.route("**/api/broadcast/intent", route => route.fulfill({json: {results: []}}));
    await page.route("**/api/work/status", route => {
      if (++reads === 2) return held.then(() => route.fulfill({json: status()}));
      return route.fulfill({json: status()});
    });
    await page.goto(calculator);
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const lamp = page.locator("#lamp");
    await lamp.filter({hasText: "SAFE"}).waitFor();
    assert.equal(reads, 1);
    await page.evaluate(() => workspace.update({documentId: pageContext.documentId,
      revision: pageContext.revision + 1, safety: null}));
    assert.equal(await lamp.textContent(), "NOT SURE");
    resume();
    await lamp.filter({hasText: "SAFE"}).waitFor();
    assert.equal(reads, 2);
    await lamp.click();
    assert.match(await page.locator("#evidence").innerText(), /Workspace status.*\d+ s ago/);
    await page.keyboard.press("Escape");
    await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));
    try {
      const asked = await page.evaluate(async () => {
        const fetch = window.fetch;
        window.heldReads = [];
        window.fetch = (url, options) => url === "/api/work/status"
          ? new Promise(resolve => heldReads.push(resolve)) : fetch(url, options);
        await workspace.attempt("stop-all");
        return heldReads.length;
      });
      assert.equal(await lamp.textContent(), "NOT SURE");
      assert.match(await lamp.getAttribute("title"), /Waiting for a current safety reading\./);
      assert.equal(asked, 1);
      await page.evaluate(() => heldReads[0](Response.json({}, {status: 503})));
    } finally {
      await page.clock.resume();
    }
    await page.waitForFunction(() => document.querySelector("#lamp").title.includes("503"));
    await lamp.click();
    assert.match(await page.locator("#evidence").innerText(), /Status read failed .*503/);
    await page.keyboard.press("Escape");
  });

  await t.test("STOP ALL and a manual refresh supersede a pending all-clear together", async () => {
    await page.route("**/api/broadcast/intent", route => route.fulfill({json: {results: []}}));
    let resume;
    const held = new Promise(resolve => { resume = resolve; });
    const sent = page.waitForRequest("**/api/work/status");
    let reads = 0;
    await page.route("**/api/work/status", async route => {
      if (++reads === 1) {
        await held;
        return route.fulfill({json: status()});
      }
      return route.fulfill({json: status({armed_rules: ["active"]}, 2)});
    });
    await page.goto(calculator);
    await sent;
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const lamp = page.locator("#lamp");
    assert.match(await lamp.getAttribute("title"), /Waiting for a current safety reading/);
    await page.evaluate(() => workspace.attempt("stop-all"));
    await page.evaluate(() => { window.refreshed = pageContext.emit({type: "refreshSafety"}); });
    assert.equal(await lamp.textContent(), "NOT SURE");
    assert.equal(reads, 1);
    resume();
    await page.evaluate(() => window.refreshed);
    assert.equal(reads, 2);
    assert.equal(await lamp.textContent(), "ARMED");
  });

  await t.test("ten revisions share one pending read and one follow-up", async () => {
    await page.route("**/api/work/status", route => route.fulfill({json: status()}));
    await page.goto(calculator);
    const lamp = page.locator("#lamp");
    await lamp.filter({hasText: "SAFE"}).waitFor();
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    const reads = await page.evaluate(() => {
      const fetch = window.fetch;
      window.safetyReplies = [];
      window.fetch = (url, options) => url === "/api/work/status"
        ? new Promise(resolve => safetyReplies.push(state => resolve(Response.json(state))))
        : fetch(url, options);
      const {documentId, revision} = pageContext;
      for (let i = 1; i <= 10; i++) {
        if (!workspace.update({documentId, revision: revision + i})) throw Error("Revision rejected");
      }
      return safetyReplies.length;
    });
    assert.equal(reads, 1);
    assert.equal(await lamp.textContent(), "NOT SURE");
    await page.evaluate(state => safetyReplies[0](state), status());
    await page.waitForFunction(() => safetyReplies.length === 2);
    assert.equal(await lamp.textContent(), "NOT SURE");
    await page.evaluate(state => safetyReplies[1](state), status({armed_rules: ["active"]}, 2));
    await lamp.filter({hasText: "ARMED"}).waitFor();
    assert.equal(await page.evaluate(() => safetyReplies.length), 2);
  });

  await t.test("drawing the lamp expires an old reading before the timer runs", async () => {
    await page.route("**/api/work/status", route => route.fulfill({json: status()}));
    await page.goto(calculator);
    const lamp = page.locator("#lamp");
    await lamp.filter({hasText: "SAFE"}).waitFor();
    await page.mouse.move(0, 0);
    await page.clock.setSystemTime(await page.evaluate(() => Date.now() + 120000));
    assert.equal(await lamp.textContent(), "SAFE");
    await lamp.hover();
    assert.equal(await lamp.textContent(), "NOT SURE");
    assert.match(await lamp.getAttribute("title"), /expired/i);
  });

  await t.test("the lamp expires without another event", async () => {
    await page.route("**/api/work/status", route => route.fulfill({json: status()}));
    await page.goto(calculator);
    const lamp = page.locator("#lamp");
    await lamp.filter({hasText: "SAFE"}).waitFor();
    await page.evaluate(() => { window.fetch = () => new Promise(() => {}); });
    await page.clock.fastForward(31000);
    assert.equal(await lamp.textContent(), "NOT SURE");
    assert.match(await lamp.getAttribute("title"), /expired/i);
  });

  await t.test("a page can refresh safety and an unknown click event only logs an error", async () => {
    let reads = 0;
    await page.route("**/api/work/status", route => {
      ++reads;
      return route.fulfill({status: 503, json: {}});
    });
    await page.goto(calculator);
    await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
    await page.waitForFunction(() => document.querySelector("#lamp").title.includes("503"));
    const before = reads;
    await page.evaluate(() => pageContext.emit({type: "refreshSafety"}));
    assert.equal(reads, before + 1);
    assert.match(await page.locator("#lamp").getAttribute("title"), /503/);
    const errors = [];
    page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
    assert.equal(await page.evaluate(() => {
      const events = [];
      const host = document.getElementById("document");
      for (const type of ["volume", "export"]) {
        host.addEventListener("workspace-" + type, event => events.push(event.detail.type));
      }
      const button = document.createElement("button");
      button.onclick = () => {
        pageContext.emit({type: "volume"});
        pageContext.emit("export", {format: "csv", synthetic: true});
        pageContext.emit({type: "misspelled"});
        events.push("finished");
      };
      button.click();
      return events.join(",") === "volume,export,finished";
    }), true);
    assert.ok(errors.some(text => text.includes("misspelled")));
    assert.ok(!errors.some(text => text.includes("volume")));
    assert.equal(new URL(page.url()).pathname, calculator);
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
    await page.waitForURL("**/reform?workspace=legacy#subtab-xcomm-hist", {timeout: 15000});
    assert.equal(await page.locator("#subtab-xcomm-hist").textContent(), "History");
  });
});
