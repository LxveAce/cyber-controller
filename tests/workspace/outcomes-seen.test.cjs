"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "http://workspace.invalid";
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
  const sent = [];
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
    const reply = await serve({method: request.method(), path: url.pathname + url.search, headers, body});
    if (entry) {
      entry.reply = JSON.parse(reply.body);
      if (options.intercept) return options.intercept(route, entry, reply);
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/scan/wifi");
  const status = page.locator("#command-announcement");
  await page.waitForFunction(() => typeof window.workspace?.attempt === 'function');
  const attempt = id => page.evaluate(id => window.workspace.attempt("lanes." + id,
    ["probe", "wait", "refuse", "error"].includes(id) ? {port: "sample"} : {})
    .then(outcome => outcome.state), id);
  const confirm = () => page.getByRole("button", {name: "Confirm", exact: true}).click();
  return {page, status, sent, attempt, confirm};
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
