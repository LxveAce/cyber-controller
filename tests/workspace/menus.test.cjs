"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createHarness } = require("./harness.cjs");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const menus = require(path.join(kit, "menus.js"));
const manifest = require(path.join(kit, "menus.json"));
const routes = require(path.join(kit, "routes.json"));
const { createRegistry } = require(path.join(kit, "registry.js"));

const catalog = {
  pages: ["library"], handlers: ["example"], roles: ["operator", "viewer"],
  contexts: ["grid"], capabilities: ["selected", "saved"],
};
const context = {
  documentId: "recording", revision: 4, context: "grid", role: "operator", host: "browser",
  selection: { actionable: false, hidden: 0 }, prerequisites: { saved: true },
};
function command(id, menuPath, changes = {}) {
  return {
    id, menuPath, label: menuPath.at(-1), page: "library", shortcut: null,
    dangerClass: ["READ"], qualifiers: [], prerequisites: [], roles: ["operator"],
    hosts: ["browser"], context: ["global"], handler: "example", requestSchema: {},
    confirmation: "none", outputs: [], ...changes,
  };
}

const commands = [
  command("open", ["File", "Open recording"]),
  command("recent", ["File", "Recent", "Recording 04"]),
  command("save", ["File", "Save layout"], { dangerClass: ["WRITES"], confirmation: "required" }),
  command("export", ["File", "Export selection"], {
    prerequisites: [
      { capability: "selected", equals: true, reason: "Select a visible row first." },
      { capability: "saved", equals: true, reason: "Save the recording first." },
    ],
  }),
  command("import", ["File", "Import recording"]),
  command("close", ["File", "Close document"]),
  command("quit", ["File", "Quit"], { hosts: ["qtwebengine"] }),
  command("find", ["Edit", "Find"], { shortcut: "Ctrl+F", context: ["grid"] }),
  command("detach", ["View", "Detach document"]),
  command("palette", ["Go", "Command palette"], { shortcut: "Ctrl+K" }),
  command("stop", ["Run", "STOP ALL"], { dangerClass: ["STOP"], shortcut: "Ctrl+Shift+F12" }),
  command("compare", ["Statistics", "Compare recordings"]),
  command("rename", ["Tools", "Capture", "Library", "Rename recording"], {
    dangerClass: ["WRITES", "ADMIN"], qualifiers: ["lab-only"], confirmation: "required",
    requestSchema: { row: "integer" },
  }),
  command("inspect", ["Tools", "Capture", "Library", "Inspect recording"]),
  command("guide", ["Help", "User guide"]),
  command("topic", ["Help", "<b>Shortcuts</b>"]),
];
const book = { version: 1, revision: "r1", commands, disabled: { import: "Library is busy." } };
const registry = createRegistry(book, catalog);
const fixtures = { routes: { "GET /api/work/commands": { body: book } } };

test("live reads and stops survive revision changes while writes require a new review", async () => {
  const loaded = await menus.load(createHarness(fixtures).fetch, catalog);
  const stale = {documentId: context.documentId, revision: 2, registryRevision: "old", request: {}};
  for (const id of ["open", "stop"]) {
    assert.equal(loaded.resolve({...stale, id}, context).id, id);
    assert.throws(() => loaded.resolve({...stale, id, documentId: "other"}, context), /stale/);
  }
  assert.throws(() => loaded.resolve({...stale, id: "save"}, context), /stale/);
});

test("uses the authenticated registry contract and eight ordered menus with one leaf per path", async () => {
  assert.equal(menus.version, routes.version);
  assert.deepEqual(manifest.inputs, routes.signatures.menus.inputs);
  assert.deepEqual(manifest.events, routes.signatures.menus.events);
  assert.deepEqual(manifest.commands, []);
  const harness = createHarness(fixtures);
  const loaded = await menus.load(harness.fetch, catalog);
  assert.deepEqual(harness.calls, [{ key: "GET " + manifest.source, at: 0 }]);
  const tree = menus.compose({ ...context, registry: loaded });
  assert.deepEqual([...tree.keys()], manifest.menus);
  const found = [];
  function visit(group, prefix) {
    for (const node of group.values()) {
      const parts = [...prefix, node.label];
      if (node.children) visit(node.children, parts);
      else {
        assert.deepEqual(node.command.menuPath, parts);
        assert.ok(Object.isFrozen(node.command));
        found.push(node.command.id);
      }
    }
  }
  visit(tree, []);
  assert.deepEqual(found, commands.map(item => item.id).filter(id => id !== "quit"));
});

test("rejects denied requests, duplicate paths, missing classifications and ambiguous submenus", async () => {
  await assert.rejects(menus.load(async () => Response.json(book, { status: 403 }), catalog), /unavailable/);
  const loadWith = item => menus.load(async () => Response.json({ ...book, commands: [...commands, item] }), catalog);
  await assert.rejects(loadWith(command("again", ["File", "OPEN   RECORDING"])), /duplicate menuPath/);
  await assert.rejects(loadWith(command("unknown", ["Tools", "Unknown"], { dangerClass: [] })), /dangerClass/);
  const parent = command("folder", ["File", "recent"]);
  for (const list of [[parent, commands[1]], [commands[1], parent]]) {
    assert.throws(() => createRegistry({ ...book, commands: list, disabled: {} }, catalog), /menuPath/);
  }
});

test("filters role and host, keeps disabled entries and reports the first unmet condition", () => {
  const tree = changes => menus.compose({ ...context, registry, ...changes });
  for (const group of tree({ role: "viewer" }).values()) assert.equal(group.children.size, 0);
  assert.deepEqual([...tree({ host: "qtwebengine" }).get("File").children.keys()], ["quit"]);
  const file = changes => tree(changes).get("File").children;
  assert.equal(file().get("import recording").reason, "Library is busy.");
  const reason = changes => file(changes).get("export selection").reason;
  const selection = { actionable: true, hidden: 0 };
  assert.equal(reason({ selection: { ...selection, hidden: 1 }, prerequisites: { selected: true } }),
    "Select a visible row first.");
  assert.equal(reason({ selection, prerequisites: {} }), "Save the recording first.");
  assert.equal(reason({ selection }), null);
  assert.equal(tree({ context: "document" }).get("Edit").children.get("find").reason,
    "Move focus to the command area.");
});

async function mount(harness) {
  const registry = await CCMenus.load(harness.fetch, window.catalog);
  window.events = [];
  window.requests = {rename: {row: 4}};
  window.snapshot = { ...window.initial, registry };
  window.menus = WorkspaceRoutes.mountComponent(CCMenus, document.querySelector("nav"), {
    ...snapshot,
    request: command => requests[command.id] || {},
    inputHint: id => id === "rename" && !requests.rename ? "Choose a recording first." : null,
    emit: (name, detail) => events.push({ name, detail }),
  });
  document.querySelector("main").focus();
}

test("offline F10, nested navigation, focus, revisions and overflow", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const source = name => fs.readFileSync(path.join(kit, name), "utf8");
  const html = `<!doctype html><meta charset="utf-8"><style>
    ${source("tokens.css")}${source("menus.css")}
    body { margin:0 }
    header, main { padding:var(--ws-control-inset); display:flex; gap:var(--ws-gap-sm);
      align-items:center; flex-wrap:wrap }
    header { background:var(--ws-header); font-size:var(--ws-control-size) }
    #stop-all { margin-inline-start:auto }
    main { justify-content:end }
    </style><body data-workspace><nav></nav>
    <header>Library · Offline replay<button class="ws-danger" id="stop-all">STOP ALL</button></header>
    <main tabindex="0">Recording 04 <span class="ws-secondary">No rows selected</span></main>
    <script>window.catalog=${JSON.stringify(catalog)};window.initial=${JSON.stringify(context)}</script>
    ${["routes", "registry", "menus"].map(name => "<script>" + source(name + ".js") + "</script>").join("")}`;
  const viewport = { width: 760, height: 320 };
  const proof = await withOfflinePage(browser, { viewport }, { html, fixtures, mount }, async page => {
    const press = key => page.keyboard.press(key);
    const active = () => page.evaluate(() => document.activeElement.firstChild.textContent);
    const panel = page.getByRole("menu");
    async function checkLayout() {
      assert.deepEqual(await page.evaluate(() => {
        const outside = el => {
          const rect = el.getBoundingClientRect();
          return rect.left < 0 || rect.right > innerWidth || rect.top < 0 || rect.bottom > innerHeight;
        };
        const popup = document.querySelector('[role="menu"]');
        const focused = document.activeElement;
        const stop = document.getElementById("stop-all").getBoundingClientRect();
        return [
          document.documentElement.scrollWidth > innerWidth, document.documentElement.scrollHeight > innerHeight,
          outside(popup), popup.scrollWidth > popup.clientWidth, outside(focused),
          !focused.matches(":focus-visible"), popup.getBoundingClientRect().top < stop.bottom,
          [...popup.children].some(item => item.scrollWidth > item.clientWidth),
        ];
      }), Array(8).fill(false));
    }
    await press("F10");
    assert.equal(await active(), "File");
    assert.equal(await page.locator('nav [tabindex="0"]').count(), 1);
    await press("ArrowDown");
    assert.equal(await active(), "Open recording");
    await press("ArrowDown");
    await press("ArrowRight");
    assert.equal(await active(), "Recording 04");
    await press("ArrowLeft");
    assert.equal(await active(), "Recent");
    await press("ArrowDown");
    assert.match(await panel.innerText(), /WRITES/);
    await checkLayout();
    const png = await page.screenshot();
    await press("ArrowDown");
    assert.equal(await page.locator(":focus").getAttribute("aria-description"), "Select a visible row first.");
    await press("Enter");
    assert.deepEqual(await page.evaluate(() => events), []);
    await press("Escape");
    assert.equal(await page.evaluate(() => document.activeElement.tagName), "MAIN");
    assert.deepEqual(await page.evaluate(() => events.pop()),
      { name: "dismiss", detail: { documentId: "recording", revision: 4 } });
    await press("F10");
    await press("ArrowLeft");
    await press("Enter");
    assert.equal(await active(), "User guide");
    assert.equal(await panel.locator("b").count(), 0);
    await press("ArrowLeft");
    await press("ArrowRight");
    await press("Enter");
    assert.equal(await active(), "Rename recording");
    assert.match(await panel.innerText(), /WRITES · ADMIN · lab-only/);
    await page.evaluate(() => { delete requests.rename; });
    await press("Enter");
    assert.deepEqual(await page.evaluate(() => events), []);
    assert.equal(await page.locator(":focus").getAttribute("aria-description"), "Choose a recording first.");
    assert.match(await panel.innerText(), /Choose a recording first\./);
    await page.evaluate(() => { requests.rename = {row: 4}; });
    await press("ArrowLeft");
    await press("ArrowRight");
    await press("Enter");
    assert.deepEqual(await page.evaluate(() => events), [{ name: "invoke", detail: {
      documentId: "recording", revision: 4, id: "rename", registryRevision: "r1", request: { row: 4 },
    } }]);
    await page.setViewportSize({ width: 320, height: 224 });
    await page.evaluate(() => {
      document.body.dataset.density = "touch";
      document.body.dataset.theme = "light";
    });
    await press("F10");
    await press("End");
    await press("ArrowUp");
    assert.equal(await active(), "<b>Shortcuts</b>");
    await checkLayout();
    await press("ArrowRight");
    await press("End");
    assert.equal(await active(), "Close document");
    await checkLayout();
    assert.deepEqual(await page.evaluate(() => {
      const old = document.activeElement;
      const results = [menus.update(snapshot), menus.update({ ...snapshot, revision: 5, registry: null })];
      old.click();
      return [...results, events.filter(event => event.name === "invoke").length];
    }), [false, true, 1]);
    await press("F10");
    await press("Enter");
    assert.match(await panel.innerText(), /Reconnect/);
    await page.click("#stop-all");
    assert.equal(await panel.count(), 0);
    await page.evaluate(() => menus.destroy());
    assert.equal(await page.locator("nav button").count(), 0);
    return png;
  });
  const file = process.env.MENUS_PROOF;
  if (file) {
    if (fs.existsSync(file)) assert.ok(proof.equals(fs.readFileSync(file)));
    else fs.writeFileSync(file, proof, { flag: "wx" });
  }
});
