const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/uploads_panel.js'), 'utf8');

test('share panel keeps text as text and has each control', () => {
  assert.match(source, /textContent/);
  assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML/);
  for (const route of ['/api/uploads/state', '/api/uploads/keys', '/api/uploads/test',
    '/api/uploads/preview', '/api/uploads/queue', '/api/uploads/retry',
    '/api/uploads/ledger', '/api/uploads/stats']) {
    assert.ok(source.includes(route), route);
  }
});
