"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const key = {name: "key", type: "key", hidden: true};
  const row = record(field("name", "string"), field("open", "offer"), field("set", "offer"), field("job", "run"));
  const result = record(field("edit", "offer"), {name: "rows", of: {type: "list", of: row}});
  mount([command("read", [], result), command("open", [key]), command("act"), command("actSet", [key]),
    command("actEdit", [key]), command("stop", [key])]);
  window.draw = (job = "first") => show({edit: offer("actEdit", {key: "item"}), rows: [
    {id: "A", name: "Alpha", open: {...offer("open", {key: "A"}), select: true}, set: offer("actSet", {key: "A"}),
      job: {$run: job, state: "Running", stop: offer("stop", {key: job})}}
  ]});
  draw();
  window.cancel = () => document.dispatchEvent(new CustomEvent("cancelConfirmation"));
}

test("STOP ALL between press and release", async t => {
  const check = await fixture(t, setup);
  const cancel = page => page.evaluate(() => cancel());
  const requests = page => page.evaluate(() => sent.splice(0));
  async function cancelled(page) {
    await page.clock.runFor(10);
    assert.deepEqual(await requests(page), []);
    assert.ok(await page.getByText("Not sent. Cancelled.", {exact: true}).isVisible());
    const stop = page.locator(".ct-runs button");
    await stop.focus();
    await page.keyboard.down("Space");
    await cancel(page);
    await page.keyboard.up("Space");
    assert.deepEqual(await requests(page), [{id: "stop", request: {key: "first"}}]);
  }
  for (const [id, request] of [["act", {}], ["actEdit", {key: "item"}], ["actSet", {key: "A"}]]) {
    for (const input of ["mouse", "Space", "Enter"]) {
      await check(id + " " + input, async page => {
        const button = page.locator("button[data-command=" + id + "]");
        if (input === "mouse") {
          await button.hover();
          await page.mouse.down();
          await cancel(page);
          await page.mouse.up();
        } else {
          await button.focus();
          await page.keyboard.down(input);
          await cancel(page);
          await page.keyboard.down(input);
          await page.keyboard.up(input);
        }
        await cancelled(page);
        if (input === "mouse") await button.click();
        else await button.press(input);
        assert.deepEqual(await requests(page), [{id, request}]);
      });
    }
  }
  for (const when of ["first click", "between clicks", "second click", "row Enter"]) {
    await check(when, async page => {
      const name = page.locator("tbody td").first();
      if (when === "row Enter") {
        await page.locator("tbody tr").first().focus();
        await page.keyboard.down("Enter");
        await cancel(page);
        await page.keyboard.up("Enter");
      } else {
        await name.hover();
        await page.mouse.down();
        if (when === "first click") await cancel(page);
        await page.mouse.up();
        await page.clock.runFor(2);
        if (when === "between clicks") await cancel(page);
        await page.mouse.down({clickCount: 2});
        if (when === "second click") await cancel(page);
        await page.mouse.up({clickCount: 2});
      }
      await cancelled(page);
      await name.dblclick();
      assert.deepEqual(await requests(page), [{id: "open", request: {key: "A"}}]);
    });
  }
  await check("a fresh pointer cannot renew a held key on the same button", async page => {
    const button = page.locator("button[data-command=act]");
    await button.focus();
    await page.keyboard.down("Space");
    await cancel(page);
    await button.click();
    await page.keyboard.up("Space");
    assert.deepEqual(await requests(page), [{id: "act", request: {}}]);
    assert.ok(await page.getByText("Not sent. Cancelled.", {exact: true}).isVisible());
  });
  await check("a stop just before dispatch still cancels the press", async page => {
    const button = page.locator("button[data-command=actSet]");
    await button.evaluate(node => node.addEventListener("click", cancel, {capture: true, once: true}));
    await button.press("Enter");
    await cancelled(page);
    await button.press("Enter");
    assert.deepEqual(await requests(page), [{id: "actSet", request: {key: "A"}}]);
  });
  await check("a replacement job still invalidates a held stop", async page => {
    await page.locator(".ct-runs button").focus();
    await page.keyboard.down("Enter");
    await page.evaluate(() => { cancel(); draw("next"); });
    await page.keyboard.up("Enter");
    assert.deepEqual(await requests(page), []);
    assert.match(await page.locator(".cc-table [role=status]").innerText(), /row changed/);
    await page.locator(".ct-runs button").press("Enter");
    assert.deepEqual(await requests(page), [{id: "stop", request: {key: "next"}}]);
  });
});
