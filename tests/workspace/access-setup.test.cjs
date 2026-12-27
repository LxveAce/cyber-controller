"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const base = "../../src/ui/web/workspace/";
const setup = require(base + "pages/settings/access-setup.js");
const manifest = require(base + "pages/settings/access-setup.json");
const routes = require(base + "kit/routes.js");
const catalog = require(base + "kit/routes.json");
const { createRegistry } = require(base + "kit/registry.js");

const gate = {
  state: "configured", policy: "either", has_password: true, has_key: true, key_id: "Demo USB",
  has_recovery: true, recovery_confirmed: true, recovery_unconfirmed: false, recovery_proven: true,
  vault: "ok", vault_factors: ["password", "key", "recovery"], duress_threshold: 0,
  locked: false, change_pending: false
};
const limits = { threshold: 0, floor: 3, limit: 100,
  destroys: ["Encrypted vault", "Gate settings", "Secure container"], keeps: ["Other files"] };
const snapshot = { version: 1, commands: manifest.commands, revision: "sample", disabled: {} };

test("setup is a local operator pane of Access with classified, redacted commands", () => {
  const url = "/work/settings/access?pane=setup";
  assert.throws(() => routes.createRouter(catalog).resolve(url), routes.LocationError);
  const router = routes.createRouter(catalog, { authorize: (slug, refs) =>
    slug === "access" && refs.pane === "setup" });
  const route = router.resolve(url);
  assert.equal(route.slug, manifest.page);
  const settings = catalog.stages.find(s => s.id === "settings");
  assert.equal(settings.pages.find(p => p.slug === route.slug).panes[route.refs.pane], manifest.slug);
  const registry = createRegistry(snapshot, setup.catalog);
  const access = { context: "document", host: "browser", role: "operator", capabilities: { local: true } };
  assert.deepEqual(registry.commands.map(c => c.id).sort(), [...setup.catalog.handlers].sort());
  for (const item of registry.commands) {
    assert.equal(item.page, "access");
    assert.equal(item.handler, item.id);
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, role: "viewer" }));
    if (item.id !== "access-setup.close")
      assert.ok(registry.reason(item.id, { ...access, capabilities: {} }));
    assert.ok(!["current", "new", "code"].some(name => Object.hasOwn(item.requestSchema, name)));
    if (["status", "drives", "close"].includes(item.id.split(".")[1])) {
      assert.deepEqual(item.dangerClass, ["READ"]);
      continue;
    }
    assert.equal(item.confirmation, "required");
    assert.ok(item.dangerClass.includes("ADMIN"));
    if (/\.(remove|duress|clear|confirm)$/.test(item.id)) assert.ok(item.dangerClass.includes("ERASES"));
    for (const risk of item.dangerClass) assert.ok(item.menuPath.at(-1).includes(risk));
    for (const field of ["current", "new", "code"]) assert.ok(item.outputs[0].redact.includes(field));
  }
});

test("duress accepts off and the gate's inclusive range only", () => {
  for (const n of ["0", "3", "41", "100"]) assert.ok(setup.validThreshold(n, limits));
  for (const n of ["", " ", "-1", "1", "2", "03", "3.0", "101", "3e1"])
    assert.equal(setup.validThreshold(n, limits), false);
});

test("missing or contradictory gate evidence cannot confirm a change", () => {
  for (const [name, request] of Object.entries({
    password: {}, key: { drive: "Demo" }, make: {}, policy: { policy: "both" },
    duress: { threshold: 3 }, remove: {}, clear: {}, confirm: {}
  })) {
    for (const result of [null, { ok: false, state: gate }, { ok: true, state: {} },
      { ok: true, error: "unfinished", state: gate }])
      assert.equal(setup.outcome(name, result, request), undefined);
  }
  for (const name of ["make", "key", "policy", "clear", "remove", "duress"])
    assert.equal(setup.outcome(name, { ok: true, state: gate }, {}), undefined);
});

function shell() {
  const read = file => fs.readFileSync(path.resolve(__dirname, base, file), "utf8");
  const files = ["kit/frame", "kit/tokens", "pages/settings/access-setup"];
  const styles = files.map(file => "<style>" + read(file + ".css") + "</style>");
  const scripts = ["kit/routes", "kit/registry", ...files].map(file => "<script>" + read(file + ".js") + "</script>");
  const sample = JSON.stringify({ catalog, snapshot, gate, limits });
  const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => [...styles, ...scripts, "<script>window.sample=" + sample + "</script></body>"].join(""));
  return { html, fixtures: {}, async mount() {
    const { gate, limits, catalog, snapshot } = sample;
    const initial = { documentId: "setup", revision: 1, page: "Access",
      breadcrumb: "Settings / Access / Setup", session: "Offline sample", connected: true, devices: [] };
    const frame = WorkspaceFrame.mount(document, { initial });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("settings"), "Settings");
    const router = WorkspaceRoutes.createRouter(catalog);
    window.calls = [];
    window.answers = [];
    let acknowledge;
    window.held = new Promise(resolve => { acknowledge = resolve; });
    window.ticket = "sample-session";
    window.drives = { drives: ["Sample USB", "Sample fixed"], fixed: ["Sample fixed"],
      fixed_mark: "reports as built in", fixed_note: "An internal drive proves nothing." };
    const options = { ...initial, role: "operator", host: "qtwebengine", capabilities: { local: true },
      registry: CCCommandRegistry.createRegistry(snapshot, CCAccessSetup.catalog),
      csrf: () => ticket, stopAll: frame.requestStop, close: () => { window.closedPane = true; },
      async fetch(url, init) {
        const body = init.body && JSON.parse(init.body);
        calls.push({ url, body, csrf: init.headers?.["X-CSRF-Token"], method: init.method, cache: init.cache });
        if (url === "/api/gate-status") {
          if (window.checking) await new Promise(resolve => { window.checkedGate = resolve; });
          return Response.json(gate);
        }
        if (url === "/api/gate/duress" && !body) return Response.json(limits);
        if (url === "/api/gate/drives") return Response.json(drives);
        const answer = answers.shift();
        if (!answer || url !== "/api/gate/" + answer.path) throw Error("Unexpected request");
        if (answer.hold) return new Promise(resolve => {
          window.release = resolve;
          acknowledge();
        });
        if (answer.error) return Response.json({ error: answer.error, message: "private sample reply" },
          { status: answer.status || 409 });
        Object.assign(gate, answer.state);
        limits.threshold = gate.duress_threshold;
        return Response.json({ ok: true, state: gate, duress: limits, ...answer.result });
      } };
    window.view = await router.mountPage("access-setup", CCAccessSetup, document.getElementById("document"), options);
    await view.ready;
  } };
}

async function bounds(page) {
  const overflow = await page.evaluate(() =>
    [document.documentElement, document.querySelector("main"), ...document.querySelectorAll(".access-setup, .access-setup *")]
      .filter(el => el.clientWidth && !el.matches("input,option,select") && el.scrollWidth > el.clientWidth + 1)
      .map(el => el.className || el.tagName));
  assert.deepEqual(overflow, []);
  const box = await page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all").boundingBox();
  assert.ok(box && box.y >= 0 && box.x >= 0 && box.x + box.width <= page.viewportSize().width &&
    box.y + box.height <= page.viewportSize().height);
}

function controls(page) {
  const pane = page.locator(".access-setup");
  const dialog = pane.locator("dialog[open]");
  const field = name => pane.getByLabel(name, { exact: true });
  const button = name => pane.getByRole("button", { name });
  async function click(name) {
    await button(name).first().click();
    await page.evaluate(() => view.ready);
  }
  const confirm = async () => {
    await dialog.getByRole("button", { name: /ADMIN/ }).click();
    await page.evaluate(() => view.ready);
  };
  const status = () => pane.getByRole("status").innerText();
  const respond = (...replies) => page.evaluate(data => { answers.push(...data); }, replies);
  const posts = () => page.evaluate(() => calls.filter(c => c.method === "POST"));
  return { pane, dialog, field, button, click, confirm, status, respond, posts };
}

let launched;
function browser() {
  if (!launched) {
    const { chromium } = require("playwright-core");
    launched = chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  }
  return launched;
}

test.after(async () => {
  if (launched) await (await launched).close();
});

const offline = async walk => withOfflinePage(await browser(), { viewport: { width: 1440, height: 900 } }, shell(), walk);

test("offline shell keeps keyboard focus, cancellation, STOP ALL and narrow layouts usable", async () => {
  let image;
  for (const [width, height, theme, forcedColors, deviceScaleFactor] of [
    [1440, 900, "dark", "none", 1], [1024, 768, "light", "none", 1],
    [512, 384, "dark", "active", 2], [360, 640, "light", "none", 1]
  ]) {
    await withOfflinePage(await browser(), { viewport: { width, height }, forcedColors,
      deviceScaleFactor, reducedMotion: "reduce" }, shell(), async page => {
      const { button, field, dialog, posts } = controls(page);
      await page.evaluate(theme => {
        document.body.dataset.theme = theme;
        document.querySelector("[data-workspace]").dataset.theme = theme;
      }, theme);
      await bounds(page);
      await field("Policy").focus();
      await page.keyboard.press("Tab");
      const apply = button(/^Apply policy/).first();
      assert.ok(await apply.evaluate(el => el.matches(":focus-visible")));
      if (width === 1440) image = await page.screenshot();
      await page.keyboard.press("Enter");
      const focus = () => page.evaluate(() => document.activeElement.textContent);
      assert.equal(await focus(), "Cancel");
      await bounds(page);
      await page.keyboard.press("Shift+Tab");
      assert.ok(await field("Current admin password").evaluate(el => el.matches(":focus-visible")));
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "detached" });
      assert.equal(await dialog.count(), 0);
      assert.match(await focus(), /^Apply policy/);
      await page.keyboard.press("Enter");
      await page.keyboard.press("Control+Shift+F12");
      assert.equal(await dialog.count(), 0);
      assert.ok(await page.locator("#receipts").isVisible());
      assert.deepEqual(await posts(), []);
    });
  }
  const proof = process.env.ACCESS_SETUP_PROOF;
  if (proof) fs.writeFileSync(proof, image, { flag: "wx" });
});

test("password failure, expired session and newer revisions discard credentials and late results", () =>
  offline(async page => {
    const { pane, dialog, field, click, confirm, status, respond, posts } = controls(page);
    async function password(again = "sample-new") {
      await field("New admin password").fill("sample-new");
      await field("Confirm password").fill(again);
      await click(/^Set \/ change/);
    }
    await password("mismatch");
    assert.match(await status(), /do not match/);
    assert.deepEqual(await posts(), []);
    await password();
    const current = field("Current admin password");
    assert.equal(await current.getAttribute("type"), "password");
    await current.fill("sample-old");
    await respond({ path: "password", error: "not_proved", status: 403 });
    await confirm();
    assert.match(await status(), /Admin password not changed.*Credentials rejected/);
    assert.doesNotMatch(await pane.textContent(), /sample-old|sample-new|private sample reply/);
    assert.deepEqual(await posts(), [{ url: "/api/gate/password", method: "POST",
      csrf: "sample-session", cache: "no-store", body: { current: "sample-old", new: "sample-new" } }]);
    await click("Reload gate");
    assert.equal(await field("New admin password").inputValue(), "");
    await password();
    await page.evaluate(() => { window.ticket = "rotated"; });
    await confirm();
    assert.match(await status(), /Session changed/);
    assert.equal((await posts()).length, 1);
    await click("Reload gate");
    await password();
    await current.fill("sample-old");
    await page.evaluate(async () => { view.update({ documentId: "setup", revision: 2 }); await view.ready; });
    assert.equal(await dialog.count(), 0);
    assert.equal(await field("Confirm password").inputValue(), "");
    await password();
    await respond({ path: "password", hold: true });
    await dialog.getByRole("button", { name: /ADMIN/ }).click();
    await page.evaluate(async () => {
      const late = view.ready;
      await Promise.race([window.held, late.then(() => { throw Error("Expected a pending password request"); })]);
      view.update({ documentId: "setup", revision: 3 });
      await view.ready;
      window.release(Response.json({ ok: true, state: sample.gate }));
      await late;
    });
    assert.match(await status(), /Document changed/);
    await password();
    await respond({ path: "password" });
    await confirm();
    assert.match(await status(), /Admin password set/);
    await page.evaluate(() => view.update({ documentId: "setup", revision: 4, role: "viewer" }));
    assert.match(await pane.innerText(), /operator access/);
    assert.equal(await pane.locator("input").count(), 0);
  }));

test("STOP ALL leaves a submitted policy result visible", () =>
  offline(async page => {
    const { dialog, field, click, status, respond, posts } = controls(page);
    await page.evaluate(() => { window.checking = true; });
    await field("Policy").selectOption("password");
    await click(/^Apply policy/);
    await dialog.getByRole("button", { name: /ADMIN/ }).click();
    await page.waitForFunction(() => window.checkedGate);
    await page.keyboard.press("Control+Shift+F12");
    await page.evaluate(() => { window.checking = false; checkedGate(); return view.ready; });
    assert.match(await status(), /Cancelled before submission/);
    assert.deepEqual(await posts(), []);
    await field("Policy").selectOption("password");
    await click(/^Apply policy/);
    await respond({ path: "policy", hold: true });
    await dialog.getByRole("button", { name: /ADMIN/ }).click();
    await page.evaluate(() => held);
    await page.keyboard.press("Control+Shift+F12");
    await page.evaluate(() => {
      release(Response.json({ ok: true, state: { ...sample.gate, policy: "password" } }));
      return view.ready;
    });
    assert.equal(await dialog.count(), 0);
    assert.match(await status(), /Policy set to Password only/);
  }));

test("policy exceptions require another decision and changed targets cancel the request", () =>
  offline(async page => {
    const { dialog, field, click, confirm, status, respond, posts } = controls(page);
    await field("Policy").selectOption("password");
    await click(/^Apply policy/);
    await respond({ path: "policy", error: "needs_answer" }, { path: "policy", state: { policy: "password" } });
    await confirm();
    assert.match(await dialog.innerText(), /without a verified recovery code/);
    assert.equal((await posts()).length, 1);
    await confirm();
    assert.match(await status(), /Policy set to Password only/);
    assert.deepEqual((await posts()).map(p => p.body.without_code), [undefined, "yes"]);
    await click(/^Apply policy/);
    await page.evaluate(() => { sample.gate.key_id = "Replaced"; });
    await confirm();
    assert.match(await status(), /Gate settings changed/);
    assert.equal((await posts()).length, 2);
  }));

test("drive refresh, fixed drive warning, lost selection, failed write and verified key", () =>
  offline(async page => {
    const { dialog, field, button, click, confirm, status, respond, posts } = controls(page);
    const write = /^Create physical/;
    assert.ok(await button(write).isDisabled());
    await field("Drive").selectOption("Sample fixed");
    await click(write);
    assert.match(await dialog.innerText(), /internal drive proves nothing/);
    await page.evaluate(() => { drives.drives = []; });
    await confirm();
    assert.match(await status(), /selected drive changed/);
    assert.equal((await posts()).length, 0);
    await click("Reload gate");
    assert.ok(await button(write).isDisabled());
    await page.evaluate(() => { drives.drives = ["Sample USB"]; });
    await click("Refresh");
    await field("Drive").selectOption("Sample USB");
    await click(write);
    await respond({ path: "key", error: "not_written", status: 500 });
    await confirm();
    assert.match(await status(), /could not be written/);
    await click(write);
    await respond({ path: "key", state: { key_id: "New key" }, result: { key_id: "New key" } });
    await confirm();
    assert.match(await status(), /New key created on Sample USB/);
  }));

test("STOP ALL during code creation leaves a way to replace the unseen code", () =>
  offline(async page => {
    const { pane, dialog, click, status, respond, button } = controls(page);
    await click(/^Make a recovery/);
    await respond({ path: "recovery-code", hold: true });
    await dialog.getByRole("button", { name: /ADMIN/ }).click();
    await page.evaluate(() => held);
    await page.keyboard.press("Control+Shift+F12");
    await page.evaluate(() => {
      sample.gate.has_recovery = sample.gate.recovery_unconfirmed = true;
      release(Response.json({ ok: true, state: sample.gate, code: "sample-unseen" }));
      return view.ready;
    });
    assert.equal(await dialog.count(), 0);
    assert.doesNotMatch(await pane.textContent(), /sample-unseen/);
    assert.equal(await status(), "A new recovery code exists but is not confirmed. Select Make a recovery code to replace it.");
    assert.ok(await button(/^Make a recovery/).isEnabled());
  }));

test("one-time code, deferral, confirmation and both removal questions stay distinct", () =>
  offline(async page => {
    const { pane, dialog, click, confirm, status, respond, posts } = controls(page);
    async function make() {
      await click(/^Make a recovery/);
      await respond({ path: "recovery-code", state: { recovery_unconfirmed: true },
        result: { code: "sample-once" } });
      await confirm();
      assert.equal(await dialog.locator("code").textContent(), "sample-once");
    }
    await make();
    await click("Not yet");
    assert.match(await status(), /Not confirmed/);
    assert.doesNotMatch(await pane.textContent(), /sample-once/);
    await make();
    await respond({ path: "recovery-code/confirm", state: { recovery_unconfirmed: false } });
    await confirm();
    assert.deepEqual((await posts()).at(-1).body, { code: "sample-once" });
    assert.match(await status(), /Recovery code confirmed/);
    assert.doesNotMatch(await pane.textContent(), /sample-once/);
    await click(/^Remove it/);
    const path = "recovery-code/remove";
    await respond({ path, error: "needs_answer" }, { path, error: "needs_open_vault" },
      { path, state: { has_recovery: false, recovery_confirmed: false }, result: { gate_only: true } });
    await confirm();
    assert.match(await dialog.innerText(), /permanently lock/);
    await confirm();
    assert.match(await dialog.innerText(), /vault is closed/);
    await confirm();
    assert.match(await status(), /gate only/);
    assert.deepEqual((await posts()).slice(-3).map(p => p.body), [
      { current: "" }, { current: "", without_code: "yes" },
      { current: "", without_code: "yes", gate_only: "yes" }
    ]);
    await click(/^Remove it/);
    assert.match(await status(), /no recovery code/);
  }));

test("wipe confirmation needs matching counts, clear discloses the retained vault and Close exits", () =>
  offline(async page => {
    const { dialog, field, click, confirm, status, respond, posts } = controls(page);
    await field("Attempt limit").fill("1");
    await click(/^Apply ·/);
    assert.match(await status(), /Invalid attempt/);
    await field("Attempt limit").fill("5");
    await click(/^Apply ·/);
    assert.match(await dialog.innerText(), /Secure container/);
    assert.match(await dialog.innerText(), /Other files/);
    await field("Repeat attempt limit").fill("6");
    await confirm();
    assert.match(await dialog.innerText(), /limits must match/);
    assert.equal((await posts()).length, 0);
    await field("Repeat attempt limit").fill("5");
    await respond({ path: "duress", state: { duress_threshold: 5 } });
    await confirm();
    assert.match(await status(), /on after 5/);
    assert.deepEqual((await posts())[0].body, { threshold: "5", again: "5", current: "" });
    await field("Attempt limit").fill("0");
    await click(/^Apply ·/);
    await respond({ path: "duress", state: { duress_threshold: 0 } });
    await confirm();
    assert.match(await status(), /off immediately/);
    await click(/^Clear gate/);
    assert.match(await dialog.innerText(), /file permissions/);
    await respond({ path: "remove", result: { vault_kept: true }, state: {
      state: "unconfigured", has_password: false, has_key: false, has_recovery: false,
      recovery_confirmed: false, vault_kept_open: true } });
    await confirm();
    assert.match(await status(), /retained vault/);
    await click("Close");
    assert.ok(await page.evaluate(() => window.closedPane));
  }));

test("unfinished removal, denied local access and a missing gate snapshot never look successful", () =>
  offline(async page => {
    const { pane, click, confirm, status, respond, posts } = controls(page);
    await click(/^Remove it/);
    await respond({ path: "recovery-code/remove", error: "unfinished" });
    await confirm();
    assert.match(await status(), /removal unfinished/);
    await page.evaluate(() => { sample.gate.state = "corrupt"; });
    await click("Reload gate");
    assert.match(await status(), /native gate recovery/);
    await page.evaluate(() => { sample.gate.state = null; });
    await click("Reload gate");
    assert.match(await status(), /unavailable or inconsistent/);
    assert.equal((await posts()).length, 1);
    const count = await page.evaluate(() => {
      const before = calls.length;
      view.update({ documentId: "setup", revision: 2, capabilities: { local: false } });
      return calls.length - before;
    });
    assert.equal(count, 0);
    assert.match(await pane.innerText(), /on this computer/);
  }));
