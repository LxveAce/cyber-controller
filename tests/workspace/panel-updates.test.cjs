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
    {id: "edit", family: "edit", load: "press",
      request: [{name: "detail", type: "key", hidden: true, missing: "Choose a row."}], result: {type: "string"}},
    {id: "stop", family: "stop", load: "press",
      request: [{name: "detail", type: "key", hidden: true, missing: "Choose a job."}], result: {type: "string"}}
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
  window.running = (name = "Alpha", job = "job1") => ({...rows[0], name,
    open: {$offer: "read", fixed: {detail: name}, label: "Details", grade: "", select: true},
    run: {$run: job, state: "Running", stop: {$offer: "stop", label: "STOP", grade: "",
      fixed: {detail: name + "/" + job}}}
  });
  window.answer = (rows, total = rows.length) => ({state: "done", result: {
    items: {rows, total}, alerts: [], ports: [80, 443]
  }});
  const context = {
    requests: {}, revision: 1, live: {state: () => ({boards: [{port: "Sample"}]})},
    registry: {commands: commands.map(({id}) => ({id, confirmation: "none",
      dangerClass: [id === "read" ? "READ" : id === "edit" ? "WRITES" : "STOP"]}))},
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
  const {chromium} = require("playwright-core");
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
    for (const file of ["tickets.js", "panel.js", "table.js", "routes.js"]) await page.addScriptTag({path: kit(file)});
    await page.clock.install({time: 100000});
    await page.clock.pauseAt(101000);
    await page.evaluate(fixture);
    await run(page);
    assert.deepEqual(errors, []);
  });

  const warning = "This row changed while you pressed. Nothing was sent. Press again.";
  const stop = ".ws-run button", details = "td > button[data-offer]";
  await check("a view with nothing to release closes without an error", async page => {
    const said = [];
    page.on("console", message => { if (message.type() === "error") said.push(message.text()); });
    const shown = await page.evaluate(() => {
      CCPanel.view("plain", node => ({update(value) { node.textContent = value; }}));
      const command = {id: "say", family: "say", load: "press", request: [], result: {type: "record",
        fields: [{name: "words", of: {type: "string", shown: {view: "plain"}}}]}};
      const host = document.body.appendChild(document.createElement("section"));
      let answered;
      const panel = CCPanel.mounter({panels: [{name: "plain", commands: [command]}]}, "example", "plain")(host, {
        requests: {}, revision: 1, live: {state: () => ({boards: []})},
        registry: {commands: [{id: "say", confirmation: "none", dangerClass: ["READ"]}]},
        onOutcome(take, stamp) {
          answered = () => take({command: "say", stamp: stamp("say", {}),
            outcome: {state: "done", result: {words: "Ready"}}});
          return () => {};
        }
      });
      answered();
      const text = host.textContent;
      panel.unmount();
      return text;
    });
    assert.match(shown, /Ready/);
    assert.deepEqual(said, []);
  });
  await check("a held row action expires on stop, and a held stop still goes", async page => {
    await page.evaluate(() => {
      show([{...running(), open: {$offer: "edit", label: "Edit", fixed: {detail: "Alpha"}}}]);
    });
    const edit = page.locator(details);
    await edit.focus();
    await page.keyboard.down("Space");
    await page.evaluate(() => document.dispatchEvent(new CustomEvent("cancelConfirmation")));
    await page.keyboard.up("Space");
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.ok(await page.getByText("Not sent. Cancelled.", {exact: true}).isVisible());
    await page.locator(stop).focus();
    await page.keyboard.down("Space");
    await page.evaluate(() => document.dispatchEvent(new CustomEvent("cancelConfirmation")));
    await page.keyboard.up("Space");
    assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {detail: "Alpha/job1"}}]);
    await edit.press("Enter");
    assert.equal(await page.evaluate(() => sent.at(-1).id), "edit");
  });
  for (const mode of ["sideways scroll", "320 pixels", "filter", "sort past viewport", "edit",
                      "failed read", "held order"]) {
    await check("STOP keeps its board and job after " + mode, async page => {
      await page.setViewportSize({width: mode === "320 pixels" || mode === "sideways scroll" ? 320 : 800, height: 800});
      await page.evaluate(mode => {
        const list = [running("Zulu", "job1"), ...rows.slice(1)];
        reply(answer(list, mode === "failed read" ? 500 : list.length));
        if (mode === "sideways scroll") {
          show(list.map(row => row.id === "r1" ? {...row, name: "W".repeat(48)} : row));
          port().scrollLeft = port().scrollWidth;
        }
        if (mode === "sort past viewport") head().click();
        if (mode === "edit") document.querySelector("input[type=checkbox]").click();
        if (mode === "failed read") { window.next = {state: "lost"}; head().click(); }
      }, mode);
      if (mode === "filter") await page.locator("input[type=search]").fill("Row 7");
      if (mode === "held order") {
        await page.locator("tbody td").first().hover();
        await page.evaluate(() => show([...rows.slice(1), running("Zulu", "job1")]));
        assert.match(await page.locator(".ct-line").innerText(), /order held/);
      }
      if (mode === "sideways scroll") assert.ok(await page.evaluate(() => port().scrollLeft > 0));
      const hit = await page.evaluate(selector => {
        const button = document.querySelector(selector);
        if (!button || button.disabled) return null;
        const rect = button.getBoundingClientRect();
        const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
        return document.elementFromPoint(x, y) === button ? {x, y} : null;
      }, stop);
      assert.ok(hit, "STOP reachable without scrolling");
      await page.mouse.click(hit.x, hit.y);
      assert.deepEqual(await page.evaluate(() => sent.filter(action => action.id === "stop")),
        [{id: "stop", request: {detail: "Zulu/job1"}}]);
      const strip = page.locator(".ct-stops");
      assert.equal(await strip.count(), 1);
      assert.match(await strip.innerText(), /Zulu.*job1/);
      assert.equal(await page.locator(".ct-scroll .ws-run button").count(), 0);
    });
  }

  await check("many live runs have a count and their own scroll area", async page => {
    await page.setViewportSize({width: 320, height: 600});
    await page.evaluate(() => show(rows.map((row, i) => ({...running(row.name, "job" + i), id: row.id}))));
    const strip = page.locator(".ct-stops");
    assert.equal(await strip.locator("button").count(), 100);
    assert.match(await strip.innerText(), /100 live runs/);
    assert.ok(await strip.locator(".ct-runs").evaluate(list => list.scrollHeight > list.clientHeight &&
      list.scrollWidth === list.clientWidth && !list.closest(".ct-scroll")));
    await strip.locator("button").last().click();
    assert.equal(await page.evaluate(() => sent[0].request.detail), "Row 99/job99");
  });

  for (const [name, selector, board, delay, key] of [
    ["STOP at the draw limit", stop, "Charlie", 2010],
    ["long STOP", stop, "Charlie", 2198],
    ["long Details", details, "Charlie", 2195],
    ["new job on the same board", stop, "Alpha", 2198],
    ["same Details offer, different job", details, "Alpha", 750],
    ["queued replacement", stop, "Charlie", 150],
    ["Space on STOP", stop, "Alpha", 2100, "Space"],
    ["Enter on Details", details, "Charlie", 100, "Enter"],
    ["Enter on the row", "tbody tr", "Alpha", 100, "Enter"]
  ]) {
    await check(name + " cannot act on a replacement", async page => {
      await page.evaluate(() => { show([running()]); window.next = answer(rows); });
      const target = page.locator(selector);
      if (key) { await target.focus(); await page.keyboard.down(key); }
      else { await target.hover(); await page.mouse.down(); }
      await page.evaluate(board => show([running(board, "job2")]), board);
      await page.clock.runFor(delay);
      if (key) await page.keyboard.up(key);
      else await page.mouse.up();
      await page.clock.runFor(1);
      assert.deepEqual(await page.evaluate(() => sent), []);
      assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
      await page.locator(stop).click();
      assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {detail: board + "/job2"}}]);
    });
  }

  for (const [name, selector] of [["STOP", stop], ["Details", details]]) {
    for (const replaced of [true, false]) {
      await check(name + " without a pointer ID " + (replaced ? "refuses a new job" : "still works"), async page => {
        await page.evaluate(() => {
          show([running()]);
          window.next = answer(rows);
          window.addEventListener("click", event => {
            event.stopImmediatePropagation();
            window.clicked = event.target.dataset.offer;
            event.target.dispatchEvent(new MouseEvent("click", {
              bubbles: true, cancelable: true, detail: event.detail
            }));
          }, {capture: true, once: true});
        });
        await page.locator(selector).hover();
        await page.mouse.down();
        if (replaced) {
          await page.evaluate(() => show([running("Alpha", "job2")]));
          await page.clock.runFor(2010);
          await page.locator(selector).hover();
        }
        await page.mouse.up();
        assert.ok(await page.evaluate(() => window.clicked));
        const requests = await page.evaluate(() => sent.map(({id, request}) => [id, request.detail]));
        if (replaced) {
          assert.deepEqual(requests, []);
          assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
        } else assert.deepEqual(requests, [selector === stop ? ["stop", "Alpha/job1"] : ["read", "Alpha"]]);
      });
    }
  }

  await check("a stop without a recorded press uses the displayed job for either click count", async page => {
    await page.evaluate(() => show([running()]));
    const button = page.locator(stop);
    await button.evaluate(node => node.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1})));
    assert.deepEqual(await page.evaluate(() => sent.splice(0)), [{id: "stop", request: {detail: "Alpha/job1"}}]);
    await button.evaluate(node => node.click());
    assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {detail: "Alpha/job1"}}]);
  });

  await check("a missing ID uses the latest press once and a fresh STOP uses the current job", async page => {
    await page.evaluate(() => {
      show([running()]);
      const button = document.querySelector(".ws-run button");
      button.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true, pointerId: 7}));
      show([running("Alpha", "job2")]);
      button.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true, pointerId: 8}));
      button.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1}));
      button.dispatchEvent(new MouseEvent("click", {bubbles: true, detail: 1}));
    });
    assert.deepEqual(await page.evaluate(() => sent), [
      {id: "stop", request: {detail: "Alpha/job2"}}, {id: "stop", request: {detail: "Alpha/job2"}}
    ]);
  });

  await check("a double click with no press cannot open a row", async page => {
    await page.evaluate(() => {
      show([running()]);
      window.next = answer(rows);
      const cell = document.querySelector("tbody td");
      for (const type of ["click", "dblclick"]) {
        cell.dispatchEvent(new MouseEvent(type, {bubbles: true, detail: 2}));
      }
    });
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
  });

  await check("a press holds the table for exactly two seconds while STOP stays current", async page => {
    await page.evaluate(() => show([running()]));
    await page.locator(details).hover();
    await page.mouse.down();
    await page.evaluate(() => show([running("Charlie", "job2")]));
    await page.clock.runFor(750);
    assert.equal(await page.evaluate(() => first()), "Alpha");
    assert.equal(await page.locator(".ct-stops").count(), 1);
    assert.match(await page.locator(".ct-stops").innerText(), /Charlie.*job2/);
    await page.clock.runFor(1249);
    assert.equal(await page.evaluate(() => first()), "Alpha");
    await page.clock.runFor(1);
    assert.equal(await page.evaluate(() => first()), "Charlie");
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => sent), []);
  });

  await check("a replacement between release and click cancels the press", async page => {
    await page.evaluate(() => {
      show([running()]);
      window.addEventListener("pointerup", () => show([running("Charlie", "job2")]), {once: true});
    });
    await page.locator(stop).click();
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
  });

  await check("a change at the button before dispatch cancels the press", async page => {
    await page.evaluate(() => {
      show([running()]);
      document.querySelector(".ws-run button").addEventListener("click", () => {
        show([running("Charlie", "job2")]);
      }, {capture: true, once: true});
    });
    await page.locator(stop).click();
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
  });

  await check("a returning job cannot revive an earlier press", async page => {
    await page.evaluate(() => show([running()]));
    await page.locator(stop).hover();
    await page.mouse.down();
    await page.evaluate(() => { show([]); show([running()]); });
    await page.mouse.up();
    await page.clock.runFor(1);
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
  });

  await check("a partial server filter keeps STOP until the board reports the job ended", async page => {
    await page.evaluate(() => {
      reply(answer([running(), rows[1]], 800));
      window.next = answer([rows[1]], 1);
      window.next.result.items.all = 800;
    });
    await page.locator("input[type=search]").fill("Row 1");
    await page.clock.runFor(301);
    assert.equal(await page.evaluate(() => first()), "Row 1");
    assert.equal(await page.locator(stop).count(), 1);
    await page.locator(stop).click();
    assert.deepEqual(await page.evaluate(() => sent.at(-1)), {id: "stop", request: {detail: "Alpha/job1"}});
    await page.clock.runFor(1);
    await page.evaluate(() => reply(answer([rows[0]], 800)));
    assert.equal(await page.locator(stop).count(), 0);
  });

  for (const key of ["Enter", "Space"]) {
    await check(key + " sends once on release for the same job", async page => {
      await page.evaluate(() => show([running()]));
      await page.locator(stop).focus();
      await page.keyboard.down(key);
      await page.keyboard.down(key);
      await page.evaluate(() => show([{...running(), level: 20}]));
      assert.deepEqual(await page.evaluate(() => sent), []);
      await page.keyboard.up(key);
      assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {detail: "Alpha/job1"}}]);
    });
  }

  await check("a new run ID alone cancels Details", async page => {
    await page.evaluate(() => show([running()]));
    await page.locator(details).hover();
    await page.mouse.down();
    await page.evaluate(() => {
      const next = running();
      next.run.$run = "job2";
      show([next]);
    });
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
  });

  await check("a completed click cannot be cancelled by a later reply", async page => {
    await page.evaluate(() => show([running()]));
    await page.locator(stop).click();
    await page.evaluate(() => show([running("Charlie", "job2")]));
    await page.clock.runFor(1);
    assert.deepEqual(await page.evaluate(() => sent), [{id: "stop", request: {detail: "Alpha/job1"}}]);
    assert.equal(await page.locator(".cc-table .ws-warning").count(), 0);
  });

  await check("a double press on a row cannot open a changed job", async page => {
    await page.evaluate(() => { show([running()]); window.next = answer(rows); });
    await page.locator("tbody td").first().click();
    await page.mouse.down({clickCount: 2});
    await page.evaluate(() => show([running("Charlie", "job2")]));
    await page.clock.runFor(2010);
    await page.mouse.up({clickCount: 2});
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").innerText(), warning);
    await page.locator("tbody td").first().dblclick();
    assert.deepEqual(await page.evaluate(() => sent.map(event => event.request.detail)), ["Charlie"]);
  });

  await check("a release outside the table ends the press without a click", async page => {
    await page.evaluate(() => show([running()]));
    await page.locator(stop).hover();
    await page.mouse.down();
    await page.mouse.move(1, 1);
    await page.mouse.up();
    await page.clock.runFor(1);
    await page.evaluate(() => show([running("Charlie", "job2")]));
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table .ws-warning").count(), 0);
  });

  await check("a lost poll retries the original read after an edit at its own interval", async page => {
    await page.evaluate(() => {
      reply({...answer([rows[0]]), again: 1});
      window.next = new Promise(resolve => window.finish = resolve);
    });
    await page.clock.runFor(1000);
    await page.evaluate(() => {
      document.querySelector("input[type=checkbox]").click();
      finish({state: "lost"});
      window.next = {state: "lost"};
    });
    let count = 1;
    for (const delay of [1, 1, 1, 1, 1]) {
      await page.clock.runFor(delay * 1000 - 1);
      assert.equal(await page.evaluate(() => sent.length), count);
      if (count === 5) await page.evaluate(() => { window.next = answer([rows[1]]); });
      await page.clock.runFor(1);
      assert.equal(await page.evaluate(() => sent.length), ++count);
    }
    assert.ok(await page.evaluate(() => sent.every(action => action.request.boards.length === 0)));
    assert.equal(await page.evaluate(() => first()), "Row 1");
    assert.equal(await page.locator("[data-result=read]").getAttribute("data-stale"), "true");
    await page.clock.runFor(12000);
    assert.equal(await page.evaluate(() => sent.length), count);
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
      run: {state: "Running", stop: {$offer: "stop", label: "Stop task", grade: "", fixed: {detail: "r0"}}}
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
    });
    assert.equal(await page.evaluate(() => first()), "Row 0");
    await page.evaluate(() => window.dispatchEvent(new PointerEvent("pointerup")));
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
