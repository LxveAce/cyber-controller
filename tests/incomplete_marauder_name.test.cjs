const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('the Hunt row names an incomplete Marauder sighting by its address', () => {
  const source = fs.readFileSync('src/ui/web/static/reform.js', 'utf8');
  const start = source.indexOf('  function tile(');
  const end = source.indexOf('  var socket = null;', start);
  assert.ok(start >= 0 && end > start);
  const row = { innerHTML: '' };
  const document = {
    getElementById(id) { return id === 'hunt-wifi-rows' ? row : null; },
    querySelector() { return null; },
  };
  const window = { CCTargetSelection: { key: () => '' } };
  vm.runInNewContext(source.slice(start, end) + `
    renderHunt([{target_type: 'ap', mac: 'aa:bb:cc:dd:ee:05', ssid: '',
      rssi: -50, channel: 6, extra: {name_incomplete: true}}]);`,
  { document, window, esc: String });

  assert.match(row.innerHTML, /\(name incomplete\)/);
  assert.match(row.innerHTML, /aa:bb:cc:dd:ee:05/);
  assert.match(row.innerHTML, /-50/);
});
