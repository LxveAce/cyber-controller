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

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

/* The card on a page, with an app behind it that answers from `world` and from `answers`
   (a reply, or a function of what was sent). */
async function page({ state = NONE, drives = ['E:\\'], answers = {}, copy } = {}) {
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const calls = [], copied = [];
  const world = { state, drives };
  const reply = (status, body) => ({ status, json: async () => { if (body === undefined) throw new Error('not JSON'); return body; } });
  const fetch = async (url, options = {}) => {
    const sent = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ url, method: options.method || 'GET', body: sent, headers: options.headers || {} });
    if (url in answers) {
      const made = typeof answers[url] === 'function' ? answers[url](sent, world) : answers[url];
      if (made === 'no answer') throw new Error('the app is gone');
      return reply(made.status, made.body);
    }
    if (url === '/api/gate-status') return world.state === null ? reply(503, { error: 'unreadable' }) : reply(200, world.state);
    if (url === '/api/gate/drives') return reply(200, { drives: world.drives });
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

// -- what is offered ----------------------------------------------------------------------------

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
    password: 'Change the password', key: 'Make a new key', policy: true,
    code: 'Make a new recovery code', dropCode: true, removeCode: true, removeGate: true });
  assert.deepEqual(gate.offers(withPassword()).current, { label: 'Current admin password', note: '' });
});

// -- only at this computer ------------------------------------------------------------------------

test('from another computer the card says where the gate is changed, and offers nothing', async () => {
  const elsewhere = { status: 403, body: { error: 'not_here', message: gate.ELSEWHERE } };
  const p = await page({ state: withPassword(), answers: { '/api/gate/drives': elsewhere } });
  assert.equal(p.words(), 'On. A start asks for the admin password.');
  assert.match(p.texts().join('\n'), /changed only at this computer/);
  assert.deepEqual(all(p.root, node => node.tagName === 'BUTTON' && node.shown), []);
  assert.ok(!p.field('gate-current').shown);
});

// -- a password ---------------------------------------------------------------------------------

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

  for (const answer of [{ status: 500, body: undefined }, { status: 200, body: undefined }, { status: 409, body: {} },
    { status: 200, body: [] }, { status: 200, body: 'ok' }, { status: 200, body: { state: withPassword() } },
    { status: 409, body: { message: 7 } }]) {
    const p = await page({ answers: { '/api/gate/password': answer } });
    p.type('gate-new-password', 'p');
    p.type('gate-new-password-again', 'p');
    await p.press('Set a password');
    assert.equal(p.said(), 'The app refused the change and gave no reason.', JSON.stringify(answer));
    assert.equal(p.words(), 'No access gate is set. Cyber Controller starts without asking.');
  }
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

// -- a key ----------------------------------------------------------------------------------------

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

test('with no removable drive in, the card says so, sends nothing, and looks again when asked', async () => {
  const p = await page({ drives: [] });
  assert.deepEqual(p.field('gate-drive').children.map(option => option.textContent), ['no removable drive is in']);
  await p.press('Make a key');
  assert.equal(p.said(), 'Put a removable drive in, then press Look again.');
  assert.deepEqual(p.posts(), []);
  p.world.drives = ['G:\\'];
  await p.press('Look again');
  assert.deepEqual(p.field('gate-drive').children.map(option => option.value), ['G:\\']);
  assert.equal(p.field('gate-drive').value, 'G:\\');
});

// -- the policy -----------------------------------------------------------------------------------

test('the policy that is chosen is sent with the current password', async () => {
  const p = await page({ state: withBoth(), answers: { '/api/gate/policy': ok(withBoth({ policy: 'either' })) } });
  assert.deepEqual(p.field('gate-policy').children.map(option => [option.value, option.textContent]), [
    ['both', 'the password and the key'], ['either', 'the password or the key'],
    ['password', 'the password alone'], ['key', 'the key alone']]);
  p.type('gate-policy', 'either');
  p.type('gate-current', 'p0');
  await p.press('Apply');
  assert.deepEqual(p.posts()[0].body, { policy: 'either', current: 'p0' });
  assert.match(p.words(), /the admin password or the USB key/);
  assert.equal(p.field('gate-policy').value, 'either');
});

// -- the recovery code ----------------------------------------------------------------------------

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

// -- removing the gate ----------------------------------------------------------------------------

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

// -- the page -------------------------------------------------------------------------------------

test('the page gives the card its place and no longer says the gate is set up elsewhere', () => {
  const html = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/reform.html'), 'utf8');
  const script = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
  const css = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.css'), 'utf8');
  assert.match(html, /<div id="gate-card-root"><\/div>/);
  assert.ok(html.indexOf("filename='gate_card.js'") > 0);
  for (const gone of ['set-gate', 'Configured from the desktop app', 'never takes a password over the web']) {
    assert.ok(!html.includes(gone) && !script.includes(gone), gone);
  }
  assert.match(script, /if \(!document\.getElementById\("view-settings"\)\) return;/);
  for (const name of ['gate-forms', 'gate-row', 'gate-code-text', 'gate-warning', 'gate-said']) assert.ok(css.includes('.' + name), name);
});
