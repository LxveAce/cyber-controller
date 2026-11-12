// The unlock panel for a board waiting at its Dead Man's Switch prompt: it shows what the board
// printed and the attempts left, sends the password exactly once, and never keeps it in the page.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  // Native file bridge', start);
assert(start >= 0 && end > start);

const plain = value => JSON.parse(JSON.stringify(value));
async function settle() { for (let n = 0; n < 12; n++) await Promise.resolve(); }

const PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.";

function page({ gates = [], unlock = [] } = {}) {
  const elements = {};
  const element = id => (elements[id] = elements[id] || { id, hidden: true, textContent: '', value: '', listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; } });
  const posts = [], messages = [], stateReplies = [];
  const serverGates = { current: gates };
  const context = vm.createContext({
    Number, Array,
    document: { getElementById: element },
    selectedPort: 'COM7',
    safetyState: { armed: false, armed_rules: [], gates: [] },
    refreshArmed: () => {},
    setDevMsg: text => messages.push(text),
    getJSON: url => { stateReplies.push(url); return Promise.resolve({ gates: serverGates.current }); },
    postForAnswer: (url, body) => { posts.push({ url, body }); return Promise.resolve(unlock.shift()); },
  });
  vm.runInContext(source.slice(start, end), context);
  const submit = password => {
    element('gate-password').value = password;
    let prevented = false;
    element('gate-panel').listeners.submit({ preventDefault() { prevented = true; } });
    return prevented;
  };
  return { context, element, posts, messages, serverGates, submit, stateReplies };
}

test('the panel is hidden until the selected port is gated', async () => {
  const p = page({ gates: [{ port: 'COM9', prompt: PROMPT, notice: '', attempts_left: null }] });
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-panel').hidden, true);
  p.context.selectedPort = 'COM9';
  p.context.renderGatePanel();
  assert.equal(p.element('gate-panel').hidden, false);
});

test('the panel shows what the board printed and the attempts left', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: 'suicide-gate: wrong. attempts left: 1', attempts_left: 1 }] });
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-prompt').textContent, PROMPT + '\nsuicide-gate: wrong. attempts left: 1');
  assert.equal(p.element('gate-attempts').textContent, 'The firmware reports 1 attempt left.');
});

test('no attempt count is shown when the firmware reports none', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null }] });
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-attempts').textContent, '');
});

test('unlock sends the password once, clears the field, and reports success outside the panel', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null }],
    unlock: [{ ok: true, status: 200, data: { status: 'unlocked', unlocked: true, gate: null } }] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [];

  assert.equal(p.submit('hunter2'), true);
  assert.equal(p.element('gate-password').value, '');
  await settle();
  assert.deepEqual(plain(p.posts), [{ url: '/api/device/gate-unlock', body: { port: 'COM7', password: 'hunter2' } }]);
  assert.deepEqual(p.messages, ['unlocked COM7. Press Identify to find out what it runs.']);
  assert.equal(p.element('gate-panel').hidden, true);
  assert.equal(p.element('gate-status').textContent, '');
});

test('a refused unlock says so and keeps the panel with the new attempt count', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: 2 }],
    unlock: [{ ok: true, status: 200, data: { status: 'refused', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [{ port: 'COM7', prompt: PROMPT, notice: 'suicide-gate: wrong. attempts left: 1', attempts_left: 1 }];

  p.submit('nope');
  await settle();
  assert.equal(p.element('gate-status').textContent, 'The board refused that password.');
  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-attempts').textContent, 'The firmware reports 1 attempt left.');
});

test('silence from the board is reported as silence', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null }],
    unlock: [{ ok: true, status: 200, data: { status: 'no-answer', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.submit('hunter2');
  await settle();
  assert.equal(p.element('gate-status').textContent, 'The board did not answer. It may still be waiting at its prompt.');
});

test('a server refusal is shown and nothing is sent for an empty password', async () => {
  const p = page({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null }],
    unlock: [{ ok: false, status: 409, data: { error: "COM7 is not waiting at a Dead Man's Switch prompt." } }] });
  await p.context.refreshSafetyState();
  p.submit('');
  await settle();
  assert.equal(p.posts.length, 0);
  assert.equal(p.element('gate-status').textContent, "Type the board's password first.");

  p.submit('hunter2');
  await settle();
  assert.equal(p.element('gate-status').textContent, "COM7 is not waiting at a Dead Man's Switch prompt.");
});

test('a late answer to an older state request does not overwrite a newer one', async () => {
  const replies = [];
  const p = page();
  p.context.getJSON = () => new Promise(resolve => replies.push(resolve));
  const first = p.context.refreshSafetyState(), second = p.context.refreshSafetyState();
  replies[1]({ gates: [{ port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null }] });
  await second;
  replies[0]({ gates: [] });
  await first;
  assert.equal(p.element('gate-panel').hidden, false);
});

test('the panel markup has a labelled password field and the wipe warning', () => {
  const html = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/reform.html'), 'utf8');
  const panel = html.slice(html.indexOf('id="gate-panel"'), html.indexOf('</form>', html.indexOf('id="gate-panel"')));
  assert.match(panel, /<label[^>]*for="gate-password"/);
  assert.match(panel, /id="gate-password" type="password"/);
  assert.equal(/id="gate-password"[^>]*\sname=/.test(panel), false);
  assert.match(panel, /Wrong attempts can make the firmware wipe the board\./);
  assert.match(panel, /id="gate-attempts"/);
});
