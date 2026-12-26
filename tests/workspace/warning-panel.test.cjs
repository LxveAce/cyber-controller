"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {withOfflinePage} = require("./headless.cjs");

const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const manifest = JSON.parse(read("pages/capture/drive/warning.json"));
const low = "Less than 128 MiB of storage remains.";
const write = "Cannot save the recording.";
const endpoint = "/api/drive/warnings";

async function browserFor(t) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  return browser;
}

test("offline warning snapshots retain faults on failure, ignore old replies and release on close",
  async t => {
    const browser = await browserFor(t);
    const current = {session_id: "loop", quiet: true, warnings: [
      {code: "storage", text: low, acknowledged: false, occurrence: "a".repeat(32)}
    ]};
    const fixtures = {routes: {["GET " + endpoint]: {body: current}}};
    const html = '<!doctype html><body data-workspace><main id="document"></main></body>';
    await withOfflinePage(browser, {viewport: {width: 640, height: 720}},
      {html, fixtures, mount(harness) { window.offline = harness; }}, async page => {
        for (const file of ["kit/tokens", "pages/capture/drive"]) {
          await page.addStyleTag({content: read(file + ".css")});
        }
        for (const file of ["kit/routes", "pages/capture/drive/warning"]) {
          await page.addScriptTag({content: read(file + ".js")});
        }
        await page.evaluate(async ({routes, manifest}) => {
          const router = WorkspaceRoutes.createRouter({...routes, modules: [
            {slug: manifest.extends, page: "drive", panels: [manifest]}
          ]});
          window.state = {documentId: "drive", revision: 1, role: "operator", synthetic: true,
            registry: {reason: () => null}, fetch: offline.fetch, connected: true};
          window.view = await router.mountPage("drive", null, document.getElementById("document"), state);
          window.update = patch => view.update(state = {...state, revision: state.revision + 1, ...patch});
        }, {manifest, routes: JSON.parse(read("kit/routes.json"))});
        const ack = page.getByRole("button", {name: /Acknowledge warning/});
        await ack.waitFor();
        await page.emulateMedia({forcedColors: "active"});
        await page.evaluate(() => { document.body.style.zoom = "200%"; });
        assert.ok(await page.locator(".ws-drive").evaluate(el => el.scrollWidth <= el.clientWidth));
        await page.evaluate(() => update({connected: false}));
        assert.ok(await ack.isDisabled());
        assert.ok(await page.getByText(low, {exact: true}).isVisible());
        await page.evaluate(() => update({connected: true, fetch: async () => { throw Error(); }}));
        await page.getByText(/status unknown/).waitFor();
        assert.ok(await ack.isDisabled());
        await page.evaluate(() => {
          update({fetch: (path, options) => new Promise(resolve => {
            window.pending = options.signal;
            window.finish = resolve;
          })});
          update({role: "viewer", fetch: offline.fetch});
          finish(Response.json({session_id: null, warnings: []}));
        });
        await page.getByText("Read only").waitFor();
        assert.equal(await ack.count(), 0);
        assert.ok(await page.evaluate(() => pending.aborted));
        await page.evaluate(() => update({fetch: async () => Response.json({}, {status: 403})}));
        await page.getByText("Access denied.").waitFor();
        assert.equal(await page.getByText(low).count(), 0);
        await page.evaluate(() => {
          update({fetch: (path, options) => new Promise(() => { window.pending = options.signal; })});
          view.destroy();
        });
        assert.ok(await page.evaluate(() => pending.aborted));
        assert.equal(await page.locator(".ws-drive").count(), 0);
      });
  });

async function openDrive(t) {
  const browser = await browserFor(t);
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_route_warning"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  page.setDefaultTimeout(10000);
  const errors = [];
  const posts = [];
  let signedOut = false;
  const origin = "https://workspace.invalid";
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    server.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });

  function send(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    return lines.next().then(line => {
      assert.ok(!line.done);
      return JSON.parse(line.value);
    });
  }

  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "x-workspace-decision", "x-workspace-confirm",
        "content-type"].includes(key)));
    const message = {path: url.pathname, method: request.method(), headers, data: request.postData()};
    if (signedOut && url.pathname === endpoint) message.anonymous = true;
    const reply = await send(message);
    if (message.path === "/api/work/invoke") {
      const {id, request: target} = JSON.parse(message.data);
      if (id === "drive.acknowledge") posts.push({target, status: reply.status});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/capture/drive");
  const panel = page.locator("#document > section").filter({has: page.getByRole("heading",
    {name: manifest.title, exact: true})});
  await panel.getByText("Detection alerts quiet").waitFor();
  const refresh = panel.getByRole("button", {name: "Refresh warnings"});
  const change = value => send({change: value});
  return {page, panel, refresh, posts, change, signOut() { signedOut = true; }};
}

test("Drive keeps quiet storage faults visible and refuses a replaced warning during review", async t => {
  const {page, panel, refresh, posts, change, signOut} = await openDrive(t);
  const lowButton = panel.getByRole("button", {name: /Acknowledge warning.*128 MiB/});
  const review = page.locator("dialog[open]");
  const confirm = review.getByRole("button", {name: "Confirm", exact: true});
  await refresh.focus();
  await page.keyboard.press("Tab");
  assert.ok(await lowButton.evaluate(el => el.matches(":focus-visible")));
  await page.keyboard.press("Enter");
  await review.waitFor();
  assert.match(await review.innerText(), /128 MiB/);
  await confirm.press("Enter");
  await panel.getByText("Acknowledged", {exact: true}).waitFor();
  assert.ok(await panel.getByText(low, {exact: true}).isVisible());
  assert.match(await panel.innerText(), /1 warning/);
  assert.equal(await lowButton.count(), 0);
  await change("fail");
  await refresh.press("Enter");
  await panel.getByText(write, {exact: true}).waitFor();
  assert.match(await panel.innerText(), /3 warnings/);
  const writeButton = panel.getByRole("button", {name: /Acknowledge warning.*Cannot save/});
  await writeButton.press("Space");
  await review.waitFor();
  assert.match(await review.innerText(), /Cannot save/);
  await confirm.click();
  await panel.getByText("Acknowledged", {exact: true}).nth(1).waitFor();
  assert.ok(await panel.getByText(write, {exact: true}).isVisible());
  assert.notEqual(posts[0].target.occurrence, posts[2].target.occurrence);
  await change(200);
  await refresh.click();
  await panel.getByText(write, {exact: true}).waitFor({state: "detached"});
  assert.equal(await panel.getByText(low, {exact: true}).count(), 0);
  await change(96);
  await refresh.click();
  await lowButton.waitFor();
  await lowButton.click();
  await review.waitFor();
  await change(200);
  await change(96);
  await confirm.click();
  await panel.getByText(/Warning not acknowledged/).waitFor();
  assert.deepEqual(posts.map(entry => entry.status), [428, 200, 428, 200, 428, 409]);
  assert.notEqual(posts[0].target.occurrence, posts[4].target.occurrence);
  assert.ok(await lowButton.isEnabled());
  signOut();
  await refresh.click();
  await panel.getByText("Access denied.").waitFor();
  assert.equal(await lowButton.count(), 0);
});

test("Drive announces sustained position loss and recovery without moving keyboard focus", async t => {
  const {page, panel, refresh, change} = await openDrive(t);
  const status = panel.getByRole("status");
  await panel.getByRole("button", {name: /Acknowledge warning.*128 MiB/}).click();
  await page.locator("dialog[open]").getByText("Confirm", {exact: true}).click();
  await panel.getByText("Acknowledged", {exact: true}).waitFor();
  await change([1, false]);
  await change([15, false]);
  await refresh.press("Enter");
  await panel.getByText(/1 warning/).waitFor();
  assert.doesNotMatch(await panel.innerText(), /Position lost/);
  const navigation = page.locator('#stage-capture a[aria-current="page"]');
  await navigation.focus();
  assert.ok(await navigation.evaluate(el => el === document.activeElement));
  await change([16, false]);
  await status.filter({hasText: "Position lost."}).waitFor();
  assert.ok(await navigation.evaluate(el => el === document.activeElement));
  assert.match(await panel.innerText(), /Since 22:13:21 UTC · Announced 22:13:36 UTC/);
  assert.match(await panel.innerText(), /2 warnings/);
  const proof = process.env.WARNING_PROOF;
  if (proof) {
    await panel.evaluate(el => el.scrollIntoView({block: "center"}));
    await page.screenshot({path: proof});
  }
  await change([18, true]);
  await change([21, true]);
  await status.filter({hasText: "Position restored."}).waitFor();
  assert.ok(await navigation.evaluate(el => el === document.activeElement));
  assert.match(await panel.innerText(), /Since 22:13:38 UTC · Announced 22:13:41 UTC/);
  assert.match(await panel.innerText(), /1 warning/);
  assert.equal(await panel.getByRole("button", {name: /Position lost/}).count(), 0);
  assert.ok(await panel.getByText("Acknowledged", {exact: true}).isVisible());
});
