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

test("activations with and without a pointer", async t => {
  const check = await fixture(t, setup);
  for (const detail of [0, 1]) {
    await check("activation without a preceding press, detail " + detail, async page => {
      const actual = await page.evaluate(detail => {
        for (const id of ["act", "actSet", "actEdit", "stop"]) {
          const node = host.querySelector("button:not(:disabled)[data-command=" + id + "]");
          if (detail) node.dispatchEvent(new MouseEvent("click", {detail, bubbles: true}));
          else node.click();
        }
        return sent;
      }, detail);
      assert.deepEqual(actual, [{id: "act", request: {}}, {id: "actSet", request: {key: "A"}},
        {id: "actEdit", request: {key: "item"}}, {id: "stop", request: {key: "first"}}]);
    });
  }
  await check("a click alone cannot use an out-of-date row", async page => {
    await page.evaluate(() => {
      host.dispatchEvent(new PointerEvent("pointerdown", {pointerId: 8}));
      draw("next");
      const button = host.querySelector("[data-command=actSet][data-offer]");
      button.click();
      button.dispatchEvent(new MouseEvent("click", {detail: 1, bubbles: true}));
    });
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.match(await page.locator(".cc-table [role=status]").innerText(), /row changed/);
  });
  await check("an independent STOP cannot consume a held press", async page => {
    await page.evaluate(() => {
      const button = host.querySelector("[data-command=act]");
      button.dispatchEvent(new PointerEvent("pointerdown", {pointerId: 7, bubbles: true}));
      cancel();
      host.querySelector(".ct-runs button").dispatchEvent(new MouseEvent("click", {detail: 1, bubbles: true}));
      button.dispatchEvent(new PointerEvent("click", {pointerId: 7, detail: 1, bubbles: true}));
    });
    assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {key: "first"}}]);
    assert.match(await page.locator("p[data-family=act]").innerText(), /Cancelled/);
  });
  await check("a queued reply cannot erase the reason a press was refused", async page => {
    const button = page.locator("button[data-command=act]");
    await button.hover();
    await page.mouse.down();
    await page.evaluate(() => {
      answer("act", {state: "done", result: "previous"});
      cancel();
    });
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.match(await page.locator("p[data-family=act]").innerText(), /Cancelled/);
  });
  await check("a changed standing control explains the refusal", async page => {
    await page.evaluate(() => {
      const node = host.querySelector("button[data-command=act]");
      node.dispatchEvent(new PointerEvent("pointerdown", {pointerId: 8, bubbles: true}));
      node.dataset.command = "actEdit";
      node.dispatchEvent(new PointerEvent("click", {pointerId: 8, detail: 1, bubbles: true}));
    });
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.match(await page.locator("p[data-family=act]").innerText(), /[Nn]ot.*sent/);
  });
});

test("the gap between a lift and its click", async t => {
  const check = await fixture(t, () => {
    const key = {name: "key", type: "key", hidden: true};
    mount([command("read", [], record(field("edit", "offer"))), command("actEdit", [key]), command("stop")]);
    window.draw = key => show({edit: offer("actEdit", {key}, key)});
    draw("first");
    const button = host.querySelector("[data-offer]");
    window.pointer = (type, target = button, pointerId = 7) =>
      target.dispatchEvent(new PointerEvent(type, {pointerId, detail: type === "click" ? 1 : 0, bubbles: true}));
  });
  const label = page => page.locator("[data-offer]").innerText();
  for (const end of ["timeout", "cancel", "outside", "next down", "click"]) {
    await check("redraw after " + end, async page => {
      await page.evaluate(() => { pointer("pointerdown"); draw("second"); });
      assert.match(await label(page), /^first/);
      if (end === "cancel") await page.evaluate(() => pointer("pointercancel"));
      else if (end === "outside") await page.evaluate(() => pointer("pointerup", document.body));
      else {
        await page.evaluate(() => pointer("pointerup"));
        await page.clock.runFor(999);
        assert.match(await label(page), /^first/);
        if (end === "next down") await page.evaluate(() => pointer("pointerdown", document.body, 8));
        else if (end === "timeout") await page.clock.runFor(1);
        else await page.evaluate(() => pointer("click"));
      }
      assert.match(await label(page), /^second/);
      assert.deepEqual(await page.evaluate(() => sent), end === "click" ? [{id: "actEdit", request: {key: "first"}}] : []);
    });
  }
  await check("a standing STOP takes a click alone", async page => {
    const sent = await page.evaluate(() => {
      const stop = host.querySelector("[data-command=stop]");
      pointer("click", stop);
      stop.click();
      return window.sent;
    });
    assert.deepEqual(sent, [{id: "stop", request: {}}, {id: "stop", request: {}}]);
  });
});
