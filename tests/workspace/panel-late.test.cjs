"use strict";

// Replies that land after the panel moved on, and two described panels on one page.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

// Keeps each described panel as the kit made it, with the context it was given, so a test can
// close one or hand it a newer registry. Keeps the shell's request slots too.
function keepPanels() {
  let held;
  window.panels = {};
  Object.defineProperty(window, "CCPanel", {configurable: true, get: () => held, set(value) {
    held = {...value, mounter(description, slug, name) {
      const mount = value.mounter(description, slug, name);
      return (host, context) => {
        const instance = mount(host, context);
        window.panels[name] = {instance, context, host};
        return instance;
      };
    }};
  }});
}

async function until(check, what) {
  for (let tries = 0; !await check(); tries++) {
    assert.ok(tries < 100, what);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

function parts(page, title) {
  const panel = page.locator(`section:has(> h2:text-is('${title}'))`);
  return {panel,
    field: (id, name) => panel.locator(`[data-family="${id}"] [data-field="${name}"]`),
    press: id => panel.locator(`button[data-command="${id}"]:not([data-offer])`),
    result: id => panel.locator(`[data-result="${id}"]`)};
}

const confirm = page => page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).click();
// What the shell does when the registry has another revision: the panel reads it again.
const redraw = (page, revision) => page.evaluate(async revision => {
  const {instance, context} = window.panels.second;
  await instance.update({...context, registry: {...context.registry, revision}});
}, revision);
const slot = (page, id) => page.evaluate(id => window.panels.second.context.requests[id] ?? null, id);

test("a result asked for before an edit is drawn as stale however late it lands", {timeout: 60000}, async t => {
  const view = await open(t, {second: true, init: keepPanels});
  const {page} = view;
  const {field, press, result} = parts(page, "Second");
  const saved = result("second.save");
  const show = saved.locator("button[data-offer='second.save.show']");
  const count = () => saved.locator("[data-path='second.save.count'] output").textContent();
  const reviewed = () => view.hold(entry => entry.id === "second.save" && entry.decision);
  // Every edit and send from here on is in the same millisecond.
  await page.evaluate(() => { const now = Date.now(); Date.now = () => now; });

  let held = reviewed();
  await field("second.save", "note").fill("one");
  await press("second.save").click();
  await confirm(page);
  assert.equal((await held.arrived).status, 200);
  await field("second.save", "note").fill("two");
  held.release();
  await show.waitFor();
  assert.equal(await saved.getAttribute("data-stale"), "true");
  assert.ok(await show.isDisabled());

  // Sent again with what the fields hold now, it is current, and so is its press.
  await press("second.save").click();
  await confirm(page);
  await until(async () => await count() === "2", "the second result was not drawn");
  assert.equal(await saved.getAttribute("data-stale"), null);
  assert.ok(await show.isEnabled());

  // The same for one the menu, the palette or a shortcut sent, which the panel only hears of.
  held = reviewed();
  await page.evaluate(() => { workspace.attempt("second.save", {note: "two"}); });
  await confirm(page);
  await held.arrived;
  await field("second.save", "note").fill("three");
  held.release();
  await until(async () => await count() === "3", "the shell's result was not drawn");
  assert.equal(await saved.getAttribute("data-stale"), "true");
  assert.ok(await show.isDisabled());
  // The dialog takes the focus from the field. Leaving a field is no edit, so the review stays.
  await page.evaluate(() => { workspace.attempt("second.save", {note: "three"}); });
  await confirm(page);
  await until(async () => await count() === "4", "the shell's second result was not drawn");
  assert.equal(await saved.getAttribute("data-stale"), null);
  assert.deepEqual(view.errors, []);
});

test("a reply that lands after the panel was drawn again goes to the panel as it is now", {timeout: 60000}, async t => {
  const view = await open(t, {second: true, init: keepPanels});
  const {page} = view;
  const {field, press, result} = parts(page, "Second");

  let held = view.hold(entry => entry.id === "second.save" && entry.decision);
  await field("second.save", "note").fill("one");
  await press("second.save").click();
  await confirm(page);
  await held.arrived;
  view.describe = description => {
    description.panels.find(panel => panel.name === "second").note = "Changed.";
    return description;
  };
  await redraw(page, "another");
  assert.equal(await field("second.save", "note").inputValue(), "");
  held.release();
  await result("second.save").locator("button[data-offer]").waitFor();
  assert.equal(await slot(page, "second.save"), null);
  assert.ok(await press("second.save").isDisabled());

  // And when the new description has no such command, the reply has nowhere to be drawn.
  held = view.hold(entry => entry.id === "second.save" && entry.decision);
  await field("second.save", "note").fill("two");
  await press("second.save").click();
  await confirm(page);
  await held.arrived;
  view.describe = description => ({...description, panels: description.panels.map(panel =>
    ({...panel, commands: panel.commands.filter(command => command.id !== "second.save")}))});
  await redraw(page, "without");
  assert.equal(await press("second.save").count(), 0);
  // An error here would make the shell leave the page.
  held.release();
  await press("second.tracks").click();
  await result("second.tracks").locator("[data-path='second.tracks.rows']").waitFor();
  assert.deepEqual(view.errors, []);
});

test("a reply is not drawn as another result than the one it was asked for as", {timeout: 60000}, async t => {
  const view = await open(t, {second: true, init: keepPanels});
  const {page, invokes} = view;
  const {panel, field, press, result} = parts(page, "Second");
  const changed = id => panel.locator(`p[data-family="${id}"]`)
    .getByText("Done. This panel has changed since, so the result is not shown.", {exact: true}).waitFor();
  // The described result with a record where one of its fields was a plain value.
  const nested = (id, name) => description => {
    const command = description.panels.flatMap(entry => entry.commands).find(entry => entry.id === id);
    const at = command.result.fields.find(entry => entry.name === name);
    at.of = {type: "record", fields: [{name: "total", of: at.of}]};
    return description;
  };

  let held = view.hold(entry => entry.id === "second.save" && entry.decision);
  await field("second.save", "note").fill("one");
  await press("second.save").click();
  await confirm(page);
  assert.equal((await held.arrived).reply.result.show.$offer, "second.open");
  view.describe = nested("second.save", "count");
  await redraw(page, "changed");
  held.release();
  await changed("second.save");
  assert.equal(await result("second.save").textContent(), "");
  assert.equal(await panel.locator("button[data-offer]").count(), 0);

  // The same for one the shell sent. This reply asks to be read again in a second, and is not.
  held = view.hold(entry => entry.id === "second.pick");
  await page.evaluate(() => { window.sent = workspace.attempt("second.pick", {trackId: "t-001"}); });
  assert.equal((await held.arrived).reply.again, 1);
  view.describe = nested("second.pick", "trackId");
  await redraw(page, "changed again");
  held.release();
  assert.equal(await page.evaluate(async () => (await window.sent).state), "done");
  await changed("second.pick");
  assert.equal(await result("second.pick").textContent(), "");
  const asked = invokes.length;
  await new Promise(resolve => setTimeout(resolve, 2500));
  assert.equal(invokes.length, asked);
  assert.deepEqual(view.errors, []);
});

test("two described panels on one page keep to themselves", {timeout: 60000}, async t => {
  const view = await open(t, {second: true, init: keepPanels});
  const {page, invokes} = view;
  const one = parts(page, "Specimen");
  const two = parts(page, "Second");
  await one.press("specimen.note").waitFor();
  await two.press("second.save").waitFor();

  // Fields of the same name, each its own, and each command's request in its own slot.
  await one.field("specimen.note", "note").fill("first");
  await two.field("second.save", "note").fill("second");
  assert.equal(await one.field("specimen.note", "note").inputValue(), "first");
  assert.deepEqual([await slot(page, "specimen.note"), await slot(page, "second.save")],
    [{note: "first"}, {note: "second"}]);

  // Each draws its own result.
  await one.press("specimen.note").click();
  await confirm(page);
  await one.result("specimen.note").locator("output").waitFor();
  assert.equal(await two.result("second.save").textContent(), "");
  await two.press("second.save").click();
  await confirm(page);
  await two.result("second.save").locator("button[data-offer]").waitFor();

  // An edit in one makes only its own result stale, and leaves the other's read on its way.
  let held = view.hold(entry => entry.id === "second.tracks");
  await two.press("second.tracks").click();
  await held.arrived;
  await one.field("specimen.note", "note").fill("first again");
  assert.equal(await one.result("specimen.note").getAttribute("data-stale"), "true");
  assert.equal(await two.result("second.save").getAttribute("data-stale"), null);
  held.release();
  await two.result("second.tracks").locator("[data-path='second.tracks.rows']").waitFor();
  assert.deepEqual(await slot(page, "second.save"), {note: "second"});

  // A closed panel's late reply reaches neither: not the page, not the slots, not the other.
  held = view.hold(entry => entry.id === "second.save" && entry.decision);
  await two.press("second.save").click();
  await confirm(page);
  await held.arrived;
  await page.evaluate(() => window.panels.second.instance.unmount());
  const before = await one.panel.innerHTML();
  const asked = invokes.length;
  held.release();
  await new Promise(resolve => setTimeout(resolve, 500));
  assert.equal(await one.panel.innerHTML(), before);
  assert.equal(await page.evaluate(() => window.panels.second.host.childNodes.length), 0);
  assert.deepEqual(await slot(page, "specimen.note"), {note: "first again"});
  assert.equal(await slot(page, "second.save"), null);
  assert.equal(invokes.length, asked);
  // The one still open goes on as before.
  await one.press("specimen.note").click();
  await confirm(page);
  await until(async () => await one.result("specimen.note").getAttribute("data-stale") === null,
    "the open panel's next result was not drawn");
  assert.deepEqual(view.errors, []);
});

test("test messages and page requests receive their own answers", async t => {
  const view = await open(t, {server: "tests.workspace.second_panel"});
  const [one, result, two] = await Promise.all([view.tell(1),
    view.page.evaluate(async () => (await workspace.attempt("second.levels", {})).state),
    view.tell({nested: "café"})]);
  assert.deepEqual([one, result, two], [1, "done", {nested: "café"}]);
});
