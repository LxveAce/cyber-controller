'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { fakeDocument, button, byId, tagged } = require('./fake_dom.cjs');
const { createHarness } = require('./workspace/harness.cjs');
const workspace = path.resolve(__dirname, '../src/ui/web/workspace');
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const base = 'pages/devices/scanner-nodes';
const manifest = require(path.join(workspace, base + '.json'));
const extension = require(path.join(workspace, base, 'runs.json'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const { createDocuments } = require(path.join(workspace, 'kit/documents.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));

const east = 'aaaa00000001';
const west = 'bbbb00000002';
const run = {
  running: true, session_id: '04',
  nodes: {
    [east]: { version: 3, plan_state: 'accepted', run_state: 'run' },
    [west]: { version: 3, plan_state: 'rejected:busy', run_state: 'idle' },
  },
};
const state = {
  available: true, loaded: true, links: [], candidates: [], run,
  nodes: [
    { id: east, name: 'East', saved: true, link_state: 'ready', health: { last_sweep_ms: 90, sweeps: 6 } },
    { id: west, name: 'West', saved: true, link_state: 'ready', health: { last_sweep_ms: 80, sweeps: 4 } },
  ],
};
const fixture = { synthetic: true, state,
  previews: [{ country: 'US', plans: { [east]: { version: 4, channels: [1, 6] } } }] };
const fixtures = { routes: { 'POST /api/work/invoke': { body: state } } };

function setup(overrides = {}, harness = createHarness(fixtures)) {
  const root = fakeDocument().createElement('div');
  let mount;
  vm.runInNewContext(read(base + '/runs.js'), {
    WorkspaceRoutes: { registerExtension(slug, name, fn) {
      assert.equal(slug, manifest.slug);
      assert.equal(name, extension.name);
      mount = fn;
    } },
  });
  const view = mount(root, { documentId: 'desk', revision: 1, role: 'viewer', fixture,
    invoke: assert.fail, ...overrides });
  return { root, view, harness };
}

test('the tab pair moves focus and reviews the next plan without sending anything', () => {
  const { root, view, harness } = setup();
  const plan = button(root, 'Plan preview');
  const runs = button(root, 'Runs');
  function check(selected, other) {
    const panel = byId(root, selected.getAttribute('aria-controls'));
    assert.equal(selected.getAttribute('role'), 'tab');
    assert.equal(selected.getAttribute('aria-selected'), 'true');
    assert.equal(other.getAttribute('aria-selected'), 'false');
    assert.equal(selected.tabIndex, 0);
    assert.equal(other.tabIndex, -1);
    assert.equal(panel.getAttribute('role'), 'tabpanel');
    assert.equal(panel.getAttribute('aria-labelledby'), selected.id);
    assert.ok(panel.shown);
    assert.ok(!byId(root, other.getAttribute('aria-controls')).shown);
    assert.equal(root.ownerDocument.activeElement, selected);
    return panel;
  }
  assert.ok(!runs.fire('keydown', { key: 'Home', ctrlKey: true }).prevented);
  assert.ok(runs.fire('keydown', { key: 'ArrowRight' }).prevented);
  const draft = check(plan, runs);
  assert.match(draft.textContent, /Nothing is sent/);
  assert.match(draft.textContent, /Plan 4/);
  assert.doesNotMatch(draft.textContent, /Accepted|Rejected/);
  plan.fire('keydown', { key: 'ArrowLeft' });
  const report = check(runs, plan);
  assert.match(report.textContent, /TX.*active scan sends probe requests/);
  assert.match(report.textContent, /East.*Accepted.*West.*Rejected · busy/);
  assert.doesNotMatch(report.textContent, /Plan 4/);
  runs.fire('keydown', { key: 'Home' });
  check(plan, runs);
  plan.fire('keydown', { key: 'End' });
  check(runs, plan);
  assert.deepEqual(harness.calls, []);
  view.unmount();
  assert.equal(root.textContent, '');
});

test('the Drive link opens the owner and returning to Scanner nodes does not replay a run', () => {
  const harness = createHarness(fixtures);
  const host = new EventTarget();
  host.location = new URL('https://workspace.invalid/work/devices/scanner-nodes');
  host.history = { replaceState() {}, pushState() {} };
  const router = createRouter(routes, {
    authorize: (slug, refs) => slug === 'scanner-nodes' || (slug === 'drive' && refs.run === '04'),
  });
  let scanner;
  const documents = createDocuments({ host, router, documentId: 'desk', revision: 1 }, snapshot => {
    scanner?.view.unmount();
    scanner = snapshot.pageType === 'scanner-nodes' ? setup({ revision: snapshot.revision }, harness) : null;
  });
  const original = scanner.root;
  const owner = tagged(original, 'a').find(link => link.shown);
  assert.match(owner.textContent, /recording 04/);
  assert.ok(documents.navigate(owner.href));
  assert.equal(original.textContent, '');
  assert.equal(documents.snapshot().route.href, '/work/capture/drive?run=04');
  assert.ok(documents.activate('desk'));
  assert.equal(documents.snapshot().pageType, 'scanner-nodes');
  const { root } = scanner;
  assert.notEqual(root, original);
  assert.match(root.textContent, /Running.*recording 04/);
  button(root, 'Plan preview').click();
  button(root, 'Runs').click();
  assert.equal(tagged(root, 'table').length, 1);
  assert.deepEqual(harness.calls, []);
  documents.destroy();
});

test('only the current report supplies responses and recording identity', () => {
  const { root, view } = setup();
  const report = { running: null, session_id: '../04?run=wrong',
    nodes: { [west]: { plan_state: 'sent' }, absent: null } };
  view.update({ fixture: { synthetic: true, state: { run: report,
    nodes: [{ id: west, name: '<img>', health: { plan_state: 'accepted' } }] } } });
  assert.match(root.textContent, /Run state unknown.*Recording unknown.*<img>.*Sent.*absent.*Unknown/);
  assert.doesNotMatch(root.textContent, /Accepted|Rejected|East|wrong/);
  assert.equal(tagged(root, 'img').length, 0);
  assert.equal(tagged(root, 'a').filter(a => a.shown).length, 0);
  view.update({ fixture: { synthetic: true, state: { run: { running: false, session_id: null, nodes: {} } } } });
  assert.match(root.textContent, /Idle.*No recording linked.*No board responses/);
  view.update({ fixture: { state } });
  assert.doesNotMatch(root.textContent, /East|04/);
  view.update({ fixture, status: 'stale' });
  assert.match(root.textContent, /Stale report/);
  view.update({ status: 'denied' });
  assert.doesNotMatch(root.textContent, /East|04|Plan 4/);
  view.update({ status: 'ready' });
  assert.doesNotMatch(root.textContent, /East|04/);
  view.update({ fixture, role: 'guest' });
  assert.match(root.textContent, /Access denied/);
  assert.doesNotMatch(root.textContent, /East|04/);
});

test('refresh only reads status on request and a late reply cannot restore revoked data', async () => {
  const harness = createHarness(fixtures);
  const invoke = async (id, request) => {
    assert.equal(id, 'scanners.runStatus');
    assert.deepEqual(Object.keys(request), []);
    return (await harness.fetch('/api/work/invoke', { method: 'POST' })).json();
  };
  const { root, view } = setup({ fixture: null, connected: true, invoke }, harness);
  button(root, 'Plan preview').click();
  button(root, 'Runs').click();
  assert.deepEqual(harness.calls, []);
  const refresh = button(root, 'Refresh status');
  refresh.click();
  refresh.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(root.textContent, /Running.*Accepted/);
  button(root, 'Plan preview').click();
  button(root, 'Runs').click();
  assert.deepEqual(harness.calls.map(call => call.key), ['POST /api/work/invoke']);
  view.update({ invoke: async () => undefined });
  refresh.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(root.textContent, /Run status unavailable/);
  assert.doesNotMatch(root.textContent, /East|04|Accepted/);
  let reply;
  view.update({ invoke: () => new Promise(resolve => { reply = resolve; }) });
  refresh.click();
  view.update({ status: 'denied' });
  reply(state);
  await new Promise(resolve => setImmediate(resolve));
  assert.doesNotMatch(root.textContent, /East|04|Accepted/);
  assert.equal(button(root, 'Refresh status'), undefined);
});
