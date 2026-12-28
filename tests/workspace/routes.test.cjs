"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const manifest = require("../../src/ui/web/workspace/kit/routes.json");
const {createRouter, bindHistory, mountComponent, registerExtension} =
  require("../../src/ui/web/workspace/kit/routes.js");

const home = "/work/devices/inventory";

test("pageEvent knows the event types emitted by pages and shared controls", () => {
  const root = path.resolve(__dirname, "../../src/ui/web/workspace");
  const routes = fs.readFileSync(path.join(root, "kit/routes.js"), "utf8");
  const handler = routes.slice(routes.indexOf("function pageEvent("), routes.indexOf("function rowIndex("));
  const known = new Set(Array.from(handler.matchAll(/case ["']([^"']+)["']:/g), match => match[1]));
  const emitted = new Set();
  for (const dir of ["pages", "kit"]) {
    const base = path.join(root, dir);
    for (const name of fs.readdirSync(base, {recursive: true})) {
      if (!name.endsWith(".js")) continue;
      const source = fs.readFileSync(path.join(base, name), "utf8");
      // Includes frozen objects and the run bar's named cancel event.
      for (const [statement] of source.matchAll(/\b(?:(?:emit|onEvent)(?:\?\.)?\s*\(|const event\s*=)[^;]+/g)) {
        for (const [, type] of statement.matchAll(/\btype\s*:\s*["']([^"']+)["']/g)) emitted.add(type);
      }
      if (dir === "pages" || name === "tree-split.js") {
        for (const [, type] of source.matchAll(/\b(?:emit|onEvent)(?:\?\.)?\s*\(\s*["']([^"']+)["']/g)) {
          emitted.add(type);
        }
      }
      // Inventory, the grid and the tree construct the object in a local helper.
      if (/\bemit\(\{\s*type,/.test(source)) {
        for (const [, arg] of source.matchAll(/\b(?:send|event|notify)\(([^,)\n]+)/g)) {
          for (const [, type] of arg.matchAll(/["']([^"']+)["']/g)) emitted.add(type);
        }
      }
    }
  }
  for (const type of ["volume", "resize", "windowNotice", "submit", "cancel", "connectionError", "sort"]) {
    assert.ok(emitted.has(type), "missed emitter for " + type);
  }
  assert.deepEqual([...emitted].filter(type => !known.has(type)).sort(), []);
});

test("a late extension failure cannot replace a newer revision or a closed pane", async () => {
  const modules = [{slug: "inventory", page: "inventory", panels: [{name: "summary", title: "Summary"}]}];
  const router = createRouter({...manifest, modules});
  const root = {};
  const dock = {addExtension: () => ({root, remove() { root.textContent = ""; }})};
  const component = {version: 1, mount: () => ({update() {}, destroy() {}})};
  registerExtension("inventory", "summary", node => ({
    update({revision}) {
      if (revision % 2) return Promise.reject(new Error("late"));
      node.textContent = String(revision);
    },
    unmount() {}
  }));
  const context = {documentId: "devices", revision: 0};
  const page = await router.mountPage("inventory", component, {}, context, dock);
  page.update({...context, revision: 1});
  page.update({...context, revision: 2});
  await Promise.resolve();
  assert.equal(root.textContent, "2");
  page.update({...context, revision: 3});
  page.destroy();
  await Promise.resolve();
  assert.equal(root.textContent, "");
});

test("a page owns listed scripts and only the kit mounts declared panels", async () => {
  const calls = [];
  const panels = [{name: "bad", title: "Broken"}, {name: "stats", title: "Statistics"}];
  const paths = ["bad", "legacy", "stats"].map(name => "pages/devices/health/" + name + ".js");
  const modules = [{slug: "health", page: "inventory", extensions: paths, panels}];
  const router = createRouter({...manifest, modules});
  const loaded = [];
  const root = {ownerDocument: {
    scripts: [], createElement: () => ({}),
    head: {append(script) { loaded.push(script.src); script.onload(); }}
  }};
  const regions = {};
  const dock = {addExtension(key, title) {
    regions[title] = {};
    return {root: regions[title], remove() { delete regions[title]; }};
  }};
  const context = {documentId: "health-2", revision: 4, device: "sample"};
  const legacy = () => calls.push("legacy");
  registerExtension("health", "legacy", legacy);
  registerExtension("health", "bad", node => {
    node.textContent = "partial";
    throw new Error("private detail");
  });
  registerExtension("health", "stats", (node, initial) => {
    calls.push("stats");
    assert.deepEqual(initial, context);
    assert.equal(node, regions.Statistics);
    assert.ok(Object.isFrozen(initial));
    return {
      update(next) { calls.push(next.revision); },
      unmount() { calls.push("unmount"); }
    };
  });
  assert.throws(() => registerExtension("health", "stats", legacy), /duplicate/);
  const component = {version: 1, mount() {
    calls.push("page");
    legacy();
    let ready = 4;
    return {
      get ready() { return ready; },
      async update(next) { ready = next.revision; return "updated"; },
      destroy() { calls.push("destroy"); }
    };
  }};
  const page = await router.mountPage("health", component, root, context, dock);
  assert.deepEqual(calls, ["page", "legacy", "stats"]);
  assert.equal(regions.Broken.textContent, "Extension failed. Reopen the page to try again.");
  for (const next of [context, {...context, revision: 2}, {...context, revision: 4.5},
    {documentId: "other", revision: 9}]) assert.equal(page.update(next), false);
  assert.equal(await page.update({...context, revision: 5}), "updated");
  assert.equal(page.ready, 5);
  page.destroy();
  page.destroy();
  assert.equal(page.update({...context, revision: 6}), false);
  assert.deepEqual(regions, {});
  assert.deepEqual(calls, ["page", "legacy", "stats", 5, "unmount", "destroy"]);
  (await router.mountPage("health", component, root, context, dock)).destroy();
  assert.deepEqual(loaded, paths.map(path => "/work/assets/" + path));
});
const options = {
  resolvePort: port => port === "demo" ? "D" : null,
  authorize: (slug, refs) => Object.entries(refs).every(([key, value]) =>
    key === "pane" || {device: "D", run: "R", file: "F", filter: "Q"}[key] === value)
};
const router = createRouter(manifest, options);

const previewPages = [
  ["scan/targets", "hunt", "hunt-targets", "xcomm-pool"],
  ["scan/sensing", "ruview", "hunt-sense"],
  ["analyze/followers", "hunt", "hunt-tail"],
  ["analyze/graph", "hunt", "hunt-graph"],
  ["analyze/recovery", "crack"],
  ["operate/macros", "operate", "operate-macros"],
  ["operate/rules", "device", "xcomm-rules"],
  ["operate/survey", "scanners", "scanners-plan"],
  ["reports/history", "device", "xcomm-hist", "xcomm-stream"],
  ["reports/incidents", "hunt", "hunt-incidents"]
];
const legacyPages = Object.fromEntries(previewPages.map(([path, view]) => [path.split("/")[1], view]));
const preview = createRouter(manifest, {...options, legacyPages});
const legacy = "/reform?workspace=legacy#";

for (const [path, view, ...keys] of previewPages) {
  for (const key of keys) {
    test(key + " keeps its tab in the older view", () => {
      for (const address of ["/#subtab-" + key, "/reform#" + key]) {
        const route = preview.resolve(address);
        assert.equal(route.href, "/work/" + path);
        assert.equal(route.fallback, legacy + "subtab-" + key);
      }
    });
  }
  const destination = keys.length && view !== "ruview" ? "subtab-" + keys[0] : view;
  test(path + " without a tab opens " + destination, () => {
    assert.equal(preview.resolve("/work/" + path).fallback, legacy + destination);
  });
}

test("a saved tab for this page survives the handoff", () => {
  assert.equal(preview.resolve("/work/scan/targets", "hunt-targets").fallback, legacy + "subtab-hunt-targets");
  assert.equal(preview.resolve("/work/scan/targets", "xcomm-pool").fallback, legacy + "subtab-xcomm-pool");
  assert.equal(preview.resolve("/work/scan/targets", "hunt-tail").fallback, legacy + "subtab-hunt-targets");
});

for (const [path, pane] of [["scan/targets", "actions"], ["analyze/recovery", "records"]]) {
  test(path + " offers its older view without redirecting an unbuilt pane", () => {
    const address = "/work/" + path;
    const route = preview.resolve(address + "?pane=" + pane);
    assert.equal(route.fallback, undefined);
    assert.equal(route.unbuilt, preview.resolve(address).fallback);
  });
}

for (const [path, anchor] of [
  ["/work/capture/drive?pane=inputs", "subtab-drive-sources"],
  [home + "?pane=alerts", "subtab-alerts-feed"],
  [home + "?pane=terminal", "terminal"]
]) {
  test(path + " opens its matching tab or dock view", () => {
    const older = createRouter(manifest, {...options, legacyPages: {drive: "drive", inventory: "device"}});
    assert.equal(older.resolve(path).fallback, legacy + anchor);
  });
}

test("an ambiguous pane needs an explicit tab", () => {
  const subtabs = {...manifest.subtabs, "other-sources": "drive/inputs"};
  const older = createRouter({...manifest, subtabs}, {...options, legacyPages: {drive: "drive"}});
  const path = "/work/capture/drive?pane=inputs";
  assert.equal(older.resolve(path).unbuilt, legacy + "drive");
  assert.equal(older.resolve(path, "drive-sources").fallback, legacy + "subtab-drive-sources");
});

test("version one has a unique, round-trippable path per page", () => {
  assert.equal(manifest.version, 1);
  assert.deepEqual(manifest.stages.map(s => s.id),
    ["devices", "scan", "capture", "analyze", "operate", "reports", "settings"]);
  const slugs = new Set();
  for (const stage of manifest.stages) {
    for (const page of stage.pages) {
      const path = "/work/" + stage.id + "/" + page.slug;
      assert.equal(router.resolve(path).href, path);
      slugs.add(page.slug);
      for (const pane of Object.keys(page.panes || {})) {
        assert.equal(router.resolve(path + "?pane=" + pane).refs.pane, pane);
      }
    }
  }
  assert.equal(slugs.size, 50);
  assert.throws(() => createRouter({...manifest, version: 2}, options));
  const duplicate = structuredClone(manifest);
  duplicate.stages[1].pages.push(duplicate.stages[0].pages[0]);
  assert.throws(() => createRouter(duplicate, options));
});

test("old addresses resolve opaque devices and keep the restricted page separate", () => {
  for (const [from, to] of Object.entries({
    "/": home, "/reform": home, "/devices": home, "/flash": "/work/devices/firmware",
    "/nodes": "/work/devices/nodes", "/targets": "/work/scan/targets",
    "/terminal/demo": home + "?device=D&pane=terminal",
    "/device/demo": "/work/devices/remote?device=D", "/remote": "/remote"
  })) assert.equal(router.resolve(from).href, to);
  assert.equal(router.resolve("/terminal/demo").dock, "terminal");
  assert.equal(router.resolve("/remote").external, true);
  const restricted = createRouter(manifest, {...options, authorize: slug => slug !== "remote"});
  assert.throws(() => restricted.resolve("/device/demo"));
});

test("legacy anchors, nested tabs and unknown fragments", () => {
  for (const [id, slug] of Object.entries({
    device: "inventory", hunt: "ble", operate: "console", crack: "recovery", recon: "hosts",
    ruview: "sensing", drive: "drive", scanners: "scanner-nodes", radio: "receivers",
    lora: "lora-packets", alerts: "inventory", map: "map", "offline-data": "offline",
    terminal: "inventory", settings: "preferences"
  })) assert.equal(router.resolve("/reform#" + id).slug, slug);
  assert.equal(router.resolve("/#alerts").dock, "alerts");
  assert.equal(router.resolve("/#device/fw").slug, "firmware");
  assert.equal(router.resolve("/#drive:sources").refs.pane, "inputs");
  assert.equal(router.resolve("/#subtab-xcomm-rules").slug, "rules");
  assert.equal(router.resolve("/#subtab-xcomm-stream").slug, "history");
  assert.equal(Object.keys(manifest.subtabs).length, 45);
  for (const key of Object.keys(manifest.subtabs)) {
    assert.equal(router.resolve("/#subtab-" + key).subtab, key);
  }
  for (const hash of ["unknown", "hunt/bad", "__proto__", "constructor"]) {
    const route = router.resolve("/#" + hash);
    assert.equal(route.href, home);
    assert.ok(route.notice && !route.notice.includes(hash));
  }
});

test("untrusted location, duplicate fields, unresolved and unauthorized references fail closed", () => {
  for (const url of [
    "//outside", "https://outside/", "/work/scan/inventory", "/work/devices/missing",
    "/work/scan/../devices/inventory", "/terminal/unknown", "/device/%2Ftmp",
    home + "?file=..%2Fprivate", home + "?run=missing", home + "?device=D&device=D",
    home + "?filter=", home + "?pane=jobs", home + "?action=start", "/device/demo?device=D"
  ]) assert.throws(() => router.resolve(url), /^Error: Location unavailable$/);
  assert.throws(() => createRouter(manifest, {}).resolve(home + "?file=F"));
  const url = home + "?device=D&run=R&file=F&filter=Q&pane=health";
  const route = router.resolve(url);
  assert.equal(route.href, url);
  assert.ok(Object.isFrozen(route.refs) && Object.isFrozen(route));
});

function browser(url) {
  const host = new EventTarget();
  const entries = [{url, state: null}];
  let at = 0;
  host.full = [];
  host.location = {
    get href() { return "https://local.invalid" + entries[at].url; },
    assign(href) { host.full.push(href); }
  };
  host.history = {
    get state() { return entries[at].state; },
    get length() { return entries.length; },
    pushState(state, _, url) { entries.splice(++at, entries.length, {url, state}); },
    replaceState(state, _, url) { entries[at] = {url, state}; },
    go(delta) { at += delta; host.dispatchEvent(new Event("popstate")); }
  };
  return host;
}

test("selection replaces, Back and Forward restore only authorized locations", () => {
  const host = browser("/reform#subtab-map-flock");
  const shown = [];
  const nav = bindHistory(host, router, route => shown.push(route));
  assert.equal(host.location.href, "https://local.invalid/work/analyze/map");
  nav.navigate("/targets");
  nav.select("/work/scan/targets?device=D");
  assert.equal(host.history.length, 2);
  assert.throws(() => nav.navigate(home + "?file=secret"));
  assert.equal(host.history.length, 2);
  host.history.go(-1);
  assert.equal(shown.at(-1).subtab, "map-flock");
  host.history.go(1);
  assert.equal(shown.at(-1).refs.device, "D");
  assert.equal(host.history.length, 2);
  nav.destroy();
  host.history.go(-1);
  assert.equal(shown.length, 5);
});

test("full-page legacy handoff consumes the return on Back without another handoff", () => {
  const host = browser(home + "?run=R");
  const shown = [];
  const partial = createRouter(manifest, {...options, available: ["inventory"]});
  const nav = bindHistory(host, partial, route => shown.push(route));
  nav.navigate("/reform#hunt");
  assert.deepEqual(host.full, ["/reform?workspace=legacy#hunt"]);
  assert.equal(host.history.state.workspaceReturn, home + "?run=R");
  assert.equal(shown.length, 1);
  nav.destroy();
  const restored = bindHistory(host, partial, route => shown.push(route));
  assert.equal(shown.at(-1).href, home + "?run=R");
  assert.equal(host.history.state.workspaceReturn, undefined);
  assert.equal(host.full.length, 1);
  restored.navigate("/remote");
  assert.equal(host.full.at(-1), "/remote");
  const direct = browser("/reform#drive");
  bindHistory(direct, partial, () => assert.fail("unmoved page mounted"));
  assert.equal(direct.history.state.workspaceReturn, home);
  assert.deepEqual(direct.full, ["/reform?workspace=legacy#drive"]);
});

test("Back discards a revoked reference and never falls through to a legacy view", () => {
  const host = browser(home + "?file=F");
  let access = true;
  const scoped = createRouter(manifest, {authorize: (_, refs) => !refs.file || access});
  const shown = [];
  const nav = bindHistory(host, scoped, route => shown.push(route));
  nav.navigate("/targets");
  access = false;
  host.history.go(-1);
  assert.equal(shown.at(-1).href, home);
  assert.ok(shown.at(-1).notice);
  assert.equal(host.location.href, "https://local.invalid" + home);
  assert.deepEqual(host.full, []);
});

test("catalog drives pane availability and a cached return is consumed once", () => {
  const catalog = {...manifest, modules: [{slug: "inventory"}, {slug: "drive"}]};
  const partial = createRouter(catalog, options);
  const host = browser(home);
  const shown = [];
  const nav = bindHistory(host, partial, route => shown.push(route));
  nav.navigate("/#drive/sources");
  assert.deepEqual(host.full, ["/reform?workspace=legacy#subtab-drive-sources"]);
  const event = Object.assign(new Event("pageshow"), {persisted: true});
  host.dispatchEvent(event);
  host.dispatchEvent(event);
  assert.equal(shown.length, 2);
  assert.equal(host.history.state.workspaceReturn, undefined);
});

test("versioned component contract rejects incomplete implementations", () => {
  assert.deepEqual(manifest.component.mount, ["root", "context"]);
  assert.deepEqual(manifest.component.event, ["documentId", "revision"]);
  assert.ok(manifest.signatures.frame.events.includes("deviceChanged"));
  assert.ok(manifest.signatures.grid.inputs.includes("cursor"));
  assert.ok(manifest.signatures["run-bar"].events.includes("requestChanged"));
  const life = {update() {}, destroy() {}};
  const root = {};
  const context = {documentId: "doc", revision: 1};
  const component = {version: 1, mount(node, ctx) {
    assert.equal(node, root);
    assert.equal(ctx.documentId, "doc");
    return life;
  }};
  assert.equal(mountComponent(component, root, context), life);
  for (const bad of [{}, {...component, version: 2}, {version: 1, mount: () => ({})}]) {
    assert.throws(() => mountComponent(bad, root, context));
  }
});

test("wire panels use the document without mounting a specimen or requiring a dock", async () => {
  const calls = [];
  const modules = ["startup", "health", "hosts"].map(slug => ({
    slug, page: slug === "startup" ? null : slug, panels: [{name: "wire-test", title: slug}]
  }));
  const router = createRouter({...manifest, modules});
  const doc = {createElement: () => ({ownerDocument: doc, append() {}, remove() {}})};
  for (const {slug} of modules) {
    registerExtension(slug, "wire-test", (node, {invoke}) => {
      invoke("filter", {expression: slug});
      return {update(next) { calls.push(next.revision); }, unmount() { calls.push("closed"); }};
    });
    const context = {documentId: slug, revision: 1, invoke(id, data) { calls.push(data.expression); }};
    const view = await router.mountPage(slug, null, doc.createElement(), context);
    view.update({...context, revision: 2});
    view.destroy();
    view.destroy();
  }
  assert.deepEqual(calls, ["startup", 2, "closed", "health", 2, "closed", "hosts", 2, "closed"]);
});
