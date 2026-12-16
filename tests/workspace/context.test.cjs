"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { writeFile } = require("node:fs/promises");
const { withOfflinePage } = require("./headless.cjs");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const context = require(path.join(kit, "context.js"));
const manifest = require(path.join(kit, "context.json"));
const { createRegistry } = require(path.join(kit, "registry.js"));

const snapshot = { version: manifest.version, commands: manifest.commands, revision: "edits", disabled: {} };
const access = {
  documentId: "samples", revision: 4, host: "browser", role: "viewer",
  capabilities: { clipboard: true }, expression: "count == 2 or ready == true"
};
const current = { ...access, registry: createRegistry(snapshot, context.catalog) };

test("the context manifest identifies the approved workspace module", () => {
  const routes = require(path.join(kit, "routes.json"));
  assert.equal(manifest.slug, "context");
  assert.ok(routes.kit.includes(manifest.slug));
});

function cell(type, value, id = "sample.value") {
  return { source: "grid", field: { id, type }, value };
}

test("field actions produce typed requests and group the existing expression", () => {
  for (const [type, value, literal] of [
    ["boolean", false, "false"], ["number", 0, "0"], ["integer", 7, "7"],
    ["string", "", '""'], ["string", 'a"\n\\ or ready', '"a\\"\\n\\\\ or ready"'],
    ["timestamp", "2026-01-03T00:00:00Z", '"2026-01-03T00:00:00Z"'],
    ["ip", "2001:db8::1", "2001:db8::1"]
  ]) {
    const actions = context.actions(current, cell(type, value));
    const clause = "sample.value == " + literal;
    const request = id => actions.find(item => item.command.id === id).event.request;
    assert.deepEqual(request("context.filter"), { expression: clause });
    assert.deepEqual(request("context.add"), { expression: "(" + access.expression + ") and " + clause });
    for (const { event, command } of actions) {
      assert.equal(current.registry.resolve(event, { ...current, context: "grid" }), command);
      assert.ok(Object.isFrozen(event.request));
    }
  }
});

test("missing, ambiguous or mistyped fields never form a filter", () => {
  for (const choice of [
    cell("string", null), cell("string", ["red", "blue"]), cell("number", "0"),
    cell("integer", 1.5), cell("boolean", 0), cell("number", Infinity),
    cell("string", "x", "x or ready"), cell("ip", "0 or ready"), cell("group", "label")
  ]) {
    const actions = context.actions(current, choice);
    assert.equal(actions.filter(a => a.command.requestSchema.expression && a.reason && !a.event).length, 2);
  }
});

test("access, hidden selection and prerequisites apply before any value is exposed", () => {
  const choice = cell("string", "withheld");
  for (const change of [{ role: "guest" }, { host: "unknown" }]) {
    assert.deepEqual(context.actions({ ...current, ...change }, choice), []);
  }
  for (const selection of [{ ...choice, hidden: 1 }, { ...choice, field: { ...choice.field, private: true } }]) {
    const actions = context.actions(current, selection);
    assert.ok(actions.length && actions.every(action => action.reason && !action.event));
    assert.doesNotMatch(JSON.stringify(actions), /withheld/);
  }
  const registry = createRegistry({ ...snapshot, disabled: { "context.add": "Filter locked." } },
    context.catalog);
  const actions = context.actions({ ...current, registry, capabilities: {} }, choice);
  assert.equal(actions.find(a => a.command.id === "context.add").reason, "Filter locked.");
  assert.match(actions.find(a => a.command.id === "context.copy").reason, /clipboard/i);
  assert.equal(actions.filter(a => a.event).length, 1);
});

const record = {
  documentId: access.documentId, revision: access.revision, recordId: 7,
  bytes: [0, 42, 65, 66, 255],
  paths: [
    { path: ["sample"], label: "Sample", type: "group", expanded: true },
    { path: ["sample", "count"], label: "Count", type: "integer", value: 42 },
    { path: ["sample", "name"], label: "Name", type: "string", value: "AB" }
  ],
  byteSpans: [
    { path: ["sample"], start: 0, end: 4 },
    { path: ["sample", "count"], start: 0, end: 2 },
    { path: ["sample", "name"], start: 2, end: 4 }
  ]
};

test("byte selection uses the smallest covering field and copies only the highlighted range", () => {
  const index = context.indexRecord(record);
  const actions = (start, end) => context.actions(current, index.bytes({ start, end }));
  const single = actions(1, 2);
  assert.equal(single.find(a => a.command.id === "context.filter").event.request.expression,
    "sample.count == 42");
  assert.equal(single.find(a => a.command.id === "context.bytes").event.request.text, "2a");
  assert.deepEqual(actions(1, 5).filter(a => a.event).map(a => a.event.request), [{ text: "2a 41 42 ff" }]);
  for (const [start, end] of [[0, 6], [-1, 1], [1, 1], [0.1, 2]]) {
    assert.ok(actions(start, end).every(a => a.reason && !a.event));
  }
  const masked = structuredClone(record);
  masked.paths[1].private = true;
  const overlap = context.indexRecord(masked).bytes({ start: 1, end: 5 });
  assert.ok(context.actions(current, overlap).every(a => a.reason && !a.event));
});

if (process.env.CONTEXT_PROOF || process.env.CONTEXT_HEADLESS) {
  test("offline keyboard, pointer, disabled actions, focus return and viewport edges", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const fixture = {
      html: '<!doctype html><style>body{margin:0}main{display:grid;height:100vh;' +
        'grid-template-rows:1fr 1fr}section{min-height:0;min-width:0}</style>' +
        '<main data-workspace><section id="rows"></section><section id="details"></section></main>',
      fixtures: {}, mount() {}
    };
    const viewport = { width: 1024, height: 480 };
    const proof = await withOfflinePage(browser, { viewport }, fixture, async page => {
      for (const name of ["tokens", "grid", "tree-split", "context"]) {
        await page.addStyleTag({ path: path.join(kit, name + ".css") });
      }
      for (const name of ["routes", "tokens", "registry", "query", "grid", "tree-split", "context"]) {
        await page.addScriptTag({ path: path.join(kit, name + ".js") });
      }
      await page.evaluate(async ({ access, snapshot, record }) => {
        const registry = CCCommandRegistry.createRegistry(snapshot, CCContext.catalog);
        const fields = [["id", "Record", "integer"], ["name", "Station", "string"],
          ["count", "Count", "number"], ["ready", "Ready", "boolean"]]
          .map(([id, label, type]) => ({ id, label, type }));
        const page = [{ id: 7, name: "West", count: 42, ready: false },
          { id: 8, name: "North", count: 0, ready: true }];
        const grid = CCGrid.mount(document.querySelector("#rows"), {
          ...access, table: "Samples", rowKey: "id", fields, schemaVersion: 1, emit() {},
          post: () => ({ revision: access.revision, valid: true, total: 2, matched: 2, page, nextCursor: null })
        });
        await grid.ready;
        window.split = CCTreeSplit.mount(document.querySelector("#details"), record);
        window.events = [];
        window.options = { ...access, grid, record, registry, capabilities: {},
          emit: event => events.push(event) };
        window.menu = WorkspaceRoutes.mountComponent(CCContext, document.querySelector("main"), options);
      }, { access, snapshot, record });
      const press = key => page.keyboard.press(key);
      const focused = () => page.evaluate(() => document.activeElement.textContent);
      const requests = () => page.evaluate(() => events.filter(e => e.type === "invoke")
        .map(e => e.command.request));
      const menu = page.getByRole("menu");
      const bounds = async () => {
        assert.ok(await menu.evaluate(node => {
          const r = node.getBoundingClientRect();
          return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
            node.scrollWidth <= node.clientWidth && document.documentElement.scrollWidth <= innerWidth &&
            document.documentElement.scrollHeight <= innerHeight;
        }));
      };
      const cell = page.getByRole("gridcell", { name: "West", exact: true });
      await cell.click();
      await press("Shift+F10");
      await bounds();
      assert.match(await focused(), /Filter by this value/);
      await press("ArrowUp");
      assert.match(await focused(), /clipboard/i);
      await press("Enter");
      assert.deepEqual(await requests(), []);
      await press("Escape");
      assert.equal(await focused(), "West");
      await press("ContextMenu");
      await press("ArrowDown");
      assert.match(await focused(), /Add to filter/);
      const png = await page.screenshot();
      await press("Enter");
      assert.deepEqual(await requests(), [{ expression: '(' + access.expression + ') and name == "West"' }]);
      await page.getByRole("treeitem", { name: /Name/ }).click({ button: "right" });
      await press("Enter");
      assert.deepEqual((await requests()).at(-1), { expression: 'sample.name == "AB"' });
      await page.evaluate(() => menu.update({ ...options, capabilities: { clipboard: true } }));
      await page.getByRole("gridcell", { name: /Offset 0,/ }).click();
      await press("Shift+ArrowRight");
      await press("Shift+F10");
      await press("End");
      await press("Enter");
      assert.deepEqual((await requests()).at(-1), { text: "00 2a" });
      await page.setViewportSize({ width: 500, height: 540 });
      await page.evaluate(async () => {
        const main = document.querySelector("main");
        main.dataset.theme = "light";
        main.dataset.density = "touch";
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      });
      await cell.evaluate(node => node.dispatchEvent(new MouseEvent("contextmenu",
        { bubbles: true, cancelable: true, clientX: innerWidth - 1, clientY: innerHeight - 1 })));
      await bounds();
      assert.equal(await menu.evaluate(node => node.getBoundingClientRect().right), 500);
      await press("End");
      await press("Home");
      assert.match(await focused(), /Filter by this value/);
      await page.evaluate(() => menu.update({ ...options, revision: 5 }));
      assert.equal(await menu.count(), 0);
      await press("Enter");
      assert.equal((await requests()).length, 3);
      await page.evaluate(() => menu.destroy());
      await cell.dispatchEvent("contextmenu");
      assert.equal(await menu.count(), 0);
      return png;
    });
    if (process.env.CONTEXT_PROOF) await writeFile(process.env.CONTEXT_PROOF, proof, { flag: "wx" });
  });
}
