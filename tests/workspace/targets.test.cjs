"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const targets = require("../../src/ui/web/workspace/pages/scan/targets.js");
const manifest = require("../../src/ui/web/workspace/pages/scan/targets.json");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = file => fs.readFileSync(path.join(workspace, file), "utf8");

function fixture() {
  const timestamp = "2025-02-01T12:00:00Z";
  const names = ["Studio", "Library", "Workshop", "Atrium", "Garden", "Print room",
    "Reception", "East hall", "Gallery", "Classroom", "Archive", "Storage",
    "Workshop clock", "West hall", "Sensor", "Meeting room", "Kitchen", "Lab", "<b>Plain text</b>"];
  const rows = names.map((ssid, i) => ({
    target_type: i % 4 === 2 ? "ble" : i % 4 === 3 ? "client" : "ap", ssid,
    mac: "02:00:00:00:00:" + String(i + 1).padStart(2, "0"), timestamp,
    last_seen: i % 3 ? timestamp : "2025-02-01T12:04:00Z",
    channel: i % 4 === 2 ? null : [1, 6, 11][i % 3],
    vendor: ["Example", "Sample", null][i % 3], rssi: i === 2 ? 0 : -37 - (i * 7 % 42),
    device_source: i % 2 ? "Reader B" : "Reader A"
  }));
  return {
    synthetic: true, rows, dropped: 3, removed_since_cleared: true,
    now: Date.parse("2025-02-01T12:05:00Z"),
    devices: ["Reader A", "Reader B"].map(port => ({ port, connected: true, id: port })),
    post(url, request, data) {
      if (url !== "/api/work/query" || request.table !== "targets") throw Error("Unexpected query");
      const { expression, sort, cursor, revision, requestRevision, limit } = request;
      if (expression && expression !== 'ssid == "Studio"') {
        return { valid: false, diagnostic: { start: 0, end: expression.length } };
      }
      const matches = data.filter(r => !expression || r.ssid === "Studio");
      if (sort.length) {
        const { id, direction } = sort[0];
        matches.sort((a, b) => String(a[id]).localeCompare(String(b[id])) * (direction === "asc" ? 1 : -1));
      }
      return { revision, requestRevision, valid: true, matched: matches.length, total: data.length,
        page: matches.slice(cursor, cursor + limit), nextCursor: null };
    },
    actions(target) {
      return { target, boards: [{ port: "Reader A", actions: [
        { name: "Inspect", description: "Review the recorded observation." },
        { name: "Inspect", description: "Repeated offer." },
        { name: "Example", danger: "lab-only", needs_argument: true, doubt: "Identity uncertain." }
      ] }] };
    }
  };
}

test("registry restricts pool changes to operator previews and requires confirmation", () => {
  const registry = targets.createRegistry(manifest);
  const current = { documentId: "pool", revision: 2, role: "operator", host: "browser",
    context: "targets", capabilities: { fixture: true } };
  for (const id of ["targets.remove", "targets.clear-pool"]) {
    const action = registry.commands.find(c => c.id === id);
    assert.deepEqual(action.dangerClass, ["ERASES"]);
    assert.equal(action.confirmation, "required");
    assert.ok(registry.reason(id, { ...current, role: "viewer" }));
    assert.equal(registry.reason(id, current), null);
  }
  for (const { id } of registry.commands) assert.ok(registry.reason(id, { ...current, capabilities: {} }));
  assert.throws(() => targets.createRegistry({ ...manifest, slug: "hosts" }));
});

test("first sighting and source belong to identity, signal and last sighting do not", () => {
  const [row] = fixture().rows;
  const id = change => targets.snapshot([{ ...row, ...change }])[0].id;
  assert.equal(id({}), id({ rssi: 0, last_seen: "2025-02-01T12:06:00Z" }));
  assert.notEqual(id({}), id({ timestamp: "2025-02-01T12:01:00Z" }));
  assert.notEqual(id({}), id({ device_source: "Reader B" }));
  assert.ok(targets.snapshot([row, row]).every(r => r.unavailable));
  assert.ok(targets.snapshot([{ ...row, timestamp: "" }])[0].unavailable);
  assert.ok(targets.snapshot([{ ...row, timestamp: "2025-02-30T00:00:00Z" }])[0].unavailable);
  assert.equal(targets.snapshot(fixture().rows)[2].rssi, null);
  assert.equal(targets.snapshot([{ ...row, rssi: 0 }])[0].rssi, 0);
});

test("full pool CSV protects spreadsheet cells and preserves numeric signals", () => {
  const [row] = fixture().rows;
  const text = targets.csv(targets.snapshot([{ ...row, ssid: ' =test,"value"' }]));
  assert.equal(text.split("\n")[0], "type,ssid,mac,rssi,channel,device_source,encryption,vendor,first_seen,last_seen");
  assert.ok(text.includes('"\' =test,""value"""'));
  assert.ok(text.includes(",-37,"));
});

function shell() {
  const styles = ["kit/frame", "kit/tokens", "kit/grid", "pages/scan/targets"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "kit/grid", "kit/query", "pages/scan/targets"];
  const content = styles.map(s => "<style>" + read(s + ".css") + "</style>").join("") +
    scripts.map(s => "<script>" + read(s + ".js") + "</script>").join("") +
    "<script>window.source = (" + fixture.toString() + ")(); window.manifest = " +
    JSON.stringify(manifest) + ";</script>";
  return {
    html: read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
      .replace("{{ frame | tojson }}", read("kit/frame.json"))
      .replace("</body>", () => content + "</body>"),
    fixtures: {},
    mount() {
      const initial = { documentId: "pool", revision: 1, page: "Targets",
        breadcrumb: "Scan / Targets", session: "Sample session", connected: false };
      const frame = WorkspaceFrame.mount(document, { initial });
      document.querySelector(".stage").textContent = "Scan";
      window.view = WorkspaceRoutes.mountComponent(CCTargets, document.getElementById("document"), {
        ...initial, fixture: source, registry: CCTargets.createRegistry(manifest),
        role: "operator", host: "browser", stopAll: frame.requestStop,
        copy: value => { window.copied = value; }, save: value => { window.saved = value; },
        onEvent(event) {
          if (event.type === "status") document.getElementById("document-status").textContent =
            "Shared pool · " + event.matched + " shown · " + event.selected + " selected";
        }
      });
      return view.ready;
    }
  };
}

async function bounds(page) {
  const overflow = await page.evaluate(() => [document.documentElement, document.querySelector("main"),
    ...document.querySelectorAll(".targets-page, .targets-bar, .targets-selection, .cg-bar, dialog[open], [role=menu]")]
    .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
    .map(el => [el.className || el.tagName, el.clientWidth, el.scrollWidth]));
  assert.deepEqual(overflow, []);
}

if (process.env.TARGETS_PROOF) test("offline shell selection, keyboard, identity, review and overflow", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } }, shell(), async page => {
    const root = page.locator(".targets-page");
    const button = name => root.getByRole("button", { name, exact: true });
    const item = name => root.getByRole("menuitem", { name, exact: true });
    const cell = name => root.getByRole("gridcell", { name, exact: true });
    const press = key => page.keyboard.press(key);
    const selected = root.locator('[role=row][aria-selected="true"]');
    const dialog = root.locator("dialog[open]");
    const update = revision => page.evaluate(async revision => {
      const accepted = view.update({ documentId: "pool", revision, fixture: source });
      await view.ready;
      return accepted;
    }, revision);
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    assert.equal(await root.locator("b").count(), 0);
    assert.equal(await root.getByRole("checkbox", { name: "Select row Studio" }).evaluate(box => {
      const cell = box.parentElement;
      return cell.textContent === "AP" && cell.scrollWidth <= cell.clientWidth &&
        box.offsetHeight <= cell.clientHeight;
    }), true);
    await cell("Studio").click();
    await cell("Library").click({ modifiers: ["Control"] });
    assert.equal(await selected.count(), 2);
    await press("Shift+F10");
    assert.equal(await item("Review target actions").isDisabled(), true);
    await press("End");
    await press("Home");
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Copy MAC addresses");
    await press("ArrowDown");
    await press("Enter");
    assert.equal(await page.evaluate(() => window.copied), "Studio\nLibrary");
    await bounds(page);
    const png = await page.screenshot();
    await root.getByLabel("Name or address").fill("Studio");
    assert.match(await root.innerText(), /1 hidden/);
    await button("Export CSV").click();
    assert.match(await page.evaluate(() => window.saved), /Library/);
    await button("Actions").click();
    assert.equal(await item("Copy MAC addresses").isDisabled(), true);
    await press("Escape");
    await root.getByLabel("Name or address").fill("");
    await cell("Studio").click();
    await press("Shift+F10");
    await item("Review target actions").click();
    assert.match(await dialog.innerText(), /Duplicate action/);
    assert.match(await dialog.innerText(), /lab-only/);
    assert.equal(await dialog.getByRole("button", { name: /Inspect/ }).last().isDisabled(), true);
    await press("Escape");
    assert.equal(await page.evaluate(() => document.activeElement.getAttribute("role")), "gridcell");
    await button("Actions").click();
    await item("Create local device drafts…").click();
    await dialog.getByLabel("Reader A").check();
    await dialog.getByRole("button", { name: "Save local drafts" }).click();
    assert.match(await root.locator(".targets-drafts").innerText(), /Reader A/);
    await button("Clear Pool · ERASES").click();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    assert.equal(await update(1), false);
    await page.evaluate(() => { source.rows[0].timestamp = "2025-02-01T12:03:00Z"; });
    assert.equal(await update(2), true);
    assert.equal(await dialog.count(), 0);
    assert.match(await root.innerText(), /identity changed/i);
    assert.equal(await selected.count(), 0);
    await button("Actions").click();
    assert.equal(await item(/Open in Operate/).isDisabled(), true);
    await press("Escape");
    await cell("Studio").click();
    await page.evaluate(() => {
      source.actions = () => new Promise(resolve => { window.finishReview = resolve; });
    });
    await button("Actions").click();
    await item("Review target actions").click();
    assert.match(await dialog.innerText(), /Checking/);
    await press("Escape");
    await button("Actions").click();
    await item("Preview macro inputs").click();
    await page.evaluate(() => finishReview({ target: "ap:02:00:00:00:00:01", boards: [], none: "Late reply" }));
    assert.doesNotMatch(await dialog.innerText(), /Late reply/);
    assert.match(await dialog.innerText(), /Studio/);
    await press("Escape");
    await cell("Workshop").click({ modifiers: ["Shift"] });
    assert.equal(await selected.count(), 3);
    await cell("Studio").click();
    await button("Remove · ERASES").click();
    await dialog.getByRole("button", { name: "Remove · ERASES" }).click();
    await page.evaluate(() => view.ready);
    assert.equal(await cell("Studio").count(), 0);
    await button("Refresh").click();
    await cell("Studio").click();
    await press("Shift+ArrowDown");
    assert.equal(await selected.count(), 2);
    await page.setViewportSize({ width: 540, height: 540 });
    await bounds(page);
    await button("Actions").click();
    await bounds(page);
    await press("Escape");
    await button("Clear Pool · ERASES").click();
    await bounds(page);
    await press("Escape");
    await page.evaluate(() => {
      view.update({ documentId: "pool", revision: 3, role: "viewer" });
      return view.ready;
    });
    assert.equal(await button("Clear Pool · ERASES").isDisabled(), true);
    await page.evaluate(() => {
      view.update({ documentId: "pool", revision: 4, role: "denied" });
    });
    assert.equal(await root.getByRole("gridcell").count(), 0);
    assert.doesNotMatch(await root.innerText(), /Studio|Reader A/);
    return png;
  });
  fs.writeFileSync(process.env.TARGETS_PROOF, proof);
});
