'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(root, 'kit/registry.js'));
const { createJobs, result, retry } = require(path.join(root, 'pages/devices/firmware-jobs.js'));
const manifest = require(path.join(root, 'pages/devices/firmware-jobs.json'));
const { commands } = manifest;
const snapshot = { version: 1, revision: 'local', commands, disabled: {} };
const catalog = { pages: ['firmware'], contexts: ['document'], roles: ['operator', 'viewer'],
  handlers: commands.map(c => c.handler), capabilities: [] };

test('Firmware owns the jobs pane and every write requires operator review', () => {
  assert.equal(manifest.slug, 'firmware-jobs');
  assert.equal(manifest.page, 'firmware');
  const registry = createRegistry(snapshot, catalog);
  const detect = commands.find(c => c.id === 'firmware-jobs.detect');
  assert.deepEqual(detect.requestSchema, { port: 'string', board: 'string' });
  assert.deepEqual(detect.dangerClass, ['WRITES', 'ERASES']);
  assert.equal(detect.label, 'Detect CYD panel');
  assert.deepEqual(commands.find(c => c.id === 'firmware-jobs.chip').dangerClass, ['READ']);
  for (const name of ['retry', 'detect', 'erase', 'backup', 'provision']) {
    const command = registry.commands.find(c => c.id === 'firmware-jobs.' + name);
    assert.equal(command.confirmation, 'required');
    assert.deepEqual(command.roles, ['operator']);
    assert.ok(registry.reason(command.id, { host: 'browser', role: 'viewer', context: 'document' }));
  }
  for (const name of ['cancel', 'stop']) {
    assert.deepEqual(commands.find(c => c.id === 'firmware-jobs.' + name).dangerClass, ['STOP']);
  }
});

const plan = (port, variant = 'display') => ({
  kind: 'flash', request: { port, profile_id: 'Panel', variant, mode: 'app' }
});
const event = (port, flash, extra) => ({ port, profile: 'Panel', flash, ...extra });
const verified = { done: true, success: true, wrote: true, verified: true, percent: 100 };

test('early events wait for a matching start reply, then stay with that board', async () => {
  const replies = {};
  const jobs = createJobs((_, body) => new Promise(resolve => { replies[body.port] = resolve; }));
  const a = jobs.start(plan('USB A'));
  const b = jobs.start(plan('USB B'));
  jobs.receive('flash_progress', event('USB A', 'other', verified));
  jobs.receive('flash_progress', event('USB A', 'a', { percent: 0, message: 'Preparing' }));
  replies['USB A'](event('USB A', 'a'));
  replies['USB B'](event('USB B', 'b'));
  await Promise.all([a, b]);
  const [first, second] = jobs.rows;
  assert.equal(first.percent, 0);
  assert.equal(second.percent, null);
  jobs.receive('flash_progress', event('USB A', 'a', { ...verified, profile: 'Other' }));
  jobs.receive('flash_busy', event('USB B', 'a'));
  jobs.receive('flash_progress', event('USB B', 'b', { percent: 64 }));
  assert.equal(second.percent, 64);
  assert.equal(first.state, 'running');
  jobs.receive('flash_progress', event('USB A', 'a', verified));
  jobs.receive('flash_progress', event('USB A', 'a', { percent: 1 }));
  assert.equal(first.state, 'completed');
  assert.equal(first.percent, 100);
  jobs.receive('flash_busy', event('USB B', 'b'));
  assert.match(second.status, /busy/i);
});

test('interruption freezes progress and never retries or accepts late success', async () => {
  const calls = [];
  const jobs = createJobs(async (url, body) => {
    calls.push([url, body]);
    return event('USB A', 'a');
  });
  await jobs.start(plan('USB A'));
  jobs.receive('flash_progress', event('USB A', 'a', { percent: 37 }));
  jobs.interrupt();
  jobs.receive('flash_progress', event('USB A', 'a', verified));
  assert.equal(jobs.rows[0].percent, 37);
  assert.match(jobs.rows[0].status, /Uncertain write/);
  assert.equal(retry(jobs.rows[0]), null);
  assert.deepEqual(calls, [['/api/flash', plan('USB A').request]]);
});

test('cancellation is scoped, never forced, and needs a final event', async () => {
  const calls = [];
  const jobs = createJobs(async (url, body) => {
    calls.push([url, body]);
    return url === '/api/cancel' ? { ...body, cancel_requested: true } : event('USB A', 'a');
  });
  await jobs.start(plan('USB A'));
  const [job] = jobs.rows;
  await Promise.all([jobs.cancel(job), jobs.cancel(job)]);
  assert.deepEqual(calls[1], ['/api/cancel', { port: 'USB A', work: 'a' }]);
  assert.equal(calls.length, 2);
  assert.equal(job.state, 'stopping');
  jobs.receive('flash_progress', event('USB A', 'a', { percent: 71 }));
  assert.equal(job.state, 'stopping');
  jobs.receive('flash_progress', event('USB A', 'a', {
    done: true, stopped: 'cancelled', success: false, wrote: true, verified: false
  }));
  assert.match(job.status, /Cancelled.*Uncertain write/);
});

test('mismatched replies, lost requests and refused stops leave no false certainty', async () => {
  for (const reply of [event('USB B', 'a'), event('USB A', ''), null]) {
    const jobs = createJobs(async () => {
      if (!reply) throw Error('offline');
      return reply;
    });
    await jobs.start(plan('USB A'));
    assert.match(jobs.rows[0].status, /Uncertain write/);
  }
  for (const response of ['cannot_stop', 'confirm_required', 'not_running', 'wrong']) {
    const jobs = createJobs(async url => {
      if (url === '/api/flash') return event('USB A', 'a');
      if (response === 'wrong') return { port: 'USB B', work: 'a', cancel_requested: true };
      throw response;
    });
    await jobs.start(plan('USB A'));
    const [job] = jobs.rows;
    await jobs.cancel(job);
    assert.equal(job.state, 'running');
    assert.match(job.status, /continue|unconfirmed|no matching|cannot stop/i);
  }
});

test('a tool exit is not verification and only a known non-write offers a new mode', async () => {
  const refusal = 'Nothing was written. The profile has no boot files for this chip.';
  assert.equal(result('flash', { success: false, wrote: false, message: refusal }).status, refusal);
  assert.match(result('flash', { ...verified, verified: false }).status, /unverified/i);
  assert.match(result('flash', { success: false, verified: false }).status, /Uncertain write/);
  const jobs = createJobs(async () => event('USB A', 'a'));
  await jobs.start(plan('USB A'));
  jobs.receive('flash_progress', event('USB A', 'a', {
    done: true, success: false, wrote: false, verified: false, try_mode: 'full'
  }));
  assert.deepEqual(retry(jobs.rows[0]), { ...plan('USB A').request, mode: 'full' });
  assert.equal(jobs.rows.length, 1);
});

test('a portless tool uses its lock name for progress and an empty port for cancel', async () => {
  const jobs = createJobs(async (url, body) => {
    if (url === '/api/flash') return event('', 'f');
    assert.deepEqual(body, { port: '', work: 'f' });
    return { ...body, cancel_requested: true };
  });
  await jobs.start({ ...plan(''), backend: 'fixture' });
  jobs.receive('flash_progress', event('other (no port)', 'f', verified));
  assert.equal(jobs.rows[0].state, 'running');
  await jobs.cancel(jobs.rows[0]);
  jobs.receive('flash_progress', event('fixture (no port)', 'f', { ...verified, verified: false, chip: '' }));
  assert.match(jobs.rows[0].status, /Tool finished.*unverified/);
});

test('a late start or cancellation cannot replace an interrupted or final record', async () => {
  let respond;
  const jobs = createJobs(() => new Promise(resolve => { respond = resolve; }));
  const pending = jobs.start(plan('USB A'));
  jobs.interrupt();
  respond(event('USB A', 'a'));
  await pending;
  assert.equal(jobs.rows[0].state, 'state unknown');
  const run = jobs.start(plan('USB B'));
  respond(event('USB B', 'b'));
  await run;
  const stop = jobs.cancel(jobs.rows[1]);
  jobs.receive('flash_progress', event('USB B', 'b', verified));
  respond({ port: 'USB B', work: 'b', cancel_requested: true });
  await stop;
  assert.equal(jobs.rows[1].status, 'Flashed and verified');
});

test('backup, display detection and erase results require their own event and work ID', async () => {
  for (const [kind, name, result, expected] of [
    ['detect', 'cyd_progress', { firmware_changed: true, status: 'unknown' }, /Probe replaced/],
    ['backup', 'backup_progress', { success: true, name: 'Sample' }, /Backup saved/],
    ['erase', 'erase_progress', { success: false, started: true }, /Uncertain write/],
  ]) {
    const request = { port: 'USB A' };
    const reply = { ...request, work: 'w' };
    const jobs = createJobs(async () => reply);
    await jobs.start({ kind, request });
    jobs.receive('flash_progress', { ...reply, ...verified });
    jobs.receive(name, { ...reply, ...verified, work: 'other' });
    assert.equal(jobs.rows[0].state, 'running');
    jobs.receive(name, { ...reply, ...result, done: true });
    assert.match(jobs.rows[0].status, expected);
  }
});

test('offline shell reviews, keyboard, interrupted progress and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(root, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  await withOfflinePage(browser, { viewport: { width: 1366, height: 900 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'pages/devices/firmware-jobs']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/run-bar', 'pages/devices/firmware-jobs']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ snapshot, catalog }) => {
        const devices = ['USB A', 'USB B', 'USB C'].map(port => ({ id: port, label: port, port,
          board: 'board on ' + port }));
        window.devices = devices;
        const profiles = [{ name: 'Panel', backend: 'fixture', port: 'handed', boards: [{ name: 'display' }] }];
        const frame = WorkspaceFrame.mount(document);
        const listeners = new Map();
        const socket = { connected: true, on: (key, fn) => listeners.set(key, fn),
          off: (key, fn) => { if (listeners.get(key) === fn) listeners.delete(key); } };
        window.send = (name, data) => listeners.get(name)?.(data);
        window.calls = [];
        window.stops = 0;
        const state = { documentId: 'firmware', revision: 1, host: 'browser', role: 'operator',
          session: 'Offline sample', currentDevice: 'USB A', devices, connected: true, socket,
          page: 'Firmware', breadcrumb: 'Devices / Firmware / Jobs',
          registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          requestStop: () => window.stops++, emit() {},
          chooseProfile: async () => 'Panel', save() {}, copy() {},
          get: async url => url === '/api/devices' ? devices : { rows: profiles },
          post: async (url, body) => {
            calls.push([url, body]);
            if (url === '/api/erase') return { port: body.port, work: 'job-' + calls.length };
            if (url === '/api/cancel') return { ...body, cancel_requested: true };
            throw Error(url);
          } };
        frame.update(state);
        window.view = WorkspaceRoutes.mountComponent(CCFirmwareJobs, document.getElementById('document'), state);
        await view.ready;
        window.change = extra => view.update({ ...state, revision: ++state.revision, ...extra });
        window.remaining = () => listeners.size;
      }, { snapshot, catalog });
      const pane = page.getByRole('region', { name: 'Firmware jobs' });
      const button = name => pane.getByRole('button', { name });
      const dialog = page.getByRole('dialog');
      const accept = () => dialog.getByRole('button').last().click();
      const calls = () => page.evaluate(() => calls);
      const send = (data, name = 'erase_progress') => page.evaluate(([name, data]) => send(name, data), [name, data]);
      const fit = async () => assert.deepEqual(await page.evaluate(() => {
        const pane = document.querySelector('.firmware-jobs');
        return [document.documentElement, document.querySelector('main'), pane, ...pane.querySelectorAll('*')]
          .filter(el => el.clientWidth && !(el instanceof HTMLInputElement) && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.className || el.tagName);
      }), []);
      await pane.getByLabel('Firmware Profile').selectOption('Panel');
      await pane.getByLabel('Board / variant').selectOption('display');
      await button(/^Erase Flash/).focus();
      await page.keyboard.press('Enter');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      await page.keyboard.press('Shift+Tab');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'STOP ALL');
      await page.keyboard.press('Escape');
      assert.ok(await button(/^Erase Flash/).evaluate(b => b.matches(':focus-visible')));
      await button(/^Detect CYD panel/).click();
      assert.match(await dialog.innerText(), /overwrites/);
      await dialog.getByText('STOP ALL').click();
      assert.equal(await page.evaluate(() => stops), 1);
      await button(/^Erase Flash/).click();
      await page.evaluate(() => change({}));
      assert.equal(await dialog.count(), 0);
      assert.deepEqual(await calls(), []);
      // The queue belongs to the live panel. This page keeps no list and starts no flash from one.
      for (const name of [/queue/i, /^Up$/, /^Down$/]) assert.equal(await button(name).count(), 0);
      assert.equal(await pane.getByLabel('Flash request').count(), 0);
      const port = pane.getByRole('combobox', { name: 'Port', exact: true });
      const erased = { done: true, success: true, started: true };
      await port.selectOption('USB B');
      await button(/^Erase Flash/).click();
      await accept();
      // Each start names the board it was reviewed for.
      assert.deepEqual(await calls(), [['/api/erase', { port: 'USB B', board: 'board on USB B', confirm: true }]]);
      await send({ port: 'USB B', work: 'job-1', percent: 42, message: 'Erasing' });
      await button('Request safe stop').click();
      await accept();
      assert.deepEqual((await calls())[1], ['/api/cancel', { port: 'USB B', work: 'job-1' }]);
      assert.match(await pane.innerText(), /Stop requested/);
      await send(null, 'disconnect');
      await send(null, 'connect');
      await send({ port: 'USB B', work: 'job-1', ...erased });
      assert.match(await pane.innerText(), /Uncertain write/);
      assert.equal(await pane.getByRole('progressbar').getAttribute('value'), '42');
      await port.selectOption('USB C');
      await button(/^Erase Flash/).click();
      await accept();
      await send({ port: 'USB C', work: 'job-3', percent: 68, message: 'Erasing · 68%' });
      await fit();
      if (process.env.FIRMWARE_JOBS_PROOF) {
        await page.screenshot({ path: process.env.FIRMWARE_JOBS_PROOF });
      }
      await page.setViewportSize({ width: 390, height: 844 });
      await page.evaluate(() => { document.body.dataset.density = 'touch'; document.body.dataset.theme = 'light'; });
      await fit();
      await button(/^Cancel$/).click();
      await fit();
      await page.keyboard.press('Escape');
      assert.ok(await button(/^Retry same build/).isDisabled());
      await send({ port: 'USB C', work: 'job-3', ...erased });
      assert.match(await pane.innerText(), /Erase tool finished/);
      assert.equal((await calls()).length, 3);
      await pane.getByRole('combobox', { name: 'Port', exact: true }).selectOption('USB A');
      for (const name of [/^Erase Flash/, /^Detect CYD panel/, /^Backup/]) {
        if (name.test('Backup')) await pane.getByLabel('Backup label').fill('Before update');
        await button(name).click();
        await accept();
        const [url, body] = (await calls()).at(-1);
        assert.ok(['/api/erase', '/api/board/cyd', '/api/backup'].includes(url), url);
        assert.equal(body.board, 'board on USB A', url);
        if (url === '/api/backup') assert.equal(body.label, 'Before update');
        // A board with a job takes no other start.
        if (url === '/api/erase') {
          assert.ok(await button(/^Detect CYD panel/).isDisabled());
          await send({ port: 'USB A', work: 'job-' + (await calls()).length, ...erased });
        }
      }
      await page.evaluate(() => change({ role: 'viewer' }));
      assert.match(await pane.innerText(), /Access denied/);
      assert.doesNotMatch(await pane.innerText(), /USB C/);
      await page.evaluate(() => view.destroy());
      assert.equal(await page.evaluate(() => remaining()), 0);
    });
});
