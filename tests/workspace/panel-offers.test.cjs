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

test("who can press", async t => {
  const check = await fixture(t, () => {
    const row = record(field("id", "string"), field("name", "string"),
      field("remove", "offer"), field("change", "offer"));
    const result = record(field("run", "offer"), field("other", "offer"),
      {name: "items", of: {type: "list", of: row}});
    const key = {name: "key", type: "key", hidden: true, missing: "Pick one."};
    window.build = parts => {
      mount([command("read", [], result), command("act", [key]), command("stop", [key]),
        command("visible", [{name: "value", type: "text", nullable: true}])], parts, ["missing"]);
      window.draw = (target = "missing") => show({run: offer("act", {key: "r"}, "Run"),
        other: offer(target), items: [{id: "first", name: "Row", remove: offer(target),
          change: offer("act", {key: "row"}, "Change")}]});
      draw();
    };
  });
  await check("required hidden fields have no standing control even for STOP", async page => {
    await page.evaluate(() => build());
    assert.deepEqual(await page.locator(".ws-controls button").allTextContents(), ["read", "visible"]);
    assert.equal(await page.evaluate(() => CCPanel.hint("act")), "Sample: Pick one.");
    await page.evaluate(() => CCPanel.focus("act"));
    assert.equal(await page.evaluate(() => document.activeElement.dataset.result), "act");
  });
  await check("absent offers leave no column or control", async page => {
    await page.evaluate(() => build());
    assert.deepEqual(await page.locator("th").allTextContents(), ["name", "change"]);
    assert.equal(await page.locator("[data-command=missing]").count(), 0);
    await page.evaluate(() => draw("other"));
    assert.equal(await page.locator("td button").first().getAttribute("title"), "This press belongs to another panel.");
    await page.evaluate(() => draw());
    assert.deepEqual(await page.locator("th").allTextContents(), ["name", "change"]);
  });
  await check("a row goes with its last command", async page => {
    await page.evaluate(() => build([{row: [{field: "visible.value"}, {press: "missing"}]},
      {row: [{press: "act"}, {press: "missing"}]}, {result: "missing"}]));
    assert.equal(await page.locator(".ws-warning:not(:empty)").count(), 0);
    assert.deepEqual(await page.locator(".ws-row").allTextContents(), ["act · WRITES + ERASES"]);
    assert.equal(await page.locator(".ws-row input").count(), 0);
  });
  await check("omit and placement leave one offer across replies", async page => {
    await page.evaluate(() => build([{omit: "visible"}, {omit: "act"}, {row: [{offer: "read.run"}]}]));
    assert.equal(await page.locator(".ws-controls [data-command=visible]").count(), 0);
    assert.equal(await page.locator("[data-offer='read.run']").count(), 1);
    const run = page.locator(".ws-row button");
    assert.equal(await run.textContent(), "Run · WRITES + ERASES");
    await run.focus();
    await page.evaluate(() => { for (let i = 0; i < 10; i++) draw(); });
    assert.ok(await run.evaluate(el => el === document.activeElement));
  });
  await check("access refreshes buttons in place and a row shows the outcome", async page => {
    await page.evaluate(() => build());
    const button = page.locator("td button").last();
    await button.focus();
    await page.evaluate(() => {
      context.registry.reason = id => id === "act" ? "Local access required." : null;
      return panel.update(context);
    });
    assert.equal(await button.getAttribute("title"), "Local access required.");
    assert.ok(await button.isDisabled());
    assert.equal(await page.evaluate(() => document.activeElement.tagName), "TR");
    await page.evaluate(() => { context.registry.reason = () => null; return panel.update(context); });
    await button.press("Enter");
    assert.equal(await page.locator(".cc-table [data-message]").textContent(), "Done.");
    assert.deepEqual(await page.evaluate(() => sent[0].request), {key: "row"});
  });
});

test("field problems", async t => {
  const check = await fixture(t, () => {
    mount([command("read", [{name: "name", type: "text", nullable: true, high: 3},
      {name: "size", type: "number", nullable: true},
      {name: "numbers", type: "list", of: {type: "integer"}}]),
      command("act", [{name: "pin", type: "secret", high: 3}])]);
  });
  for (const [name, value, reason] of [
    ["name", "a😀bc", "Use at most 3 characters. This has 4."],
    ["pin", "abcdef", "Use at most 3 characters."],
    ["numbers", "1,,3", "Enter numbers with commas between."],
    ["size", "1e", "Enter a number."]
  ]) {
    await check(name, async page => {
      const box = page.locator("[data-field=" + name + "]");
      await box.focus();
      if (name === "size") await page.keyboard.type(value);
      else await page.keyboard.insertText(value);
      if (name !== "size") assert.equal(await box.inputValue(), value);
      assert.equal(await box.getAttribute("aria-invalid"), "true");
      assert.equal(await box.evaluate(node => document.getElementById(node.getAttribute("aria-describedby")).textContent), reason);
      const id = name === "pin" ? "act" : "read";
      const button = page.locator("[data-command=" + id + "]");
      assert.ok(await button.isDisabled());
      assert.equal(await button.getAttribute("title"), reason);
      await box.fill("1");
      assert.ok(await button.isEnabled());
      assert.notEqual(await box.getAttribute("aria-invalid"), "true");
    });
  }
});

test("outcome and review fallback", async t => {
  const check = await fixture(t, setup);
  for (const state of ["done", "refused", "unknown"]) {
    await check("one live sentence on " + state, async page => {
      const counts = await page.evaluate(async state => {
        window.respond = () => ({state, result: "Saved", code: "invalid", reason: "Busy"});
        const live = [];
        const outcome = host.querySelector("p[data-family=act]");
        return new Promise(resolve => {
          const observer = new MutationObserver(entries => {
            for (const {target} of entries) if (target.closest?.('[aria-live=polite], [role=status], output'))
              live.push(target.textContent);
            if (host.querySelector(".cc-table [data-message]").textContent) {
              observer.disconnect();
              resolve([outcome.getAttribute("aria-live"), live.filter(text => text === outcome.textContent).length]);
            }
          });
          observer.observe(host, {childList: true, subtree: true});
          button.click();
        });
      }, state);
      assert.deepEqual(counts, ["polite", 1]);
    });
  }
  for (const choice of ["Confirm", "Cancel"]) {
    await check(choice + " when all rows disappear", async page => {
      await page.evaluate(() => { button.focus(); button.click(); show([]); });
      await page.getByText(choice, {exact: true}).click();
      await page.waitForFunction(() => !!window.finish, null, {polling: 10});
      await page.clock.runFor(30);
      assert.equal(await page.evaluate(() => document.activeElement.textContent), "None.");
      await page.evaluate(() => { document.activeElement.blur(); finish(); });
      assert.equal(await page.evaluate(() => document.activeElement.textContent), "None.");
    });
  }
});
