"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {trace, announce} = require("../../src/ui/web/workspace/pages/analyze/evidence/finder-meter.view.js");

const point = (age, dbm = -65) => ({age, dbm});

test("the line runs from the left edge to now and keeps to the drawing", () => {
  assert.equal(trace([point(2, -30), point(1, -65), point(0, -100)], 300, 70),
    "M280.0 0.0L280.0 0.0L290.0 35.0L300.0 70.0");
  assert.equal(trace([point(31, -5), point(29, -120)], 300, 70), "M0.0 0.0L0.0 0.0L10.0 70.0");
});

test("a gap of more than three seconds breaks the line", () => {
  assert.equal(trace([point(9), point(6), point(2.9)], 300, 70).match(/M/g).length, 2);
  assert.equal(trace([point(9), point(6), point(3)], 300, 70).match(/M/g).length, 1);
});

test("only a change of level is announced", () => {
  const graph = {level: 2, word: "WARM, 3 of 7", smoothed: -61, points: []};
  assert.equal(announce(null, graph), "WARM, 3 of 7, minus 61 dBm");
  assert.equal(announce(graph, {...graph, smoothed: -60}), null);
  assert.equal(announce(graph, {...graph, level: 3, word: "WARMER, 4 of 7", smoothed: -56}),
    "WARMER, 4 of 7, minus 56 dBm");
  assert.equal(announce(graph, {...graph, level: null, word: null, smoothed: null}), null);
});

test("a hunt that is over draws and announces nothing", () => {
  assert.equal(trace(null, 300, 70), "");
  assert.equal(trace([], 300, 70), "");
  assert.equal(announce({level: 2}, null), null);
});
