"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const cases = require("./list_cases.json");
const {order, count, lines} = require("../../src/ui/web/workspace/kit/table.js");

const choices = ["none", "low", "medium", "high"];
const radio = {type: "string", choices: ["wifi", "bluetooth"], words: {wifi: "Wi-Fi"}};
const columns = Object.entries({
  id: {}, radio, radios: {type: "list", of: radio}, name: {type: "string"}, size: {type: "number", shown: {unit: "ms", empty: "missing"}},
  on: {type: "boolean"}, tags: {type: "list"}, rank: {type: "string", choices},
  grade: {type: "string", choices: ["", ...choices]}, secret: {shown: {hidden: true}}, open: {type: "offer"}
}).map(([name, of]) => ({name, of}));

for (const {name, values, up, down} of cases.cases) {
  test("order " + name + " " + values.join(" "), () => {
    const rows = values.map((value, id) => ({id, [name]: value}));
    for (const [descending, expected] of [[false, up], [true, down]]) {
      if (!expected) continue;
      const result = order(rows, columns, {sort: {name, down: descending}, find: ""});
      assert.deepEqual(result.map(row => row.id), expected);
    }
    assert.deepEqual(rows.map(row => row[name]), values);
  });
}

for (const [size, find] of cases.fractions) {
  test("filter " + find, () => {
    const rows = [{size}, {size: null}];
    assert.deepEqual(order(rows, columns, {find}), [rows[0]]);
  });
}

for (const [find, ids] of cases.filters) {
  test("filter " + find, () => {
    const rows = cases.rows.map(row => ({...row, open: "offer", secret: "hidden"}));
    assert.deepEqual(order(rows, columns, {sort: null, find}), ids.map(i => rows[i]));
  });
}
for (const [args, expected] of cases.counts) {
  test(expected, () => assert.equal(count(args), expected));
}

test("a record with a view sorts and filters by the values it shows", () => {
  const rows = [{value: {code: "COM10"}}, {value: {code: "COM9"}}];
  const fields = [{name: "value", of: {type: "record", shown: {view: "reading"},
    fields: [{name: "code", of: {type: "string"}}]}}];
  assert.deepEqual(order(rows, fields, {sort: {name: "value"}, find: "com"}), [rows[1], rows[0]]);
});

test("copy and CSV use visible values and keep numbers numeric in CSV", () => {
  const fields = [
    ...columns.filter(field => !["rank", "grade"].includes(field.name)),
    {name: "level", of: {type: "integer", shown: {label: "Level", unit: "dBm"}}},
    {name: "run", of: {type: "run"}},
    {name: "link", of: {type: "string", shown: {view: "url"}}},
    {name: "info", of: {type: "record", fields: columns.filter(field => ["id", "name", "secret"].includes(field.name))}}
  ];
  const rows = [{id: "omit", radio: "wifi", radios: ["wifi", "other"], name: '雪, "a"\r\nb\tc', size: 0,
    on: false, tags: [], secret: "omit", open: "omit", level: -67, run: "omit", link: "omit",
    info: {id: "omit", name: "nested", secret: "omit"}}, {name: "=value", on: true, size: null, level: 0}];
  assert.equal(lines(rows, fields, true), 'radio,radios,name,size (ms),on,tags,Level (dBm),info\r\n' +
    'Wi-Fi,"Wi-Fi, other","雪, ""a""\r\nb\tc",0,No,,-67,nested\r\n' + ",,'=value,missing,Yes,,0,");
  assert.equal(lines(rows, fields, false), 'Wi-Fi\tWi-Fi, other\t雪, "a" b c\t0 ms\tNo\t\t-67 dBm\tnested\n' +
    "\t\t'=value\tmissing\tYes\t\t0 dBm\t");
});

test("spreadsheet prefixes are escaped on displayed text and headings before flattening", () => {
  const fields = [{name: "word", of: {words: {plus: " +x"}, shown: {label: "\uFEFF@label", empty: "-empty"}}}];
  const rows = ["plus", "\t=1", "\uFEFF -2", "\r\n@value", "", "0"].map(word => ({word}));
  assert.equal(lines(rows, fields, true), "'\uFEFF@label\r\n' +x\r\n'\t=1\r\n'\uFEFF -2\r\n\"'\r\n@value\"\r\n'-empty\r\n0");
  assert.equal(lines(rows, fields, false), "' +x\n' =1\n'\uFEFF -2\n' @value\n'-empty\n0");
});

test("measuring row actions never widens a pane during resize or tab changes", async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.setContent('<!doctype html><body style="margin:0"><div id="workspace"><section></section></div>');
  await page.addStyleTag({path: "src/ui/web/workspace/kit/table.css"});
  await page.addStyleTag({content: "#workspace { position: relative; --ws-row-height: 24px; }"});
  await page.addScriptTag({path: "src/ui/web/workspace/kit/table.js"});
  for (const width of [390, 640, 1280]) {
    await page.setViewportSize({width, height: 700});
    for (const count of [1, 3]) {
      const result = await page.evaluate(count => {
        const pane = document.querySelector("section");
        const labels = ["Check the saved file", "Open the selected backup", "Compare with another file"].slice(0, count);
        const offers = labels.map(name => ({name, of: {type: "offer"}}));
        const table = CCTable.mount(pane, {path: "files", title: "Files",
          columns: [{name: "name", of: {type: "string"}}, ...offers],
          caption: value => value, absent: () => false, cell() {}});
        const rows = [{name: "Backup", ...Object.fromEntries(labels.map(label => [label, label]))}];
        const sample = pane.querySelector(".ct-fit");
        const overflow = [];
        function check(stage) {
          for (let node = sample.parentElement; node; node = node.parentElement) {
            if (node.scrollWidth > node.clientWidth) overflow.push([stage, node.tagName, node.scrollWidth]);
          }
        }
        // ResizeObserver cannot remeasure until after the pane has shrunk.
        pane.style.width = "1600px";
        table.update({rows});
        pane.style.width = "";
        check("resize");
        pane.style.visibility = "hidden";
        check("covered");
        pane.hidden = true;
        check("hidden");
        pane.hidden = false;
        pane.style.visibility = "";
        check("restored");
        table.update({rows});
        check("measured");
        const buttons = sample.querySelector("div");
        const measured = [sample.clientWidth, buttons.childElementCount, buttons.offsetHeight,
          parseInt(pane.querySelector("tbody").style.getPropertyValue("--ct-height"))];
        table.destroy();
        return {overflow, measured};
      }, count);
      assert.deepEqual(result.overflow, [], width + "px, " + count + " actions");
      const [size, actions, height, row] = result.measured;
      assert.equal(size, width);
      assert.equal(actions, count);
      assert.ok(height > 0 && row === height + 1);
    }
  }
});
