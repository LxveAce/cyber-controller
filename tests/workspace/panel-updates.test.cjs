"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");

function fixture() {
  const field = (name, type, shown = {}) => ({name, of: {type, shown}});
  const row = {type: "record", fields: [
    field("name", "string"), field("open", "offer"), field("run", "run", {label: "Background task"}),
    field("level", "number", {view: "level", width: 36})
  ]};
  const result = {type: "record", fields: [
    {name: "items", of: {type: "paged", of: row, shown: {label: "Items"}}},
    {name: "alerts", of: {type: "list", of: {type: "string"}, shown: {label: "Alerts"}}},
    {name: "ports", of: {type: "list", of: {type: "integer"}, shown: {label: "Ports"}}}
  ]};
  const commands = [
    {id: "read", family: "read", load: "press", result, request: [
      {name: "sift", type: "sift"}, {name: "detail", type: "key", nullable: true, hidden: true},
      {name: "boards", type: "list", of: {type: "board"}}
    ]},
    {id: "stop", family: "stop", load: "press", request: [], result: {type: "string"}}
  ];
  const host = document.querySelector("main");
  window.sent = [];
  window.alive = 0;
  window.released = 0;
  CCPanel.view("level", (node, api) => {
    const output = api.el("output");
    node.append(output, api.el("input"), api.el("button", {title: "Adjust"}));
    alive++;
    api.release(() => released++);
    return {update(value) {
      if (value == null) throw new Error("Missing level");
      output.textContent = value;
    }, destroy() { alive--; }};
  });
  window.rows = Array.from({length: 100}, (_, i) => ({id: "r" + i, name: "Row " + i, level: i}));
  window.answer = (rows, total = rows.length) => ({state: "done", result: {
    items: {rows, total}, alerts: [], ports: [80, 443]
  }});
  const context = {
    requests: {}, revision: 1, live: {state: () => ({boards: [{port: "Sample"}]})},
    registry: {commands: commands.map(({id}) => ({id, confirmation: "none",
      dangerClass: [id === "read" ? "READ" : "STOP"]}))},
    send(id, request) {
      sent.push({id, request});
      return id === "stop" ? {state: "done", result: "Stopped"} : window.next;
    },
    onOutcome(take, stamp) {
      window.reply = (outcome, detail = null) => take({command: "read", outcome,
        stamp: stamp("read", {detail, boards: []})});
      return () => {};
    }
  };
  window.panel = CCPanel.mounter({panels: [{name: "example", commands}]}, "example", "example")(host, context);
  window.refresh = () => panel.update(context);
  window.requests = context.requests;
  window.show = (data, detail) => reply(answer(data), detail);
  window.port = () => document.querySelector(".ct-scroll");
  window.first = () => document.querySelector("tbody td")?.textContent;
  window.head = () => document.querySelector("th button");
}

test("replies to a described panel", async t => {
  let chromium;
  try { ({chromium} = require("playwright-core")); }
  catch { return t.skip("Playwright unavailable"); }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    ignoreDefaultArgs: ["--hide-scrollbars"], args: ["--disable-background-networking"]});
  t.after(() => browser.close());
  const kit = file => path.resolve(__dirname, "../../src/ui/web/workspace/kit", file);
  const check = (name, run) => t.test(name, async t => {
    const page = await browser.newPage();
    t.after(() => page.close());
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(5000);
    await page.setContent('<main id="workspace" data-workspace style="display:block;--ws-row-height:22px;--ws-font-data:monospace"></main>');
    for (const file of ["table.css", "frame.css"]) await page.addStyleTag({path: kit(file)});
    for (const file of ["tickets.js", "panel.js", "table.js"]) await page.addScriptTag({path: kit(file)});
    await page.clock.install({time: 100000});
    await page.clock.pauseAt(101000);
    await page.evaluate(fixture);
    await run(page);
    assert.deepEqual(errors, []);
  });

  await check("a different detail keeps a visible selection in place", async page => {
    const result = await page.evaluate(() => {
      show(rows);
      port().scrollTop = 660;
      const open = {$offer: "read", grade: "", fixed: {detail: "r40"}, select: true};
      const selected = rows.map(row => row.id === "r40" ? {...row, open: {...open, current: true}} : row);
      show(selected, "r40");
      const afterOpen = port().scrollTop;
      show(rows, null);
      return [afterOpen, port().scrollTop];
    });
    assert.deepEqual(result, [660, 660]);
  });

  await check("opening a row twice at one spot sends the same id", async page => {
    await page.evaluate(() => {
      const list = rows.map(row => ({...row, open: {
        $offer: "read", grade: "", fixed: {detail: row.id}, label: "Open", select: true
      }}));
      show(list);
      port().scrollTop = 660;
      port().dispatchEvent(new Event("scroll"));
      window.next = answer(list.map(row => row.id === "r40"
        ? {...row, open: {...row.open, current: true}} : row));
    });
    const button = page.locator("tr[data-path='read.items.r40'] button[data-offer]");
    const {x, y, width, height} = await button.boundingBox();
    for (let i = 0; i < 2; i++) {
      await page.mouse.click(x + width / 2, y + height / 2);
      await page.clock.runFor(20);
      assert.equal(await page.evaluate(() => port().scrollTop), 660);
    }
    assert.deepEqual(await page.evaluate(() => sent.map(event => event.request.detail)), ["r40", "r40"]);
  });

  await check("a refused filter reports how many rows it could search", async page => {
    await page.evaluate(() => {
      reply(answer(rows.slice(0, 5), 100));
      window.next = {state: "refused", reason: "Try later."};
    });
    await page.locator("input[type=search]").fill("Row 3");
    await page.clock.runFor(301);
    assert.equal(await page.locator("table").getAttribute("aria-busy"), null);
    assert.match(await page.locator(".ct-line").innerText(), /Showing 1 of 100.*reach the 5 rows held/);
    assert.equal(await page.evaluate(() => first()), "Row 3");
  });

  for (const state of ["refused", "lost", "unknown"]) {
    await check(state + " reads order only the rows held", async page => {
      await page.evaluate(() => { reply(answer(rows.slice(0, 5).reverse(), 100)); });
      await page.evaluate(state => { window.next = {state, reason: "Try later."}; head().click(); }, state);
      assert.equal(await page.locator("table").getAttribute("aria-busy"), null);
      assert.equal(await page.evaluate(() => first()), "Row 0");
      assert.match(await page.locator(".ct-line").innerText(), /reach the 5 rows held/);
      assert.match(await page.locator(".cc-table .ws-warning").innerText(),
        state === "refused" ? /Try later/ : state === "unknown" ? /unknown/i : /again/i);
      await page.evaluate(() => show(rows));
      assert.equal(await page.locator(".cc-table .ws-warning").count(), 0);
    });
  }

  await check("only the latest read can end the table's busy state", async page => {
    await page.evaluate(() => {
      reply(answer(rows.slice(0, 5), 100));
      window.next = new Promise(resolve => window.late = resolve);
      head().click();
      window.next = new Promise(resolve => window.latest = resolve);
      head().click();
      late({state: "lost"});
    });
    assert.equal(await page.locator("table").getAttribute("aria-busy"), "true");
    await page.evaluate(() => latest({state: "refused", reason: "Busy."}));
    assert.equal(await page.locator("table").getAttribute("aria-busy"), null);
    assert.equal(await page.evaluate(() => first()), "Row 4");
  });

  await check("a run leaves room to click Stop and read the grade", async page => {
    await page.evaluate(() => show([{...rows[0],
      open: {$offer: "read", fixed: {}, grade: "lab-only", label: "Inspect contents"},
      run: {state: "Running", stop: {$offer: "stop", label: "Stop task", grade: "", fixed: {}}}
    }]));
    const stop = page.locator(".ws-run button");
    assert.ok(await stop.evaluate(button => {
      const rect = button.getBoundingClientRect();
      return document.elementFromPoint(rect.right - 2, rect.top + rect.height / 2) === button;
    }));
    await stop.click();
    assert.equal(await page.evaluate(() => sent[0].id), "stop");
    const offer = page.locator("td > button");
    assert.equal(await offer.getAttribute("title"), "Inspect contents · lab only");
    assert.ok(await offer.evaluate(el => el.clientWidth >= el.scrollWidth));
  });

  await check("a late lost read cannot replace the reply waiting for release", async page => {
    await page.evaluate(() => {
      show([rows[0]]);
      head().dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}));
      show([rows[1]]);
      reply({state: "lost"});
      window.dispatchEvent(new PointerEvent("pointerup"));
    });
    assert.equal(await page.evaluate(() => first()), "Row 0");
    await page.clock.runFor(1);
    assert.equal(await page.evaluate(() => first()), "Row 1");
  });

  await check("filtering away the hovered row releases its hold", async page => {
    await page.evaluate(() => show(rows));
    await page.locator("tbody tr").nth(5).hover();
    await page.locator("input[type=search]").fill("Row 99");
    await page.mouse.move(1, 1);
    await page.clock.runFor(350);
    await page.evaluate(() => show([{...rows[9], name: "Row 999"}, rows[99]]));
    assert.equal(await page.evaluate(() => first()), "Row 999");
    assert.equal(await page.locator(".ct-gone").count(), 0);
  });

  await check("a view releases a failed drawing and can show the next value", async page => {
    await page.evaluate(() => {
      show([rows[1]]);
      show([{...rows[1], level: null}]);
    });
    assert.match(await page.locator("td.ws-warning, td .ws-warning").innerText(), /failed/);
    await page.evaluate(() => show([{...rows[1], level: 2}]));
    assert.equal(await page.locator("tbody td").last().textContent(), "2");
    assert.deepEqual(await page.evaluate(() => [alive, released]), [1, 1]);
  });

  await check("empty and numeric lists name their contents", async page => {
    await page.evaluate(() => show([]));
    const result = await page.locator("[data-result=read]").innerText();
    assert.match(result, /Alerts\s+None\./);
    assert.match(result, /Ports\s+80/);
  });

  await check("a horizontal scrollbar leaves the last row in reach after a reply", async page => {
    const [bar, before, after] = await page.evaluate(() => {
      show(rows);
      const el = port();
      el.style.width = "140px";
      el.scrollTop = el.scrollHeight;
      const top = el.scrollTop;
      show(rows);
      return [el.offsetHeight - el.clientHeight, top, el.scrollTop];
    });
    assert.ok(bar > 0);
    assert.equal(after, before);
  });

  await check("the focused row's visible successor stays where it is", async page => {
    await page.evaluate(() => show(rows));
    await page.locator("tbody tr").nth(5).locator("td").first().click();
    await page.mouse.move(1, 1);
    await page.clock.runFor(350);
    await page.evaluate(() => show(rows.filter(row => row.id !== "r5")));
    await page.clock.runFor(350);
    assert.deepEqual(await page.evaluate(() => [document.activeElement.dataset.path, port().scrollTop]),
      ["read.items.r6", 0]);
  });

  await check("activity extends the hold and ten quiet seconds end it", async page => {
    await page.evaluate(() => show(rows));
    await page.locator("tbody tr").first().hover();
    await page.evaluate(() => show(rows.slice(1)));
    await page.clock.fastForward(9000);
    await page.locator("tbody").dispatchEvent("wheel");
    await page.clock.fastForward(9999);
    assert.equal(await page.evaluate(() => first()), "Row 0");
    await page.clock.runFor(1);
    assert.equal(await page.evaluate(() => first()), "Row 1");
    await page.evaluate(() => show(rows.slice(2)));
    assert.equal(await page.evaluate(() => first()), "Row 2");
  });

  await check("an absent table clears its filter for the next request", async page => {
    await page.evaluate(() => show(rows));
    await page.locator("input[type=search]").fill("Row 9");
    assert.equal(await page.evaluate(() => requests.read.sift.find), "Row 9");
    await page.evaluate(() => {
      const empty = answer([]);
      empty.result.items = null;
      reply(empty);
      show(rows);
    });
    assert.equal(await page.evaluate(() => requests.read.sift), null);
  });

  await check("closing a held table cannot mount its views again", async page => {
    await page.evaluate(() => show(rows));
    await page.locator("tbody tr").first().focus();
    await page.keyboard.press("ArrowDown");
    await page.evaluate(() => { show(rows.slice(1)); panel.unmount(); });
    await page.clock.runFor(500);
    assert.equal(await page.evaluate(() => alive), 0);
  });

  await check("an unchanged board list keeps the focused checkbox", async page => {
    const box = page.locator("input[type=checkbox]");
    await box.check();
    await page.evaluate(() => refresh());
    assert.ok(await box.evaluate(node => node.checked && document.activeElement === node));
  });

  await check("a view keeps its editing keys", async page => {
    await page.evaluate(() => show(rows));
    const input = page.locator("tbody input").first();
    await input.fill("abc");
    for (const key of ["ArrowLeft", "X", "Home", "Y"]) await page.keyboard.press(key);
    assert.equal(await input.inputValue(), "YabXc");
  });

  await check("a returning row restores a view's own button", async page => {
    await page.evaluate(() => show(rows));
    const button = page.locator("tbody button").first();
    await button.hover();
    await page.evaluate(() => show(rows.slice(1)));
    assert.ok(await button.isDisabled());
    await page.evaluate(() => show(rows));
    assert.deepEqual(await button.evaluate(el => [el.disabled, el.title]), [false, "Adjust"]);
  });
});
