// An unlock whose write broke may have reached the gate and counted. The server says so for the
// port in the safety state until the board answers an unlock of it. The page shows those words
// outside the gate panel, which goes with the connection: whichever board is selected, after a
// reload and on a second page, with the port's connection as the device list last read it, and
// always as text.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { devicePanels } = require("./reform_views.cjs");
const source = devicePanels();
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  Object.assign(ctx, { connectionText', start);
assert(start >= 0 && end > start);
const html = require("./reform_views.cjs").template();

async function settle() { for (let n = 0; n < 12; n++) await Promise.resolve(); }

const PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.";
const WORDS = "The password may have reached the Dead Man's Switch gate on COM3, and the gate may " +
  'have counted it as a wrong attempt.';
const waiting = { port: 'COM3', prompt: PROMPT, notice: '', attempts_left: null, erase_asked: false };
const said = (port = 'COM3', words = WORDS) => ({ port, words });

// A page with stand-ins for its elements. `server.state` is what /api/safety-state answers, or
// an Error for a read that fails.
function page({ state, devices = [], selected = 'COM3', unlock = [] } = {}) {
  const elements = {}, markup = [], posts = [];
  const element = id => (elements[id] = elements[id] || {
    id, hidden: true, textContent: '', value: '', listeners: {},
    set innerHTML(value) { markup.push([id, value]); },
    addEventListener(type, fn) { this.listeners[type] = fn; } });
  const server = { state };
  const context = vm.createContext({
    Number, Array,
    document: { getElementById: element },
    selectedPort: selected,
    lastDevices: devices,
    safetyState: { gates: [] },
    window: { confirm: () => true },
    refreshArmed: () => {},
    refreshDevices: () => Promise.resolve(),
    setDevMsg: () => {},
    getJSON: () => server.state instanceof Error ? Promise.reject(server.state) : Promise.resolve(server.state),
    postForAnswer: () => { posts.push(true); return Promise.resolve(unlock.shift()); },
  });
  context.ctx = context;
  vm.runInContext(source.slice(start, end), context);
  const submit = password => {
    element('gate-password').value = password;
    element('gate-panel').listeners.submit({ preventDefault() {} });
  };
  return { context, element, server, submit, markup, posts };
}
const line = p => [p.element('unlock-not-known').hidden, p.element('unlock-not-known').textContent];

test('the warning an unlock may have counted is still readable after the gate panel goes', async () => {
  const p = page({ state: { gates: [waiting], standings: { COM3: 'as shown' } },
    devices: [{ port: 'COM3', connected: true, port_state: 'gated' }],
    unlock: [{ ok: false, status: 502, data: { status: 'unknown', error: WORDS } }] });
  await p.context.refreshSafetyState();
  p.server.state = { gates: [], unlocks_not_known: [said()] };
  p.context.lastDevices = [{ port: 'COM3', connected: false }];

  p.submit('hunter2');
  await settle();
  assert.equal(p.posts.length, 1);

  assert.equal(p.element('gate-panel').hidden, true);
  assert.deepEqual(line(p), [false, 'COM3 · Disconnected at last read\n' + WORDS]);
  assert.equal(p.element('gate-status').textContent, '', 'the panel no longer holds the words');
});

test('while the words cannot be read from the server they stay in the panel', async () => {
  const p = page({ state: { gates: [waiting], standings: { COM3: 'as shown' } },
    unlock: [{ ok: false, status: 502, data: { status: 'unknown', error: WORDS } }] });
  await p.context.refreshSafetyState();
  p.server.state = new Error('the read failed');

  p.submit('hunter2');
  await settle();
  assert.equal(p.posts.length, 1);

  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-status').textContent, WORDS);
});

test('the words are shown with no gate in the state and with another board or none selected', async () => {
  for (const selected of ['LPT1', null]) {
    const p = page({ state: { gates: [], unlocks_not_known: [said()] }, selected,
      devices: [{ port: 'COM3', connected: false }, { port: 'LPT1', connected: true, port_state: 'identified' }] });
    await p.context.refreshSafetyState();
    assert.equal(p.element('gate-panel').hidden, true);
    assert.deepEqual(line(p), [false, 'COM3 · Disconnected at last read\n' + WORDS], String(selected));
  }
});

test('a page loaded again shows the words the server keeps', async () => {
  const state = { gates: [waiting], unlocks_not_known: [said()] };
  const devices = [{ port: 'COM3', connected: true, port_state: 'gated' }];
  const first = page({ state, devices });
  await first.context.refreshSafetyState();
  const again = page({ state, devices });
  await again.context.refreshSafetyState();
  const shown = [false, "COM3 · Connected. Waiting at its Dead Man's Switch prompt.\n" + WORDS];
  assert.deepEqual(line(first), shown);
  assert.deepEqual(line(again), shown);
});

test('each port is named with its own state, and a port the list does not hold says so', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [said(), said('LPT1', 'Other words.')] },
    devices: [{ port: 'COM3', connected: true, port_state: 'unknown' }] });
  await p.context.refreshSafetyState();
  assert.deepEqual(line(p), [false, 'COM3 · Connected. Not identified yet.\n' + WORDS + '\n\n' +
    'LPT1 · Not in the device list at last read\nOther words.']);
});

test('a port name with markup in it is shown as its characters', async () => {
  const port = '<img src=x onerror=alert(1)>';
  const p = page({ state: { gates: [], unlocks_not_known: [said(port, 'Words about ' + port + '.')] } });
  await p.context.refreshSafetyState();
  assert.deepEqual(p.markup, []);
  assert.deepEqual(line(p), [false, port + ' · Not in the device list at last read\nWords about ' + port + '.']);
});

test('a read that fails keeps the words, and a state that holds none takes them away', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [said()] } });
  await p.context.refreshSafetyState();
  p.server.state = new Error('the read failed');
  await p.context.refreshSafetyState();
  assert.deepEqual(line(p), [false, 'COM3 · Not in the device list at last read\n' + WORDS]);

  p.server.state = { gates: [], unlocks_not_known: [] };
  await p.context.refreshSafetyState();
  assert.deepEqual(line(p), [true, '']);
});

test('a list that is not a list shows no line and the lamp is still read', async () => {
  for (const list of ['COM3', { port: 'COM3', words: WORDS }, 3]) {
    const p = page({ state: { gates: [], unlocks_not_known: list } });
    let lamps = 0;
    p.context.refreshArmed = () => { lamps += 1; };
    await assert.doesNotReject(p.context.refreshSafetyState());
    assert.deepEqual(line(p), [true, ''], JSON.stringify(list));
    assert.equal(lamps, 1);
  }
});

// Answers whose list is not a list of objects each with a text port and text words.
const MALFORMED = {
  'no list': undefined, 'a text': 'COM3', 'a number': 3, 'one entry, not in a list': said(),
  'a null entry': [null], 'a number entry': [12], 'a false entry': [false], 'a text entry': ['COM3'],
  'an entry with no words': [{ port: 'COM3' }], 'an entry with no port': [{ words: WORDS }],
  'a port that is a number': [{ port: 3, words: WORDS }], 'words that are null': [{ port: 'COM3', words: null }],
  'a good entry and a null one': [said('COM9', 'Other words.'), null],
};

test('an answer not of the server\'s shape keeps the words shown and the lamp is still read', async () => {
  for (const [name, list] of Object.entries(MALFORMED)) {
    const p = page({ state: { gates: [], unlocks_not_known: [said()] } });
    let lamps = 0;
    p.context.refreshArmed = () => { lamps += 1; };
    await p.context.refreshSafetyState();
    p.server.state = { gates: [], unlocks_not_known: list };
    await assert.doesNotReject(p.context.refreshSafetyState(), name);
    assert.deepEqual(line(p), [false, 'COM3 · Not in the device list at last read\n' + WORDS], name);
    assert.equal(lamps, 2, name);
  }
});

test('a list of the server\'s shape after one that was not is taken', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [said()] } });
  await p.context.refreshSafetyState();
  p.server.state = { gates: [], unlocks_not_known: [null] };
  await p.context.refreshSafetyState();
  p.server.state = { gates: [], unlocks_not_known: [said('COM9', 'Other words.')] };
  await p.context.refreshSafetyState();
  assert.deepEqual(line(p), [false, 'COM9 · Not in the device list at last read\nOther words.']);
  p.server.state = { gates: [], unlocks_not_known: [] };
  await p.context.refreshSafetyState();
  assert.deepEqual(line(p), [true, '']);
});

test('the panel of a board at its prompt is as before, element for element', async () => {
  const p = page({ state: { gates: [{ ...waiting, attempts_left: 1, notice: 'suicide-gate: wrong. attempts left: 1' }],
    unlocks_not_known: [] } });
  await p.context.refreshSafetyState();
  const shown = ['gate-panel', 'gate-title-text', 'gate-lead', 'gate-prompt', 'gate-entry', 'gate-erase',
    'gate-attempts', 'gate-status', 'gate-password'].map(id => [id, p.element(id).hidden, p.element(id).textContent,
    p.element(id).value]);
  assert.deepEqual(shown, [
    ['gate-panel', false, '', ''],
    ['gate-title-text', true, "This board is waiting at its Dead Man's Switch prompt.", ''],
    ['gate-lead', true, 'Nothing is sent to it until it is unlocked. The board printed:', ''],
    ['gate-prompt', true, PROMPT + '\nsuicide-gate: wrong. attempts left: 1', ''],
    ['gate-entry', false, '', ''],
    ['gate-erase', true, '', ''],
    ['gate-attempts', true, 'The firmware reports 1 attempt left.', ''],
    ['gate-status', true, '', ''],
    ['gate-password', true, '', ''],
  ]);
  assert.deepEqual(line(p), [true, '']);
});

test('the line sits in the selected device card, outside the gate panel and the selected body', () => {
  const card = html.slice(html.indexOf('id="selected-device-card"'), html.indexOf('id="sel-empty"'));
  assert.match(card, /<div class="kv wrap-value" id="unlock-not-known" role="status" hidden /);
  const body = html.slice(html.indexOf('id="sel-body"'), html.indexOf('id="identify-panel"'));
  assert.equal(body.includes('unlock-not-known'), false);
});
