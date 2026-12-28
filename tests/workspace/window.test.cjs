"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const view = require(path.join(workspace, "kit/window.js"));
const { createRegistry } = require(path.join(workspace, "kit/registry.js"));
const manifest = JSON.parse(read("kit/window.json"));
const scan = JSON.parse(read("pages/devices/inventory.json")).commands.find(c => c.id === "inventory.scan");
const commands = [...manifest.commands, scan];
const snapshot = { version: 1, revision: "commands-1", commands, disabled: {} };
const catalog = {
  pages: [...new Set(commands.map(c => c.page))], handlers: commands.map(c => c.handler),
  roles: ["viewer", "operator"], contexts: ["document", "startup", "close"], capabilities: [],
};
const idle = { requested: false, waiting: false, may_close: false, error: "", work: [] };
const image = { kind: "OS image", target: "Sample drive", phase: "writing", stoppable: false,
  consequence: "The drive may be incomplete and need another write." };
const busy = { ...idle, requested: true, work: [image] };
const board = {kind: "flash", target: "Workshop board", relation: "on", phase: "writing",
  consequence: "The board may be left without working firmware.", stoppable: false};

async function workspaceClose(t, host, role, {touch = false} = {}) {
  const {openWorkspace} = require("./open-workspace.cjs");
  const {page, errors, snapshot} = await openWorkspace(t, host, role, {touch});
  if (!touch) {
    await page.clock.install();
    await page.clock.pauseAt(new Date(Date.now() + 60000));
  }
  await page.addInitScript(() => {
    const fetch = window.fetch;
    window.answers = [];
    window.closeReads = 0;
    window.fetch = async (url, options) => {
      if (url === "/api/desktop-close/status") closeReads++;
      const response = await fetch(url, options);
      if (String(url).startsWith("/api/desktop-close/")) {
        const json = response.json.bind(response);
        response.json = async () => {
          const answer = await json();
          answers.push(url.split("/").pop());
          return answer;
        };
      }
      return response;
    };
  });
  const calls = [];
  let status = idle;
  await page.route("**/api/desktop-close/*", async route => {
    const req = route.request();
    const verb = req.url().split("/").pop();
    assert.equal(req.method(), "POST");
    assert.ok(req.headers()["x-csrf-token"]);
    calls.push([verb, req.postDataJSON()]);
    if (verb === "dismiss") status = idle;
    if (verb === "request") status = {...busy, work: [board]};
    if (verb === "when-safe") status = {...status, waiting: true};
    if (verb === "end-now") status = {...status, may_close: true};
    return route.fulfill({json: status});
  });
  async function open(slug = "settings/preferences") {
    await page.goto("/work/" + slug);
    await page.waitForFunction(() => typeof window.workspace?.invoke === "function");
    assert.deepEqual(errors, []);
  }
  await open();
  const dialog = page.locator("dialog.ws-window[open]");
  const button = name => dialog.getByRole("button", {name});
  async function poll() {
    const before = await page.evaluate(() => ({answers: answers.length, reads: closeReads}));
    await page.clock.runFor(500);
    assert.equal(await page.evaluate(() => closeReads), before.reads + 1, "one status read in 500 ms");
    await page.waitForFunction(n => answers.length > n, before.answers);
  }
  return {page, calls, dialog, button, open, poll, snapshot, set(value) { status = value; }};
}

test("a refused window close reaches the workspace without a second close request", async t => {
  const {page, calls, dialog, set, poll, button} = await workspaceClose(t, "webview", "operator");
  assert.equal(await page.evaluate(() => typeof CCWindow), "object");
  assert.equal(await page.locator("dialog.ws-window").count(), 1, "close view mounted");
  await page.waitForFunction(() => answers.length === 1);
  set({...busy, work: [board]});
  await poll();
  assert.equal(await dialog.count(), 1);
  assert.deepEqual(calls, [["status", {}], ["status", {}]]);
  assert.match(await dialog.textContent(), /Work is still running/);
  assert.match(await dialog.textContent(), /flash on Workshop board/);
  assert.ok((await dialog.textContent()).includes("Work that does not write is stopped now. A write goes on to its end. You cannot go back to work in between."));
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Keep the app open");
  await button("Close when").focus();
  await poll();
  assert.equal(await button("Close when").evaluate(node => node === document.activeElement), true);
  await page.keyboard.press("Control+q");
  assert.equal(calls.length, 3);
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  assert.deepEqual(calls.at(-1), ["dismiss", {}]);
});

test("a touch can back out or stop a review, and two confirmations send once", async t => {
  const {page, calls, dialog, button} = await workspaceClose(t, "webview", "operator", {touch: true});
  let stops = 0;
  await page.route("**/api/broadcast/intent", route => {
    stops++;
    return route.fulfill({json: {}});
  });
  await page.keyboard.press("Control+q");
  await dialog.waitFor();
  const end = button("End this work");
  const yes = button("Yes, end");
  if (process.env.WINDOW_PICTURES) {
    for (const width of [390, 1280]) {
      await page.setViewportSize({width, height: width === 390 ? 844 : 800});
      for (const view of ["question", "review"]) {
        if (view === "review") await end.tap();
        assert.ok(await dialog.evaluate(d => {
          const r = d.getBoundingClientRect();
          return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight &&
            d.scrollWidth <= d.clientWidth && document.documentElement.scrollWidth <= innerWidth;
        }));
        await page.screenshot({path: path.join(process.env.WINDOW_PICTURES, view + "-" + width + ".png")});
      }
      await button("Go back").tap();
    }
  }
  await end.tap();
  assert.match(await dialog.innerText(), /The app will not be there to show how it ends./);
  assert.equal(await button("Go back").evaluate(node => node === document.activeElement), true);
  await button("STOP ALL").tap();
  await end.waitFor();
  await page.waitForFunction(() => document.querySelector("#receipts").hidden === false);
  await end.tap();
  const check = page.waitForRequest("**/api/desktop-close/status");
  const release = Promise.withResolvers();
  await page.route("**/api/desktop-close/status", async route => {
    await release.promise;
    await route.fallback();
  });
  await yes.tap();
  await check;
  await yes.evaluate(node => node.click());
  release.resolve();
  await dialog.waitFor({state: "hidden"});
  assert.equal(stops, 1);
  assert.equal(calls.filter(([verb]) => verb === "end-now").length, 1);
  assert.deepEqual(calls.slice(-2), [["status", {}], ["end-now", {confirm: "end-this-work", work: [{...board, job: ""}]}]]);
});

test("a late answer cannot end work after fallback permission is withdrawn", async t => {
  const {page, calls, dialog, button} = await workspaceClose(t, "fallback", "operator");
  await page.getByRole("menuitem", {name: "File", exact: true}).click();
  await page.getByRole("menuitem", {name: /^Quit/}).click();
  await button("End this work").click();
  const check = page.waitForRequest("**/api/desktop-close/status");
  const release = Promise.withResolvers();
  await page.route("**/api/desktop-close/status", async route => {
    await release.promise;
    await route.fallback();
  });
  await button("Yes, end").click();
  await check;
  assert.ok(await page.evaluate(() => {
    const [{documentId, revision, capabilities}] = JSON.parse(document.querySelector("#workspace-config").textContent);
    return workspace.update({documentId, revision, role: "viewer"}) &&
      workspace.update({documentId, revision, capabilities: {...capabilities, canQuitFallback: false}}) &&
      workspace.update({documentId, revision: revision + 1});
  }));
  release.resolve();
  await page.waitForFunction(() => answers.at(-1) === "status");
  assert.equal(await dialog.count(), 0);
  await page.getByRole("menuitem", {name: "File", exact: true}).click();
  assert.equal(await page.getByRole("menuitem", {name: /^Quit/}).count(), 0);
  const count = calls.length;
  await page.clock.runFor(1500);
  assert.equal(calls.length, count);
  assert.equal(calls.some(([verb]) => verb === "end-now"), false);
});

test("classic fallback File > Quit keeps the browser shortcut and returns focus after dismissal", async t => {
  const {page, calls} = await workspaceClose(t, "fallback", "operator");
  await page.route("**/static/**", route => {
    const file = new URL(route.request().url()).pathname.slice("/static/".length);
    if (file === "desktop_close_notice.js" || file.endsWith(".css")) return route.fallback();
    return route.fulfill({contentType: "application/javascript", body: ""});
  });
  await page.goto("/reform?workspace=legacy");
  const summary = page.locator("[data-desktop-file] summary");
  const question = page.locator("#desktop-close-notice");
  await page.keyboard.press("Control+q");
  assert.equal(calls.filter(([name]) => name === "request").length, 0);
  await summary.click();
  await page.locator("[data-desktop-file] button").click();
  await question.waitFor();
  assert.match(await question.innerText(), /Workshop board/);
  await question.getByText("End this work and close now", {exact: true}).click();
  await question.getByText("Go back").click();
  await question.getByText("Keep the app open").click();
  await question.waitFor({state: "hidden"});
  assert.equal(await summary.evaluate(node => node === document.activeElement), true);
  assert.deepEqual(calls.filter(([verb]) => verb !== "status"), [["request", {}], ["dismiss", {}]]);
  await page.route("**/api/desktop-close/status", route => route.fulfill({status: 401}));
  await page.clock.runFor(500);
  await summary.waitFor({state: "hidden"});
});

test("a denied fallback status removes Quit and stops polling", async t => {
  const {page} = await workspaceClose(t, "fallback", "operator");
  await page.waitForFunction(() => answers.length === 1);
  await page.route("**/api/desktop-close/status", route => route.fulfill({status: 404}));
  await page.clock.runFor(500);
  await page.locator(".ws-window").waitFor({state: "detached"});
  await page.getByRole("menuitem", {name: "File", exact: true}).click();
  assert.equal(await page.getByRole("menuitem", {name: /^Quit/}).count(), 0);
  await page.clock.runFor(1500);
  assert.equal(await page.evaluate(() => closeReads), 2);
});

for (const [host, role] of [["qtwebengine", "viewer"], ["webview", "viewer"],
  ["qtwebengine", "operator"], ["fallback", "operator"], ["fallback", "viewer"], ["browser", "operator"]]) {
  test(`File menu and close permission for ${role} in ${host}`, async t => {
    const {page, calls, dialog, button, snapshot, open} = await workspaceClose(t, host, role);
    const file = page.getByRole("menuitem", {name: "File", exact: true});
    const quit = page.getByRole("menuitem", {name: /^Quit/});
    const native = host !== "browser" && host !== "fallback";
    if (!native) {
      await page.keyboard.press("Control+q");
      assert.equal(calls.filter(([action]) => action === "request").length, 0);
      assert.deepEqual(snapshot().commands.filter(c => c.id.startsWith("window.")).map(c => c.id),
        host === "browser" ? [] : role === "viewer" ? ["window.quit"] : ["window.end", "window.quit"]);
    }
    await file.click();
    if (host === "browser") {
      assert.equal(await quit.count(), 0);
      await page.clock.runFor(1500);
      assert.deepEqual(calls, []);
      assert.equal(await page.locator(".ws-window").count(), 0);
      return;
    }
    await quit.click();
    await dialog.waitFor();
    assert.equal(await button("End this work").count(), role === "viewer" ? 0 : 1);
    await button("Keep the app open").click();
    await dialog.waitFor({state: "hidden"});
    assert.equal(await file.evaluate(node => node === document.activeElement), true);
    await open("devices/inventory");
    if (native) {
      await page.keyboard.press("Control+q");
      await page.keyboard.press("Control+q");
    } else {
      await file.click();
      await quit.click();
    }
    await button("Close when").click();
    await page.waitForFunction(() => answers.includes("when-safe"));
    assert.equal(await button("Keep the app open").isDisabled(), true);
    await page.keyboard.press("Escape");
    assert.equal(await dialog.count(), 1);
    await page.evaluate(() => workspace.destroy());
    const count = calls.length;
    await page.clock.runFor(1500);
    assert.equal(await page.locator(".ws-window").count(), 0);
    assert.equal(calls.length, count);
    assert.deepEqual(calls.filter(([name]) => name !== "status"),
      [["request", {}], ["dismiss", {}], ["request", {}], ["when-safe", {}]]);
  });
}

test("a new question waits for the other modal and uses the newest work", async t => {
  const {page, dialog, set, poll, button} = await workspaceClose(t, "webview", "operator");
  await page.waitForFunction(() => answers.length === 1);
  await page.evaluate(() => {
    const other = document.createElement("dialog");
    other.id = "other";
    document.body.append(other);
    other.showModal();
  });
  set(busy);
  await poll();
  assert.equal(await dialog.count(), 0);
  set({...busy, work: [board]});
  await poll();
  await page.evaluate(() => document.querySelector("#other").close());
  await poll();
  assert.match(await dialog.textContent(), /Workshop board/);
  assert.doesNotMatch(await dialog.textContent(), /Sample drive/);
  set({...busy, work: [], error: "The wait expired."});
  await poll();
  assert.match(await dialog.textContent(), /Close did not finish. The wait expired. The app is still open./);
  assert.equal(await button("Keep waiting").count(), 1);
  assert.equal(await button("End this work").count(), 1);
  set({...busy, work: [{...image, phase: "stopped", consequence: "Nothing was written to this drive."}]});
  await poll();
  assert.match(await dialog.textContent(), /Nothing was written to this drive./);
  assert.match(await dialog.textContent(), /Work has ended./);
  assert.equal(await button("Close now").count(), 1);
  assert.equal(await button("End this work").count(), 0);
  await button("Close now").click();
  await page.waitForFunction(() => answers.at(-1) === "when-safe");
});

test("a failed final check does not retry End, and a new phase needs a fresh review", async t => {
  const {page, calls, dialog, set, poll, button} = await workspaceClose(t, "webview", "operator");
  await page.waitForFunction(() => answers.length === 1);
  set(busy);
  await poll();
  await button("End this work").click();
  set({...busy, work: [{...image, phase: "read-back"}]});
  const before = calls.length;
  await button("Yes, end").click();
  await page.waitForFunction(n => answers.length > n, before);
  assert.deepEqual(calls.slice(before), [["status", {}]]);
  assert.match(await dialog.innerText(), /Work changed/);
  await button("End this work").click();
  await page.route("**/api/desktop-close/status", route => route.fulfill({json: {}}), {times: 1});
  await button("Yes, end").click();
  await dialog.getByText(/Could not confirm the request to end/).waitFor();
  assert.equal(await button("End this work").count(), 0);
  await poll();
  assert.equal(await button("End this work").count(), 1);
  assert.equal(calls.some(([name]) => name === "end-now"), false);
});

test("another job in the place of a reviewed one needs a new decision", async t => {
  const {page, calls, dialog, set, poll, button} = await workspaceClose(t, "webview", "operator");
  await page.waitForFunction(() => answers.length === 1);
  set({...busy, work: [{...board, job: "a1"}]});
  await poll();
  await button("End this work").click();
  set({...busy, work: [{...board, job: "b2"}]});
  await button("Yes, end").click();
  await dialog.getByText(/Work changed/).waitFor();
  assert.equal(calls.some(([name]) => name === "end-now"), false);
  await button("End this work").click();
  await button("Yes, end").click();
  await dialog.waitFor({state: "hidden"});
  assert.deepEqual(calls.at(-1), ["end-now", {confirm: "end-this-work", work: [{...board, job: "b2"}]}]);
});

test("the keyboard reads the whole work list before it ends the work", async t => {
  const {page, calls, dialog, button, set, poll} = await workspaceClose(t, "webview", "operator");
  await page.waitForFunction(() => answers.length === 1);
  await page.setViewportSize({width: 1280, height: 800});
  const work = Array.from({length: 14}, (_, n) => ({...board, target: "SIM-" + n, job: "j" + n}));
  set({...busy, work});
  await page.route("**/api/desktop-close/request", route => route.fulfill({json: {...busy, work}}));
  const list = dialog.getByRole("region", {name: "Work is still running"});
  const at = async (node, name) => assert.ok(await node.evaluate(n => n === document.activeElement), name);
  await page.keyboard.press("Control+q");
  await dialog.waitFor();
  await at(button("Keep the app open"), "Keep");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  const ring = {"STOP ALL": button("STOP ALL"), list, "Go back": button("Go back"), Yes: button("Yes, end")};
  await at(ring["Go back"], "first focus");
  for (const [keys, names] of [["Tab", ["Yes", "STOP ALL", "list", "Go back"]],
    ["Shift+Tab", ["list", "STOP ALL", "Yes", "Go back", "list"]]]) {
    for (const name of names) {
      await page.keyboard.press(keys);
      await at(ring[name], `${keys} to ${name}`);
    }
  }
  const lastRow = () => {
    const box = document.querySelector(".ws-window-content").getBoundingClientRect();
    const row = [...document.querySelectorAll(".ws-window-work")].at(-1).getBoundingClientRect();
    return row.top >= box.top && row.bottom <= box.bottom;
  };
  assert.equal(await page.evaluate(lastRow), false);
  await page.keyboard.press("End");
  await page.waitForFunction(lastRow);
  // The same jobs in another order draw the rows again.
  for (const rows of [work, [work[1], work[0], ...work.slice(2)]]) {
    set({...busy, work: rows});
    await poll();
    assert.ok(await page.evaluate(lastRow));
    await at(list, "the list after a status");
  }
  if (process.env.WINDOW_PICTURES) {
    await page.screenshot({path: path.join(process.env.WINDOW_PICTURES, "review-list-1280.png")});
  }
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Space");
  await dialog.waitFor({state: "hidden"});
  const ended = calls.filter(([verb]) => verb === "end-now");
  assert.equal(ended.length, 1);
  assert.deepEqual(ended[0][1].work.map(row => row.job).sort(), work.map(row => row.job).sort());
});

async function classicClose(t, options) {
  const made = await workspaceClose(t, "webview", "operator", options);
  await made.page.route("**/static/**", route => {
    const file = new URL(route.request().url()).pathname.slice("/static/".length);
    if (file === "desktop_close_notice.js" || file.endsWith(".css")) return route.fallback();
    return route.fulfill({contentType: "application/javascript", body: ""});
  });
  await made.page.goto("/reform?workspace=legacy");
  await made.page.waitForFunction(() => answers.length === 1);
  const question = made.page.locator("#desktop-close-notice");
  return {...made, question, press: name => question.getByRole("button", {name})};
}

test("classic: a write that begins under a held Space is not ended by letting go", async t => {
  const {page, calls, question, press, set, poll} = await classicClose(t);
  const reading = {...board, phase: "reading", job: "a1",
    consequence: "This work can stop before writing to the board."};
  set({...busy, work: [reading]});
  await poll();
  await press("End this work").click();
  await press("Yes, end").focus();
  await page.keyboard.down("Space");
  set({...busy, work: [{...board, job: "a1"}]});
  await poll();
  await page.keyboard.down("Space");
  await page.keyboard.up("Space");
  assert.match(await question.innerText(), /Work changed/);
  assert.equal(await press("Yes, end").count(), 0);
  assert.equal(calls.some(([name]) => name !== "status"), false);
});

test("classic: the answers stay in reach below ten jobs", async t => {
  const {page, question, press, set, poll} = await classicClose(t);
  set({...busy, work: Array.from({length: 10}, (_, n) => ({...board, target: "SIM-" + n, job: "j" + n}))});
  await poll();
  for (const [width, height] of [[390, 844], [1280, 800]]) {
    await page.setViewportSize({width, height});
    for (const [name, picture] of [["End this work", "question"], ["Yes, end", "review"]]) {
      const seen = await press(name).evaluate(node => {
        const box = node.getBoundingClientRect();
        return box.top >= 0 && box.bottom <= innerHeight &&
          node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
      });
      assert.ok(seen, name + " at " + width);
      if (process.env.WINDOW_PICTURES) {
        await page.screenshot({path: path.join(process.env.WINDOW_PICTURES, `classic-${picture}-${width}.png`)});
      }
      if (picture === "question") await press(name).click();
    }
    const rows = question.locator("#desktop-close-confirm-words");
    assert.ok(await rows.evaluate(node => { node.scrollTop = node.scrollHeight; return node.scrollTop > 0; }));
    await press("Go back").click();
  }
});

test("the review keeps Yes focused as jobs end, but a changed job needs another decision", async t => {
  const {page, calls, dialog, set, poll, button} = await workspaceClose(t, "webview", "operator");
  await page.waitForFunction(() => answers.length === 1);
  const reading = {...board, phase: "reading", stoppable: true,
    consequence: "This work can stop before writing to the board."};
  const other = {...image, target: "Drive B"};
  set({...busy, work: [reading, image, other]});
  await poll();
  await button("End this work").click();
  await page.keyboard.press("Escape");
  await button("End this work").click();
  set({...busy, work: [board, image, other]});
  await poll();
  assert.match(await dialog.textContent(), /Work changed. Check status before ending it./);
  await poll();
  await button("End this work").click();
  const yes = button("Yes, end");
  await yes.focus();
  assert.ok(await page.evaluate(() => {
    const [{documentId, revision}] = JSON.parse(document.querySelector("#workspace-config").textContent);
    return workspace.update({documentId, revision: revision + 1});
  }));
  await page.keyboard.press("Enter");
  assert.equal(calls.some(([name]) => name === "end-now"), false);
  for (const work of [[image, board], [board]]) {
    set({...busy, work});
    await poll();
    assert.equal(await dialog.locator(".ws-window-work").count(), work.length);
    assert.equal(await yes.count(), 1);
    assert.equal(await yes.evaluate(node => node === document.activeElement), true);
  }
  await page.keyboard.press("Space");
  await dialog.waitFor({state: "hidden"});
  assert.deepEqual(calls.slice(-2), [["status", {}], ["end-now", {confirm: "end-this-work", work: [{...board, job: ""}]}]]);
  assert.match(await page.locator(".ws-window-status").textContent(), /Closing Cyber Controller/);
});

test("the window manifest identifies an approved shared workspace module", () => {
  const routes = JSON.parse(read("kit/routes.json"));
  assert.equal(manifest.version, routes.version);
  assert.equal(manifest.slug, "window");
  assert.ok(routes.kit.includes(manifest.slug));
  assert.equal(manifest.page ?? null, null);
});

test("the registry restricts Quit by host and ending work by role, review area and revision", () => {
  const registry = createRegistry(snapshot, catalog);
  const state = { documentId: "inventory", revision: 7, role: "operator", host: "webview", context: "close" };
  const event = { documentId: "inventory", revision: 7, id: "window.end", request: {},
    registryRevision: registry.revision };
  assert.equal(registry.resolve(event, state).confirmation, "required");
  assert.deepEqual(registry.resolve(event, state).dangerClass, ["WRITES"]);
  assert.throws(() => registry.resolve(event, { ...state, revision: 8 }), /stale/);
  assert.ok(registry.reason("window.end", { ...state, role: "viewer" }));
  assert.ok(registry.reason("window.end", { ...state, context: "global" }));
  assert.ok(registry.reason("window.quit", { ...state, host: "browser" }));
  assert.equal(registry.reason("window.quit", { ...state, host: "qtwebengine" }), null);
  assert.equal(registry.reason("window.quit", { ...state, role: "viewer" }), null);
  assert.ok(registry.reason("window.backup", state));
});

test("close decisions copy work and reject partial or malformed replies", () => {
  const source = structuredClone(busy);
  const result = view.decision(source);
  source.work[0].phase = "stopped";
  assert.equal(result.work[0].phase, "writing");
  assert.throws(() => { result.work[0].target = "different"; }, TypeError);
  assert.throws(() => view.decision({ requested: true, work: [] }));
  assert.throws(() => view.decision({ ...busy, work: [{ ...image, stoppable: "no" }] }));
  assert.throws(() => view.decision({ ...idle, may_close: 1 }));
});

test("a stopped job, raw write and stop request have distinct consequences", () => {
  assert.equal(view.workText(image, false), image.consequence);
  const notice = read("../static/desktop_close_notice.js");
  const raw = notice.match(/This raw write has no stop[^"]+reached\./)[0];
  const stop = notice.match(/The app will ask it to stop[^"]+reached\./)[0];
  const repair = "The board may not start until it is flashed again, and it can be flashed again.";
  assert.ok(read("../../../core/flash_engine.py").replace(/"\s+"/g, "").includes(repair));
  const facts = read("../server_lifecycle.py");
  for (const [kind, phase, sentence, extra] of [
    ["OS image", "writing", image.consequence, raw],
    ["OS image", "read-back", image.consequence, raw],
    ["OS image", "checking", "This work can stop before writing to the drive.", ""],
    ["flash", "writing", board.consequence, repair + " " + stop],
    ["restore", "unknown", board.consequence, repair + " " + stop],
    ["erase", "writing", "The erase may still be running on the chip.", stop],
    ["flash", "reading", "This work can stop before writing to the board.", stop],
    ["qFlipper backup", "unknown", "The backup folder would be left incomplete.", stop],
  ]) {
    assert.ok(facts.includes(sentence));
    const item = {kind, phase, consequence: sentence};
    assert.equal(view.workText(item, false), sentence);
    assert.equal(view.workText(item, true), [sentence, extra].filter(Boolean).join(" "));
  }
  const stopped = { ...image, phase: "stopped", consequence: "Nothing was written." };
  assert.equal(view.workText(stopped, true), stopped.consequence);
});

test("desktop aliases leave browser, terminal, composition and modified keys alone", () => {
  const key = { key: "q", ctrlKey: true, target: { closest: () => null } };
  assert.equal(view.shortcut(key, "browser"), undefined);
  assert.equal(view.shortcut(key, "webview"), "window.quit");
  assert.equal(view.shortcut(key, "qtwebengine"), "window.quit");
  for (const field of ["shiftKey", "metaKey", "altKey", "isComposing", "defaultPrevented"]) {
    assert.equal(view.shortcut({ ...key, [field]: true }, "webview"), undefined);
  }
  assert.equal(view.shortcut({ ...key, target: { closest: () => true } }, "webview"), undefined);
  assert.equal(view.shortcut({ ...key, key: "p", shiftKey: true }, "webview"), "palette");
  assert.equal(view.shortcut({ ...key, key: "d", shiftKey: true }, "webview"), "detach");
  assert.equal(view.shortcut({ ...key, key: "x" }, "webview", { "window.quit": "Ctrl+X" }), "window.quit");
});

test("offline shell handles busy and native close, focus, failure, host changes and overflow", async t => {
  const { chromium } = require("playwright-core");
  const { withOfflinePage, checkLayout } = require("./headless.cjs");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const html = read("shell.html").replace(/<link .*?>|<script defer.*?<\/script>/g, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("{% if standalone %} data-standalone{% endif %}", " data-workspace");
  let proof;
  for (const mode of ["dark", "light", "forced", "zoom"]) {
    const zoom = mode === "zoom";
    const options = {
      viewport: zoom ? { width: 512, height: 384 } : { width: 1024, height: 768 },
      forcedColors: mode === "forced" ? "active" : "none", reducedMotion: "reduce",
      deviceScaleFactor: zoom ? 2 : 1,
    };
    await withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ["tokens", "frame", "window"]) {
        await page.addStyleTag({ content: read("kit/" + name + ".css") });
      }
      for (const name of ["tokens", "frame", "registry", "routes", "window"]) {
        await page.addScriptTag({ content: read("kit/" + name + ".js") });
      }
      await page.evaluate(async ({ mode, snapshot, catalog, idle, busy }) => {
        document.body.dataset.theme = mode === "light" ? "light" : "dark";
        const initial = { documentId: "inventory", revision: 1, host: "webview", role: "operator",
          connected: true, safety: null, jobs: [], devices: [], session: "Sample session", version: "1.0",
          systemHealth: "CPU 12% · RAM 32%", targets: 0, warnings: 0, recordings: 0 };
        window.calls = [];
        window.peers = [];
        window.responses = { status: idle, request: busy, dismiss: idle, "when-safe": { ...busy, waiting: true },
          "end-now": { ...busy, may_close: true } };
        window.frame = WorkspaceFrame.mount(document, { initial, fetch: async url => {
          if (url !== "/api/broadcast/intent") throw Error("Unexpected frame request");
          calls.push("stop");
          return { status: 200, json: async () => ({}) };
        } });
        window.change = async data => {
          Object.assign(initial, data, { revision: initial.revision + 1 });
          await view.update({ ...initial });
        };
        window.view = WorkspaceRoutes.mountComponent(CCWindow, document.querySelector("#announcements"), {
          ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          csrf: () => "synthetic",
          fetch: async (url, options) => {
            const verb = url.split("/").pop();
            if (url !== "/api/desktop-close/" + verb || options.method !== "POST" ||
                options.credentials !== "same-origin" || options.headers["X-CSRF-Token"] !== "synthetic") {
              throw Error("Wrong request");
            }
            calls.push([verb, JSON.parse(options.body)]);
            if (verb === window.delay) await new Promise(resolve => { window.resume = resolve; });
            const reply = responses[verb];
            return { ok: !!reply, json: async () => reply };
          },
          invoke: event => {
            peers.push(event.id);
            if (window.delay === "notice") return new Promise(resolve => { window.resume = resolve; });
          },
          subscribeClose: fn => { window.nativeClose = fn; return () => { window.nativeClose = null; }; },
        });
        await view.ready;
        document.querySelector("#navigation").innerHTML = "<button>Inventory</button><button>Devices</button>";
        document.querySelector("#document").innerHTML =
          '<div role="tablist"><button role="tab">Work</button><button role="tab">Files</button></div>' +
          '<input aria-label="Filter"><div data-terminal tabindex="0">Terminal</div>';
      }, { mode, snapshot, catalog, busy, idle });
      const key = name => page.keyboard.press(name);
      const dialog = page.locator("dialog.ws-window");
      const button = name => dialog.getByRole("button", { name });
      const focus = async label => assert.equal(await page.evaluate(() => document.activeElement.textContent), label);
      const calls = () => page.evaluate(() => calls);
      const fit = async () => {
        assert.equal(await page.evaluate(() => {
          const d = document.querySelector(".ws-window");
          const r = d.getBoundingClientRect();
          return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight &&
            document.documentElement.scrollWidth <= innerWidth &&
            [d, ...d.querySelectorAll("*")].every(n => n.scrollWidth <= n.clientWidth) &&
            [...d.querySelectorAll("button")].every(n => n.scrollHeight <= n.clientHeight);
        }), true, mode + " overflow");
        if (!zoom && mode !== "forced") await checkLayout(page);
      };

      assert.equal(await page.title(), "Cyber Controller v1.0");
      await key("F10");
      await focus("Run");
      await key("Control+q");
      await focus("Keep the app open");
      await fit();
      await key("Shift+Tab");
      assert.equal(await page.evaluate(() => document.activeElement.className), "ws-window-content");
      await key("Shift+Tab");
      await focus("STOP ALL");
      await key("Shift+Tab");
      await focus("Check status");
      await key("Tab");
      await focus("STOP ALL");
      await key("Tab");
      await key("Tab");
      await key("Tab");
      await key("Tab");
      await key("Enter");
      await focus("Go back");
      await fit();
      if (mode === "dark") proof = await page.screenshot();
      await key("Tab");
      await key("Enter");
      assert.equal((await calls()).some(c => c[0] === "end-now"), false);
      await key("Escape");
      await focus("Keep the app open");
      await key("Escape");
      await focus("Run");
      assert.deepEqual(await calls(), [["status", {}], ["request", {}], ["dismiss", {}]]);

      await page.locator("#warnings").focus();
      await key("Control+q");
      await button("End this work").click();
      await key("Control+Shift+F12");
      assert.equal(await button("Go back").count(), 0);
      assert.equal((await calls()).filter(c => c === "stop").length, 1);
      await button("Keep the app open").click();
      assert.equal(await page.evaluate(() => document.activeElement.id), "warnings");
      await focus("Unknown warnings");
      if (zoom) {
        await page.locator("#lamp").focus();
        await key("Escape");
        await focus("Navigation");
        await page.evaluate(() => {
          document.querySelector("#document input").id = "query";
          const edit = document.createElement("button");
          edit.dataset.windowEdit = "query";
          edit.textContent = "Edit";
          document.querySelector("#document").append(edit);
          edit.focus();
        });
        await key("Enter");
        assert.equal(await page.evaluate(() => document.activeElement.id), "query");
        await key("Escape");
        await focus("Edit");
      }
      if (mode !== "dark") return;

      await page.evaluate(busy => { responses.status = busy; return nativeClose(); }, busy);
      await focus("Keep the app open");
      await button("Close when").click();
      assert.equal(await button("Keep the app open").isDisabled(), true);
      await key("Escape");
      assert.equal(await dialog.isVisible(), true);
      await page.evaluate(busy => { responses.status = { ...busy, error: "Still busy" }; return nativeClose(); }, busy);
      assert.match(await dialog.textContent(), /Still busy/);
      assert.equal(await button("Keep waiting").count(), 1);
      await button("End this work").click();
      await page.evaluate(() => { responses.status.work[0].target = "<img>changed"; });
      await button("Yes, end").click();
      assert.match(await dialog.textContent(), /Work changed/);
      assert.equal(await dialog.locator("img").count(), 0);
      await button("Check status").click();
      await button("End this work").click();
      await button("Yes, end").click();
      assert.deepEqual((await calls()).filter(c => c[0] === "end-now"), [["end-now", { confirm: "end-this-work",
        work: [{ ...image, target: "<img>changed", relation: "on", job: "" }] }]]);
      assert.equal(await dialog.isVisible(), false);

      await page.evaluate(idle => { responses.status = idle; responses.request = null; return change({ host: "qtwebengine" }); }, idle);
      await key("Control+q");
      assert.match(await page.locator(".ws-window-status").textContent(), /Try Quit again/);
      await page.evaluate(busy => { responses.request = busy; window.delay = "status"; window.late = view.refresh(); }, busy);
      await key("Control+q");
      await page.evaluate(() => { window.delay = null; resume(); return late; });
      await focus("Keep the app open");
      await page.evaluate(() => { responses.dismiss = null; });
      await key("Escape");
      assert.match(await dialog.textContent(), /Could not dismiss/);
      await page.evaluate(idle => { responses.dismiss = idle; }, idle);
      await key("Escape");

      await key("Control+=");
      await key("Control+-");
      await key("Control+Shift+s");
      await page.locator("#navigation button").first().focus();
      await key("End");
      await focus("Devices");
      await key("Home");
      await focus("Inventory");
      await key("F5");
      await page.locator("#document [role=tab]").first().focus();
      await key("ArrowRight");
      await focus("Files");
      assert.deepEqual(await page.evaluate(() => peers), ["inventory.scan"]);
      for (const [kind, label] of [["fresh", "Fresh start"], ["authorized", "Authorized Use Only"],
        ["update", "Update didn't finish"], ["failed", "Send Error"], ["offline", "No Connection"],
        ["confirm", "Confirm dangerous command"]]) {
        await page.evaluate(kind => view.showNotice({ kind, text: "Sample notice" }), kind);
        assert.equal(await dialog.locator("h2").textContent(), label);
        await key("Escape");
      }
      for (const selector of ["#document input", "#document [data-terminal]"]) {
        await page.locator(selector).focus();
        await key("Control+q");
        assert.equal(await dialog.isVisible(), false);
      }
      await page.evaluate(() => view.showNotice({ kind: "configuration", text: "Newer settings found." }));
      await focus("Keep & Continue");
      assert.equal(await button("Back up").count(), 0);
      await button("Keep & Continue").click();

      await page.evaluate(busy => {
        responses.request = { ...busy, error: "Still busy" };
        window.delay = "request";
        window.late = view.invoke("window.quit");
      }, busy);
      await key("Control+Shift+F12");
      await page.evaluate(() => { resume(); return late; });
      assert.equal(await dialog.isVisible(), false);
      assert.match(await page.locator(".ws-window-status").textContent(), /Still busy/);
      await page.evaluate(() => { window.delay = "notice"; window.late = view.invoke("inventory.scan"); });
      await key("Control+Shift+F12");
      await page.evaluate(() => { resume({notice: {kind: "confirm", text: "Check this command."}}); return late; });
      assert.equal(await dialog.isVisible(), false);
      assert.match(await page.locator(".ws-window-status").textContent(), /Cancel/);
      await page.evaluate(() => { window.delay = null; responses.request = { ...responses.status, may_close: true }; });
      await page.locator("#warnings").focus();
      await key("Control+q");
      assert.match(await page.locator(".ws-window-status").textContent(), /Closing/);
      const count = (await calls()).length;
      await page.evaluate(() => change({ host: "browser", drive: { counts: { pending: 1 } } }));
      await key("Control+q");
      await key("F10");
      await key("ArrowDown");
      assert.equal(await page.locator('[data-command="window.quit"]').count(), 0);
      assert.equal((await calls()).length, count);
      const leave = () => page.evaluate(() => dispatchEvent(new Event("beforeunload", { cancelable: true })));
      assert.equal(await leave(), false);
      await page.evaluate(() => change({ drive: { active: false } }));
      assert.equal(await leave(), true);
      assert.equal((await calls()).length, count);
      await page.evaluate(() => view.destroy());
      assert.equal(await dialog.count(), 0);
      assert.equal(await page.evaluate(() => nativeClose), null);
    });
    t.diagnostic(mode + " passed keyboard, focus and overflow checks");
  }
  if (process.env.WINDOW_PROOF) fs.writeFileSync(process.env.WINDOW_PROOF, proof, { flag: "wx" });
});
