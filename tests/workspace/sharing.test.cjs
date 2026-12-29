"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const { createRouter } = require("../../src/ui/web/workspace/kit/routes.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/reports/sharing.json");
const { receipt, queueResult, previewLines } = require("../../src/ui/web/workspace/pages/reports/sharing.js");

const catalog = {
  pages: ["sharing"], contexts: ["sharing"], roles: ["viewer", "operator"],
  capabilities: ["fixture", "madeHere", "picker"], handlers: manifest.commands.map(item => item.id),
};
const registry = { version: 1, revision: "sample", commands: manifest.commands, disabled: {} };
const access = { role: "operator", context: "sharing", host: "webview",
  capabilities: { fixture: true, madeHere: true, picker: true } };

test("Share routes resolve to Reports and every request requires the right role, origin and host", () => {
  const router = createRouter(routes);
  for (const location of ["/work/reports/sharing", "/reform#drive-share"]) {
    assert.equal(router.resolve(location).slug, manifest.slug);
  }
  const kit = createRegistry(registry, catalog);
  const effects = {
    state: "READ", csv: "READ", browse: "READ", preview: "READ", queue: "SHARES",
    wigle: "SHARES", wdgwars: "SHARES", retry: "SHARES", save: "WRITES", clear: "ERASES",
    test: "SHARES", "sign-in": "SHARES WRITES", "sign-out": "WRITES", refresh: "SHARES WRITES",
  };
  assert.equal(kit.commands.length, Object.keys(effects).length);
  for (const item of kit.commands) {
    const name = item.id.split(".")[1];
    assert.equal(item.dangerClass.join(" "), effects[name]);
    assert.equal(item.confirmation, effects[name] === "READ" ? "none" : "required");
    assert.equal(kit.reason(item.id, access), null);
    assert.ok(kit.reason(item.id, { ...access, capabilities: {} }));
    assert.equal(!!kit.reason(item.id, { ...access, capabilities: { fixture: true } }), name !== "state");
    assert.equal(!!kit.reason(item.id, { ...access, role: "viewer" }), name !== "state");
    assert.equal(!!kit.reason(item.id, { ...access, host: "browser" }), name === "browse");
    assert.doesNotMatch(JSON.stringify(item.requestSchema), /"(key|password|username)"/);
  }
});

test("each ledger outcome keeps its own meaning, including a withheld or stale acceptance", () => {
  const states = ["pending", "done", "rejected", "duplicate", "nothing", "auth", "retry", "withheld", "stale", "sent"];
  assert.deepEqual(states.map(state => receipt({ state })), [
    "Pending", "Accepted", "Refused", "Already received", "Nothing to send",
    "Waiting for a valid key", "Pending retry", "Withheld", "Stale receipt", "Unknown",
  ]);
  assert.equal(receipt({ state: "done", stale: true }), "Stale receipt");
  assert.equal(receipt({ state: "done", withheld: true }), "Withheld");
  assert.equal(receipt(null), "Unknown");
  assert.equal(receipt({ state: "unconfirmed" }), "Answered without confirming");
});

test("partial queues show each skip and never claim acceptance", () => {
  const message = queueResult({ queued: 1, skipped: [{ file: "trail.csv", service: "wigle", reason: "Already settled" }] });
  assert.match(message, /Pending/);
  assert.match(message, /trail.csv · WiGLE · Skipped · Already settled/);
  assert.doesNotMatch(message, /accepted/i);
  assert.match(queueResult({ queued: 0 }), /Nothing queued/);
  assert.match(queueResult({ ok: true }), /unknown/);
});

test("Wardrift aircraft review needs matching files, service decisions and age evidence", () => {
  const files = ["sample/aircraft.json.gz"];
  const read = rows => previewLines({ files: rows }, files, ["wardrift"]);
  const file = { name: "aircraft.json.gz", kind: "aircraft_gz", services: {} };
  assert.throws(() => read([]), /Incomplete/);
  assert.throws(() => read([{ ...file, name: "other" }]), /changed/);
  assert.throws(() => read([file]), /service/);
  file.services.wardrift = { eligible: true };
  assert.throws(() => read([file]), /age unavailable/);
  file.services.wardrift.reason = "Aircraft data is 4 days old.";
  assert.match(read([file])[0], /Wardrift · Eligible · Aircraft data is 4 days old/);
});

const fixture = {
  state: { available: true, mode: "manual", waiting: 1, connection: { local_only: true },
    services: { wigle: { configured: true, test: { ok: true, time: 1700000000 } },
      wdgwars: { configured: false }, wardrift: { configured: true } },
    waiting_files: [{ name: "north.csv", ready: false, services: { wigle: "pending" } }] },
  ledger: { entries: {
    "north.csv": { wigle: { state: "pending", time: 1700000600, detail: "Waiting to send" } },
    "river.csv": { wigle: { state: "done", time: 1700000400, ref: "R-18", tries: 1 } },
    "ridge.csv": { wdgwars: { state: "rejected", time: 1700000200, detail: "Invalid format" } },
    "lake.csv": { wardrift: { state: "withheld", ref: "hidden reference" } },
    "grove.csv": { wigle: { state: "done", stale: true, detail: "superseded detail" } },
  } },
  stats: { services: {
    wigle: { state: "saved", age_seconds: 120, account: "Sample", numbers: { wifi: 180, bluetooth: 12 },
      growth: { change: 12, days: 3 }, history: [{ time: 1700000000, total: 168 }] },
    wdgwars: { state: "no_key" }, wardrift: { state: "live", numbers: { networks: 137, routes: 4 } },
  } },
};

function specimen() {
  const read = name => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", name), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/reports/sharing"];
  const scripts = ["kit/routes", "kit/tokens", "kit/frame", "kit/registry", "pages/reports/sharing"];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file => "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file => "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  return { html, fixtures: { routes: {} }, mount() {} };
}

async function mount(page, harness, theme) {
  await page.evaluate(async ({ harness, theme, routes, catalog, registry, fixture, access }) => {
    document.body.dataset.theme = theme;
    if (theme === "forced") document.body.dataset.density = "touch";
    const router = WorkspaceRoutes.createRouter(routes);
    window.events = [];
    fixture.respond = async event => {
      events.push(event);
      if (window.hold === event.id) await new Promise(resolve => { window.release = resolve; });
      const { documentId, revision, id, request } = event;
      const results = {
        "sharing.browse": { path: "sample/river.csv" },
        "sharing.wigle": { ok: true, message: "uploaded" },
        "sharing.retry": { reopened: 1, waiting: 2 },
        "sharing.save": { ok: true, service: request.service, configured: true },
        "sharing.clear": { ok: true, service: request.service, configured: false },
        "sharing.test": { [request.service]: { ok: true } },
        "sharing.sign-in": { state: "signed_in" },
        "sharing.sign-out": { state: "signed_out" },
        "sharing.refresh": fixture.stats,
      };
      let result = results[id];
      if (id === "sharing.preview") {
        result = { files: JSON.parse(request.files).map(name => ({ name: name.split("/").pop(),
          services: { wardrift: { eligible: true, reason: "Aircraft data is 4 days old." },
            wigle: { eligible: false, reason: "No rows <img>" } } })) };
      }
      if (id === "sharing.queue" || id === "sharing.wdgwars") {
        result = request.confirm ? { queued: 1, skipped: [] }
          : { error: "confirm_required", queued: 0, reasons: ["One file selected"], notes: ["Review location data."] };
      }
      return { documentId, revision, id, result };
    };
    window.source = { ...access, fixture, documentId: "sample", revision: 1, connected: true,
      registry: CCCommandRegistry.createRegistry(registry, catalog), devices: [], page: "Sharing",
      breadcrumb: "Reports / Sharing", session: "Offline rehearsal", safety: null };
    const frame = WorkspaceFrame.mount(document, { initial: source, fetch: harness.fetch });
    source.requestStop = frame.requestStop;
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("reports"), "Reports",
      document.getElementById("device-count"));
    const route = router.resolve("/work/reports/sharing");
    window.panel = await router.mountPage(route.slug, CCSharing, document.getElementById("document"), source);
  }, { harness, theme, routes, catalog, registry, fixture, access });
}

async function bounds(page) {
  const overflow = await page.evaluate(() =>
    [...document.querySelectorAll("html, body, main, .reports-sharing, .reports-sharing *")]
      .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth && !el.matches("input, select, textarea"))
      .map(el => el.tagName + "." + el.className));
  assert.deepEqual(overflow, []);
}

async function exercise(page, harness, theme) {
  await mount(page, harness, theme);
  const root = page.locator(".reports-sharing");
  const dialog = root.getByRole("dialog");
  const click = label => root.getByRole("button", { name: label, exact: true }).first().click();
  const key = chord => page.keyboard.press(chord);
  const focused = locator => locator.evaluate(node => document.activeElement === node && node.matches(":focus-visible"));
  const note = () => root.locator(":scope > [role=status]").innerText();
  const accept = async () => {
    await key("Tab");
    assert.ok(await focused(dialog.locator("button").last()));
    await key("Enter");
    assert.equal(await dialog.count(), 0);
  };
  const paths = root.getByLabel(/File path/);
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  const text = await root.innerText();
  for (const label of ["Pending", "Accepted", "Refused", "Withheld", "Stale receipt", "Queue again"]) {
    assert.ok(text.includes(label), label);
  }
  assert.doesNotMatch(text, /hidden reference|superseded detail/);
  await paths.fill("sample/aircraft.json.gz");
  await key("Tab");
  await key("Tab");
  await key("Tab");
  assert.ok(await focused(root.getByLabel("Send to Wardrift")));
  await key("Space");
  await key("Tab");
  await key("Enter");
  assert.match(await root.innerText(), /Aircraft data is 4 days old/);
  await root.getByRole("button", { name: "Preview" }).focus();
  await key("Tab");
  const queue = root.getByRole("button", { name: "Queue selected · SHARES", exact: true }).first();
  assert.ok(await focused(queue));
  await bounds(page);
  const png = theme === "dark" ? await page.screenshot() : null;
  await key("Enter");
  assert.ok(await focused(dialog.getByRole("button", { name: "Cancel" })));
  assert.match(await dialog.innerText(), /Share these files with the selected services\?/);
  assert.match(await dialog.innerText(), /Aircraft data is 4 days old/);
  assert.match(await dialog.innerText(), /Review location data/);
  await bounds(page);
  await key("Escape");
  assert.ok(await focused(queue));
  assert.equal(await page.evaluate(() => events.some(e => e.request.confirm)), false);
  await page.evaluate(() => { window.hold = "sharing.preview"; });
  await queue.click();
  await key("Control+Shift+F12");
  await page.evaluate(() => { window.hold = null; release(); });
  await page.locator("#hide-results").click();
  assert.equal(await dialog.count(), 0);
  await queue.click();
  await page.evaluate(() => { window.hold = "sharing.queue"; });
  await accept();
  await key("Control+Shift+F12");
  await page.evaluate(() => { window.hold = null; release(); });
  await page.locator("#hide-results").click();
  assert.match(await note(), /1 queued · Pending/);
  assert.equal(await page.evaluate(() => events.filter(e => e.request.confirm).length), 1);

  await click("Upload existing CSV…");
  const csv = root.getByLabel("WiGLE CSV path");
  await click("Browse…");
  assert.equal(await csv.inputValue(), "sample/river.csv");
  await root.getByLabel("donate to WiGLE").check();
  await csv.press("Enter");
  assert.match(await dialog.innerText(), /Donate to WiGLE · Yes/);
  await accept();
  assert.match(await note(), /without confirmation/);
  await root.getByRole("combobox", { name: "Account" }).selectOption("wdgwars");
  assert.ok(await root.getByLabel("donate to WiGLE").isHidden());
  await csv.press("Enter");
  await accept();
  assert.match(await note(), /WDG Wars · SHARES · 1 queued/);

  await root.getByLabel("Key", { exact: true }).fill("synthetic-key");
  await click("Save key · WRITES");
  assert.doesNotMatch(await dialog.innerText(), /synthetic-key/);
  await accept();
  assert.match(await note(), /key saved/);
  await click("Clear key · ERASES");
  await accept();
  assert.match(await note(), /key cleared/);
  await click("Test · SHARES");
  await accept();
  assert.match(await note(), /Account accepted/);
  await root.getByLabel("Username").fill("synthetic-user");
  await root.getByLabel("Password").fill("synthetic-pass");
  await click("Sign in · SHARES · WRITES");
  assert.match(await dialog.innerText(), /Save the session on this computer/);
  await accept();
  assert.equal(await root.getByLabel("Password").inputValue(), "");
  assert.match(await note(), /Signed in/);
  assert.doesNotMatch(await page.evaluate(() => JSON.stringify(events)), /synthetic-(user|pass|key)/);
  await click("Sign out · WRITES");
  await accept();
  assert.match(await note(), /Signed out/);
  await click("Refresh statistics · SHARES · WRITES");
  await accept();
  await root.getByText("Saved totals").click();
  assert.match(await root.innerText(), /UTC · 168/);
  await click("Retry refusals · SHARES");
  assert.match(await dialog.innerText(), /ridge.csv · WDG Wars/);
  await accept();
  assert.match(await note(), /Refusals reopened 1/);
  await bounds(page);

  await queue.click();
  await key("Control+Shift+F12");
  assert.equal(await dialog.count(), 0);
  await queue.click();
  await paths.evaluate(input => {
    input.value = "other.csv";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  assert.equal(await dialog.count(), 0);
  await queue.click();
  await page.evaluate(() => panel.update({ ...source, revision: 2 }));
  assert.equal(await dialog.count(), 0);
  assert.equal(await page.evaluate(() => events.filter(e => e.request.confirm).length), 2);
  await page.evaluate(() => {
    source.fixture.respond = async event => ({ ...event, result: { withheld: true },
      snapshot: { ledger: { entries: { "private.csv": { wigle: { state: "done" } } } } } });
  });
  await click("Preview");
  assert.match(await note(), /Withheld/);
  assert.doesNotMatch(await root.innerText(), /private.csv/);
  await page.evaluate(() => {
    source.fixture.respond = async event => ({ ...event, revision: 1, result: { queued: 88 } });
  });
  await queue.click();
  assert.match(await note(), /Stale receipt/);
  assert.doesNotMatch(await note(), /88/);
  await page.evaluate(() => {
    source.fixture.respond = event => new Promise(resolve => {
      window.finish = () => resolve({ ...event, result: { ok: true, transid: "obsolete" } });
    });
  });
  await root.getByRole("combobox", { name: "Account" }).selectOption("wigle");
  await csv.press("Enter");
  await accept();
  assert.match(await note(), /Pending/);
  await page.evaluate(() => {
    panel.update({ ...source, revision: 3, connected: false });
    finish();
  });
  assert.match(await note(), /Stale receipt/);
  assert.doesNotMatch(await root.innerText(), /obsolete/);
  assert.ok(await queue.isDisabled());
  await page.evaluate(() => panel.update({ ...source, revision: 4, role: "viewer" }));
  assert.equal(await paths.inputValue(), "");
  assert.ok(await paths.isDisabled());
  assert.equal(await page.evaluate(() => panel.update({ ...source, revision: 3 })), false);
  await page.evaluate(() => panel.update({ ...source, revision: 5, capabilities: {} }));
  assert.doesNotMatch(await root.innerText(), /north.csv|river.csv|R-18/);
  await page.evaluate(() => panel.destroy());
  assert.equal(await root.count(), 0);
  return png;
}

test("offline shell reviews uploads, handles stale receipts and supports keyboard and zoom", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  let proof;
  for (const [theme, width, height] of [["dark", 1440, 900], ["light", 1024, 768], ["forced", 512, 384]]) {
    const options = { viewport: { width, height }, reducedMotion: "reduce",
      forcedColors: theme === "forced" ? "active" : "none", deviceScaleFactor: theme === "forced" ? 2 : 1 };
    const image = await withOfflinePage(browser, options, specimen(), (page, harness) => exercise(page, harness, theme));
    if (image) proof = image;
    t.diagnostic(theme + " keyboard and overflow passed at " + width + " × " + height);
  }
  if (process.env.SHARING_PROOF) writeFileSync(process.env.SHARING_PROOF, proof);
});


test("Drive Share keeps uncertainty visible and asks before a second copy", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const read = name => readFileSync(path.join(__dirname, "../../src/ui/web", name), "utf8");
  const sample = {
    html: read("templates/views/drive-share.html"),
    fixtures: { routes: {} },
    mount() {
      window.calls = [];
      window.dialogs = [];
      window.CCFieldStatus = { uploads: { subscribe() {}, update: promise => promise } };
      window.confirm = text => {
        dialogs.push(text);
        return window.proceed;
      };
      window.fetch = async (url, options) => {
        let value = {};
        if (url === "/api/uploads/queue") {
          const body = JSON.parse(options.body);
          calls.push(body);
          value = body.confirm ? { queued: 1 } : { error: "confirm_required", again: window.again,
            reasons: window.again ? ["Sending again can make a second copy."] : ["One file"] };
        } else if (url.startsWith("/api/uploads/preview?")) {
          value = { files: [{ services: { wigle: { state: "unconfirmed" } } }] };
        } else if (!["state", "ledger", "stats"].some(part => url === "/api/uploads/" + part)) {
          throw new Error("Unexpected request " + url);
        }
        return { ok: !value.error, json: async () => value };
      };
    },
  };
  await withOfflinePage(browser, {}, sample, async page => {
    for (const file of ["views/drive-share", "uploads_panel"]) {
      await page.addScriptTag({ content: read("static/" + file + ".js") });
    }
    await page.evaluate(() => {
      window.CCViews["drive-share"]({
        wireBtn: (id, handler) => document.getElementById(id).addEventListener("click", handler),
        postJSON: async (url, body) => {
          if (url === "/api/uploads/queue") calls.push(body);
          if (window.refused) throw "Check your uploads there before sending again.";
          return window.reply;
        },
        notifyDesktop() {}, revealNativeControls() {},
      });
    });
    await page.locator("#wd-upload").click();
    await page.locator("#wd-upload-path").fill("survey.wigle.csv");
    const go = page.locator("#wd-upload-go"), row = page.locator("#wd-upload-row");
    const msg = page.locator("#wd-msg");
    for (const refused of [false, true]) {
      await page.evaluate(refused => { window.refused = refused; window.reply = {}; }, refused);
      await go.click();
      assert.match(await msg.innerText(), /Check your uploads/);
      assert.equal(await msg.evaluate(node => node.style.color), "var(--amber)");
      assert.ok(await row.isVisible());
    }
    await page.locator("#wd-upload-provider").selectOption("wdgwars");
    await page.evaluate(() => {
      window.refused = false;
      window.reply = { queued: 0, skipped: [{ reason: "WDG Wars answered without confirming before." }] };
    });
    await go.click();
    assert.equal(await msg.innerText(), "WDG Wars answered without confirming before.");
    assert.ok(await row.isVisible());
    assert.equal(await page.evaluate(() => "again" in calls[0]), false);
    await page.locator("#wd-upload-provider").selectOption("wigle");
    await page.evaluate(() => { window.reply = { ok: true, message: "WiGLE took the file" }; });
    await go.click();
    assert.ok(await row.isHidden());
    assert.equal(await msg.evaluate(node => node.style.color), "var(--green)");

    await page.getByLabel("Files to share").fill("survey.wigle.csv");
    await page.getByLabel("Send to WiGLE").check();
    await page.getByRole("button", { name: "Preview" }).click();
    await page.locator("#uploads-root pre").filter({ hasText: "Answered without confirming" }).waitFor();
    const queue = page.getByRole("button", { name: "Queue selected" });
    await page.evaluate(() => { window.again = 1; window.proceed = false; });
    await queue.click();
    assert.match(await page.evaluate(() => dialogs.at(-1)), /second copy/);
    assert.equal(await page.evaluate(() => calls.length), 2);
    await page.evaluate(() => { window.proceed = true; });
    await queue.click();
    await page.evaluate(() => { window.again = 0; });
    await queue.click();
    assert.deepEqual(await page.evaluate(() => calls.slice(1).map(c => [c.confirm, c.again ?? null])),
      [[false, null], [false, null], [true, true], [false, null], [true, null]]);
  });
});
