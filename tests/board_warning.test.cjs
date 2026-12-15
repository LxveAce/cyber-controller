const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { fakeDocument } = require('./fake_dom.cjs');
const { scripts, template } = require('./reform_views.cjs');

const source = scripts().get('views/device-gate.js');

function page() {
  const document = fakeDocument();
  const nodes = {};
  document.getElementById = id =>
    (nodes[id] = nodes[id] || Object.assign(document.createElement('div'), { id, querySelector: () => null }));
  const window = { confirm: () => true };
  const state = { gates: [], app_work: [] };
  const calls = [];
  const ctx = {
    selectedPort: 'COM7', lastDevices: [{ port: 'COM7', connected: true }],
    getJSON: async () => state, ensureSocket: () => null,
    connectionText: () => '', refreshDevices: () => {}, setDevMsg: () => {},
    postForAnswer: async (url, body) => {
      calls.push([url, body]);
      state.app_work = [];
      return { ok: true };
    },
  };
  vm.runInNewContext(source, { window, document });
  window.CCViews['device-gate'](ctx);
  return { ctx, state, calls, element: id => document.getElementById(id) };
}

test('standing board note follows the current safety answer and its acknowledgement', async () => {
  const p = page();
  const line = p.element('sel-app-work');
  const button = p.element('sel-app-work-aside');
  await p.ctx.refreshSafetyState();
  assert.equal(line.hidden, true);
  assert.equal(button.hidden, true);
  p.state.app_work = [{ port: 'COM7', words: 'Started by this app at noon, not seen to stop. The app sent a stop at 12:01 UTC without a confirmed answer.' }];
  await p.ctx.refreshSafetyState();
  assert.equal(line.hidden, false);
  assert.match(line.textContent, /not seen to stop/);
  assert.match(line.textContent, /12:01 UTC/);
  assert.doesNotMatch(line.textContent, /\brunning\b|\bstopped\b/i);
  assert.equal(button.hidden, false);
  button.fire('click');
  for (let i = 0; i < 12; i++) await Promise.resolve();
  assert.equal(line.hidden, true);
  assert.equal(line.textContent, '');
  assert.equal(p.calls.length, 1);
  assert.equal(p.calls[0][0], '/api/arm/remove-warning');
  assert.equal(p.calls[0][1].port, 'COM7');
});

test('the gate shows the same server words without an extra request', async () => {
  const p = page();
  p.state.gates = [{ port: 'COM7', prompt: '', notice: '', sure: true }];
  p.state.app_work = [{ port: 'COM7', words: 'Started by this app at noon, not seen to stop.' }];
  await p.ctx.refreshSafetyState();
  assert.equal(p.element('gate-app-work').textContent, p.element('sel-app-work').textContent);
  assert.equal(p.element('gate-app-work').hidden, false);
  assert.match(template(), /id="sel-app-work"/);
  assert.match(template(), /id="gate-app-work"/);
});
