"use strict";

// A long list whose rows hold a press keeps every press, a page of rows at a time.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const SECOND = "section:has(> h2:text-is('Second'))";
const press = (panel, id) => panel.locator(`button[data-command="${id}"]:not([data-offer])`);

async function arrived(view, id, from = 0) {
  for (let tries = 0; tries < 100; tries++) {
    const found = view.invokes.slice(from).find(entry => entry.id === id);
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(id + " did not arrive");
}

test("the press of row 77 of 120 is reached by turning pages", {timeout: 60000}, async t => {
  const view = await open(t, {second: true});
  if (!view) return;
  const {page} = view;
  const panel = page.locator(SECOND);
  const rows = panel.locator("[data-path='second.tracks.rows']");
  const names = () => rows.locator("tbody tr td:first-child").allTextContents();
  const pager = rows.getByRole("group", {name: "Rows pages"});
  const previous = pager.getByRole("button", {name: "Previous", exact: true});
  const next = pager.getByRole("button", {name: "Next", exact: true});

  await press(panel, "second.tracks").click();
  await rows.locator("table").waitFor();
  assert.deepEqual(await rows.locator("th").allTextContents(), ["Name", "Open", "Choose"]);
  assert.equal(await rows.locator("caption").textContent(), "Rows · 120");
  await pager.getByText("1 to 50 of 120", {exact: true}).waitFor();
  assert.equal((await names()).length, 50);
  assert.ok(await previous.isDisabled());

  await next.click();
  await pager.getByText("51 to 100 of 120", {exact: true}).waitFor();
  assert.equal((await names())[0], "Track 51");
  const from = view.invokes.length;
  await rows.locator("tr[data-path='second.tracks.rows.t-077']")
    .locator("button[data-offer='second.tracks.rows.open']").click();
  assert.deepEqual((await arrived(view, "second.open", from)).request, {trackId: "t-077"});
  await panel.locator("[data-result='second.open']").getByText("t-077").waitFor();
  // The result drew the whole panel again. The person is still on the page they turned to.
  assert.ok(await pager.getByText("51 to 100 of 120", {exact: true}).isVisible());

  await next.click();
  await pager.getByText("101 to 120 of 120", {exact: true}).waitFor();
  assert.equal((await names()).length, 20);
  assert.ok(await next.isDisabled());
  assert.ok(await previous.evaluate(node => node === document.activeElement));
  await previous.click();
  await previous.click();
  assert.equal((await names())[0], "Track 1");

  // The current one of a list of choices is on the page the table opens on.
  await panel.locator("[data-family='second.tracks'] [data-field=current]").fill("103");
  await press(panel, "second.tracks").click();
  await pager.getByText("101 to 120 of 120", {exact: true}).waitFor();
  const current = rows.locator("tr[data-current]");
  assert.equal(await current.getAttribute("data-path"), "second.tracks.rows.t-103");
  assert.equal(await current.locator("button[aria-pressed=true]").getAttribute("data-offer"),
    "second.tracks.rows.choose");
  // It opens there once: the same list drawn again leaves the person where they are.
  await previous.click();
  await rows.locator("tr[data-path='second.tracks.rows.t-051'] button[data-offer$='.open']").click();
  await panel.locator("[data-result='second.open']").getByText("t-051").waitFor();
  assert.ok(await pager.getByText("51 to 100 of 120", {exact: true}).isVisible());

  // A page turned on a list older than an edit offers no press either.
  await panel.locator("[data-family='second.tracks'] [data-field=current]").fill("2");
  await previous.click();
  await pager.getByText("1 to 50 of 120", {exact: true}).waitFor();
  assert.equal(await rows.locator("button[data-offer]:enabled").count(), 0);
  assert.equal(await rows.locator("button[data-offer]").count(), 100);
  assert.deepEqual(view.errors, []);
});

test("a part of a list from the app keeps its presses, its views and its total", {timeout: 60000}, async t => {
  const view = await open(t, {second: true});
  if (!view) return;
  const panel = view.page.locator(SECOND);
  await panel.locator("[data-family='second.part'] [data-field=start]").fill("0");
  await press(panel, "second.part").click();
  const result = panel.locator("[data-result='second.part']");
  const rows = result.locator("table");
  await rows.waitFor();
  assert.match(await rows.locator("caption").textContent(), / · 60 of 230$/);
  assert.equal(await rows.locator("button[data-offer]:enabled").count(), 50);
  assert.match(await rows.locator("tbody td").first().textContent(), /No view named gauge is loaded/);
  await result.getByRole("button", {name: "Next", exact: true}).click();
  await result.getByText("51 to 60 of 60", {exact: true}).waitFor();
  // Another part of the list opens at its start.
  await result.locator("button[data-offer='second.part.next']").click();
  await result.locator("tr[data-path='second.part.t-061']").waitFor();
  assert.ok(await result.getByText("1 to 50 of 60", {exact: true}).isVisible());

  // The kit grid draws no view, so a view alone keeps the plain table too.
  await press(panel, "second.levels").click();
  const levels = panel.locator("[data-result='second.levels'] table tbody td");
  await levels.first().getByText(/No view named gauge is loaded/).waitFor();
  assert.equal(await levels.count(), 2);
  assert.deepEqual(view.errors, []);
});

const send = (page, id, request) => page.evaluate(async ([id, request]) =>
  (await workspace.attempt(id, request)).state, [id, request]);

test("another part of a list opens at its first page, and the same part stays put", {timeout: 60000}, async t => {
  const view = await open(t, {second: true});
  if (!view) return;
  const {page} = view;
  const panel = page.locator(SECOND);
  const result = panel.locator("[data-result='second.loose']");
  const next = result.getByRole("button", {name: "Next", exact: true});
  const shows = async (words, first) => {
    await result.locator("tbody tr").first().getByText(first, {exact: true}).waitFor();
    assert.equal(await result.locator(".ws-pager span").textContent(), words);
  };
  await panel.locator("[data-family='second.loose'] [data-field=start]").fill("0");
  await press(panel, "second.loose").click();
  await shows("1 to 50 of 60", "Row 1");
  await next.click();
  await shows("51 to 60 of 60", "Row 51");
  // The rows have no id to tell the parts by. The same request again is the same part, sent by
  // the panel or by the shell.
  const from = view.invokes.length;
  await press(panel, "second.loose").click();
  await arrived(view, "second.loose", from);
  await panel.locator("button[aria-busy]").waitFor({state: "detached"});
  await shows("51 to 60 of 60", "Row 51");
  assert.equal(await send(page, "second.loose", {start: 0}), "done");
  await shows("51 to 60 of 60", "Row 51");
  await result.locator("button[data-offer='second.loose.next']").click();
  await shows("1 to 50 of 60", "Row 61");
  await next.click();
  await shows("51 to 60 of 60", "Row 111");
  assert.equal(await send(page, "second.loose", {start: 120}), "done");
  await shows("1 to 50 of 60", "Row 121");
  assert.deepEqual(view.errors, []);
});

test("a list that shrank to one page opens anew when it grows", {timeout: 60000}, async t => {
  const view = await open(t, {second: true});
  if (!view) return;
  const {page} = view;
  const rows = page.locator(SECOND).locator("[data-path='second.tracks.rows']");
  const pager = rows.locator(".ws-pager");
  const tracks = async (count, words, current = null) => {
    assert.equal(await send(page, "second.tracks", {current, count}), "done");
    assert.deepEqual(await pager.locator("span").allTextContents(), words ? [words] : []);
  };
  await tracks(120, "1 to 50 of 120");
  await pager.getByRole("button", {name: "Next", exact: true}).click();
  await tracks(120, "51 to 100 of 120");
  await tracks(40, null);
  assert.equal(await rows.locator("tbody tr").count(), 40);
  await tracks(120, "1 to 50 of 120");

  // With a current row it opens there, though the person had turned away from it before.
  await tracks(120, "101 to 120 of 120", 103);
  await pager.getByRole("button", {name: "Previous", exact: true}).click();
  await tracks(120, "51 to 100 of 120", 103);
  await tracks(40, null);
  await tracks(120, "101 to 120 of 120", 103);
  assert.deepEqual(view.errors, []);
});

// Another arrangement, as a page's own script would give it.
function arranged() {
  let held;
  Object.defineProperty(window, "CCPanel", {configurable: true, get: () => held, set(value) {
    held = value;
    value.arrange("broadcast", "second", {parts: [
      {row: [{choose: "second.tracks.rows", by: "choose", label: "Track"}, {offer: "second.save.show"}]},
      {table: "second.tracks.rows"}
    ]});
  }});
}

test("a list placed as a choice and as a table is drawn as both, and both go stale", {timeout: 60000}, async t => {
  const view = await open(t, {second: true, init: arranged});
  if (!view) return;
  const {page} = view;
  const panel = page.locator(SECOND);
  await press(panel, "second.tracks").click();
  const choice = panel.locator("select[data-offer='second.tracks.rows.choose']");
  await choice.locator("option").nth(120).waitFor({state: "attached"});
  const rows = panel.locator("[data-path='second.tracks.rows'] table");
  assert.equal(await rows.count(), 1);
  assert.equal(await rows.locator("button[data-offer$='.open']:enabled").count(), 50);
  const from = view.invokes.length;
  await choice.selectOption({index: 77});
  assert.deepEqual((await arrived(view, "second.pick", from)).request, {trackId: "t-077"});
  await panel.locator("[data-family='second.tracks'] [data-field=current]").fill("5");
  assert.ok(await choice.isDisabled());
  assert.equal(await rows.locator("button[data-offer]:enabled").count(), 0);
  assert.deepEqual(view.errors, []);
});
