"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const path = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");

// The app's own server on loopback, with the vendored Socket.IO client in a headless page.
async function open(t, {offered = true, ...view} = {}) {
  const {chromium} = require("playwright-core");
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.host_shell_server",
    ...(offered ? [] : ["not-offered"])], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"],
    env: {...process.env, CC_WEB_USER: "admin", CC_WEB_PASS: "offline-test-only"}
  });
  const done = once(server, "exit");
  let browser;
  t.after(async () => {
    await browser?.close();
    server.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const origin = "http://127.0.0.1:" + JSON.parse((await lines.next()).value);
  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  const context = await browser.newContext({baseURL: origin, serviceWorkers: "block", ...view});
  context.setDefaultTimeout(30000);
  context.setDefaultNavigationTimeout(60000);
  const page = await context.newPage();
  const auth = await page.request.get("/desktop-auth?token=one-use", {maxRedirects: 0});
  assert.equal(auth.status(), 302);
  const errors = [];
  context.on("weberror", error => errors.push(error.error().message));
  // What became of the stand-in processes, after one of them is told what to do.
  let line = Promise.resolve();
  const shells = (question = {}) => line = line.then(async () => {
    server.stdin.write(JSON.stringify(question) + "\n");
    return JSON.parse((await lines.next()).value);
  });
  return {page, context, origin, shells, errors};
}

const LINE = "echo <b>a line</b> of the test";
const typed = processes => processes.map(process => process.lines);

function terminal(page) {
  const pane = page.locator(".ws-dock").getByRole("tabpanel", {name: "Terminal"});
  const button = name => pane.getByRole("button", {name, exact: true});
  return {
    pane, button,
    choice: pane.getByRole("group", {name: "Lines go to"}),
    output: pane.getByRole("log", {name: "Output of the shell on this computer"}),
    input: pane.getByRole("textbox", {name: "Line for this computer"}),
    dialog: page.getByRole("dialog"),
    says: text => pane.getByText(text, {exact: true}).waitFor(),
    answer: name => page.getByRole("dialog").getByRole("button", {name, exact: true}),
  };
}

async function thisComputer(page, path = "/work/devices/inventory") {
  await page.goto(path);
  await page.getByRole("tab", {name: "Terminal"}).click();
  const view = terminal(page);
  await view.button("This computer").click();
  return view;
}

async function openShell(view) {
  await view.says("No shell open.");
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
}

async function picture(page, name) {
  const folder = process.env.HOST_SHELL_PICTURES;
  if (folder) await page.screenshot({path: path.join(folder, name + ".png")});
}

test("the id a page reads from its socket is the request.sid the app sees", {timeout: 120000}, async t => {
  const {page} = await open(t);
  await page.goto("/work/devices/inventory");
  const csrf = await page.locator("#workspace-config").evaluate(node => JSON.parse(node.textContent)[0].csrf);
  await page.addScriptTag({url: "/static/vendor/socket.io.min.js"});
  const pairs = await page.evaluate(async token => {
    const seen = [];
    for (let i = 0; i < 2; i++) {
      const socket = window.io({transports: ["polling"], upgrade: false, forceNew: true, auth: {csrf: token}});
      await new Promise((resolve, reject) => {
        socket.on("connect", resolve);
        socket.on("connect_error", reject);
      });
      seen.push([socket.id, await socket.timeout(5000).emitWithAck("which_socket")]);
      // A connection made again by the same client object is another socket to the app.
      socket.disconnect();
      await new Promise(resolve => { socket.once("connect", resolve); socket.connect(); });
      seen.push([socket.id, await socket.timeout(5000).emitWithAck("which_socket")]);
      socket.disconnect();
    }
    return seen;
  }, csrf);
  for (const [page, app] of pairs) assert.equal(page, app);
  assert.equal(new Set(pairs.map(([id]) => id)).size, 4);
});

test("a shell opens and takes each line only by its review, by keyboard", {timeout: 180000}, async t => {
  const {page, shells, errors} = await open(t, {viewport: {width: 1280, height: 900}});
  const posts = [];
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/work/invoke") posts.push(request.postDataJSON());
  });
  const acts = () => posts.filter(event => event.id.startsWith("terminal."));
  await page.goto("/work/scan/hosts");
  const view = terminal(page);
  await page.getByRole("tab", {name: "Terminal"}).focus();
  await page.keyboard.press("Enter");
  assert.equal(await view.button("Board").getAttribute("aria-pressed"), "true");
  assert.equal(await view.input.count(), 0);
  await view.button("This computer").focus();
  await page.keyboard.press("Enter");
  await view.says("No shell open.");
  assert.equal(await view.pane.getByRole("textbox", {name: "Line for the board"}).count(), 0);
  assert.ok(await view.input.isDisabled());
  assert.ok(await view.button("Run · ADMIN").isDisabled());
  // Choosing the target opened nothing and asked for nothing.
  assert.deepEqual([acts(), await shells()], [[], []]);

  await view.button("Open shell · ADMIN").focus();
  await page.keyboard.press("Enter");
  await view.dialog.getByText(/This computer\. A shell starts on it\./).waitFor();
  assert.deepEqual(await shells(), []);
  await picture(page, "open-review-1280");
  await page.keyboard.press("Escape");
  await view.says("Not started.");
  assert.deepEqual(await shells(), []);
  await view.button("Open shell · ADMIN").focus();
  await page.keyboard.press("Enter");
  await view.answer("Confirm").focus();
  await page.keyboard.press("Enter");
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
  assert.deepEqual(await shells(), [{lines: [], running: true}]);

  await shells({says: "welcome\r\n<img src=x onerror=alert(1)>\r\n"});
  // Words that read like the app's own answers change nothing.
  for (const words of ["[rate limited]", "[input too long]", "[host shell not open]",
    "[host shell exited (code 0)]"]) await shells({says: words + "\r\n"});
  await view.output.getByText(/\[host shell exited \(code 0\)\]/).waitFor();
  assert.match(await view.output.textContent(), /^welcome\n<img src=x onerror=alert\(1\)>\n\[rate limited\]\n/);
  assert.equal(await view.output.locator("*").count(), 0);
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
  assert.ok(await view.input.isEnabled());

  await view.input.focus();
  await page.keyboard.type(LINE);
  await page.keyboard.press("Enter");
  await view.dialog.getByText(LINE, {exact: true}).waitFor();
  const review = await view.dialog.textContent();
  assert.match(review, /This computer\. The line goes to the shell/);
  assert.match(review, /"bindingId": "\[withheld\]"/);
  assert.deepEqual(typed(await shells()), [[]]);
  await picture(page, "line-review-1280");
  await view.answer("Cancel").focus();
  await page.keyboard.press("Enter");
  await view.says("Not sent.");
  assert.deepEqual(typed(await shells()), [[]]);
  assert.equal(await view.input.inputValue(), LINE);
  await view.input.focus();
  await page.keyboard.press("Enter");
  await view.answer("Confirm").focus();
  await page.keyboard.press("Enter");
  await view.says("Sent to the shell.");
  assert.deepEqual(typed(await shells()), [[LINE]]);
  assert.equal(await view.input.inputValue(), "");
  await picture(page, "shell-open-1280");

  // The line is in no result, no storage and no history the page keeps.
  assert.ok(!(await page.locator("#document").textContent()).includes("a line"));
  assert.ok(!await page.evaluate(() => JSON.stringify([{...sessionStorage}, {...localStorage}])
    .includes("a line")));
  await view.input.focus();
  await page.keyboard.press("ArrowUp");
  assert.equal(await view.input.inputValue(), "");

  await view.input.fill("a draft for the shell that ends");
  await shells({leaves: 3});
  await view.says("Shell ended (code 3).");
  assert.equal(await view.input.inputValue(), "");
  assert.ok(await view.input.isDisabled());
  const first = acts().filter(event => event.id === "terminal.run").at(-1).request.bindingId;
  await openAgain();
  await view.input.fill("second");
  await view.button("Run · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Sent to the shell.");
  assert.notEqual(acts().at(-1).request.bindingId, first);
  assert.deepEqual(typed(await shells()), [[LINE], ["second"]]);
  assert.deepEqual(errors, []);

  async function openAgain() {
    await view.button("Open shell · ADMIN").click();
    await view.answer("Confirm").click();
    await view.says("Shell open. It ends when the app detects this page's disconnection.");
    assert.equal(await view.output.textContent(), "");
  }
});

test("a lost connection drops the shell and its draft, and none opens by itself", {timeout: 180000}, async t => {
  const {page, shells, errors} = await open(t);
  const view = await thisComputer(page);
  await openShell(view);
  await shells({says: "private output"});
  await view.output.getByText("private output").waitFor();
  await view.input.fill("a line under review");
  await view.button("Run · ADMIN").click();
  await view.answer("Confirm").waitFor();
  await shells({drops: true});
  await view.pane.getByText(/^Connection lost\./).waitFor({state: "attached"});
  assert.equal((await shells())[0].running, false);
  await view.answer("Confirm").click();
  await view.pane.getByText("No shell is open on this computer for this page. Nothing was sent.").waitFor();
  assert.equal(await view.output.textContent(), "");
  assert.equal(await view.input.inputValue(), "");
  await view.button("Open shell · ADMIN").and(page.locator(":enabled")).waitFor();
  assert.deepEqual(typed(await shells()), [[]]);
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
  assert.deepEqual((await shells()).map(process => process.running), [false, true]);
  // Leaving the page ends the shell, and the next page has none.
  await page.goto("/work/scan/hosts");
  await page.getByRole("tab", {name: "Terminal"}).click();
  await view.button("This computer").click();
  await view.says("No shell open.");
  // The browser may drop the goodbye of a page that is leaving. The server then notices by its
  // own heartbeat, within 45 seconds.
  const left = Date.now();
  await until(async () => (await shells()).every(process => !process.running), 60);
  t.diagnostic("the shell of the page that left ended after " + (Date.now() - left) + " ms");
  assert.deepEqual(errors, []);
});

test("two tabs each hold their own shell, and a replaced one is ended", {timeout: 180000}, async t => {
  const {page, context, shells, errors} = await open(t);
  const one = await thisComputer(page);
  await openShell(one);
  await shells({says: "for the first tab"});
  await one.output.getByText("for the first tab").waitFor();
  const other = await context.newPage();
  const two = await thisComputer(other);
  await openShell(two);
  assert.equal(await two.output.textContent(), "");
  await two.input.fill("from the second");
  await two.button("Run · ADMIN").click();
  await two.answer("Confirm").click();
  await two.says("Sent to the shell.");
  assert.deepEqual(typed(await shells()), [[], ["from the second"]]);

  await two.input.fill("a draft for the old shell");
  await two.button("Replace shell · ADMIN").click();
  await two.dialog.getByText("The running shell is ended. A new one takes its place.").waitFor();
  await two.answer("Confirm").click();
  await until(async () => (await shells()).length === 3);
  await two.says("Shell open. It ends when the app detects this page's disconnection.");
  await until(async () => await two.input.inputValue() === "");
  assert.deepEqual((await shells()).map(process => process.running), [true, false, true]);
  // A write that may have gone says so.
  await shells({breaks: "flush"});
  await two.input.fill("uncertain");
  await two.button("Run · ADMIN").click();
  await two.answer("Confirm").click();
  await two.says("The line may have reached the shell. Read its output before sending it again.");
  assert.equal(await two.input.inputValue(), "uncertain");
  assert.equal(await one.output.textContent(), "for the first tab");
  assert.deepEqual(errors, []);
});

test("Open waits for its shell, so a second press cannot lose one", {timeout: 180000}, async t => {
  const {page, shells, errors} = await open(t);
  const view = await thisComputer(page);
  await view.says("No shell open.");
  await shells({holds: true});
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Waiting for the shell.");
  assert.equal((await shells()).length, 1);
  assert.ok(await view.button("Open shell · ADMIN").isDisabled());
  await shells({holds: false});
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
  await view.input.fill("for the first shell");
  await view.button("Run · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Sent to the shell.");
  assert.deepEqual(await shells(), [{lines: ["for the first shell"], running: true}]);

  // A confirmed replacement that never reached the app leaves the shell usable.
  await page.route("**/api/work/invoke", route => route.request().headers()["x-workspace-decision"]
    ? route.abort() : route.fallback());
  await view.button("Replace shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Outcome unknown. A shell may have started. Reload the page to open another.");
  assert.ok(await view.button("Replace shell · ADMIN").isDisabled());
  await page.unroute("**/api/work/invoke");
  await view.input.fill("still the first shell");
  await view.button("Run · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Sent to the shell.");
  assert.deepEqual(typed(await shells()), [["for the first shell", "still the first shell"]]);
  assert.deepEqual(errors, []);
});

test("a shell that another tab opened on this connection is not taken", {timeout: 180000}, async t => {
  const {page, context, shells, errors} = await open(t);
  const invoke = "**/api/work/invoke";
  const confirmed = route => route.request().headers()["x-workspace-decision"];
  const view = await thisComputer(page);
  await view.says("No shell open.");
  let socket;
  await page.route(invoke, route => {
    const event = route.request().postDataJSON();
    if (event.id === "terminal.reopen") socket = event.request.socket;
    return confirmed(route) ? route.abort() : route.fallback();
  });
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("Waiting for the shell.");

  const other = await context.newPage();
  const second = await thisComputer(other);
  await second.says("No shell open.");
  await other.route(invoke, route => {
    const event = route.request().postDataJSON();
    if (event.id !== "terminal.reopen") return route.fallback();
    return route.continue({postData: {...event, request: {...event.request, socket}}});
  });
  await second.button("Open shell · ADMIN").click();
  await second.answer("Confirm").click();
  await until(async () => (await shells()).length === 1);
  await shells({says: "for the other tab"});
  await second.says("Waiting for the shell.");
  await page.waitForTimeout(500);
  await view.says("Waiting for the shell.");
  assert.equal(await view.output.textContent(), "");
  assert.ok(await view.input.isDisabled());
  assert.deepEqual(errors, []);
});

test("an end is told as what is known of it", {timeout: 180000}, async t => {
  const {page, shells, errors} = await open(t);
  const view = await thisComputer(page);
  await openShell(view);
  await shells({stubborn: true});
  await view.says("The shell closed its output. Its program may still be running.");
  assert.equal((await shells())[0].running, true);
  assert.ok(await view.input.isDisabled());
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.says("The running shell did not end. Nothing was started.");
  await shells({stubborn: false});
  // A shell that ends as it starts did run, so nothing says that it was not started.
  await shells({brief: 5});
  await view.button("Open shell · ADMIN").click();
  await view.answer("Confirm").click();
  await view.pane.getByText(/^Shell ended/).waitFor();
  assert.equal(await view.pane.getByText(/Not started|Nothing was started/).count(), 0);
  assert.deepEqual((await shells()).map(process => process.running), [false, false]);
  await view.button("Open shell · ADMIN").and(page.locator(":enabled")).waitFor();
  assert.deepEqual(errors, []);
});

test("a tap opens the shell and sends a line at 390 pixels, on a running clock", {timeout: 180000}, async t => {
  const {page, shells, errors} = await open(t, {viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true});
  await page.goto("/work/devices/inventory");
  const view = terminal(page);
  await page.getByRole("tab", {name: "Terminal"}).tap();
  await view.button("This computer").tap();
  await view.says("No shell open.");
  await view.button("Open shell · ADMIN").tap();
  await view.answer("Confirm").tap();
  await view.says("Shell open. It ends when the app detects this page's disconnection.");
  for (const line of ["one", "two", "three"]) {
    await view.input.tap();
    await view.input.fill(line);
    await view.button("Run · ADMIN").tap();
    await view.dialog.getByText(line, {exact: true}).waitFor();
    if (line === "one") await picture(page, "line-review-390");
    await view.answer("Confirm").tap();
    await until(async () => await view.input.inputValue() === "");
  }
  assert.deepEqual(typed(await shells()), [["one", "two", "three"]]);
  await shells({says: "C:\\> done\r\n"});
  await view.output.getByText(/done/).waitFor();
  const dock = page.locator(".ws-dock");
  const height = () => dock.evaluate(node => node.offsetHeight);
  const before = await height();
  await page.getByRole("separator", {name: "Resize dock"}).press("End");
  assert.ok(await height() > before + 100, "the dock can be made tall enough to read the output");
  await picture(page, "shell-open-390");
  const wide = await view.pane.evaluate(node => [node.scrollWidth <= node.clientWidth,
    document.documentElement.scrollWidth <= innerWidth]);
  assert.deepEqual(wide, [true, true]);
  assert.deepEqual(errors, []);
});

test("the older page has one shell for each connection", {timeout: 180000}, async t => {
  const {page, shells} = await open(t);
  await page.goto("/reform?workspace=legacy");
  // Shown until this home has accepted it.
  const notice = page.getByRole("button", {name: "Accept", exact: true});
  if (await notice.isVisible()) await notice.click();
  await page.locator("#railtab-terminal").click();
  await page.getByRole("button", {name: /Local \(host shell\)/}).click();
  const line = page.getByRole("textbox", {name: "Host command"});
  const output = page.getByLabel("Host shell output");
  const reopen = page.getByRole("button", {name: "Reopen shell"});
  const run = async text => { await line.fill(text); await line.press("Enter"); };
  const typed = text => until(async () => (await shells({typed: true})).join("") === text);

  await until(() => line.isEnabled());
  await run("one");
  await typed("one\n");
  await shells({says: "an answer"});
  await output.getByText("an answer").waitFor();
  await shells({drops: true});
  await page.getByText("Local shell session ended.").waitFor();
  await until(() => reopen.isEnabled(), 30);
  await reopen.click();
  await until(() => line.isEnabled());
  await run("two");
  await typed("one\ntwo\n");

  await shells({leaves: 0});
  await output.getByText("[host shell exited (code 0)]").waitFor();
  await run("three");
  await output.getByText("[host shell not open]").waitFor();
  assert.ok(await reopen.isHidden(), "nothing offers a second shell on this connection");
  assert.deepEqual(await shells({typed: true}), ["one\n", "two\n"]);

  await page.reload();
  await page.locator("#railtab-terminal").click();
  await page.getByRole("button", {name: /Local \(host shell\)/}).click();
  await until(() => line.isEnabled());
  await run("four");
  await typed("one\ntwo\nfour\n");
});

test("an app without the shell says how to turn it on", {timeout: 120000}, async t => {
  const {page, shells, errors} = await open(t, {offered: false});
  const view = await thisComputer(page);
  await view.pane.getByText(/set CC_WEB_HOST_SHELL=1 to enable it/).waitFor();
  assert.ok(await view.button("Open shell · ADMIN").isDisabled());
  assert.ok(await view.input.isDisabled());
  await picture(page, "not-offered-1280");
  assert.deepEqual(await shells(), []);
  // The board's terminal is as it was.
  await view.button("Board").click();
  await view.pane.getByRole("textbox", {name: "Line for the board"}).waitFor();
  assert.equal(await view.input.count(), 0);
  assert.deepEqual(errors, []);
});

async function until(done, seconds = 8) {
  for (const end = Date.now() + seconds * 1000; Date.now() < end;) {
    if (await done()) return;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  assert.fail("The page did not get there.");
}
