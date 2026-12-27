"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const access = require("../../src/ui/web/workspace/pages/settings/access.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/access.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");

const gate = {
  state: "configured", has_password: true, has_key: true, key_id: "Sample A",
  policy: "either", vault: "ok", has_recovery: false, recovery_confirmed: false,
  recovery_unconfirmed: false, recovery_proven: null, duress_threshold: 0
};
const wipe = {
  threshold: 0, floor: 5, limit: 20, destroys: ["Vault keys", "Recovery access"],
  keeps: ["Plaintext exports", "Copies stored elsewhere"]
};

test("Access belongs to Settings and separates host proof from local-only changes", () => {
  const page = routes.stages.find(s => s.id === "settings").pages.find(p => p.slug === manifest.slug);
  assert.equal(page.label, "Access");
  assert.equal(page.panes.setup, "access-setup");
  const registry = access.createRegistry(manifest);
  const current = { context: "document", host: "browser", role: "operator",
    capabilities: { madeHere: true, localOnly: true }, documentId: "sample", revision: 1 };
  for (const command of registry.commands) {
    assert.equal(command.handler, command.id);
    assert.ok(registry.reason(command.id, { ...current, role: "viewer" }));
    for (const host of ["browser", "webview", "qtwebengine"]) {
      assert.equal(registry.reason(command.id, { ...current, host }), null);
    }
    if (command.confirmation === "required") {
      assert.ok(registry.reason(command.id, { ...current, capabilities: { madeHere: false } }));
      assert.ok(command.outputs[0].redact.includes("code"));
    }
  }
  const network = { ...current, capabilities: { madeHere: true, localOnly: false } };
  assert.equal(registry.reason("access.login", network), null);
  assert.ok(registry.reason("access.policy", network));
  for (const key of ["remove", "drop", "removeCode", "reset", "wipe"]) {
    assert.ok(registry.commands.find(c => c.id === "access." + key).dangerClass.includes("ERASES"));
  }
  assert.throws(() => registry.resolve({ id: "access.make", registryRevision: registry.revision,
    documentId: "sample", revision: 0, request: {} }, current), /stale/);
});

test("Unreadable gates never look open and vault transitions retain warnings", () => {
  for (const state of [null, {}, { state: "unconfigured", vault: "ok" }, { state: "corrupt" },
    { state: "wiped", left_after_wipe: 2 }, { ...gate, policy: "unknown" }]) {
    assert.equal(access.gateStatus(state).editable, false);
  }
  assert.ok(access.gateStatus({ state: "unconfigured", vault: "absent" }).editable);
  assert.match(access.gateStatus({ ...gate, vault_both: "failed", vault_factors: ["key"] }).message, /key alone/);
  assert.match(access.gateStatus({ ...gate, locked: true, remaining_secs: 15 }).message, /15 seconds/);
  assert.match(access.gateStatus({ ...gate, vault_both: "waiting", both_needs_answer: true }).message, /apply the policy/);
});

test("Pending, confirmed and vault-proven recovery are distinct", () => {
  const pending = { ...gate, has_recovery: true, recovery_unconfirmed: true };
  assert.match(access.recoveryStatus(pending), /already works/);
  const confirmed = { ...pending, recovery_confirmed: true };
  assert.match(access.recoveryStatus(confirmed), /Both codes work/);
  assert.doesNotMatch(access.recoveryStatus(confirmed), /opened/);
  assert.match(access.recoveryStatus({ ...confirmed, recovery_proven: false }), /yet to prove/);
  assert.match(access.recoveryStatus({ ...confirmed, recovery_proven: true }), /opened/);
  assert.ok(access.matchesEnding("SAMPLE-0112", "o-iL 2"));
  for (const text of ["", "12", "1112", "SAMPLE-0112"]) assert.ok(!access.matchesEnding("SAMPLE-0112", text));
});

test("Wipe review needs both lists and a bounded threshold", () => {
  assert.ok(access.validWipe(wipe));
  for (const change of [{ keeps: [] }, { destroys: [""] }, { threshold: 21 }, { floor: -1 }]) {
    assert.equal(access.validWipe({ ...wipe, ...change }), false);
  }
});

test("A successful reply must identify the requested change", () => {
  const result = { ok: true, state: gate };
  assert.ok(access.confirmsGate("policy", { policy: "either" }, result));
  assert.equal(access.confirmsGate("policy", { policy: "key" }, result), false);
  assert.equal(access.confirmsGate("remove", {}, { ...result, vault_kept: true }), false);
  assert.equal(access.confirmsGate("key", {}, { ...result, key_id: "Sample B" }), false);
  assert.equal(access.confirmsGate("make", {}, result), false);
  assert.equal(access.confirmsGate("wipe", { threshold: 7 }, { ...result, duress: { ...wipe, threshold: 7 } }), false);
});

function shell() {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/settings/access"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "pages/settings/access"];
  const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => styles.map(p => "<style>" + read(p + ".css") + "</style>").join("") +
      scripts.map(p => "<script>" + read(p + ".js") + "</script>").join("") +
      "<script>window.sample = " + JSON.stringify({ gate, wipe, routes, manifest }) + "</script></body>");
  return { html, fixtures: {}, async mount() {
    const initial = { documentId: "sample", revision: 1, page: "Access", breadcrumb: "Settings / Access",
      session: "Sample session", connected: false };
    const frame = WorkspaceFrame.mount(document, { initial });
    document.querySelector(".stage").textContent = "Settings";
    const settings = { safety: { confirm_dangerous: true, suppress_all_warnings: false },
      security: { secure_container: false } };
    window.posts = [];
    window.reads = [];
    window.options = {
      ...initial, host: "webview", role: "operator", capabilities: { localOnly: true, madeHere: true },
      registry: CCAccess.createRegistry(sample.manifest), csrf: "sample", stopAll: frame.requestStop,
      copy: text => { window.copied = text; },
      async fetch(url, init) {
        if (init.method !== "POST") {
          reads.push(url);
          const fixtures = {
            "/api/gate-status": sample.gate, "/api/gate/duress": sample.wipe,
            "/api/gate/drives": { drives: ["Sample drive"], fixed: ["Sample drive"], fixed_mark: "fixed", fixed_note: "Check the drive before writing." },
            "/api/settings": { ok: true, settings },
            "/api/remote-access": { username: "sample", source: "saved", local_only: true }
          };
          return Response.json(fixtures[url]);
        }
        if (init.headers["X-CSRF-Token"] !== "sample" || init.redirect !== "error") throw Error("Missing protection");
        const body = JSON.parse(init.body);
        posts.push({ url, body });
        if (window.hold) return new Promise(resolve => { window.reply = data => resolve(Response.json(data)); });
        if (window.delay) await new Promise(resolve => { window.release = resolve; });
        const state = sample.gate;
        if (url === "/api/gate/policy") {
          if (!body.without_code && !state.recovery_proven) {
            return Response.json({ error: "needs_answer", message: "Losing either factor would lock the vault." }, { status: 409 });
          }
          state.policy = body.policy;
        } else if (url === "/api/gate/recovery-code") {
          Object.assign(state, { has_recovery: true, recovery_unconfirmed: true });
          return Response.json({ ok: true, state, code: "TEST-ABCD" });
        } else if (url === "/api/gate/recovery-code/confirm") {
          if (body.code !== "TEST-ABCD") throw Error("Wrong code");
          Object.assign(state, { recovery_confirmed: true, recovery_unconfirmed: false, recovery_proven: true });
        } else if (url === "/api/gate/recovery-code/drop") {
          state.recovery_unconfirmed = false;
        } else if (url === "/api/settings") {
          Object.assign(settings.security, body.security);
          return Response.json({ ok: true, settings });
        } else if (url === "/api/gate/duress") {
          sample.wipe.threshold = state.duress_threshold = Number(body.threshold);
          return Response.json({ ok: true, state, duress: sample.wipe });
        } else throw Error("Unexpected request");
        return Response.json({ ok: true, state });
      }
    };
    const router = WorkspaceRoutes.createRouter(sample.routes);
    window.view = await router.mountPage("access", CCAccess, document.getElementById("document"), options);
    await view.ready;
  } };
}

async function bounds(page) {
  const failures = await page.evaluate(() => {
    const nodes = document.querySelectorAll("html, main, #document, .access-page, .access-page :not(input, option)");
    return [...nodes].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
      .map(el => el.className || el.tagName);
  });
  assert.deepEqual(failures, []);
  const stop = page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all");
  assert.ok(await stop.evaluate(el => {
    const rect = el.getBoundingClientRect();
    return rect.width && rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight;
  }));
}

test("Offline shell keyboard, policy, recovery, cancellation and overflow", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 1000 } }, shell(), async page => {
    const root = page.locator(".access-page");
    const action = name => root.locator('[data-action="' + name + '"]').first();
    const field = name => root.getByLabel(name, { exact: true });
    const dialog = root.getByRole("dialog");
    const idle = () => page.locator('.access-page[aria-busy="false"]').waitFor();
    async function accept(name) {
      await dialog.getByRole("button", { name, exact: true }).click();
      await idle();
    }
    const press = key => page.keyboard.press(key);
    const focused = node => node.evaluate(el => el === document.activeElement && el.matches(":focus-visible"));
    const posts = () => page.evaluate(() => posts);
    const current = field("Current admin password");
    const policy = root.getByRole("combobox", { name: "A start asks for", exact: true });
    assert.equal(await root.locator("a").first().getAttribute("href"), "/work/settings/access?pane=setup");
    assert.equal(await root.locator('a[href="/remote"]').count(), 0);
    await bounds(page);
    await page.locator("main").focus();
    await press("Tab");
    assert.ok(await focused(action("load")));
    const png = await page.screenshot();
    await policy.selectOption("both");
    await current.fill("sample-proof");
    await policy.focus();
    await press("Tab");
    assert.ok(await focused(action("policy")));
    await press("Enter");
    assert.ok(await focused(dialog.getByText("Cancel", { exact: true })));
    await bounds(page);
    await press("Escape");
    assert.ok(await focused(action("policy")));
    assert.equal(await current.inputValue(), "");
    assert.deepEqual(await posts(), []);
    await action("policy").click();
    await accept("Apply");
    assert.equal(await current.inputValue(), "");
    const question = root.locator(".access-question");
    assert.match(await question.innerText(), /lock the vault/);
    await press("Enter");
    assert.equal(await question.count(), 0);
    assert.equal((await posts()).length, 1);
    await page.evaluate(() => { window.delay = true; });
    await action("policy").click();
    await dialog.getByRole("button", { name: "Apply", exact: true }).click();
    await press("Control+Shift+F12");
    await page.evaluate(() => { window.delay = false; release(); });
    await idle();
    assert.equal(await question.count(), 0);
    assert.match(await root.textContent(), /Kept the current settings/);
    await page.locator("#hide-results").click();
    await current.fill("sample-proof");
    await action("policy").click();
    await accept("Apply");
    await question.getByText("Make a recovery code first").click();
    await accept("Make a recovery code");
    assert.deepEqual((await posts()).at(-1).body, {});
    assert.match(await dialog.innerText(), /TEST-ABCD/);
    await action("copy").click();
    await accept("Copy code");
    assert.equal(await page.evaluate(() => copied), "TEST-ABCD");
    assert.match(await dialog.innerText(), /Clear the clipboard/);
    await field("Recovery code ending").fill("XXXX");
    await action("confirm").click();
    assert.match(await dialog.innerText(), /not how the code ends/);
    await field("Recovery code ending").fill("ab-cd");
    await action("confirm").click();
    await idle();
    assert.doesNotMatch(await root.textContent(), /TEST-ABCD/);
    assert.match(await root.textContent(), /opened this vault/);
    assert.equal(await policy.inputValue(), "both");
    await root.getByText("Apply it now").click();
    await accept("Apply");
    assert.deepEqual((await posts()).at(-1).body, { policy: "both" });
    await action("make").click();
    await accept("Make a recovery code");
    await press("Escape");
    assert.doesNotMatch(await root.textContent(), /TEST-ABCD/);
    assert.match(await root.textContent(), /Both codes work/);
    await action("drop").click();
    await accept("Drop the code that waits");
    await page.evaluate(() => { window.delay = true; });
    await action("make").click();
    await dialog.getByRole("button", { name: "Make a recovery code", exact: true }).click();
    await press("Control+Shift+F12");
    await page.evaluate(() => { window.delay = false; release(); });
    await idle();
    assert.equal(await dialog.count(), 0);
    assert.doesNotMatch(await root.textContent(), /TEST-ABCD/);
    assert.match(await root.textContent(), /Not confirmed/);
    await page.locator("#hide-results").click();
    await action("drop").click();
    await accept("Drop the code that waits");
    const count = (await posts()).length;
    await action("remove").click();
    await accept("Keep the gate");
    await field("Current password").fill("sample-proof");
    await action("reset").click();
    assert.match(await dialog.innerText(), /Forget the saved password/);
    await press("Escape");
    assert.equal(await field("Current password").inputValue(), "");
    const suppress = root.getByRole("checkbox", { name: /Suppress all/ });
    await suppress.click();
    assert.match(await dialog.innerText(), /Controlled lab/);
    await press("Control+Shift+F12");
    assert.equal(await dialog.count(), 0);
    assert.equal(await suppress.isChecked(), false);
    assert.equal((await posts()).length, count);
    await page.locator("#hide-results").click();
    await root.getByRole("checkbox", { name: /Encrypt saved/ }).click();
    await accept("Save setting");
    assert.deepEqual((await posts()).at(-1).body, { security: { secure_container: true } });
    await field("Wrong secrets in a row before the app destroys its keys").fill("8");
    const again = field("The same number again, to turn it on");
    await again.fill("9");
    await action("wipe").click();
    assert.equal(await dialog.count(), 0);
    await again.fill("8");
    await action("wipe").click();
    assert.match(await dialog.innerText(), /Plaintext exports/);
    await accept("Set the wipe");
    assert.deepEqual((await posts()).at(-1).body, { threshold: "8", again: "8" });
    await page.evaluate(() => { window.hold = true; });
    await action("make").click();
    await dialog.getByRole("button", { name: "Make a recovery code", exact: true }).click();
    await page.evaluate(async () => {
      view.update({ documentId: "sample", revision: 2, role: "viewer" });
      reply({ ok: true, state: sample.gate, code: "STALE-CODE" });
      await view.ready;
    });
    assert.doesNotMatch(await root.textContent(), /STALE-CODE|Sample drive/);
    assert.equal(await root.locator("input").count(), 0);
    await page.evaluate(async () => {
      reads.length = 0;
      view.update({ documentId: "sample", revision: 3, role: "operator", capabilities: { madeHere: false, localOnly: false } });
      await view.ready;
    });
    assert.ok(!(await page.evaluate(() => reads)).includes("/api/gate/drives"));
    assert.equal(await root.locator('input[type=password]').count(), 0);
    return png;
  });
  await withOfflinePage(browser, { viewport: { width: 480, height: 720 }, reducedMotion: "reduce" }, shell(), async page => {
    await page.evaluate(async () => {
      view.update({ documentId: "sample", revision: 2, theme: "light", density: "touch" });
      await view.ready;
    });
    await bounds(page);
    await page.locator('[data-action="policy"]').click();
    await bounds(page);
    await page.keyboard.press("Escape");
    await page.getByRole("combobox", { name: "A start asks for" }).selectOption("password");
    await page.locator('[data-action="policy"]').click();
    await page.getByRole("dialog").getByRole("button", { name: "Apply" }).click();
    const goOn = "Yes, go on without a recovery code";
    await page.locator(".access-question").getByText(goOn).click();
    await page.getByRole("dialog").getByRole("button", { name: goOn }).click();
    await page.locator('.access-page[aria-busy="false"]').waitFor();
    assert.deepEqual(await page.evaluate(() => posts.map(item => item.body)),
      [{ policy: "password" }, { policy: "password", without_code: "yes" }]);
    await page.evaluate(() => view.destroy());
    assert.equal(await page.locator(".access-page").count(), 0);
  });
  if (process.env.ACCESS_PROOF) fs.writeFileSync(process.env.ACCESS_PROOF, proof, { flag: "wx" });
});
