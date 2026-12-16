const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");

const source = require("./reform_views.cjs").source();
const start = source.indexOf("var crumbNames =");
const end = source.indexOf('document.querySelectorAll(".subtabs").forEach', start);
assert(start >= 0 && end > start);
const navigation = source.slice(start, end);

function setup(narrow = true) {
  const document = { activeElement: null };
  function element(id, classes = []) {
    const values = new Set(classes), handlers = {};
    return {
      id, hidden: false, attributes: {}, dataset: {}, scrollTop: 0,
      classList: {
        contains: c => values.has(c),
        toggle(c, on) { if (on) values.add(c); else values.delete(c); },
      },
      setAttribute(name, value) { this.attributes[name] = String(value); },
      getAttribute(name) { return this.attributes[name] ?? null; },
      removeAttribute(name) { delete this.attributes[name]; },
      addEventListener(type, fn) { (handlers[type] ??= []).push(fn); },
      fire(type, fields = {}) {
        const event = { target: this, preventDefault() {}, ...fields };
        for (const fn of handlers[type] ?? []) fn(event);
      },
      focus() { document.activeElement = this; },
      closest(selector) { return selector === ".navitem" && values.has("navitem") ? this : null; },
      querySelector() { return null; },
      contains(target) { return target === this; },
    };
  }
  const ids = {};
  for (const id of ["rail", "rail-tabs", "rail-menu", "rail-backdrop", "main", "app", "crumb"]) ids[id] = element(id);
  const navitems = ["device", "hunt", "settings"].map((view, i) => {
    const item = element("railtab-" + view, i ? ["navitem"] : ["navitem", "on"]);
    item.dataset.view = view;
    ids[item.id] = item;
    ids["heading-" + view] = element("heading-" + view, ["view-title"]);
    return item;
  });
  const views = navitems.map((item, i) => {
    const view = element("view-" + item.dataset.view, i ? ["view"] : ["view", "on"]);
    view.dataset.view = item.dataset.view;
    view.querySelector = selector => selector === ".view-title" ? ids["heading-" + item.dataset.view] : null;
    return view;
  });
  ids.rail.querySelectorAll = () => navitems;
  ids.rail.querySelector = selector => selector === ".navitem.on" ? navitems.find(n => n.classList.contains("on")) : null;
  ids.rail.contains = target => target === ids.rail || navitems.includes(target);
  ids.main.querySelector = () => views.find(v => v.classList.contains("on"));
  const events = element("document");
  document.addEventListener = events.addEventListener;
  document.fire = events.fire;
  document.getElementById = id => ids[id] || null;
  document.querySelectorAll = selector => selector === ".main .view" ? views : [];
  document.querySelector = selector => views.find(v => selector.includes('"' + v.dataset.view + '"')) || null;
  let changed;
  const media = { matches: narrow, addEventListener(_type, fn) { changed = fn; } };
  const window = { matchMedia: () => media };
  vm.runInNewContext(navigation, { document, window });
  return {
    ids, document, navitems, views,
    clickMenu() { ids["rail-menu"].fire("click"); },
    key(key, fields) { ids.rail.fire("keydown", { key, ...fields }); },
    resize(matches) { media.matches = matches; changed(); },
  };
}

test("the frozen startup probe follows the workspace tabs into Settings", () => {
  const file = require("node:path").join(__dirname, "../src/ui/packaged_smoke.py");
  const code = require("node:fs").readFileSync(file, "utf8");
  const [, probe] = code.match(/runJavaScript\("""([\s\S]*?)""", checked\)/);
  const { document, ids } = setup(false);
  const settings = ids["railtab-settings"];
  settings.click = () => ids.rail.fire("click", { target: settings });
  document.querySelector = selector => {
    if (selector === '.navitem[data-view="settings"]') return settings;
    if (selector === '.view.on[data-view="settings"]') {
      return ids["view-settings"].classList.contains("on") ? ids["view-settings"] : null;
    }
    return null;
  };
  const window = { __ccSmokeErrors: [] };
  const getComputedStyle = () => ({ getPropertyValue: name => name === "--acc" ? "#8257e6" : "" });
  const check = () => vm.runInNewContext(probe, { window, document, getComputedStyle });
  assert.equal(check(), true);
  assert.equal(settings.getAttribute("aria-selected"), "true");
  ids["rail-tabs"].removeAttribute("role");
  assert.equal(check(), false);
});

test("a narrow rail starts closed and the menu exposes its state", () => {
  const f = setup();
  assert.equal(f.ids.rail.hidden, true);
  assert.equal(f.ids["rail-menu"].getAttribute("aria-expanded"), "false");
  f.clickMenu();
  assert.equal(f.ids.rail.hidden, false);
  assert.equal(f.ids["rail-backdrop"].hidden, false);
  assert.equal(f.ids["rail-menu"].getAttribute("aria-expanded"), "true");
  assert.equal(f.document.activeElement, f.navitems[0]);
});

test("choosing a destination closes the drawer and focuses its heading", () => {
  const f = setup();
  f.clickMenu();
  f.ids.rail.fire("click", { target: f.navitems[1] });
  assert.equal(f.ids.rail.hidden, true);
  assert.equal(f.ids["rail-menu"].getAttribute("aria-expanded"), "false");
  assert.equal(f.document.activeElement, f.ids["heading-hunt"]);
  assert.equal(f.views[1].classList.contains("on"), true);
});

for (const dismissal of ["Escape", "outside", "menu"]) {
  test(dismissal + " dismisses the drawer and returns focus to the menu", () => {
    const f = setup();
    f.clickMenu();
    if (dismissal === "Escape") f.document.fire("keydown", { key: "Escape" });
    else if (dismissal === "outside") f.ids["rail-backdrop"].fire("click");
    else f.clickMenu();
    assert.equal(f.ids.rail.hidden, true);
    assert.equal(f.ids["rail-backdrop"].hidden, true);
    assert.equal(f.document.activeElement, f.ids["rail-menu"]);
  });
}

test("arrow navigation stays in the drawer until a destination is chosen", () => {
  const f = setup();
  f.clickMenu();
  f.key("ArrowDown");
  assert.equal(f.document.activeElement, f.navitems[1]);
  assert.equal(f.ids.rail.hidden, false);
  f.key("Enter");
  assert.equal(f.ids.rail.hidden, true);
  assert.equal(f.document.activeElement, f.ids["heading-hunt"]);
});

test("Tab stays between the open drawer and its menu", () => {
  const f = setup();
  f.clickMenu();
  f.document.fire("keydown", { key: "Tab" });
  assert.equal(f.document.activeElement, f.ids["rail-menu"]);
  f.document.fire("keydown", { key: "Tab", shiftKey: true });
  assert.equal(f.document.activeElement, f.navitems[0]);
});

test("desktop resizing releases the drawer and narrowing never strands rail focus", () => {
  const f = setup();
  f.clickMenu();
  f.resize(false);
  assert.equal(f.ids.rail.hidden, false);
  assert.equal(f.ids["rail-backdrop"].hidden, true);
  assert.equal(f.ids["rail-menu"].getAttribute("aria-expanded"), "false");
  f.navitems[0].focus();
  f.resize(true);
  assert.equal(f.ids.rail.hidden, true);
  assert.equal(f.document.activeElement, f.ids["rail-menu"]);
});


test("widening while the menu has focus moves focus to the visible rail", () => {
  const f = setup();
  f.ids["rail-menu"].focus();
  f.resize(false);
  assert.equal(f.document.activeElement, f.navitems[0]);
  assert.equal(f.ids.rail.hidden, false);
});

test("desktop navigation stays visible without a drawer", () => {
  const f = setup(false);
  assert.equal(f.ids.rail.hidden, false);
  f.navitems[0].focus();
  f.key("End");
  assert.equal(f.document.activeElement, f.navitems[2]);
  assert.equal(f.views[2].classList.contains("on"), true);
  assert.equal(f.ids["rail-backdrop"].hidden, true);
});

for (const narrow of [true, false]) {
  test("first-run acceptance focuses visible " + (narrow ? "menu" : "desktop rail"), async () => {
    const ids = {}, document = {activeElement:null, addEventListener(){}, removeEventListener(){}};
    for (const id of ["first-run","first-run-text","first-run-accept","first-run-status","app","rail","rail-menu","active-tab"]) {
      ids[id] = {hidden:false, focus(){document.activeElement=this;}, removeAttribute(){},
        addEventListener(_event,fn){this.click=fn;}};
    }
    ids.rail.hidden=narrow;
    document.getElementById=id=>ids[id];
    document.querySelector=()=>ids["active-tab"];
    const begin=source.indexOf("(function firstRunNotice()");
    const end=source.indexOf("})();   // firstRunNotice",begin)+4;
    vm.runInNewContext(source.slice(begin,end),{document,postJSON:()=>Promise.resolve({})});
    ids["first-run-accept"].click();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(ids["first-run"].hidden,true);
    assert.equal(document.activeElement,narrow?ids["rail-menu"]:ids["active-tab"]);
  });
}


test("widening after a phone choice moves heading focus to its visible tab", () => {
  const f = setup();
  f.clickMenu();
  f.ids.rail.fire("click", {target:f.navitems[1]});
  assert.equal(f.document.activeElement,f.ids["heading-hunt"]);
  f.resize(false);
  assert.equal(f.document.activeElement,f.navitems[1]);
});

test("breakpoint changes preserve ordinary content focus", () => {
  const f = setup();
  f.ids.main.focus();
  f.resize(false);
  assert.equal(f.document.activeElement,f.ids.main);
});

test("a click in topbar space dismisses the drawer", () => {
  const f = setup();
  f.clickMenu();
  f.document.fire("click", {target:f.ids.crumb});
  assert.equal(f.ids.rail.hidden,true);
  assert.equal(f.document.activeElement,f.ids["rail-menu"]);
});

test("inside-rail and menu descendant clicks are not outside dismissal", () => {
  const f = setup(), icon = {};
  f.ids["rail-menu"].contains=target=>target===f.ids["rail-menu"]||target===icon;
  f.clickMenu();
  f.document.fire("click", {target:f.ids.rail});
  assert.equal(f.ids.rail.hidden,false);
  f.document.fire("click", {target:icon});
  assert.equal(f.ids.rail.hidden,false);
});
