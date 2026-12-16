"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");
const { FakeNode, all, byId } = require("./fake_dom.cjs");

const source = readFileSync(require.resolve("../src/ui/web/static/views/navigation.js"), "utf8");
const html = require("./reform_views.cjs").template();
const pages = [...html.matchAll(/class="navitem(?: on)?" data-view="([^"]+)"/g)].map(m => m[1]);
const up = 12, down = 13, left = 14, right = 15, choose = 0, back = 1;

function workspace(width = 480) {
  class Element extends FakeNode {
    get parentElement() { return this.parentNode; }
    get tabIndex() { return Number(this.getAttribute("tabindex") ?? 0); }
    getClientRects() { return this.shown ? [{}] : []; }
    contains(node) { return node === this || this.children.some(c => c.contains(node)); }
    matches(selector) {
      return selector.split(",").some(part => {
        if (part === ":disabled") return this.disabled;
        if (part === "[tabindex]") return this.getAttribute("tabindex") !== null;
        if (part === 'input[type="checkbox"]') return this.type === "checkbox";
        if (part === "input:not([type=checkbox])") return this.tagName === "INPUT" && this.type !== "checkbox";
        if (part === "dialog[open]") return this.tagName === "DIALOG" && this.open;
        if (part.startsWith(".")) return part.slice(1).split(".").every(c => this.classList.contains(c));
        return this.tagName === part.toUpperCase();
      });
    }
    closest(selector) {
      return this.matches(selector) ? this : this.parentNode?.closest(selector) ?? null;
    }
    querySelectorAll(selector) {
      return all(this, n => n !== this && n.matches(selector));
    }
    querySelector(selector) {
      if (selector === ".subtabs button.on") return this.querySelector(".subtabs")?.querySelector(".on");
      return this.querySelectorAll(selector)[0] ?? null;
    }
    after(node) { this.parentNode.append(node); }
    focus() {
      if (this.disabled || !this.shown) return;
      document.activeElement?.dispatchEvent(new Event("focusout"));
      super.focus();
    }
    addEventListener(type, fn, options) {
      super.addEventListener(options === true ? "capture " + type : type, fn);
    }
    dispatchEvent(event) {
      const path = [document];
      for (let node = this; node; node = node.parentNode) path.splice(1, 0, node);
      const e = {
        target: this, key: event.key, repeat: event.repeat, defaultPrevented: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this.stopped = true; },
      };
      function send(node, type) {
        if (!e.stopped) for (const listener of node.listeners[type] || []) listener(e);
      }
      for (const node of path) send(node, "capture " + event.type);
      for (const node of path.reverse()) send(node, event.type);
      return !e.defaultPrevented;
    }
    click() {
      if (this.disabled) return;
      this.dispatchEvent(new Event("click"));
      if (this.type === "checkbox") {
        this.checked = !this.checked;
        this.dispatchEvent(new Event("change"));
      }
      if (this.value && this.tagName === "BUTTON") this.closest("dialog").close(this.value);
    }
    showModal() { super.showModal(); this.querySelector("input").focus(); }
    close(value = "") { super.close(); this.returnValue = value; this.fire("close"); }
  }
  class KeyboardEvent extends Event {
    constructor(type, options) { super(type, options); this.key = options.key; this.repeat = options.repeat; }
  }
  const document = new Element(null, "document");
  const window = new Element(document, "window");
  const media = new Element(document, "media");
  window.matchMedia = query => {
    assert.equal(query, "(max-width: 719px)");
    media.matches = width <= 719;
    return media;
  };
  document.hasFocus = () => true;
  document.createElement = tag => new Element(document, tag);
  function add(parent, tag, id, className = "") {
    const el = document.createElement(tag);
    Object.assign(el, { id, className, dataset: {} });
    parent.append(el);
    return el;
  }
  const root = document.documentElement = document.createElement("html");
  const body = document.body = add(root, "body");
  const app = add(body, "div", "app");
  const toolbar = add(app, "header", "", "topbar");
  const menu = add(toolbar, "button", "rail-menu");
  add(toolbar, "button", "action");
  add(toolbar, "span", "pad-hint").hidden = true;
  const rail = add(app, "nav", "rail");
  const tabs = add(rail, "div", "rail-tabs");
  const main = add(app, "main", "main", "main");
  for (const [i, name] of pages.entries()) {
    const on = i ? "" : " on";
    add(tabs, "div", "railtab-" + name, "navitem" + on).dataset.view = name;
    const view = add(main, "section", "view-" + name, "view" + on);
    view.dataset.view = name;
    assert.ok(html.includes('id="heading-' + name + '" tabindex="-1"'));
    add(view, "h2", "heading-" + name, "view-title").setAttribute("tabindex", "-1");
  }
  const get = id => byId(root, id);
  const view = get("view-device");
  const bar = add(view, "div", "", "subtabs");
  bar.dataset.tabs = "device";
  add(bar, "button", "first", "on").dataset.sub = "first";
  add(bar, "button", "second").dataset.sub = "second";
  add(view, "button", "hidden").hidden = true;
  add(view, "button", "disabled").disabled = true;
  add(view, "input", "field");
  add(view, "button", "open");
  const settings = get("view-settings");
  add(settings, "div", "display-status");
  const options = add(settings, "div", "display-options");
  add(options, "select", "display-palette");
  add(options, "span", "palette-status");
  add(settings, "input", "set-vault-dir");
  add(settings, "button", "vault-edit");
  const dialog = add(body, "dialog", "folder-picker");
  add(dialog, "input", "folder-path");
  add(dialog, "button", "folder-browse");
  for (const [, value] of html.match(/<dialog id="folder-picker"[\s\S]*?<\/dialog>/)[0]
    .matchAll(/<button [^>]*value="(\w+)"/g)) add(dialog, "button", value).value = value;
  document.getElementById = id => get(id) || add(body, "div", id);
  document.querySelectorAll = sel => root.querySelectorAll(sel === ".main .view" ? ".view" : sel);
  document.querySelector = sel => {
    if (sel.startsWith("#")) return get(sel.slice(1));
    if (sel.startsWith(".view[")) return get("view-" + sel.split('"')[1]);
    return root.querySelector(sel);
  };
  const pad = { mapping: "standard", connected: true, buttons: Array.from({ length: 16 }, () => ({ pressed: false })) };
  let frame, reads = 0;
  window.navigator = { getGamepads() { reads++; return [pad]; } };
  window.requestAnimationFrame = fn => { assert.equal(frame, undefined); frame = fn; return 1; };
  window.cancelAnimationFrame = () => { frame = undefined; };
  const ctx = {};
  runInNewContext(source, {
    window, document, KeyboardEvent, Event, MutationObserver: class { observe() {} },
    getComputedStyle: () => ({ visibility: "visible" }),
  });
  window.CCViews.navigation(ctx);
  const writes = [];
  get("open").addEventListener("click", () => ctx.pickFolder("backup", value => writes.push(value)));
  function sample(...buttons) {
    pad.buttons.forEach((b, i) => { b.pressed = buttons.includes(i); });
    const run = frame;
    frame = undefined;
    run?.();
  }
  function key(key, repeat = false) {
    const el = document.activeElement;
    if (el.dispatchEvent(new KeyboardEvent("keydown", { key, repeat })) && key === "Enter" && el.matches("button")) el.click();
  }
  function enable() {
    get("display-gamepad").click();
    sample();
  }
  menu.focus();
  return {
    get, enable, window, document, media, pad, writes, sample, key, reads: () => reads,
    press(button) { sample(button); sample(); },
    focus(id) { assert.equal(document.activeElement.id, id); },
  };
}

for (const omitted of [[], pages.slice(1, 4)]) {
  test("keyboard and pad share the drawer across all visible pages, skipping " + omitted.length, () => {
    const f = workspace();
    assert.ok(pages.length >= 15);
    for (const name of omitted) f.get("railtab-" + name).hidden = true;
    f.enable();
    const visible = pages.filter(name => !omitted.includes(name));
    for (const [i, name] of visible.entries()) {
      if (i % 2) f.key("Enter"); else f.press(choose);
      if (i) {
        if (i % 2) f.press(down); else f.key("ArrowDown");
      }
      f.focus("railtab-" + name);
      if (i % 2) f.press(choose); else f.key("Enter");
      f.focus("heading-" + name);
      assert.equal(f.get("view-" + name).classList.contains("on"), true);
      if (i % 2) f.key("Escape"); else f.press(back);
      f.focus("rail-menu");
    }
    f.press(choose);
    f.press(down);
    f.focus("railtab-device");
    f.press(back);
    f.focus("rail-menu");
  });
}

for (const accept of [true, false]) {
  test("switch input inside the page and " + (accept ? "accept" : "cancel") + " the folder dialog", () => {
    const f = workspace(719);
    f.enable();
    f.key("ArrowDown");
    f.focus("first");
    f.press(right);
    f.focus("second");
    f.key("ArrowDown");
    f.focus("field");
    f.press(up);
    f.focus("second");
    f.press(down);
    f.focus("field");
    f.key("ArrowDown");
    f.focus("open");
    f.sample(choose);
    f.focus("folder-path");
    f.get("folder-path").value = "example";
    f.sample(choose);
    f.sample();
    for (const direction of [down, right, up, left]) f.press(direction);
    assert.equal(f.get("folder-picker").open, true);
    assert.deepEqual(f.writes, []);
    f.get("folder-path").focus();
    f.key("ArrowDown");
    f.focus("choose");
    f.key("Enter", true);
    assert.equal(f.get("folder-picker").open, true);
    f.sample(down, choose);
    f.sample(choose);
    f.sample();
    assert.deepEqual(f.writes, []);
    f.sample(accept ? choose : back);
    f.focus("open");
    f.sample(accept ? choose : back);
    assert.equal(f.get("folder-picker").open, false);
    assert.deepEqual(f.writes, accept ? ["example"] : []);
  });
}

test("disconnect leaves keyboard focus and editing intact, reconnect waits for release", () => {
  const f = workspace();
  f.enable();
  f.press(down);
  f.press(down);
  f.focus("field");
  f.pad.connected = false;
  f.window.fire("gamepaddisconnected", { gamepad: f.pad });
  f.press(choose);
  f.key("ArrowDown");
  f.focus("open");
  f.pad.connected = true;
  f.window.fire("gamepadconnected", { gamepad: f.pad });
  f.sample(choose);
  f.sample();
  f.focus("open");
  f.key("Enter");
  f.focus("folder-path");
  f.key("ArrowUp");
  f.focus("cancel");
  f.key("Enter");
  f.focus("open");
});

test("only sample an opted-in, focused narrow workspace", () => {
  const f = workspace(720);
  f.window.fire("gamepadconnected", { gamepad: f.pad });
  assert.equal(f.reads(), 0);
  f.enable();
  assert.equal(f.reads(), 0);
  f.media.matches = true;
  f.media.fire("change");
  f.sample();
  f.document.hidden = true;
  f.document.fire("visibilitychange");
  f.press(choose);
  f.focus("rail-menu");
  f.document.hidden = false;
  f.document.fire("visibilitychange");
  f.sample();
  f.press(choose);
  f.focus("railtab-device");
  f.press(back);
  f.focus("rail-menu");
  f.get("display-gamepad").click();
  f.press(down);
  f.focus("rail-menu");
});

test("toolbar directions only move focus, even after switching input or losing window focus", () => {
  const f = workspace();
  let clicks = 0;
  f.get("action").addEventListener("click", () => clicks++);
  f.get("display-gamepad").focus();
  f.key("Enter");
  f.sample();
  f.press(back);
  f.focus("rail-menu");
  f.key("ArrowRight");
  f.focus("action");
  f.press(left);
  f.focus("rail-menu");
  f.sample(right);
  f.sample(right);
  f.focus("action");
  f.sample();
  f.document.hasFocus = () => false;
  f.window.fire("blur");
  f.press(choose);
  assert.equal(clicks, 0);
  f.document.hasFocus = () => true;
  f.window.fire("focus");
  f.sample();
  f.press(choose);
  assert.equal(clicks, 1);
});

test("unavailable gamepad access leaves the keyboard working", () => {
  const f = workspace();
  f.window.navigator.getGamepads = () => { throw new Error("unavailable"); };
  f.enable();
  assert.equal(f.get("display-gamepad").checked, false);
  f.key("Enter");
  f.key("End");
  f.focus("railtab-settings");
  f.key("Enter");
  f.focus("heading-settings");
});
