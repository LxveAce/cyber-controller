// The workspace sends first and lets the server say whether a command needs confirming. It shows
// the server's label and resends with confirm:true on OK. It decides nothing about danger itself.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('  function postForAnswer(url, body) {');
const end = source.indexOf('  function renderCmdGrid(', start);
assert(start >= 0 && end > start);

const plain = value => JSON.parse(JSON.stringify(value));
async function settle() { for (let n = 0; n < 8; n++) await Promise.resolve(); }

function page(replies, answer) {
  const calls = [], lines = [], prompts = [], stateRefreshes = [];
  const context = vm.createContext({
    JSON,
    refreshSafetyState: () => stateRefreshes.push(true),
    window: { CSRF_TOKEN: 'tok', confirm: label => { prompts.push(label); return answer; } },
    appendLine: (el, cls, text) => lines.push([cls, text]),
    fetch: (url, options) => {
      calls.push({ url, headers: options.headers, body: JSON.parse(options.body) });
      const reply = replies.shift();
      if (reply === 'offline') return Promise.reject(new Error('offline'));
      return Promise.resolve({ ok: reply.status === 200, status: reply.status, json: () => Promise.resolve(reply.body) });
    },
  });
  vm.runInContext(source.slice(start, end), context);
  const statusEl = { textContent: '' };
  return { send: command => context.sendCommand('COM7', command, {}, statusEl), calls, lines, prompts, statusEl, stateRefreshes };
}

const ASK = { status: 403, body: { error: 'This command is dangerous. Confirm it to send it.', needs_confirm: true, danger: 'lab-only', label: 'CONTROLLED-LAB-ONLY WARNING\n\nCommand:  attack -t deauth' } };
const SENT = { status: 200, body: { status: 'sent' } };

test('a safe command is sent once without a prompt', async () => {
  const p = page([SENT], true);
  p.send('scanall');
  await settle();
  assert.deepEqual(p.prompts, []);
  assert.deepEqual(plain(p.calls.map(call => call.body)), [{ port: 'COM7', command: 'scanall', confirm: false }]);
  assert.equal(p.calls[0].headers['X-CSRF-Token'], 'tok');
  assert.deepEqual(p.lines, [['tx', '> scanall']]);
  assert.equal(p.statusEl.textContent, '» sent: scanall');
});

test('a dangerous command shows the server label and is resent confirmed', async () => {
  const p = page([ASK, SENT], true);
  p.send('attack -t deauth');
  await settle();
  assert.deepEqual(p.prompts, ['CONTROLLED-LAB-ONLY WARNING\n\nCommand:  attack -t deauth']);
  assert.deepEqual(plain(p.calls.map(call => call.body.confirm)), [false, true]);
  assert.deepEqual(p.lines, [['tx', '> attack -t deauth']]);
});

test('declining sends nothing more and says so', async () => {
  const p = page([ASK], false);
  p.send('attack -t deauth');
  await settle();
  assert.equal(p.calls.length, 1);
  assert.deepEqual(p.lines, [['wa', 'cancelled: attack -t deauth']]);
  assert.equal(p.statusEl.textContent, 'cancelled: attack -t deauth');
});

test('a refusal from a gated port shows the server message and refreshes the unlock panel', async () => {
  const p = page([{ status: 409, body: { error: "COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the board first.", gated: true } }], true);
  p.send('scanall');
  await settle();
  assert.deepEqual(p.prompts, []);
  assert.match(p.lines[0][1], /^error: COM7 is waiting at its Dead Man's Switch prompt/);
  assert.deepEqual(p.lines[1], ['wa', 'To unlock it, select COM7 under DEVICE ▸ Dashboard.']);
  assert.equal(p.stateRefreshes.length, 1);
});

test('a failed request is reported', async () => {
  const p = page(['offline'], true);
  p.send('scanall');
  await settle();
  assert.deepEqual(p.lines, [['er', 'error: request failed']]);
});

test('the page keeps no danger word list of its own', () => {
  assert.equal(source.includes('_DANGER_HINTS'), false);
  assert.equal(source.includes('confirmIfDangerous'), false);
});
