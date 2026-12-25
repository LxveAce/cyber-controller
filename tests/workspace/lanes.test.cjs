"use strict";

// Reads, reviews and stops on one page, through the app's own registry, dispatch and fetch.
// lanes_shell.py binds five benign commands on the Wi-Fi page, with a page view and two panels
// that send them.
// A reply is held back here, after the server has run the command and before the page sees it.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const scripts = Object.fromEntries(["lanes-panels.js", "lanes-page.js"].map(name =>
  ["/work/assets/pages/scan/wifi/" + name, readFileSync(join(__dirname, name), "utf8")]));
let browser, child, lines, exit, chain = Promise.resolve();

test.before(async () => {
  const {chromium} = require("playwright-core");
  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  child = spawn("py", ["-3.12", "-m", "tests.workspace.lanes_shell"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  exit = once(child, "exit");
  lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
});

test.after(async () => {
  await browser?.close();
  child?.stdin.end();
  if (child) assert.equal((await exit)[0], 0);
});

// The fixture answers one request at a time, in the order they were written.
function serve(message) {
  const reply = chain.then(async () => {
    child.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask client closed");
    return JSON.parse(line.value);
  });
  chain = reply.catch(() => {});
  return reply;
}

async function open(t) {
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1120, height: 800}});
  t.after(() => page.close());
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const errors = [];
  const sent = [];
  const log = [];
  const holds = [];
  const stops = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    window.reviews = [];
    // How each command was sent. A held request looks cut off to the browser whatever it was
    // sent with, so the test reads the request's own options.
    window.invokes = [];
    const fetch = window.fetch;
    window.fetch = function (url, init) {
      if (url === "/api/work/invoke") {
        window.invokes.push({id: JSON.parse(init.body).id,
          confirm: !!init.headers?.["X-Workspace-Decision"], keepalive: !!init.keepalive,
          signal: !!init.signal});
      }
      return fetch.apply(this, arguments);
    };
    const show = HTMLDialogElement.prototype.showModal;
    HTMLDialogElement.prototype.showModal = function () {
      window.reviews.push(this.querySelector("h2")?.textContent);
      return show.call(this);
    };
  });
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (scripts[url.pathname]) {
      return route.fulfill({contentType: "text/javascript", body: scripts[url.pathname]});
    }
    const body = request.postData();
    const event = url.pathname === "/api/work/invoke" ? JSON.parse(body) : null;
    const confirm = !!request.headers()["x-workspace-decision"];
    const entry = event?.id.startsWith("lanes.") && {id: event.id, confirm};
    if (entry) {
      sent.push(entry);
      log.push("sent " + event.id + (confirm ? " confirmed" : ""));
    }
    if (url.pathname === "/api/broadcast/intent") {
      stops.push(JSON.parse(body).verb);
      log.push("sent stop " + stops.length);
    }
    const reply = await serve({method: request.method(), path: url.pathname + url.search,
      headers: request.headers(), body});
    if (entry) entry.status = reply.status;
    const index = event ? holds.findIndex(item => item.match(event, confirm)) : -1;
    if (index >= 0) {
      const held = holds.splice(index, 1)[0];
      held.reached(reply);
      const how = await held.released;
      log.push("released " + event.id);
      // The document that sent it may be gone by now; then there is no one to answer.
      if (how === "abort") return route.abort().catch(() => log.push("unanswered " + event.id));
      if (how === "refuse") {
        return route.fulfill({status: 403, json: {error: "Refused here.", refused: true}})
          .catch(() => log.push("unanswered " + event.id));
      }
    }
    return route.fulfill({status: reply.status, contentType: reply.contentType, body: reply.body})
      .catch(() => log.push("unanswered " + event?.id));
  });
  await page.goto(origin + "/work/scan/wifi");
  await page.waitForFunction(() => window.workspace && window.lanesPanels?.["lanes-b"]);

  function hold(match) {
    let reached, release;
    const arrived = new Promise(resolve => { reached = resolve; });
    const released = new Promise(resolve => { release = resolve; });
    holds.push({match, reached, released});
    return {arrived, release: (how = "fulfill") => release(how)};
  }
  const attempt = (panel, id, request) => page.evaluate(([panel, id, request]) =>
    window.lanesPanels[panel].attempt(id, request).then(outcome => outcome.state),
  [panel, id, request]);
  const review = page.locator("dialog[open]").filter({hasText: "Mark sample"});
  const status = page.locator("#command-announcement");
  const reviews = () => page.evaluate(() => window.reviews.filter(name => name === "Mark sample").length);
  return {page, sent, stops, log, errors, hold, attempt, review, status, reviews};
}

const challenge = (event, confirm) => event.id === "lanes.mark" && !confirm;
const confirmation = (event, confirm) => event.id === "lanes.mark" && confirm;
const marks = sent => sent.filter(item => item.id === "lanes.mark").map(item => item.confirm);

async function commit(view) {
  const held = view.hold(confirmation);
  const outcome = view.attempt("lanes-a", "lanes.mark");
  await view.review.waitFor();
  await view.review.getByRole("button", {name: "Confirm", exact: true}).click();
  await held.arrived;
  return {held, outcome};
}

test("a poll while the review is asked for or open leaves the review valid", {timeout: 45000}, async t => {
  const view = await open(t);
  const held = view.hold(challenge);
  const outcome = view.attempt("lanes-a", "lanes.mark");
  await held.arrived;
  assert.equal(await view.attempt("lanes-b", "lanes.read"), "done");
  held.release();
  const first = await Promise.race([outcome.then(state => "outcome " + state),
    view.review.waitFor().then(() => "review open")]);
  assert.equal(first, "review open");
  assert.equal(await view.attempt("lanes-b", "lanes.read"), "done");
  assert.equal(await view.attempt("lanes-a", "lanes.count"), "done");
  await view.review.getByRole("button", {name: "Confirm", exact: true}).click();
  assert.equal(await outcome, "done");
  assert.deepEqual(marks(view.sent), [false, true]);
  assert.deepEqual(view.errors, []);
});

test("an edit ends a review whose challenge is still on its way, and its dialog never opens", {timeout: 45000}, async t => {
  const view = await open(t);
  const held = view.hold(challenge);
  const outcome = view.attempt("lanes-a", "lanes.mark");
  await held.arrived;
  await view.page.evaluate(() => window.lanesPanels["lanes-b"].emit("cancelConfirmation"));
  held.release();
  assert.equal(await outcome, "refused");
  assert.equal(await view.reviews(), 0);
  assert.deepEqual(marks(view.sent), [false]);
});

test("a new display revision closes an open review and nothing is sent", {timeout: 45000}, async t => {
  const view = await open(t);
  const outcome = view.attempt("lanes-a", "lanes.mark");
  await view.review.waitFor();
  assert.equal(await view.page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
  }), true);
  assert.equal(await outcome, "refused");
  await view.review.waitFor({state: "detached"});
  assert.deepEqual(marks(view.sent), [false]);
});

test("a stop closes an open review and is sent at once", {timeout: 45000}, async t => {
  const view = await open(t);
  const outcome = view.attempt("lanes-a", "lanes.mark");
  await view.review.waitFor();
  assert.equal(await view.attempt("lanes-b", "lanes.halt"), "done");
  assert.equal(await outcome, "refused");
  await view.review.waitFor({state: "detached"});
  assert.deepEqual(marks(view.sent), [false]);
});

// The browser reports a closed dialog with its next frame, and a frame can be late. Here the
// report is kept back until the test lets it through, so what the page does at the press is
// told apart from what it does at the report.
async function lateReport(view) {
  await view.page.evaluate(() => {
    const kept = [];
    window.addEventListener("close", event => {
      if (!event.isTrusted) return;
      event.stopImmediatePropagation();
      kept.push(event.target);
    }, true);
    window.reportClosed = () => {
      for (const dialog of kept.splice(0)) dialog.dispatchEvent(new Event("close"));
    };
  });
  return () => view.page.evaluate(() => window.reportClosed());
}
const asked = view => view.page.evaluate(() =>
  window.invokes.filter(item => item.id === "lanes.mark").map(item => item.confirm));

test("a declined review is over at the press, so its command can be asked again before the next frame",
  {timeout: 45000}, async t => {
    const view = await open(t);
    const report = await lateReport(view);
    const cancel = () => view.review.getByRole("button", {name: "Cancel", exact: true}).click();
    let outcome = view.attempt("lanes-a", "lanes.mark");
    await view.review.waitFor();
    for (const decline of [cancel, () => view.page.keyboard.press("Escape")]) {
      await decline();
      const again = view.attempt("lanes-b", "lanes.mark");
      const first = await Promise.race([again.then(state => "outcome " + state),
        view.review.waitFor().then(() => "review open")]);
      assert.equal(first, "review open", await view.status.textContent());
      assert.equal(await outcome, "refused");
      outcome = again;
    }
    await cancel();
    assert.equal(await outcome, "refused");
    await report();
    assert.equal(await view.reviews(), 3);
    assert.deepEqual(await asked(view), [false, false, false]);
    assert.deepEqual(view.errors, []);
  });

test("a confirmed review is sent at the press, and once, however late its dialog is reported closed",
  {timeout: 45000}, async t => {
    const view = await open(t);
    const report = await lateReport(view);
    const outcome = view.attempt("lanes-a", "lanes.mark");
    await view.review.waitFor();
    await view.review.getByRole("button", {name: "Confirm", exact: true}).click();
    assert.deepEqual(await asked(view), [false, true]);
    assert.equal(await outcome, "done");
    await report();
    assert.deepEqual(await asked(view), [false, true]);
    assert.deepEqual(marks(view.sent), [false, true]);
    assert.deepEqual(view.errors, []);
  });

test("a newer read replaces only the same panel's read of the same command", {timeout: 45000}, async t => {
  const view = await open(t);
  const first = view.hold(event => event.id === "lanes.read");
  const replaced = view.attempt("lanes-a", "lanes.read");
  await first.arrived;
  assert.equal(await view.attempt("lanes-a", "lanes.read"), "done");
  const other = view.hold(event => event.id === "lanes.read");
  const otherPanel = view.attempt("lanes-b", "lanes.read");
  await other.arrived;
  assert.equal(await view.attempt("lanes-a", "lanes.count"), "done");
  other.release();
  assert.equal(await otherPanel, "done");
  first.release();
  assert.equal(await replaced, "refused");
});

test("an outcome that arrives after an edit and a stop is still shown", {timeout: 45000}, async t => {
  const view = await open(t);
  const {held, outcome} = await commit(view);
  await view.page.evaluate(() => window.lanesPanels["lanes-b"].emit("cancelConfirmation"));
  assert.equal(await view.attempt("lanes-b", "lanes.halt"), "done");
  held.release();
  assert.equal(await outcome, "done");
  assert.match(await view.page.locator("#work-raw").textContent(), /"id": "lanes.mark"/);
});

test("an outcome lost after the review was confirmed is shown as unknown", {timeout: 45000}, async t => {
  const view = await open(t);
  const {held, outcome} = await commit(view);
  await view.page.evaluate(() => window.lanesPanels["lanes-b"].emit("cancelConfirmation"));
  held.release("abort");
  assert.equal(await outcome, "unknown");
  assert.equal(await view.status.textContent(),
    "Interrupted. State unknown. Check the log before trying again.");
});

test("a second reviewed command while the first is committed is refused and not sent", {timeout: 45000}, async t => {
  const view = await open(t);
  const {held, outcome} = await commit(view);
  assert.equal(await view.attempt("lanes-b", "lanes.mark"), "refused");
  assert.equal(await view.status.textContent(), "Still waiting for Mark sample. Reload the page if no result comes.");
  assert.deepEqual(marks(view.sent), [false, true]);
  held.release();
  assert.equal(await outcome, "done");
});

test("a stop pressed while a reviewed command is committed reaches the server first", {timeout: 45000}, async t => {
  const view = await open(t);
  const {held, outcome} = await commit(view);
  assert.equal(await view.attempt("lanes-b", "lanes.halt"), "done");
  held.release();
  assert.equal(await outcome, "done");
  assert.ok(view.log.indexOf("sent lanes.halt") < view.log.indexOf("released lanes.mark"),
    view.log.join("\n"));
});

test("a panel, the menu, the palette and a shortcut each still send their command", {timeout: 45000}, async t => {
  const view = await open(t);
  const {page, sent} = view;
  const arrived = async (id, count) => {
    for (let tries = 0; sent.filter(item => item.id === id).length < count; tries++) {
      assert.ok(tries < 100, "no " + id + " request");
      await new Promise(resolve => setTimeout(resolve, 50));
    }
  };
  const button = page.getByRole("button", {name: "Read sample in lanes-a"});
  await button.click();
  await page.waitForFunction(() => document.querySelector("[data-outcome]")?.dataset.outcome.startsWith("done:"));

  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  await page.getByRole("menu").getByText("Lanes", {exact: true}).click();
  await page.getByRole("menu").getByText("Read sample", {exact: true}).click();
  await arrived("lanes.read", 2);

  await page.locator("body").press("Control+K");
  const palette = page.getByRole("combobox", {name: "Find a page or command"});
  await palette.fill("Count samples");
  await palette.press("Enter");
  await arrived("lanes.count", 1);

  await page.locator("body").press("Control+G");
  await arrived("lanes.count", 2);
  assert.deepEqual(sent.map(item => item.id), ["lanes.read", "lanes.read", "lanes.count", "lanes.count"]);
  assert.deepEqual(view.errors, []);
});

// Moves the page's display revision on, as a host's update does. It also sets the document
// digest the page sends to a number the server never issued.
const update = view => view.page.evaluate(() => {
  const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
  return window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
});
const raw = view => view.page.locator("#work-raw").textContent();

async function palette(view, name) {
  await view.page.locator("body").press("Control+K");
  const input = view.page.getByRole("combobox", {name: "Find a page or command"});
  await input.fill(name);
  await input.press("Enter");
}

async function until(check, what) {
  for (let tries = 0; !await check(); tries++) {
    assert.ok(tries < 200, what);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

test("the page keeps its own reads after an update, beside a palette read of the same command",
  {timeout: 45000}, async t => {
    const view = await open(t);
    assert.equal(await update(view), true);
    const held = view.hold(event => event.id === "lanes.read");
    const pageRead = view.page.evaluate(() => window.lanesPage.latest.attempt("lanes.read")
      .then(outcome => outcome.state + " " + outcome.result?.count));
    // The server counts every call, so the palette's read is the one after the page's.
    const count = JSON.parse((await held.arrived).body).result.count;
    await palette(view, "Read sample");
    await until(async () => (await raw(view)).includes('"count": ' + (count + 1)),
      "the palette read was not drawn");
    held.release();
    assert.equal(await pageRead, "done " + count);
  });

test("the page refuses a reply asked under an older display revision", {timeout: 45000}, async t => {
  const view = await open(t);
  const result = await view.page.evaluate(() => window.lanesPanels["lanes-a"].readBehind("lanes.read"));
  assert.equal(result, undefined);
  assert.deepEqual(view.sent.at(-1), {id: "lanes.read", confirm: false, status: 200},
    "the server answered and only the page refused");
  assert.doesNotMatch(await raw(view), /"count"/);
  assert.equal(await view.attempt("lanes-a", "lanes.read"), "done");
});

test("the server refuses a request sent with a document digest it never issued",
  {timeout: 45000}, async t => {
    const view = await open(t);
    // The display revision moves with it, so the page's own check passes.
    assert.equal(await update(view), true);
    assert.equal(await view.attempt("lanes-a", "lanes.mark"), "refused");
    assert.deepEqual(view.sent.at(-1), {id: "lanes.mark", confirm: false, status: 409});
    assert.equal(await view.reviews(), 0);
    assert.equal(await view.status.textContent(),
      "Refused. The page changed. Check the updated selection and try again.");
  });

test("STOP ALL reaches the server at once from every path while a reviewed act waits",
  {timeout: 180000}, async t => {
    const view = await open(t);
    const {page, stops} = view;
    const reached = async (press, what) => {
      const before = stops.length;
      await press();
      await until(() => stops.length > before, what + ": no STOP ALL request");
    };
    // The menus list no STOP ALL entry and the toolbar has no STOP ALL tool, so the frame's
    // button and the palette's own STOP ALL stand for those paths.
    const paths = {
      panel: () => page.evaluate(() => { window.lanesPanels["lanes-b"].attempt("stop-all"); }),
      page: () => page.evaluate(() => { window.lanesPage.latest.stopAll(); }),
      shortcut: () => page.keyboard.press("Control+Shift+F12"),
      frame: () => page.locator("#stop-all").click(),
      palette: async () => {
        await page.locator("body").press("Control+K");
        await page.locator("dialog.ws-palette[open] .palette-line .ws-danger").click();
      }
    };

    const {held, outcome} = await commit(view);
    for (const [name, press] of Object.entries(paths)) await reached(press, "committed, " + name);
    held.release();
    assert.equal(await outcome, "done");
    const released = view.log.indexOf("released lanes.mark");
    assert.ok(view.log.slice(0, released).filter(line => line.startsWith("sent stop")).length >= 5,
      view.log.join("\n"));

    // A modal review leaves the dialog's own button, the shortcut and a panel's call.
    const modal = {
      dialog: () => view.review.locator(".emergency").click(),
      shortcut: paths.shortcut,
      panel: paths.panel
    };
    for (const [name, press] of Object.entries(modal)) {
      const asked = view.attempt("lanes-a", "lanes.mark");
      await view.review.waitFor();
      await reached(press, "review open, " + name);
      assert.equal(await asked, "refused");
      await view.review.waitFor({state: "detached"});
    }
  });

// The lines the frame restored from acts an earlier document sent and never saw settle.
const unseen = view => view.page.locator("#receipts .unseen-line");
const shownLines = async view => (await unseen(view).allTextContents()).map(line => line.trim());
const ready = view => view.page.waitForFunction(() => window.workspace && window.lanesPanels?.["lanes-b"]);
const sentLine = /^Mark sample was sent from Wi-Fi at .+ and its result was not seen\. It may have run\. Check Wi-Fi before you repeat it\. Dismiss$/;

for (const [how, leave] of [
  ["going to another page", view => view.page.goto(origin + "/work/devices/inventory")],
  ["a reload", async view => { await view.page.reload(); await ready(view); }]
]) {
  test("a confirmed act whose page went away by " + how + " is sent in full and shown as unseen",
    {timeout: 60000}, async t => {
      const view = await open(t);
      const {held} = await commit(view);
      assert.deepEqual(await view.page.evaluate(() => window.invokes), [
        {id: "lanes.mark", confirm: false, keepalive: false, signal: true},
        {id: "lanes.mark", confirm: true, keepalive: true, signal: false}
      ], "only the confirming request outlives the page");
      await leave(view);
      await unseen(view).first().waitFor();
      assert.deepEqual(marks(view.sent), [false, true]);
      const [line, ...rest] = await shownLines(view);
      assert.match(line, sentLine);
      assert.deepEqual(rest, []);
      held.release();
      await unseen(view).getByRole("button", {name: "Dismiss"}).click();
      assert.equal(await unseen(view).count(), 0);
      await view.page.reload();
      await view.page.locator("#document[data-page]").waitFor({state: "attached"});
      await view.page.waitForFunction(() => window.workspace);
      assert.equal(await unseen(view).count(), 0);
    });
}

test("an act whose outcome was shown on its page leaves nothing for the next one",
  {timeout: 60000}, async t => {
    const view = await open(t);
    for (const how of ["fulfill", "refuse", "abort"]) {
      const {held, outcome} = await commit(view);
      held.release(how);
      assert.equal(await outcome, {fulfill: "done", refuse: "refused", abort: "unknown"}[how]);
    }
    await view.page.reload();
    await ready(view);
    assert.equal(await unseen(view).count(), 0);
  });

test("an act with no review that is in flight at a reload is shown as unseen, with its port",
  {timeout: 60000}, async t => {
    const view = await open(t);
    const held = view.hold(event => event.id === "lanes.probe");
    view.attempt("lanes-a", "lanes.probe", {port: "COM7"}).catch(() => {});
    await held.arrived;
    assert.deepEqual(await view.page.evaluate(() => window.invokes.at(-1)),
      {id: "lanes.probe", confirm: false, keepalive: true, signal: false});
    await view.page.reload();
    await ready(view);
    const [line, ...rest] = await shownLines(view);
    assert.deepEqual(rest, []);
    assert.match(line,
      /^Probe sample was sent from Wi-Fi for port COM7 at .+ and its result was not seen\. It may have run\. Check Wi-Fi before you repeat it\. Dismiss$/);
    held.release();
  });

test("a stored entry is shown only as text, cut short, and a malformed one is dropped",
  {timeout: 60000}, async t => {
    const view = await open(t);
    await view.page.evaluate(() => {
      const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
      window.sessionStorage.setItem("workspace.unseen", JSON.stringify({session: boot.receiptKey,
        items: [
          {key: "a", label: "<img src=x onerror=\"window.ran = 1\">", page: "Wi-Fi", time: 1},
          {key: "b", label: "Long ".repeat(400), page: "Wi-Fi", time: 2, port: "COM3"},
          {key: 3, label: "Wrong key", page: "Wi-Fi", time: 3},
          {key: "d", label: "No time", page: "Wi-Fi"},
          {key: "e", label: "Bad port", page: "Wi-Fi", time: 5, port: {}},
          "loose text",
          null
        ]}));
    });
    await view.page.reload();
    await ready(view);
    const shown = await shownLines(view);
    assert.equal(shown.length, 2);
    assert.ok(shown[0].startsWith("<img src=x onerror=\"window.ran = 1\"> was sent from Wi-Fi"), shown[0]);
    assert.ok(shown[1].length < 400, shown[1].length + " characters");
    assert.equal(await view.page.locator("#receipts img").count(), 0);
    assert.equal(await view.page.evaluate(() => window.ran), undefined);
    const kept = await view.page.evaluate(() =>
      JSON.parse(window.sessionStorage.getItem("workspace.unseen")).items.map(item => item.key));
    assert.deepEqual(kept, ["a", "b"]);
  });
