"use strict";

// The browser half of the table the server's lane_of is held to in test_commands.py.
const assert = require("node:assert/strict");
const test = require("node:test");
const {laneOf} = require("../../src/ui/web/workspace/kit/tickets.js");
const cases = require("./lane_cases.json");

for (const {name, lane, item} of cases) {
  test("laneOf: " + name, () => {
    assert.equal(laneOf(item), lane);
  });
}
