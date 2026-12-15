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

test('trail uses the map and clears it when readings reset', () => {
  const calls = [];
  const map = {
    setTrail(points) { calls.push(['set', points]); },
    clearTrail() { calls.push(['clear']); },
  };
  const fallback = { hidden: false, firstChild: { setAttribute() { throw Error('fallback used'); } } };
  finder.drawTrail(map, [{ lat: 40, lon: -73, level: 6, rssi: -40 }, { lat: 91, lon: 0, level: 2 }], fallback);
  assert.equal(fallback.hidden, true);
  assert.deepEqual(calls, [['set', [{ lat: 40, lon: -73, level: 6 }]]]);
  finder.drawTrail(map, [], fallback);
  assert.deepEqual(calls[1], ['clear']);
});

test('trail picture remains available without a map', () => {
  let path;
  const fallback = { hidden: true, firstChild: { setAttribute(name, value) { path = value; } } };
  finder.drawTrail(null, [{ lat: 40, lon: -73, level: 0 }, { lat: 41, lon: -72, level: 6 }], fallback);
  assert.equal(fallback.hidden, false);
  assert.equal(path, 'M10.0 90.0 L90.0 10.0');
});

test('signal trace places recent readings across thirty seconds', () => {
  assert.equal(finder.signalPath([{ age_s: 30, rssi: -110 }, { age_s: 0, rssi: -40 }]), 'M10.0 90.0 L90.0 10.0');
});
