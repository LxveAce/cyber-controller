"use strict";

// The review of a command that takes a secret. The app names the secret fields in the reply
// that asks for the review, so the dialog needs no description and opens at once.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const LEAK = {command: "help", password: "longpassword", port: "COM7", echo: "result"};

async function until(check, what) {
  for (let tries = 0; !await check(); tries++) {
    assert.ok(tries < 100, what);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

const settle = () => new Promise(resolve => setTimeout(resolve, 300));

for (const mode of ["fail", "hold"]) {
  test("a secret is withheld from its review while the description is " +
      (mode === "fail" ? "refused" : "held back"), {timeout: 60000}, async t => {
    const view = await open(t, {describe: "fail"});
    const {page} = view;
    view.describe = mode;
    const asked = view.described;
    await page.evaluate(request => { window.sent = workspace.attempt("specimen.leak", request); }, LEAK);
    const dialog = page.locator("dialog[open]");
    await dialog.waitFor({timeout: 5000});
    const text = await dialog.textContent();
    assert.doesNotMatch(text, /longpassword/);
    assert.match(text, /"password": "\[withheld\]"/);
    // The person confirms this line on this board, so both are there to read.
    assert.match(text, /"command": "help"/);
    assert.match(text, /"port": "COM7"/);
    assert.equal(view.described, asked);
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    assert.equal(await page.evaluate(async () => (await window.sent).state), "done");
    assert.deepEqual(view.invokes.map(entry => [entry.request, !!entry.decision]), [[LEAK, false], [LEAK, true]]);
    assert.deepEqual(view.errors, []);
  });
}

// Drops the names of the secret fields from every reply that asks for a review.
function dropNames() {
  const send = window.fetch;
  window.fetch = async (...given) => {
    const response = await send(...given);
    if (response.status !== 428) return response;
    const {withheld, ...rest} = await response.json();
    window.dropped = withheld;
    return Response.json(rest, {status: 428});
  };
}

test("a review reply that names no secret fields withholds none", {timeout: 60000}, async t => {
  const view = await open(t, {init: dropNames});
  const {page} = view;
  await page.evaluate(() => { window.sent = workspace.attempt("specimen.note", {note: "hello"}); });
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor({timeout: 5000});
  assert.deepEqual(await page.evaluate(() => window.dropped), []);
  assert.match(await dialog.textContent(), /"note": "hello"/);
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  assert.equal(await page.evaluate(async () => (await window.sent).state), "done");
  assert.deepEqual(view.errors, []);
});

// Keeps the context the shell gives its dock, which is the one every hand-written panel has:
// a panel whose request changed says so through its emit.
function keepShell() {
  let held;
  Object.defineProperty(window, "CCDock", {configurable: true, get: () => held, set(value) {
    held = {...value, mount(host, context, ...rest) {
      window.shell = context;
      return value.mount(host, context, ...rest);
    }};
  }});
}

// What can end a review before it is answered.
const ENDS = {
  "a stop": page => page.evaluate(() => { workspace.invoke("specimen.stop", {}); }),
  "an edited request": page => page.evaluate(() => { shell.emit("cancelConfirmation"); }),
  "a page change": (page, documentId) => page.evaluate(documentId => {
    workspace.update({documentId, revision: Number.MAX_SAFE_INTEGER});
  }, documentId),
  "leaving the page": page => page.evaluate(() => { window.dispatchEvent(new Event("pagehide")); })
};

for (const [name, end] of Object.entries(ENDS)) {
  test(name + " as the review opens leaves no dialog behind", {timeout: 60000}, async t => {
    const view = await open(t, {describe: "fail", init: keepShell});
    const {page, invokes} = view;
    const dialogs = () => page.locator("dialog[open]").count();
    const attempt = () => page.evaluate(request => {
      window.sent = workspace.attempt("specimen.leak", request);
    }, LEAK);
    const leaks = () => invokes.filter(entry => entry.id === "specimen.leak");

    // Just after the reply: whatever is drawn or still waited for goes with the review.
    view.describe = "hold";
    const asked = view.described;
    await attempt();
    await until(async () => await dialogs() || view.described > asked, "the review did not start");
    await end(page, leaks()[0].documentId);
    await until(async () => !await dialogs(), "the review outlived " + name);
    view.letDescribe();
    await settle();
    assert.equal(await dialogs(), 0, "a dialog opened after " + name);
    assert.equal(leaks().filter(entry => entry.decision).length, 0);
    assert.deepEqual(view.errors, []);
  });

  test(name + " before the review arrives leaves no dialog behind", {timeout: 60000}, async t => {
    const view = await open(t, {init: keepShell});
    const {page, invokes} = view;
    const held = view.hold(entry => entry.id === "specimen.leak");
    await page.evaluate(request => { window.sent = workspace.attempt("specimen.leak", request); }, LEAK);
    const {status, documentId} = await held.arrived;
    assert.equal(status, 428);
    await end(page, documentId);
    held.release();
    await settle();
    assert.equal(await page.locator("dialog[open]").count(), 0, "a dialog opened after " + name);
    assert.equal(invokes.filter(entry => entry.decision).length, 0);
    assert.deepEqual(view.errors, []);
  });
}

test("a review shows its whole text on a narrow page", {timeout: 60000}, async t => {
  const view = await open(t);
  const {page} = view;
  await page.setViewportSize({width: 390, height: 800});
  const request = {...LEAK, command: "words of a long line ".repeat(8) + "x".repeat(120)};
  await page.evaluate(request => { window.sent = workspace.attempt("specimen.leak", request); }, request);
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor();
  assert.match(await dialog.textContent(), /words of a long line .*x{120}/);
  assert.deepEqual(await dialog.evaluate(el => [el, ...el.querySelectorAll("pre")]
    .filter(box => box.scrollWidth > box.clientWidth).map(box => box.textContent)), []);
  const edge = await dialog.evaluate(el => {
    const range = document.createRange();
    range.selectNodeContents(el);
    return Math.max(...[...range.getClientRects()].map(rect => rect.right));
  });
  assert.ok(edge <= 390, `the text ends at ${edge}`);
  await dialog.getByRole("button", {name: "Cancel", exact: true}).click();
  assert.equal(await page.evaluate(async () => (await window.sent).state), "refused");
  assert.deepEqual(view.errors, []);
});
