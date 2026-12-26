"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const second = page => page.getByRole("heading", {name: "Second", exact: true}).locator("..");
const press = (panel, id) => panel.locator(`button[data-command="${id}"]:not([data-offer])`);

async function arrived(view, id, from = 0) {
  for (let tries = 0; tries < 100; tries++) {
    const found = view.invokes.slice(from).find(entry => entry.id === id);
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(id + " did not arrive");
}

const send = (page, id, request) => page.evaluate(async ([id, request]) =>
  (await workspace.attempt(id, request)).state, [id, request]);

// Another arrangement, as a page's own script would give it.
function arranged() {
  let held;
  Object.defineProperty(window, "CCPanel", {configurable: true, get: () => held, set(value) {
    held = {...value, mounter(description, slug, name) {
      if (name !== "second") return value.mounter(description, slug, name);
      const mount = value.mounter(description, slug, name);
      return (host, context) => {
        let last;
        const instance = mount(host, {...context, onOutcome(listener, stamp) {
          window.reply = ({wide, reverse, gone, size, swap} = {}) => {
            const result = JSON.parse(JSON.stringify(last.outcome.result));
            if (size != null) {
              while (size > result.rows.length) result.rows.push({...result.rows[0], id: "extra" + result.rows.length});
              result.rows = result.rows.slice(0, size);
            }
            if (wide) {
              result.notice = ["Another line"];
              result.rows[0].name = "A very wide column to the left of the press";
            }
            if (swap) {
              result.rows[0].name = "<b>x</b>";
              result.rows[0].open.fixed.trackId = "t-088";
              result.rows[0].open.label = "Changed";
            }
            if (gone) result.rows.splice(1, 1);
            if (reverse) result.rows.reverse();
            listener({...last, outcome: {...last.outcome, result}});
          };
          return context.onOutcome(event => {
            if (event.command === "second.tracks") last = event;
            listener(event);
          }, stamp);
        }});
        window.revise = () => instance.update({...context, registry: {...context.registry, revision: "new"}});
        window.requests = context.requests;
        return instance;
      };
    }};
    value.arrange("broadcast", "second", {parts: [
      {row: [{choose: "second.tracks.rows", by: "choose", label: "Track"}, {offer: "second.save.show"}]},
      {text: results => results["second.tracks"]?.notice?.[0] || ""},
      {table: "second.tracks.rows"}
    ]});
  }});
}

test("the menu keeps a 200-row result on Broadcast", async t => {
  const view = await open(t, {second: true});
  const {page} = view;
  await press(second(page), "second.many").waitFor();
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Operate", "Broadcast", "Second", "Many"]) {
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  }
  assert.equal((await arrived(view, "second.many")).reply.result.rows.length, 200);
  const viewport = page.locator(".work-results .cc-grid .cg-viewport");
  await viewport.waitFor();
  assert.ok(await viewport.evaluate(node => node.clientHeight > 0 &&
    node.clientHeight <= 25 * parseFloat(getComputedStyle(node).getPropertyValue("--ws-row-height")) &&
    node.scrollHeight > node.clientHeight));
  await page.waitForTimeout(350);
  assert.ok(await second(page).isVisible());
  assert.notEqual(await page.evaluate(() => typeof window.CCTable), "undefined");
  await benchmark(page);
  assert.deepEqual(view.errors, []);
});

test("desktop table", async t => {
  const view = await open(t, {second: true, init: arranged});
  const {page} = view;
  const panel = second(page);
  await press(panel, "second.tracks").waitFor();
  const tracks = (count = 120, current = null) => send(page, "second.tracks", {count, current});
  assert.equal(await tracks(120, 103), "done");
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const firstCurrent = panel.locator("tr[data-current]");
  assert.equal(await firstCurrent.count(), 1, "the first answer opens on its current row");
  assert.equal(await firstCurrent.getAttribute("data-path"), "second.tracks.rows.t-103");
  assert.equal(await tracks(), "done");
  const rows = panel.locator("[data-path='second.tracks.rows']");
  assert.equal(await rows.locator("[role=grid]").count(), 1);
  const port = rows.locator(".ct-scroll"), input = rows.locator("input");
  const row = n => rows.locator("tr[data-path$='.t-" + String(n).padStart(3, "0") + "']");
  const first = () => rows.locator("tbody tr[data-path] td:first-child").first().textContent();
  const name = rows.locator("th button").first(), size = rows.locator("th button").nth(1);
  const reply = args => page.evaluate(args => window.reply(args), args);
  const scroll = async top => {
    await port.evaluate((el, top) => { el.scrollTop = top; }, top);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  };
  const top = () => port.evaluate(node => node.scrollTop);
  const outside = () => page.mouse.move(1, 1);
  assert.ok(await top() > 0, "the current row cleared but the same tracks are still in view");
  await scroll(0);
  const choose = panel.locator("select[data-offer='second.tracks.rows.choose']");
  assert.equal(await choose.locator("option").count(), 121);
  assert.deepEqual(await rows.locator("th").allTextContents(), ["Name", "Size", "Open", "Choose"]);
  assert.equal(await rows.locator("th button").count(), 2);
  assert.ok(await rows.locator("tbody tr").count() <= 60);
  assert.ok(await row(1).evaluate(tr => tr.offsetHeight ===
    parseFloat(getComputedStyle(tr).getPropertyValue("--ws-row-height"))));
  for (const n of [0, 1, 50, 129]) {
    await reply({size: n});
    assert.equal(await input.isVisible(), !!n);
    assert.equal(await rows.locator("table").getAttribute("aria-rowcount"), String(n + 1));
    if (n === 0) assert.ok(await rows.getByText("None.").isVisible());
  }
  await reply();
  for (const [sort, text] of [["ascending", "Track 1"], ["descending", "Track 120"], ["none", "Track 1"]]) {
    await name.click();
    assert.equal(await name.evaluate(el => el.parentNode.getAttribute("aria-sort")), sort);
    assert.equal(await first(), text);
  }
  await name.press("ArrowRight");
  assert.ok(await size.evaluate(el => el === document.activeElement));
  await page.keyboard.press("Space");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  const focused = () => page.evaluate(() => document.activeElement.closest("tr")?.dataset.path);
  assert.equal(await focused(), "second.tracks.rows.t-001");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowDown");
  assert.equal(await focused(), "second.tracks.rows.t-002");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.offer), "second.tracks.rows.open");
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("End");
  assert.equal(await focused(), "second.tracks.rows.t-120");
  await page.keyboard.press("PageUp");
  assert.equal(await focused(), "second.tracks.rows.t-096");
  await page.keyboard.press("PageDown");
  await page.keyboard.press("Home");
  assert.equal(await focused(), "second.tracks.rows.t-001");
  assert.equal(await page.evaluate(() => {
    const data = new DataTransfer();
    document.activeElement.dispatchEvent(new ClipboardEvent("copy", {clipboardData: data, bubbles: true}));
    return data.getData("text/plain");
  }), "Track 1\t1 B\tOpen · plain\tPick · plain");
  await scroll(1300);
  assert.equal(await focused(), "second.tracks.rows.t-001");
  await page.keyboard.press("Control+f");
  await input.fill("Track");
  await input.evaluate(el => el.setSelectionRange(2, 2));
  await scroll(1300);
  const before = await top();
  assert.ok(before > 0);
  await port.evaluate(el => { window.originalPort = el; });
  await page.evaluate(() => { for (let i = 0; i < 10; i++) window.reply(); });
  await page.evaluate(() => window.revise());
  assert.ok(await page.evaluate(() => window.originalPort.isConnected), "the same panel kept its table");
  assert.equal(await top(), before);
  assert.deepEqual(await input.evaluate(el => [el.value, el.selectionStart, document.activeElement === el]),
    ["Track", 2, true]);
  await input.press("Escape");
  assert.equal(await top(), 0);
  await row(1).evaluate(el => { window.one = el; window.button = el.querySelector("button"); });
  await reply({swap: true});
  assert.equal(await first(), "<b>x</b>");
  assert.equal(await rows.locator("b").count(), 0);
  assert.ok(await row(1).evaluate(el => el === window.one && el.querySelector("button") === window.button));
  await row(1).getByRole("button", {name: /Changed/}).click();
  assert.deepEqual((await arrived(view, "second.open")).request, {trackId: "t-088"});
  await outside();
  await input.focus();
  await reply();
  await row(2).hover();
  await reply({reverse: true, gone: true});
  assert.match(await rows.textContent(), /order held/);
  assert.equal(await first(), "Track 1");
  assert.ok(await row(2).locator("button").first().isDisabled());
  assert.equal(await row(2).locator("button").first().getAttribute("title"), "This row is gone.");
  await outside();
  await page.waitForTimeout(420);
  assert.equal(await first(), "Track 120");
  await reply();
  await row(1).focus();
  await page.keyboard.press("ArrowDown");
  await reply({reverse: true});
  assert.equal(await focused(), "second.tracks.rows.t-002");
  await input.focus();
  await page.waitForTimeout(420);
  assert.equal(await first(), "Track 120");
  await reply();
  await reply({size: 10});
  await row(2).locator("td").first().click();
  await outside();
  assert.equal(await focused(), "second.tracks.rows.t-002");
  await row(1).evaluate(el => { window.one = el; });
  await reply({size: 10, reverse: true});
  assert.ok(await row(1).evaluate(el => el === window.one && el.rowIndex === 10));
  assert.equal(await focused(), "second.tracks.rows.t-002");
  await reply({size: 10, reverse: true, gone: true});
  assert.equal(await focused(), "second.tracks.rows.t-001");
  await input.focus();
  await reply();
  await scroll(1400);
  const opened = view.invokes.length;
  await row(77).locator("button").first().click();
  assert.deepEqual((await arrived(view, "second.open", opened)).request, {trackId: "t-077"});
  await panel.locator("[data-result='second.open']").getByText("t-077").waitFor();
  assert.equal(await top(), 1400);
  await outside();
  await input.focus();
  await tracks(120, 103);
  await row(103).waitFor();
  assert.equal(await row(103).getAttribute("data-current"), "true");
  assert.equal(await row(103).locator("[aria-pressed=true]").count(), 1);
  await scroll(0);
  await tracks(120, 103);
  assert.equal(await top(), 0);
  await panel.locator("[data-family='second.tracks'] [data-field=current]").fill("2");
  await scroll(1100);
  assert.ok(await rows.locator("button[data-offer]").count() > 0);
  assert.equal(await rows.locator("button[data-offer]:enabled").count(), 0);
  assert.ok(await choose.isDisabled());
  await tracks();
  await scroll(0);
  await holds(page, view, rows, size, row, reply);
  await paged(page, panel, view);
  const from = view.invokes.length;
  await choose.selectOption("t-077");
  assert.deepEqual((await arrived(view, "second.pick", from)).request, {trackId: "t-077"});
  assert.deepEqual(view.errors, []);
  assert.deepEqual(view.consoled.filter(text => text.includes("Panel outcome")), []);
});

async function benchmark(page) {
  const result = await page.evaluate(() => {
    const columns = Array.from({length: 11}, (_, i) =>
      ({name: "c" + i, of: {type: "string", shown: {label: "Field " + i}}}));
    const rows = Array.from({length: 5000}, (_, i) => ({id: String(i),
      ...Object.fromEntries(columns.map(({name}) => [name, name + " A" + (5000 - i)]))}));
    const host = document.createElement("div");
    document.getElementById("workspace").append(host);
    const table = CCTable.mount(host, {path: "large", title: "Large", columns});
    const input = host.querySelector("input"), head = host.querySelector("th button");
    const times = {reply: [], head: [], letter: []};
    let drawn = 0;
    function time(key, act) {
      const start = performance.now();
      act();
      host.getBoundingClientRect();
      times[key].push(performance.now() - start);
      drawn = Math.max(drawn, host.querySelectorAll("tbody tr").length);
    }
    for (let i = 0; i < 9; i++) {
      rows[0].c2 = "change " + i;
      time("reply", () => table.update({rows, found: rows.length}));
      time("head", () => head.click());
      time("letter", () => { input.value = "a"; input.dispatchEvent(new Event("input")); });
      input.value = "";
      input.dispatchEvent(new Event("input"));
      head.click();
      head.click();
    }
    const count = host.querySelector("table").getAttribute("aria-rowcount");
    table.destroy();
    host.remove();
    return {times, drawn, count};
  });
  assert.equal(result.count, "5001");
  assert.ok(result.drawn >= 24 && result.drawn <= 60);
  console.log("drawn", result.drawn);
  for (const [key, values] of Object.entries(result.times)) {
    values.sort((a, b) => a - b);
    console.log(key, "median", values[4].toFixed(2), "worst", values[8].toFixed(2));
    assert.ok(values[4] <= (key === "reply" ? 160 : 120));
  }
}

async function holds(page, view, rows, size, row, reply) {
  for (const target of [size, row(1).locator("button").first()]) {
    const from = view.invokes.length;
    await target.hover();
    const before = await target.boundingBox();
    await page.mouse.down();
    await reply({wide: true});
    assert.deepEqual(await target.boundingBox(), before);
    assert.equal(await page.getByText("Another line", {exact: true}).count(), 0);
    await page.mouse.up();
    await page.getByText("Another line", {exact: true}).waitFor();
    assert.ok((await target.boundingBox()).x > before.x + before.width);
    if (target === size) assert.equal(await target.evaluate(el => el.parentElement.getAttribute("aria-sort")), "ascending");
    else assert.deepEqual((await arrived(view, "second.open", from)).request, {trackId: "t-001"});
    await page.mouse.move(1, 1);
    await reply();
    await rows.locator("input").fill("Track");
    await rows.locator("input").press("Escape");
  }
  const port = rows.locator(".ct-scroll");
  await port.evaluate(el => {
    el.dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}));
    el.scrollTop = 200;
    window.dispatchEvent(new PointerEvent("pointerup"));
  });
  await page.waitForTimeout(40);
  await reply({wide: true});
  assert.equal(await page.getByText("Another line", {exact: true}).count(), 1);
  await reply();
}

async function paged(page, panel, view) {
  await send(page, "second.part", {start: 0});
  const part = panel.locator("[data-result='second.part']");
  assert.match(await part.textContent(), /Showing 60 of 230/);
  assert.match(await part.locator("td").first().textContent(), /No view named gauge/);
  await part.locator("th button").click();
  assert.match(await part.textContent(), /Sort and filter reach the 60 rows held/);
  await part.locator(".ct-scroll").evaluate(el => { el.scrollTop = 500; });
  await part.locator("[data-offer='second.part.next']").click();
  await part.locator("tr[data-path='second.part.t-061']").waitFor();
  assert.equal(await part.locator(".ct-scroll").evaluate(el => el.scrollTop), 0);

  const loose = panel.locator("[data-result='second.loose']");
  const port = loose.locator(".ct-scroll");
  const start = panel.locator("[data-family='second.loose'] [data-field=start]");
  await start.fill("0");
  await press(panel, "second.loose").click();
  await port.waitFor();
  await port.evaluate(el => { el.scrollTop = 500; });
  await press(panel, "second.loose").click();
  await press(panel, "second.loose").locator("..").locator("[aria-busy]").waitFor({state: "detached"});
  assert.equal(await port.evaluate(el => el.scrollTop), 500);
  assert.equal(await send(page, "second.loose", {start: 0}), "done");
  assert.equal(await port.evaluate(el => el.scrollTop), 500);
  await loose.locator("[data-offer='second.loose.next']").click();
  await loose.getByText("Row 61", {exact: true}).waitFor();
  assert.equal(await port.evaluate(el => el.scrollTop), 0);
  await port.evaluate(el => { el.scrollTop = 500; });
  assert.equal(await send(page, "second.loose", {start: 120}), "done");
  assert.equal(await port.evaluate(el => el.scrollTop), 0);
  await loose.getByText("Row 121", {exact: true}).waitFor();

  await send(page, "second.levels", {});
  const levels = panel.locator("[data-result='second.levels'] tbody td");
  assert.equal(await levels.count(), 2);
  assert.match(await levels.first().textContent(), /No view named gauge/);

  const fields = panel.locator("[data-family='second.search']");
  assert.equal(await fields.locator("[data-field]").count(), 1);
  assert.match((await fields.allTextContents()).join(""), /rows/);
  const search = panel.locator("[data-result='second.search']");
  const input = search.getByRole("searchbox", {name: "Filter Search"});
  await press(panel, "second.search").click();
  await input.waitFor();
  const count = search.locator(".ct-line");
  assert.match(await count.textContent(), /Showing 500 of 3,000/);
  const hold = view.hold(entry => entry.id === "second.search");
  await search.locator("th button").nth(1).click();
  assert.deepEqual((await hold.arrived).request, {size: null, extra: null,
    sift: {sort: "size", down: false, find: ""}});
  assert.equal(await search.locator("table").getAttribute("aria-busy"), "true");
  hold.release();
  await search.locator("table[aria-busy]").waitFor({state: "detached"});
  const from = view.invokes.length;
  await input.evaluate(el => {
    for (const word of ["Row 2", "Row 29"]) {
      el.value = word;
      el.dispatchEvent(new Event("input", {bubbles: true}));
    }
  });
  assert.deepEqual((await arrived(view, "second.search", from)).request.sift,
    {sort: "size", down: false, find: "Row 29"});
  await search.locator("table[aria-busy]").waitFor({state: "detached"});
  assert.match(await count.textContent(), /found, 3,000 in all/);
  assert.equal(view.invokes.slice(from).filter(e => e.id === "second.search").length, 1);
  await input.fill("x".repeat(201));
  assert.match(await search.textContent(), /Use at most 200 characters/);
  await input.press("Escape");
  await search.locator("table[aria-busy]").waitFor({state: "detached"});
  await fields.locator("input").fill("50");
  await press(panel, "second.search").click();
  await count.getByText("Showing 50 of 50").waitFor();
  const local = view.invokes.length;
  await input.fill("Row 49");
  await page.waitForTimeout(350);
  assert.equal(view.invokes.length, local);
  assert.equal(await page.evaluate(() => window.requests["second.search"].sift.find), "Row 49");
  assert.equal(await page.evaluate(() => CCPanel.explain("broadcast", "second")
    .find(row => row.field === "sift").from), "table");
  await input.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  assert.equal((await arrived(view, "second.open", local)).request.trackId, "t-049");
  const before = view.invokes.length;
  await search.locator("tbody td").first().dblclick();
  assert.equal((await arrived(view, "second.open", before)).request.trackId, "t-049");
  await input.fill("not here");
  await search.getByText("No row matches.").waitFor();
}
