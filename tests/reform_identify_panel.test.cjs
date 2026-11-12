// The Selected Device card for a connected board: unknown, gated or identified. An unknown board
// gets the Identify button, which asks the server to probe it. Nothing is sent to it before that.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  // Native file bridge', start);
assert(start >= 0 && end > start);
const template = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/reform.html'), 'utf8');

async function settle() { for (let n = 0; n < 16; n++) await Promise.resolve(); }

const PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.";
const GATE = { port: 'COM7', prompt: PROMPT, notice: '', attempts_left: 2 };

function page({ gates = [], replies = [] } = {}) {
  const elements = {};
  const element = id => (elements[id] = elements[id] || {
    id, hidden: true, disabled: false, textContent: '', value: '', listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; } });
  const posts = [], messages = [], refreshes = [];
  const pending = [];
  const context = vm.createContext({
    Number, Array,
    document: { getElementById: element },
    selectedPort: 'COM7',
    safetyState: { armed: false, armed_rules: [], gates },
    refreshArmed: () => {},
    setDevMsg: (text, isErr) => messages.push(isErr ? { error: text } : text),
    getJSON: () => Promise.resolve({ gates: context.serverGates }),
    refreshDevices: () => { refreshes.push(true); return Promise.resolve(); },
    postForAnswer: (url, body) => {
      posts.push({ url, body });
      const reply = replies.shift();
      if (reply === 'hold') return new Promise(resolve => pending.push(resolve));
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    },
    serverGates: gates,
  });
  vm.runInContext(source.slice(start, end), context);
  return { context, element, posts, messages, refreshes, pending,
    click: () => element('identify-run').listeners.click() };
}

const board = (state, extra = {}) => ({ port: 'COM7', connected: true, port_state: state, ...extra });

test('each state of a connected board has its own text', () => {
  const p = page();
  assert.equal(p.context.connectionText(board('unknown')), 'Connected. Not identified yet.');
  assert.equal(p.context.connectionText(board('gated')),
    "Connected. Waiting at its Dead Man's Switch prompt.");
  assert.equal(p.context.connectionText(board('identified', { health: 'alive' })),
    'Connected at last read · Last probe: responded');
  assert.equal(p.context.connectionText(board('unknown', { health: 'no-reply' })),
    'Connected. Not identified yet. · Last probe: no reply');
  assert.equal(p.context.connectionText({ port: 'COM7', connected: false, port_state: null }),
    'Disconnected at last read');
});

test('the Identify panel shows for an unknown board only', () => {
  const p = page();
  p.context.renderIdentifyPanel(board('unknown'));
  assert.equal(p.element('identify-panel').hidden, false);
  for (const dev of [board('identified'), board('gated'), null,
    { port: 'COM7', connected: false, port_state: null }]) {
    p.context.renderIdentifyPanel(dev);
    assert.equal(p.element('identify-panel').hidden, true);
  }
});

test('a board at its prompt gets the unlock panel, never the Identify button', () => {
  const p = page({ gates: [GATE] });
  p.context.renderIdentifyPanel(board('unknown'));   // a stale device row: the gate still wins
  assert.equal(p.element('identify-panel').hidden, true);
  p.context.renderGatePanel();
  assert.equal(p.element('gate-panel').hidden, false);
});

test('Identify posts to the identify route once and reports the firmware', async () => {
  const p = page({ replies: ['hold'] });
  p.context.renderIdentifyPanel(board('unknown'));
  p.click();
  p.click();                                         // a second press while the first is out
  assert.deepEqual(JSON.parse(JSON.stringify(p.posts)),
    [{ url: '/api/device/identify', body: { port: 'COM7' } }]);
  assert.equal(p.element('identify-run').disabled, true);
  assert.equal(p.element('identify-status').textContent, 'Asking COM7 what it runs…');

  p.pending[0]({ ok: true, status: 200, data: { identified: true, alive: true, firmware: 'marauder' } });
  await settle();
  assert.deepEqual(p.messages, ['identified COM7 as marauder']);
  assert.equal(p.refreshes.length, 1);
  assert.equal(p.element('identify-run').disabled, false);
});

test('an answer that proves nothing says the board is still not identified', async () => {
  const p = page({ replies: [{ ok: true, status: 200, data: { identified: false, alive: true } }] });
  p.click();
  await settle();
  assert.match(p.element('identify-status').textContent, /answered, but not with anything that says what it runs/);
  assert.deepEqual(p.messages, []);
});

test('a board that stays silent is told apart from one that answered', async () => {
  const p = page({ replies: [{ ok: true, status: 200, data: { identified: false, alive: false } }] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent,
    'The board did not answer. One command was sent and nothing more.');
});

test('a 409 from a gated board shows the unlock panel with what the server said', async () => {
  const error = "COM7 answered from its Dead Man's Switch prompt. The command that was sent may " +
    'have counted as a failed attempt. Unlock the board before sending anything else.';
  const p = page({ replies: [{ ok: false, status: 409, data: { gated: true, error, gate: GATE } }] });
  p.context.renderIdentifyPanel(board('unknown'));
  p.context.serverGates = [GATE];
  p.click();
  await settle();
  assert.deepEqual(p.messages, [{ error }]);
  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-prompt').textContent, PROMPT);
  assert.equal(p.element('identify-status').textContent, '');
  assert.equal(p.refreshes.length, 1);
});

test('a refusal that is not a gate shows its reason beside the button', async () => {
  const p = page({ replies: [{ ok: false, status: 400, data: { error: 'No active connection on COM7' } }] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent, 'No active connection on COM7');
  assert.equal(p.element('identify-run').disabled, false);
});

test('a failed request claims nothing about what the board received', async () => {
  const p = page({ replies: [new Error('network')] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent,
    'The request failed. Nothing is known about what the board received.');
  assert.equal(p.element('identify-run').disabled, false);
});

test('the connect line says whether anything was sent', () => {
  const p = page();
  assert.equal(p.context.connectMessage('COM7', { gate: GATE }),
    "connected COM7. It is waiting at its Dead Man's Switch prompt, so nothing was sent to it.");
  assert.equal(p.context.connectMessage('COM7', { identified: true, firmware: 'marauder' }),
    'connected COM7. Identified as marauder.');
  assert.equal(p.context.connectMessage('COM7', { identified: false, firmware: '' }),
    'connected COM7. Not identified yet, and nothing was sent to it.');
});

test('the page carries the panel, and the same warning beside the button and the setting', () => {
  const warning = "Sends commands to the board. On a board waiting at a Dead Man's Switch prompt " +
    'they can count as failed password attempts, so unlock it first.';
  assert.equal(template.split(warning).length - 1, 2);
  for (const id of ['identify-panel', 'identify-run', 'identify-status', 'identify-warning',
    'set-identify-on-connect', 'set-identify-note']) {
    assert(template.includes('id="' + id + '"'), id);
  }
  assert(template.includes('Identify boards as soon as they connect'));
  assert.match(template, /id="identify-panel"[^>]*hidden/);
});
