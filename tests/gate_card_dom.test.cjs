// The access gate card as a user works it: what it offers for each state, what it sends, and
// that a secret typed into it, or shown by it, does not stay in the page.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const gate = require('../src/ui/web/static/gate_card.js');
const { fakeDocument, all, byId, button } = require('./fake_dom.cjs');

const NONE = { state: 'unconfigured', policy: 'both', has_password: false, has_key: false, key_id: null,
  has_recovery: false, recovery_unconfirmed: false, unlocked_with_recovery: false, vault_kept_open: false,
  change_pending: false, vault: 'absent', vault_factors: [], locked: false, remaining_secs: 0, duress_threshold: 0 };
const withPassword = (extra = {}) => ({ ...NONE, state: 'configured', has_password: true, vault: 'ok',
  vault_factors: ['password'], ...extra });
const withBoth = (extra = {}) => withPassword({ has_key: true, key_id: 'CCK-AB12CD34', ...extra });
const CODE = '7KQ2-M9XA-04TZ-HC3D-V8NP-6YRW-B1EF';
const DURESS = { threshold: 0, floor: 3, limit: 100,
  destroys: ['The encrypted vault.', "The access gate's settings.", 'The secure container.'],
  keeps: ['Macros that are not encrypted.', "The app's log and the activity log."] };
const FIXED_NOTE = 'A drive that reports as built in is fine when it is an external one.';

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

/* The fake server takes replies from world and answers.
 * A reply can depend on the request. */
async function page({ state = NONE, drives = ['E:\\'], fixed = [], duress = DURESS, answers = {}, copy } = {}) {
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const calls = [], copied = [];
  const world = { state, drives, fixed, duress };
  const reply = (status, body) => ({ status, json: async () => { if (body === undefined) throw new Error('not JSON'); return body; } });
  const fetch = async (url, options = {}) => {
    const sent = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ url, method: options.method || 'GET', body: sent, headers: options.headers || {} });
    if (url in answers) {
      const made = typeof answers[url] === 'function' ? await answers[url](sent, world) : answers[url];
      if (made === 'no answer') throw new Error('the app is gone');
      return reply(made.status, made.body);
    }
    if (url === '/api/gate-status') return world.state === null ? reply(503, { error: 'unreadable' }) : reply(200, world.state);
    if (url === '/api/gate/drives') {
      return reply(200, { drives: world.drives, fixed: world.fixed, fixed_mark: 'reports as built in', fixed_note: FIXED_NOTE });
    }
    if (url === '/api/gate/duress') return world.duress === null ? reply(500, undefined) : reply(200, world.duress);
    throw new Error('the test has no answer for ' + url);
  };
  const card = gate.mount(doc, root, { fetch, csrf: 'tok',
    copy: copy || (async text => { copied.push(text); }) });
  await settle();
  const texts = () => all(root, node => node.shown && node.own).map(node => node.own);
  const posts = () => calls.filter(call => call.method === 'POST');
  const type = (id, value) => { byId(root, id).value = value; };
  const press = async label => {
    const found = button(root, label);
    assert.ok(found, 'no button "' + label + '" is shown. Shown: ' +
      all(root, n => n.tagName === 'BUTTON' && n.shown).map(n => n.textContent).join(' | '));
    found.click();
    await settle();
  };
  const said = () => all(root, node => node.className.includes('gate-said'))[0].textContent;
  const words = () => all(root, node => node.className.includes('gate-summary'))[0].textContent;
  return { doc, root, calls, copied, world, card, texts, posts, type, press, said, words,
    shown: label => !!button(root, label), field: id => byId(root, id) };
}
const ok = state => ({ status: 200, body: { ok: true, state } });
const fixedNote = p => all(p.root, node => node.className.includes('gate-fixed-note'))[0];

// Controls by gate state

test('with no gate the card offers a password and a key, and asks for nothing first', async () => {
  const p = await page();
  assert.equal(p.words(), 'No access gate is set. Cyber Controller starts without asking.');
  assert.ok(p.shown('Set a password') && p.shown('Make a key'));
  assert.ok(!p.field('gate-current').shown);
  for (const label of ['Apply', 'Make a recovery code', 'Remove the access gate…']) assert.ok(!p.shown(label), label);
});

test('a gate that is set asks for the current password and offers every change', async () => {
  const p = await page({ state: withBoth() });
  assert.ok(p.field('gate-current').shown);
  assert.match(p.texts().join('\n'), /Current admin password/);
  assert.match(p.texts().join('\n'), /With the key in its drive this can stay empty\./);
  for (const label of ['Change the password', 'Make a new key', 'Apply', 'Make a recovery code',
    'Remove the access gate…']) assert.ok(p.shown(label), label);
  assert.equal(p.field('gate-policy').value, 'both');
  assert.ok(!p.shown('Remove the recovery code') && !p.shown('Drop the code that waits'));
});

test('the policy is offered only when there is a password and a key to choose between', async () => {
  assert.ok(!(await page({ state: withPassword() })).shown('Apply'));
  assert.ok(!(await page({ state: withPassword({ has_password: false, has_key: true, key_id: 'CCK-1' }) })).shown('Apply'));
  assert.ok((await page({ state: withBoth() })).shown('Apply'));
});

test('a gate with only a key asks for the key in its drive, and shows no field to type in', async () => {
  const p = await page({ state: withPassword({ has_password: false, has_key: true, key_id: 'CCK-1', policy: 'key' }) });
  assert.ok(!p.field('gate-current').shown);
  assert.match(p.texts().join('\n'), /Put the key in its drive before a change\./);
  assert.ok(p.shown('Set a password'));
});

test('a recovery code can be typed where the current password is asked for', async () => {
  const p = await page({ state: withPassword({ has_recovery: true }) });
  assert.match(p.texts().join('\n'), /Current admin password, or the recovery code/);
  assert.ok(p.shown('Make a new recovery code') && p.shown('Remove the recovery code'));
  assert.ok(!p.shown('Drop the code that waits'));
  const waiting = await page({ state: withPassword({ has_recovery: true, recovery_unconfirmed: true }) });
  assert.ok(waiting.shown('Drop the code that waits'));
});

test('nothing is offered for a state that calls for --recover-gate, or that cannot be read', async () => {
  const states = [
    { ...NONE, state: 'corrupt' },
    { ...NONE, vault: 'ok' },                // a vault with no gate in front of it
    { ...NONE, vault: 'corrupt' },
    { state: 'locked' },
    [],
    null,                                     // the app answered 503
  ];
  for (const state of states) {
    const p = await page({ state });
    const buttons = all(p.root, node => node.tagName === 'BUTTON' && node.shown).map(node => node.textContent);
    assert.deepEqual(buttons, [], JSON.stringify(state));
    assert.ok(p.words().length > 20);
    assert.doesNotMatch(p.words(), /^On\./);
  }
  assert.equal((await page({ state: null })).words(), gate.UNREADABLE);
  assert.equal((await page({ state: { ...NONE, state: 'corrupt' } })).words(), gate.CORRUPT);
});

test('a removed gate that kept its vault is offered a password and a key again', async () => {
  const p = await page({ state: { ...NONE, vault: 'ok', vault_factors: ['open'], vault_kept_open: true } });
  assert.match(p.words(), /nothing but the file permissions protects its data/);
  assert.ok(p.shown('Set a password') && p.shown('Make a key'));
});

test('what is offered follows the state, in one table', () => {
  assert.equal(gate.offers(null).any, false);
  assert.equal(gate.offers(NONE).current, null);
  assert.deepEqual(gate.offers(withBoth({ has_recovery: true, recovery_unconfirmed: true })), {
    any: true,
    current: { label: 'Current admin password, or the recovery code',
      note: 'With the key in its drive this can stay empty.' },
    password: 'Change the password', key: 'Make a new key', alone: false, policy: true,
    code: 'Make a new recovery code', dropCode: true, removeCode: true, removeGate: true, duress: true });
  assert.equal(gate.offers(NONE).duress, false, 'a wipe is offered with no gate for a wrong secret to be given to');
  assert.deepEqual(gate.offers(withPassword()).current, { label: 'Current admin password', note: '' });
});

// Requests from this computer

test('from another computer the card says where the gate is changed, and offers nothing', async () => {
  const elsewhere = { status: 403, body: { error: 'not_here', message: gate.ELSEWHERE } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/drives': elsewhere } });
  assert.equal(p.words(), 'On. A start asks for the admin password.');
  assert.match(p.texts().join('\n'), /changed only at this computer/);
  assert.deepEqual(all(p.root, node => node.tagName === 'BUTTON' && node.shown), []);
  assert.ok(!p.field('gate-current').shown);
});

// A local browser reached the app through another hostname.
const HERE_BY_ANOTHER_NAME = "The access gate is changed only at this computer: in the app's own window, or in a " +
  'browser on it while the app is open to this computer alone. On this computer, use 127.0.0.1 or localhost ' +
  'with the same port.';
const elsewhereShown = p => all(p.root, node => node.shown && node.className === 'footnote' &&
  [HERE_BY_ANOTHER_NAME, gate.ELSEWHERE].includes(node.own)).map(node => node.own);

test('a refusal here shows the words the app sent, with the address that works', async () => {
  const told = { status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } };
  const loaded = await page({ state: withPassword(), answers: { '/api/gate/drives': told } });
  assert.deepEqual(elsewhereShown(loaded), [HERE_BY_ANOTHER_NAME]);
  assert.deepEqual(all(loaded.root, node => node.tagName === 'BUTTON' && node.shown), []);

  const changed = await page({ answers: { '/api/gate/password': told } });
  changed.type('gate-new-password', 'one');
  changed.type('gate-new-password-again', 'one');
  await changed.press('Set a password');
  assert.deepEqual(elsewhereShown(changed), [HERE_BY_ANOTHER_NAME]);
  assert.equal(changed.said(), '');
});

test('a refusal here with no words of its own says where the gate is changed, as before', async () => {
  for (const body of [{ error: 'not_here' }, { error: 'not_here', message: '' }, { error: 'not_here', message: 7 },
    { error: 'not_here', message: null }, { error: 'not_here', message: { said: 'an object' } },
    { error: 'not_here', message: ['a list'] }]) {
    const p = await page({ state: withPassword(), answers: { '/api/gate/drives': { status: 403, body } } });
    assert.deepEqual(elsewhereShown(p), [gate.ELSEWHERE], JSON.stringify(body));
  }
});

test('the words a refusal sent are shown as text, never as markup', async () => {
  const message = '<img src=x onerror="alert(1)"> & <b>bold</b>';
  const p = await page({ answers: { '/api/gate/drives': { status: 403, body: { error: 'not_here', message } } } });
  assert.equal(all(p.root, node => node.shown && node.own === message).length, 1);
  assert.deepEqual(all(p.root, node => 'innerHTML' in node), []);
});

test('an answer that is no refusal here leaves the card as it was', async () => {
  for (const answer of [{ status: 403, body: { error: 'not_proved', message: HERE_BY_ANOTHER_NAME } },
    { status: 500, body: { error: 'not_here_at_all', message: HERE_BY_ANOTHER_NAME } }, 'no answer']) {
    const p = await page({ answers: { '/api/gate/drives': answer } });
    const note = all(p.root, node => node.className === 'footnote' && node.own === gate.ELSEWHERE);
    assert.equal(note.length, 1, JSON.stringify(answer));
    assert.ok(!note[0].shown && p.shown('Set a password'), JSON.stringify(answer));
    assert.ok(!p.texts().includes(HERE_BY_ANOTHER_NAME), JSON.stringify(answer));
  }
});

const DRIVES_READ = { status: 200, body: { drives: ['E:\\'], fixed: [], fixed_mark: '', fixed_note: '' } };
const fixedSentence = p => all(p.root, node => node.className === 'footnote' && node.own === gate.ELSEWHERE);

test('a refusal here lasts until the drives are read, and the next one says its own words', async () => {
  let drives = { status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } };
  const p = await page({ answers: { '/api/gate/drives': () => drives } });
  assert.deepEqual(elsewhereShown(p), [HERE_BY_ANOTHER_NAME]);

  drives = DRIVES_READ;
  await p.card.refresh();
  assert.deepEqual(elsewhereShown(p), []);
  assert.ok(p.shown('Set a password') && p.shown('Make a key'));
  assert.equal(fixedSentence(p).length, 1, 'the note does not hold its own sentence again');
  assert.ok(!fixedSentence(p)[0].shown);

  drives = { status: 403, body: { error: 'not_here' } };
  await p.card.refresh();
  assert.deepEqual(elsewhereShown(p), [gate.ELSEWHERE]);
  assert.ok(!p.shown('Set a password'));

  drives = DRIVES_READ;
  await p.card.refresh();
  drives = { status: 403, body: { error: 'not_here', message: 'Another refusal.' } };
  await p.card.refresh();
  assert.ok(p.texts().includes('Another refusal.'));
  assert.ok(!p.shown('Set a password'));
});

test('an answer that was not asked where it was made leaves a refusal here as it was', async () => {
  // The state and the duress wipe are read from anywhere. An answer with no body of the route's
  // own was never asked where it came from.
  for (const later of ['no answer', { status: 401, body: undefined }, { status: 403, body: undefined },
    { status: 200, body: [] }]) {
    let drives = { status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } };
    const p = await page({ state: withPassword(), answers: { '/api/gate/drives': () => drives } });
    drives = later;
    p.world.state = NONE;
    await p.card.refresh();
    assert.equal(p.words(), 'No access gate is set. Cyber Controller starts without asking.');
    assert.deepEqual(elsewhereShown(p), [HERE_BY_ANOTHER_NAME], JSON.stringify(later));
    assert.ok(!p.shown('Set a password'), JSON.stringify(later));
  }
});

test('a change the route took shows the card again after a refusal of the drives', async () => {
  for (const [answer, said] of [[ok(withPassword()), 'The admin password is set. The next start asks for it.'],
    [{ status: 403, body: { error: 'not_proved', message: 'Type the current admin password.' } },
      'Type the current admin password.']]) {
    let answerDrives, answerChange;
    const p = await page({ answers: {
      '/api/gate/drives': () => new Promise(done => { answerDrives = done; }),
      '/api/gate/password': () => new Promise(done => { answerChange = done; }) } });
    p.type('gate-new-password', 'one');
    p.type('gate-new-password-again', 'one');
    await p.press('Set a password');
    answerDrives({ status: 403, body: { error: 'not_here', message: HERE_BY_ANOTHER_NAME } });
    await settle();
    assert.deepEqual(elsewhereShown(p), [HERE_BY_ANOTHER_NAME]);

    answerChange(answer);
    await settle();
    assert.deepEqual(elsewhereShown(p), [], JSON.stringify(answer));
    assert.equal(p.said(), said);
    assert.ok(!fixedSentence(p)[0].shown && all(p.root, n => n.className === 'gate-forms')[0].shown);
  }
});

// Password changes

test('a first password is sent once, with the page token, and the fields are emptied', async () => {
  const p = await page({ answers: { '/api/gate/password': ok(withPassword()) } });
  p.type('gate-new-password', 'correct horse');
  p.type('gate-new-password-again', 'correct horse');
  await p.press('Set a password');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [['/api/gate/password', { new: 'correct horse' }]]);
  assert.equal(p.posts()[0].headers['X-CSRF-Token'], 'tok');
  assert.equal(p.words(), 'On. A start asks for the admin password.');
  assert.equal(p.said(), 'The admin password is set. The next start asks for it.');
  assert.equal(p.field('gate-new-password').value + p.field('gate-new-password-again').value, '');
  assert.ok(p.field('gate-current').shown, 'the gate is set now, and asks again from here on');
});

test('two new passwords that differ, or none, are not sent', async () => {
  const p = await page();
  await p.press('Set a password');
  assert.equal(p.said(), 'Type the new admin password.');
  p.type('gate-new-password', 'one');
  p.type('gate-new-password-again', 'another');
  await p.press('Set a password');
  assert.equal(p.said(), 'The two new passwords are not the same.');
  assert.deepEqual(p.posts(), []);
});

test('a change of the password sends the current one, and keeps neither', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/password': ok(withPassword()) } });
  p.type('gate-current', 'old one');
  p.type('gate-new-password', 'new one');
  p.type('gate-new-password-again', 'new one');
  await p.press('Change the password');
  assert.deepEqual(p.posts()[0].body, { new: 'new one', current: 'old one' });
  for (const id of ['gate-current', 'gate-new-password', 'gate-new-password-again']) assert.equal(p.field(id).value, '', id);
  assert.doesNotMatch(p.texts().join('\n'), /old one|new one/);
});

test('a refusal is shown in the app\'s own words, the state stays, and what was typed is gone', async () => {
  const refusal = { status: 403, body: { error: 'not_proved', message: 'admin password required (failed: 1)' } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/password': refusal } });
  p.type('gate-current', 'wrong');
  p.type('gate-new-password', 'new one');
  p.type('gate-new-password-again', 'new one');
  await p.press('Change the password');
  assert.equal(p.said(), 'admin password required (failed: 1)');
  assert.equal(p.words(), 'On. A start asks for the admin password.');
  for (const id of ['gate-current', 'gate-new-password', 'gate-new-password-again']) assert.equal(p.field(id).value, '', id);
});

test('an app that does not answer, or answers with nothing readable, is said to be so', async () => {
  const gone = await page({ answers: { '/api/gate/password': 'no answer' } });
  gone.type('gate-new-password', 'p');
  gone.type('gate-new-password-again', 'p');
  await gone.press('Set a password');
  assert.equal(gone.said(), 'The app did not answer. Nothing is known to have changed.');

  for (const answer of [{ status: 500, body: undefined }, { status: 409, body: {} },
    { status: 200, body: { state: withPassword() } },
    { status: 409, body: { message: 7 } }]) {
    const p = await page({ answers: { '/api/gate/password': answer } });
    p.type('gate-new-password', 'p');
    p.type('gate-new-password-again', 'p');
    await p.press('Set a password');
    assert.equal(p.said(), 'The app refused the change and gave no reason.', JSON.stringify(answer));
    assert.equal(p.words(), 'No access gate is set. Cyber Controller starts without asking.');
  }
  for (const body of [undefined, [], 'ok']) {
    const p = await page({ answers: { '/api/gate/password': { status: 200, body } } });
    p.type('gate-new-password', 'p');
    p.type('gate-new-password-again', 'p');
    await p.press('Set a password');
    assert.match(p.said(), /may have been made/);
  }
});

test('an unreadable successful change says it may have happened and reloads the gate', async () => {
  const p = await page({ answers: {
    '/api/gate/password': (_sent, world) => {
      world.state = withPassword();
      return { status: 200, body: undefined };
    },
  } });
  p.type('gate-new-password', 'p');
  p.type('gate-new-password-again', 'p');
  await p.press('Set a password');

  assert.match(p.said(), /may have been made/);
  assert.equal(p.words(), 'On. A start asks for the admin password.');
  assert.equal(p.calls.filter(call => call.url === '/api/gate-status').length, 2);
});

test('one change at a time: the buttons are off until the answer is in', async () => {
  let answer;
  const waiting = new Promise(resolve => { answer = resolve; });
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const posts = [];
  const fetch = async (url, options = {}) => {
    if (url === '/api/gate-status') return { status: 200, json: async () => NONE };
    if (url === '/api/gate/drives') return { status: 200, json: async () => ({ drives: ['E:\\'] }) };
    if (url === '/api/gate/duress') return { status: 200, json: async () => DURESS };
    posts.push(url);
    await waiting;
    return { status: 200, json: async () => ({ ok: true, state: withPassword() }) };
  };
  gate.mount(doc, root, { fetch, csrf: 'tok', copy: async () => {} });
  await settle();
  byId(root, 'gate-new-password').value = byId(root, 'gate-new-password-again').value = 'p';
  const set = button(root, 'Set a password');
  set.click();
  await settle();
  assert.equal(set.disabled, true);
  set.listeners.click[0]({});                       // a second press that got through anyway
  button(root, 'Make a key').listeners.click[0]({});
  await settle();
  assert.deepEqual(posts, ['/api/gate/password']);
  answer();
  await settle();
  assert.equal(button(root, 'Change the password').disabled, false);
});

// Physical keys

test('a key is made on the drive that is chosen from the app\'s own list', async () => {
  const made = { status: 200, body: { ok: true, key_id: 'CCK-NEW00001', state: withBoth({ key_id: 'CCK-NEW00001' }) } };
  const p = await page({ state: withPassword(), drives: ['E:\\', 'F:\\'], answers: { '/api/gate/key': made } });
  assert.deepEqual(p.field('gate-drive').children.map(option => option.value), ['E:\\', 'F:\\']);
  p.type('gate-drive', 'F:\\');
  p.type('gate-current', 'p0');
  await p.press('Make a key');
  assert.deepEqual(p.posts()[0], { url: '/api/gate/key', method: 'POST', body: { drive: 'F:\\', current: 'p0' },
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok' } });
  assert.equal(p.said(), 'Key CCK-NEW00001 is on F:\\. Keep it safe.');
  assert.match(p.words(), /the admin password and the USB key CCK-NEW00001/);
});

test('with no drive for a key in, the card says so, sends nothing, and looks again when asked', async () => {
  const p = await page({ drives: [] });
  assert.deepEqual(p.field('gate-drive').children.map(option => option.textContent), ['no drive that can hold a key is in']);
  await p.press('Make a key');
  assert.equal(p.said(), 'Put the drive for the key in, then press Look again.');
  assert.deepEqual(p.posts(), []);
  p.world.drives = ['G:\\'];
  await p.press('Look again');
  assert.deepEqual(p.field('gate-drive').children.map(option => option.value), ['G:\\']);
  assert.equal(p.field('gate-drive').value, 'G:\\');
});

test('a drive that reports as fixed is marked in the list, and one sentence says what that means', async () => {
  const p = await page({ drives: ['E:\\', 'F:\\'], fixed: ['F:\\'] });
  assert.deepEqual(p.field('gate-drive').children.map(option => [option.value, option.textContent]),
    [['E:\\', 'E:\\'], ['F:\\', 'F:\\ (reports as built in)']]);
  assert.ok(p.texts().includes(FIXED_NOTE));
  assert.equal(fixedNote(p).shown, true);
  assert.match(p.texts().join('\n'), /Drive for the key/);
});

test('with removable drives only, nothing is said about a drive that is built in', async () => {
  const p = await page({ drives: ['E:\\', 'F:\\'] });
  assert.deepEqual(p.field('gate-drive').children.map(option => option.textContent), ['E:\\', 'F:\\']);
  assert.doesNotMatch(p.texts().join('\n'), /built in/);
  assert.equal(fixedNote(p).shown, false, 'an empty line is left under the list');
});

test('the sentence goes when the fixed drive is no longer there at the next look', async () => {
  const p = await page({ drives: ['F:\\'], fixed: ['F:\\'] });
  assert.ok(p.texts().includes(FIXED_NOTE));
  p.world.drives = ['E:\\'];
  p.world.fixed = [];
  await p.press('Look again');
  assert.doesNotMatch(p.texts().join('\n'), /built in/);
  assert.equal(fixedNote(p).shown, false);
});

test('a key on a fixed drive is asked for by the drive, not by what the list shows for it', async () => {
  const made = { status: 200, body: { ok: true, key_id: 'CCK-NEW00001', state: withBoth({ key_id: 'CCK-NEW00001' }) } };
  const p = await page({ state: withPassword(), drives: ['F:\\'], fixed: ['F:\\'], answers: { '/api/gate/key': made } });
  p.type('gate-current', 'p0');
  await p.press('Make a key');
  assert.deepEqual(p.posts()[0].body, { drive: 'F:\\', current: 'p0' });
  assert.equal(p.said(), 'Key CCK-NEW00001 is on F:\\. Keep it safe.');
});

test('a mark for a drive that is not listed, and marks that are no text, show nothing', async () => {
  const odd = { status: 200, body: { drives: ['E:\\'], fixed: ['Q:\\', 7], fixed_mark: 'reports as built in', fixed_note: FIXED_NOTE } };
  const p = await page({ answers: { '/api/gate/drives': odd } });
  assert.deepEqual(p.field('gate-drive').children.map(option => option.textContent), ['E:\\']);
  assert.doesNotMatch(p.texts().join('\n'), /built in/);

  const wordless = { status: 200, body: { drives: ['E:\\'], fixed: ['E:\\'], fixed_mark: 7, fixed_note: { a: 1 } } };
  const q = await page({ answers: { '/api/gate/drives': wordless } });
  assert.deepEqual(q.field('gate-drive').children.map(option => option.textContent), ['E:\\']);
  assert.doesNotMatch(q.texts().join('\n'), /built in|object/);

  const unlisted = { status: 200, body: { drives: ['E:\\'], fixed: 'E:\\' } };
  const r = await page({ answers: { '/api/gate/drives': unlisted } });
  assert.deepEqual(r.field('gate-drive').children.map(option => option.textContent), ['E:\\']);
});

// Gate policy

test('the policy that is chosen is sent with the current password', async () => {
  const p = await page({ state: withBoth(), answers: { '/api/gate/policy': ok(withBoth({ policy: 'either' })) } });
  assert.deepEqual(p.field('gate-policy').children.map(option => [option.value, option.textContent]), [
    ['both', 'the password and the key together'], ['either', 'the password or the key'],
    ['password', 'the password alone'], ['key', 'the key alone']]);
  p.type('gate-policy', 'either');
  p.type('gate-current', 'p0');
  await p.press('Apply');
  assert.deepEqual(p.posts()[0].body, { policy: 'either', current: 'p0' });
  assert.match(p.words(), /the admin password or the USB key/);
  assert.equal(p.field('gate-policy').value, 'either');
});

// Recovery codes

const madeCode = { status: 200, body: { ok: true, code: CODE, state: withPassword({ has_recovery: true, recovery_unconfirmed: true }) } };
const confirmed = ok(withPassword({ has_recovery: true }));

test('a recovery code is shown once, with what to do with it, and can be copied', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/recovery-code': madeCode } });
  p.type('gate-current', 'p0');
  await p.press('Make a recovery code');
  assert.deepEqual(p.posts()[0].body, { current: 'p0' });
  assert.ok(p.texts().includes(CODE));
  assert.match(p.texts().join('\n'), /Write it down and keep it away from this computer\. It is shown this once/);
  await p.press('Copy');
  assert.deepEqual(p.copied, [CODE]);
  assert.match(p.texts().join('\n'), /Copied\. Clear the clipboard once it is written down\./);
});

test('a code that cannot be copied is said to be so', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/recovery-code': madeCode },
    copy: async () => { throw new Error('no clipboard here'); } });
  await p.press('Make a recovery code');
  await p.press('Copy');
  assert.match(p.texts().join('\n'), /It could not be copied\. Write it down from the screen\./);
});

test('the code is confirmed by its last four characters, and is gone from the page then', async () => {
  const p = await page({ state: withPassword(), answers: {
    '/api/gate/recovery-code': madeCode, '/api/gate/recovery-code/confirm': confirmed } });
  await p.press('Make a recovery code');
  p.type('gate-code-ending', 'b1ef');
  await p.press('Confirm');
  assert.deepEqual(p.posts()[1], { url: '/api/gate/recovery-code/confirm', method: 'POST', body: { code: CODE },
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'tok' } });
  assert.equal(p.said(), "Confirmed. This is the gate's recovery code now.");
  assert.doesNotMatch(all(p.root, () => true).map(node => node.own).join('\n'), /7KQ2|B1EF/);
  assert.ok(!p.shown('Confirm'));
  assert.match(p.words(), /A recovery code is set\.$/);
});

test('with a code from before, the card says that both work, and which one stops at a confirmation', async () => {
  const both = withPassword({ has_recovery: true, recovery_confirmed: true });
  const waiting = { status: 200, body: { ok: true, code: CODE, state: { ...both, recovery_unconfirmed: true } } };
  const p = await page({ state: both, answers: {
    '/api/gate/recovery-code': waiting, '/api/gate/recovery-code/confirm': ok(both) } });
  await p.press('Make a new recovery code');
  assert.match(p.words(), /a new one waits to be confirmed\. Both work until then\./);
  await p.press('Not now');
  assert.match(p.said(), /works all the same, and so does the one from before, until it is confirmed/);
  await p.press('Make a new recovery code');
  p.type('gate-code-ending', 'B1EF');
  await p.press('Confirm');
  assert.equal(p.said(), "Confirmed. This is the gate's recovery code now, and the one from before no longer works.");
});

test('an ending that is not the code\'s confirms nothing', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/recovery-code': madeCode } });
  await p.press('Make a recovery code');
  for (const wrong of ['', 'B1E', 'XXXX', '7KQ2']) {
    p.type('gate-code-ending', wrong);
    await p.press('Confirm');
    assert.equal(p.said(), 'That is not how the code ends.', wrong);
  }
  assert.equal(p.posts().length, 1);
  assert.ok(p.texts().includes(CODE), 'the code is still there to be read');
});

test('how a code ends is read the way a code is read', () => {
  for (const typed of ['B1EF', 'b1ef', ' b1ef ', 'B-1EF', 'BIEF', 'blef']) assert.equal(gate.endsAs(CODE, typed), true, typed);
  for (const typed of ['', '   ', 'B1E', '1EF', 'B1EFF', 'B1E0', null, undefined]) assert.equal(gate.endsAs(CODE, typed), false, String(typed));
});

test('a code that is not confirmed now is closed, and the card says it works all the same', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/recovery-code': madeCode } });
  await p.press('Make a recovery code');
  await p.press('Not now');
  assert.equal(p.said(), 'Not confirmed. The code works all the same until it is confirmed, used at the gate, ' +
    'or replaced by a new one.');
  assert.doesNotMatch(all(p.root, () => true).map(node => node.own).join('\n'), /7KQ2|B1EF/);
  assert.match(p.words(), /A recovery code was made and waits to be confirmed\. It works already\./);
  assert.ok(p.shown('Drop the code that waits'));
  assert.equal(p.posts().length, 1);
});

test('an answer with no code in it shows none, and says to make another', async () => {
  const odd = { status: 200, body: { ok: true, state: withPassword({ has_recovery: true, recovery_unconfirmed: true }) } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/recovery-code': odd } });
  await p.press('Make a recovery code');
  assert.equal(p.said(), 'The app made a code and did not send it. Make another.');
  assert.ok(!p.shown('Confirm'));
});

test('a waiting code is dropped and the code is removed, each with the current password', async () => {
  const both = withPassword({ has_recovery: true, recovery_unconfirmed: true });
  const p = await page({ state: both, answers: {
    '/api/gate/recovery-code/drop': ok(withPassword({ has_recovery: true })),
    '/api/gate/recovery-code/remove': ok(withPassword()) } });
  p.type('gate-current', 'p0');
  await p.press('Drop the code that waits');
  assert.equal(p.said(), 'The code that was waiting is dropped. A confirmed one still works.');
  p.type('gate-current', 'p0');
  await p.press('Remove the recovery code');
  assert.equal(p.said(), 'The gate accepts no recovery code any more.');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [
    ['/api/gate/recovery-code/drop', { current: 'p0' }], ['/api/gate/recovery-code/remove', { current: 'p0' }]]);
  assert.ok(!p.shown('Remove the recovery code'));
});

// Gate removal

test('removing the gate says what it costs first, and can be backed out of', async () => {
  const p = await page({ state: withPassword() });
  await p.press('Remove the access gate…');
  assert.ok(p.texts().includes(gate.REMOVE_WARNING));
  assert.match(gate.REMOVE_WARNING, /nothing but the file permissions protects its data/);
  assert.deepEqual(p.posts(), []);
  await p.press('Keep the gate');
  assert.ok(!p.texts().includes(gate.REMOVE_WARNING));
  assert.ok(p.shown('Remove the access gate…'));
  assert.deepEqual(p.posts(), []);
});

test('the gate is removed with the current password, and the card says what protects the vault now', async () => {
  const removed = { status: 200, body: { ok: true, vault_kept: true,
    state: { ...NONE, vault: 'ok', vault_factors: ['open'], vault_kept_open: true } } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/remove': removed } });
  p.type('gate-current', 'p0');
  await p.press('Remove the access gate…');
  await p.press('Remove the gate');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [['/api/gate/remove', { current: 'p0' }]]);
  assert.match(p.said(), /^The access gate is removed\. The app starts without asking\. The encrypted vault is kept/);
  assert.match(p.words(), /^No access gate is set\./);
  assert.ok(p.shown('Set a password') && !p.shown('Remove the access gate…'));
  assert.ok(!p.field('gate-current').shown);
});

test('a gate with no vault behind it is removed without a word about a vault', async () => {
  const removed = { status: 200, body: { ok: true, vault_kept: false, state: NONE } };
  const p = await page({ state: withPassword({ vault: 'absent', vault_factors: [] }), answers: { '/api/gate/remove': removed } });
  await p.press('Remove the access gate…');
  await p.press('Remove the gate');
  assert.equal(p.said(), 'The access gate is removed. The app starts without asking.');
});

// Duress wipe

const listed = (p, label) => all(p.root, node => node.tagName === 'UL' && node.getAttribute('aria-label') === label)[0]
  .children.map(item => item.textContent);
const wipeNow = p => all(p.root, node => node.className.includes('gate-duress-now'))[0];
const armed = (threshold, state = withPassword()) => ({ status: 200,
  body: { ok: true, state: { ...state, duress_threshold: threshold }, duress: { ...DURESS, threshold } } });

test('the wipe is shown with what it destroys and what it leaves, in the app\'s own words', async () => {
  const p = await page({ state: withPassword() });

  assert.ok(wipeNow(p).shown);
  assert.equal(wipeNow(p).textContent, 'Duress wipe: off.');
  assert.deepEqual(listed(p, 'What the wipe destroys'), DURESS.destroys);
  assert.deepEqual(listed(p, 'What the wipe leaves'), DURESS.keeps);
  assert.ok(p.texts().includes(gate.WIPE_CAVEAT));
  assert.match(gate.WIPE_CAVEAT, /cannot be undone/);
  assert.match(gate.WIPE_CAVEAT, /A stick that is not in does not/);
  assert.match(gate.WIPE_CAVEAT, /solid-state drive/);
});

test('a wipe that is armed says after how many', async () => {
  const p = await page({ state: withPassword({ duress_threshold: 7 }), duress: { ...DURESS, threshold: 7 } });

  assert.equal(wipeNow(p).textContent, 'Duress wipe: on, after 7 wrong secrets in a row.');
});

test('no wipe is offered with no gate, or when the app\'s account of it cannot be read', async () => {
  for (const world of [{ state: NONE }, { state: withPassword(), duress: null },
    { state: withPassword(), duress: { ...DURESS, destroys: [] } },
    { state: withPassword(), duress: { ...DURESS, threshold: '3' } }]) {
    const p = await page(world);
    assert.ok(!wipeNow(p).shown && !p.shown('Set the wipe'), JSON.stringify(world.duress));
  }
});

test('the wipe is armed with the number typed twice, and the answer to the gate', async () => {
  const p = await page({ state: withPassword(), answers: { '/api/gate/duress': (sent) => (sent ? armed(5) : { status: 200, body: DURESS }) } });
  p.type('gate-current', 'p0');
  p.type('gate-duress', '5');
  p.type('gate-duress-again', '5');

  await p.press('Set the wipe');

  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [['/api/gate/duress', { threshold: '5', again: '5', current: 'p0' }]]);
  assert.equal(p.said(), 'The duress wipe is set: after 5 wrong secrets in a row the app destroys its keys.');
  assert.equal(wipeNow(p).textContent, 'Duress wipe: on, after 5 wrong secrets in a row.');
  assert.equal(p.field('gate-duress').value + p.field('gate-duress-again').value + p.field('gate-current').value, '');
});

test('a number that was not typed twice, or that the wipe does not take, is not sent', async () => {
  const p = await page({ state: withPassword() });
  for (const [typed, again, said] of [
    ['5', '', 'Type the number a second time to turn the wipe on.'],
    ['5', '6', 'Type the number a second time to turn the wipe on.'],
    ['2', '2', 'Type a whole number: 0 for off, or 3 to 100.'],
    ['101', '101', 'Type a whole number: 0 for off, or 3 to 100.'],
    ['five', 'five', 'Type a whole number: 0 for off, or 3 to 100.'],
    ['', '', 'Type a whole number: 0 for off, or 3 to 100.'],
    ['-5', '-5', 'Type a whole number: 0 for off, or 3 to 100.']]) {
    p.type('gate-duress', typed);
    p.type('gate-duress-again', again);
    await p.press('Set the wipe');
    assert.equal(p.said(), said, typed + ' and ' + again);
  }
  assert.deepEqual(p.posts(), []);
});

test('turning the wipe off asks for no second number', async () => {
  const p = await page({ state: withPassword({ duress_threshold: 7 }), duress: { ...DURESS, threshold: 7 },
    answers: { '/api/gate/duress': (sent) => (sent ? armed(0) : { status: 200, body: { ...DURESS, threshold: 7 } }) } });
  p.type('gate-current', 'p0');
  p.type('gate-duress', '0');

  await p.press('Set the wipe');

  assert.deepEqual(p.posts()[0].body, { threshold: '0', current: 'p0' });
  assert.equal(p.said(), 'The duress wipe is off.');
  assert.equal(wipeNow(p).textContent, 'Duress wipe: off.');
});

test('what the app says when it refuses a number is shown, and the wipe stays as it was', async () => {
  const refused = { status: 400, body: { error: 'invalid', message: 'The wipe threshold is 0 for off, or 3 or more.' } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/duress': (sent) => (sent ? refused : { status: 200, body: DURESS }) } });
  p.type('gate-duress', '5');
  p.type('gate-duress-again', '5');

  await p.press('Set the wipe');

  assert.equal(p.said(), refused.body.message);
  assert.equal(wipeNow(p).textContent, 'Duress wipe: off.');
});

test('a copy that was wiped offers nothing', async () => {
  const p = await page({ state: { ...NONE, state: 'wiped', wiped_after: 3, wiped_at: 1763000000, left_after_wipe: 0 } });

  assert.match(p.words(), /^This copy destroyed its keys after 3 failed unlocks\./);
  assert.deepEqual(all(p.root, node => node.tagName === 'BUTTON' && node.shown), []);
});

// Settings page integration

test('the page gives the card its place and no longer says the gate is set up elsewhere', () => {
  const html = require("./reform_views.cjs").template();
  const script = require("./reform_views.cjs").source();
  const css = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.css'), 'utf8');
  assert.match(html, /<div id="gate-card-root"><\/div>/);
  assert.ok(html.indexOf("filename='gate_card.js'") > 0);
  for (const gone of ['set-gate', 'Configured from the desktop app', 'never takes a password over the web']) {
    assert.ok(!html.includes(gone) && !script.includes(gone), gone);
  }
  assert.match(script, /if \(!document\.getElementById\("view-settings"\)\) return;/);
  for (const name of ['gate-forms', 'gate-row', 'gate-code-text', 'gate-warning', 'gate-said']) assert.ok(css.includes('.' + name), name);
});

// Policy warnings and refusal of the 'both' policy

// The wording must match price() and LAST_WAY_OUT in src/security/gate_admin.py.
const PRICE = "With 'password' only the admin password opens the encrypted vault, and the key no longer does. " +
  'There is no recovery code that was seen to open this vault, so if the password is ever lost, everything ' +
  'in the vault is lost for good. Make a recovery code first, or answer yes to go on without one. Nothing was changed.';
const BOTH_REFUSAL = "With 'both' the encrypted vault opens only with the admin password and the key together. " +
  'No recovery code has been seen to open this vault, so if either the password or the key were lost, ' +
  'everything in it would be lost for good. The vault is made to need both only once a recovery code has ' +
  'been made, typed back and seen to open it. Make one first. In Settings, Access Gate, make a recovery ' +
  "code, type its last four characters back to confirm it and choose 'both' again, or run cyber-controller " +
  '--gate-policy both and type CODE. Nothing was changed.';
const LAST_WAY_OUT = 'The encrypted vault opens only with the admin password and the key together, and the ' +
  'recovery code is the one other way in. Without it, if either the password or the key is ever lost, ' +
  'everything in the vault is lost for good. Answer yes to remove it all the same. Nothing was changed.';
const waitingBoth = withBoth({ vault_factors: ['key', 'password'], vault_both: 'waiting', both_needs_answer: true });
const keptSlot = withBoth({ policy: 'password', vault_factors: ['key', 'password'], vault_opens_alone: ['key'] });
const priced = { status: 409, body: { error: 'needs_answer', message: PRICE } };
const answerBox = p => all(p.root, node => node.getAttribute && node.getAttribute('aria-label') === 'Before the change goes on')[0];

test('what both means is said under the policy', async () => {
  const p = await page({ state: withBoth() });
  assert.ok(p.texts().includes(gate.BOTH_MEANS));
});

test('both with no proven recovery code is refused in the app\'s words, and offers no yes', async () => {
  const p = await page({ state: waitingBoth, answers: { '/api/gate/policy':
    { status: 409, body: { error: 'refused', message: BOTH_REFUSAL } } } });
  p.type('gate-current', 'p0');
  await p.press('Apply');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [['/api/gate/policy', { policy: 'both', current: 'p0' }]]);
  assert.equal(p.said(), BOTH_REFUSAL);
  assert.ok(p.texts().includes(BOTH_REFUSAL));
  assert.equal(answerBox(p).shown, false);
  for (const label of ['Yes, go on without a recovery code', 'Make a recovery code first', 'Keep things as they are']) {
    assert.ok(!p.shown(label), label);
  }
  assert.equal(p.field('gate-current').value, '');
  assert.ok(p.shown('Make a recovery code') && p.shown('Apply'), 'the way the refusal names is on the card');
  assert.equal(p.posts().length, 1);
});

test('a change that takes a kept slot away says the price first, and goes on only on yes', async () => {
  const p = await page({ state: keptSlot, answers: { '/api/gate/policy': sent =>
    sent.without_code === 'yes' ? ok(withBoth({ policy: 'password', vault_factors: ['password'] })) : priced } });
  p.type('gate-current', 'p0');
  await p.press('Apply');
  assert.deepEqual(p.posts()[0].body, { policy: 'password', current: 'p0' });
  assert.ok(p.texts().includes(PRICE) && answerBox(p).shown);
  assert.equal(p.field('gate-current').value, '', 'what was typed is not kept for the answer');
  assert.ok(p.shown('Make a recovery code first') && p.shown('Keep things as they are'));
  p.type('gate-current', 'p0');
  await p.press('Yes, go on without a recovery code');
  assert.deepEqual(p.posts()[1].body, { policy: 'password', current: 'p0', without_code: 'yes' });
  assert.ok(!p.shown('Yes, go on without a recovery code') && !p.texts().includes(PRICE));
  assert.equal(p.said(), 'The policy is changed.');
  assert.match(p.words(), /^On\. A start asks for the admin password\.$/);
});

test('the price can be answered by making a recovery code first', async () => {
  const p = await page({ state: keptSlot, answers: { '/api/gate/policy': priced,
    '/api/gate/recovery-code': { status: 200, body: { ok: true, code: CODE,
      state: { ...keptSlot, has_recovery: true, recovery_unconfirmed: true } } } } });
  await p.press('Apply');
  await p.press('Make a recovery code first');
  assert.deepEqual(p.posts().map(call => call.url), ['/api/gate/policy', '/api/gate/recovery-code']);
  assert.ok(p.texts().includes(CODE) && !p.texts().includes(PRICE));
});

test('the price can be backed out of, and nothing more is sent', async () => {
  const p = await page({ state: keptSlot, answers: { '/api/gate/policy': priced } });
  await p.press('Apply');
  await p.press('Keep things as they are');
  assert.equal(p.posts().length, 1);
  assert.ok(!p.texts().includes(PRICE) && !p.shown('Yes, go on without a recovery code'));
});

test('removing the code of a joint vault says the price first, and goes on only on yes', async () => {
  const joint = withBoth({ vault_factors: ['both', 'recovery'], vault_both: 'done', has_recovery: true });
  const p = await page({ state: joint, answers: { '/api/gate/recovery-code/remove': sent =>
    sent.without_code === 'yes' ? ok({ ...joint, has_recovery: false, vault_factors: ['both'] }) :
      { status: 409, body: { error: 'needs_answer', message: LAST_WAY_OUT } } } });
  await p.press('Remove the recovery code');
  assert.ok(p.texts().includes(LAST_WAY_OUT) && !p.shown('Make a recovery code first'));
  await p.press('Yes, go on without a recovery code');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [
    ['/api/gate/recovery-code/remove', {}], ['/api/gate/recovery-code/remove', { without_code: 'yes' }]]);
  assert.equal(p.said(), 'The gate accepts no recovery code any more.');
});

test('a closed vault offers a separate gate-only choice with its remaining risk', async () => {
  const state = withPassword({ has_recovery: true, vault_factors: ['password', 'recovery'] });
  const message = "The encrypted vault is not open. Open the vault, then remove the code. " +
    "Removing it from the gate anyway may leave the vault's file open to it.";
  const p = await page({ state, answers: { '/api/gate/recovery-code/remove': sent =>
    sent.gate_only === 'yes' ? { status: 200, body: { ok: true, gate_only: true, state: {
      ...state, has_recovery: false } } } :
      { status: 409, body: { error: 'needs_open_vault', message } } } });
  await p.press('Remove the recovery code');
  assert.ok(p.texts().includes(message));
  assert.ok(p.shown('Remove it from the gate anyway'));
  assert.ok(p.shown('Keep things as they are'));
  await p.press('Remove it from the gate anyway');
  assert.deepEqual(p.posts().map(call => call.body), [{}, { gate_only: 'yes' }]);
  assert.match(p.said(), /may still open the vault's file/);
});

test('the answer to the price does not send again what was typed before it', async () => {
  const p = await page({ state: keptSlot, answers: { '/api/gate/policy': sent =>
    sent.without_code === 'yes' ? ok(withBoth({ policy: 'password', vault_factors: ['password'] })) : priced } });
  p.type('gate-current', 'p0');
  await p.press('Apply');
  await p.press('Yes, go on without a recovery code');
  assert.deepEqual(p.posts()[1].body, { policy: 'password', without_code: 'yes' });
});

// After recovery code unlock

const byCode = withBoth({ vault_factors: ['both', 'recovery'], vault_both: 'done', has_recovery: true,
  unlocked_with_recovery: true });

test('a session opened by the code is offered a password that alone opens the app, with its warning', async () => {
  const p = await page({ state: byCode, answers: { '/api/gate/password': ok(withPassword({ policy: 'password',
    has_key: true, vault_factors: ['password', 'recovery'] })) } });
  assert.ok(p.texts().includes(gate.ALONE_WORDS));
  p.type('gate-new-password', 'p-new');
  p.type('gate-new-password-again', 'p-new');
  p.type('gate-current', CODE);
  await p.press('Set it as the only thing asked');
  assert.deepEqual(p.posts().map(call => [call.url, call.body]), [
    ['/api/gate/password', { new: 'p-new', current: CODE, alone: 'yes' }]]);
  assert.equal(p.said(), 'The admin password is set, and it is the only thing a start asks for.');
});

test('two new passwords that differ set nothing as the only thing asked', async () => {
  const p = await page({ state: byCode });
  p.type('gate-new-password', 'p-new');
  p.type('gate-new-password-again', 'p-other');
  await p.press('Set it as the only thing asked');
  assert.deepEqual(p.posts(), []);
  assert.equal(p.said(), 'The two new passwords are not the same.');
});

test('the password alone is offered only to a session opened by the code of a gate with both', async () => {
  assert.ok(!(await page({ state: withBoth() })).shown('Set it as the only thing asked'));
  assert.ok(!(await page({ state: withPassword({ unlocked_with_recovery: true, has_recovery: true }) }))
    .shown('Set it as the only thing asked'));
  const p = await page({ state: withBoth() });
  assert.ok(!p.texts().includes(gate.ALONE_WORDS));
});

// Policy changes pending a recovery code

const codeMadeFor = state => ({ status: 200, body: { ok: true, code: CODE,
  state: { ...state, has_recovery: true, recovery_unconfirmed: true, recovery_proven: false } } });
const confirmedFor = (state, proven = true) => ok({ ...state, has_recovery: true, recovery_confirmed: true,
  recovery_proven: proven });
const eitherNow = withBoth({ policy: 'either', vault_factors: ['key', 'password'] });

test('a policy that was priced is kept while a code is made, and goes on once the code is proven', async () => {
  let proven = false;
  const p = await page({ state: eitherNow, answers: {
    '/api/gate/policy': () => (proven ? confirmedFor(withBoth({ policy: 'password', vault_factors: ['password', 'recovery'] })) : priced),
    '/api/gate/recovery-code': codeMadeFor(eitherNow),
    '/api/gate/recovery-code/confirm': () => { proven = true; return confirmedFor(eitherNow); } } });
  p.type('gate-policy', 'password');
  p.type('gate-current', 'p0');
  await p.press('Apply');
  p.type('gate-current', 'p0');
  await p.press('Make a recovery code first');
  assert.equal(p.field('gate-policy').value, 'password', 'the choice is still the one that was made');
  assert.equal(p.said(), 'Confirm the code to go on with a start that asks for the password alone.');
  p.type('gate-code-ending', 'B1EF');
  await p.press('Confirm');
  assert.equal(p.said(), "Confirmed. This is the gate's recovery code now. It was seen to open this vault.");
  assert.ok(p.texts().includes('The policy that waited can go on now: a start that asks for the password alone.'));
  assert.ok(!p.shown('Yes, go on without a recovery code') && !p.shown('Make a recovery code first'));
  assert.equal(p.posts().length, 3, 'the policy goes on only when it is pressed');
  p.type('gate-current', 'p0');
  await p.press('Apply it now');
  assert.deepEqual(p.posts()[3].body, { policy: 'password', current: 'p0' });
  assert.equal(p.said(), 'The policy is changed.');
  assert.equal(answerBox(p).shown, false);
  assert.match(p.words(), /A recovery code is set\. It was seen to open this vault\./);
  assert.doesNotMatch(all(p.root, () => true).map(node => node.own).join('\n'), /7KQ2|B1EF/);
});

test('both that was refused for want of a code is offered again when the code is proven', async () => {
  const p = await page({ state: eitherNow, answers: {
    '/api/gate/policy': { status: 409, body: { error: 'refused', message: BOTH_REFUSAL } },
    '/api/gate/recovery-code': codeMadeFor(eitherNow), '/api/gate/recovery-code/confirm': confirmedFor(eitherNow) } });
  p.type('gate-policy', 'both');
  await p.press('Apply');
  await p.press('Make a recovery code');
  assert.equal(p.field('gate-policy').value, 'both');
  assert.equal(p.said(), 'Confirm the code to go on with a start that asks for the password and the key together.');
  p.type('gate-code-ending', 'B1EF');
  await p.press('Confirm');
  assert.ok(p.texts().includes('The policy that waited can go on now: a start that asks for the password and the key together.'));
  assert.ok(p.shown('Apply it now'));
  await p.press('Keep things as they are');
  assert.equal(p.field('gate-policy').value, 'either');
  assert.equal(p.posts().length, 3);
});

test('a confirmed code that was not seen to open the vault is said to be so, and no policy is offered', async () => {
  for (const proven of [false, null]) {
    const p = await page({ state: keptSlot, answers: { '/api/gate/policy': priced,
      '/api/gate/recovery-code': codeMadeFor(keptSlot),
      '/api/gate/recovery-code/confirm': confirmedFor(keptSlot, proven) } });
    await p.press('Apply');
    await p.press('Make a recovery code first');
    p.type('gate-code-ending', 'B1EF');
    await p.press('Confirm');
    assert.equal(p.said(), "Confirmed. This is the gate's recovery code now." + (proven === false ?
      ' It has not been seen to open this vault yet: that is checked when it is next used at the gate.' : ''));
    assert.equal(answerBox(p).shown, false);
    assert.ok(!p.shown('Apply it now'));
    assert.doesNotMatch(p.words(), /was seen to open/);
  }
});

test('a vault that still waits to need both is offered its change-over when a code is proven', async () => {
  const joint = withBoth({ vault_factors: ['both', 'recovery'], vault_both: 'done' });
  const p = await page({ state: waitingBoth, answers: {
    '/api/gate/recovery-code': codeMadeFor(waitingBoth),
    '/api/gate/recovery-code/confirm': confirmedFor({ ...waitingBoth, both_needs_answer: false }),
    '/api/gate/policy': confirmedFor(joint) } });
  await p.press('Make a recovery code');
  p.type('gate-code-ending', 'B1EF');
  await p.press('Confirm');
  await p.press('Apply it now');
  assert.deepEqual(p.posts()[2].body, { policy: 'both' });
  assert.match(p.words(), /The password and the key together open the encrypted vault\. The recovery code is the one other way in\./);
});
