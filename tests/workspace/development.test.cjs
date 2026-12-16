"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const kitFile = path.join(workspace, "kit/development.js");
const panelFile = path.join(workspace, "pages/settings/appearance/wire-development.js");
const { handoff } = require(kitFile);
const { explain, mount } = require(panelFile);

const POLICY = {gui: "workspace", build: "development", setBy: "build", served: true,
  changeable: true, switch: "CC_WORKSPACE", existing: "/reform?workspace=legacy"};

function place(address) {
  const url = new URL(address, "https://workspace.invalid");
  return {pathname: url.pathname, search: url.search, hash: url.hash};
}

function stored(value) {
  return () => ({getItem: key => (key === "cc.workspace" ? value : null)});
}

test("this browser's choice of the existing pages hands off only at the app's entry addresses", () => {
  assert.equal(handoff(place("/"), stored("legacy")), "/reform?workspace=legacy");
  assert.equal(handoff(place("/reform#hunt"), stored("legacy")), "/reform?workspace=legacy#hunt");
  // Safe return: every workspace page stays open, so the choice can be changed back.
  for (const address of ["/work/settings/appearance", "/work/devices/inventory", "/reform?x=1"]) {
    assert.equal(handoff(place(address), stored("legacy")), null, address);
  }
  for (const choice of ["new", "default", null, "Legacy"]) {
    assert.equal(handoff(place("/"), stored(choice)), null, String(choice));
  }
  const blocked = () => { throw new Error("Storage blocked"); };
  assert.equal(handoff(place("/"), blocked), null);
});

test("the kit script leaves before the workspace starts and stays put otherwise", () => {
  const source = fs.readFileSync(kitFile, "utf8");
  for (const [address, choice, expected] of [
    ["/", "legacy", "/reform?workspace=legacy"],
    ["/work/settings/appearance", "legacy", null],
    ["/", "new", null]
  ]) {
    const replaced = [];
    let removed = false;
    const location = {...place(address), replace: next => replaced.push(next)};
    const world = vm.createContext({
      location,
      localStorage: {getItem: () => choice},
      document: {getElementById: id => (id === "workspace-config" ? {remove() { removed = true; }} : null)}
    });
    vm.runInContext(source, world, {filename: "development.js"});
    assert.equal(typeof world.CCDevelopment.handoff, "function");
    assert.deepEqual(replaced, expected ? [expected] : [], address);
    assert.equal(removed, !!expected, address);
  }
});

test("the panel says what opens, why, and offers the one change it can make", () => {
  // Running the source and a packaged prerelease open the workspace and offer the rollback.
  for (const [build, words] of [["development", "This development build"],
    ["prerelease", "This prerelease"]]) {
    const opened = explain({...POLICY, build});
    assert.equal(opened.summary, words + " opens the workspace after sign-in.");
    assert.equal(opened.label, "Open the existing pages by default");
    assert.deepEqual(opened.request, {gui: "existing"});
    assert.equal(opened.blocked, "");
  }
  // A packaged final release keeps the existing pages.
  const release = explain({...POLICY, build: "release", gui: "existing", served: false,
    changeable: false});
  assert.equal(release.summary, "This release opens the existing pages after sign-in.");
  assert.equal(release.request, null);

  const rolled = explain({...POLICY, build: "prerelease", gui: "existing", setBy: "setting"});
  assert.equal(rolled.summary, "This computer opens the existing pages after sign-in, as chosen here.");
  assert.deepEqual(rolled.request, {gui: "workspace"});
  assert.equal(rolled.label, "Open the workspace by default");

  const switched = explain({...POLICY, gui: "existing", setBy: "environment", changeable: false});
  assert.equal(switched.summary, "CC_WORKSPACE=0 is set, so the app opens the existing pages.");
  assert.equal(switched.request, null);
  assert.match(switched.blocked, /Remove CC_WORKSPACE/);
  assert.equal(explain({...POLICY, build: "release", setBy: "environment", changeable: false})
    .summary, "CC_WORKSPACE=1 is set, so the app opens the workspace.");
  assert.equal(explain({...POLICY, setBy: "config", changeable: false}).summary,
    "The app's configuration opens the workspace.");
  assert.equal(explain({...POLICY, build: "prerelease", gui: "existing", setBy: "config",
    changeable: false}).summary, "The app's configuration opens the existing pages.");
  for (const broken of [{...POLICY, gui: "other"}, {...POLICY, setBy: "other"}]) {
    assert.throws(() => explain(broken), TypeError);
  }
});

class Element {
  constructor(tag) {
    Object.assign(this, {tag, children: [], attributes: {}, listeners: {}, textContent: "",
      className: "", disabled: false, title: "", href: ""});
  }
  append(child) {
    child.parent = this;
    this.children.push(child);
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(type, listener, {signal} = {}) {
    this.listeners[type] = listener;
    signal?.addEventListener("abort", () => delete this.listeners[type]);
  }
  remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); }
  find(tag) { return this.children.flatMap(child => [child, ...child.findAll()]).find(node => node.tag === tag); }
  findAll() { return this.children.flatMap(child => [child, ...child.findAll()]); }
}

function panel({policy = POLICY, role = "operator", answer = 200, written = true} = {}) {
  const fetched = [];
  const invoked = [];
  const host = new Element("div");
  host.ownerDocument = {
    createElement: tag => new Element(tag),
    defaultView: {
      fetch: async (url, options) => {
        fetched.push([url, options.credentials, options.cache]);
        return {ok: answer === 200, json: async () => policy};
      }
    }
  };
  const context = {
    role,
    requests: {},
    registry: {reason: (id, current) => (current.role === "viewer" ? "Operators only." : "")},
    invoke: async (id, request) => {
      invoked.push([id, request]);
      return {...policy, gui: request.gui, setBy: "setting", written};
    }
  };
  const view = mount(host, context);
  const status = host.findAll().find(node => node.attributes.role === "status");
  return {host, view, context, fetched, invoked, status,
    button: host.find("button"), link: host.find("a")};
}

const settled = () => new Promise(resolve => setImmediate(resolve));

for (const [build, words] of [["development", "This development build"],
  ["prerelease", "This prerelease"]]) {
  test(`the ${build} panel reads the policy, keeps the existing pages one link away and rolls back once`,
    async () => {
      const {host, view, context, fetched, invoked, status, button, link} = panel({
        policy: {...POLICY, build}});
      assert.equal(status.textContent, "Loading the default GUI…");
      await settled();
      assert.deepEqual(fetched, [["/api/work/development", "same-origin", "no-store"]]);
      assert.equal(link.href, "/reform?workspace=legacy");
      assert.equal(link.textContent, "Open the existing pages");
      assert.equal(status.textContent, words + " opens the workspace after sign-in.");
      assert.equal(button.textContent, "Open the existing pages by default");
      assert.equal(button.disabled, false);
      assert.deepEqual(context.requests["development.choose"], {gui: "existing"});

      await button.listeners.click();
      assert.deepEqual(invoked, [["development.choose", {gui: "existing"}]]);
      assert.equal(status.textContent, "This computer opens the existing pages after sign-in, as chosen here.");
      assert.equal(button.textContent, "Open the workspace by default");
      assert.deepEqual(context.requests["development.choose"], {gui: "workspace"});

      view.unmount();
      assert.equal(host.children.length, 0);
      assert.equal("development.choose" in context.requests, false);
      assert.equal(button.listeners.click, undefined);
    });
}

test("the panel says when a choice lasts only until the app closes", async () => {
  const {button, status} = panel({written: false});
  await settled();
  await button.listeners.click();
  assert.match(status.textContent, /could not be written, so this lasts until the app closes\.$/);
});

test("a switch, a viewer or an unreadable policy leaves the default unchanged", async () => {
  const switched = panel({policy: {...POLICY, setBy: "environment", changeable: false}});
  await settled();
  assert.equal(switched.button.disabled, true);
  assert.match(switched.button.title, /Remove CC_WORKSPACE/);
  assert.equal(switched.context.requests["development.choose"], null);
  await switched.button.listeners.click();
  assert.deepEqual(switched.invoked, []);

  const viewer = panel({role: "viewer"});
  await settled();
  assert.equal(viewer.button.disabled, true);
  assert.equal(viewer.button.title, "Operators only.");
  viewer.view.update({...viewer.context, role: "operator"});
  assert.equal(viewer.button.disabled, false);

  const unknown = panel({answer: 404});
  await settled();
  assert.equal(unknown.status.textContent, "The default GUI is unknown. Reopen Appearance to try again.");
  assert.equal(unknown.button.disabled, true);
  assert.equal(unknown.link.href, "/reform?workspace=legacy");
});
