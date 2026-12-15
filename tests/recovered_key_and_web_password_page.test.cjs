// What the page shows of a recovered key the app did not send, and how the web password control
// asks for the current password and shows the app's own words when a change is refused.
// The functions are cut from the views' scripts and run as they are. Every key and password
// here is made up.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC = path.join(__dirname, '..', 'src', 'ui', 'web', 'static');
const read = name => fs.readFileSync(path.join(STATIC, name), 'utf8').replace(/\r\n/g, '\n');
const crack = read('views/crack.js'), settings = read('views/settings.js'), reform = read('reform.js');

// Include the closing brace so the extracted block runs on its own.
function cut(source, head) {
  const start = source.indexOf(head);
  assert(start >= 0, 'not found: ' + head);
  let depth = 0;
  for (let i = source.indexOf('{', start); i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error('no end: ' + head);
}

const KEY = 'correct horse battery';
const KEY_HEX = 'c328706173737730';
const ONLY_HERE = "A recovered key is shown only at this computer: in the app's own window, or in a browser on it.";

// Recovered keys

const crackView = vm.createContext({});
vm.runInContext([cut(reform, '  function esc(s) {'), cut(crack, '    function keysNoteWords(d) {'),
  cut(crack, '  function recoveredLine(m, listed) {'), cut(crack, '    function pwCell(c) {')].join('\n'), crackView);
const { keysNoteWords, recoveredLine, pwCell } = crackView;

test('the note is the app\'s own words, and there is none where the app withheld nothing', () => {
  assert.equal(keysNoteWords({ captures: [], keys_shown: false, keys_note: ONLY_HERE }), ONLY_HERE);
  assert.equal(keysNoteWords({ captures: [] }), '');
  assert.equal(keysNoteWords({ captures: [], keys_shown: true }), '');
});

test('an answer that withholds the keys and gives no words is not read as nothing withheld', () => {
  for (const note of [undefined, null, '', 7]) {
    assert.equal(keysNoteWords({ keys_shown: false, keys_note: note }),
      'The app did not send the recovered keys to this browser, and did not say why.');
  }
});

test('a cracked capture whose key was withheld says where it is shown, and shows no key', () => {
  const html = pwCell({ crack_status: 'cracked', key_withheld: true, password: '', password_hex: '' });
  assert.equal(html, '<td class="dim">recovered &#8212; shown only at this computer</td>');
  const held = pwCell({ crack_status: 'cracked', key_withheld: true, password: KEY, password_hex: KEY_HEX });
  assert(!held.includes(KEY) && !held.includes(KEY_HEX));
});

test('at this computer a key is shown as before, and an empty password alone says nothing', () => {
  assert.equal(pwCell({ crack_status: 'cracked', key_withheld: false, password: KEY, password_hex: '' }),
    '<td class="con mono">' + KEY + '</td>');
  assert.match(pwCell({ crack_status: 'cracked', key_withheld: false, password: '', password_hex: KEY_HEX }),
    /bytes \(hex\) <\/span>c328706173737730<\/td>$/);
  assert.match(pwCell({ crack_status: 'cracked', password: '', password_hex: '' }), /class="dim"/);
  assert(!pwCell({ crack_status: 'cracked', password: '', password_hex: '' }).includes('this computer'));
  assert.match(pwCell({ crack_status: 'uncracked', key_withheld: true }), /class="dim">&#8212;/);
});

const ended = { cracked: true, key: 'pmkid:02:00:00:00:00:01', ssid: 'LabNet' };
const row = more => ({ key: ended.key, ssid: 'LabNet', crack_status: 'cracked', password: '', password_hex: '', ...more });

test('a saved capture\'s crack is logged with the key the list gave this browser', () => {
  assert.equal(recoveredLine(ended, { captures: [row({ password: KEY })], note: '' }), 'RECOVERED → LabNet : ' + KEY);
  assert.equal(recoveredLine(ended, { captures: [row({ password_hex: KEY_HEX })], note: '' }),
    'RECOVERED → LabNet : not text, bytes in hex: ' + KEY_HEX);
});

test('where the list withheld the key, the log says where it is shown', () => {
  const listed = { captures: [row()], note: keysNoteWords({ keys_shown: false, keys_note: ONLY_HERE }) };
  assert.equal(recoveredLine(ended, listed), 'RECOVERED → LabNet. ' + ONLY_HERE);
});

test('a list that could not be read, or holds no key, is said as it is', () => {
  assert.equal(recoveredLine(ended, null),
    'RECOVERED → LabNet. The list of captures could not be read, so its key is not shown here.');
  assert.equal(recoveredLine(ended, { captures: [], note: '' }),
    'RECOVERED → LabNet. Captured Handshakes holds no key for it now.');
});

test('a capture file\'s crack, told to this computer alone, is logged with the key it carries', () => {
  const file = { cracked: true, key: '', ssid: 'Lab net', password: KEY, password_hex: '', detail: 'key recovered' };
  assert.equal(recoveredLine(file, null), 'RECOVERED → Lab net : ' + KEY);
  assert.equal(recoveredLine({ ...file, password: '', password_hex: KEY_HEX }, { captures: [], note: '' }),
    'RECOVERED → Lab net : not text, bytes in hex: ' + KEY_HEX);
});

// Web password changes

const NOT_HERE = "The web login password is changed only at this computer: in the app's own window, " +
  'or in a browser on it. Nothing was changed.';
const WRONG = 'That is not the current web login password. Nothing was changed.';
const LOCKED = 'The web sign-in is locked after too many failed attempts. Try again in 42s. Nothing was changed.';
const json = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const notJson = status => ({ ok: false, status, json: async () => { throw new SyntaxError('not JSON'); } });

/* Use the Settings handler with the supplied form values.
 * A null answer means the app never replied. */
function passwordControl(typed, answer, confirmed = true) {
  const els = {};
  const element = id => els[id] || (els[id] = {
    id, value: '', textContent: '', disabled: false, style: {}, handlers: [],
    addEventListener(_type, handler) { this.handlers.push(handler); },
    click() { this.handlers.forEach(handler => handler()); },
  });
  Object.entries(typed).forEach(([id, value]) => { element(id).value = value; });
  const seen = { sent: [], asked: [], reloaded: 0, reconnected: 0 };
  const context = vm.createContext({
    document: { getElementById: element },
    window: { CSRF_TOKEN: 'tok', confirm(question) { seen.asked.push(question); return confirmed; } },
    fetch(url, options) {
      seen.sent.push({ url, method: options.method, token: options.headers['X-CSRF-Token'], body: JSON.parse(options.body) });
      return answer === null ? Promise.reject(new TypeError('no answer')) : Promise.resolve(answer);
    },
    loadRemote() { seen.reloaded++; },
    recoverSocketAfterAuthChange() { seen.reconnected++; },
  });
  vm.runInContext([cut(settings, '  function askPasswordChange(body) {'), cut(settings, '  function passwordRefusal(answer) {'),
    cut(settings, '(function wirePassword() {') + ')();'].join('\n'), context);
  return { els, seen, element };
}

const settle = async () => { for (let n = 0; n < 20; n++) await new Promise(resolve => setImmediate(resolve)); };
const TYPED = { 'pw-current': 'the-current-one', 'pw-new': 'a-new-pass-456', 'pw-user': 'admin' };

test('no change is asked of the app until the current password is typed', async () => {
  for (const button of ['pw-save', 'pw-reset']) {
    const control = passwordControl({ ...TYPED, 'pw-current': '' }, json(200, { ok: true }));
    control.element(button).click();
    await settle();
    assert.deepEqual(control.seen.sent, []);
    assert.deepEqual(control.seen.asked, [], 'the reset question came before the current password');
    assert.match(control.els['pw-status'].textContent, /^Type the current password first/);
  }
});

test('a new password goes with the current one, which is then taken out of its box', async () => {
  const control = passwordControl(TYPED, json(200, { ok: true, username: 'admin', source: 'saved' }));
  control.element('pw-save').click();
  await settle();
  assert.deepEqual(control.seen.sent, [{ url: '/api/web-password', method: 'POST', token: 'tok',
    body: { new_password: 'a-new-pass-456', username: 'admin', current_password: 'the-current-one' } }]);
  assert.equal(control.els['pw-status'].textContent, 'Password saved. Use it next time you log in (this session stays open).');
  assert.equal(control.els['pw-current'].value, '');
  assert.equal(control.els['pw-new'].value, '');
  assert.deepEqual([control.seen.reloaded, control.seen.reconnected, control.els['pw-save'].disabled], [1, 1, false]);
});

test('forgetting the saved password is asked once, with the current one', async () => {
  const control = passwordControl(TYPED, json(200, { ok: true, reset: true, removed: true, note: 'Signed out other sessions.' }));
  control.element('pw-reset').click();
  await settle();
  assert.equal(control.seen.asked.length, 1);
  assert.deepEqual(control.seen.sent.map(sent => sent.body), [{ reset: true, current_password: 'the-current-one' }]);
  assert.equal(control.els['pw-status'].textContent, 'Signed out other sessions.');

  const declined = passwordControl(TYPED, json(200, { ok: true }), false);
  declined.element('pw-reset').click();
  await settle();
  assert.deepEqual(declined.seen.sent, []);
});

for (const [name, status, words] of [['a request not made at this computer', 403, NOT_HERE],
  ['a wrong current password', 403, WRONG], ['a locked sign-in', 429, LOCKED]]) {
  test('the app\'s own words are shown for ' + name, async () => {
    for (const button of ['pw-save', 'pw-reset']) {
      const control = passwordControl(TYPED, json(status, { error: words }));
      control.element(button).click();
      await settle();
      assert.equal(control.els['pw-status'].textContent, words);
      assert.equal(control.els['pw-current'].value, '', 'what was typed stayed in its box');
      assert.equal(control.els['pw-new'].value, 'a-new-pass-456', 'the new password has to be typed again');
      assert.deepEqual([control.seen.reloaded, control.seen.reconnected, control.els[button].disabled], [0, 0, false]);
    }
  });
}

test('a refusal with no words, and no answer at all, are each said as what they are', async () => {
  const refused = passwordControl(TYPED, notJson(401));
  refused.element('pw-save').click();
  await settle();
  assert.equal(refused.els['pw-status'].textContent, 'The app refused the change and gave no reason (status 401).');

  const wordless = passwordControl(TYPED, json(500, { error: { code: 7 } }));
  wordless.element('pw-save').click();
  await settle();
  assert.equal(wordless.els['pw-status'].textContent, 'The app refused the change and gave no reason (status 500).');

  const silent = passwordControl(TYPED, null);
  silent.element('pw-save').click();
  await settle();
  assert.equal(silent.els['pw-status'].textContent, 'The app did not answer, so nothing is known to have changed.');
  assert.equal(silent.els['pw-save'].disabled, false);
});
