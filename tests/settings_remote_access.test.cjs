// The Settings card gets the address, user and password from /api/remote-access.
// The test runs the card's handler from reform.js on a stub page.
const test = require('node:test');
const assert = require('node:assert/strict');

const { settingsRemote } = require('./_refusal_words_harness.cjs');

const ONE_TIME = '(one-time — shown only on the host PC\'s console; set your own below)';
// A local browser reached the app through another hostname.
const HERE_BY_ANOTHER_NAME = "The generated web password is shown only at this computer: in the app's own window, " +
  'or in a browser on it while the app is open to this computer alone. On this computer, use 127.0.0.1 or ' +
  'localhost with the same port.';
const answer = extra => ({ username: 'admin', password: null, generated: true, revealed: false, message: null,
  source: 'generated', lan_ip: '192.168.1.20', port: '5000', local_only: true, ...extra });
const passwordLine = shown => shown.read[2];

test('a generated password held back from this request shows the words the app sent', async () => {
  const shown = await settingsRemote(answer({ message: HERE_BY_ANOTHER_NAME }));
  assert.equal(passwordLine(shown), 'password ' + HERE_BY_ANOTHER_NAME);
});

test('a password held back with no words of its own shows the one-time line, as before', async () => {
  for (const message of [null, undefined, '', 7, ['a list']]) {
    const shown = await settingsRemote(answer({ message }));
    assert.equal(passwordLine(shown), 'password ' + ONE_TIME, JSON.stringify(message));
  }
});

test('the words a refusal sent are shown as text, never as markup', async () => {
  const message = '<img src=x onerror="alert(1)"> & <b>bold</b>';
  const shown = await settingsRemote(answer({ message }));
  assert.equal(passwordLine(shown), 'password ' + message);
  assert.ok(!shown.html.includes('<img') && !shown.html.includes('<b>bold'), shown.html);
});

test('an answer that is no refusal shows what it showed before', async () => {
  const cases = [
    [answer({ password: 'a-generated-one', revealed: true }), 'a-generated-one'],
    [answer({ source: 'saved', generated: false }), '(the password you set below)'],
    [answer({ source: 'env', generated: false }), '(set via the CC_WEB_PASS environment variable)'],
    [answer({ source: 'saved', generated: false, message: HERE_BY_ANOTHER_NAME }), '(the password you set below)'],
    [answer({}), ONE_TIME],
  ];
  for (const [body, line] of cases) {
    const shown = await settingsRemote(body);
    assert.deepEqual(shown.read, ['Local URL http://127.0.0.1:5000/reform', 'user    admin', 'password ' + line],
      JSON.stringify(body));
  }
});
