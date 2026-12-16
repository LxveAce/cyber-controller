"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {readFile, writeFile} = require("node:fs/promises");
const {withOfflinePage} = require("./headless.cjs");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const manifest = require(path.join(kit, "documents.json"));
const routes = require(path.join(kit, "routes.json"));
const {createRouter} = require(path.join(kit, "routes.js"));
const {createRegistry} = require(path.join(kit, "registry.js"));
const {createDocuments} = require(path.join(kit, manifest.script));

const home = "/work/devices/inventory";
const hosts = "/work/scan/hosts";
const packets = "/work/analyze/packets?file=04";

function browser(address = home) {
  const host = new EventTarget();
  const entries = [{address}];
  let index = 0;
  host.visits = [];
  host.location = {
    get href() { return "https://local.invalid" + entries[index].address; },
    assign(url) { host.visits.push(url); }
  };
  host.history = {
    get state() { return entries[index].state; },
    get length() { return entries.length; },
    pushState(state, _, address) {
      entries.splice(++index, entries.length, {state: structuredClone(state), address});
    },
    replaceState(state, _, address) {
      entries[index] = {state: structuredClone(state), address};
    },
    go(offset) {
      index += offset;
      host.dispatchEvent(new Event("popstate"));
    }
  };
  return host;
}

function setup(host = browser()) {
  const events = [];
  const allowed = new Set(["04", "05", "sample", "health"]);
  const router = createRouter(routes, {
    available: ["inventory", "hosts", "packets", "broadcast", "health"],
    authorize: (_, refs) => Object.values(refs).every(ref => allowed.has(ref))
  });
  const api = createDocuments({host, router, documentId: "first", revision: 1,
    emit: event => events.push(event)});
  return {api, host, events, allowed};
}

test("navigation reuses a canonical location, duplicate and reorder retain independent selections", () => {
  const {api, host, events} = setup();
  assert.ok(api.navigate(hosts));
  assert.equal(api.navigate("/#recon"), false);
  const original = api.snapshot().active;
  api.navigate(home);
  api.navigate(hosts);
  assert.equal(api.snapshot().active, original);
  api.duplicate();
  const copy = events.at(-1);
  assert.notEqual(copy.documentId, original);
  const count = host.history.length;
  assert.ok(api.select(hosts + "?filter=sample", copy));
  assert.equal(api.select(hosts, copy), false);
  assert.equal(api.select(home, events.at(-1)), false);
  assert.equal(host.history.length, count);
  assert.ok(api.reorder(copy.documentId, 0));
  assert.equal(api.reorder(original, -1), false);
  const before = api.snapshot();
  assert.deepEqual(before.documentIds, [copy.documentId, "first", original]);
  assert.ok(Object.isFrozen(before) && Object.isFrozen(before.documents) && Object.isFrozen(before.documents[0]));
  assert.equal(host.history.length, count);
  host.history.go(-1);
  assert.equal(api.snapshot().active, original);
  assert.equal(api.snapshot().route.href, hosts);
  host.history.go(1);
  assert.equal(api.snapshot().active, copy.documentId);
  assert.equal(api.snapshot().route.refs.filter, "sample");
  assert.deepEqual(api.snapshot().documentIds, before.documentIds);
  api.close();
  assert.equal(events.at(-1).type, "close");
  assert.equal(events.at(-1).documentId, copy.documentId);
  assert.equal(api.snapshot().active, "first");
  api.close(original);
  api.close();
  assert.equal(api.snapshot().route.href, home);
  assert.equal(api.snapshot().documents.length, 1);
});

test("a fresh workspace consumes the old view return once and restores the exact duplicate", () => {
  const {api, host} = setup();
  api.navigate(packets);
  api.duplicate();
  api.reorder(api.snapshot().active, 0);
  const before = api.snapshot();
  api.navigate("/reform#hunt");
  assert.deepEqual(host.visits, ["/reform?workspace=legacy#hunt"]);
  assert.equal(host.history.state.workspaceReturn, packets);
  assert.equal(api.snapshot().active, before.active);
  api.destroy();
  const {api: restored, events} = setup(host);
  assert.equal(host.history.state.workspaceReturn, undefined);
  assert.equal(restored.snapshot().active, before.active);
  assert.deepEqual(restored.snapshot().documents, before.documents);
  assert.deepEqual(restored.snapshot().documents.map(item => item.number), [2, 1, 1]);
  assert.equal(restored.snapshot().route.href, packets);
  assert.deepEqual(events.map(event => event.type), ["activate"]);
  restored.navigate("/remote");
  assert.deepEqual(host.visits, ["/reform?workspace=legacy#hunt", "/remote"]);
});

test("cached return preserves a child section, rejects a forged return and never redirects twice", () => {
  const {api, host, events} = setup(browser("/reform#device-dash"));
  const resume = () => host.dispatchEvent(Object.assign(new Event("pageshow"), {persisted: true}));
  api.navigate("/#drive");
  resume();
  assert.equal(api.snapshot().route.subtab, "device-dash");
  assert.equal(host.history.state.workspaceReturn, undefined);
  const count = events.length;
  resume();
  assert.equal(events.length, count);
  host.history.replaceState({workspaceReturn: "/elsewhere"}, "", "/#drive");
  resume();
  assert.deepEqual(host.visits, ["/reform?workspace=legacy#drive"]);
  assert.equal(api.snapshot().route.href, home);
  assert.ok(api.snapshot().route.notice);
  api.destroy();
  host.history.go(0);
  assert.equal(events.length, count + 1);
  assert.equal(api.navigate(hosts), false);
});

test("direct fallback, invalid addresses and revoked references cannot restore commands or paths", () => {
  const {host, api, allowed} = setup(browser("/#hunt"));
  assert.equal(host.history.state.workspaceReturn, home);
  host.history.go(0);
  assert.equal(api.snapshot().route.href, home);
  for (const address of ["//outside", "/work/scan/unknown", home + "?action=start", packets + "%2Fname"]) {
    assert.equal(api.navigate(address), false);
  }
  api.navigate(packets);
  const id = api.snapshot().active;
  api.navigate(hosts);
  allowed.delete("04");
  assert.equal(api.activate(id), false);
  host.history.go(-1);
  assert.equal(api.snapshot().route.href, home);
  assert.ok(api.snapshot().documents.every(item => !item.href.includes("file=")));
  assert.deepEqual(host.visits, ["/reform?workspace=legacy#hunt"]);
});

test("snapshot updates require fresh revisions, authorized routes and unique document IDs", () => {
  const {api, host} = setup();
  const initial = api.snapshot();
  const next = {...initial, revision: 2, documents: [{documentId: "first", href: packets, command: "ignored"}],
    pageType: "packets"};
  assert.equal(api.update(initial), false);
  assert.equal(api.update({...next, documentId: "other"}), false);
  assert.equal(api.update({...next, active: "missing"}), false);
  assert.equal(api.update({...next, documents: [...next.documents, ...next.documents]}), false);
  assert.equal(api.update({...next, documents: [{documentId: "first", href: packets + "6"}]}), false);
  assert.ok(api.update(next));
  assert.equal(api.snapshot().pageType, "packets");
  assert.equal(api.snapshot().route.refs.file, "04");
  assert.equal(Object.hasOwn(host.history.state.documents[0], "command"), false);
  assert.equal(host.history.length, 1);
});

test("the registered detach slot explains why it is unavailable on a single window", () => {
  assert.deepEqual(manifest.inputs, routes.signatures.documents.inputs);
  const registry = createRegistry({commands: manifest.commands, version: 1, revision: "sample", disabled: {}},
    {pages: ["inventory"], handlers: ["documents.detach"], roles: ["operator", "viewer"],
      contexts: [], capabilities: ["detach"]});
  for (const host of ["browser", "webview", "qtwebengine"]) {
    assert.equal(registry.reason("detach", {host, role: "viewer", capabilities: {}}),
      "Detach requires a second window.");
  }
});

if (process.env.DOCUMENTS_PROOF) test("offline tabs keep keyboard focus and clip overflow to the strip", async t => {
  const {chromium} = require("playwright-core");
  const chrome = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => chrome.close());
  const fixture = {
    html: `<!doctype html><style>body{margin:0}</style><body data-workspace>
      <main></main><input aria-label="Filter"><div role="textbox" tabindex="0"></div></body>`,
    fixtures: {}, mount() {}
  };
  let proof;
  for (const options of [
    {viewport: {width: 1024, height: 144}, colorScheme: "light"},
    {viewport: {width: 640, height: 144}, colorScheme: "dark"},
    {viewport: {width: 320, height: 144}, forcedColors: "active", reducedMotion: "reduce"},
    {viewport: {width: 320, height: 144}, deviceScaleFactor: 2, reducedMotion: "reduce"}
  ]) {
    await withOfflinePage(chrome, options, fixture, async page => {
      for (const sheet of ["tokens.css", manifest.style]) await page.addStyleTag({path: path.join(kit, sheet)});
      for (const script of ["routes.js", manifest.script]) await page.addScriptTag({path: path.join(kit, script)});
      await page.addScriptTag({content: browser.toString()});
      await page.evaluate(({routes, home, packets, hosts}) => {
        document.body.dataset.theme = matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
        if (devicePixelRatio === 2) document.body.dataset.density = "touch";
        const router = WorkspaceRoutes.createRouter(routes, {
          available: ["inventory", "hosts", "packets", "broadcast"],
          authorize: (_, refs) => !refs.file || /^\d+$/.test(refs.file)
        });
        window.tabs = WorkspaceRoutes.mountComponent(CCDocuments, document.querySelector("main"), {
          host: browser(home), router, manifest: routes, documentId: "first", revision: 1
        });
        tabs.navigate(hosts);
        tabs.navigate(packets);
        tabs.navigate("/work/operate/broadcast");
        tabs.navigate(packets);
      }, {routes, home, packets, hosts});
      const press = key => page.keyboard.press(key);
      const selected = page.locator('[role="tab"][aria-selected="true"]');
      if (options.colorScheme) {
        assert.equal(await selected.evaluate(node => getComputedStyle(node).colorScheme), options.colorScheme);
      }
      const menu = page.getByRole("combobox");
      const list = page.getByRole("tablist");
      const check = async () => {
        assert.equal(await page.locator('[role="tab"][tabindex="0"]').count(), 1);
        assert.ok(await selected.evaluate(tab => {
          const box = tab.getBoundingClientRect();
          const strip = tab.parentNode.getBoundingClientRect();
          const style = getComputedStyle(tab);
          return document.activeElement === tab && tab.matches(":focus-visible") &&
            style.outlineStyle !== "none" && box.left >= strip.left - 1 && box.right <= strip.right + 1 &&
            box.height === parseFloat(style.getPropertyValue("--ws-tabs-height")) &&
            document.documentElement.scrollWidth <= innerWidth;
        }));
      };
      await press("Tab");
      await check();
      await press("Home");
      assert.equal(await selected.textContent(), "Inventory");
      await press("End");
      assert.equal(await selected.textContent(), "Broadcast");
      await press("Control+PageDown");
      assert.equal(await selected.textContent(), "Inventory");
      await press("Control+PageUp");
      await press("ArrowLeft");
      await press("Control+Shift+ArrowLeft");
      assert.equal(await page.getByRole("tab").nth(1).textContent(), "Packets · file 04");
      await press("Control+Shift+ArrowRight");
      await press("Tab");
      assert.ok(await menu.evaluate(node => node === document.activeElement));
      await menu.selectOption("duplicate");
      assert.equal(await selected.textContent(), "Packets (2) · file 04");
      await press("ArrowRight");
      await press("ArrowLeft");
      await check();
      if (!proof) proof = await page.locator(".ws-documents").screenshot();
      await press("Delete");
      assert.equal(await selected.textContent(), "Broadcast");
      await menu.selectOption("left");
      await menu.selectOption("right");
      await menu.selectOption("tab:first");
      assert.equal(await selected.textContent(), "Inventory");
      if (options.viewport.width === 1024) {
        await page.getByRole("tab").first().dragTo(page.getByRole("tab").nth(2));
        assert.equal(await page.getByRole("tab").nth(2).textContent(), "Inventory");
      }
      await page.getByRole("button", {name: "Close"}).click();
      assert.equal(await page.getByRole("tab").count(), 3);
      await page.evaluate(() => {
        for (let n = 10; n < 24; n++) tabs.navigate("/work/analyze/packets?file=" + String(n).repeat(48));
      });
      assert.ok(await list.evaluate(node => node.scrollWidth > node.clientWidth));
      await press("Home");
      await check();
      await press("End");
      await check();
      assert.ok(await list.evaluate(node => node.scrollLeft > 0));
      await page.evaluate(() => tabs.navigate("/work/scan/hosts?file=unlisted"));
      assert.equal(await page.getByRole("status").textContent(), "Document unavailable. Choose another tab.");
      const id = await page.evaluate(() => tabs.snapshot().active);
      for (const field of await page.getByRole("textbox").all()) {
        await field.focus();
        await press("Control+PageUp");
        assert.equal(await page.evaluate(() => tabs.snapshot().active), id);
      }
      await page.evaluate(() => tabs.destroy());
      assert.equal(await list.count(), 0);
    });
  }
  const file = process.env.DOCUMENTS_PROOF;
  try {
    await writeFile(file, proof, {flag: "wx"});
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
    assert.ok(proof.equals(await readFile(file)), "Saved tab strip differs from the current rendering");
  }
});
