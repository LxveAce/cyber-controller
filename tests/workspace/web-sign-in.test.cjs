"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

function peer() {
  let menus;
  Object.defineProperty(window, "CCMenus", {configurable: true, get: () => menus, set(real) {
    menus = {...real, mount(root, snapshot, ...rest) {
      window.slots = snapshot.requests;
      return real.mount(root, snapshot, ...rest);
    }};
  }});
  window.io = () => {
    const callbacks = {};
    const socket = window.stream = {
      connected: true, retries: 0, watches: 0,
      on(event, fn) { (callbacks[event] ||= []).push(fn); },
      off(event, fn) { callbacks[event] = callbacks[event]?.filter(f => f !== fn); },
      emit(event) { if (event === "watch_workspace_status") this.watches++; },
      disconnect() { this.connected = false; },
      drop() {
        this.disconnect();
        for (const fn of callbacks.disconnect) fn("io server disconnect");
      },
      connect() {
        this.retries++;
        if (this.failOnce) {
          this.failOnce = false;
          for (const fn of callbacks.connect_error) fn();
          return;
        }
        this.succeed();
      },
      succeed() {
        this.connected = true;
        for (const fn of callbacks.connect) fn();
      }
    };
    return socket;
  };
  const send = window.fetch;
  window.fetch = async (...args) => {
    const reply = await send(...args);
    if (window.lose && reply.url.endsWith("/api/work/invoke") &&
        new Headers(args[1]?.headers).has("X-Workspace-Decision")) throw Error("lost");
    return reply;
  };
}

const current = " test current ", next = " test replacement ";
const path = "/work/settings/access";
const begin = (t, suffix = "") => open(t, {path: path + suffix, hasTouch: true, init: peer,
  server: "tests.workspace.web_sign_in_shell"});
const panel = page => page.locator('section:has([data-result="access.webStatus"])').last();
const press = (button, touch) => touch ? button.tap() : button.press("Enter");
const save = page => panel(page).locator('[data-command="access.login"]');
const secrets = page => panel(page).locator('input[type=password]');
const empty = async page => assert.deepEqual(await secrets(page).evaluateAll(nodes =>
  nodes.map(node => node.value)), ["", "", "", ""]);

async function fill(page) {
  const area = panel(page);
  await area.locator('[data-field="username"]').fill("second");
  await secrets(page).nth(0).fill(current);
  await secrets(page).nth(1).fill(next);
  await secrets(page).nth(2).fill(next);
}

async function answer(page, name, touch) {
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /staged files/);
  assert.doesNotMatch(await dialog.innerHTML(), /test current|test replacement/);
  await empty(page);
  await press(dialog.getByRole("button", {name, exact: true}), touch);
  await dialog.waitFor({state: "hidden"});
}

for (const width of [390, 1280]) {
  test("Login and reset at " + width, async t => {
    const view = await begin(t, width === 390 ? "?pane=setup" : "");
    const {page, invokes} = view;
    await page.setViewportSize({width, height: 900});
    const area = panel(page);
    await area.getByText("first", {exact: true}).waitFor();
    await fill(page);
    await press(save(page), width === 390);
    await answer(page, "Cancel", width === 390);
    await empty(page);
    const start = await page.evaluate(() => stream.watches);
    const url = page.url();
    for (const login of [true, false]) {
      const id = login ? "access.login" : "access.reset";
      const button = login ? save(page) : area.locator('[data-command="access.reset"]');
      const touch = login === (width === 390);
      if (login) await fill(page);
      else await secrets(page).last().fill(next);
      const held = view.hold(e => e.id === id && e.decision);
      await button.evaluate(el => { el.scrollIntoView({block: "center"}); el.focus(); });
      const before = await page.locator("#document").evaluate(el => el.scrollTop);
      assert.ok(before > 0);
      await press(button, touch);
      await answer(page, "Confirm", touch);
      const response = await held.arrived;
      assert.equal(response.status, 200, JSON.stringify(response.reply));
      if (login) await page.evaluate(() => stream.drop());
      held.release();
      await area.getByText(login ? /Web login saved/ : /Saved password removed/).first().waitFor();
      if (!login) await page.evaluate(() => stream.drop());
      await page.waitForFunction(n => stream.retries >= n, login ? 1 : 2);
      await area.getByText("second", {exact: true}).waitFor();
      await empty(page);
      assert.equal(page.url(), url);
      assert.equal(await page.locator("#document").evaluate(el => el.scrollTop), before);
      await area.getByText("Live updates reconnected.", {exact: true}).waitFor();
      assert.equal(await button.evaluate(el => el === document.activeElement), true);
      assert.equal(invokes.filter(e => e.id === id && e.decision).length, 1);
      assert.equal(await page.evaluate(() => stream.retries), login ? 1 : 2);
      assert.equal(await page.evaluate(() => stream.watches), start + (login ? 1 : 2));
    }
    assert.equal(new Set(invokes.map(e => e.documentId)).size, 1);
    assert.ok(invokes.filter(e => e.id === "access.webStatus").length >= 3);
    assert.deepEqual(view.errors, []);
    await area.locator("summary").click();
    const surfaces = await page.evaluate(() => [document.body.innerHTML, slots,
      location.href, {...localStorage}, {...sessionStorage}]);
    assert.doesNotMatch(JSON.stringify([surfaces, view.consoled, invokes.map(e => e.reply)]),
      /test current|test replacement/);
    if (process.env.WEB_LOGIN_PROOF) {
      await page.setViewportSize({width, height: 1850});
      await area.screenshot({path: process.env.WEB_LOGIN_PROOF + "/access-" + width + ".png"});
    }
  });
}

test("A failed poll followed by a connection clears the reconnect warning", async t => {
  const {page, invokes} = await begin(t);
  await fill(page);
  const start = await page.evaluate(() => {
    stream.failOnce = true;
    stream.drop();
    return stream.watches;
  });
  await save(page).press("Enter");
  await answer(page, "Confirm", false);
  await page.waitForFunction(() => stream.retries === 1 && !stream.connected);
  await page.evaluate(() => stream.succeed());
  const words = await panel(page).innerText();
  assert.doesNotMatch(words, /could not reconnect/);
  assert.match(words, /Live updates reconnected/);
  assert.equal(await page.evaluate(() => stream.watches), start + 1);
  assert.equal(invokes.filter(e => e.id === "access.login" && e.decision).length, 1);
});

test("A network viewer can refresh web sign-in status by key at 390", async t => {
  const view = await begin(t);
  const {page} = view;
  await page.setViewportSize({width: 390, height: 1400});
  await view.tell("network");
  await page.reload();
  const area = panel(page);
  await area.getByText("Open to the network", {exact: true}).waitFor();
  const reason = "While the server is open to the network, this page only shows. " +
    "To change the web login, use the older Settings page at the computer running the app, under Remote Access.";
  await area.getByText(reason, {exact: true}).waitFor();
  const reply = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
    r.request().postDataJSON().id === "access.webStatus");
  await area.getByRole("button", {name: "Refresh", exact: true}).press("Enter");
  assert.equal((await reply).status(), 200);
  assert.equal(await secrets(page).count(), 0);
  assert.equal(await area.getByRole("button", {name: /Save|Forget/}).count(), 0);
  assert.deepEqual(view.errors, []);
  if (process.env.WEB_LOGIN_PROOF) {
    await area.screenshot({path: process.env.WEB_LOGIN_PROOF + "/access-network-390.png"});
  }
});

test("Lost change is never repeated and passwords leave with the operator", async t => {
  const {page, invokes} = await begin(t);
  await fill(page);
  await page.evaluate(() => { window.lose = true; });
  await save(page).press("Enter");
  await answer(page, "Confirm", false);
  await panel(page).getByText("Change uncertain. Check sign-in before trying again.").waitFor();
  assert.equal(invokes.filter(e => e.id === "access.login" && e.decision).length, 1);
  await fill(page);
  const values = await page.evaluate(() => {
    const inputs = [...document.querySelectorAll('input[type="password"]')];
    const boot = JSON.parse(document.getElementById("workspace-config").textContent)[0];
    workspace.update({documentId: boot.documentId, revision: boot.revision, role: "viewer"});
    return inputs.map(el => el.value);
  });
  assert.ok(values.every(value => !value));
});

test("Leaving clears an unfinished password", async t => {
  const {page} = await begin(t);
  await fill(page);
  assert.deepEqual(await secrets(page).evaluateAll(inputs => {
    const filled = inputs.filter(el => el.value).length;
    window.dispatchEvent(new Event("pagehide"));
    return [filled, inputs.every(el => !el.value && !el.isConnected)];
  }), [3, true]);
});
