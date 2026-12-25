"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "http://workspace.invalid";
const seen = "/api/work/outcomes/seen";
const scripts = Object.fromEntries(["lanes-panels.js", "lanes-page.js"].map(name =>
  ["/work/assets/pages/scan/wifi/" + name, readFileSync(join(__dirname, name), "utf8")]));
const pending = new Map();
let browser, child, exit, number = 0;

test.before(async () => {
  const {chromium} = require("playwright-core");
  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  child = spawn("py", ["-3.12", "-m", "tests.workspace.outcomes_shell"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  exit = once(child, "exit");
  createInterface({input: child.stdout}).on("line", line => {
    const [id, reply] = JSON.parse(line);
    pending.get(id)(reply);
    pending.delete(id);
  });
});

test.after(async () => {
  await browser?.close();
  child?.stdin.end();
  if (child) assert.equal((await exit)[0], 0);
});

function serve(message) {
  return new Promise(resolve => {
    pending.set(++number, resolve);
    child.stdin.write(JSON.stringify({...message, number}) + "\n");
  });
}

async function open(t, options = {}) {
  const page = await browser.newPage({serviceWorkers: "block"});
  t.after(() => page.close());
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const sent = [], errors = [];
  page.on("console", msg => { if (msg.type() === "error") errors.push(msg.text()); });
  await page.addInitScript(seen => {
    window.acks = [];
    const fetch = window.fetch;
    window.fetch = function (url, init) {
      if (url === seen) window.acks.push({...JSON.parse(init.body), keepalive: !!init.keepalive,
        at: performance.now()});
      return fetch.apply(this, arguments);
    };
  }, seen);
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || url.pathname === "/static/vendor/socket.io.min.js") return route.abort();
    if (scripts[url.pathname]) {
      return route.fulfill({contentType: "text/javascript", body: scripts[url.pathname]});
    }
    const body = request.postData();
    const headers = request.headers();
    const event = url.pathname === "/api/work/invoke" && JSON.parse(body);
    const entry = event && {id: event.id, requestId: headers["x-workspace-request"]};
    if (entry) sent.push(entry);
    if (url.pathname === seen && options.failSeen) {
      const failure = options.failSeen;
      options.failSeen = false;
      return failure === "offline" ? route.abort() : route.fulfill({status: failure});
    }
    const reply = await serve({method: request.method(), path: url.pathname + url.search, headers, body});
    if (entry) {
      entry.reply = JSON.parse(reply.body);
      if (options.intercept) return options.intercept(route, entry, reply);
    }
    if (url.pathname === "/api/work/commands" && options.newer) {
      const data = JSON.parse(reply.body);
      (data.registry || data).version = 999;
      return route.fulfill({json: data});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/scan/wifi");
  const status = page.locator("#command-announcement");
  if (!options.newer) await page.waitForFunction(() => typeof window.workspace?.attempt === 'function');
  const attempt = id => page.evaluate(id => window.workspace.attempt("lanes." + id,
    ["probe", "wait", "refuse", "error"].includes(id) ? {port: "sample"} : {})
    .then(outcome => outcome.state), id);
  const record = () => page.evaluate(async () => (await (await fetch("/api/work/outcomes")).json()).unseen);
  const acks = () => page.evaluate(() => window.acks);
  const confirm = () => page.getByRole("button", {name: "Confirm", exact: true}).click();
  return {page, status, sent, errors, attempt, record, acks, confirm};
}

test("each review POST has its own id and the session names the one that may run", async t => {
  const held = Promise.withResolvers();
  const arrived = Promise.withResolvers();
  t.after(() => held.resolve());
  const view = await open(t, {async intercept(route, entry, reply) {
    if (reply.status === 200) {
      arrived.resolve();
      await held.promise;
    }
    await route.fulfill(reply);
  }});
  const outcome = view.attempt("mark");
  await view.confirm();
  await arrived.promise;
  const saved = await view.page.evaluate(() => JSON.parse(sessionStorage.getItem("workspace.unseen")));
  held.resolve();
  assert.equal(await outcome, "done");
  const [ask, act] = view.sent;
  for (const post of [ask, act]) {
    assert.match(post.requestId, /^[A-Za-z0-9_-]{22,64}$/);
    assert.equal(post.reply.requestId, post.requestId);
  }
  assert.notEqual(ask.requestId, act.requestId);
  assert.equal(saved.items[0].requestId, act.requestId);
});

async function acknowledged(view, action) {
  const post = view.page.waitForResponse(origin + seen);
  await action();
  const response = await post;
  assert.equal(response.status(), 200);
  return (await response.json()).seen;
}

for (const id of ["probe", "halt"]) {
  test("after showing " + id + " the page leaves no unseen result", async t => {
    const view = await open(t);
    const marked = await acknowledged(view, async () => {
      assert.equal(await view.attempt(id), "done");
    });
    assert.deepEqual(marked, [view.sent[0].requestId]);
    assert.equal(JSON.parse(await view.page.locator("#work-raw").textContent()).id, "lanes." + id);
    const [post] = view.sent;
    assert.deepEqual((await view.record()).filter(row => row.requestId === post.reply.requestId), []);
    assert.deepEqual((await view.acks()).map(batch => batch.requestIds), [[post.requestId]]);
  });
}

test("a lost reply stays unseen when the next result is acknowledged", async t => {
  const arrived = Promise.withResolvers(), release = Promise.withResolvers();
  const view = await open(t, {async intercept(route, entry, reply) {
    if (entry.id !== "lanes.probe") return route.fulfill(reply);
    arrived.resolve();
    await release.promise;
    await route.abort();
  }});
  const pending = view.attempt("probe");
  await arrived.promise;
  release.resolve();
  assert.equal(await pending, "unknown");
  assert.match(await view.status.textContent(), /Interrupted\. State unknown/);
  await view.attempt("halt");
  const [lost, stop] = view.sent;
  assert.ok((await view.record()).some(row => row.requestId === lost.reply.requestId));
  assert.deepEqual((await view.acks()).flatMap(batch => batch.requestIds), [stop.reply.requestId]);
});

for (const field of ["id", "documentId", "requestId"]) {
  test("a reply with another " + field + " is not acknowledged", async t => {
    const view = await open(t, {intercept(route, entry, reply) {
      return entry.id === "lanes.probe"
        ? route.fulfill({json: {...entry.reply, [field]: "different"}})
        : route.fulfill(reply);
    }});
    await view.attempt("probe");
    await view.attempt("halt");
    assert.deepEqual((await view.acks()).flatMap(batch => batch.requestIds), [view.sent[1].reply.requestId]);
  });
}

for (const [name, fields] of [
  ["another command", {id: "lanes.halt", refused: true}],
  ["another document", {documentId: "other", interrupted: true}],
  ["no outcome", {}]
]) {
  test("an error reply with " + name + " stays unseen despite a matching request id", async t => {
    const view = await open(t, {intercept(route, entry) {
      return route.fulfill({status: 503, json: {...fields, requestId: entry.requestId, error: "Failed."}});
    }});
    assert.equal(await view.attempt("probe"), fields.refused ? "refused" : "unknown");
    assert.deepEqual(await view.acks(), []);
    assert.ok((await view.record()).some(row => row.requestId === view.sent[0].requestId));
  });
}

test("the server's own refusal and interruption are heard, a read is never acknowledged", async t => {
  const view = await open(t);
  assert.equal(await view.attempt("read"), "done");
  assert.equal(await view.attempt("refuse"), "refused");
  assert.equal(await view.attempt("error"), "unknown");
  await view.page.evaluate(() => window.workspace.destroy());
  assert.deepEqual((await view.acks()).flatMap(batch => batch.requestIds),
    view.sent.slice(1).map(post => post.reply.requestId));
});

test("a request for the record can finish while an act is running", async t => {
  const view = await open(t);
  const sent = view.page.waitForRequest(origin + "/api/work/invoke");
  const outcome = view.attempt("wait");
  await sent;
  let running;
  try {
    await view.page.waitForFunction(async () => {
      const record = await (await fetch("/api/work/outcomes")).json();
      return record.unseen.some(row => row.id === "lanes.wait" && row.state === "running");
    });
    running = (await view.record()).find(row => row.id === "lanes.wait");
  } finally {
    await serve({release: true});
  }
  assert.equal(await outcome, "done");
  assert.equal(view.sent[0].requestId, running.requestId);
  assert.deepEqual((await view.acks())[0].requestIds, [running.requestId]);
});

test("three acts within a second make two acknowledgements", async t => {
  const view = await open(t);
  await view.attempt("probe");
  await view.attempt("probe");
  await view.attempt("probe");
  assert.equal((await view.acks()).length, 1);
  await view.page.waitForFunction(() => window.acks.length === 2);
  const [first, second] = await view.acks();
  assert.ok(second.at - first.at >= 990);
  assert.deepEqual(first.requestIds, [view.sent[0].requestId]);
  assert.deepEqual(second.requestIds, view.sent.slice(1).map(post => post.requestId));
});

test("leaving flushes the queue with keepalive", async t => {
  const view = await open(t);
  await view.attempt("probe");
  await view.attempt("halt");
  await view.page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  const batches = await view.acks();
  assert.deepEqual(batches.map(batch => batch.keepalive), [false, true]);
  assert.deepEqual(batches[1].requestIds, [view.sent[1].requestId]);
});

for (const failure of [401, 403, 429, 503, "offline"]) {
  const retry = failure === "offline" || failure === 503;
  test("an acknowledgement rejected with " + failure + (retry ? " is retried" : " is dropped"), async t => {
    const view = await open(t, {failSeen: failure});
    const logged = view.page.waitForEvent("console", message =>
      message.type() === "error" && message.text().includes("Could not acknowledge command results."));
    const failed = failure === "offline"
      ? view.page.waitForEvent("requestfailed", request => request.url() === origin + seen)
      : view.page.waitForResponse(origin + seen);
    await view.attempt("probe");
    assert.equal((await view.acks()).length, 1);
    const response = await failed;
    if (failure !== "offline") assert.equal(response.status(), failure);
    const message = (await logged).text();
    assert.ok(message.includes(failure === "offline" ? "Failed to fetch" : "HTTP " + failure), message);
    const marked = await acknowledged(view, () => view.attempt("halt"));
    const ids = view.sent.map(post => post.requestId);
    assert.deepEqual(marked, retry ? ids : ids.slice(1));
    assert.deepEqual((await view.acks())[1].requestIds, marked);
  });
}

test("a reply after pagehide is not acknowledged and keeps its session entry", async t => {
  const arrived = Promise.withResolvers(), release = Promise.withResolvers();
  const view = await open(t, {async intercept(route, entry, reply) {
    arrived.resolve();
    await release.promise;
    await route.fulfill(reply);
  }});
  const outcome = view.attempt("probe");
  await arrived.promise;
  await view.page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  release.resolve();
  assert.equal(await outcome, "done");
  assert.deepEqual(await view.acks(), []);
  const entries = await view.page.evaluate(() => JSON.parse(sessionStorage.getItem("workspace.unseen")).items);
  assert.deepEqual(entries.map(entry => entry.requestId), [view.sent[0].requestId]);
  assert.ok((await view.record()).some(entry => entry.requestId === view.sent[0].requestId));
});

const reload = "This page is older than the app. Reload it.";

test("a newer command list at boot reports the version mismatch", async t => {
  const view = await open(t, {newer: true});
  await view.page.waitForFunction(() => document.getElementById("command-announcement").textContent);
  assert.equal(await view.status.textContent(),
    "Workspace unavailable. The app sent a newer command list than this page can read.");
  assert.ok(view.errors.some(line => line.includes(reload)));
});

test("a newer command list on refresh asks for a reload", async t => {
  const options = {};
  const view = await open(t, options);
  options.newer = true;
  options.intercept = (route, entry) => route.fulfill({status: 409, json: {
    stale: true, refused: true, error: "Changed.", requestId: entry.reply.requestId}});
  assert.equal(await view.attempt("mark"), "refused");
  assert.equal(await view.status.textContent(), "Refused. " + reload);
});
