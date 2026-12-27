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
      await page.evaluate(() => panel.update(context));
      assert.ok(await field.isVisible(), "a dimmed offer still needs its password");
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

function onceSetup() {
  const result = record(field("code", "once", {label: "New code"}), field("note", "string"));
  mount([command("actCode", [], result), command("read"), command("actNext")],
    [{text: values => values.actCode?.code}]);
  window.issue = () => {
    const code = crypto.randomUUID().replaceAll("-", "") + "ab";
    window.reply = Object.freeze({state: "done", result: {code, note: "Public note"}});
    answer("actCode", reply);
    return code;
  };
  window.change = async changed => {
    context.registry.revision = (context.registry.revision || 1) + 1;
    const fresh = JSON.parse(JSON.stringify(description));
    if (changed) fresh.panels[0].note = "New description";
    context.describe = () => fresh;
    await panel.update(context);
  };
}

test("a one-time result", async t => {
  const check = await fixture(t, onceSetup);
  for (const action of ["Hide", "next action", "unmount", "pagehide", "rebuild"]) {
    await check("drop on " + action, async page => {
      const value = await page.evaluate(() => issue());
      assert.equal(await page.evaluate(() => reply.result.code), "[34 characters]");
      await page.evaluate(async () => {
        answer("read", {state: "done", result: "Other"});
        answer("actNext", {state: "refused", reason: "Try again."});
        await change(false);
        context.registry.reason = () => "Viewer";
        await panel.update(context);
        document.querySelector("details").open = true;
        document.querySelector("details").dispatchEvent(new Event("toggle"));
      });
      assert.equal(await page.locator("code").textContent(), value);
      assert.equal(await page.locator("code").evaluate(el => !!el.closest("[aria-live], [role=status], output")), false);
      assert.equal(await page.evaluate(value => host.outerHTML.split(value).length, value), 2);
      assert.match(await page.locator(".ws-raw").innerText(), /\[34 characters\]/);
      await page.evaluate(async action => {
        window.previous = document.querySelector("code");
        if (action === "Hide") Array.from(host.querySelectorAll("button")).find(b => b.textContent === "Hide").click();
        if (action === "next action") answer("actNext", {state: "done", result: "Done"});
        if (action === "unmount") panel.unmount();
        if (action === "pagehide") dispatchEvent(new Event("pagehide"));
        if (action === "rebuild") await change(true);
      }, action);
      assert.equal(await page.evaluate(() => previous.textContent), "");
      assert.equal(await page.locator("code").count(), 0);
      assert.ok(!(await heap(page)).some(text => text.includes(value)));
    });
  }
  await check("mask a shared reply before waiting for the pointer", async page => {
    const value = await page.evaluate(() => {
      const other = {name: "other", commands: [command("other")]};
      const target = document.createElement("div");
      host.after(target);
      const second = CCPanel.mounter({panels: [other]}, "sample", "other")(target,
        {...context, onOutcome(listener) { window.listen = listener; return () => {}; }});
      host.dispatchEvent(new PointerEvent("pointerdown"));
      const value = issue();
      listen({command: "actCode", outcome: reply});
      window.seen = reply.result.code;
      second.unmount();
      return value;
    });
    assert.equal(await page.evaluate(() => seen), "[34 characters]");
    assert.ok(!(await page.locator("main").innerHTML()).includes(value));
    await page.evaluate(() => dispatchEvent(new PointerEvent("pointerup")));
    await page.clock.runFor(10);
    assert.equal(await page.locator("code").textContent(), value);
  });
  for (const action of ["unmount", "pagehide", "rebuild"]) {
    await check("a late reply after " + action, async page => {
      await page.evaluate(async action => {
        context.send = () => new Promise(resolve => window.finish = resolve);
        host.querySelector("[data-command=actCode]").click();
        if (action === "unmount") panel.unmount();
        if (action === "pagehide") dispatchEvent(new Event("pagehide"));
        if (action === "rebuild") await change(true);
        window.late = Object.freeze({state: "done", result: {code: "sample", note: "Public note"}});
        finish(late);
      }, action);
      assert.equal(await page.evaluate(() => late.result.code), "[6 characters]");
      assert.equal(await page.locator("code").count(), 0);
    });
  }
  for (const mode of ["allow", "missing", "refuse"]) {
    await check("clipboard " + mode, async page => {
      const value = await page.evaluate(mode => {
        Object.defineProperty(navigator, "clipboard", {value: mode === "missing" ? null : {
          async writeText(text) {
            if (mode === "refuse") throw new Error("Denied");
            window.copied = text;
          }
        }});
        return issue();
      }, mode);
      const button = page.getByRole("button", {name: "Copy", exact: true});
      assert.equal(await button.count(), 1);
      await button.press("Enter");
      if (mode === "allow") {
        assert.equal(await page.evaluate(() => window.copied), value);
        assert.ok((await page.locator("main").innerText()).includes(
          "Copied. Other programs can read the clipboard. Clear it when you have written it down."));
      } else {
        assert.equal(await page.evaluate(() => getSelection().toString()), value);
        assert.match(await page.locator("main").innerText(), /Select the text and press Ctrl\+C\./);
      }
    });
  }
  await check("keep a one-time action out of shell request slots", async page => {
    assert.equal(await page.evaluate(() => CCPanel.hint("actCode")), "Use the Sample panel to send this.");
    assert.equal(await page.evaluate(() => context.requests.actCode), undefined);
    assert.deepEqual(await page.evaluate(() => context.requests.actNext), {});
  });
});

test("menu, palette and shortcut defer to the panel", async t => {
  const {open} = require("./panel-page.cjs");
  const {page, invokes} = await open(t, {describe(data) {
    for (const panel of data.panels) for (const cmd of panel.commands)
      if (cmd.id === "specimen.note") cmd.result.fields[0].of.type = "once";
    return data;
  }});
  await page.locator("[data-family='specimen.note'] [data-field=note]").fill("sample");
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Operate", "Broadcast", "Specimen"])
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  const row = page.getByRole("menu").getByRole("menuitem", {name: /^Note\b/});
  assert.equal(await row.getAttribute("aria-disabled"), "true");
  assert.match(await row.textContent(), /Use the Specimen panel to send this/);
  await page.keyboard.press("Escape");
  await page.locator("body").press("Control+K");
  const box = page.getByRole("combobox", {name: "Find a page or command"});
  await box.fill("Note");
  assert.match(await page.getByRole("option", {name: /^Note\b/}).textContent(), /Use the Specimen panel/);
  await box.press("Enter");
  await page.keyboard.press("Escape");
  await page.locator("dialog[open]").waitFor({state: "detached"});
  await page.evaluate(() => document.activeElement?.blur());
  await page.locator("body").press("Control+G");
  await page.locator("button[data-command='specimen.note']:focus").waitFor({timeout: 4000});
  assert.equal(await page.evaluate(() => document.activeElement.dataset.command), "specimen.note");
  assert.equal(invokes.filter(item => item.id === "specimen.note").length, 0);
});

test("Hide gives focus to the next panel control", async t => {
  const check = await fixture(t, onceSetup);
  await check("keyboard dismissal", async page => {
    await page.evaluate(() => issue());
    await page.getByRole("button", {name: "Hide"}).press("Enter");
    assert.equal(await page.evaluate(() => document.activeElement.dataset.command), "read");
  });
});

test("STOP ALL closes review without discarding a code or draft", async t => {
  const {page, invokes} = await require("./panel-page.cjs").open(t);
  const dialog = page.locator("dialog[open]");
  await page.evaluate(() => {
    const place = document.createElement("div");
    document.querySelector("main").prepend(place);
    const action = {id: "issue", family: "issue", load: "press", request: [],
      result: {type: "record", fields: [{name: "code", of: {type: "once"}}]}};
    CCPanel.mounter({panels: [{name: "sample", commands: [action]}]}, "extra", "sample")(place, {
      revision: 1, registry: {commands: [{id: "issue", label: "Issue", dangerClass: ["WRITES"]}]},
      requests: {}, send: () => ({state: "done", result: {code: "sample"}})
    });
    place.querySelector("button").click();
  });
  const code = page.locator(".ws-once code");
  assert.equal(await code.textContent(), "sample");
  const field = page.locator('[data-family="specimen.secret"] input');
  await field.fill("test value");
  const opener = page.locator('button[data-command="specimen.secret"]');
  await opener.click();
  await dialog.locator(".emergency").click();
  await dialog.waitFor({state: "hidden"});
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const focus = await opener.evaluate(el => document.activeElement === el || document.activeElement.dataset.result === el.dataset.command);
  assert.ok(!invokes.some(x => x.id === "specimen.secret" && x.decision));
  await field.fill("new draft");
  await page.locator("#stop-all").click();
  assert.equal(await field.inputValue(), "new draft");
  assert.equal(await code.textContent(), "sample");
  assert.ok(focus);
});
