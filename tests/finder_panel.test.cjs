const test = require('node:test');
const assert = require('node:assert/strict');
const finder = require('../src/ui/web/static/finder_panel.js');

test('meter labels seven levels and silences stale states', () => {
  for (let level = 0; level < 7; level++) {
    const value = finder.meter({ state: 'live', level, smoothed: -60 });
    assert.ok(value.word);
    assert.equal(value.level, level);
    assert.equal(value.audible, true);
  }
  assert.equal(finder.meter({ state: 'coasting', level: 6 }).audible, false);
  assert.equal(finder.meter({ state: 'lost', level: 6 }).word, 'LOST');
});

test('trail projection keeps its points in the panel', () => {
  assert.equal(finder.trailPath([]), '');
  const path = finder.trailPath([{ lat: 40, lon: -73 }, { lat: 41, lon: -72 }]);
  assert.match(path, /^M10\.0 90\.0 L90\.0 10\.0$/);
});

test('signal trace places recent readings across thirty seconds', () => {
  assert.equal(finder.signalPath([{ age_s: 30, rssi: -110 }, { age_s: 0, rssi: -40 }]), 'M10.0 90.0 L90.0 10.0');
});
