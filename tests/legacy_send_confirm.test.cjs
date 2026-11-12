// The server asks before a dangerous command. Each legacy page that sends commands has to be able
// to answer: show the label, resend with confirm:true on OK, send nothing more on Cancel.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const templates = path.join(__dirname, '../src/ui/web/templates');
const read = name => fs.readFileSync(path.join(templates, name), 'utf8');

function slice(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  const end = source.indexOf(endMarker, start);
  assert(start >= 0 && end > start, 'marker not found: ' + startMarker);
  return source.slice(start, end);
}

const plain = value => JSON.parse(JSON.stringify(value));
async function settle() { for (let n = 0; n < 8; n++) await Promise.resolve(); }

function fetchStub(replies) {
  const calls = [];
  const fetch = (url, options) => {
    calls.push({ url, body: JSON.parse(options.body) });
    const reply = replies.shift();
    return Promise.resolve({ ok: reply.status === 200, status: reply.status, json: () => Promise.resolve(reply.body) });
  };
  return { fetch, calls };
}

const ASK = { status: 403, body: { error: 'This command is dangerous. Confirm it to send it.', needs_confirm: true, danger: 'lab-only', label: 'CONTROLLED-LAB-ONLY WARNING' } };
const SENT = { status: 200, body: { status: 'sent' } };

test('terminal page resends a confirmed command once', () => {
  const handlers = {}, emitted = [], lines = [], prompts = [];
  const context = vm.createContext({
    currentPort: 'COM7',
    socket: { on: (event, fn) => { handlers[event] = fn; }, emit: (event, data) => emitted.push({ event, data }) },
    window: { confirm: label => { prompts.push(label); return true; } },
    onSerialOutput: data => lines.push(data.line),
  });
  vm.runInContext(slice(read('terminal.html'), "socket.on('confirm_required'", '// Handlers moved off inline'), context);

  handlers.confirm_required({ port: 'COM7', command: 'attack -t deauth', danger: 'lab-only', label: 'WARNING TEXT' });
  assert.deepEqual(prompts, ['WARNING TEXT']);
  assert.deepEqual(plain(emitted), [{ event: 'send_command', data: { port: 'COM7', command: 'attack -t deauth', confirm: true } }]);
  assert.deepEqual(lines, []);
});

test('terminal page sends nothing when the confirmation is declined or is for another port', () => {
  const handlers = {}, emitted = [], lines = [];
  const context = vm.createContext({
    currentPort: 'COM7',
    socket: { on: (event, fn) => { handlers[event] = fn; }, emit: (event, data) => emitted.push({ event, data }) },
    window: { confirm: () => false },
    onSerialOutput: data => lines.push(data.line),
  });
  vm.runInContext(slice(read('terminal.html'), "socket.on('confirm_required'", '// Handlers moved off inline'), context);

  handlers.confirm_required({ port: 'COM9', command: 'attack -t deauth', label: 'x' });
  handlers.confirm_required({ port: 'COM7', command: 'attack -t deauth', label: 'x' });
  assert.deepEqual(emitted, []);
  assert.deepEqual(lines, ['[Cancelled: attack -t deauth]']);
});

function remotePage(replies, answer) {
  const stub = fetchStub(replies), prompts = [];
  const context = vm.createContext({
    status: { textContent: '' }, fetch: stub.fetch, JSON,
    window: { CSRF_TOKEN: 'tok', confirm: label => { prompts.push(label); return answer; } },
  });
  vm.runInContext(slice(read('remote.html'), 'function send(port, command, confirmed)', "document.querySelectorAll('.cmd-btn')"), context);
  return { context, calls: stub.calls, prompts };
}

test('remote page asks with the server label and resends confirmed', async () => {
  const page = remotePage([ASK, SENT], true);
  page.context.send('COM7', 'attack -t deauth');
  await settle();
  assert.deepEqual(page.prompts, ['CONTROLLED-LAB-ONLY WARNING']);
  assert.deepEqual(page.calls.map(call => call.body.confirm), [false, true]);
  assert.equal(page.context.status.textContent, '» sent: attack -t deauth');
});

test('remote page sends once and reports the cancel when declined', async () => {
  const page = remotePage([ASK], false);
  page.context.send('COM7', 'attack -t deauth');
  await settle();
  assert.equal(page.calls.length, 1);
  assert.equal(page.context.status.textContent, 'cancelled: attack -t deauth');
});

test('remote page sends a safe command without asking', async () => {
  const page = remotePage([SENT], true);
  page.context.send('COM7', 'scanall');
  await settle();
  assert.deepEqual(page.prompts, []);
  assert.equal(page.calls.length, 1);
});

function devicePage(replies, answer) {
  const stub = fetchStub(replies), prompts = [];
  const context = vm.createContext({
    port: 'COM7', statusEl: { textContent: '' }, fetch: stub.fetch, JSON,
    window: { CSRF_TOKEN: 'tok', confirm: label => { prompts.push(label); return answer; } },
  });
  vm.runInContext(slice(read('device.html'), 'function send(cmd, confirmed)', 'function activate(idx)'), context);
  return { context, calls: stub.calls, prompts };
}

test('device page asks with the server label and resends confirmed', async () => {
  const page = devicePage([ASK, SENT], true);
  page.context.send('attack -t deauth');
  await settle();
  assert.deepEqual(page.prompts, ['CONTROLLED-LAB-ONLY WARNING']);
  assert.deepEqual(plain(page.calls.map(call => call.body)), [
    { port: 'COM7', command: 'attack -t deauth', confirm: false },
    { port: 'COM7', command: 'attack -t deauth', confirm: true },
  ]);
  assert.equal(page.context.statusEl.textContent, '» sent: attack -t deauth');
});

test('device page shows a refusal that is not a confirmation request', async () => {
  const page = devicePage([{ status: 409, body: { error: 'COM7 is waiting at its Dead Man\'s Switch prompt. Nothing was sent. Unlock the board first.', gated: true } }], true);
  page.context.send('scanall');
  await settle();
  assert.deepEqual(page.prompts, []);
  assert.match(page.context.statusEl.textContent, /^error: COM7 is waiting at its Dead Man's Switch prompt/);
});
