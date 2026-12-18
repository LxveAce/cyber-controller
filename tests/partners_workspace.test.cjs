'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {fakeDocument, button, tagged} = require('./fake_dom.cjs');
const {createHarness} = require('./workspace/harness.cjs');
const base = '../src/ui/web/workspace/pages/devices/scanner-nodes/partners';
const manifest = require(base + '.json');
const script = fs.readFileSync(require.resolve(base + '.js'), 'utf8');
const stopped = {active: false, label: '', mode: null, linked: false, checked_at: 100,
  receivers: [], remembered: []};
const active = {...stopped, active: true, linked: true, label: 'East', mode: 'JCMK',
  remembered: [{id: 'abcd12345678', label: '<unknown>'}],
  receivers: [{origin: '0123456789ab', via: '112233445566', mode: 'JCMK', source: 'Piglet',
    state: 'Contact lost', last_contact: 10, accepted: 2, quarantined: 1, kind: 'Wi-Fi', seq: 8}]};

function setup(options) {
  let mount;
  vm.runInNewContext(script, {WorkspaceRoutes: {registerExtension(slug, name, fn) {
    assert.equal(slug, manifest.extends);
    assert.equal(name, manifest.name);
    mount = fn;
  }}});
  const root = fakeDocument().createElement('section');
  const requests = {};
  const view = mount(root, {role: 'operator', connected: true, requests, attempt: assert.fail, ...options});
  const [refresh, start, stop] = tagged(root, 'button');
  return {root, requests, view, refresh, start, stop, label: tagged(root, 'input')[0],
    mode: tagged(root, 'select')[0]};
}

test('offline evidence stays inert and labels render as text', () => {
  const {root, view} = setup({fixture: {synthetic: true, partners: active}});
  assert.match(root.textContent, /Offline preview.*Piglet.*Contact lost.*2 accepted.*1 quarantined/);
  assert.match(root.textContent, /<unknown>/);
  assert.equal(tagged(root, 'unknown').length, 0);
  assert.ok(tagged(root, 'button').every(item => item.disabled));
  view.update({role: 'viewer', revision: 2});
  assert.match(root.textContent, /Access denied/);
  assert.doesNotMatch(root.textContent, /Piglet|East/);
  view.unmount();
  assert.equal(root.children.length, 0);
});

const settled = () => new Promise(resolve => setImmediate(resolve));

test('a valid stopped draft supplies the same request for keyboard and menu commands', async () => {
  const harness = createHarness({routes: {'POST /api/work/invoke': {body: stopped}}});
  const calls = [];
  const {root, label, mode, start, stop, requests} = setup({async attempt(id, data) {
    calls.push([id, data]);
    const response = await harness.fetch('/api/work/invoke', {method: 'POST'});
    return {state: 'done', result: id === 'partners.start' ? active : await response.json()};
  }});
  button(root, 'Refresh partners').click();
  await settled();
  label.value = 'bad/name';
  label.fire('input');
  assert.ok(start.disabled);
  label.value = 'East';
  label.fire('input');
  mode.value = 'JCMK';
  mode.fire('change');
  assert.match(root.textContent, /Identity preview · JCMK \/ East/);
  const draft = requests['partners.start'];
  start.click();
  await settled();
  assert.deepEqual(calls[1][1], draft);
  assert.ok(label.disabled && mode.disabled && start.disabled);
  stop.click();
  await settled();
  assert.equal(label.disabled, false);
  assert.deepEqual(calls.map(call => call[0]), ['partners.status', 'partners.start', 'partners.stop']);
  assert.equal(harness.calls.length, 3);
});

test('a late result cannot reappear after access changes or unmount', async () => {
  for (const closed of [true, false]) {
    let resolve;
    const {root, view, refresh} = setup({attempt: () => new Promise(done => { resolve = done; })});
    refresh.click();
    if (closed) view.unmount();
    else view.update({revision: 2, status: 'stale'});
    resolve({state: 'done', result: active});
    await settled();
    assert.doesNotMatch(root.textContent, /East|Piglet/);
  }
});

test('an unreadable reply clears previous contact evidence', async () => {
  let reply = {state: 'done', result: active};
  const {refresh, root, stop} = setup({attempt: async () => reply});
  refresh.click();
  await settled();
  assert.match(root.textContent, /East/);
  reply = {state: 'unknown'};
  stop.click();
  await settled();
  assert.match(root.textContent, /Session unknown/);
  assert.doesNotMatch(root.textContent, /Piglet/);
});
