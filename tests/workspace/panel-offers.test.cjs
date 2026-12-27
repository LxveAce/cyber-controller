"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const row = record(field("name", "string"), field("act", "offer"));
  mount([command("read", [{name: "text", type: "text", nullable: true}], {type: "list", of: row}),
    command("act", [{name: "key", type: "key", hidden: true, missing: "Pick one."}])]);
  window.change = how => show([{id: "a", name: "Name",
    act: how === "removed" ? null : {...offer("act", {key: "a"}), blocked: how === "blocked" ? "Busy" : ""}}],
    how === "dimmed" ? {expires: 0.01} : {});
  change();
  window.button = document.querySelector("td button");
  window.respond = () => new Promise(resolve => {
    const dialog = document.createElement("dialog");
    for (const label of ["Confirm", "Cancel"]) {
      const choice = document.createElement("button");
      choice.textContent = label;
      choice.onclick = () => dialog.close(label);
      dialog.append(choice);
    }
    dialog.onclose = () => {
      dialog.remove();
      window.finish = () => resolve(dialog.returnValue === "Confirm" ?
        {state: "done", result: "Saved"} : {state: "lost"});
    };
    document.body.append(dialog);
    dialog.showModal();
  });
}

test("offers and focus", async t => {
  const check = await fixture(t, setup);
  const focused = page => page.evaluate(() => document.activeElement.tagName);
  for (const how of ["blocked", "dimmed", "removed"]) {
    for (const review of ["", "Cancel", "Confirm"]) {
      await check(how + " " + review, async page => {
        await page.evaluate(review => { button.focus(); if (review) button.click(); }, review);
        await page.evaluate(how => change(how), how);
        await page.clock.runFor(30);
        if (review) {
          await page.getByText(review, {exact: true}).evaluate(el => el.click());
          await page.waitForFunction(() => !!window.finish, null, {polling: 10});
          await page.clock.runFor(50);
          assert.equal(await focused(page), "TR");
          await page.evaluate(() => { document.activeElement.blur(); finish(); });
        }
        assert.equal(await focused(page), "TR");
        await page.evaluate(() => change());
        assert.equal(await focused(page), "TR");
      });
    }
  }
  await check("no focus stolen", async page => {
    await page.evaluate(() => {
      document.querySelector("[data-field=text]").focus();
      change("blocked");
      change("removed");
    });
    assert.equal(await focused(page), "INPUT");
  });
});
