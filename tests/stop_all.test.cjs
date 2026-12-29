// STOP ALL in the workspace shell: what a press sends, and what the page says of each board.
const test = require('node:test');
const assert = require('node:assert/strict');

const stop = require('../src/ui/web/static/stop_all.js');
const { fakeDocument, all } = require('./fake_dom.cjs');
const { template } = require('./reform_views.cjs');

const NOTHING = 'Nothing was sent to any board. Boards may still be transmitting.';
const NOT_SENT = 'STOP ALL sent this board nothing. The board may still be transmitting.';
const result = (port, status, extra = {}) => ({
  port, firmware: 'marauder', lines: ['stopscan'], status, written: status === 'sent' ? 1 : 0, of: 1, detail: '', ...extra });
const left = (port, kind, reason) => ({ port, firmware: 'marauder', reason: reason + ' ' + NOT_SENT, kind });
const answered = (status, body) => ({ status, json: async () => body });

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

/* The test supplies each reply to the stop panel in order. */
function shell() {
  const doc = fakeDocument();
  const parts = {};
  for (const name of ['button', 'panel', 'hide', 'status', 'presses']) parts[name] = doc.createElement('div');
  parts.panel.hidden = true;
  const sent = [], waiting = [];
  let seconds = 0;
  stop.mount(doc, parts, {
    fetch(path, options) {
      sent.push({ path, options });
      return new Promise((resolve, reject) => waiting.push({ resolve, reject }));
    },
    csrf: () => 'tok',
    now: () => new Date(2026, 0, 2, 3, 4, seconds++),
  });
  const press = () => parts.button.click();
  const accounts = () => parts.presses.children.map(node => node.textContent);
  return { parts, sent, waiting, press, accounts };
}

test('the shell holds the button and its hidden panel in the top bar, outside every view', () => {
  const page = template();
  const bar = page.slice(page.indexOf('<header class="topbar">'), page.indexOf('</header>'));
  assert.match(bar, /<button class="btn stop-all" type="button" id="stop-all"[^>]*>STOP ALL<\/button>/);
  assert.match(bar, /<section class="stop-result" id="stop-all-panel"[^>]* hidden>/);
  for (const id of ['stop-all-hide', 'stop-all-status', 'stop-all-presses']) assert.ok(bar.includes('id="' + id + '"'), id);
  assert.match(page, /filename='stop_all\.js'/);
});

test('mounting sends nothing and shows nothing', () => {
  const page = shell();
  assert.equal(page.sent.length, 0);
  assert.equal(page.parts.panel.hidden, true);
  assert.equal(page.parts.status.textContent, '');
});

test('a press sends the stop at once and asks nothing first', () => {
  const page = shell();
  page.press();
  assert.equal(page.sent.length, 1);
  const { path, options } = page.sent[0];
  assert.equal(path, '/api/broadcast/intent');
  assert.equal(options.method, 'POST');
  assert.equal(options.headers['X-CSRF-Token'], 'tok');
  assert.deepEqual(JSON.parse(options.body), { verb: 'stop_all' });
  assert.equal(page.parts.panel.hidden, false);
  assert.deepEqual(page.accounts(), ['Pressed at 03:04:00Sending STOP ALL. No answer yet.']);
  assert.equal(page.parts.button.disabled, false);
});

test('each result has its own row, in the words for what the app knows', () => {
  const rows = stop.rows({
    results: [
      result('COM1', 'sent'),
      result('COM2', 'failed', { written: 1, of: 3, detail: '1 of 3 commands went to COM2.' }),
      result('COM3', 'failed', { kind: 'busy', detail: 'STOP ALL did not go to COM3. Send it again.' }),
      result('COM4', 'failed', { detail: 'no live connection' }),
      result('COM5', 'unknown'),
      result('COM6', 'held'),
      result('COM7', 'already_stopping'),
      result('COM8', 'skipped', { kind: 'firmware_unknown' }),
      result('COM9', 'a status of a later version'),
    ],
    skipped_boards: [left('COM10', 'unsupported', 'unsupported by this firmware.'),
      left('COM11', 'behind_node', 'COM11 is an LxveNode.'), left('COM12', 'at_gate', 'waiting at its prompt.'),
      left('COM13', 'firmware_unknown', 'firmware unknown.'), left('COM14', 'toString', 'another reason.')],
  });
  assert.deepEqual(rows.map(row => [row.port, row.outcome, row.label]), [
    ['COM1', 'sent', 'Sent'], ['COM2', 'partly', 'Partly written'], ['COM3', 'waited', 'Not sent, port held'],
    ['COM4', 'failed', 'Failed'], ['COM5', 'unknown', 'Not known'], ['COM6', 'held', 'Held back'],
    ['COM7', 'already', 'Already being sent'], ['COM8', 'skipped', 'Skipped, firmware not known'],
    ['COM9', 'unknown', 'Not known'], ['COM10', 'skipped', 'Skipped, no STOP line'],
    ['COM11', 'skipped', 'Skipped, behind a node'], ['COM12', 'skipped', 'Skipped, at its prompt'],
    ['COM13', 'skipped', 'Skipped, firmware not known'], ['COM14', 'skipped', 'Skipped']]);
  assert.equal(rows[1].says, '1 of 3 stop lines were written. The rest were not. The board may still be transmitting.');
  assert.match(rows[2].says, /Send it again\.$/);
  assert.equal(rows[2].words, 'STOP ALL did not go to COM3. Send it again.');
  assert.match(rows[12].says, /first answer named two firmwares/);
  assert.equal(rows[9].words, 'unsupported by this firmware. ' + NOT_SENT);
  assert.equal(stop.counts(rows), '14 boards: 1 sent, 1 partly written, 1 not sent with the port held, 1 failed, ' +
    '2 not known, 1 held back at a gate in doubt, 1 already being sent, 6 skipped.');
  assert.equal(stop.headline(rows), 'The stop was written in full to 1 of 14 boards listed. The others may still be transmitting.');
});

test('no row says that a board stopped, and a stop that was written says the app cannot tell', () => {
  const words = [...Object.values(stop.OUTCOMES), ...Object.values(stop.SKIPS)];
  for (const [label] of words) assert.doesNotMatch(label, /stopped/i);
  for (const entry of words) assert.doesNotMatch(entry.at(-1), /(has|have|was|were|is|are) stopped|stopped transmitting/i);
  assert.match(stop.OUTCOMES.sent[2], /cannot tell from that whether the board stopped/);
  assert.equal(stop.headline(stop.rows({ results: [result('COM1', 'sent'), result('COM2', 'sent')] })),
    'The stop was written to all 2 boards listed. The app cannot tell from that whether a board stopped.');
});

test('a firmware chosen by hand or not proven is marked on its row', () => {
  const marks = stop.rows({ results: [
    result('COM1', 'sent'), result('COM2', 'sent', { firmware_unproven: true }),
    result('COM3', 'sent', { firmware_chosen: true }),
    result('COM4', 'unknown', { firmware_chosen: true, firmware_unproven: true }),
    result('COM5', 'sent', { firmware_chosen: 'yes', firmware_unproven: 1 })] }).map(row => row.mark);
  assert.deepEqual(marks, ['', 'Firmware not proven on this connection', 'Firmware chosen by hand',
    'Firmware chosen by hand, unverified', '']);
});

test('when nothing was sent the page says so, and that boards may still be transmitting', async () => {
  const none = stop.account(409, { error: 'No connected board can do this. Nothing was sent.',
    skipped: [left('COM7', 'at_gate', 'waiting at its prompt.')] });
  assert.equal(none.headline, NOTHING);
  assert.equal(none.note, 'No connected board can do this. Nothing was sent.');
  assert.deepEqual(none.rows.map(row => [row.port, row.label]), [['COM7', 'Skipped, at its prompt']]);
  assert.equal(stop.account(409, { error: 'x', skipped: [] }).counts, '');
  const held = stop.account(200, { results: [result('COM7', 'failed', { kind: 'busy' }), result('COM8', 'held')], skipped_boards: [] });
  assert.equal(held.headline, NOTHING);
  assert.equal(stop.account(200, { results: [result('COM7', 'unknown')] }).headline,
    'The app cannot tell whether STOP ALL reached any board. Boards may still be transmitting.');
  assert.equal(stop.account(503, { error: 'The device layer is not running in this window.' }).headline, NOTHING);
  assert.match(stop.account(403, null).note, /refused the request \(403\)/);
});

test('an answer the page cannot read leaves it not known whether the stop was sent', async () => {
  const unread = 'The app gave no answer this page can read. It is not known whether STOP ALL was sent. ' +
    'Boards may still be transmitting.';
  for (const [status, body] of [[500, null], [200, null], [200, { results: 'all' }], [200, []], [0, null]]) {
    assert.equal(stop.account(status, body).headline, unread);
  }
  const page = shell();
  page.press();
  page.waiting[0].reject(new Error('offline'));
  await settle();
  assert.deepEqual(page.accounts(), ['Pressed at 03:04:00' + unread]);
  page.press();
  page.waiting[1].resolve({ status: 200, json: async () => { throw new Error('not JSON'); } });
  await settle();
  assert.equal(page.accounts()[0], 'Pressed at 03:04:01' + unread);
});

test('a second press goes out while the first is being sent, and each keeps its own account', async () => {
  const page = shell();
  page.press();
  page.press();
  assert.equal(page.sent.length, 2);
  page.waiting[1].resolve(answered(200, { results: [result('COM7', 'already_stopping',
    { detail: 'STOP ALL is already being sent to COM7.' })], skipped_boards: [] }));
  await settle();
  const [second, first] = page.accounts();
  assert.equal(first, 'Pressed at 03:04:00Sending STOP ALL. No answer yet.');
  assert.match(second, /^Pressed at 03:04:01Nothing was sent to any board\./);
  assert.match(second, /COM7 \(marauder\): Already being sent/);
  assert.match(second, /An earlier STOP ALL is still being sent to this board\. This press sent it nothing\./);
  assert.match(second, /STOP ALL is already being sent to COM7\.$/);
  page.waiting[0].resolve(answered(200, { results: [result('COM7', 'sent')], skipped_boards: [] }));
  await settle();
  assert.match(page.accounts()[1], /^Pressed at 03:04:00The stop was written to the one board listed\./);
  assert.match(page.parts.status.textContent, /^Pressed at 03:04:00\. The stop was written/);
});

test('a press still being sent stays on the page when later presses fill it', async () => {
  const page = shell();
  for (let n = 0; n < 9; n++) page.press();
  for (const pending of page.waiting.slice(1)) pending.resolve(answered(409, { error: 'x', skipped: [] }));
  await settle();
  page.press();
  const shown = page.accounts();
  assert.equal(shown.length, 6);
  assert.equal(shown.at(-1), 'Pressed at 03:04:00Sending STOP ALL. No answer yet.');
  assert.match(shown[0], /^Pressed at 03:04:09/);
});

test('what the app and a board said is shown as text, and Hide closes the panel', async () => {
  const page = shell();
  page.press();
  page.waiting[0].resolve(answered(200, { results: [result('<b>COM7</b>', 'sent',
    { firmware: '<i>fw</i>', detail: '<img src=x onerror=alert(1)>' })], skipped_boards: [] }));
  await settle();
  const nodes = all(page.parts.presses, () => true);
  assert.ok(nodes.some(node => node.own === '<img src=x onerror=alert(1)>'));
  assert.ok(nodes.some(node => node.own === '<b>COM7</b>'));
  assert.ok(nodes.every(node => !('innerHTML' in node)));
  page.parts.hide.click();
  assert.equal(page.parts.panel.hidden, true);
  page.press();
  assert.equal(page.parts.panel.hidden, false);
});

test('an owed stop can be withdrawn and its ending is shown as text', async () => {
  const page = shell();
  page.press();
  page.waiting[0].resolve(answered(200, {
    results: [result('COM7', 'owed', { kind: 'owed', detail: 'STOP ALL has not gone to COM7.' })],
    owed_stops: [{ port: 'COM7', state: 'owed' }], skipped_boards: [],
  }));
  await settle();
  assert.match(page.accounts()[0], /Owed, not sent/);
  const withdraw = all(page.parts.panel, node => node.own === 'Withdraw')[0];
  assert.ok(withdraw);
  withdraw.click();
  assert.equal(page.sent[1].path, '/api/broadcast/owed/withdraw');
  assert.deepEqual(JSON.parse(page.sent[1].options.body), { port: 'COM7' });
  page.waiting[1].resolve(answered(200, {
    owed_stops: [{ port: 'COM7', state: 'withdrawn', detail: 'Withdrawn before STOP ALL was sent.' }],
  }));
  await settle();
  assert.ok(all(page.parts.panel, node => node.own.includes('Withdrawn. Nothing was sent.')).length);
  assert.equal(all(page.parts.panel, node => node.own === 'Withdraw').length, 0);
});

test('a late reply cannot revive a withdrawn stop or lose a disconnected board', async () => {
  const page = shell();
  const pending = { port: 'A', firmware: 'marauder', state: 'owed', owed_id: 17 };
  const reply = answered(200, {
    results: [result('A', 'owed', { owed_id: 17 }),
      result('B', 'failed', { kind: 'not_connected', detail: 'The connection ended.' })],
    skipped_boards: [left('C', 'unsupported', 'No stop line.')], owed_stops: [pending],
  });
  page.press();
  page.press();
  page.waiting[1].resolve(reply);
  await settle();
  const pendingText = 'Another action holds this port. When the port is free, the app checks whether it can send a stop.';
  assert.ok(page.accounts().some(account => account.includes(pendingText)));
  all(page.parts.panel, node => node.own === 'Withdraw')[0].click();
  assert.deepEqual(JSON.parse(page.sent[2].options.body), { port: 'A', owed_id: 17 });
  page.waiting[2].resolve(answered(200, { owed_stops: [{ ...pending, state: 'withdrawn' }] }));
  await settle();
  page.waiting[0].resolve(reply);
  await settle();
  assert.equal(all(page.parts.panel, node => node.own === 'Withdraw').length, 0);
  for (const account of page.accounts()) {
    assert.match(account, /3 boards/);
    assert.match(account, /A \(marauder\): Withdrawn/);
    assert.ok(!account.includes(pendingText));
    assert.match(account, /B \(marauder\): Connection lost/);
    assert.match(account, /C \(marauder\): Skipped/);
  }
});

test('an owed Flipper write stays unconfirmed and a later stop has its own row', async () => {
  const page = shell();
  const pending = { port: 'A', firmware: 'flipper', state: 'owed', owed_id: 15 };
  page.press();
  page.waiting[0].resolve(answered(200, {
    results: [result('A', 'owed', { firmware: 'flipper', owed_id: 15 })], owed_stops: [pending],
  }));
  await settle();
  page.press();
  page.waiting[1].resolve(answered(409, {
    skipped: [], owed_stops: [{ ...pending, state: 'sent', written: 1, of: 1, firmware_unproven: true }],
  }));
  await settle();
  page.press();
  page.waiting[2].resolve(answered(200, {
    results: [result('A', 'owed', { firmware: 'flipper', owed_id: 18 })],
    owed_stops: [{ ...pending, owed_id: 18 }],
  }));
  await settle();
  const [later, empty, first] = page.accounts();
  assert.match(first, /Written, stop unconfirmed/);
  assert.match(first, /Firmware not proven/);
  assert.doesNotMatch(empty, /flipper/);
  assert.match(later, /Owed, not sent/);
  assert.equal(stop.rows({ results: [result('A', 'sent', { firmware: 'flipper' })] })[0].label,
    'Written, stop unconfirmed');
});

test('STOP ALL says what of the app it asked to stop, and what it could not tell', () => {
  const sent = { results: [result('COM7', 'sent')], skipped_boards: [] };
  assert.equal(stop.account(200, { ...sent, field_stopped: ['drive', 'listen'], macro_stopped: true }).note,
    'Also asked to stop in the app: the macro being played, the Drive session and Listen.');
  assert.equal(stop.account(503, { error: 'No device layer.', field_stopped: ['uploads'] }).note,
    'No device layer. Also asked to stop in the app: the upload queue.');
  assert.equal(stop.account(409, { error: 'x', skipped: [], field_stopped: null, macro_stopped: null }).note,
    'x Not known whether a macro being played and the app\'s field work were asked to stop.');
  assert.equal(stop.account(200, sent).note, '');
});

test('the receipts and the activity log name the app\'s work alike', () => {
  const activity = require('../src/ui/web/static/activity_log.js');
  const names = map => JSON.stringify([...map]);
  assert.equal(names(stop.APP_WORK), names(activity.APP_WORK));
});
