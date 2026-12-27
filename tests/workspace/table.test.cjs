"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const cases = require("./list_cases.json");
const {order, count} = require("../../src/ui/web/workspace/kit/table.js");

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
