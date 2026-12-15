// The Selected Device card for a connected board: unknown, gated or identified. An unknown board
// gets the Identify button, which asks the server to probe it. Nothing is sent to it before that.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { devicePanels } = require("./reform_views.cjs");
const source = devicePanels();
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  Object.assign(ctx, { connectionText', start);
assert(start >= 0 && end > start);
const template = require("./reform_views.cjs").template();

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
  context.ctx = context;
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

test('Identify shows the route note as plain text', async () => {
  const note = 'The port reports DTR high. <img src=x onerror=alert(1)>';
  const p = page({ replies: [{ ok: true, status: 200,
    data: { identified: false, alive: false, note } }] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent, note);
  assert.deepEqual(p.messages, []);
});

test('a named answer also shows its note', async () => {
  const note = 'The name remains unproven. <img src=x>';
  const p = page({ replies: [{ ok: true, status: 200,
    data: { identified: true, alive: true, firmware: 'marauder', note } }] });
  p.click();
  await settle();
  assert.deepEqual(p.messages, ['identified COM7 as marauder. ' + note]);
  assert.equal(p.element('identify-status').textContent, note);
});

test('a contested answer shows both core names and refuses to choose', async () => {
  const note = 'COM7 printed lines that name both Marauder and Bruce. The app took neither.';
  const p = page({ replies: [{ ok: true, status: 200,
    data: { identified: false, alive: true, firmware: '', note, not_sure: 'two' } }] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent,
    note + ' The app cannot tell which firmware answered.');
  assert.deepEqual(p.messages, []);
});

test('an overtaken answer names the other action and allows another press', async () => {
  const note = 'Another identify of this port started after this one and took its place.';
  const p = page({ replies: [{ ok: false, status: 409,
    data: { note, overtaken: true, sent: 0 } }] });
  p.click();
  await settle();
  assert.equal(p.element('identify-status').textContent, note + ' You may press Identify again.');
  assert.equal(p.element('identify-run').disabled, false);
  assert.deepEqual(p.messages, []);
});

test('a connect probe keeps its note beside the outcome', () => {
  const p = page();
  const note = 'The name remains unproven.';
  const named = p.context.connectMessage('COM7', {
    identified: true, firmware: 'marauder', probe: { sent: 1, note } });
  assert.equal(named, 'connected COM7. Identified as marauder. ' + note);
  const contested = p.context.connectMessage('COM7', {
    identified: false, probe: { sent: 1, alive: true, note: 'Both Marauder and Bruce answered.', not_sure: 'two' } });
  assert.match(contested, /Both Marauder and Bruce answered/);
  assert.match(contested, /cannot tell which firmware/);
  const overtaken = p.context.connectMessage('COM7', {
    identified: false, probe: { sent: 0, stale: true, overtaken: true,
      note: 'Another identify took its place.' } });
  assert.match(overtaken, /overtook Identify/);
  assert.match(overtaken, /press Identify again/);
  assert.match(overtaken, /before it sent a command/);
  const renamed = p.context.connectMessage('COM7', {
    identified: true, firmware: 'marauder', probe: { sent: 0, stale: true, overtaken: true,
      note: 'Another identify took its place.' } });
  assert.match(renamed, /current connection is identified as marauder/);
  assert.match(renamed, /overtook Identify/);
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

test('the connect line says nothing was sent only when nothing was', () => {
  const p = page();
  const say = reply => p.context.connectMessage('COM7', reply);
  // No probe ran: the connect only listened.
  assert.equal(say({ gate: GATE, probe: null }),
    "connected COM7. It is waiting at its Dead Man's Switch prompt, so nothing was sent to it.");
  assert.equal(say({ identified: false, firmware: '', probe: null }),
    'connected COM7. Not identified yet. Connecting sent it nothing.');
  assert.equal(say({ identified: true, firmware: 'marauder', probe: { sent: 2, alive: true } }),
    'connected COM7. Identified as marauder.');
});

test('a connect that asked the board never claims it sent nothing', () => {
  const p = page();
  const say = reply => p.context.connectMessage('COM7', reply);
  const silent = say({ identified: false, probe: { sent: 1, alive: false, gated: false } });
  const unproven = say({ identified: false, probe: { sent: 2, alive: true, gated: false } });
  const gated = say({ gate: GATE, probe: { sent: 1, alive: false, gated: true } });
  assert.equal(silent, 'connected COM7. It was asked what it runs and did not answer. It is not identified.');
  assert.equal(unproven,
    'connected COM7. It was asked what it runs and its answer did not say. It is not identified.');
  assert.match(gated, /answered from its Dead Man's Switch prompt when it was asked what it runs/);
  assert.match(gated, /may have counted as a failed attempt/);
  for (const text of [silent, unproven, gated]) assert(!/nothing|sent it nothing/i.test(text), text);
});

test('a probe whose answer was dropped, or whose outcome is not known, is not called no write', () => {
  const p = page();
  const say = reply => p.context.connectMessage('COM7', reply);
  const dropped = say({ identified: false, probe: { sent: 1, alive: false, gated: false, stale: true } });
  const unknown = say({ identified: false, probe: { sent: null, alive: false, gated: false, stale: false } });
  const gateUnknown = say({ gate: GATE, probe: { sent: null, alive: false, gated: false, stale: false } });
  assert.match(dropped, /was asked what it runs/);
  assert.match(dropped, /answer was dropped/);
  assert.equal(unknown, 'connected COM7. It is not identified. Whether connecting sent it a command is not known.');
  assert.match(gateUnknown, /waiting at its Dead Man's Switch prompt/);
  assert.match(gateUnknown, /Whether connecting sent it a command is not known/);
  for (const text of [dropped, unknown, gateUnknown]) {
    assert(!/nothing was sent|sent it nothing/i.test(text), text);
  }
  // Dropped with nothing written is a known no-write.
  assert.equal(say({ identified: false, probe: { sent: 0, alive: false, gated: false, stale: true } }),
    'connected COM7. Not identified yet. Connecting sent it nothing.');
});

test('the panel for an unknown board makes no claim about what was sent', () => {
  const panel = template.slice(template.indexOf('id="identify-panel"'),
    template.indexOf('id="identify-status"'));
  assert(panel.length > 0);
  assert(!/nothing has been sent|nothing was sent/i.test(panel));
  assert.match(panel, /wait until this board is identified/);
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
