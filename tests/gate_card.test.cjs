// The access gate card: the gate's state in words, and never "no gate" for a state it cannot read.
// The card on the page, with its forms, is tests/gate_card_dom.test.cjs.
const test = require('node:test');
const assert = require('node:assert/strict');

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
  assert.match(card.summary(set({ has_recovery: true, recovery_confirmed: true })), /A recovery code is set\.$/);
  assert.match(card.summary(set({ has_recovery: true, recovery_confirmed: true, recovery_unconfirmed: true })),
    /A recovery code is set, and a new one waits to be confirmed\. Both work until then\./);
  // A first code that waits is not "a new one": there is none before it.
  assert.match(card.summary(set({ has_recovery: true, recovery_confirmed: false, recovery_unconfirmed: true })),
    /A recovery code was made and waits to be confirmed\. It works already\.$/);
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

test('a copy that was wiped says what happened, what is left, and the way on', () => {
  const wiped = { ...NONE, state: 'wiped', wiped_after: 3, wiped_at: 1763000000, left_after_wipe: 0 };
  assert.equal(card.summary(wiped), 'This copy destroyed its keys after 3 failed unlocks. Nothing that was ' +
    'protected can be recovered. It will not start again until it is started fresh with --reset-after-wipe.');
  const cut = card.summary({ ...wiped, left_after_wipe: 4 });
  assert.match(cut, /^This copy began to destroy its keys after 3 failed unlocks and did not finish: 4 protected files are still there\./);
  assert.match(cut, /--reset-after-wipe, or a gate is put back with --recover-gate\.$/);
  assert.match(card.summary({ ...wiped, left_after_wipe: 1 }), /1 protected file is still there/);
  assert.doesNotMatch(card.summary(wiped), /No access gate is set/);
  assert.equal(card.offers(wiped).any, false);
});

test('the account of the wipe is read only when it is whole', () => {
  const whole = { threshold: 0, floor: 3, limit: 100, destroys: ['a.'], keeps: ['b.'] };
  assert.deepEqual(card.readDuress(whole), whole);
  for (const broken of [null, 'text', {}, { ...whole, threshold: -1 }, { ...whole, threshold: '3' }, { ...whole, floor: 2.5 },
    { ...whole, destroys: [] }, { ...whole, keeps: [''] }, { ...whole, keeps: [7] }, { ...whole, destroys: 'all' }]) {
    assert.equal(card.readDuress(broken), null, JSON.stringify(broken));
  }
});

test('a number for the wipe is checked before it is sent', () => {
  const duress = { threshold: 0, floor: 3, limit: 100, destroys: ['a.'], keeps: ['b.'] };
  assert.equal(card.duressRefusal(duress, '0', ''), '');
  assert.equal(card.duressRefusal(duress, '3', '3'), '');
  assert.equal(card.duressRefusal(duress, '100', '100'), '');
  assert.equal(card.duressRefusal(duress, '5', '6'), 'Type the number a second time to turn the wipe on.');
  for (const typed of ['1', '2', '101', '999', '1000', '3.0', ' 5', 'five', '', '-5']) {
    assert.equal(card.duressRefusal(duress, typed, typed), 'Type a whole number: 0 for off, or 3 to 100.', typed);
  }
});

test('a lockout, an unreadable vault, an unfinished change and the duress wipe are each said', () => {
  assert.match(card.summary(set({ locked: true, remaining_secs: 28 })), /Locked for 28 more seconds after failed attempts\./);
  assert.match(card.summary(set({ locked: true, remaining_secs: 0 })), /Locked after failed attempts\./);
  assert.match(card.summary(set({ vault: 'corrupt' })), /The encrypted vault cannot be read\./);
  assert.match(card.summary(set({ vault: 'absent' })), /no encrypted vault yet\. One is made at the next unlock\./);
  assert.match(card.summary(set({ change_pending: true })), /A change was cut short\./);
  assert.match(card.summary(set({ duress_threshold: 10 })), /Duress wipe after 10 wrong secrets in a row\./);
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

test('a vault that needs both says what opens it, and what the code is', () => {
  const joint = set({ has_key: true, key_id: 'CCK-1', vault_factors: ['both', 'recovery'], vault_both: 'done',
    has_recovery: true, recovery_confirmed: true });
  assert.match(card.summary(joint),
    / The password and the key together open the encrypted vault\. The recovery code is the one other way in\./);
  assert.match(card.summary({ ...joint, has_recovery: false, recovery_confirmed: false, vault_factors: ['both'] }),
    / The password and the key together open the encrypted vault\. There is no recovery code: if either one is lost, everything in the vault is lost for good\./);
});

test('a vault that waits says that one factor still opens it, and a copy too', () => {
  const waiting = set({ has_key: true, key_id: 'CCK-1', vault_factors: ['key', 'password'], vault_both: 'waiting' });
  const said = card.summary({ ...waiting, both_needs_answer: true });
  assert.match(said, / The encrypted vault still opens with the password alone or the key alone, until it is changed over to need both\. A copy of its files made before then opens that way too, and nothing can make that copy secret again\./);
  assert.match(said, / Apply the password and the key together to change it over, after a recovery code is confirmed\./);
  assert.doesNotMatch(said, /yes/);
  assert.doesNotMatch(said, /together open/);
  assert.match(card.summary({ ...waiting, both_needs_answer: false }),
    / It is changed over at the next unlock with the password and the key\./);
  assert.match(card.summary({ ...waiting, vault_factors: ['password'], both_needs_answer: true }),
    / still opens with the password alone, until/);
});

test('a change-over that failed is never called done', () => {
  const said = card.summary(set({ has_key: true, key_id: 'CCK-1', vault_factors: ['key', 'password'],
    vault_both: 'failed', both_needs_answer: false }));
  assert.match(said, / The last change-over of the encrypted vault to need both did not finish\. It still opens with the password alone or the key alone, and it is tried again at the next unlock with the password and the key\./);
  assert.match(said, /nothing can make that copy secret again\./);
  assert.doesNotMatch(said, /together open/);
});

test('what both means is said where the policy is chosen', () => {
  assert.equal(card.BOTH_MEANS, 'With both, the admin password and the key together open the app and the ' +
    'encrypted vault. A recovery code, if one is set, is the one other way in.');
});

test('a slot kept beside a one-factor policy is said to open the vault still', () => {
  const kept = set({ has_key: true, key_id: 'CCK-1', policy: 'password', vault_factors: ['password', 'key'],
    vault_both: null, vault_opens_alone: ['key'] });
  assert.match(card.summary(kept), / The encrypted vault still opens with the key alone too, though a start asks only for the password\. Apply the policy again to take that away: after a recovery code is confirmed, or with your yes to going on without one\./);
  assert.doesNotMatch(card.summary({ ...kept, vault_opens_alone: [] }), /still opens/);
});

test('a code that is set is said to be seen to open this vault only when the app says so', () => {
  const coded = set({ has_recovery: true, recovery_confirmed: true, recovery_unconfirmed: false });
  assert.match(card.summary(coded), /A recovery code is set\.$/);
  assert.match(card.summary({ ...coded, recovery_proven: null }), /A recovery code is set\.$/);
  assert.match(card.summary({ ...coded, recovery_proven: true }), /A recovery code is set\. It was seen to open this vault\.$/);
  assert.match(card.summary({ ...coded, recovery_proven: false }),
    /A recovery code is set\. It has not been seen to open this vault yet: that is checked when it is next used at the gate\.$/);
  assert.match(card.summary({ ...coded, recovery_unconfirmed: true, recovery_proven: true }),
    /Both work until then\. The one that is set was seen to open this vault\.$/);
  assert.doesNotMatch(card.summary({ ...coded, recovery_confirmed: false, recovery_unconfirmed: true, recovery_proven: false }),
    /seen to open/);
  assert.doesNotMatch(card.summary(set({ recovery_proven: false })), /recovery|seen to open/);
});

test('the policy whose change of the vault is not finished is read from the state', () => {
  const pair = set({ has_key: true, key_id: 'CCK-1' });
  assert.equal(card.unfinished({ ...pair, vault_both: 'waiting' }), 'both');
  assert.equal(card.unfinished({ ...pair, vault_both: 'failed' }), 'both');
  assert.equal(card.unfinished({ ...pair, vault_both: 'done' }), null);
  assert.equal(card.unfinished({ ...pair, policy: 'key', vault_both: null, vault_opens_alone: ['password'] }), 'key');
  assert.equal(card.unfinished({ ...pair, policy: 'either', vault_both: null, vault_opens_alone: ['key'] }), null);
  assert.equal(card.unfinished({ ...pair, policy: 'password', vault_both: null, vault_opens_alone: [] }), null);
});
