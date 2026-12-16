// OPERATE > Broadcast: a named intent shown before it is sent, and what the page says of each board.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const stop = require('../src/ui/web/static/stop_all.js');
const { fakeDocument, all } = require('./fake_dom.cjs');

const web = path.join(__dirname, '../src/ui/web');
const read = name => fs.readFileSync(path.join(web, name), 'utf8').replace(/\r\n/g, '\n');
const partial = read('templates/views/operate-broadcast.html');
const view = read('static/views/operate-broadcast.js');

const LIST = '/api/broadcast/intents';
const SEND = '/api/broadcast/intent';
const CHANGED = 'What would be sent changed since you looked: a board came or went, or its firmware changed. ' +
  'Nothing was sent. Look again.';
const AGAIN = 'What each checked device would be sent is read again above. Nothing is sent until Send intent is ' +
  'pressed again.';
const NOT_READ = 'The app gave no answer this page can read. It is not known whether the intent was sent.';
const UNSUPPORTED = 'unsupported by this firmware';
const SCANS_LEFT = "This app's network scans were not asked to stop. The STOP ALL button in the top bar stops them too.";

const board = (port, firmware, ...lines) => ({ port, firmware, lines, danger: '' });
const left = (port, firmware, reason, kind) => ({ port, firmware, reason, kind });
const result = (port, status, extra = {}) => ({
  port, firmware: 'marauder', lines: ['scanall'], status, written: status === 'sent' ? 1 : 0, of: 1, detail: '', ...extra });

/* One intent as the list of intents gives it. */
function intent(verb, label, boards = [], out = [], extra = {}) {
  return { verb, label, category: 'scan', description: label + ' on every capable board.', ready: boards.length,
    held: 0, held_ports: [], signature: 'sig-' + verb, skipped_boards: out,
    plan: { verb, label, category: 'scan', danger: '', words: '', boards,
      skipped: out.map(({ port, firmware, reason }) => ({ port, firmware, reason })) }, ...extra };
}

const FIND = intent('find_aps', 'Find APs', [board('COM7', 'marauder', 'scanall')],
  [left('COM8', 'flipper', UNSUPPORTED, 'unsupported')]);
const STOP = intent('stop_all', 'STOP ALL', [board('COM7', 'marauder', 'stopscan'), board('COM8', 'flipper', 'Ctrl+C')]);
const THREE = [{ port: 'COM7', connected: true, firmware: 'marauder' }, { port: 'COM8', connected: true, name: 'flipper' },
  { port: 'COM9', connected: false, firmware: 'marauder' }];

async function settle() { for (let n = 0; n < 40; n++) await Promise.resolve(); }

/* The test controls the order of server replies. */
function page() {
  const doc = fakeDocument();
  const nodes = {};
  for (const [, tag, id] of partial.matchAll(/<(\w+)[^>]*? id="([^"]+)"/g)) nodes[id] = Object.assign(doc.createElement(tag), { id });
  doc.getElementById = id => nodes[id] || null;
  const sent = [], waiting = [], typed = [], opened = [], asked = [];
  const win = {
    document: doc, CCStopAll: stop, CSRF_TOKEN: 'tok', yes: true,
    fetch(url, options) {
      sent.push({ url, options });
      return new Promise((resolve, reject) => waiting.push({ resolve, reject }));
    },
    confirm(words) { asked.push(words); return win.yes; },
  };
  win.window = win;
  vm.runInNewContext(view, win, { filename: 'operate-broadcast.js' });
  win.CCViews['operate-broadcast']({
    postJSON: (url, body) => new Promise((resolve, reject) => typed.push({ url, body: JSON.parse(JSON.stringify(body)), resolve, reject })),
    whenFirstShown(node, fn) { opened.push({ node, fn }); },
  });
  const inputs = (id, value) => all(nodes[id], node => node.tagName === 'INPUT' && node.value === value);
  return {
    win, nodes, sent, waiting, typed, opened, asked,
    devices: devs => win.__bcSyncDevices(devs),
    open: () => opened[0].fn(),
    tick(port, on = true) { const [box] = inputs('bc-devices', port); box.checked = on; box.fire('change'); },
    choose(verb) {
      for (const radio of all(nodes['bc-intents'], node => node.tagName === 'INPUT')) radio.checked = radio.value === verb;
      inputs('bc-intents', verb)[0].fire('change');
    },
    answer(status, body, at = waiting.length - 1) { waiting[at].resolve({ status, json: async () => body }); return settle(); },
    press: () => nodes['bc-intent-send'].click(),
    posts: () => sent.filter(one => one.url === SEND).map(one => JSON.parse(one.options.body)),
    plan: () => nodes['bc-plan'].children.flatMap(node => (node.tagName === 'UL' ? node.children : [node]))
      .map(node => node.textContent),
    status: () => nodes['bc-intent-status'].textContent,
    accounts: () => nodes['bc-intent-presses'].children.map(node => node.textContent),
    rows: () => all(nodes['bc-intent-presses'].children[0], node => node.tagName === 'LI')
      .map(node => node.children.map(child => child.textContent)),
  };
}

/* The tab opened, with *ports* checked and *intents* listed for them. */
async function listed(intents, ports = ['COM7', 'COM8']) {
  const p = page();
  p.devices(THREE);
  p.open();
  for (const port of ports) p.tick(port);
  await p.answer(200, intents);
  return p;
}

test('the tab holds the intent choices, both buttons and a status region for each way of sending', () => {
  for (const id of ['bc-devices', 'bc-consent', 'bc-intents', 'bc-plan', 'bc-intent-send', 'bc-intent-look',
    'bc-intent-presses', 'bc-input', 'bc-send', 'bc-results']) assert.ok(partial.includes(' id="' + id + '"'), id);
  assert.match(partial, /<fieldset class="bc-intents" id="bc-intents"><legend>Intent<\/legend>/);
  assert.match(partial, /<button class="btn" type="button" id="bc-intent-send">Send intent<\/button>/);
  assert.match(partial, /<button class="btn sm" type="button" id="bc-intent-look">Look again<\/button>/);
  for (const id of ['bc-intent-status', 'bc-status']) assert.match(partial, new RegExp(' id="' + id + '" role="status"'));
});

test('the typed line is still there, with what it is said to do and its consent box', () => {
  assert.ok(partial.includes('Sends the SAME command to every checked device at once. Because fan-out amplifies, a ' +
    'transmitting/offensive command is refused unless "authorized use" is checked (re-checked server-side)'));
  assert.match(partial, /<input type="checkbox" id="bc-consent" aria-label="Authorized use consent"[^>]*> authorized use \(arms transmitting commands\)<\/label>/);
  assert.match(partial, /<input class="field mono" id="bc-input" aria-label="Broadcast command"[^>]*><button class="btn" id="bc-send">Broadcast<\/button>/);
});

test('mounting reads nothing, and the list is read when the tab is first opened', () => {
  const p = page();
  p.devices(THREE);
  assert.deepEqual([p.sent.length, p.typed.length, p.opened.length], [0, 0, 1]);
  assert.equal(p.opened[0].node.id, 'subpanel-operate-broadcast');
  assert.equal(p.nodes['bc-devices'].textContent, 'COM7 — marauderCOM8 — flipper');
  p.open();
  assert.deepEqual(p.sent.map(one => [one.url, one.options.method]), [[LIST, undefined]]);
});

test('the chosen intent shows which checked boards would get which lines and which are left out', async () => {
  const p = await listed([FIND, STOP]);
  assert.deepEqual(p.sent.map(one => one.url), [LIST, LIST + '?ports=COM7', LIST + '?ports=COM7,COM8']);
  assert.equal(p.nodes['bc-intents'].textContent, 'IntentFind APsSTOP ALL');
  assert.deepEqual(p.plan(), ['Choose an intent to see what each checked device would be sent.']);
  p.choose('find_aps');
  assert.deepEqual(p.plan(), ['Find APs', 'Find APs on every capable board.', 'Would be sent (1):',
    'COM7 (marauder): scanall', 'Left out (1):', 'COM8 (flipper): ' + UNSUPPORTED]);
  // An earlier reply belongs to a different selection.
  await p.answer(200, [intent('find_aps', 'Find APs', [board('COM9', 'ghost', 'scanap')])], 0);
  assert.equal(p.plan()[3], 'COM7 (marauder): scanall');
  assert.equal(p.posts().length, 0);
});

test('a port is named in the address as text, and what the app says is shown as text', async () => {
  const p = page();
  p.devices([{ port: '/dev/tty USB0', connected: true, firmware: '<i>fw</i>' }]);
  p.open();
  p.tick('/dev/tty USB0');
  assert.equal(p.sent[1].url, LIST + '?ports=%2Fdev%2Ftty%20USB0');
  await p.answer(200, [intent('find_aps', '<b>Find</b>', [board('<img src=x>', '<i>fw</i>', '<script>')],
    [left('COM8', 'flipper', '<u>why</u>', 'unsupported')])]);
  p.choose('find_aps');
  const shown = all(p.nodes['bc-plan'], () => true).concat(all(p.nodes['bc-intents'], () => true));
  for (const words of ['<b>Find</b>', '<img src=x>', ' (<i>fw</i>): <script>', ' (flipper): <u>why</u>']) {
    assert.ok(shown.some(node => node.own === words), words);
  }
  assert.ok(shown.every(node => !('innerHTML' in node)));
});

test('an intent that transmits is marked, and asked about in the words of the safety layer', async () => {
  const words = 'LAB ONLY\nDeauth All\nCOM7 (marauder): select -a all ; attack -t deauth';
  const deauth = intent('deauth_all', 'Deauth All', [board('COM7', 'marauder', 'select -a all', 'attack -t deauth')], [],
    { category: 'attack' });
  Object.assign(deauth.plan, { danger: 'lab-only', words });
  const p = await listed([FIND, deauth]);
  assert.equal(p.nodes['bc-intents'].textContent, 'IntentFind APsDeauth All (transmits)');
  p.choose('deauth_all');
  assert.deepEqual(p.plan().slice(2), [words, 'Would be sent (1):', 'COM7 (marauder): select -a all, then attack -t deauth']);
  p.press();
  assert.deepEqual(p.posts(), [{ verb: 'deauth_all', signature: 'sig-deauth_all', ports: ['COM7', 'COM8'], consent: false }]);
  await p.answer(403, { error: 'This intent transmits. Confirm authorized use to send it.', needs_confirm: true,
    danger: 'lab-only', label: words });
  assert.equal(p.accounts()[0].replace(/^Deauth All, pressed at \d\d:\d\d:\d\d/, ''), 'Nothing was sent to any board.' +
    'This intent transmits. Confirm authorized use to send it. Check authorized use, then press Send intent again.');
  p.nodes['bc-consent'].checked = true;
  p.press();
  assert.equal(p.posts()[1].consent, true);
});

test('a board at its prompt is said to stop the intent for every board before anything is sent', async () => {
  const gated = intent('find_aps', 'Find APs', [board('COM7', 'marauder', 'scanall')],
    [left('COM8', 'marauder', "waiting at its Dead Man's Switch prompt", 'at_gate')]);
  const p = await listed([gated]);
  p.choose('find_aps');
  assert.deepEqual(p.plan().slice(2), [
    "COM8 is waiting at its Dead Man's Switch prompt. While it is checked, this intent is sent to no board. " +
      'Unlock it or uncheck it.',
    'Once no checked device is at its prompt, would be sent (1):', 'COM7 (marauder): scanall', 'Left out (1):',
    "COM8 (marauder): waiting at its Dead Man's Switch prompt"]);
});

test('a press sends the verb, the signature that was shown, the checked ports and the consent', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('find_aps');
  p.press();
  const { url, options } = p.sent.at(-1);
  assert.deepEqual([url, options.method, options.headers['X-CSRF-Token']], [SEND, 'POST', 'tok']);
  assert.deepEqual(p.posts(), [{ verb: 'find_aps', signature: 'sig-find_aps', ports: ['COM7', 'COM8'], consent: false }]);
  assert.match(p.accounts()[0], /^Find APs, pressed at \d\d:\d\d:\d\dSending\. No answer yet\.$/);
});

test('when the app answers that the list changed the page says so, shows the new list and sends nothing', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('find_aps');
  p.press();
  await p.answer(409, { error: CHANGED });
  assert.equal(p.accounts()[0].replace(/^Find APs, pressed at \d\d:\d\d:\d\d/, ''),
    'Nothing was sent to any board.' + CHANGED + ' ' + AGAIN);
  assert.match(p.status(), /^Find APs, pressed at \d\d:\d\d:\d\d\. Nothing was sent to any board\. What would be sent changed/);
  assert.equal(p.sent.at(-1).url, LIST + '?ports=COM7,COM8');
  assert.deepEqual(p.plan(), []);
  const now = intent('find_aps', 'Find APs', [board('COM7', 'ghost-esp', 'scanap')], [], { signature: 'sig-new' });
  await p.answer(200, [now, STOP]);
  assert.equal(p.plan()[3], 'COM7 (ghost-esp): scanap');
  assert.match(p.status(), /Nothing is sent until Send intent is pressed again\.$/);
  assert.equal(p.posts().length, 1);
  p.press();
  assert.equal(p.posts()[1].signature, 'sig-new');
});

test('each board has its own row, and the total keeps every delivery the app is not sure of apart', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('find_aps');
  p.press();
  await p.answer(200, { verb: 'find_aps', label: 'Find APs', sent: 1, held: 0, failed: 2, unknown: 1, already_stopping: 0,
    skipped: 3,
    results: [
      result('COM1', 'sent'),
      result('COM2', 'failed', { lines: ['select -a all', 'attack -t deauth'], written: 1, of: 2, detail: '1 of 2 went.' }),
      result('COM3', 'failed', { detail: 'no live connection' }),
      result('COM4', 'unknown', { detail: 'the write had not finished after 10 s and may still reach the board' }),
      result('COM5', 'skipped', { kind: 'busy', detail: 'running another action' }),
      result('COM6', 'a status of a later version'),
    ],
    skipped_boards: [left('COM8', 'flipper', UNSUPPORTED, 'unsupported'), left('COM9', 'marauder', 'not connected', 'not_connected'),
      left('COM10', '(unknown)', 'firmware unknown', 'firmware_unknown'), left('COM11', 'marauder', 'busy with a flash', 'flashing'),
      left('COM12', 'marauder', 'another reason', 'toString')] });
  const { sent, partly, failed, unknown, skipped } = stop.OUTCOMES;
  assert.deepEqual(p.rows(), [
    ['COM1 (marauder): ' + sent[0], 'Every line was written to this board. The app cannot tell from that what the board did with it.',
      'Written: scanall'],
    ['COM2 (marauder): ' + partly[0], '1 of 2 lines were written. The rest were not.', 'Written: select -a all',
      'Not written: attack -t deauth', '1 of 2 went.'],
    ['COM3 (marauder): ' + failed[0], 'Nothing was written to this board.', 'Not written: scanall', 'no live connection'],
    ['COM4 (marauder): ' + unknown[0], 'The app cannot tell whether a line reached this board.', 'Not known: scanall',
      'the write had not finished after 10 s and may still reach the board'],
    ['COM5 (marauder): Skipped, running another action', 'Another action held this port. Nothing was sent.',
      'Not written: scanall', 'running another action'],
    ['COM6 (marauder): ' + unknown[0], 'The app cannot tell whether a line reached this board.', 'Not known: scanall'],
    ['COM8 (flipper): Skipped, no line for this intent', 'The app has no line of this intent for this firmware. Nothing was sent.',
      UNSUPPORTED],
    ['COM9 (marauder): ' + stop.SKIPS.not_connected[0], 'This board has no live connection. Nothing was sent.', 'not connected'],
    ['COM10 ((unknown)): ' + stop.SKIPS.firmware_unknown[0], 'The app has no firmware name for this board, so it has no line to send.',
      'firmware unknown'],
    ['COM11 (marauder): ' + stop.SKIPS.flashing[0], stop.SKIPS.flashing[1], 'busy with a flash'],
    ['COM12 (marauder): ' + skipped[0], 'Nothing was sent to this board.', 'another reason']]);
  const total = `11 boards: 1 ${sent[1]}, 1 ${partly[1]}, 1 ${failed[1]}, 2 ${unknown[1]}, 6 ${skipped[1]}.`;
  assert.equal(total, '11 boards: 1 sent, 1 partly written, 1 failed, 2 not known, 6 skipped.');
  assert.ok(p.accounts()[0].includes('Every line was written to 1 of 11 boards listed.' + total));
  assert.match(p.status(), /^Find APs, pressed at \d\d:\d\d:\d\d\. Every line was written to 1 of 11 boards listed\.$/);
});

test('the headline never counts a delivery the app is not sure of as sent or as failed', async () => {
  const p = await listed([FIND]);
  p.choose('find_aps');
  const headline = async (...results) => {
    p.press();
    await p.answer(200, { results, skipped_boards: [] });
    return all(p.nodes['bc-intent-presses'].children[0], node => node.className === 'bc-headline')[0].textContent;
  };
  assert.equal(await headline(result('COM7', 'unknown'), result('COM8', 'failed')),
    'The app cannot tell whether a line reached any board.');
  assert.equal(await headline(result('COM7', 'failed'), result('COM8', 'skipped', { kind: 'busy' })), 'Nothing was sent to any board.');
  assert.equal(await headline(result('COM7', 'sent'), result('COM8', 'sent')),
    'Every line was written to all 2 boards listed. The app cannot tell from that what a board did with it.');
  assert.equal(await headline(result('COM7', 'sent')),
    'Every line was written to the one board listed. The app cannot tell from that what a board did with it.');
});

test('a refusal says nothing was sent, and an answer the page cannot read leaves it not known', async () => {
  const p = await listed([FIND]);
  p.choose('find_aps');
  const told = async (status, body) => {
    p.press();
    await p.answer(status, body);
    return p.accounts()[0].replace(/^Find APs, pressed at \d\d:\d\d:\d\d/, '');
  };
  assert.equal(await told(429, { error: 'rate limited' }), 'Nothing was sent to any board.rate limited');
  assert.equal(await told(503, { error: 'The device layer is not running in this window.' }),
    'Nothing was sent to any board.The device layer is not running in this window.');
  assert.equal(await told(401, null), 'Nothing was sent to any board.The app refused the request (401).');
  for (const [status, body] of [[500, null], [200, null], [200, { results: 'all' }], [200, []]]) {
    assert.equal(await told(status, body), NOT_READ);
  }
  p.press();
  p.waiting.at(-1).reject(new Error('offline'));
  await settle();
  assert.match(p.accounts()[0], new RegExp(NOT_READ.replace(/\./g, '\\.') + '$'));
  assert.equal(p.accounts().length, 6);
});

test('a refusal that names the boards left out gives each its row and reads the list again', async () => {
  const p = await listed([FIND]);
  p.choose('find_aps');
  p.press();
  const reads = p.sent.length;
  await p.answer(409, { error: 'No connected board can do this. Nothing was sent.',
    skipped: [left('COM8', 'flipper', UNSUPPORTED, 'unsupported')] });
  assert.deepEqual(p.rows(), [['COM8 (flipper): Skipped, no line for this intent',
    'The app has no line of this intent for this firmware. Nothing was sent.', UNSUPPORTED]]);
  assert.ok(p.accounts()[0].includes('No connected board can do this. Nothing was sent. ' + AGAIN + '1 board: 1 skipped.'));
  assert.deepEqual(p.sent.slice(reads).map(one => one.url), [LIST + '?ports=COM7,COM8']);
});

test('an intent is not sent without a device, without its list, or while the last one is on its way', async () => {
  const p = await listed([FIND, STOP], []);
  p.press();
  assert.equal(p.status(), 'Choose an intent first. Nothing was sent.');
  p.choose('find_aps');
  assert.deepEqual(p.plan(), ['Check at least one device to see what it would be sent.']);
  p.press();
  assert.equal(p.status(), 'No device is checked, so nothing was sent.');
  p.tick('COM7');
  p.press();
  assert.equal(p.status(), 'What would be sent is not shown for the checked devices. Nothing was sent. Press Look again.');
  await p.answer(200, [FIND, STOP]);
  // A device poll can remove a checked board and invalidate the list.
  p.tick('COM8');
  await p.answer(200, [FIND, STOP]);
  p.devices(THREE.slice(0, 1));
  assert.deepEqual(p.plan(), ['The checked devices changed since this list was read. Press Look again.']);
  p.press();
  assert.equal(p.posts().length, 0);
  p.nodes['bc-intent-look'].click();
  assert.equal(p.sent.at(-1).url, LIST + '?ports=COM7');
  await p.answer(200, [FIND, STOP]);
  p.press();
  p.press();
  assert.equal(p.posts().length, 1);
  assert.equal(p.status(), 'The last intent is still being sent. This press sent nothing.');
  await p.answer(200, { results: [result('COM7', 'sent')], skipped_boards: [] });
  p.press();
  assert.equal(p.posts().length, 2);
});

test('a device poll that changes nothing leaves the checklist as it is', async () => {
  const p = await listed([FIND]);
  const [box] = all(p.nodes['bc-devices'], node => node.tagName === 'INPUT');
  const reads = p.sent.length;
  p.devices(THREE.map(device => ({ ...device })));
  assert.equal(all(p.nodes['bc-devices'], node => node.tagName === 'INPUT')[0], box);
  p.devices([...THREE, { port: 'COM10', connected: true, firmware: 'ghost-esp' }]);
  assert.deepEqual(all(p.nodes['bc-devices'], node => node.tagName === 'INPUT').map(node => [node.value, node.checked]),
    [['COM7', true], ['COM8', true], ['COM10', false]]);
  assert.equal(p.sent.length, reads);
  p.devices([]);
  assert.equal(p.nodes['bc-devices'].textContent, 'no connected devices — connect some in DEVICE ▸ Dashboard');
});

test('STOP ALL names the board a gate in doubt holds back, and that it goes to the checked devices only', async () => {
  const p = await listed([FIND, { ...STOP, ready: 1, held: 1, held_ports: ['COM8'] }]);
  p.choose('stop_all');
  assert.deepEqual(p.plan().slice(2), [
    'From this page STOP ALL goes to the checked devices only. The STOP ALL button in the top bar goes to every connected board.',
    'Would be sent (1):', 'COM7 (marauder): stopscan', 'Held back (1):',
    "COM8 (flipper): the app cannot tell whether this board is at its Dead Man's Switch prompt, so nothing would be " +
      'written to it.']);
});

test('STOP ALL goes without a list or a signature, and a second press goes while the first is being sent', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('stop_all');
  p.nodes['bc-intent-look'].click();
  await p.answer(503, { error: 'The device layer is not running in this window.' });
  assert.deepEqual(p.plan(), ['The device layer is not running in this window.']);
  assert.equal(p.nodes['bc-intents'].textContent, 'IntentFind APsSTOP ALL');
  p.press();
  p.press();
  assert.deepEqual(p.posts(), [{ verb: 'stop_all', ports: ['COM7', 'COM8'] }, { verb: 'stop_all', ports: ['COM7', 'COM8'] }]);
  p.choose('find_aps');
  p.press();
  assert.equal(p.posts().length, 2);
  p.tick('COM7', false);
  p.tick('COM8', false);
  p.choose('stop_all');
  p.press();
  assert.equal(p.posts().length, 2);
  assert.equal(p.status(), 'No device is checked, so nothing was sent. The STOP ALL button in the top bar goes to every ' +
    'connected board.');
});

test('a STOP ALL from the tab is told in the words of the STOP ALL button, with each board\'s lines', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('stop_all');
  p.press();
  const body = { verb: 'stop_all', label: 'STOP ALL', sent: 2, held: 1, failed: 2, unknown: 1, already_stopping: 1, skipped: 2,
    results: [
      result('COM1', 'sent', { lines: ['stopscan'], firmware_unproven: true, detail: 'The app has no proof.' }),
      result('COM2', 'sent', { lines: ['stopscan'], firmware_chosen: true }),
      result('COM3', 'failed', { lines: ['stop', 'disarm'], written: 1, of: 2 }),
      result('COM4', 'failed', { lines: ['stopscan'], kind: 'busy', detail: 'STOP ALL did not go to COM4. Send it again.' }),
      result('COM5', 'unknown', { lines: ['stopscan'], firmware_chosen: true, firmware_unproven: true }),
      result('COM6', 'held', { lines: ['stopscan'] }),
      result('COM7', 'already_stopping', { lines: ['stopscan'], detail: 'STOP ALL is already being sent to COM7.' }),
      result('COM8', 'skipped', { lines: [], kind: 'firmware_unknown' }),
    ],
    skipped_boards: [left('COM9', 'lxvenode', 'COM9 is an LxveNode.', 'behind_node')] };
  await p.answer(200, body);
  const told = stop.account(200, body);
  const lines = [['Written: stopscan'], ['Written: stopscan'], ['Written: stop', 'Not written: disarm'], ['Not written: stopscan'],
    ['Not known: stopscan'], ['Not written: stopscan'], ['Not written: stopscan'], [], []];
  assert.deepEqual(p.rows(), told.rows.map((row, at) => [
    row.port + ' (' + row.firmware + '): ' + row.label + row.mark, row.says, ...lines[at], ...(row.words ? [row.words] : [])]));
  assert.deepEqual(told.rows.map(row => row.label), ['Sent', 'Sent', 'Partly written', 'Not sent, port held', 'Not known',
    'Held back', 'Already being sent', 'Skipped, firmware not known', 'Skipped, behind a node']);
  assert.deepEqual(told.rows.map(row => row.mark).filter(Boolean), ['Firmware not proven on this connection',
    'Firmware chosen by hand', 'Firmware chosen by hand, unverified']);
  assert.ok(p.accounts()[0].includes(told.headline + SCANS_LEFT + told.counts));
  assert.equal(told.counts, '9 boards: 2 sent, 1 partly written, 1 not sent with the port held, 1 not known, ' +
    '1 held back at a gate in doubt, 1 already being sent, 2 skipped.');
});

test('the typed line keeps its confirm and its consent box', () => {
  const p = page();
  p.devices(THREE);
  p.nodes['bc-send'].click();
  assert.equal(p.nodes['bc-status'].textContent, 'type a command to broadcast');
  p.nodes['bc-input'].value = ' scanap ';
  p.nodes['bc-send'].click();
  assert.equal(p.nodes['bc-status'].textContent, 'check at least one device');
  p.tick('COM7');
  p.tick('COM8');
  p.win.yes = false;
  p.nodes['bc-send'].click();
  assert.deepEqual(p.asked, ['Broadcast to 2 device(s):\n\nscanap\n\nProceed?']);
  assert.equal(p.typed.length, 0);
  p.win.yes = true;
  p.nodes['bc-input'].fire('keydown', { key: 'Enter' });
  assert.deepEqual(p.typed.map(one => [one.url, one.body]),
    [['/api/broadcast', { command: 'scanap', ports: ['COM7', 'COM8'], consent: false }]]);
  p.nodes['bc-consent'].checked = true;
  p.nodes['bc-send'].click();
  assert.equal(p.typed[1].body.consent, true);
  assert.equal(p.posts().length, 0);
});

test('a typed line the app cannot tell reached a board is counted apart from sent and failed', async () => {
  const p = page();
  p.devices([...THREE, { port: 'COM10', connected: true, firmware: 'flipper' }]);
  for (const port of ['COM7', 'COM8', 'COM10']) p.tick(port);
  p.nodes['bc-input'].value = 'scanap';
  p.nodes['bc-send'].click();
  p.typed[0].resolve({ command: 'scanap', offensive: true, sent: 1, unknown: 1, failed: 1, results: [
    { port: 'COM10', status: 'sent', note: "COM10's command line was not open." },
    { port: 'COM7', status: 'unknown', error: 'It is not known whether the command reached COM7.' },
    { port: '<b>COM8</b>', error: 'no active connection' }] });
  await settle();
  assert.equal(p.nodes['bc-status'].textContent, 'sent to 1 · not known 1 · failed 1 · flagged transmitting');
  assert.deepEqual(p.nodes['bc-results'].children.map(item => item.children.map(cell => [cell.className, cell.own])), [
    [['mono', 'COM10'], ['con', "sent: COM10's command line was not open."]],
    [['mono', 'COM7'], ['bc-unsure', 'not known: It is not known whether the command reached COM7.']],
    [['mono', '<b>COM8</b>'], ['off', 'failed: no active connection']]]);
  p.nodes['bc-send'].click();
  p.typed[1].resolve({ command: 'scanap', offensive: false, sent: 3, unknown: 0, failed: 0, results: [] });
  await settle();
  assert.equal(p.nodes['bc-status'].textContent, 'sent to 3 · failed 0');
});

test('a typed line the app refused sent nothing, and an answer the page cannot read leaves it not known', async () => {
  const p = page();
  p.devices(THREE);
  p.tick('COM7');
  p.nodes['bc-input'].value = 'attack -t deauth';
  const said = async failure => {
    p.nodes['bc-send'].click();
    p.typed.at(-1).reject(failure);
    await settle();
    return p.nodes['bc-status'].textContent;
  };
  assert.equal(await said('This command transmits. Confirm authorized use to broadcast it.'),
    'This command transmits. Confirm authorized use to broadcast it.');
  assert.equal(await said(403), 'broadcast refused (403)');
  for (const failure of [500, new SyntaxError('not JSON'), new TypeError('offline')]) {
    assert.equal(await said(failure), 'The app gave no answer this page can read. It is not known whether the line was sent.');
  }
});

test('a STOP ALL of the checked devices says it left the network scans, as the top bar\'s says what it stopped', async () => {
  const p = await listed([FIND, STOP]);
  p.choose('stop_all');
  p.press();
  await p.answer(503, { error: 'The device layer is not running in this window.' });
  assert.ok(p.accounts()[0].endsWith('The device layer is not running in this window. ' + SCANS_LEFT));
  assert.equal(stop.account(503, { error: 'No hub.', scans_stopped: ['a'] }).note, 'No hub. 1 network scan asked to stop.');
  assert.equal(stop.account(200, { results: [], scans_stopped: ['a', 'b'] }).note, '2 network scans asked to stop.');
  assert.equal(stop.account(409, { error: 'None.', scans_stopped: null }).note,
    'None. Network scans: not known whether they were asked to stop. Check Recon.');
  assert.equal(stop.account(200, { results: [] }).note, '');
});
