// Activity log entries come from the server.
// The card needs to display them even when a record is incomplete.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const log = require('../src/ui/web/static/activity_log.js');
const { fakeDocument, all, byId, button } = require('./fake_dom.cjs');

const record = (action, details = {}, at = '2026-11-12T23:33:41+00:00') => ({ at, action, details });
const says = (action, details) => log.sentence(record(action, details));

// Record descriptions

test('a command is shown as it was recorded, and says when a password was left out', () => {
  assert.equal(says('serial_command', { ip: '127.0.0.1', user: 'admin', port: 'COM7', command: 'scanap' }),
    'Sent to COM7: scanap');
  assert.equal(says('serial_command_ws', { port: 'COM7', command: 'join -a 3 -p [removed]', secret_removed: true }),
    'Sent to COM7: join -a 3 -p [removed] (a password was left out of this record)');
  assert.equal(says('serial_broadcast', { port: 'COM8', command: 'stopscan', offensive: false }),
    'Sent to COM8, as one of several boards: stopscan');
});

test('a command that may have reached the board says the app cannot tell, never that it was sent', () => {
  const unsure = ' The write began and then failed, so the app cannot tell whether it reached the board.';
  assert.equal(says('serial_command', { ip: '127.0.0.1', port: 'COM7', command: '', not_known: 'help' }),
    'Tried to send to COM7: help.' + unsure);
  assert.equal(says('serial_command_ws', { port: 'COM7', command: '', not_known: 'help' }),
    'Tried to send to COM7: help.' + unsure);
  assert.equal(says('serial_broadcast', { port: 'COM8', command: '', not_known: 'stopscan', offensive: false }),
    'Tried to send to COM8, as one of several boards: stopscan.' + unsure);
  assert.equal(says('serial_command', { port: 'COM7', command: '', not_known: 'join -a 3 -p [removed]',
    secret_removed: true }),
  'Tried to send to COM7: join -a 3 -p [removed] (a password was left out of this record).' + unsure);
  assert.equal(says('serial_command', { port: 'COM7', command: 'help', not_known: '' }), 'Sent to COM7: help');
});

test('an arm step that may have reached the board says which step, and that the app cannot tell', () => {
  const unsure = ' The write began and then failed, so the app cannot tell whether it reached the board.';
  const at = { ip: '127.0.0.1', user: 'admin', port: 'COM7', answered: false, not_known: true };
  assert.equal(says('arm_step', { ...at, step: 'disarm' }), 'Tried to send disarm to COM7.' + unsure);
  assert.equal(says('arm_step', { ...at, step: 'confirm' }), 'Tried to send an arm code to COM7.' + unsure);
  assert.equal(says('arm_step', { ...at, step: 'request' }),
    'Tried to send a request for an arm code to COM7.' + unsure);
  assert.equal(says('arm_step', { ...at, step: 'status' }),
    'Tried to send a question about its arm state to COM7.' + unsure);
  assert.equal(says('arm_step', { ...at, step: 'constructor' }),
    'Tried to send a step of the arm gate to COM7.' + unsure);
  assert.equal(says('arm_step', { step: 'disarm', not_known: true }), 'Tried to send disarm to a board.' + unsure);
  assert.equal(says('arm_step', { ...at, step: 'disarm', not_known: 'yes' }),
    'Sent disarm to COM7. The board did not answer about its arm state.');
});

test('the access gate is told apart from a board\'s Dead Man\'s Switch', () => {
  assert.equal(says('access_gate_unlocked', { by: 'password' }), 'The access gate was passed with the password.');
  assert.equal(says('access_gate_unlocked', { by: 'password and key' }),
    'The access gate was passed with the password and the USB key.');
  assert.equal(says('access_gate_unlocked', { by: 'recovery code', vault_locked: true }),
    'The access gate was passed with the recovery code. The encrypted vault could not be opened.');
  assert.match(says('access_gate_unlocked', { by: 'gate off' }), /^The app started without asking: the access gate is off/);
  assert.equal(says('gate_unlock', { port: 'COM7', unlocked: true }),
    "Answered the Dead Man's Switch on COM7. The board unlocked.");
  assert.equal(says('gate_unlock', { port: 'COM7', unlocked: false }),
    "Answered the Dead Man's Switch on COM7. The board did not unlock.");
});

test('an unlock that may have reached the gate says the app cannot tell and that it may have counted', () => {
  const unsure = ' The write began and then failed, so the app cannot tell whether the password reached ' +
    'the board, and the gate may have counted it as a wrong attempt.';
  assert.equal(says('gate_unlock', { ip: '127.0.0.1', user: 'admin', port: 'COM3', not_known: true }),
    "Tried to answer the Dead Man's Switch on COM3." + unsure);
  assert.equal(says('gate_unlock', { not_known: true }), "Tried to answer the Dead Man's Switch." + unsure);
  assert.equal(says('gate_unlock', { port: 'COM3', not_known: 'yes' }), "Answered the Dead Man's Switch on COM3.");
  assert.equal(says('gate_unlock', { port: 'COM3', unlocked: true, not_known: false }),
    "Answered the Dead Man's Switch on COM3. The board unlocked.");
});

test('a start that was refused says why, and a reason with no words is still shown', () => {
  assert.equal(says('access_gate_refused', { why: 'settings unreadable' }),
    "The app did not start: the access gate's settings cannot be read.");
  assert.equal(says('access_gate_refused', { why: 'not unlocked' }),
    'The app did not start: the access gate was not unlocked.');
  assert.equal(says('access_gate_refused', { why: 'something new' }),
    'The app did not start: the access gate refused (something new).');
});

test('a duress wipe, the start it refuses and the fresh start each have their words', () => {
  assert.equal(says('access_gate_wiped', { after_failures: 3, complete: true }),
    "The duress wipe ran after 3 wrong secrets in a row. The app's keys were destroyed.");
  assert.equal(says('access_gate_wiped', { after_failures: 3, complete: false }),
    'The duress wipe ran after 3 wrong secrets in a row. It could not destroy everything.');
  assert.equal(says('access_gate_refused', { why: 'wiped' }),
    'The app did not start: this copy was wiped after failed unlocks, and is shut until it is started fresh.');
  assert.equal(says('access_gate_reset_after_wipe', { destroyed: 0 }), 'A wiped copy was started fresh.');
  assert.equal(says('access_gate_reset_after_wipe', { destroyed: 4 }),
    'A wiped copy was started fresh. 4 protected files that the wipe had left were destroyed.');
  assert.equal(says('access_gate_reset_after_wipe', { destroyed: 1 }),
    'A wiped copy was started fresh. 1 protected file that the wipe had left was destroyed.');
});

test('a wrong answer at the gate says where it was asked, how many there are, and a lockout', () => {
  assert.equal(says('access_gate_attempt_failed', { why: 'admin password required', failed_attempts: 2, locked_for: 30 }),
    'A wrong answer at the access gate (admin password required). Failed attempts in a row: 2. Locked for 30 seconds.');
  assert.equal(says('access_gate_attempt_failed', { why: 'admin password required', failed_attempts: 1, in_session: true }),
    'A wrong answer at the access gate, asked again inside the app (admin password required). Failed attempts in a row: 1.');
});

test('each change of the gate has its own words', () => {
  assert.equal(says('access_gate_key_made', { key_id: 'CCK-AB12CD34' }), 'A USB key was made (CCK-AB12CD34).');
  assert.equal(says('access_gate_policy_set', { policy: 'either' }), 'A start now asks for the password or the key.');
  assert.equal(says('access_gate_duress_wipe_set', { after_failures: 9 }), 'The duress wipe was set to 9 failed attempts.');
  assert.equal(says('access_gate_duress_wipe_set', { after_failures: 0 }), 'The duress wipe was turned off.');
  assert.equal(says('access_gate_recovery_code_confirmed', { by: 'use' }),
    "The new recovery code was used at the gate, and is the gate's code now.");
  assert.equal(says('access_gate_recovery_code_removed', { vault_slot_kept: true }),
    "The gate's recovery code was removed. It may still open the vault's file until the vault is next opened and settled.");
  assert.equal(says('access_gate_removed', { vault_kept: true }),
    'The access gate was removed. The encrypted vault is kept, and the app opens it by itself.');
  assert.equal(says('access_gate_removed', { vault_kept: false }), 'The access gate was removed.');
  assert.equal(says('access_gate_recovered', { by: 'recovery code', new_password: true }),
    'The access gate was rebuilt from what opened the vault: the recovery code, and a new admin password was set.');
});

test('a failed sign-in says what is known of it, and never shows a name that was not the name', () => {
  assert.equal(says('web_auth_fail', { ip: '127.0.0.1', user: 'admin', presented: true }),
    'A sign-in as admin with a wrong password was refused.');
  assert.equal(says('web_auth_fail', { ip: '127.0.0.1', user: null, presented: true }),
    'A sign-in under a wrong name was refused.');
  assert.equal(says('web_auth_fail', { ip: '127.0.0.1', user: null, presented: false }),
    'A request with no sign-in was refused.');
});

test('an address is shown when it is not this computer', () => {
  assert.equal(says('web_auth_ok', { ip: '192.168.1.50', user: 'admin' }),
    'Signed in to the web interface as admin. From 192.168.1.50.');
  for (const here of ['127.0.0.1', '::1', '::ffff:127.0.0.1']) {
    assert.equal(says('web_auth_ok', { ip: here, user: 'admin' }), 'Signed in to the web interface as admin.');
  }
});

test('a count of repeats is said in words, on the record that carries it and on one of its own', () => {
  assert.equal(says('web_auth_fail', { ip: '192.168.1.50', user: null, presented: false, repeats: 37 }),
    'A request with no sign-in was refused. From 192.168.1.50. The same happened 37 more times before this, counted and not written.');
  assert.equal(says('web_auth_ratelimited', { repeats: 1, source: '192.168.1.50', summary: true }),
    '1 more time, counted and not written one by one: A sign-in attempt was turned away: too many in a short time. From 192.168.1.50.');
  assert.equal(says('access_gate_locked', { repeats: 2, source: 'gate', summary: true }),
    '2 more times, counted and not written one by one: The access gate was asked while it was locked.');
});

test('reading a board, backing it up, writing a backup back and erasing each have their words', () => {
  const backup = 'esp32_20261113_102030.bin';
  assert.equal(says('board_read', { port: 'COM7' }), 'Asked esptool what chip the board on COM7 has.');
  assert.equal(says('backup', { port: 'COM7' }), 'Started a backup of the board on COM7.');
  assert.equal(says('backup_delete', { name: backup }), 'Deleted the backup ' + backup + '.');
  assert.equal(says('restore', { port: 'COM7', name: backup }),
    'Started writing the backup ' + backup + ' back to the board on COM7.');
  assert.equal(says('erase', { port: 'COM7' }), 'Started erasing the board on COM7.');
});

test('asking to stop the work on a board has its words', () => {
  assert.equal(says('work_cancel', { port: 'COM7', work: '0a1b2c3d' }), 'Asked to stop the work on COM7.');
  assert.equal(says('work_cancel', { port: 'COM7', work: '' }), 'Asked to stop the work on COM7.');
});

test('a firmware file that is taken in or deleted has its words', () => {
  assert.equal(says('firmware_file_add', { name: 'marauder.bin', size: 1048576 }),
    'Took the firmware file marauder.bin into the app, 1048576 bytes.');
  assert.equal(says('firmware_file_add', { name: 'one.bin', size: 1 }),
    'Took the firmware file one.bin into the app, 1 byte.');
  assert.equal(says('firmware_file_add', { name: 'marauder.bin' }),
    'Took the firmware file marauder.bin into the app.');
  assert.equal(says('firmware_file_delete', { name: 'marauder.bin' }),
    'Deleted the firmware file marauder.bin.');
  assert.equal(says('flash_file', { name: 'marauder.bin', port: 'COM7', place: '' }),
    'Started flashing the file marauder.bin to COM7.');
  assert.equal(says('flash_file', { name: 'nvs.bin', port: 'COM7', place: '0x9000' }),
    'Started flashing the file nvs.bin to COM7, as it is, from 0x9000 on.');
});

test('a capture that is deleted has its words', () => {
  assert.equal(says('capture_delete', { key: 'pmkid:02:00:00:00:00:01' }),
    'Deleted the capture pmkid:02:00:00:00:00:01.');
  assert.equal(says('capture_delete', {}), 'Deleted the capture.');
  assert.equal(says('capture_delete', { key: 'pmkid:02:00:00:00:00:01', saved: true }),
    'Deleted the capture pmkid:02:00:00:00:00:01.');
  assert.equal(says('capture_delete', { key: 'pmkid:02:00:00:00:00:01', saved: false }),
    'Deleted the capture pmkid:02:00:00:00:00:01. It could not be saved, so it is back when ' +
    'the app starts again.');
});

test('a target that is removed by hand has its words', () => {
  assert.equal(says('target_removed', { key: 'ap:02:00:00:00:00:01' }),
    'Removed the target ap:02:00:00:00:00:01 from the list.');
  assert.equal(says('target_removed', {}), 'Removed the target from the list.');
});

test('a RuView start says whether its name was checked against the server\'s list', () => {
  assert.equal(says('ruview_recording_start', { id: 'walk_3f9a2c', exact: false, success: true, checked: true }),
    'Asked RuView to start the recording walk_3f9a2c. Its name was checked against the server\'s list first.');
  assert.equal(says('ruview_recording_start', { id: 'walk_3f9a2c', exact: false, success: true, checked: false }),
    'Asked RuView to start the recording walk_3f9a2c. Its name could not be checked against the server\'s list.');
  assert.equal(says('ruview_recording_start', { id: 'walk_3f9a2c', exact: false, success: null, checked: false }),
    'Asked RuView to start the recording walk_3f9a2c. Its name could not be checked against the server\'s list.');
  assert.equal(says('ruview_recording_start', { id: 'walk', exact: true, success: false, checked: true }),
    'Asked RuView to start the recording walk. It did not. Its name was checked against the server\'s list first.');
  assert.equal(says('ruview_recording_start', { id: 'walk', success: true }),
    'Asked RuView to start the recording walk.', 'a record written before the check was recorded says nothing of it');
});

test('a BLE report removed by hand, and the BLE report list cleared, have their words', () => {
  assert.equal(says('ble_report_removed', { observation_id: '7' }), 'Removed a BLE report from the list.');
  assert.equal(says('ble_reports_cleared', { count: 200 }), 'The BLE report list was cleared (200 reports).');
  assert.equal(says('ble_reports_cleared', { count: 1 }), 'The BLE report list was cleared (1 report).');
  assert.equal(says('ble_reports_cleared', {}), 'The BLE report list was cleared.');
});

test('a BLE history cleared by hand has its words', () => {
  assert.equal(says('ble_history_cleared', { count: 4096 }), 'The BLE history was cleared (4096 reports).');
  assert.equal(says('ble_history_cleared', { count: 1 }), 'The BLE history was cleared (1 report).');
  assert.equal(says('ble_history_cleared', {}), 'The BLE history was cleared.');
});

test('firmware choices and clears say which name the board has', () => {
  assert.equal(says('device_firmware_chosen', {
    port: 'COM7', from_firmware: 'marauder', to_firmware: 'ghost-esp'
  }), 'Chose firmware ghost-esp on COM7, instead of marauder. It is unverified.');
  assert.equal(says('device_firmware_cleared', {
    port: 'COM7', from_firmware: 'ghost-esp', to_firmware: 'marauder'
  }), 'Cleared the firmware choice on COM7. The earlier name marauder is back.');
  assert.equal(says('device_firmware_cleared', {
    port: 'COM7', from_firmware: 'ghost-esp', to_firmware: ''
  }), 'Cleared the firmware choice on COM7. The firmware is unknown.');
});

test('a record with no words of its own is shown with its name and what it holds', () => {
  assert.equal(says('mission_start', { ip: '127.0.0.1', user: 'admin', name: 'sweep', nodes: 3, on: true }),
    'mission start: name sweep, nodes 3, on true.');
  assert.equal(says('mission_stop', {}), 'mission stop.');
  assert.equal(log.sentence({ at: 'x' }), 'A record with no name.');
  for (const broken of [null, undefined, 7, 'text', { action: 'flash', details: null }, { action: 'flash', details: [1] }]) {
    assert.equal(typeof log.sentence(broken), 'string');
  }
});

test('every kind of record makes a sentence from details that are missing or of the wrong kind', () => {
  for (const action of Object.keys(log.WORDS)) {
    for (const details of [{}, { port: 7, user: {}, command: null, by: [], why: 3, repeats: 'many', count: -1 }]) {
      const made = log.WORDS[action](details);
      assert.ok(typeof made === 'string' && made.length > 5 && !/undefined|null|NaN|\[object/.test(made), action + ': ' + made);
    }
  }
});

test('the words of a kind of record with every detail hold no placeholder', () => {
  const full = { port: 'COM7', command: 'scanap', user: 'admin', profile: 'marauder', node_id: 'n1', role: 'scout',
    macro: 'm1', name: 'r1', scan: 's1', targets: '127.0.0.1', engine: 'nmap', level: 'safe', label: 'lab', path: 'C:/nmap.exe',
    url: 'http://127.0.0.1:8080', id: 'rec1', ssid: 'NET7', bssid: 'AA:BB:CC:DD:EE:FF', job: 'j1', tool: 'hashcat',
    wordlist: 'rockyou', op: 'reboot', admin_ip: '192.168.1.1', key_id: 'CCK-1', policy: 'both', by: 'password',
    why: 'locked', file_before: 'audit-trail.1.jsonl', new_user: 'ace', records_removed: 5, failed_attempts: 2,
    locked_for: 30, remaining_secs: 30, remaining: 30, after_failures: 9, count: 4, created: true, enabled: true,
    complete: true, destroyed: 2,
    offensive: true, removed: true, unlocked: true, identified: true, gated: false, vault_kept: true,
    token_set: true, success: true, detailed: true, secret_removed: true, in_session: true, presented: true };
  for (const action of Object.keys(log.WORDS)) {
    const made = log.WORDS[action](full);
    assert.ok(/^[A-Za-z].*[.)a-z0-9\]]$/.test(made) && !/undefined|null|NaN|\[object| {2}| \./.test(made), action + ': ' + made);
  }
});

// Timestamps and sizes

test('a time is shown in this computer\'s time, and a time that cannot be read is left empty', () => {
  assert.equal(log.when(new Date(2026, 10, 12, 18, 33, 41).toISOString()), '2026-11-12 18:33:41');
  assert.equal(log.when(new Date(2026, 0, 2, 3, 4, 5).toISOString()), '2026-01-02 03:04:05');
  for (const unreadable of ['yesterday', '', null, undefined, 1731454421]) assert.equal(log.when(unreadable), '');
});

test('a size is said in the unit that fits it', () => {
  assert.equal(log.size(0), '0 bytes');
  assert.equal(log.size(1), '1 byte');
  assert.equal(log.size(1023), '1023 bytes');
  assert.equal(log.size(32768), '32 KB');
  assert.equal(log.size(4 * 1024 * 1024), '4 MB');
  assert.equal(log.size(1572864), '1.5 MB');
  for (const none of [-1, 1.5, '32', null, undefined]) assert.equal(log.size(none), '');
});

// Log summaries

const KEPT = { kept: true, path: 'C:\\Users\\ace\\.cyber-controller\\audit-trail.jsonl', bytes: 32768,
  limit_bytes: 16 * 1024 * 1024, shown: 200, records: [record('app_start')] };

test('the card says where the log is, how large, that it is not encrypted, and how much is shown', () => {
  assert.deepEqual(log.summary(KEPT), [
    'Kept in C:\\Users\\ace\\.cyber-controller\\audit-trail.jsonl',
    'Size: 32 KB of at most 16 MB. When it is full, nothing more is written until its oldest file is deleted or it is cleared.',
    log.PLAIN,
    'Shown: all 1 record, newest first.']);
  assert.match(log.PLAIN, /not encrypted/);
  assert.match(log.PLAIN, /A password in a command is left out/);
  const full = { ...KEPT, records: Array.from({ length: 200 }, () => record('flash')) };
  assert.equal(log.summary(full)[3], 'Shown: the last 200 records, newest first.');
  assert.equal(log.summary({ ...KEPT, records: [] })[3], 'It holds no record.');
  assert.equal(log.summary({ ...KEPT, path: null })[0], 'Kept in memory only, until the app closes.');
});

test('records from an earlier version are said to be there, with what removes them', () => {
  const lines = log.summary({ ...KEPT, older_records: true });
  assert.equal(lines[3], log.OLDER);
  assert.match(log.OLDER, /earlier version/);
  assert.match(log.OLDER, /Clearing the log removes them\.$/);
  for (const not_true of [false, 'true', 1, undefined]) {
    assert.ok(!log.summary({ ...KEPT, older_records: not_true }).includes(log.OLDER));
  }
});

test('a log that is not kept, or cannot be read, is never worded as an empty log', () => {
  assert.deepEqual(log.summary({ kept: false }), [log.NOT_KEPT]);
  for (const unreadable of [null, undefined, 'text', 7]) assert.deepEqual(log.summary(unreadable), [log.UNREADABLE]);
  for (const not_true of [{ kept: 'true', records: [] }, { records: [] }, { kept: 1 }]) {
    assert.deepEqual(log.summary(not_true), [log.NOT_KEPT]);
  }
});

test('a whole chain is said to prove no more than it proves', () => {
  const whole = log.verdict({ whole: true, first_bad: -1, records: 3, unread: 0, unchecked: 0 });
  assert.match(whole, /^The chain is whole over 3 records: none was damaged, cut off or moved\./);
  assert.match(whole, /does not prove that nobody rewrote the file/);
  assert.equal(log.verdict({ whole: false, first_bad: 1, records: 3 }),
    'The chain breaks at record 2, counted from the oldest of 3 records. A record was damaged, changed or removed there, or the file was cut.');
  for (const unreadable of [null, {}, { whole: 'yes' }, 'ok']) {
    assert.equal(log.verdict(unreadable), 'The check gave no answer that can be read.');
  }
});

// Card controls

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

async function page({ shown = KEPT, answers = {} } = {}) {
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const calls = [];
  const world = { log: shown };
  const reply = (status, body) => ({ status, json: async () => { if (body === undefined) throw new Error('not JSON'); return body; } });
  const fetch = async (url, options = {}) => {
    const sent = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ url, method: options.method || 'GET', body: sent, headers: options.headers || {} });
    if (url in answers) {
      const made = typeof answers[url] === 'function' ? answers[url](sent, world) : answers[url];
      if (made === 'no answer') throw new Error('the app is gone');
      return reply(made.status, made.body);
    }
    if (url === '/api/activity-log') return world.log === null ? reply(500, undefined) : reply(200, world.log);
    throw new Error('the test has no answer for ' + url);
  };
  const card = log.mount(doc, root, { fetch, csrf: 'tok' });
  await settle();
  const press = async label => {
    const found = button(root, label);
    assert.ok(found, 'no button "' + label + '" is shown. Shown: ' +
      all(root, n => n.tagName === 'BUTTON' && n.shown).map(n => n.textContent).join(' | '));
    found.click();
    await settle();
  };
  const classed = name => all(root, node => node.className.split(' ').includes(name))[0];
  return { doc, root, calls, world, card, press,
    posts: () => calls.filter(call => call.method === 'POST'),
    shown: label => !!button(root, label),
    rows: () => all(root, node => node.tagName === 'TR' && node.parentNode.tagName === 'TBODY')
      .map(row => row.children.map(cell => cell.textContent)),
    words: () => classed('activity-summary').children.map(line => line.textContent),
    said: () => classed('activity-said').textContent,
    checked: () => classed('activity-checked').textContent,
    field: () => byId(root, 'activity-current') };
}
const CLEARED = removed => ({ status: 200, body: { ok: true, removed, recorded: 'written', ...KEPT,
  records: [record('log_cleared', { records_removed: removed })] } });

test('the card shows the records newest first, each with its time and its words', async () => {
  const p = await page({ shown: { ...KEPT, records: [
    record('flash', { ip: '127.0.0.1', port: 'COM7', profile: 'marauder' }, new Date(2026, 10, 12, 18, 33, 41).toISOString()),
    record('app_start', {}, new Date(2026, 10, 12, 18, 30, 0).toISOString())] } });

  assert.deepEqual(p.rows(), [['2026-11-12 18:33:41', 'Started flashing marauder to COM7.'], ['2026-11-12 18:30:00', 'The app started.']]);
  assert.equal(p.words()[0], 'Kept in C:\\Users\\ace\\.cyber-controller\\audit-trail.jsonl');
  assert.deepEqual(p.calls.map(call => call.method + ' ' + call.url), ['GET /api/activity-log']);
});

test('a record is shown as text, whatever it holds', async () => {
  const p = await page({ shown: { ...KEPT, records: [
    record('serial_command', { port: 'COM7', command: '<img src=x onerror=alert(1)>' })] } });

  const cell = all(p.root, node => node.tagName === 'TD' && node.className.includes('activity-what'))[0];
  assert.equal(cell.own, 'Sent to COM7: <img src=x onerror=alert(1)>');
  assert.equal(cell.children.length, 0, 'the command was made into nodes');
});

test('a log that cannot be read offers nothing to check or clear', async () => {
  const p = await page({ shown: null });

  assert.deepEqual(p.words(), [log.UNREADABLE]);
  assert.ok(p.shown('Refresh') && !p.shown('Check the chain') && !p.shown('Clear the log…'));
  assert.deepEqual(p.rows(), []);
});

test('an app that keeps no log says so', async () => {
  const p = await page({ shown: { kept: false } });

  assert.deepEqual(p.words(), [log.NOT_KEPT]);
  assert.ok(!p.shown('Check the chain') && !p.shown('Clear the log…'));
});

test('refresh reads the log again', async () => {
  const p = await page();
  p.world.log = { ...KEPT, records: [record('flash', { port: 'COM9', profile: 'ghost' }), record('app_start')] };

  await p.press('Refresh');

  assert.equal(p.rows().length, 2);
  assert.equal(p.rows()[0][1], 'Started flashing ghost to COM9.');
});

test('a check says what it found, and sends the page\'s token', async () => {
  const p = await page({ answers: { '/api/activity-log/check': { status: 200,
    body: { whole: true, first_bad: -1, records: 1, unread: 0, unchecked: 0 } } } });

  await p.press('Check the chain');

  assert.match(p.checked(), /^The chain is whole over 1 record: /);
  assert.equal(p.posts()[0].headers['X-CSRF-Token'], 'tok');
});

test('a check that finds a break says where', async () => {
  const p = await page({ answers: { '/api/activity-log/check': { status: 200, body: { whole: false, first_bad: 4, records: 9 } } } });

  await p.press('Check the chain');

  assert.match(p.checked(), /^The chain breaks at record 5, counted from the oldest of 9 records\./);
});

test('clearing warns first, and keeping it sends nothing', async () => {
  const p = await page();

  await p.press('Clear the log…');
  assert.ok(all(p.root, node => node.shown && node.own === log.CLEAR_WARNING).length === 1);
  assert.ok(!p.shown('Clear the log…') && p.shown('Clear the log') && p.shown('Keep it'));
  assert.ok(!p.field().shown, 'a password is asked for before the gate has asked');
  await p.press('Keep it');

  assert.deepEqual(p.posts(), []);
  assert.ok(p.shown('Clear the log…') && !p.shown('Keep it'));
});

test('keeping the log empties the field of what was typed for the gate', async () => {
  const p = await page({ answers: { '/api/activity-log/clear': { status: 403,
    body: { error: 'not_proved', message: 'Type the current admin password.' } } } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  p.field().value = 'p0';

  await p.press('Keep it');

  assert.equal(p.field().value, '');
  assert.ok(!p.field().shown && p.shown('Clear the log…'));
});

test('with no gate the log is cleared at once, and the one record that is left is shown', async () => {
  const p = await page({ answers: { '/api/activity-log/clear': CLEARED(41) } });

  await p.press('Clear the log…');
  await p.press('Clear the log');

  assert.deepEqual(p.posts()[0].body, {});
  assert.equal(p.said(), 'The log is cleared. 41 records went. The clear was recorded in the activity log.');
  assert.deepEqual(p.rows().map(row => row[1]), ['The log was cleared. 41 records went.']);
  assert.ok(p.shown('Clear the log…') && !p.shown('Keep it'));
});

test('a gate that is set is asked first: its question is shown, and the answer is sent once', async () => {
  const asks = 'Type the current admin password, or put the key in its drive.';
  const p = await page({ answers: { '/api/activity-log/clear': sent => (sent.current === 'p0' ? CLEARED(7) :
    { status: 403, body: { error: 'not_proved', message: asks } }) } });

  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.ok(p.field().shown, 'the gate asked and no field is shown');
  assert.ok(all(p.root, node => node.shown && node.own === asks).length === 1);
  assert.equal(p.rows().length, 1, 'nothing went');

  p.field().value = 'p0';
  await p.press('Clear the log');

  assert.deepEqual(p.posts().map(call => call.body), [{}, { current: 'p0' }]);
  assert.equal(p.field().value, '', 'what was typed stayed in the page');
  assert.equal(p.said(), 'The log is cleared. 7 records went. The clear was recorded in the activity log.');
  assert.ok(!p.field().shown);
});

test('a wrong answer leaves the log as it was, and the field is emptied', async () => {
  const refused = { status: 403, body: { error: 'not_proved', message: 'access denied: admin password required (failed: 1)' } };
  const p = await page({ answers: { '/api/activity-log/clear': refused } });

  await p.press('Clear the log…');
  await p.press('Clear the log');
  p.field().value = 'not the password';
  await p.press('Clear the log');

  assert.equal(p.field().value, '');
  assert.equal(p.rows().length, 1);
  assert.ok(all(p.root, node => node.shown && node.own === refused.body.message).length === 1);
});

test('from another computer the card says where the log is cleared, and stops offering it', async () => {
  const p = await page({ answers: { '/api/activity-log/clear': { status: 403, body: { error: 'not_here', message: 'x' } } } });

  await p.press('Clear the log…');
  await p.press('Clear the log');

  assert.ok(all(p.root, node => node.shown && node.own === 'x').length === 1);
  assert.ok(!p.shown('Clear the log…') && !p.shown('Clear the log'));
  assert.ok(p.shown('Check the chain'), 'reading and checking stay');
});

// A local browser reached the app through another hostname.
const HERE_BY_ANOTHER_NAME = "The activity log is cleared only at this computer: in the app's own window, or in a " +
  'browser on it while the app is open to this computer alone. On this computer, use 127.0.0.1 or localhost ' +
  'with the same port.';

async function clearedWith(answer) {
  const p = await page({ answers: { '/api/activity-log/clear': answer } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  return p;
}
const footnotes = p => all(p.root, node => node.shown && node.className === 'footnote').map(node => node.own);

test('a refusal here shows the words the app sent, with the address that works', async () => {
  const p = await clearedWith({ status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } });
  assert.deepEqual(footnotes(p), [HERE_BY_ANOTHER_NAME]);
  assert.equal(p.said(), '');
});

test('a refusal here with no words of its own says where the log is cleared, as before', async () => {
  for (const body of [{ error: 'not_here' }, { error: 'not_here', message: '' }, { error: 'not_here', message: null },
    { error: 'not_here', message: ['a list'] }, { error: 'not_here', message: 7 },
    { error: 'not_here', message: { said: 'an object' } }]) {
    assert.deepEqual(footnotes(await clearedWith({ status: 403, body })), [log.ELSEWHERE], JSON.stringify(body));
  }
});

test('the words a refusal sent are shown as text, never as markup', async () => {
  const message = '<img src=x onerror="alert(1)"> & <b>bold</b>';
  const p = await clearedWith({ status: 403, body: { error: 'not_here', message } });
  assert.deepEqual(footnotes(p), [message]);
  assert.deepEqual(all(p.root, node => 'innerHTML' in node), []);
});

test('an answer that is no refusal here leaves the card as it was', async () => {
  for (const [answer, said] of [
    [{ status: 403, body: { error: 'not_proved', message: HERE_BY_ANOTHER_NAME } }, ''],
    [{ status: 500, body: { error: 'cleared_in_part', message: HERE_BY_ANOTHER_NAME } }, HERE_BY_ANOTHER_NAME],
    ['no answer', 'The app did not answer. Nothing is known to have changed.']]) {
    const p = await clearedWith(answer);
    const note = all(p.root, node => node.className === 'footnote' && node.own === log.ELSEWHERE);
    assert.equal(note.length, 1, JSON.stringify(answer));
    assert.ok(!note[0].shown, JSON.stringify(answer));
    assert.equal(p.said(), said, JSON.stringify(answer));
  }
});

test('only words are taken for what the app said', async () => {
  for (const message of [7, 0, { said: 'an object' }, ['a list'], true, '']) {
    const what = JSON.stringify(message);
    const refused = await clearedWith({ status: 409, body: { error: 'log_busy', message } });
    assert.equal(refused.said(), 'The app refused and gave no reason.', what);

    const cleared = await clearedWith({ status: 200, body: { ...CLEARED(3).body, message } });
    assert.equal(cleared.said(), 'The log is cleared. 3 records went. The clear was recorded in the activity log.', what);

    const read = await page({ shown: { ...KEPT, full: true, message } });
    assert.equal(read.said(), 'The activity log is full. New activity may not be written.', what);
  }
});

const fixedSentence = p => all(p.root, node => node.className === 'footnote' && node.own === log.ELSEWHERE);

test('Refresh after a refusal here lets Clear ask again, and the next refusal says its own words', async () => {
  let clear = { status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } };
  const p = await page({ answers: { '/api/activity-log/clear': () => clear } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.deepEqual(footnotes(p), [HERE_BY_ANOTHER_NAME]);

  await p.press('Refresh');
  assert.deepEqual(footnotes(p), []);
  assert.ok(p.shown('Clear the log…'));
  assert.equal(fixedSentence(p).length, 1, 'the note does not hold its own sentence again');

  clear = { status: 403, body: { error: 'not_here' } };
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.deepEqual(footnotes(p), [log.ELSEWHERE]);

  await p.press('Refresh');
  clear = { status: 403, body: { error: 'not_here', message: 'Another refusal.' } };
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.deepEqual(footnotes(p), ['Another refusal.']);
  assert.ok(!p.shown('Clear the log…'));

  await p.press('Refresh');
  clear = CLEARED(3);
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.equal(p.said(), 'The log is cleared. 3 records went. The clear was recorded in the activity log.');
  assert.deepEqual(footnotes(p), []);
});

test('a read of the log the page makes on its own leaves a refusal here as it was', async () => {
  // The log is read from anywhere, and its answer does not say where it was asked.
  const p = await clearedWith({ status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } });
  p.world.log = { ...KEPT, records: [] };
  await p.card.refresh();
  assert.deepEqual(p.rows(), []);
  assert.deepEqual(footnotes(p), [HERE_BY_ANOTHER_NAME]);
  assert.ok(!p.shown('Clear the log…'));
});

test('a log cleared only in part says what the app said', async () => {
  // The route's own words, as activity_api.py writes them around what the system said.
  const before = 'The activity log was cleared only in part. The system said: ';
  const after = '. Some of its records may be gone.';
  const route = fs.readFileSync(path.join(__dirname, '..', 'src', 'ui', 'web', 'activity_api.py'), 'utf8');
  assert.ok(route.includes('"' + before + '"') && route.includes(after + '"'), 'the route says this');
  const message = before + 'The file is open in another program' + after;
  const p = await page({ answers: { '/api/activity-log/clear': { status: 500, body: { error: 'cleared_in_part', message } } } });

  await p.press('Clear the log…');
  await p.press('Clear the log');

  assert.equal(p.said(), message);
  assert.equal(p.rows().length, 1);
});

test('an app that does not answer is said to have changed nothing that is known', async () => {
  const p = await page({ answers: { '/api/activity-log/clear': 'no answer', '/api/activity-log/check': 'no answer' } });

  await p.press('Check the chain');
  assert.equal(p.checked(), 'The app did not answer. Nothing is known to have changed.');
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.equal(p.said(), 'The app did not answer. Nothing is known to have changed.');
});

test('a second press while the first is still out sends nothing more', async () => {
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  const p = await page();
  const fetchCalls = p.calls.length;
  p.world.log = KEPT;
  const slow = log.mount(p.doc, p.doc.createElement('div'), { csrf: 'tok',
    fetch: async url => { p.calls.push({ url, method: 'GET' }); await waiting; return { status: 200, json: async () => KEPT }; } });

  slow.refresh();
  slow.refresh();
  release();
  await settle();

  assert.equal(p.calls.length - fetchCalls, 1, 'the card asked twice at once');
});

// Settings page integration

test('the page gives the card its place, for every user, and reads it again when Settings is opened', () => {
  const html = require("./reform_views.cjs").template();
  const script = require("./reform_views.cjs").source();
  const css = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.css'), 'utf8');
  assert.match(html, /<div class="card" id="activity-card"><h3><span class="t">Activity Log<\/span>/);
  assert.match(html, /<div id="activity-log-root"><\/div>/);
  assert.ok(html.indexOf("filename='activity_log.js'") > html.indexOf("filename='gate_card.js'"));
  assert.ok(html.indexOf("filename='activity_log.js'") < html.indexOf("filename='reform.js'"));
  assert.match(script, /if \(v === "settings" && window\.CCActivity\) window\.CCActivity\.refresh\(\);/);
  for (const name of ['activity-summary', 'activity-checked', 'activity-current', 'activity-scroll', 'activity-records',
    'activity-when', 'activity-what']) assert.ok(css.includes('.' + name), name);
});

// Target actions

test('a target action says what ran where, what went, and how far a run that was cut off got', () => {
  const ran = { port: 'COM7', target: 'ap:AA:BB:CC:DD:EE:01', name: 'Deauth AP', offensive: true };
  const where = 'Ran Deauth AP on ap:AA:BB:CC:DD:EE:01 through COM7';
  const cannotTell = ' commands were sent, and the app cannot tell whether the next one reached the board: ';
  assert.equal(says('target_action', { ...ran, command: 'select -a 3 ; attack -t deauth', written: 2, of: 2 }),
    where + ': select -a 3 ; attack -t deauth.');
  assert.equal(says('target_action', { ...ran, command: 'select -a 3', written: 1, of: 2 }),
    where + ': select -a 3. Only 1 of 2 commands were sent.');
  assert.equal(says('target_action', { ...ran, command: 'select -a 3', written: 1, of: 2,
    not_known: 'attack -t deauth' }), where + ': select -a 3. 1 of 2' + cannotTell + 'attack -t deauth.');
  assert.equal(says('target_action', { ...ran, command: '', written: 0, of: 2, not_known: 'select -a 3' }),
    where + '. 0 of 2' + cannotTell + 'select -a 3.');
  assert.equal(says('target_action', { ...ran, command: '', written: 0, of: 1, not_known: 'join -a 3 -p [removed]',
    secret_removed: true }),
    where + '. 0 of 1' + cannotTell + 'join -a 3 -p [removed]. A password was left out of this record.');
  assert.equal(says('target_action', { ...ran, command: 'select -a 3', written: 1, of: 2, not_known: true,
    secret_removed: 'true' }), where + ': select -a 3. Only 1 of 2 commands were sent.');
  assert.equal(says('target_action', { ...ran, command: 'select -a 3 ; attack -t deauth', written: 2, of: 1 }),
    where + ': select -a 3 ; attack -t deauth.');
  assert.equal(says('target_action', {}), 'Ran an action.');
  assert.equal(says('target_action', { name: 'Deauth AP', written: 1, not_known: 'attack -t deauth' }),
    'Ran Deauth AP.');
  assert.equal(says('target_action', { name: 'Deauth AP', of: 2, not_known: 'attack -t deauth' }),
    'Ran Deauth AP.');
});

test('a wordlist that is deleted has its words', () => {
  assert.equal(says('wordlist_delete', { name: 'rockyou.txt' }), 'Deleted the wordlist rockyou.txt.');
});

test('a crack of a capture file of this computer has its words', () => {
  assert.equal(says('crack_file_run', { capture: 'own.pcap', wordlist: 'rockyou.txt', engine: 'native' }),
    'Started cracking the capture file own.pcap of this computer with the wordlist rockyou.txt ' +
    '(native engine).');
  assert.equal(says('crack_file_run', {}), 'Started cracking a capture file of this computer.');
});

test('a log file that is deleted has its words', () => {
  assert.equal(says('log_file_delete', { name: 'cyber-controller-1.log' }), 'Deleted the log file cyber-controller-1.log.');
});

// Intents

test('an intent says what went to each board, how far a board that was cut off got, and what is not known', () => {
  const sent = { port: 'COM7', verb: 'deauth_all', label: 'Deauth All', offensive: true, boards: 2 };
  const where = 'Sent the intent Deauth All to COM7, as one of several boards';
  const tried = 'Tried to send the intent Deauth All to COM7, as one of several boards.';
  const unseen = ' The app did not see the write end and cannot tell whether it reached the board';
  assert.equal(says('broadcast_intent', { ...sent, command: 'select -a all ; attack -t deauth', status: 'sent',
    written: 2, of: 2 }), where + ': select -a all ; attack -t deauth.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'select -a all', status: 'failed', written: 1, of: 2 }),
    where + ': select -a all. Only 1 of 2 commands were sent.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'select -a all', not_known: 'attack -t deauth',
    status: 'unknown', written: 1, of: 2 }),
    tried + ' These went: select -a all.' + unseen + ': attack -t deauth.');
  assert.equal(says('broadcast_intent', { ...sent, command: '', not_known: 'scanall', status: 'unknown',
    written: 0, of: 1 }), tried + unseen + ': scanall.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'scanall', status: 'unknown' }),
    tried + ' These went: scanall.' + unseen + '.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'scanall', status: 'sent', written: 2, of: 1 }),
    where + ': scanall.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'scanall', written: 0 }), where + ': scanall.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'scanall', written: '1', of: 2 }), where + ': scanall.');
  assert.equal(says('broadcast_intent', { ...sent, command: 'scanall', written: 1, of: '2' }), where + ': scanall.');
  assert.equal(says('broadcast_intent', {}), 'Sent the intent.');
});

test('an intent that went to one board does not say that others were sent it', () => {
  const one = { port: 'COM7', verb: 'find_aps', label: 'Find APs', offensive: false, boards: 1 };
  assert.equal(says('broadcast_intent', { ...one, command: 'scanall', status: 'sent', written: 1, of: 1 }),
    'Sent the intent Find APs to COM7: scanall.');
  assert.equal(says('broadcast_intent', { ...one, command: '', not_known: 'scanall', status: 'unknown',
    written: 0, of: 1 }),
    'Tried to send the intent Find APs to COM7. The app did not see the write end and cannot tell whether it ' +
    'reached the board: scanall.');
  for (const boards of [undefined, '2', 2.5, -2]) {
    assert.equal(says('broadcast_intent', { ...one, boards, command: 'scanall', status: 'sent' }),
      'Sent the intent Find APs to COM7: scanall.');
  }
});

test('an intent says when a password was left out of its record', () => {
  const one = { port: 'COM7', verb: 'find_aps', label: 'Join', boards: 1 };
  assert.equal(says('broadcast_intent', { ...one, command: 'join -a 3 -p [removed]', status: 'sent',
    secret_removed: true }), 'Sent the intent Join to COM7: join -a 3 -p [removed]. A password was left out of ' +
    'this record.');
  assert.equal(says('broadcast_intent', { ...one, command: '', not_known: 'join -a 3 -p [removed]',
    status: 'unknown', secret_removed: true }),
    'Tried to send the intent Join to COM7. The app did not see the write end and cannot tell whether it ' +
    'reached the board: join -a 3 -p [removed]. A password was left out of this record.');
  assert.equal(says('broadcast_intent', { ...one, command: 'scanall', status: 'sent', secret_removed: 'yes' }),
    'Sent the intent Join to COM7: scanall.');
});

test('a STOP ALL whose firmware was not proven says so once, before a password left out', () => {
  const stop = { port: 'COM7', verb: 'stop_all', label: 'STOP ALL', offensive: false, boards: 1,
    command: 'AT+STOP', status: 'sent', written: 1, of: 1 };
  const sent = 'Sent the intent STOP ALL to COM7: AT+STOP.';
  const doubt = ' STOP ALL sent the stop line of the firmware the app remembered for this board. The app had no ' +
    'proof that the board ran that firmware, so the board may not have taken that line and may still be ' +
    'transmitting.';
  assert.equal(says('broadcast_intent', { ...stop, firmware_unproven: true }), sent + doubt);
  assert.equal(says('broadcast_intent', { ...stop, firmware_unproven: true, secret_removed: true }),
    sent + doubt + ' A password was left out of this record.');
  for (const firmware_unproven of ['true', 1, false, null, undefined]) {
    assert.equal(says('broadcast_intent', { ...stop, firmware_unproven }), sent);
  }
});

test('a STOP ALL that sent nothing says how many boards it was for, and that one may still be transmitting', () => {
  assert.equal(says('stop_all_not_sent', { command: '', user: 'admin', boards: 2, ports: 'COM7, COM8' }),
    'STOP ALL was asked for and sent nothing to 2 boards: COM7, COM8. A board may still be transmitting.');
  assert.equal(says('stop_all_not_sent', { boards: 1, ports: 'COM7', already_stopping: 1 }),
    'STOP ALL was asked for and sent nothing to 1 board: COM7. An earlier STOP ALL was still being sent to ' +
    '1 board. A board may still be transmitting.');
  assert.equal(says('stop_all_not_sent', { boards: 0, ports: '' }),
    'STOP ALL was asked for and sent nothing: no board was connected.');
  assert.equal(says('stop_all_not_sent', {}), 'STOP ALL was asked for and sent nothing.');
});

test('the work STOP ALL asked to stop in the app is named in plain words', () => {
  assert.equal(says('stop_all_work', { work: 'drive' }), 'STOP ALL asked the Drive session to stop.');
  assert.equal(says('stop_all_work', { work: 'macro' }), 'STOP ALL asked the macro being played to stop.');
  assert.equal(says('stop_all_work', { work: 'uploads' }), 'STOP ALL asked the upload queue to stop.');
  for (const work of ['a_new_source', 'constructor', '__proto__', 7, undefined]) {
    assert.equal(says('stop_all_work', { work }), 'STOP ALL asked work running in the app to stop.');
  }
});

test('a diagnostics report that was downloaded has its words, with its size and nothing of it', () => {
  assert.equal(says('diagnostics_given', { size: 2048, sha256: 'ab'.repeat(32) }),
    'A diagnostics report was downloaded (2 KB).');
  assert.equal(says('diagnostics_given', { size: 1 }), 'A diagnostics report was downloaded (1 byte).');
  assert.equal(says('diagnostics_given', {}), 'A diagnostics report was downloaded.');
});

test('a clear that the system stopped part way says how many records went', () => {
  assert.equal(says('log_cleared_in_part', { records_removed: 12 }),
    'The log was cleared only in part: 12 records went before the system kept a file.');
  assert.equal(says('log_cleared_in_part', { records_removed: 1 }),
    'The log was cleared only in part: 1 record went before the system kept a file.');
  assert.equal(says('log_cleared_in_part', { records_removed: 'many' }),
    'The log was cleared only in part: records went before the system kept a file.');
});

test('a step of the arm gate says what was asked of which board, and what the board then said', () => {
  const at = { ip: '127.0.0.1', user: 'admin', port: 'COM7' };
  assert.equal(says('arm_step', { ...at, step: 'request', answered: true, said: 'pending' }),
    'Asked COM7 for an arm code. The board then said it is waiting for its arm code.');
  assert.equal(says('arm_step', { ...at, step: 'request', answered: true, said: 'armed' }),
    'Asked COM7 for an arm code. The board then said it is armed.');
  assert.equal(says('arm_step', { ...at, step: 'confirm', answered: true, said: 'armed' }),
    'Sent an arm code to COM7. The board then said it is armed.');
  assert.equal(says('arm_step', { ...at, step: 'confirm', answered: true, said: 'safe' }),
    'Sent an arm code to COM7. The board then said it is not armed.');
  assert.equal(says('arm_step', { ...at, step: 'status', answered: true, said: 'tx_disabled' }),
    'Asked COM7 whether it is armed. The board then said it cannot transmit attacks.');
  assert.equal(says('arm_step', { ...at, step: 'status', answered: true, said: '?' }),
    'Asked COM7 whether it is armed. The board then said a state the app does not know.');
  assert.equal(says('arm_step', { ...at, step: 'request', answered: false, said: null }),
    'Asked COM7 for an arm code. The board did not answer about its arm state.');
  assert.equal(says('arm_step', { step: 'status' }), 'Asked a board whether it is armed.');
  assert.equal(says('arm_step', { ...at, step: 'reboot' }), 'Sent a step of the arm gate to COM7.');
  assert.equal(says('arm_step', {}), 'Sent a step of the arm gate to a board.');
});

test('a warning a person removed says for which port and what it held', () => {
  const at = { ip: '127.0.0.1', user: 'admin', port: 'COM7' };
  assert.equal(says('arm_warning_removed', { ...at, what: ['the evil portal', 'the BLE keyboard'], armed: true }),
    'Removed the warning kept for COM7. The app had seen the evil portal and the BLE keyboard run there and ' +
    'not stop. The board there had said it was armed.');
  assert.equal(says('arm_warning_removed', { ...at, what: [], armed: true }),
    'Removed the warning kept for COM7. The board there had said it was armed.');
  assert.equal(says('arm_warning_removed', { ...at, what: ['the evil portal'], armed: false }),
    'Removed the warning kept for COM7. The app had seen the evil portal run there and not stop.');
  assert.equal(says('arm_warning_removed', { what: 'the evil portal', armed: 'yes' }),
    'Removed the warning kept for a board.');
  assert.equal(says('arm_warning_removed', { ...at, what: [{}, 7] }), 'Removed the warning kept for COM7. ' +
    'The app had seen 7 run there and not stop.');
});

test('putting aside an app work note stays distinct from an answered stop', () => {
  const words = 'Started by this app at noon, not seen to stop.';
  assert.equal(says('app_work_put_aside', { port: 'COM7', words }),
    'You put aside the note for COM7. ' + words + ' This sent nothing to the board.');
});

test('a disarm says what the board then said, and never that it is disarmed', () => {
  // A device near an LxveOS board can write the line that says it is not armed.
  const at = { ip: '127.0.0.1', user: 'admin', port: 'COM7' };
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: true, said: 'safe' }),
    'Sent disarm to COM7. The board then said it is not armed.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: true, said: 'armed' }),
    'Sent disarm to COM7. The board then said it is armed.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: true, said: 'pending' }),
    'Sent disarm to COM7. The board then said it is waiting for its arm code.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: false, said: null }),
    'Sent disarm to COM7. The board did not answer about its arm state.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: true, said: null }), 'Sent disarm to COM7.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', answered: true }), 'Sent disarm to COM7.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', said: 'SAFE' }),
    'Sent disarm to COM7. The board then said a state the app does not know.');
  assert.equal(says('arm_step', { ...at, step: 'disarm', said: 'constructor' }),
    'Sent disarm to COM7. The board then said a state the app does not know.');
});

test('a full or unwritten trail keeps its warning through refresh and a view read', async () => {
  const message = 'The activity log is full. 3 records were not written.';
  const p = await page({ shown: { ...KEPT, full: true, not_written: { records: 3 }, message } });
  assert.equal(p.said(), message);
  await p.press('Refresh');
  assert.equal(p.said(), message);
  await p.card.refresh();
  assert.equal(p.said(), message);
  p.world.log = { ...KEPT, full: false, not_written: null, message: null };
  await p.card.refresh();
  assert.equal(p.said(), '');
});

test('a gap warning uses server fields and survives failed reads and other card messages', async () => {
  const p = await page({ shown: { ...KEPT, unread: 2, message: null,
    records: [record('flash', { command: 'The activity log is full' })] },
  answers: { '/api/activity-log/check': { status: 500, body: { message: 'The check was refused.' } } } });
  assert.match(p.said(), /2 records could not be read/);
  await p.press('Check the chain');
  assert.match(p.said(), /2 records could not be read/);
  assert.equal(p.checked(), 'The check was refused.');
  p.world.log = null;
  await p.press('Refresh');
  assert.match(p.said(), /2 records could not be read/);
  p.world.log = { ...KEPT, records: [record('flash', { command: 'The activity log is full' })] };
  await p.press('Refresh');
  assert.equal(p.said(), '');
});

test('a whole readable segment is not called a whole trail with unread or unchecked records', () => {
  for (const [unread, unchecked] of [[2, 0], [0, 3], [2, 3]]) {
    const said = log.verdict({ whole: true, records: 5, unread, unchecked, first_bad: -1 });
    assert.match(said, /readable links check out/);
    assert.match(said, /whole trail could not be confirmed/);
    assert.doesNotMatch(said, /The chain is whole/);
  }
  assert.match(log.verdict({ whole: true, records: 5, unread: 0, unchecked: 0, first_bad: -1 }),
    /^The chain is whole over 5 records:/);
});

test('malformed check counts and a failed check never become a clean verdict', async () => {
  for (const bad of [-1, '0', NaN, undefined]) {
    assert.equal(log.verdict({ whole: true, records: 5, unread: bad, unchecked: 0 }),
      'The check gave no answer that can be read.');
    assert.equal(log.verdict({ whole: true, records: 5, unread: 0, unchecked: bad }),
      'The check gave no answer that can be read.');
  }
  assert.equal(log.verdict({ whole: true, records: '5', unread: 0, unchecked: 0 }),
    'The check gave no answer that can be read.');
  assert.equal(log.verdict({ whole: false, records: 9, first_bad: -1, unread: 0, unchecked: 0 }),
    'The check gave no answer that can be read.');
  assert.match(log.verdict({ whole: false, records: 9, first_bad: 4, unread: 1, unchecked: 1 }),
    /^The chain breaks at record 5/);
  const p = await page({ answers: { '/api/activity-log/check': { status: 500,
    body: { whole: true, records: 1, unread: 0, unchecked: 0, message: 'The check failed.' } } } });
  await p.press('Check the chain');
  assert.equal(p.checked(), 'The check failed.');
});

test('a clear reports whether its own record was written or unconfirmed', async () => {
  for (const [recorded, expected] of [
    ['written', 'The clear was recorded in the activity log.'],
    ['not_written', 'The clear was not recorded in the activity log.'],
    ['unconfirmed', 'The system did not confirm that the clear record is on disk.'],
  ]) {
    const p = await page({ answers: { '/api/activity-log/clear': { status: 200,
      body: { ...CLEARED(2).body, recorded, not_written: recorded === 'not_written' ? { records: 1 } : null,
        unconfirmed: recorded === 'unconfirmed' ? 'disk error' : null,
        message: recorded === 'not_written' ? 'The clear was not recorded in the activity log. 1 record was not written.' :
          recorded === 'unconfirmed' ? 'The system did not confirm that the clear record is on disk.' : null } } } });
    await p.press('Clear the log…');
    await p.press('Clear the log');
    assert.match(p.said(), new RegExp(expected.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    if (recorded === 'not_written') assert.match(p.said(), /record was not written/);
  }
});

test('an unreadable success answer leaves the clear outcome unknown until a server read', async () => {
  const p = await page({ shown: { ...KEPT, full: true, message: 'The activity log is full.' },
    answers: { '/api/activity-log/clear': { status: 200 } } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.match(p.said(), /may have cleared/);
  assert.match(p.said(), /The activity log is full/);
  assert.ok(p.calls.some(call => call.method === 'GET' && call.url === '/api/activity-log'));
});

test('each list gap field warns without relying on words inside a record', async () => {
  for (const [field, expected] of [
    [{ full: true }, /activity log is full/],
    [{ not_written: { records: 1 } }, /1 record was not written/],
    [{ not_written: { records: null } }, /Some activity was not written/],
    [{ unread: 2 }, /2 records could not be read/],
  ]) {
    const p = await page({ shown: { ...KEPT, ...field } });
    assert.match(p.said(), expected);
  }
  const p = await page({ shown: { ...KEPT, records: [record('flash', { profile: 'activity log is full' })] } });
  assert.equal(p.said(), '');
});

test('the server gap message is shown as text in the existing card area', async () => {
  const message = '<img src=x onerror=alert(1)>';
  const p = await page({ shown: { ...KEPT, message } });
  assert.equal(p.said(), message);
  const said = all(p.root, node => node.className.includes('activity-said'))[0];
  assert.equal(said.own, message);
  assert.equal(said.children.length, 0);
});

test('a clean clear answer leaves an old warning until a clean list read', async () => {
  const p = await page({ shown: { ...KEPT, full: true, message: 'The activity log is full.' },
    answers: { '/api/activity-log/clear': CLEARED(4) } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.match(p.said(), /The activity log is full/);
  p.world.log = { ...KEPT, full: false, message: null };
  await p.press('Refresh');
  assert.equal(p.said(), '');
});

test('a clear with no readable record status says the record result is unknown', async () => {
  const p = await page({ answers: { '/api/activity-log/clear': { status: 200,
    body: { ...CLEARED(1).body, recorded: null } } } });
  await p.press('Clear the log…');
  await p.press('Clear the log');
  assert.match(p.said(), /cannot tell whether the clear was recorded/);
});

test('the clear record field supplies its words when the server has no message', async () => {
  for (const [recorded, expected] of [
    ['not_written', /The clear was not recorded in the activity log/],
    ['unconfirmed', /The system did not confirm that the clear record is on disk/],
  ]) {
    const p = await page({ answers: { '/api/activity-log/clear': { status: 200,
      body: { ...CLEARED(1).body, recorded, message: null } } } });
    await p.press('Clear the log…');
    await p.press('Clear the log');
    assert.match(p.said(), expected);
  }
});

test('an update asked for and handed over is said as that, and never as installed', () => {
  assert.equal(says('update_install_started', { ip: '127.0.0.1', tag: 'v9.9.9' }),
    'Asked to download and check the update v9.9.9.');
  assert.equal(says('update_handed_over', { ip: '127.0.0.1', tag: 'v9.9.9' }),
    'The update v9.9.9 was handed to the helper that puts it in place after the app has closed.');
});
