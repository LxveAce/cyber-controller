"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const frozen = require("./freeze.json");
const sample = require("./proof-review.json");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const routes = require(path.join(workspace, "kit/routes.json"));
const contract = require(path.join(workspace, "kit/contract.json"));

require("./proof-review.test.cjs");

test("contract 1 now adds self-declared extensions while retaining the page lifecycle", () => {
  assert.deepEqual(routes.extension, frozen.extension);
  const api = require(path.join(workspace, "kit/routes.js"));
  assert.equal(api.createRouter(routes).mountPage.length, frozen.extension.mountPage.length);
  const file = path.join(workspace, "kit", contract.guide.split("#")[0]);
  const guide = fs.readFileSync(file, "utf8").replaceAll("\r\n", "\n");
  assert.match(guide, /^## Extensions$/m);
  const example = JSON.parse(guide.match(/```json\n([^]+?)\n```/)[1]);
  assert.deepEqual(Object.keys(example), frozen.extension.manifest);
  let registered;
  vm.runInNewContext(guide.match(/```js\n([^]+?)\n```/)[1], {
    WorkspaceRoutes: {registerExtension(...args) { registered = args; }}
  });
  const [slug, name, mount] = registered;
  assert.equal(slug, example.extends);
  assert.equal(name, example.name);
  const root = {};
  const view = mount(root, {devices: [{connected: true}, {connected: false}]});
  assert.equal(root.textContent, "1 connected");
  view.update({devices: []});
  assert.equal(root.textContent, "0 connected");
  view.unmount();
  assert.equal(root.textContent, "");
});

test("contract 1 fixes the lifecycle, event identity and all ten kit signatures", () => {
  assert.equal(frozen.version, 1);
  assert.equal(routes.version, frozen.version);
  assert.deepEqual(routes.component, frozen.component);
  assert.deepEqual(routes.signatures, frozen.signatures);
  assert.deepEqual(contract.groups.map(group => group.id), Object.keys(frozen.signatures));
  assert.deepEqual(contract.commands, []);
  assert.deepEqual(Object.fromEntries(contract.groups.map(g => [g.id, g.keys])), frozen.keys);
  const proofs = sample.pages.map(({ stage, slug, component }) =>
    [`pages/${stage}/${slug}`, component]);
  assert.deepEqual(proofs, Object.entries(frozen.pages).map(([base, spec]) => [base, spec.global]));
});

function exportsOf(api) {
  return Object.fromEntries(Object.entries(api).map(([key, value]) => {
    if (key === "version" || value === null) return [key, value];
    if (typeof value === "function") return [key, `function(${value.length})`];
    if (key === "raw" || key === "preview") return [key, exportsOf(value)];
    return [key, Array.isArray(value) ? "array" : typeof value];
  }));
}

test("kit and proof pages expose the same pinned API in CommonJS and browser scripts", () => {
  const world = vm.createContext({ document: { body: { hasAttribute: () => false } } });
  const kit = Object.keys(frozen.kit);
  assert.deepEqual(routes.kit.filter(slug => kit.includes(slug)), kit);

  function check(base, spec) {
    const file = path.join(workspace, base);
    const manifest = require(file + ".json");
    const fields = ["version", "slug", "id", "page", "entry", "raw", "preview", "inputs",
      "events", "identity"];
    const declared = Object.fromEntries(
      Object.entries(manifest).filter(([key]) => fields.includes(key)));
    assert.deepEqual(declared, spec.manifest, base + " manifest");
    assert.deepEqual(exportsOf(require(file + ".js")), spec.exports, base + " exports");
    vm.runInContext(fs.readFileSync(file + ".js", "utf8"), world, { filename: base + ".js" });
    assert.ok(world[spec.global], spec.global);
    assert.deepEqual(exportsOf(world[spec.global]), spec.exports, spec.global);
  }

  for (const slug of kit) check("kit/" + slug, frozen.kit[slug]);
  for (const [base, spec] of Object.entries(frozen.pages)) check(base, spec);
});

test("the router rejects version drift before mounting and requires both lifecycle methods", () => {
  const { mountComponent } = require(path.join(workspace, "kit/routes.js"));
  const root = {};
  const context = { documentId: "example", revision: 0 };
  const instance = { update() {}, destroy() {} };
  const component = {
    version: frozen.version,
    mount(node, snapshot) {
      assert.equal(node, root);
      assert.deepEqual(snapshot, context);
      assert.ok(Object.isFrozen(snapshot));
      return instance;
    },
  };
  assert.equal(mountComponent(component, root, context), instance);
  for (const version of [undefined, "1", 0, 2]) {
    const invalid = { version, mount() { assert.fail("Incompatible component mounted"); } };
    assert.throws(() => mountComponent(invalid, root, context), TypeError);
  }
  for (const partial of [{ update() {} }, { destroy() {} }]) {
    const incomplete = { ...component, mount: () => partial };
    assert.throws(() => mountComponent(incomplete, root, context), TypeError);
  }
});

test("all installed descriptors pass the browser registry together", () => {
  const commands = [];
  const replacements = new Set();
  for (const file of fs.readdirSync(workspace, {recursive: true})) {
    if (!file.endsWith(".json") || !fs.existsSync(path.join(workspace, file.slice(0, -5) + ".js"))) continue;
    const manifest = JSON.parse(fs.readFileSync(path.join(workspace, file), "utf8"));
    commands.push(...(manifest.commands || []));
    for (const id of Object.keys(manifest.replaces || {})) replacements.add(id);
  }
  const catalog = {
    pages: [...routes.stages.flatMap(stage => stage.pages.map(page => page.slug)), "context", "palette"],
    roles: ["operator", "viewer"], contexts: commands.flatMap(c => c.context),
    handlers: commands.map(c => c.handler),
    capabilities: commands.flatMap(c => c.prerequisites.map(r => r.capability))
  };
  const api = require(path.join(workspace, "kit/registry.js"));
  const compose = commands => api.createRegistry({
    version: 1, revision: "installed", commands, disabled: {}
  }, catalog);
  const all = compose(commands.filter(item => !replacements.has(item.id)));
  compose(commands.filter(item => !item.prerequisites.some(r => r.capability === "fixture")));
  assert.ok(all.commands.some(c => c.id === "context.filter"));
  assert.ok(all.commands.some(c => c.prerequisites.some(r => r.capability === "fixture")));
  for (const file of fs.readdirSync(path.join(workspace, "handlers"))) {
    if (!file.endsWith(".json")) continue;
    const declaration = require(path.join(workspace, "handlers", file));
    for (const binding of declaration.bindings) {
      const options = frozen.extension.optionalBinding.filter(key => Object.hasOwn(binding, key));
      assert.deepEqual(Object.keys(binding).sort(), [...frozen.extension.binding, ...options].sort());
    }
  }
});
