"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const contract = require(path.join(kit, "contract.js"));
const manifest = require(path.join(kit, "contract.json"));
const routes = require(path.join(kit, "routes.json"));
const { createGrid } = require(path.join(kit, "grid.js"));
const { withOfflinePage, checkLayout } = require("./headless.cjs");

const states = {
  frame: ["Connected", "Disconnected", "No device", "ARMED", "SAFE", "NOT SURE"],
  menus: ["Open", "Filtered", "Disabled"],
  "run-bar": ["Draft", "Custom", "Invalid", "Reviewed", "Frozen"],
  grid: ["Sorted", "Selected", "Pinned", "Hidden selection", "Appending"],
  "tree-split": ["Expanded", "Collapsed", "Selected", "Derived", "Truncated"],
  documents: ["Active", "Detached", "Unavailable"],
  filter: ["Valid", "Pending", "Invalid", "Last applied"],
  dialog: ["Invalidated", "Cancelled", "Accepted"],
  dock: ["Following", "Paused", "Stale", "Lost"],
  status: ["Current", "Stale", "Unknown"]
};

test("every workspace signature has named fixtures and no executable command", () => {
  assert.equal(manifest.version, contract.version);
  assert.deepEqual(manifest.commands, []);
  assert.deepEqual(manifest.groups.map(group => group.id), Object.keys(routes.signatures));
  for (const { id, samples, keys } of manifest.groups) {
    assert.ok(keys);
    assert.deepEqual(samples.map(([name]) => name), states[id]);
    for (const [, example] of samples) assert.ok(example.trim());
  }
  assert.equal(new Set(manifest.symbols.flat()).size, 23);
});

test("the immutable synthetic table preserves unknowns and measured zero in the grid", async () => {
  const { table } = contract;
  assert.throws(() => { table.rows[0].kind = "changed"; }, TypeError);
  assert.deepEqual(table.fields.map(field => field.id), Object.keys(table.rows[0]));
  const events = [];
  const grid = createGrid({
    ...table, table: "sample", schemaVersion: 1, documentId: "sample", revision: 3,
    post: (_, request) => ({
      valid: true, revision: request.revision, page: table.rows, matched: table.total,
      total: table.total, nextCursor: table.cursor
    }),
    emit: event => events.push(event)
  });
  assert.ok(await grid.load());
  await grid.select(0);
  await grid.select(2, { range: true });
  assert.ok(grid.copy());
  assert.deepEqual(events.at(-1).keys, [1, 2, 3]);
  assert.equal(events.at(-1).text, "1\tHeader\t0\n2\tReading\t24\n3\tSummary\tUnknown");
  assert.ok(events.every(e => e.documentId === "sample" && e.revision === 3));
  grid.destroy();
});

function offlineSpecimen() {
  const html = execFileSync("py", ["-3.12", "-c", [
    "import runpy",
    "fixture = runpy.run_path('tests/workspace/test_contract.py')",
    "with fixture['specimen_client'](True) as client:",
    "    response = client.get(fixture['PATH'], headers=fixture['MEMBER'])",
    "    assert response.status_code == 200",
    "    print(response.get_data(as_text=True))"
  ].join("\n")], { cwd: path.resolve(__dirname, "../.."), encoding: "utf8" });
  const read = name => fs.readFileSync(path.join(kit, name), "utf8");
  return html.replace(/<link rel="stylesheet" href="\/work\/assets\/kit\/([a-z]+\.css)">/g,
    (_, name) => "<style>" + read(name) + "</style>")
    .replace(/ src="\/work\/assets\/kit\/([a-z]+\.js)"><\/script>/g,
      (_, name) => ">" + read(name) + "</script>")
    .replace("WorkspaceRoutes.mountComponent(", "window.specimen = WorkspaceRoutes.mountComponent(")
    .replace("<head>", "<head><script>(" + guard.toString() + ")()</script>");
}

function guard() {
  window.effects = [];
  function blocked(name) {
    window.effects.push(name);
    throw new Error("Unexpected access to " + name);
  }
  for (const name of ["localStorage", "sessionStorage", "indexedDB", "caches", "fetch",
    "WebSocket", "XMLHttpRequest", "showOpenFilePicker", "showSaveFilePicker", "open"]) {
    Object.defineProperty(window, name, { get: () => blocked(name) });
  }
  for (const name of ["serial", "usb", "hid", "bluetooth", "clipboard", "sendBeacon", "mediaDevices"]) {
    Object.defineProperty(navigator, name, { get: () => blocked(name) });
  }
  HTMLInputElement.prototype.click = () => blocked("file picker");
  HTMLFormElement.prototype.submit = () => blocked("submit");
}

async function walk(page) {
  const press = key => page.keyboard.press(key);
  const focused = async expected => {
    const actual = await page.evaluate(() => {
      const el = document.activeElement;
      const rect = el.getBoundingClientRect();
      return [el.textContent, el.matches(":focus-visible"), getComputedStyle(el).outlineStyle,
        rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight];
    });
    assert.deepEqual(actual, [expected, true, "solid", true]);
  };
  await press("Control+Shift+F12");
  assert.match(await page.textContent(".kit-result"), /Delivery unknown/);
  await press("Tab");
  await focused("STOP ALL");
  await press("Enter");
  assert.match(await page.textContent(".kit-result"), /Delivery unknown/);
  await press("Tab");
  await press("Tab");
  await press("Tab");
  await focused("Review sample · WRITES");
  await press("Enter");
  await focused("Cancel");
  await checkLayout(page);
  await press("Shift+Tab");
  await focused("STOP ALL");
  await press("Shift+Tab");
  await focused("Simulate replacement");
  await press("Tab");
  await focused("STOP ALL");
  await press("Escape");
  await focused("Review sample · WRITES");
  assert.match(await page.textContent(".kit-result"), /cancelled/);
  await press("Space");
  await press("Control+Shift+F12");
  await focused("Review sample · WRITES");
  assert.match(await page.textContent(".kit-result"), /Delivery unknown/);
  await press("Enter");
  await press("Tab");
  await press("Enter");
  assert.match(await page.textContent(".kit-result"), /Nothing was saved/);
  await press("Enter");
  await page.evaluate(() => specimen.update({ documentId: "specimen", revision: 2 }));
  await focused("Review sample · WRITES");
  assert.match(await page.textContent(".kit-result"), /Revision changed/);
  await press("Tab");
  await press("Tab");
  await press("ArrowDown");
  await focused("2Reading24");
  await press("End");
  await focused("3SummaryUnknown");
  assert.equal(await page.textContent(".kit-details .ws-data"), "Elapsed time unknown");
  await press("Home");
  await focused("1Header0");
  await press("ArrowDown");
}

async function checkStates(page) {
  const picker = page.locator(".kit-preview select");
  for (const name of ["Loading", "No device", "No rows", "No matches", "Unavailable", "Denied", "Stale", "Failed"]) {
    await picker.selectOption({ label: name });
    assert.equal(await page.textContent(".kit-preview [role=status]"), name);
    assert.ok(await page.textContent(".kit-message"));
    assert.equal(await page.locator("tbody").count(), 0);
  }
  await picker.selectOption({ label: "Ready" });
  assert.equal(await page.textContent('[aria-selected="true"]'), "2Reading24");
  for (const { id, samples } of manifest.groups) {
    const row = page.locator('[data-component="' + id + '"]');
    for (const [name, text] of samples) {
      await row.locator("select").selectOption({ label: name });
      assert.equal(await row.locator("output").textContent(), text);
    }
  }
  assert.equal(await page.locator('.kit-symbols svg[aria-hidden="true"] path').count(), 23);
  assert.equal(await page.locator("input,form,a").count(), 0);
}

async function checkEmbedded(page) {
  await page.evaluate(() => {
    const root = document.createElement("section");
    document.body.append(root);
    const context = { documentId: "layout", revision: 3, density: "compact", theme: "light",
      rows: [{ kind: "private" }], file: "private", emit: () => window.effects.push("dispatch") };
    const preview = WorkspaceRoutes.mountComponent(CCWorkspaceContract.preview, root, context);
    preview.update({ documentId: "layout", revision: 4, state: "Denied" });
    preview.update({ documentId: "other", revision: 5, state: "Ready" });
    preview.update({ documentId: "layout", revision: 3, state: "Ready" });
    const pane = root.firstChild;
    if (pane.dataset.theme !== "light" || pane.dataset.density !== "compact" ||
        pane.querySelector("[role=status]").textContent !== "Denied") throw Error("Unexpected revision");
    preview.update({ documentId: "layout", revision: 5, state: "Ready" });
    if (root.textContent.includes("private") || !root.querySelector("tbody")) throw Error("Unexpected rows");
    preview.destroy();
    preview.update({ documentId: "layout", revision: 6, state: "Failed" });
    if (root.childNodes.length) throw Error("Preview remained mounted");
    specimen.destroy();
  });
  assert.equal(await page.locator(".kit-preview, .kit-page").count(), 0);
  assert.ok(await page.evaluate(() => document.dispatchEvent(new KeyboardEvent("keydown", {
    key: "F12", ctrlKey: true, shiftKey: true, cancelable: true
  }))));
}

test("offline route, keyboard, symbols, contrast, overflow and layout isolation", {
  skip: !process.env.KIT_PROOF && !process.env.KIT_HEADLESS && "Set KIT_HEADLESS with playwright-core available"
}, async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  try {
    const html = offlineSpecimen();
    const modes = [
      { viewport: { width: 1440, height: 900 } },
      { viewport: { width: 1024, height: 768 }, colorScheme: "light" },
      { viewport: { width: 512, height: 384 }, reducedMotion: "reduce", deviceScaleFactor: 2 },
      { viewport: { width: 640, height: 768 }, forcedColors: "active", reducedMotion: "reduce" }
    ];
    let proof;
    for (const options of modes) {
      await withOfflinePage(browser, options, { html, fixtures: {}, mount: () => {} }, async (page, harness) => {
        await page.evaluate(({ colorScheme, forcedColors }) => {
          const [theme, density] = document.querySelectorAll(".kit-toolbar select");
          theme.value = colorScheme === "light" ? "Light" : "Dark";
          density.value = forcedColors ? "Touch" : "Default";
          theme.dispatchEvent(new Event("change"));
        }, options);
        await walk(page);
        await checkLayout(page);
        if (!proof) proof = await page.screenshot();
        await checkStates(page);
        await checkLayout(page);
        await checkEmbedded(page);
        assert.deepEqual(await page.evaluate(() => effects), []);
        assert.deepEqual(await harness.evaluate(h => h.calls), []);
      });
    }
    t.diagnostic("Specimen PNG SHA-256 " + require("node:crypto").createHash("sha256").update(proof).digest("hex"));
    if (process.env.KIT_PROOF) fs.writeFileSync(process.env.KIT_PROOF, proof, { flag: "wx" });
  } finally {
    await browser.close();
  }
});
