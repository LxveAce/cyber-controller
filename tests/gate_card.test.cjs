// The access gate card: the gate's state in words, and never "no gate" for a state it cannot read.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const card = require('../src/ui/web/static/gate_card.js');

const NONE = { state: 'unconfigured', policy: 'both', has_password: false, has_key: false, key_id: null,
  change_pending: false, vault: 'absent', vault_factors: [], locked: false, remaining_secs: 0, duress_threshold: 0 };
const set = (extra = {}) => ({ ...NONE, state: 'configured', has_password: true, vault: 'ok',
  vault_factors: ['password'], ...extra });

test('no gate says that the app starts without asking', () => {
  assert.equal(card.summary(NONE), 'No access gate is set. Cyber Controller starts without asking.');
});

test('a vault with no gate in front of it is said, because the next start is refused', () => {
  for (const vault of ['ok', 'corrupt']) {
    assert.match(card.summary({ ...NONE, vault }), /with no gate in front of it, so the next start will be refused/);
  }
});

test('a removed gate that kept its vault says what protects the data now, and refuses nothing', () => {
  const said = card.summary({ ...NONE, vault: 'ok', vault_factors: ['open'], vault_kept_open: true });
  assert.match(said, /^No access gate is set\. Cyber Controller starts without asking\./);
  assert.match(said, /nothing but the file permissions protects its data/);
  assert.match(said, /Set a password or make a key to protect it again\./);
  assert.doesNotMatch(said, /refused/);
  // Only the server's own true says so.
  for (const not_true of [false, 'true', 1, undefined]) {
    assert.match(card.summary({ ...NONE, vault: 'ok', vault_kept_open: not_true }), /will be refused/);
  }
});

test('a recovery code is said, and so is one that waits and a session it unlocked', () => {
  assert.match(card.summary(set({ has_recovery: true })), /A recovery code is set\.$/);
  assert.match(card.summary(set({ has_recovery: true, recovery_unconfirmed: true })),
    /A recovery code is set, and a new one waits to be confirmed\./);
  assert.match(card.summary(set({ has_recovery: true, unlocked_with_recovery: true })),
    /This session was unlocked with the recovery code\. Set a new password or make a new key now\./);
  assert.doesNotMatch(card.summary(set({ has_recovery: false, recovery_unconfirmed: true })), /recovery/);
  assert.doesNotMatch(card.summary(set()), /recovery/);
});

test('each policy names what a start asks for', () => {
  const both = set({ has_key: true, key_id: 'CCK-AB12CD34' });
  assert.equal(card.summary(both), 'On. A start asks for the admin password and the USB key CCK-AB12CD34.');
  assert.equal(card.summary({ ...both, policy: 'either' }),
    'On. A start asks for the admin password or the USB key CCK-AB12CD34.');
  assert.equal(card.summary({ ...both, policy: 'password' }), 'On. A start asks for the admin password.');
  assert.equal(card.summary({ ...both, policy: 'key' }), 'On. A start asks for the USB key CCK-AB12CD34.');
  assert.equal(card.summary(set()), 'On. A start asks for the admin password.');
  assert.equal(card.summary(set({ has_password: false, has_key: true, key_id: 'CCK-AB12CD34' })),
    'On. A start asks for the USB key CCK-AB12CD34.');
});

test('a lockout, an unreadable vault, an unfinished change and the duress wipe are each said', () => {
  assert.match(card.summary(set({ locked: true, remaining_secs: 28 })), /Locked for 28 more seconds after failed attempts\./);
  assert.match(card.summary(set({ locked: true, remaining_secs: 0 })), /Locked after failed attempts\./);
  assert.match(card.summary(set({ vault: 'corrupt' })), /The encrypted vault cannot be read\./);
  assert.match(card.summary(set({ vault: 'absent' })), /no encrypted vault yet\. One is made at the next unlock\./);
  assert.match(card.summary(set({ change_pending: true })), /A change was cut short\./);
  assert.match(card.summary(set({ duress_threshold: 10 })), /Duress wipe after 10 failed attempts in a row\./);
  assert.doesNotMatch(card.summary(set()), /Locked|vault|change|Duress/);
});

test('a corrupt gate is never worded as no gate, and says the way out', () => {
  const said = card.summary({ ...NONE, state: 'corrupt' });
  assert.equal(said, card.CORRUPT);
  assert.match(said, /will not start again/);
  assert.match(said, /--recover-gate/);
  assert.doesNotMatch(said, /No access gate|without asking|^On\./);
});

test('a state this page cannot read is said to be unreadable, never "no gate" and never "on"', () => {
  for (const bad of [null, undefined, 'configured', 7, [], { state: 'locked' }, { state: 'configured' },
    set({ has_password: false }), {}]) {
    assert.equal(card.summary(bad), card.UNREADABLE, JSON.stringify(bad));
  }
});

test('the page shows the summary and loads the module before the script that uses it', () => {
  const page = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/reform.html'), 'utf8');
  const script = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
  assert.ok(page.indexOf("filename='gate_card.js'") > 0);
  assert.ok(page.indexOf("filename='gate_card.js'") < page.indexOf("filename='reform.js'"));
  assert.match(script, /CCGateCard\.summary\(/);
  assert.doesNotMatch(script, /"configured=" \+/);
});
