"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

async function heap(page) {
  const client = await page.context().newCDPSession(page);
  const chunks = [];
  client.on("HeapProfiler.addHeapSnapshotChunk", ({chunk}) => chunks.push(chunk));
  await client.send("HeapProfiler.collectGarbage");
  await client.send("HeapProfiler.takeHeapSnapshot");
  await client.detach();
  return JSON.parse(chunks.join("")).strings;
}

function setup() {
  const password = {name: "password", type: "secret", low: 0, high: 20, missing: "Enter a password."};
  const result = record(field("first", "offer"), field("second", "offer"));
  window.build = (placed = false) => {
    const input = {name: "active", type: "boolean"};
    const parts = placed ? [{omit: "act"}, {omit: "actLab"}, {row: [{field: "act.password"}, {field: "act.active"}]}] : undefined;
    mount([command("read", [], result),
      command("act", [password, input, ...placed ? [] : [{name: "key", type: "key", hidden: true}]]),
      {...command("actLab", [password, input, ...placed ? [] : [{name: "key", type: "key", hidden: true}]]), family: "act"},
      command("actDirect", [password]), command("line", [{name: "line", type: "line"}])], parts);
    window.first = offer("act", {password: "", active: true, key: "first"});
    window.second = offer("act", {key: "second"});
    window.draw = (value, extra) => show({first, second: value}, extra);
    window.setAccess = reason => {
      context.registry.reason = id => id === "act" ? reason : null;
      return panel.update(context);
    };
  };
}

test("sensitive input", async t => {
  const check = await fixture(t, setup);
  await check("an empty password is a default", async page => {
    await page.evaluate(() => build());
    const button = page.locator("button[data-command=actDirect]");
    assert.ok(await button.isEnabled());
    assert.deepEqual(await page.evaluate(() => {
      const {from, why} = document.querySelector("[data-family=actDirect] input").dataset;
      return [from, why];
    }), ["default", "may be empty"]);
    await button.press("Enter");
    assert.deepEqual(await page.evaluate(() => sent[0].request), {password: ""});
    assert.equal(await page.evaluate(() => context.requests.actDirect), undefined);
  });
  for (const placed of [false, true]) {
    await check("offer fields and caret" + (placed ? " in a row" : ""), async page => {
      await page.evaluate(placed => build(placed), placed);
      const field = page.locator((placed ? ".ws-row" : "[data-family=act]") + " [data-field=password]");
      const tick = page.locator((placed ? ".ws-row" : "[data-family=act]") + " [data-field=active]");
      assert.equal(await field.isVisible(), false);
      await page.evaluate(() => draw(second));
      assert.ok(await tick.isVisible());
      await tick.check();
      await field.fill("working");
      await field.evaluate(el => el.setSelectionRange(2, 5));
      await page.evaluate(() => {
        for (let i = 0; i < 10; i++) draw(second);
        draw(second, {expires: 0.01});
      });
      await page.clock.runFor(50);
      assert.deepEqual(await field.evaluate(el => [document.activeElement === el, el.selectionStart, el.selectionEnd, el.value]),
        [true, 2, 5, "working"]);
      await field.fill("x".repeat(21));
      assert.equal(await field.getAttribute("aria-invalid"), "true");
      await page.evaluate(() => draw({...second, blocked: "Busy"}));
      assert.equal(await field.isVisible(), false);
      assert.equal(await tick.isVisible(), false);
      assert.equal(await page.evaluate(() => document.activeElement.dataset.result), "act");
      if (placed) assert.equal(await page.locator(".ws-row").isVisible(), false);
      await page.evaluate(() => draw(second));
      assert.equal(await field.inputValue(), "");
      assert.notEqual(await field.getAttribute("aria-invalid"), "true");
      assert.equal(await tick.isChecked(), false);
      await page.evaluate(() => draw({...second, $offer: "actLab", grade: "lab-only"}));
      await field.fill("again");
      await page.evaluate(() => draw(second));
      await page.evaluate(() => setAccess("Viewer"));
      assert.equal(await field.isVisible(), false);
      await page.evaluate(() => setAccess(null));
      assert.equal(await field.inputValue(), "");
      await page.evaluate(() => draw(null));
      assert.equal(await field.isVisible(), false);
    });
  }
  await check("the shell stamp and the panel keep no typed value", async page => {
    const marker = await page.evaluate(() => {
      build();
      const text = crypto.randomUUID().replaceAll("-", "").slice(0, 20);
      const password = document.querySelector("[data-family=actDirect] input");
      const control = "public sample";
      localStorage.setItem("sample", control);
      sessionStorage.setItem("sample", control);
      context.send = (id, request) => {
        window.lengthSent = request.password.length;
        return {state: "done", result: control};
      };
      password.value = text;
      password.dispatchEvent(new Event("input"));
      document.querySelector("[data-command=actDirect]").click();
      return text;
    });
    assert.equal(await page.evaluate(() => lengthSent), 20);
    const words = await page.evaluate(() => {
      document.querySelector("details").open = true;
      document.querySelector("details").dispatchEvent(new Event("toggle"));
      return [host.outerHTML, JSON.stringify(localStorage), JSON.stringify(sessionStorage)];
    });
    for (const text of words) {
      assert.ok(text.includes("public sample"));
      assert.ok(!text.includes(marker));
    }
    const strings = await heap(page);
    assert.ok(strings.includes("public sample"));
    assert.ok(!strings.some(text => text.includes(marker)));
    for (const [id, name] of [["actDirect", "password"], ["line", "line"]]) {
      const sent = await page.evaluate(([id, name]) => stamp(id, {[name]: "sent sample"}), [id, name]);
      assert.equal(sent.values[name], "");
      assert.deepEqual(JSON.parse(sent.request), [""]);
    }
  });
});
