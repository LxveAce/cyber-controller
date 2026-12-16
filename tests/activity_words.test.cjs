const test = require('node:test');
const assert = require('node:assert/strict');
const log = require('../src/ui/web/static/activity_log.js');
const { fakeDocument, all } = require('./fake_dom.cjs');

test('the card prefers its own formatter and treats served sentences as text', async () => {
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const text = '<b>Example</b> & "text".';
  const words = { app_start: 'Wrong.', sample: text };
  const records = [{ action: 'app_start' }, { action: 'sample' }];
  log.mount(doc, root, {
    fetch: async () => ({ status: 200, json: async () => ({ kept: true, records, words }) }),
  });
  await new Promise(resolve => setImmediate(resolve));
  const cells = all(root, node => node.className === 'activity-what');
  assert.deepEqual(cells.map(cell => cell.own), ['The app started.', text]);
  assert.equal(cells[1].children.length, 0);
});

test('served words retain source and repeat details and ignore inherited names', () => {
  const details = { ip: '192.0.2.1', repeats: 2 };
  assert.equal(log.sentence({ action: 'example', details }, { example: 'Opened.' }),
    'Opened. From 192.0.2.1. The same happened 2 more times before this, counted and not written.');
  const record = { action: 'example' };
  for (const words of [undefined, null, Object.create({ example: 'Wrong.' }), { example: {} }]) {
    assert.equal(log.sentence(record, words), 'example.');
  }
});
