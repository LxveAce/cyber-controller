// The unlock panel for a board waiting at its Dead Man's Switch prompt: it shows what the board
// printed and the attempts left, sends the password exactly once, and never keeps it in the page.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { devicePanels } = require("./reform_views.cjs");
const source = devicePanels();
const start = source.indexOf('  var safetyRequest = 0;');
const end = source.indexOf('  Object.assign(ctx, { connectionText', start);
assert(start >= 0 && end > start);

const plain = value => JSON.parse(JSON.stringify(value));
async function settle() { for (let n = 0; n < 12; n++) await Promise.resolve(); }

const PROMPT = "suicide-gate: enter `unlock <password>` (or just the password). `wipe` to erase.";
const CONFIRM = "suicide-gate: `wipe` requires the password to authenticate. enter password to " +
  "confirm (a wrong password counts as a failed attempt); empty line to abort.";
const waiting = { port: 'COM7', prompt: PROMPT, notice: '', attempts_left: null, erase_asked: false };
const asking = { port: 'COM7', prompt: PROMPT, notice: CONFIRM, attempts_left: null, erase_asked: true };

const standing = gate => 'as ' + gate.port + ' showed ' + gate.attempts_left;

function page({ gates = [], unlock = [] } = {}) {
  const elements = {};
  const element = id => (elements[id] = elements[id] || { id, hidden: true, textContent: '', value: '', listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; } });
  const posts = [], messages = [], stateReplies = [], deviceRefreshes = [], asked = [];
  const answer = { confirm: true };
  const serverGates = { current: gates };
  const context = vm.createContext({
    Number, Array,
    document: { getElementById: element },
    selectedPort: 'COM7',
    safetyState: { armed: false, armed_rules: [], gates: [] },
    refreshArmed: () => {},
    refreshDevices: () => { deviceRefreshes.push(true); return Promise.resolve(); },
    setDevMsg: text => messages.push(text),
    window: { confirm: text => { asked.push(text); return answer.confirm; } },
    getJSON: url => { stateReplies.push(url); return Promise.resolve({ gates: serverGates.current,
      standings: Object.fromEntries(serverGates.current.map(gate => [gate.port, standing(gate)])) }); },
    postForAnswer: (url, body) => { posts.push({ url, body }); return Promise.resolve(unlock.shift()); },
  });
  context.ctx = context;
  vm.runInContext(source.slice(start, end), context);
  const submit = password => {
    element('gate-password').value = password;
    let prevented = false;
    element('gate-panel').listeners.submit({ preventDefault() { prevented = true; } });
    return prevented;
  };
  return { context, element, posts, messages, serverGates, submit, stateReplies, deviceRefreshes, asked, answer };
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
  assert.deepEqual(plain(p.posts), [{ url: '/api/device/gate-unlock', body: { port: 'COM7', password: 'hunter2',
    reviewed: 'as COM7 showed null' } }]);
  assert.deepEqual(p.messages, ['unlocked COM7. Press Identify to find out what it runs.']);
  assert.equal(p.element('gate-panel').hidden, true);
  assert.equal(p.element('gate-status').textContent, '');
  assert.equal(p.deviceRefreshes.length, 1, 'the connection line and Identify do not wait for the poll');
});

test('an unlock is reviewed with the attempts left, and a cancelled one sends nothing', async () => {
  const p = page({ gates: [{ ...waiting, attempts_left: 1 }] });
  await p.context.refreshSafetyState();
  p.answer.confirm = false;
  p.submit('hunter2');
  await settle();
  assert.equal(p.asked.length, 1);
  assert.match(p.asked[0], /^Send this password once to COM7\?/);
  assert.match(p.asked[0], /The firmware reports 1 attempt left\./);
  assert.match(p.asked[0], /wipe the board/);
  assert.equal(p.asked[0].includes('hunter2'), false);
  assert.deepEqual(p.posts, []);
  assert.equal(p.element('gate-password').value, '');
  assert.equal(p.element('gate-status').textContent, 'Cancelled. Nothing was sent.');
});

test('a review without a count says that the next attempt may be the last', async () => {
  const p = page({ gates: [{ ...waiting, why: 'A device nearby may have written it.' }],
    unlock: [{ ok: true, status: 200, data: { status: 'refused', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.submit('hunter2');
  await settle();
  assert.match(p.asked[0], /has not said how many attempts are left\. This may be the last\./);
  assert.match(p.asked[0], /A device nearby may have written it\./);
  assert.equal(p.posts.length, 1);
});

test('nothing is sent for a gate whose state could not be read', async () => {
  const p = page({ gates: [waiting] });
  await p.context.refreshSafetyState();
  const read = p.context.getJSON;
  p.context.getJSON = () => Promise.reject(new Error('gone'));
  await p.context.refreshSafetyState();
  p.context.getJSON = read;
  p.submit('hunter2');
  await settle();
  assert.deepEqual([p.asked, p.posts], [[], []]);
  assert.match(p.element('gate-status').textContent, /Nothing was sent\. Try again\./);
  p.submit('hunter2');
  assert.equal(p.asked.length, 1, 'the state was read again');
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
  assert.equal(p.deviceRefreshes.length, 0);
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-status').textContent, 'The board refused that password.', 'a poll that changes nothing keeps it');
});

test('what an earlier unlock came to is not left under a board that changed state', async () => {
  const p = page({ gates: [waiting],
    unlock: [{ ok: true, status: 200, data: { status: 'refused', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.submit('nope');
  await settle();
  assert.equal(p.element('gate-status').textContent, 'The board refused that password.');

  p.serverGates.current = [asking];
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-status').textContent, '');

  p.element('gate-status').textContent = 'left over';
  p.serverGates.current = [waiting];
  await p.context.refreshSafetyState();
  assert.equal(p.element('gate-status').textContent, '');
});

test('what an unlock came to on one board is not shown under another', async () => {
  const other = { port: 'COM9', prompt: PROMPT, notice: '', attempts_left: null, erase_asked: false };
  const p = page({ gates: [waiting, other],
    unlock: [{ ok: true, status: 200, data: { status: 'refused', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.submit('nope');
  await settle();
  assert.equal(p.element('gate-status').textContent, 'The board refused that password.');

  p.context.selectedPort = 'COM9';
  p.context.renderGatePanel();
  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-status').textContent, '');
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

test('a board that asks to confirm an erase gets no password field', async () => {
  const p = page({ gates: [asking] });
  p.element('gate-password').value = 'hunter2';
  await p.context.refreshSafetyState();

  assert.equal(p.element('gate-panel').hidden, false);
  assert.equal(p.element('gate-entry').hidden, true);
  assert.equal(p.element('gate-erase').hidden, false);
  assert.equal(p.element('gate-password').value, '');
  assert.equal(p.element('gate-title-text').textContent, 'This board is asking for its password to confirm an erase.');
  assert.equal(p.element('gate-lead').textContent, 'The password would erase it now, so nothing is sent to it. The board printed:');
  assert.equal(p.element('gate-prompt').textContent, PROMPT + '\n' + CONFIRM);
});

test('the password field comes back when the board shows its prompt again', async () => {
  const p = page({ gates: [asking] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [waiting];
  await p.context.refreshSafetyState();

  assert.equal(p.element('gate-entry').hidden, false);
  assert.equal(p.element('gate-erase').hidden, true);
  assert.equal(p.element('gate-title-text').textContent, "This board is waiting at its Dead Man's Switch prompt.");
  assert.equal(p.element('gate-lead').textContent, 'Nothing is sent to it until it is unlocked. The board printed:');
});

test('an unlock the board takes for a request to erase says so and takes the field away', async () => {
  const p = page({ gates: [waiting],
    unlock: [{ ok: true, status: 200, data: { status: 'erase-asked', unlocked: false } }] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [asking];

  p.submit('hunter2');
  await settle();
  assert.equal(p.element('gate-status').textContent, 'The board took that line for a request to erase. Nothing more is sent to it.');
  assert.equal(p.element('gate-entry').hidden, true);
  assert.equal(p.element('gate-erase').hidden, false);
  assert.deepEqual(p.messages, []);
});

test('the refusal of a board that is already asking is shown as the server worded it', async () => {
  const refusal = 'COM7 is asking for its password to confirm an erase. The password was not sent, ' +
    'because it would erase the board. Restart the board to get its unlock prompt back.';
  const p = page({ gates: [waiting], unlock: [{ ok: false, status: 409, data: { error: refusal } }] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [asking];

  p.submit('hunter2');
  await settle();
  assert.equal(p.element('gate-status').textContent, refusal);
  assert.equal(p.element('gate-entry').hidden, true);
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
  const html = require("./reform_views.cjs").template();
  const panel = html.slice(html.indexOf('id="gate-panel"'), html.indexOf('</form>', html.indexOf('id="gate-panel"')));
  assert.match(panel, /<label[^>]*for="gate-password"/);
  assert.match(panel, /id="gate-password" type="password"/);
  assert.equal(/id="gate-password"[^>]*\sname=/.test(panel), false);
  assert.match(panel, /Wrong attempts can make the firmware wipe the board\./);
  assert.match(panel, /id="gate-attempts"/);
});

test('the markup keeps the password field apart from the erase notice, which starts hidden', () => {
  const html = require("./reform_views.cjs").template();
  const panel = html.slice(html.indexOf('id="gate-panel"'), html.indexOf('</form>', html.indexOf('id="gate-panel"')));
  const entry = panel.slice(panel.indexOf('id="gate-entry"'), panel.indexOf('id="gate-erase"'));
  assert.match(entry, /id="gate-password"/);
  assert.match(entry, /id="gate-unlock"/);
  assert.match(panel, /<div class="kv" id="gate-erase" hidden /);
  assert.match(panel, /Restart the board with its reset button, or unplug it and plug it in again\./);
  assert.match(panel, /id="gate-title-text"/);
  assert.match(panel, /id="gate-lead"/);
});

test('a node port panel shows printed words and hides unlock at an erase question', async () => {
  const gate = { ...asking, relay: true, attempts_left: 1,
    why: 'COM7 printed a question asking for the password to erase. Check the board itself.' };
  const p = page({ gates: [gate] });
  await p.context.refreshSafetyState();
  assert.match(p.element('gate-title-text').textContent, /port printed/);
  assert.match(p.element('gate-lead').textContent, /Check the board itself/);
  assert.equal(p.element('gate-entry').hidden, true);
  assert.equal(p.element('gate-erase').hidden, false);
  assert.equal(p.element('gate-attempts').textContent, 'The port printed 1 attempt left.');
});

test('a node answer followed by an erase question warns that the password could erase', async () => {
  const gate = { ...waiting, relay: true, why: 'The port printed a gate line.' };
  const asked = { ...asking, relay: true, why: 'The port printed an erase question.' };
  const p = page({ gates: [gate], unlock: [{ ok: true, status: 200,
    data: { status: 'not-sure', unlocked: false, gate: asked } }] });
  await p.context.refreshSafetyState();
  p.serverGates.current = [asked];

  p.submit('hunter2');
  await settle();

  assert.match(p.element('gate-status').textContent, /password could erase/);
  assert.match(p.element('gate-status').textContent, /board itself/);
  assert.match(p.element('gate-status').textContent, /same port/);
  assert.match(p.element('gate-status').textContent, /restart/);
  assert.equal(p.element('gate-entry').hidden, true);
});

test('a node uncertain answer limits the returned guard to this app and port', async () => {
  const gate = { ...waiting, relay: true, why: 'The port printed a gate line.' };
  const p = page({ gates: [gate], unlock: [{ ok: true, status: 200,
    data: { status: 'not-sure', unlocked: false, gate } }] });
  await p.context.refreshSafetyState();

  p.submit('hunter2');
  await settle();

  assert.match(p.element('gate-status').textContent, /same port/);
  assert.match(p.element('gate-status').textContent, /restart/);
});
