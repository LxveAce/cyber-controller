// What the Dashboard says of a gate the app is not sure of, and of an unlock its connection ended
// on. A possible gate (`sure` false) is never titled or listed as a prompt: the card and the
// connection line say what the app knows. An unlock the board had not answered when its
// connection ended is shown outside the gate card with a button that dismisses it, and only that
// kind has the button. Every value is shown as text.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { fakeDocument, tagged } = require('./fake_dom.cjs');
const { devicePanels, scripts, template } = require('./reform_views.cjs');

const source = devicePanels();
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  Object.assign(ctx, { connectionText', start);
assert(start >= 0 && end > start);

async function settle() { for (let n = 0; n < 12; n++) await Promise.resolve(); }

const PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.";
const AT_PROMPT = "Connected. Waiting at its Dead Man's Switch prompt.";
const MAY_BE = "Connected. It may be at its Dead Man's Switch gate. The app has not seen a prompt it can be sure of.";
const WHY = "COM3 has not shown a new Dead Man's Switch prompt since the link changed. Wait for the " +
  "board's next output. Disconnect and connect again if it stays silent.";
const WORDS = "The password went to the Dead Man's Switch gate on COM3, and the connection ended " +
  'before the board answered.';
const DISMISS = '/api/device/gate-unlock/dismiss';
const prompt = { port: 'COM3', prompt: PROMPT, notice: '', attempts_left: null, erase_asked: false, sure: true, why: '' };
const possible = { ...prompt, prompt: '', notice: 'The link changed.', sure: false, why: WHY };
const gated = { port: 'COM3', connected: true, port_state: 'gated' };
const kept = (port = 'COM3', words = WORDS) => ({ port, words, can_dismiss: true });

// The gate and identify views share a document. `server.state` supplies
// /api/safety-state and `answers` holds the POST replies in order.
function page({ state, devices = [], selected = 'COM3', answers = [] } = {}) {
  const document = fakeDocument(), nodes = {}, posts = [], messages = [];
  document.getElementById = id => (nodes[id] = nodes[id] || Object.assign(document.createElement('div'), { id }));
  const server = { state };
  const context = vm.createContext({
    Number, Array, document,
    selectedPort: selected,
    lastDevices: devices,
    safetyState: { gates: [] },
    window: { confirm: () => true },
    refreshArmed() {},
    refreshDevices: () => Promise.resolve(),
    setDevMsg: (text, isError) => messages.push([text, !!isError]),
    getJSON: () => server.state instanceof Error ? Promise.reject(server.state) : Promise.resolve(server.state),
    postForAnswer: (url, body) => { posts.push([url, body]); return Promise.resolve(answers.shift()); },
  });
  context.ctx = context;
  vm.runInContext(source.slice(start, end), context);
  const text = id => document.getElementById(id).textContent;
  return { context, server, posts, messages, text, element: document.getElementById,
    buttons: () => tagged(document.getElementById('unlock-dismiss'), 'button') };
}

test('a prompt the app is sure of is titled as a prompt', async () => {
  const p = page({ state: { gates: [prompt] }, devices: [gated] });
  await p.context.refreshSafetyState();
  assert.equal(p.text('gate-title-text'), "This board is waiting at its Dead Man's Switch prompt.");
  assert.equal(p.text('gate-lead'), 'Nothing is sent to it until it is unlocked. The board printed:');
});

test('a possible gate is titled as possible and says what the app knows', async () => {
  const p = page({ state: { gates: [possible] }, devices: [gated] });
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.text('gate-title-text'),
    "This board may be at its Dead Man's Switch gate. The app has not seen a prompt it can be sure of.");
  assert.equal(p.text('gate-lead'), WHY + ' Nothing is sent to it while the app cannot tell. The board printed:');
  assert.equal(p.text('gate-title-text').includes('waiting at its'), false);
});

test('what an unlock came to is cleared when a prompt becomes a possible gate', async () => {
  const p = page({ state: { gates: [prompt] }, devices: [gated] });
  await p.context.refreshSafetyState();
  p.element('gate-status').textContent = 'The board refused that password.';
  p.server.state = { gates: [possible] };
  await p.context.refreshSafetyState();
  assert.equal(p.text('gate-status'), '');
});

test('the connection line reads the gate the server lists, never the device list alone', async () => {
  const p = page({ state: { gates: [prompt] }, devices: [gated] });
  assert.equal(p.context.connectionLine(gated),
    "Connected. A Dead Man's Switch gate is up. The app has not read what it knows of it yet.");
  await p.context.refreshSafetyState();
  assert.equal(p.context.connectionLine(gated), AT_PROMPT);

  p.server.state = { gates: [possible] };
  await p.context.refreshSafetyState();
  assert.equal(p.context.connectionLine(gated), MAY_BE);
  assert.equal(p.context.connectionLine({ ...gated, health: 'no-reply' }), MAY_BE + ' · Last probe: no reply');

  p.server.state = { gates: [{ ...prompt, relay: true, sure: false, why: 'A node.' }] };
  await p.context.refreshSafetyState();
  assert.equal(p.context.connectionLine(gated), MAY_BE);

  p.server.state = { gates: [{ ...prompt, erase_asked: true }] };
  await p.context.refreshSafetyState();
  assert.equal(p.context.connectionLine(gated), 'Connected. Asking for its password to confirm an erase.');
});

test('a board that is at no gate keeps its connection line', () => {
  const p = page({ state: { gates: [] } });
  for (const dev of [{ port: 'COM3', connected: false, port_state: 'gated' },
    { port: 'COM3', connected: true, port_state: 'unknown' },
    { port: 'COM3', connected: true, port_state: 'identified', health: 'alive' }]) {
    assert.equal(p.context.connectionLine(dev), p.context.connectionText(dev));
  }
});

test('an unlock the connection ended on is shown with a button that dismisses it', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [kept()] },
    devices: [{ port: 'COM3', connected: false }], answers: [{ ok: true, status: 200, data: { dismissed: true } }] });
  await p.context.refreshSafetyState();
  assert.equal(p.text('unlock-not-known'), 'COM3 · Disconnected at last read\n' + WORDS);
  assert.equal(p.element('unlock-dismiss').hidden, false);
  const [button] = p.buttons();
  assert.equal(button.textContent, 'I checked COM3 at the board. Dismiss its note.');

  await p.context.refreshSafetyState();
  assert.equal(p.buttons()[0], button, 'a poll that reads the same ports keeps the button');

  p.server.state = { gates: [], unlocks_not_known: [] };
  button.click();
  await settle();
  assert.equal(JSON.stringify(p.posts), JSON.stringify([[DISMISS, { port: 'COM3' }]]));
  assert.equal(p.element('unlock-not-known').hidden, true);
  assert.equal(p.element('unlock-dismiss').hidden, true);
  assert.deepEqual(p.buttons(), []);
});

test('a dismissal the server refuses leaves the words and says so', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [kept()] },
    answers: [{ ok: false, status: 403, data: {} }] });
  await p.context.refreshSafetyState();
  const [button] = p.buttons();
  button.click();
  await settle();
  assert.equal(button.disabled, false);
  assert.equal(p.element('unlock-not-known').hidden, false);
  assert.deepEqual(p.messages, [['The note for COM3 could not be dismissed. It is still shown.', true]]);
});

test('an unlock that may have counted has no button', async () => {
  const p = page({ state: { gates: [], unlocks_not_known: [{ port: 'COM3', words: WORDS },
    { port: 'COM4', words: WORDS, can_dismiss: 'yes' }] } });
  await p.context.refreshSafetyState();
  assert.equal(p.element('unlock-not-known').hidden, false);
  assert.equal(p.element('unlock-dismiss').hidden, true);
  assert.deepEqual(p.buttons(), []);
});

test('a port name with markup in it is shown as its characters on the button', async () => {
  const port = '<img src=x onerror=alert(1)>';
  const p = page({ state: { gates: [], unlocks_not_known: [kept(port, 'Words.')] } });
  await p.context.refreshSafetyState();
  const [button] = p.buttons();
  assert.equal(button.textContent, 'I checked ' + port + ' at the board. Dismiss its note.');
  assert.deepEqual(button.children, []);
  assert.equal(tagged(p.element('unlock-dismiss'), 'img').length, 0);
});

test('an unanswered unlock whose gate went with the connection is said outside the card', async () => {
  const p = page({ state: { gates: [prompt], standings: { COM3: 'as shown' } }, devices: [gated],
    answers: [{ ok: true, status: 200, data: { status: 'no-answer', unlocked: false, gate: null } }] });
  await p.context.refreshSafetyState();
  p.server.state = { gates: [], unlocks_not_known: [kept()] };
  p.element('gate-password').value = 'hunter2';
  p.element('gate-panel').fire('submit');
  await settle();
  assert.equal(p.element('gate-panel').hidden, true);
  assert.equal(p.text('gate-status'), '');
  assert.equal(p.element('unlock-not-known').hidden, false);
});

test('an unanswered unlock whose gate still shows is said in the card', async () => {
  const p = page({ state: { gates: [prompt], standings: { COM3: 'as shown' } }, devices: [gated],
    answers: [{ ok: true, status: 200, data: { status: 'no-answer', unlocked: false, gate: prompt } }] });
  await p.context.refreshSafetyState();
  p.element('gate-password').value = 'hunter2';
  p.element('gate-panel').fire('submit');
  await settle();
  assert.equal(p.text('gate-status'), 'The board did not answer. It may still be waiting at its prompt.');
  assert.equal(p.element('unlock-not-known').hidden, true);
});

test('the buttons sit in the selected device card, outside the gate card', () => {
  const html = template();
  const card = html.slice(html.indexOf('id="selected-device-card"'), html.indexOf('id="sel-empty"'));
  assert.match(card, /<div class="row" id="unlock-dismiss" hidden /);
  assert.equal(html.slice(html.indexOf('id="gate-panel"'), html.indexOf('id="identify-panel"')).includes('unlock-dismiss'), false);
});

// The dashboard uses the gate view's reading on a separate document.
function dashboard(connectionLine) {
  const document = fakeDocument(), window = {}, nodes = {};
  const create = document.createElement;
  document.createElement = tag => Object.assign(create(tag), { dataset: {}, querySelector: () => null });
  // The view skips the health table when the page has none.
  document.getElementById = id => id === 'dash-health-rows' ? null :
    (nodes[id] = nodes[id] || Object.assign(document.createElement('div'), { id }));
  document.querySelectorAll = () => [];
  const table = document.getElementById('dash-devices');
  table.contains = () => false;
  let inventory;
  const nothing = () => {};
  const ctx = {
    getJSON: async () => inventory,
    connectionText: () => 'the device list alone', connectionLine,
    refreshArmed: nothing, renderGatePanel: nothing, renderIdentifyPanel: nothing,
    refreshSafetyState: nothing, wireBtn: nothing, bindTerminal: nothing, unbindTerminalEl: nothing,
    invalidateSubscription: nothing, resubscribeSubscription: nothing,
  };
  vm.runInNewContext(scripts().get('views/device-dash.js'), { window, document });
  window.CCViews['device-dash'](ctx);
  return { ctx, table, line: () => document.getElementById('sel-connection').textContent,
    refresh(list) { inventory = list; return ctx.refreshDevices(); } };
}

test('the selected device shows the gate view\'s reading, and again once the safety state is read', async () => {
  let reading = 'not read yet';
  const dash = dashboard(dev => dev.port + ' ' + reading);
  await dash.refresh([gated]);
  dash.table.fire('click', { target: { closest: () => ({ dataset: { port: 'COM3' } }) } });
  assert.equal(dash.line(), 'COM3 not read yet');

  reading = 'may be at its gate';
  dash.ctx.renderConnection();
  assert.equal(dash.line(), 'COM3 may be at its gate');
});
