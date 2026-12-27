"use strict";

// Where each field of a request comes from, and which arrangements a description can take.
const assert = require("node:assert/strict");
const test = require("node:test");
const {resolve, check, arrange, registered, mounter} = require("../../src/ui/web/workspace/kit/panel.js");

const field = (name, nullable = false) => ({name, label: name, type: "text", nullable,
  missing: "Enter " + name + "."});
const command = {id: "sample.run", family: "sample.run", kind: "action", load: "press",
  request: [field("a"), field("b"), field("c"), field("d", true), field("e")],
  result: {type: "record", name: "Empty", fields: [], shown: {label: "Empty"}}};

const CASES = [
  {name: "nothing given: nullable is default, the rest open", offer: null, edits: {}, carried: null,
    request: null, from: {a: "open", b: "open", c: "open", d: "default", e: "open"},
    open: ["a", "b", "c", "e"]},
  {name: "fixed over edit over carried", offer: {fixed: {a: 1}, path: "x.offer"},
    edits: {a: 2, b: 2}, carried: {fixed: {a: 3, b: 3, c: 3}, path: "y.follow", revision: 4},
    request: null, from: {a: "fixed", b: "edit", c: "carried", d: "default", e: "open"},
    shadowed: {a: ["edit", "carried"], b: ["carried"]}, open: ["e"]},
  {name: "carried over default", offer: null, edits: {a: 1, b: 1, c: 1, e: 1},
    carried: {fixed: {d: 5}, path: "y.follow", revision: 2},
    request: {a: 1, b: 1, c: 1, d: 5, e: 1}, from: {a: "edit", b: "edit", c: "edit", d: "carried", e: "edit"},
    open: []},
  {name: "an edit of null is an edit", offer: null, edits: {a: 1, b: 1, c: 1, d: null, e: 1},
    carried: null, request: {a: 1, b: 1, c: 1, d: null, e: 1},
    from: {a: "edit", b: "edit", c: "edit", d: "edit", e: "edit"}, open: []},
];

for (const item of CASES) {
  test("resolve: " + item.name, () => {
    const found = resolve(command, item.offer, item.edits, item.carried);
    assert.deepEqual(found.request, item.request);
    assert.deepEqual(found.open, item.open);
    assert.deepEqual(Object.fromEntries(Object.entries(found.sources).map(([name, source]) =>
      [name, source.from])), item.from);
    const shadowed = Object.fromEntries(Object.entries(found.sources)
      .filter(([, source]) => source.shadowed).map(([name, source]) => [name, source.shadowed]));
    assert.deepEqual(shadowed, item.shadowed || {});
    assert.equal(found.sources.e.from === "open" ? found.sources.e.why : "", item.open.includes("e") ? "Enter e." : "");
  });
}

test("resolve names the offer and the carried path as reasons", () => {
  const found = resolve(command, {fixed: {a: 1}, path: "sample.list.rows.open"}, {},
    {fixed: {b: 2}, path: "sample.list.run.follow", revision: 7});
  assert.equal(found.sources.a.why, "sample.list.rows.open");
  assert.equal(found.sources.b.why, "sample.list.run.follow at display revision 7");
});

const text = {type: "string", shown: {label: "Text"}};
const offer = {type: "offer", shown: {label: "Open"}};
const panel = {name: "sample", commands: [
  {id: "wifi.refresh", family: "wifi.refresh", kind: "query", load: "open",
    request: [{name: "port", label: "Port", type: "board", nullable: false, missing: "Choose a board."}],
    result: {type: "record", name: "Seen", shown: {label: "Seen"}, fields: [
      {name: "surveys", of: {type: "list", shown: {label: "Surveys"}, of: {type: "record", name: "Survey",
        shown: {label: "Survey"}, fields: [{name: "id", of: text}, {name: "open", of: offer},
          {name: "summarize", of: offer}]}}},
      {name: "notes", of: {type: "list", of: text, shown: {label: "Notes"}}},
      {name: "run", of: {type: "run", shown: {label: "Run"}}},
      {name: "board", of: {type: "record", name: "Board", shown: {label: "Board"}, fields: [{name: "id", of: text}]}}]}},
  {id: "wifi.stop", family: "wifi.stop", kind: "action", load: "press", request: [],
    result: {type: "record", name: "Empty", fields: [], shown: {label: "Empty"}}}]};

test("an arrangement that names only what the description has is accepted", () => {
  assert.deepEqual(check({parts: [
    {row: [{choose: "wifi.refresh.surveys", by: "open", label: "Saved survey"}, {press: "wifi.refresh"},
      {offer: "wifi.refresh.surveys.summarize", of: "current"}, {field: "wifi.refresh.port"}]},
    {table: "wifi.refresh.surveys"},
    {notes: "wifi.refresh.notes"},
    {facts: "wifi.refresh.board"},
    {result: "wifi.stop"},
    {view: "bars", of: "wifi.refresh.board"},
    {text: shown => shown["wifi.refresh"]?.summary ?? ""},
  ]}, panel), []);
});

test("each part with a path the description does not have is named", () => {
  const parts = [
    {table: "wifi.refresh.missing"},
    {row: [{press: "wifi.start"}]},
    {row: [{field: "wifi.refresh.channel"}]},
    {notes: "wifi.refresh.surveys"},
    {facts: "wifi.refresh.notes"},
    {offer: "wifi.refresh.notes"},
    {row: [{offer: "wifi.refresh.board.id"}]},
    {row: [{choose: "wifi.refresh.surveys", by: "id"}]},
    {result: "wifi.missing"},
    {text: "not a function"},
  ];
  assert.equal(check({parts}, panel).length, parts.length);
  assert.match(check({parts: [{table: "wifi.refresh.missing"}]}, panel)[0], /wifi\.refresh\.missing/);
});

test("an arrangement is registered once per panel", () => {
  arrange("sample", "only", {parts: []});
  assert.throws(() => arrange("sample", "only", {parts: []}), /Duplicate arrangement/);
  assert.throws(() => arrange("sample", "other", {}), /lists its parts/);
  assert.ok(registered().arrangements.includes("sample/only"));
});

test("the table supplies a sift even after its sort and filter are cleared", () => {
  const request = [{type: "sift", name: "sift", nullable: true}];
  for (const sift of [null, {sort: "age", down: true, find: "row"}]) {
    const result = resolve({request}, null, {sift}, null);
    assert.deepEqual(result.request, {sift});
    assert.equal(result.sources.sift.from, "table");
  }
});

test("closing during a press removes pointer listeners even when the engine ignores signal", () => {
  const {getEventListeners} = require("node:events");
  class Target extends EventTarget {
    addEventListener(name, fn, options) {
      super.addEventListener(name, fn, {capture: options === true || !!options?.capture});
    }
    replaceChildren() {}
    append() {}
  }
  const win = Object.assign(new Target(), {clearTimeout, setTimeout});
  const doc = Object.assign(new Target(), {defaultView: win, createElement: () => new Target()});
  const host = Object.assign(new Target(), {ownerDocument: doc});
  const mount = mounter({panels: [{name: "sample", commands: []}]}, "test", "sample");
  const panel = mount(host, {revision: 1});
  host.dispatchEvent(new Event("pointerdown"));
  panel.unmount();
  assert.deepEqual([getEventListeners(host, "pointerdown").length,
    getEventListeners(win, "pointerdown").length, getEventListeners(host, "click").length,
    getEventListeners(win, "pointerup").length, getEventListeners(win, "pointercancel").length,
    getEventListeners(host, "keydown").length, getEventListeners(win, "keyup").length,
    getEventListeners(doc, "cancelConfirmation").length], [0, 0, 0, 0, 0, 0, 0, 0]);
});

test("omission and missing commands", () => {
  const desc = {...panel, absent: ["wifi.removed"]};
  const parts = [{omit: "wifi.refresh"}, {omit: "wifi.removed"}, {table: "wifi.removed.rows"},
    {row: [{press: "wifi.removed"}, {field: "wifi.removed.name"}, {press: "wifi.refresh"}]}];
  assert.deepEqual(check({parts}, desc), []);
  for (const omit of ["wifi.unknown", "wifi.stop"])
    assert.equal(check({parts: [{omit}]}, desc, id => id === "wifi.stop" ? "stop" : "read").length, 1);
});

test("a problem outranks null and a carried value, but a fixed value wins", () => {
  const target = {request: [field("size", true)]};
  const problems = {size: "Enter a number."};
  for (const carried of [null, {fixed: {size: 4}, path: "row", revision: 1}]) {
    const invalid = resolve(target, null, {}, carried, problems);
    assert.deepEqual(invalid.open, ["size"]);
    assert.equal(invalid.request, null);
    assert.equal(invalid.sources.size.why, problems.size);
    const fixed = resolve(target, {fixed: {size: 5}, path: "row"}, {}, carried, problems);
    assert.deepEqual(fixed.request, {size: 5});
  }
});
