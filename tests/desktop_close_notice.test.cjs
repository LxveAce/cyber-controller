const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/desktop_close_notice.js'), 'utf8');

function page(options = {}) {
  const elements = new Map();
  const calls = [];
  const requests = [];
  const timers = [];
  const heldStatus = [];
  let answer = options.initial || { requested: false, work: [], error: '' };
  function element(id) {
    if (!elements.has(id)) {
      const handlers = {};
      elements.set(id, {
        hidden: true, disabled: false, textContent: '', handlers,
        addEventListener(name, callback) { handlers[name] = callback; },
        click() { return handlers.click(); },
        focus() { elements.focused = id; },
        keydown(key) {
          const event = { key, prevented: false, preventDefault() { this.prevented = true; } };
          if (handlers.keydown) handlers.keydown(event);
          return event;
        },
      });
    }
    return elements.get(id);
  }
  const document = { getElementById: element };
  const fetch = async (url, requestOptions) => {
    calls.push(url);
    requests.push({ url, options: requestOptions });
    if (options.deferStatus && url.endsWith('/status')) {
      const snapshot = answer;
      return new Promise((resolve) => heldStatus.push(() => resolve({
        ok: true, json: async () => snapshot,
      })));
    }
    if (url.endsWith('/dismiss')) answer = { ...answer, requested: false };
    return { ok: true, json: async () => answer };
  };
  vm.runInNewContext(source, {
    document, window: { CSRF_TOKEN: 'test-token' }, fetch,
    setInterval(callback) { timers.push(callback); },
  });
  return { element, elements, calls, requests, timers, set(value) { answer = value; },
    releaseStatus() { heldStatus.shift()(); } };
}

async function turn() {
  await new Promise(setImmediate);
}

test('one notice changes its text and treats work names as text', async () => {
  const view = page();
  const notice = view.element('desktop-close-notice');
  const words = view.element('desktop-close-words');
  assert.equal(view.timers.length, 1);
  await turn();
  view.set({ requested: true, error: '', work: [
    { kind: 'erase', target: '<img src=x>', phase: 'writing',
      consequence: 'The erase may still be running on the chip.' },
  ] });
  await view.timers[0]();
  assert.equal(notice.hidden, false);
  assert.match(words.textContent, /<img src=x>/);
  assert.match(words.textContent, /erase may still be running/);
  view.set({ requested: true, error: '', work: [
    { kind: 'OS image', target: 'External SSD', phase: 'read-back',
      consequence: 'The drive may be incomplete and need another write.' },
  ] });
  await view.timers[0]();
  assert.match(words.textContent, /External SSD/);
  assert.doesNotMatch(words.textContent, /<img/);
  await view.timers[0]();
  assert.equal(view.calls.filter((url) => url.endsWith('/status')).length, 4);
});

test('a flash without a port names its profile naturally', async () => {
  const view = page();
  await turn();
  view.set({ requested: true, error: '', work: [
    { kind: 'flash', target: 'Sample on a desk', relation: 'with', phase: 'unknown',
      consequence: 'The board may be left without working firmware.' },
  ] });
  await view.timers[0]();
  assert.match(view.element('desktop-close-words').textContent,
    /flash with Sample on a desk: unknown/);
});

test('dismissal and bounded error keep the single notice honest', async () => {
  const view = page();
  view.set({ requested: true, error: '', work: [
    { kind: 'flash', target: 'board A', phase: 'writing', consequence: 'Board may be incomplete.' },
  ] });
  await view.timers[0]();
  await view.element('desktop-close-keep').click();
  assert.equal(view.element('desktop-close-notice').hidden, true);
  view.set({ requested: true, error: '', work: [
    { kind: 'flash', target: 'board B', phase: 'writing', consequence: 'Board may be incomplete.' },
  ] });
  await view.timers[0]();
  assert.match(view.element('desktop-close-words').textContent, /board B/);
  await view.element('desktop-close-when-safe').click();
  assert.ok(view.calls.some((url) => url.endsWith('/when-safe')));
  view.set({ requested: true, error: 'still running after the close wait', work: [
    { kind: 'flash', target: 'board B', phase: 'writing', consequence: 'Board may be incomplete.' },
  ] });
  await view.timers[0]();
  assert.match(view.element('desktop-close-words').textContent, /board B/);
  assert.match(view.element('desktop-close-status').textContent, /still running/);
  await turn();
});

test('the second step names every work row and refusal sends no stop', async () => {
  const view = page();
  await turn();
  view.set({ requested: true, error: '', waiting: false, work: [
    { kind: 'erase', target: '<board A>', phase: 'writing',
      consequence: 'The erase may still be running on the chip.' },
    { kind: 'OS image', target: 'External SSD', phase: 'read-back',
      consequence: 'The drive may be incomplete and need another write.' },
  ] });
  await view.timers[0]();
  await view.element('desktop-close-end-now').click();
  const detail = view.element('desktop-close-confirm-words').textContent;
  assert.match(detail, /<board A>/);
  assert.match(detail, /External SSD/);
  assert.match(detail, /erase may still be running/);
  assert.match(detail, /drive may be incomplete/);
  assert.equal(view.calls.filter((url) => url.endsWith('/end-now')).length, 0);
  assert.equal(view.element('desktop-close-confirm-end').keydown('Enter').prevented, true);
  assert.equal(view.element('desktop-close-confirm-end').keydown('Escape').prevented, true);
  assert.equal(view.calls.filter((url) => url.endsWith('/end-now')).length, 0);
  await view.element('desktop-close-back').click();
  assert.equal(view.calls.filter((url) => url.endsWith('/end-now')).length, 0);
});

test('a bounded error restores choices and another wait can start', async () => {
  const view = page();
  await turn();
  view.set({ requested: true, error: '', waiting: false, work: [
    { kind: 'flash', target: 'board B', phase: 'writing', consequence: 'Board may be incomplete.' },
  ] });
  await view.timers[0]();
  await view.element('desktop-close-when-safe').click();
  view.set({ requested: true, error: 'still running', waiting: false, work: [
    { kind: 'flash', target: 'board B', phase: 'writing', consequence: 'Board may be incomplete.' },
  ] });
  await view.timers[0]();
  assert.equal(view.element('desktop-close-keep').disabled, false);
  assert.equal(view.element('desktop-close-when-safe').disabled, false);
  assert.equal(view.element('desktop-close-end-now').disabled, false);
  await view.element('desktop-close-when-safe').click();
  assert.equal(view.calls.filter((url) => url.endsWith('/when-safe')).length, 2);
});

test('only a click on the second yes sends the explicit close', async () => {
  const view = page();
  await turn();
  view.set({ requested: true, error: '', waiting: false, work: [
    { kind: 'erase', target: 'board A', phase: 'writing', consequence: 'Erase may continue.', job: 'a1' },
  ] });
  await view.timers[0]();
  await view.element('desktop-close-end-now').click();
  assert.equal(view.calls.filter((url) => url.endsWith('/end-now')).length, 0);
  await view.element('desktop-close-confirm-end').click();
  const explicit = view.requests.filter((entry) => entry.url.endsWith('/end-now'));
  assert.equal(explicit.length, 1);
  assert.deepEqual(JSON.parse(explicit[0].options.body), { confirm: 'end-this-work', work: [
    { kind: 'erase', target: 'board A', phase: 'writing', consequence: 'Erase may continue.', job: 'a1' },
  ] });
});

const writing = (job, more = {}) => ({ kind: 'flash', target: 'board A', phase: 'writing',
  consequence: 'The board may be left without working firmware.', job, ...more });
const shown = (work, more = {}) => ({ requested: true, waiting: false, may_close: false, error: '', work, ...more });

async function reviewing(work) {
  const view = page();
  await turn();
  view.set(shown(work));
  await view.timers[0]();
  await view.element('desktop-close-end-now').click();
  assert.equal(view.element('desktop-close-confirmation').hidden, false);
  view.ends = () => view.requests.filter((entry) => entry.url.endsWith('/end-now'));
  return view;
}

for (const [name, next] of [
  ['another job on the same port', shown([writing('b2')])],
  ['a job that began to write', shown([writing('a1'), writing('c3', { target: 'board B' })])],
  ['a new error', shown([writing('a1')], { error: 'still running' })],
]) {
  test(`${name} takes the open review away and End is asked again`, async () => {
    const view = await reviewing([writing('a1')]);
    view.set(next);
    await view.timers[0]();
    assert.equal(view.element('desktop-close-confirmation').hidden, true);
    assert.equal(view.elements.focused, 'desktop-close-words');
    await view.timers[0]();
    assert.match(view.element('desktop-close-status').textContent, /^Work changed/);
    await view.element('desktop-close-confirm-end').click();
    assert.equal(view.ends().length, 0);
    await view.element('desktop-close-end-now').click();
    assert.equal(view.element('desktop-close-status').textContent.startsWith('Work changed'), false);
    await view.element('desktop-close-confirm-end').click();
    assert.deepEqual(JSON.parse(view.ends()[0].options.body).work, next.work);
  });

  test(`${name} is found by the last check before End is sent`, async () => {
    const view = await reviewing([writing('a1')]);
    view.set(next);
    await view.element('desktop-close-confirm-end').click();
    assert.equal(view.ends().length, 0);
    assert.equal(view.element('desktop-close-confirmation').hidden, true);
  });
}

test('End sends every job that is left of the review, and none that ended', async () => {
  const jobs = ['a', 'b', 'c'].map((job) => writing(job, { target: 'board ' + job }));
  const view = await reviewing(jobs);
  view.set(shown(jobs.slice(1)));
  await view.timers[0]();
  assert.equal(view.element('desktop-close-confirmation').hidden, false);
  await view.element('desktop-close-confirm-end').click();
  assert.deepEqual(JSON.parse(view.ends()[0].options.body).work.map((row) => row.job), ['b', 'c']);
});

test('Go back while the last check is on its way sends nothing', async () => {
  const view = await reviewing([writing('a1')]);
  const sent = view.element('desktop-close-confirm-end').click();
  await view.element('desktop-close-back').click();
  await sent;
  assert.equal(view.ends().length, 0);
});

test('work that has ended is not called a close until the app accepts one', async () => {
  const view = await reviewing([writing('a1')]);
  view.set(shown([]));
  await view.timers[0]();
  assert.equal(view.element('desktop-close-status').textContent, 'Work has ended.');
  assert.equal(view.element('desktop-close-when-safe').textContent, 'Close now');
  assert.equal(view.element('desktop-close-end-now').disabled, true);
  assert.equal(view.element('desktop-close-confirmation').hidden, true);
  view.set(shown([], { may_close: true }));
  await view.timers[0]();
  assert.equal(view.element('desktop-close-status').textContent, 'Closing Cyber Controller.');
});

test('a stale status response does not reopen a dismissed request', async () => {
  const view = page({ deferStatus: true, initial: { requested: true, error: '', work: [
    { kind: 'erase', target: 'board A', phase: 'writing', consequence: 'Still erasing.' },
  ] } });
  await view.element('desktop-close-keep').click();
  assert.equal(view.element('desktop-close-notice').hidden, true);
  view.releaseStatus();
  await turn();
  assert.equal(view.element('desktop-close-notice').hidden, true);
});
