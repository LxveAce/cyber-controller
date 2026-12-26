"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const cases = require("./list_cases.json");
const {order, count} = require("../../src/ui/web/workspace/kit/table.js");

const choices = ["none", "low", "medium", "high"];
const columns = Object.entries({
  id: {}, name: {type: "string"}, size: {type: "number", shown: {unit: "ms", empty: "missing"}},
  on: {type: "boolean"}, tags: {type: "list"}, rank: {type: "string", choices},
  grade: {type: "string", choices}, secret: {shown: {hidden: true}}, open: {type: "offer"}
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

for (const [find, ids] of cases.filters) {
  test("filter " + find, () => {
    const rows = cases.rows.map(row => ({...row, open: "offer", secret: "hidden"}));
    assert.deepEqual(order(rows, columns, {sort: null, find}), ids.map(i => rows[i]));
  });
}
for (const [args, expected] of cases.counts) {
  test(expected, () => assert.equal(count(args), expected));
}
