"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const dir = path.resolve(__dirname, "../../src/ui/web/workspace");
const graph = require(path.join(dir, "pages/analyze/graph.js"));
const manifest = require(path.join(dir, "pages/analyze/graph.json"));
const targets = require(path.join(dir, "pages/scan/targets.js"));
const routes = require(path.join(dir, "kit/routes.js"));
const catalog = require(path.join(dir, "kit/routes.json"));

function sample() {
  const names = ["Reading room", "Library clock", "Atrium", "East hall", "Gallery",
    "Garden", "Ticket desk", "Archive", "Studio", "<b>Clock</b>"];
  const rows = names.map((ssid, i) => ({
    target_type: i % 3 === 1 ? "ble" : "ap", ssid, mac: "02:00:00:00:00:0" + i,
    timestamp: "2025-03-01T12:00:00Z", rssi: -40 - i, channel: [1, 6, 11][i % 3],
    device_source: [null, "A", "A", "B", "B", "C", "C", "D", "E", "F"][i],
    extra: { index: 0 }
  }));
  const command = { name: "Sample indicator", danger: "", category: "Display", lines: ["Sample only"] };
  const devices = ["North desk", "South desk", "West desk", "Upper floor", "Library"].map((name, i) => ({
    port: "ABCEF"[i], name, id: "device-" + i, connected: true, firmware: "Demo",
    commands: [command, { ...command, name: "Sample display", danger: "illegal-tx" }]
  }));
  const action = { name: "Sample signal", danger: "lab-only", lines: ["First example", "Second example"],
    uses_index: true, doubt: "Check the sample row." };
  return { rows, devices, synthetic: true, dropped: 0,
    offers: [{ target: "ap:" + rows[2].mac, boards: [{ port: "A", firmware: "Demo", actions: [action] }] }],
    boardRows: [{ port: "A", firmware: "Demo", row: 0, mac: rows[2].mac }] };
}

test("Graph uses the canonical Analyze route and restricts simulated reviews to operators", () => {
  const router = routes.createRouter(catalog);
  assert.equal(router.resolve("/work/analyze/graph").slug, manifest.slug);
  assert.equal(router.resolve("/reform#hunt-graph").href, "/work/analyze/graph");
  const registry = graph.createRegistry(manifest);
  const access = { context: "graph", role: "operator", host: "browser", capabilities: { fixture: true } };
  for (const c of registry.commands) {
    assert.equal(c.page, "graph");
    assert.equal(c.id, c.handler);
    assert.equal(registry.reason(c.id, access), null);
    assert.ok(registry.reason(c.id, { ...access, capabilities: {} }));
    const restricted = c.confirmation === "required" || c.id === "graph.actions";
    assert.equal(!!registry.reason(c.id, { ...access, role: "viewer" }), restricted);
  }
  assert.deepEqual(registry.commands.flatMap(c => c.qualifiers), ["lab-only", "illegal-tx"]);
});

test("target identities match the pool, and missing, disconnected or ambiguous peers never get lines", () => {
  const input = sample();
  const rows = targets.snapshot(input.rows);
  const { pages } = graph.snapshot(input);
  assert.deepEqual(pages.map(p => p.right.length), [8, 2]);
  assert.deepEqual(pages.flatMap(p => p.right.map(t => t.id)).sort(), rows.map(r => r.id).sort());
  assert.deepEqual(pages[0].right.map(t => t.row.device_source), [null, "A", "A", "B", "B", "C", "C", "D"]);
  assert.equal(pages[0].right[0].issue, "No source");
  assert.equal(pages[0].right[7].issue, "Missing peer");
  assert.equal(pages[0].right[2].peer, pages[0].left[0]);
  input.devices[0].connected = false;
  input.devices.push(input.devices[1]);
  assert.ok(graph.snapshot(input).pages[0].right.slice(0, 5).every(r => !r.peer));
  input.rows = [];
  assert.equal(graph.snapshot(input).pages[0].left.length, 3);
});

function shell() {
  const read = file => fs.readFileSync(path.join(dir, file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/analyze/graph"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "pages/scan/targets",
    "pages/scan/target-actions", "pages/analyze/graph"];
  const assets = styles.map(file => "<style>" + read(file + ".css") + "</style>").join("") +
    scripts.map(file => "<script>" + read(file + ".js") + "</script>").join("") +
    "<script>window.data = (" + sample.toString() + ")(); window.manifest = " +
    JSON.stringify(manifest) + "; window.catalog = " + JSON.stringify(catalog) + ";</script>";
  return {
    html: read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
      .replace("{{ frame | tojson }}", read("kit/frame.json"))
      .replace("</body>", () => assets + "</body>"),
    fixtures: {},
    async mount() {
      const initial = { documentId: "reports", revision: 1, page: "Graph",
        breadcrumb: "Analyze / Graph", session: "Museum survey", connected: false,
        devices: data.devices.map(d => ({ id: d.id, label: d.name })) };
      const frame = WorkspaceFrame.mount(document, { initial });
      document.querySelector(".stage").textContent = "Analyze";
      const router = WorkspaceRoutes.createRouter(catalog);
      const route = router.resolve("/work/analyze/graph");
      window.events = [];
      window.calls = [];
      window.layouts = new Map();
      const storage = { getItem: k => layouts.get(k), setItem: (k, v) => layouts.set(k, v) };
      window.openGraph = () => router.mountPage(route.slug, CCGraph, document.getElementById("document"), {
        ...initial, fixture: data, role: "operator", host: "browser", storage,
        registry: CCGraph.createRegistry(manifest), stopAll: frame.requestStop,
        onEvent(event) {
          events.push(event);
          if (event.type === "status") document.getElementById("document-status").textContent =
            "Graph · " + event.shown + "/" + event.total + " shown · " + event.selected + " selected";
        },
        simulate(event) {
          calls.push(event);
          const { port, action, lines } = event.request;
          return { status: "sent", port, action, lines: JSON.parse(lines) };
        }
      });
      window.view = await openGraph();
      window.updateGraph = (revision, changes) => view.update({ documentId: "reports", revision,
        fixture: data, ...changes });
    }
  };
}

async function bounds(page) {
  const overflow = await page.evaluate(() => [document.documentElement, document.querySelector("main"),
    ...document.querySelectorAll(".graph-page, .graph-area, .graph-plot, .graph-details, .graph-bar, .graph-help, dialog[open], .graph-menu")]
    .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
    .map(el => [el.className || el.tagName, el.clientWidth, el.scrollWidth]));
  assert.deepEqual(overflow, []);
}

if (process.env.GRAPH_PROOF) test("offline shell, linked selection, layout, keyboard, reviews and overflow", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } }, shell(), async page => {
    const root = page.locator(".graph-page");
    const press = key => page.keyboard.press(key);
    const button = name => root.getByRole("button", { name, exact: true });
    const node = text => root.locator(".graph-node").filter({ hasText: text });
    const atrium = node("Atrium");
    const north = node("North desk");
    const dialog = root.locator("dialog[open]");
    const menu = dialog.getByRole("menuitem");
    const calls = () => page.evaluate(() => calls.length);
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    assert.equal(await root.locator("line").count(), 6);
    await node("Archive").click();
    assert.match(await root.locator(".graph-details").innerText(), /Missing peer/);
    assert.equal(await root.locator("line.linked").count(), 0);
    await atrium.focus();
    await press("Enter");
    assert.equal(await north.evaluate(n => n.classList.contains("linked")), true);
    assert.deepEqual(await page.evaluate(() => events.at(-1).keys), [targets.snapshot(sample().rows)[2].id]);
    await button("North desk").click();
    assert.equal(await root.locator("line.linked").count(), 2);
    await button("Atrium").click();
    const line = root.locator("line.linked");
    const x = Number(await line.getAttribute("x2"));
    const before = await atrium.boundingBox();
    await press("ArrowLeft");
    assert.equal((await atrium.boundingBox()).x, before.x - 8);
    assert.ok(Math.abs(Number(await line.getAttribute("x2")) - x + 8) < 0.01);
    assert.ok(await atrium.evaluate(el => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
    assert.doesNotMatch(await page.evaluate(() => [...layouts.values()].join()), /Atrium|02:00|device/);
    await bounds(page);
    const proof = await page.screenshot();
    await button("Rebuild").click();
    assert.equal((await atrium.boundingBox()).x, before.x - 8);
    await page.evaluate(async () => { view.destroy(); window.view = await openGraph(); });
    assert.equal((await atrium.boundingBox()).x, before.x - 8);
    await button("Reset all positions").click();
    assert.equal((await atrium.boundingBox()).x, before.x);
    await page.mouse.move(before.x + 30, before.y + 15);
    await page.mouse.down();
    await page.mouse.move(before.x - 10, before.y + 15, { steps: 5 });
    await page.mouse.up();
    assert.equal((await atrium.boundingBox()).x, before.x - 40);
    await button("Auto-arrange").click();
    assert.equal((await atrium.boundingBox()).x, before.x);
    await button("Zoom in").click();
    const viewport = root.locator(".graph-viewport");
    assert.ok(await viewport.evaluate(el => el.scrollWidth > el.clientWidth));
    await button("Fit graph").click();
    assert.ok(await viewport.evaluate(el => el.scrollWidth === el.clientWidth));
    await button("Next").click();
    assert.equal(await root.locator("b").count(), 0);
    assert.equal(await button("Next").isDisabled(), true);
    assert.equal(await button("Node actions").isDisabled(), true);
    await button("Previous").click();
    await north.dblclick();
    assert.match(await menu.first().textContent(), /Display/);
    await press("ArrowRight");
    await press("ArrowDown");
    await press("Enter");
    assert.match(await dialog.innerText(), /TX · illegal-tx/);
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    await press("Escape");
    assert.equal(await calls(), 0);
    assert.ok(await north.evaluate(el => document.activeElement === el));
    await atrium.focus();
    await press("Shift+F10");
    await press("Enter");
    assert.match(await dialog.innerText(), /Confirm dangerous command/);
    assert.match(await dialog.innerText(), /TX · lab-only/);
    assert.match(await dialog.innerText(), /Second example/);
    await bounds(page);
    await button("Simulate command").click();
    assert.equal(await calls(), 1);
    assert.match(await root.locator(".graph-notice").innerText(), /Device effect unconfirmed/);
    await atrium.click({ button: "right" });
    await press("Enter");
    assert.equal(await dialog.count(), 1);
    assert.equal(await page.evaluate(() => updateGraph(2)), true);
    assert.equal(await dialog.count(), 0);
    assert.equal(await calls(), 1);
    assert.equal(await page.evaluate(() => updateGraph(1)), false);
    await page.evaluate(() => { data.boardRows[0].mac = "Changed"; updateGraph(3); });
    await atrium.dblclick();
    assert.match(await menu.innerText(), /identity is stale/);
    await press("Escape");
    await page.evaluate(() => updateGraph(4, { role: "viewer", keys: [CCTargets.snapshot(data.rows)[9].id] }));
    assert.match(await root.locator(".graph-details").innerText(), /<b>Clock<\/b>/);
    assert.equal(await button("Node actions").isDisabled(), true);
    await page.evaluate(() => updateGraph(5, { fixture: { synthetic: false } }));
    assert.equal(await root.locator(".graph-node").count(), 0);
    assert.doesNotMatch(await root.textContent(), /Clock/);
    return proof;
  });
  await withOfflinePage(browser, { viewport: { width: 512, height: 384 }, deviceScaleFactor: 2,
    reducedMotion: "reduce", forcedColors: "active" }, shell(), async page => {
    await page.evaluate(() => { document.body.dataset.density = "touch"; });
    await page.locator(".graph-node").last().press("ArrowUp");
    await bounds(page);
    await page.keyboard.press("Shift+F10");
    await bounds(page);
    await page.keyboard.press("Escape");
  });
  fs.writeFileSync(process.env.GRAPH_PROOF, png);
});
