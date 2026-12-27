"use strict";

// One page, both kinds of panel: the Broadcast page's own script, its hand-written panels
// wire-receipts and wire-broadcast-send, and the described specimen panel, on the real app.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

// The shell's request slots are a private object of its boot. This keeps a reference to every
// object made without a prototype, so the test can read the one that holds them.
function keepSlots() {
  const create = Object.create;
  window.nullObjects = [];
  Object.create = function (proto, ...rest) {
    const made = create.call(Object, proto, ...rest);
    if (proto === null) window.nullObjects.push(made);
    return made;
  };
}

async function until(check, what) {
  for (let tries = 0; !await check(); tries++) {
    assert.ok(tries < 200, what);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

for (const scope of ["all", "checked"]) {
  test("Stop " + scope + " cancels a typed line during planning and keeps the plan", {timeout: 60000}, async t => {
    const {page, invokes, hold} = await open(t);
    const send = page.locator(".broadcast-send");
    const plan = send.getByRole("button", {name: "Plan for checked boards"});
    const line = send.getByLabel("Typed line");
    const broadcast = send.getByRole("button", {name: "Broadcast", exact: true});
    const stop = send.getByRole("button", {name: /Stop checked devices/});
    const dialog = page.locator("dialog[open]");
    await plan.click();
    await send.getByLabel(/^COM7/).check();
    await line.fill("help");
    await send.getByLabel(/Authorized use/).check();
    const waiting = hold(entry => entry.id === "broadcast.sendPlan");
    await broadcast.click();
    await waiting.arrived;
    if (scope === "checked") {
      assert.ok(await stop.isEnabled());
      await stop.click();
      await send.getByText(/Stop checked devices · 1 board receipts/).waitFor();
    } else await page.keyboard.press("Control+Shift+F12");
    waiting.release();
    await page.waitForFunction(() => !!document.querySelector("dialog[open]") ||
      document.querySelector(".broadcast-send").innerText.includes("Not sent. Cancelled."));
    assert.equal(invokes.some(entry => entry.id.startsWith("broadcast.line")), false);
    assert.equal(await dialog.count(), 0);
    assert.equal(await line.inputValue(), "help");
    assert.ok(await send.getByRole("button", {name: /Send intent/}).isEnabled());
    if (scope === "checked") assert.ok(await send.getByText(/Stop checked devices · 1 board receipts/).isVisible());
    await broadcast.press("Enter");
    await dialog.waitFor();
    const submitted = hold(entry => entry.id === "broadcast.line" && entry.decision);
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    await submitted.arrived;
    await page.keyboard.press("Control+Shift+F12");
    submitted.release();
    await send.getByText(/Typed line .*1 board receipts/).waitFor();
    assert.equal(invokes.filter(entry => entry.id === "broadcast.line" && entry.decision).length, 1);
  });
}

test("a checked stop needs no consent and survives a pending intent question", {timeout: 60000}, async t => {
  const {page, invokes, hold} = await open(t);
  const send = page.locator(".broadcast-send");
  const plan = send.getByRole("button", {name: "Plan for checked boards"});
  await plan.click();
  await send.getByLabel(/^COM7/).check();
  await plan.click();
  await plan.and(page.locator(":enabled")).waitFor();
  await send.getByRole("combobox").selectOption("find_aps");
  assert.equal(await send.getByLabel(/Authorized use/).isChecked(), false);
  const question = hold(entry => entry.id === "broadcast.transmit");
  await send.getByRole("button", {name: /Send intent/}).click();
  assert.equal((await question.arrived).status, 428);
  const stopping = hold(entry => entry.id === "broadcast.stop");
  await send.getByRole("button", {name: /Stop checked devices/}).click();
  const stop = await stopping.arrived;
  assert.equal(stop.decision, null);
  question.release();
  await plan.and(page.locator(":enabled")).waitFor();
  assert.equal(await page.locator("dialog[open]").count(), 0);
  stopping.release();
  await send.getByText(/Stop checked devices · 1 board receipts/).waitFor();
  assert.equal(invokes.filter(entry => entry.id === "broadcast.transmit").length, 1);
});

test("a panel press held across STOP ALL cannot start a new question", {timeout: 60000}, async t => {
  const {page, invokes} = await open(t);
  const note = page.locator('button[data-command="specimen.note"]:not([data-offer])');
  await page.locator('[data-family="specimen.note"] [data-field="note"]').fill("Example");
  await note.focus();
  const stop = page.waitForRequest(request => request.url().endsWith("/api/broadcast/intent") &&
    request.method() === "POST" && request.postDataJSON().verb === "stop_all");
  await page.keyboard.down("Space");
  await page.keyboard.press("Control+Shift+F12");
  await page.keyboard.up("Space");
  await stop;
  await page.waitForFunction(() => document.querySelector("dialog[open]") ||
    document.body.innerText.includes("Not sent. Cancelled."));
  assert.equal(invokes.some(entry => entry.id === "specimen.note"), false);
  await note.press("Enter");
  await page.locator("dialog[open]").waitFor();
});

test("hand-written and described panels share one page and one gate", {timeout: 90000}, async t => {
  const view = await open(t, {init: keepSlots});
  const {page, invokes} = view;
  const specimen = page.locator("section:has(> h2:text-is('Specimen'))");
  const receipts = page.locator("section:has(> h2:text-is('Availability and stop receipts'))");
  const send = page.locator("section:has(> h2:text-is('Send'))");
  const field = (id, name) => specimen.locator(`[data-family="${id}"] [data-field="${name}"]`);
  const press = id => specimen.locator(`button[data-command="${id}"]:not([data-offer])`);
  const dialog = page.locator("dialog[open]");
  const status = page.locator("#command-announcement");
  const sent = id => invokes.filter(entry => entry.id === id || entry.id.startsWith(id + "L") ||
    entry.id.startsWith(id + "I"));

  // All mount, and the page's own script is loaded beside them.
  await press("specimen.echo").waitFor();
  await receipts.getByRole("button", {name: "Look again"}).waitFor();
  await send.getByRole("button", {name: "Plan for checked boards"}).waitFor();
  assert.equal(await page.evaluate(() => typeof window.CCBroadcast?.inspectPlan), "function");

  // The availability check of wire-receipts, held back while the specimen panel is edited.
  const held = view.hold(entry => entry.id === "broadcast.look");
  await receipts.getByRole("button", {name: "Look again"}).click();
  await held.arrived;
  await field("specimen.note", "note").fill("edited meanwhile");
  held.release();
  // Its table calls CCBroadcast.inspectPlan in the page's script for each intent.
  const availability = receipts.locator("table:has(caption:text-is('Last availability check'))");
  await availability.waitFor();
  assert.ok(await availability.locator("tbody tr").count() > 0);

  // The specimen echo is filled before a hand-written review opens, because the dialog is modal.
  for (const [name, value] of [["count", "2"], ["level", "0.25"], ["shape.width", "1"]]) {
    await field("specimen.echo", name).fill(value);
  }
  await field("specimen.echo", "mode").getByLabel("Quiet").check();

  // A hand-written reviewed act: a typed line on COM7.
  await send.getByRole("button", {name: "Plan for checked boards"}).click();
  await send.getByLabel(/^COM7/).check();
  await send.getByLabel("Typed line").fill("help");
  await send.getByRole("button", {name: "Broadcast"}).click();
  await dialog.waitFor();
  const lineAsked = sent("broadcast.line").length;
  assert.equal(lineAsked, 1);

  // A described read is drawn while that review is open, and the dialog stays.
  const echoes = sent("specimen.echo").length;
  await press("specimen.echo").dispatchEvent("click");
  await until(() => sent("specimen.echo").length > echoes, "the echo was not sent");
  await specimen.locator("[data-result='specimen.echo'] [data-path='specimen.echo.text']")
    .getByText("quiet 2").waitFor();
  assert.ok(await dialog.isVisible());

  // A described reviewed act while the hand-written one is under review is refused by the gate.
  await press("specimen.note").dispatchEvent("click");
  await specimen.locator("p[data-family='specimen.note']").getByText(/^Refused\. Still waiting for /).waitFor();
  assert.match(await status.textContent(), /Still waiting for /);
  assert.equal(sent("specimen.note").length, 0);
  assert.ok(await dialog.isVisible());
  await dialog.getByRole("button", {name: "Cancel", exact: true}).click();
  await dialog.waitFor({state: "detached"});
  assert.equal(sent("broadcast.line").length, lineAsked);

  // And the other way: a hand-written reviewed act while the described one is under review.
  await press("specimen.note").click();
  await dialog.waitFor();
  assert.equal(sent("specimen.note").length, 1);
  await send.getByRole("button", {name: "Broadcast"}).dispatchEvent("click");
  await until(async () => /Still waiting for Note\./.test(await status.textContent()),
    "the hand-written act was not refused");
  assert.equal(sent("broadcast.line").length, lineAsked);
  assert.ok(await dialog.isVisible());
  await dialog.getByRole("button", {name: "Cancel", exact: true}).click();
  await dialog.waitFor({state: "detached"});
  assert.equal(sent("specimen.note").filter(entry => entry.decision).length, 0);

  // The described panel fills only its own ids in the shell's request slots.
  const keys = await page.evaluate(() =>
    Object.keys(window.nullObjects.find(item => Object.hasOwn(item, "broadcast.look")) || {}));
  const own = keys.filter(key => key.startsWith("specimen."));
  // Filled, or with nothing to fill, and no secret or typed line among their fields.
  for (const id of ["specimen.echo", "specimen.note", "specimen.stop", "specimen.unsure"]) {
    assert.ok(own.includes(id), id);
  }
  // A field still open, or a secret or a typed line, keeps a command out of the slots.
  for (const id of ["specimen.page", "specimen.refuse", "specimen.file", "specimen.tone",
    "specimen.line", "specimen.lineLab", "specimen.secret", "specimen.leak"]) {
    assert.ok(!own.includes(id), id);
  }
  assert.ok(keys.includes("broadcast.look") && keys.includes("broadcast.sendPlan"));
  assert.deepEqual(keys.filter(key => !key.startsWith("specimen.") && !key.startsWith("broadcast.")), []);
  assert.deepEqual(view.errors, []);
});
