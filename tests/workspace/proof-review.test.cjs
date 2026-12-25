"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const { withOfflinePage, press } = require("./headless.cjs");
const sample = require("./proof-review.json");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const routes = JSON.parse(read("kit/routes.json"));
const tokens = JSON.parse(read("kit/tokens.json"));
const pages = sample.pages.map(page => {
  const base = "pages/" + page.stage + "/" + page.slug;
  return { ...page, base, manifest: JSON.parse(read(base + ".json")) };
});
const commands = pages.flatMap(page => page.manifest.commands);
const catalog = {
  pages: pages.map(page => page.slug), roles: ["operator", "viewer"],
  contexts: ["document", "hosts", "packets", "broadcast"], capabilities: ["fixture", "local"],
  handlers: [...new Set(commands.map(command => command.handler))],
};
const snapshot = { version: 1, revision: "offline", commands, disabled: {} };

test("the four documents share one route and command catalog", () => {
  const { createRouter } = require(path.join(workspace, "kit/routes"));
  const { createRegistry } = require(path.join(workspace, "kit/registry"));
  const router = createRouter(routes, { available: catalog.pages });
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(catalog.pages, ["inventory", "hosts", "packets", "broadcast"]);
  for (const { slug, stage, manifest, fixtureOnly } of pages) {
    const route = router.resolve("/work/" + stage + "/" + slug);
    assert.equal(route.slug, slug);
    assert.equal(route.fallback, undefined);
    assert.equal(manifest.slug, slug);
    assert.equal(manifest.version, routes.version);
    assert.ok(fixtureOnly);
    assert.deepEqual(registry.commands.filter(item => item.page === slug), manifest.commands);
  }
});

for (const { slug, base } of pages) {
  const api = require(path.join(workspace, base));
  test(slug + " exports the version required by mountComponent", () => {
    assert.equal(api.version, routes.version);
  });
}

function shell() {
  const kit = ["routes", "tokens", "frame", "registry", "query", "grid", "run-bar",
    "tree-split", "filter", "dock"];
  const assets = [...kit.map(name => "kit/" + name), ...pages.map(page => page.base)];
  const html = read("shell.html")
    .replace(/{% if boot %}[^]+?{% else %}([^]+?){% endif %}/, "$1")
    .replace(/{% if not boot %}([^]+?){% endif %}/, "$1")
    .replace(/<link rel="stylesheet".*?>/, () => assets.map(base =>
      "<style>" + read(base + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/<script defer .*?<\/script>/, "")
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => assets.map(base =>
      "<script>" + read(base + ".js") + "</script>").join("") + "</body>");
  return { html, fixtures: { routes: sample.routes }, mount() {} };
}

function join({ harness, sample, routes, catalog, snapshot, theme }) {
  document.body.dataset.theme = theme;
  const router = WorkspaceRoutes.createRouter(routes, { available: catalog.pages });
  const registry = CCCommandRegistry.createRegistry(snapshot, catalog);
  const frame = WorkspaceFrame.mount(document, { fetch: harness.fetch, now: () => new Date(harness.now()) });
  const host = document.getElementById("document");
  const devices = sample.devices.map(d => ({ ...d, label: d.name }));
  const actions = [];
  const errors = [];
  let dock, filter, view, initial;

  function result(request, page, total = page.length, matched = total) {
    return { revision: request.revision, requestRevision: request.requestRevision,
      valid: true, diagnostic: null, page, matched, total, nextCursor: null };
  }

  function query(url, request, rows) {
    if (url !== "/api/work/query" || request.limit > 128 ||
        (request.documentId && request.documentId !== initial.documentId)) {
      errors.push("Unexpected query for " + initial.documentId);
      throw Error("Unexpected query");
    }
    if (rows) {
      const matches = request.expression === 'device.name == "missing"' ? [] : rows;
      return result(request, matches, rows.length, matches.length);
    }
    if (request.expression === "ip.src ==") {
      return { revision: request.revision, valid: false,
        diagnostic: { start: 9, end: 9, message: "Expected an address." } };
    }
    const { total, bytes } = sample.packets;
    const start = Number(request.cursor);
    const page = Array.from({ length: Math.min(request.limit, total - start) }, (_, i) => ({
      "frame.number": start + i + 1, "frame.time": "00:00:00.000",
      "ip.src": "192.0.2.8", "ip.dst": "192.0.2.9",
      "frame.protocol": "Sample", "frame.len": bytes.length, "frame.info": "Address pair",
    }));
    return { ...result(request, page, total),
      nextCursor: start + page.length < total ? String(start + page.length) : null };
  }

  function emit(event) {
    if (event.documentId !== initial.documentId) errors.push("Late event from " + event.documentId);
    if (event.type === "field") window.selection = event;
    if (event.type === "deviceChanged") initial.currentDevice = event.deviceId;
    if (event.type !== "document" && event.type !== "status") return;
    initial = { ...initial, revision: initial.revision + 1, document: event.document || {
      ...event, shown: event.shown ?? event.matched,
    } };
    frame.update(initial);
    dock?.update(initial);
  }

  function inventory() {
    const context = { ...initial, registry, emit,
      post: (url, request) => query(url, request, initial.devices.map(CCInventory.row)),
      startPassive(event) {
        actions.push(event.request);
        return { status: "accepted" };
      },
    };
    filter = WorkspaceRoutes.mountComponent(CCFilter, host, {
      ...initial, tableRef: "inventory", schema: { schemaVersion: 1, fields: CCInventory.fields },
      fetch: (url, init) => Response.json(context.post(url, JSON.parse(init.body))),
      emit(event) {
        if (view && event.status === "valid") view.filter(event.applied);
      },
    });
    return context;
  }

  const contexts = {
    inventory,
    hosts: () => ({ ...initial, registry, local: true, onEvent: emit, stopAll: frame.requestStop,
      fixture: { ...sample.hosts, post: query } }),
    packets: () => ({ ...initial, registry, emit, fixture: true, table: "sample", post: query,
      dropped: sample.packets.dropped, detail: request => ({ ...request, ...sample.packets }) }),
    broadcast: () => ({ ...initial, registry, requestStop: frame.requestStop,
      plans({ ports }) {
        const boards = ports.map(port => ({ port, lines: ["Simulation only"], danger: "lab-only" }));
        return { status: 200, body: [{ verb: "example", label: "Sample signal", category: "scan",
          signature: "sample", ready: boards.length, held_ports: [], skipped_boards: [],
          plan: { danger: "lab-only", boards, words: "Simulation only." } }] };
      },
      replay() { errors.push("Unexpected replay"); },
    }),
  };

  window.review = { actions, errors, get view() { return view; }, get initial() { return initial; },
    async hotPlug() {
      const added = { id: "c", port: "Sample C", name: "Relay", connected: false };
      initial = { ...initial, devices: [devices[1], added, devices[0]], revision: initial.revision + 1 };
      await view.update(initial);
    },
    async open({ stage, slug, component }, docked = true) {
      view?.destroy();
      view = null;
      filter?.destroy();
      filter = null;
      dock?.destroy();
      if (host.childElementCount) throw Error("Previous document still mounted");
      const route = router.resolve("/work/" + stage + "/" + slug);
      const section = routes.stages.find(s => s.id === route.stage);
      const page = section.pages.find(p => p.slug === route.slug);
      initial = { documentId: slug, revision: 1, page: page.label, connected: true,
        breadcrumb: section.label + " / " + page.label, session: "Synthetic replay",
        file: slug === "packets" ? sample.packets.file : null, devices, safety: null,
        host: "browser", role: "operator", capabilities: {}, alerts: [], tasks: [], log: [] };
      document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol(stage),
        section.label, document.getElementById("device-count"));
      frame.update(initial);
      dock = docked ? WorkspaceRoutes.mountComponent(CCDock, document.getElementById("dock"), initial) : null;
      const context = contexts[slug]();
      await filter?.ready;
      view = await router.mountPage(slug, window[component], host, context, dock);
      await view.ready;
      return typeof view.update;
    },
  };
}

async function inventory(page) {
  const grid = page.locator("#document [role=grid]");
  await grid.getByRole("gridcell", { name: "Receiver" }).click();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  assert.match(await page.locator("#document").innerText(), /Busy.*Recording 04/);
  assert.deepEqual(await page.evaluate(() => review.actions), []);
  await page.keyboard.press("ArrowUp");
  await page.keyboard.press("Enter");
  assert.deepEqual(await page.evaluate(() => review.actions), [{ port: "Sample A", mode: "passive" }]);
  assert.equal(await page.locator("#device").inputValue(), "a");
  await page.evaluate(() => review.hotPlug());
  assert.equal(await grid.getByRole("gridcell", { name: "Relay" }).count(), 1);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Receiver");
  await page.keyboard.press("/");
  const filter = page.getByRole("combobox", { name: "Display filter" });
  assert.ok(await filter.evaluate(el => el === document.activeElement));
  await filter.fill('device.name == "missing"');
  await filter.press("Enter");
  await page.locator(".cg-status").filter({ hasText: "No matches" }).waitFor();
  assert.equal(await grid.getByRole("gridcell").count(), 0);
  assert.match(await page.locator("#document-status").innerText(), /0\/3 shown/);
  await page.locator(".work-filter").getByRole("button", { name: "Clear" }).press("Enter");
  await grid.getByRole("gridcell", { name: "Receiver" }).waitFor();
  assert.match(await page.locator("#document-status").innerText(), /3\/3 shown/);
}

async function hosts(page) {
  const doc = page.locator("#document");
  const raw = doc.getByRole("tab", { name: "Raw output" });
  assert.equal(await raw.getAttribute("aria-selected"), "true");
  await doc.getByLabel("Target", { exact: true }).press("Enter");
  const job = await page.evaluate(() => review.view.job);
  assert.equal(job.state, "running");
  const status = await page.locator("#document-status").innerText();
  assert.ok(status.includes(job.runId));
  assert.match(status, /2\/2 shown/);
  assert.match(await doc.locator(".rb-output").innerText(), /Partial recording/);
  assert.match(await doc.innerText(), /2 hosts .* 1 service records/);
  await raw.press("ArrowRight");
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Hosts");
  assert.equal(await doc.getByRole("gridcell", { name: "library" }).count(), 1);
  await page.keyboard.press("ArrowRight");
  assert.equal(await doc.getByRole("gridcell", { name: "ntp" }).count(), 1);
  assert.match(await page.locator("#document-status").innerText(), /1\/1 shown/);
  await page.keyboard.press("Home");
  assert.equal(await raw.getAttribute("aria-selected"), "true");
  return status;
}

async function packets(page) {
  const grid = page.getByRole("grid", { name: "Packets" });
  assert.equal(await grid.getAttribute("aria-rowcount"), String(sample.packets.total + 1));
  assert.ok(await grid.getByRole("row").count() <= 129);
  await grid.getByRole("gridcell", { name: "1", exact: true }).click();
  await page.getByRole("treeitem").first().press("ArrowRight");
  await page.keyboard.press("ArrowDown");
  assert.match(await page.locator("#document-status").innerText(), /7 dropped.*ip.src/);
  assert.equal(await page.locator(".packet-hex [aria-selected=true]").count(), 4);
  const linked = await page.evaluate(({ fields, bytes }) => {
    const { documentId, revision, key, span } = window.selection;
    const identity = { documentId, revision, recordId: key };
    const paths = fields[0].children.map(f => ({ path: f.id.split("."), type: "ip", ...f }));
    let selected;
    const peer = WorkspaceRoutes.mountComponent(CCTreeSplit, document.getElementById("document"), {
      ...identity, bytes, paths: [{ path: ["ip"], type: "group" }, ...paths],
      byteSpans: paths, emit(event) { if (event.type === "select") selected = event.path; },
    });
    peer.selectBytes({ ...identity, ...span });
    peer.destroy();
    return selected;
  }, sample.packets);
  assert.deepEqual(linked, ["ip", "src"]);
  await page.keyboard.press("/");
  const input = page.getByLabel("Display filter", { exact: true });
  assert.ok(await input.evaluate(el => el === document.activeElement));
  await input.fill("ip.src ==");
  await input.press("Enter");
  assert.equal(await input.getAttribute("aria-invalid"), "true");
  assert.match(await page.getByRole("alert").innerText(), /Expected an address/);
  assert.equal(await grid.getAttribute("aria-rowcount"), String(sample.packets.total + 1));
}

async function broadcast(page, harness) {
  const box = name => page.getByRole("checkbox", { name });
  await box(/Sample A/).press("Space");
  await box(/Sample B/).press("Space");
  await page.getByRole("radio", { name: /Sample signal/ }).press("Space");
  const send = page.getByRole("button", { name: "Send intent · TX · lab-only" });
  const consent = page.locator("#bc-consent");
  assert.ok(await send.isDisabled());
  await consent.press("Space");
  await send.press("Enter");
  const dialog = page.getByRole("dialog");
  assert.match(await dialog.innerText(), /Broadcast to 2 devices/);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  await page.keyboard.press("Escape");
  assert.ok(await send.evaluate(el => el === document.activeElement));
  await send.press("Enter");
  await page.evaluate(() => {
    const { initial, view } = review;
    return view.update({ ...initial, revision: initial.revision + 1, devices: initial.devices.slice(0, 1) });
  });
  assert.equal(await dialog.count(), 0);
  assert.equal(await consent.isChecked(), false);
  assert.deepEqual(await harness.evaluate(h => h.calls), []);
  await consent.press("Space");
  await send.press("Enter");
  assert.match(await dialog.innerText(), /Broadcast to 1 device/);
  await page.keyboard.press("Control+Shift+F12");
  assert.equal(await dialog.count(), 0);
  assert.deepEqual(await harness.evaluate(h => h.calls.map(call => call.key)), ["POST /api/broadcast/intent"]);
  await page.locator("#presses").getByText("Partly written", { exact: true }).waitFor();
  assert.match(await page.locator("#stop-status").innerText(), /1 of 2 .*0 confirmed stops/);
  const rows = await page.locator("#presses tbody tr").allTextContents();
  assert.equal(rows.length, 2);
  assert.match(rows[0], /Sample A.*SentUnconfirmed/);
  assert.match(rows[1], /Sample B.*Partly writtenUnconfirmed/);
}

async function layout(page, theme) {
  const state = await page.evaluate(() => {
    const root = document.documentElement;
    const elements = document.querySelectorAll(
      "html, body, main, #toolbar, #document, #document > *, #dock, footer, #receipts, button");
    const overflow = [...elements].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
      .map(el => el.id || el.className || el.textContent);
    const surface = document.querySelector("#document > :last-child");
    const stop = document.getElementById("stop-all").getBoundingClientRect();
    return { overflow, fits: root.scrollHeight <= innerHeight,
      stop: stop.width > 0 && stop.left >= 0 && stop.right <= innerWidth && stop.bottom <= innerHeight,
      canvas: getComputedStyle(surface).getPropertyValue("--ws-canvas").trim(),
      scheme: getComputedStyle(document.body).colorScheme };
  });
  assert.deepEqual(state, { overflow: [], fits: true, stop: true, canvas: tokens.themes[theme].canvas,
    scheme: theme });
}

async function contactSheet(page, images) {
  const png = await page.evaluate(async frames => {
    const canvas = document.createElement("canvas");
    canvas.width = innerWidth * 2;
    canvas.height = innerHeight * 4;
    const ctx = canvas.getContext("2d");
    for (const [i, frame] of frames.entries()) {
      const image = new Image();
      image.src = "data:image/png;base64," + frame;
      await image.decode();
      ctx.drawImage(image, Math.floor(i / 4) * innerWidth, i % 4 * innerHeight);
    }
    return canvas.toDataURL().split(",")[1];
  }, images);
  fs.writeFileSync(process.env.PROOF_REVIEW_PNG, Buffer.from(png, "base64"), { flag: "wx" });
}

const walk = { inventory, hosts, packets, broadcast };

function extensionCatalog() {
  const guide = read("kit/contract.md").replaceAll("\r\n", "\n");
  const connections = JSON.parse(guide.match(/```json\n([^]+?)\n```/)[1]);
  const names = {...connections, name: "connections-pane", title: "Device names", commands: [{
    id: "inventory.names", label: "Show device names", page: "inventory",
    menuPath: ["View", "Device names"], shortcut: null, dangerClass: ["READ"],
    qualifiers: [], prerequisites: [], roles: ["operator"], hosts: ["browser"],
    context: ["document"], handler: "inventory.names", requestSchema: {},
    confirmation: "none", outputs: []
  }]};
  const scripts = {
    connections: guide.match(/```js\n([^]+?)\n```/)[1],
    "connections-pane": `WorkspaceRoutes.registerExtension("inventory", "connections-pane", (root, context) => {
      const ids = context.registry.commands.map(command => command.id);
      if (!ids.includes("inventory.names") || !ids.includes("inventory.scan")) {
        throw Error("Missing command");
      }
      function update(next) {
        root.textContent = next.devices.map(d => d.name).join(", ");
      }
      update(context);
      return {update, unmount() { root.textContent = ""; }};
    });`
  };
  const code = `
import json, sys
from tests.workspace.test_routes import inventory_fixture
print(json.dumps(inventory_fixture(*json.load(sys.stdin))))
`;
  return JSON.parse(execFileSync("py", ["-3.12", "-c", code], {
    encoding: "utf8", input: JSON.stringify([[names, connections], scripts])
  }));
}

const proof = process.env.EXTENSIONS_PROOF;
test("Inventory mounts two discovered extensions in the dock and without a dock", {
  skip: !proof && !process.env.KIT_HEADLESS && "Set KIT_HEADLESS with playwright-core"
}, async t => {
  const [routes, assets, snapshot] = extensionCatalog();
  const allowed = {...catalog, handlers: [...catalog.handlers, "inventory.names"]};
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const fixture = shell();
  fixture.html = fixture.html.replace("<head>", '<head><base href="https://workspace.invalid/">');
  for (const theme of ["dark", "light"]) {
    const options = {viewport: {width: 1440, height: 900}, colorScheme: theme};
    await withOfflinePage(browser, options, fixture, async (page, harness) => {
      const loaded = [];
      await page.route("https://workspace.invalid/work/assets/**", route => {
        const file = new URL(route.request().url()).pathname;
        loaded.push(file);
        return route.fulfill({contentType: "text/javascript", body: assets[file]});
      });
      await page.evaluate(join, {harness, sample, routes, catalog: allowed, snapshot, theme});
      await page.evaluate(spec => review.open(spec), sample.pages[0]);
      const tabs = page.locator("#dock [role=tab]");
      const ids = await page.locator("#dock [id]").evaluateAll(nodes => nodes.map(node => node.id));
      assert.equal(new Set(ids).size, ids.length);
      assert.deepEqual(await tabs.allTextContents(),
        ["Log", "Tasks", "Alerts", "Terminal", "Connections", "Device names"]);
      await tabs.nth(4).click();
      const panel = page.locator("#dock [role=tabpanel]:visible");
      assert.equal(await panel.innerText(), "2 connected");
      await page.keyboard.press("ArrowRight");
      assert.equal(await panel.innerText(), "Receiver, Recorder");
      if (theme === "light") await page.keyboard.press("ArrowLeft");
      if (proof) await page.screenshot({path: path.join(proof, theme + ".png")});
      if (theme === "light") await page.keyboard.press("ArrowRight");
      await page.evaluate(() => review.hotPlug());
      assert.equal(await panel.innerText(), "Recorder, Relay, Receiver");
      await page.evaluate(() => review.view.destroy());
      assert.equal(await tabs.count(), 4);
      assert.equal(await tabs.first().getAttribute("aria-selected"), "true");
      await page.evaluate(spec => review.open(spec, false), sample.pages[0]);
      const sections = page.locator("#document > section:has(h2)");
      assert.deepEqual(await sections.locator("h2").allTextContents(), ["Connections", "Device names"]);
      assert.ok(await sections.last().isVisible());
      await page.evaluate(() => review.view.destroy());
      assert.equal(await sections.count(), 0);
      assert.deepEqual(loaded, Object.keys(assets));
    });
  }
});

const headless = process.env.PROOF_REVIEW_PNG || process.env.PROOF_REVIEW_HEADLESS;
test("joined offline workspace", { skip: !headless && "Set PROOF_REVIEW_HEADLESS with playwright-core" }, async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const images = [];
  const viewport = { width: 1440, height: 900 };
  for (const theme of ["dark", "light"]) {
    await withOfflinePage(browser, { viewport, colorScheme: theme }, shell(), async (page, harness) => {
      await page.evaluate(join, { harness, sample, routes, catalog, snapshot, theme });
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      for (const spec of sample.pages) {
        const label = theme + " " + spec.slug;
        const update = await page.evaluate(spec => review.open(spec), spec);
        await t.test(label + " exposes update", () => {
          assert.equal(update, "function");
        });
        let rawStatus;
        await t.test(label + " keyboard and fixture replay", async () => {
          await page.keyboard.press("F10");
          await press(page, "Tab", "existing-pages");
          await press(page, "Tab", "stop-all");
          rawStatus = await walk[spec.slug](page, harness);
          assert.deepEqual(await page.evaluate(() => review.errors), []);
        });
        if (spec.slug === "hosts") {
          const status = await page.locator("#document-status").innerText();
          await t.test(label + " restores run status on return to Raw output", () => {
            assert.equal(status, rawStatus);
          });
        }
        if (process.env.PROOF_REVIEW_PNG) images.push((await page.screenshot()).toString("base64"));
        for (const width of [viewport.width, tokens.breakpoints.wrap]) {
          await t.test(label + " fits " + width, async () => {
            await page.setViewportSize({ ...viewport, width });
            await layout(page, theme);
          });
        }
        await page.setViewportSize(viewport);
        await t.test(label + " opens Alerts and restores focus", async () => {
          await page.locator("#warnings").press("Enter");
          assert.equal(await page.locator("#dock-tab-alerts").getAttribute("aria-selected"), "true");
          await press(page, "Escape", "warnings");
        });
      }
      if (images.length === 8) await contactSheet(page, images);
    });
  }
});
