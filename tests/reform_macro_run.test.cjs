// Running a macro from the workspace: the server names the placeholder values it still needs, the
// page asks for them and runs again, and "started" is shown only when the server says so.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('    function askForValues(names, values) {');
const end = source.indexOf('    getJSON("/api/macros").then(function (ms) {', start);
assert(start >= 0 && end > start);

const plain = value => JSON.parse(JSON.stringify(value));
async function settle() { for (let n = 0; n < 12; n++) await Promise.resolve(); }

function page({ replies, typed = [], port = 'COM7', consent = false }) {
  const posts = [], statuses = [], prompts = [], refreshes = [];
  const context = vm.createContext({
    Object, Array,
    sel: { value: port },
    consent: { checked: consent },
    setStatus: (text, isError) => statuses.push([text, !!isError]),
    refreshSafetyState: () => refreshes.push(true),
    window: { prompt: message => { prompts.push(message); return typed.shift(); } },
    postForAnswer: (url, body) => {
      posts.push({ url, body });
      const reply = replies.shift();
      return reply === 'offline' ? Promise.reject(new Error('offline')) : Promise.resolve(reply);
    },
  });
  vm.runInContext(source.slice(start, end), context);
  return { run: context.run, posts, statuses, prompts, refreshes };
}

const STARTED = { ok: true, status: 202, data: { status: 'started' } };
const NEEDS_INDEX = { ok: false, status: 400, data: { error: 'This macro needs a value for TARGET_INDEX before it can run.', missing: ['TARGET_INDEX'] } };

test('a macro without placeholders starts on the first request', async () => {
  const p = page({ replies: [STARTED], consent: true });
  p.run('Recon Sweep');
  await settle();
  assert.deepEqual(plain(p.posts), [{ url: '/api/macros/run', body: { name: 'Recon Sweep', port: 'COM7', variables: {}, consent: true } }]);
  assert.deepEqual(p.statuses.at(-1), ['started “Recon Sweep”', false]);
  assert.deepEqual(p.prompts, []);
});

test('missing values are asked for and the macro runs again with them', async () => {
  const p = page({ replies: [NEEDS_INDEX, STARTED], typed: [' 3 '] });
  p.run('Targeted deauth');
  await settle();
  assert.equal(p.prompts.length, 1);
  assert.match(p.prompts[0], /TARGET_INDEX/);
  assert.deepEqual(plain(p.posts.map(post => post.body.variables)), [{}, { TARGET_INDEX: '3' }]);
  assert.deepEqual(p.statuses.at(-1), ['started “Targeted deauth”', false]);
});

test('cancelling or leaving a value blank runs nothing more', async () => {
  for (const typed of [[null], ['   ']]) {
    const p = page({ replies: [NEEDS_INDEX], typed });
    p.run('Targeted deauth');
    await settle();
    assert.equal(p.posts.length, 1);
    assert.deepEqual(p.statuses.at(-1), ['not run: “Targeted deauth” needs a value for TARGET_INDEX', true]);
  }
});

test('a refusal is shown in the server words and is never reported as started', async () => {
  const p = page({ replies: [{ ok: false, status: 403, data: { error: 'This macro transmits. Check “authorized use” to run it.', needs_confirm: true, danger: 'lab-only' } }] });
  p.run('Deauth');
  await settle();
  assert.deepEqual(p.statuses.at(-1), ['This macro transmits. Check “authorized use” to run it.', true]);
  assert.equal(p.statuses.some(([text]) => text.startsWith('started')), false);
});

test('a gated board refreshes the unlock panel', async () => {
  const p = page({ replies: [{ ok: false, status: 409, data: { error: "COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the board first.", gated: true } }] });
  p.run('Recon Sweep');
  await settle();
  assert.equal(p.refreshes.length, 1);
  assert.equal(p.statuses.at(-1)[1], true);
});

test('no device selected sends nothing', () => {
  const p = page({ replies: [], port: '' });
  p.run('Recon Sweep');
  assert.equal(p.posts.length, 0);
  assert.deepEqual(p.statuses.at(-1), ['select a connected device first', true]);
});

test('a request that does not complete is reported', async () => {
  const p = page({ replies: ['offline'] });
  p.run('Recon Sweep');
  await settle();
  assert.deepEqual(p.statuses.at(-1), ['run failed: the request did not complete', true]);
});
