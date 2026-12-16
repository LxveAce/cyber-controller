'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const decoders = require(path.join(workspace, 'pages/capture/decoders.js'));
const manifest = require(path.join(workspace, 'pages/capture/decoders.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));

const catalog = {
  pages: ['decoders'], contexts: ['document'], roles: ['operator', 'viewer'], capabilities: ['fixture'],
  handlers: ['decoders.start', 'decoders.records', 'decoders.stop', 'decoders.export', 'decoders.delete']
};
const snapshot = { version: 1, revision: 'offline', commands: manifest.commands, disabled: {} };
const spec = { name: 'rtl_433', options: {
  frequency_hz: { min: 24000000, max: 1766000000, default: 433920000 },
  gain_db: { min: 0, max: 49.6, default: 'auto' }
} };
const job = { id: 'sample-01', decoder: spec.name, receiver_id: 'receiver-a', state: 'ended',
  started_at: 36000, records: 5, dropped: 2, options: { frequency_hz: 433920000, gain_db: 'auto' } };

function fixture() {
  const rows = [
    ['Garden sensor', 'A1', { temperature_C: 18.5 }],
    ['Weather station', 'B4', { humidity_pct: 62 }],
    ['Garden sensor', 'A1', { temperature_C: 19 }],
    [null, null, { pulse_count: 12 }],
    ['Weather station', 'B4', { rain_mm: 0 }]
  ].map(([model, device_id, fields], index) => ({
    seq: index + 1, job_id: job.id, time_utc: job.started_at + index,
    frequency_hz: 433920000, rssi_db: -48 - index, snr_db: 8 - index, model, device_id, fields
  }));
  return { synthetic: true, sdr: {
    state: { available: true, local: true, can_delete: true, owners: { 'receiver-a': null } },
    receivers: { rows: [{ kind: 'rtlsdr', id: 'receiver-a', label: 'Sample receiver A' }] },
    decoders: { rows: [spec] },
    jobs: { rows: [job, { ...job, id: 'sample-02', started_at: 35500, records: null,
      dropped: null, state: 'failed', end_words: 'No stream' }] },
    records: { [job.id]: { rows } }
  } };
}

test('Capture route and fixture-only registry preserve role and confirmation boundaries', () => {
  const route = createRouter(routes, { available: [manifest.slug] }).resolve('/work/capture/decoders');
  assert.equal(route.slug, manifest.page);
  assert.equal(route.stage, 'capture');
  const registry = createRegistry(snapshot, catalog);
  const ctx = { context: 'document', host: 'browser', role: 'operator', capabilities: { fixture: true } };
  assert.equal(registry.commands.length, 5);
  for (const command of registry.commands) {
    assert.equal(registry.reason(command.id, ctx), null);
    assert.match(registry.reason(command.id, { ...ctx, capabilities: {} }), /fixture/);
    assert.equal(!registry.reason(command.id, { ...ctx, role: 'viewer' }),
      ['decoders.records', 'decoders.export'].includes(command.id));
    const risk = { 'decoders.stop': 'STOP', 'decoders.delete': 'ERASES' }[command.id] || 'READ';
    assert.deepEqual(command.dangerClass, [risk]);
    assert.equal(command.confirmation, risk === 'ERASES' ? 'required' : 'none');
  }
});

test('missing streams differ from empty streams and mismatched or repeated records fail closed', () => {
  const row = fixture().sdr.records[job.id].rows[0];
  assert.match(decoders.readStream(job).problem, /No record stream/);
  assert.deepEqual(decoders.readStream(job, { rows: [] }), { rows: [], unknown: 0 });
  for (const rows of [[row, row], [{ ...row, job_id: 'other' }], [{ ...row, seq: -1 }]]) {
    assert.match(decoders.readStream(job, { rows }).problem, /Invalid/);
  }
});

test('unknown frames retain fields and measured zero survives display', () => {
  const stream = fixture().sdr.records[job.id];
  stream.rows[0].snr_db = 0;
  const { rows, unknown } = decoders.readStream(job, stream);
  assert.equal(unknown, 1);
  assert.equal(rows[3].model, 'Unknown frame');
  assert.equal(rows[3].fields, '{"pulse_count":12}');
  assert.equal(rows[0].snr_db, 0);
  assert.equal(stream.rows[3].model, null);
});

test('literal and form use SDR options with explicit auto gain and exact bounds', () => {
  const inputs = { receiver_id: job.receiver_id, decoder: spec.name, frequency_hz: '433920000', gain_db: '' };
  const request = decoders.requestFor(inputs, spec);
  assert.deepEqual(request.options, job.options);
  assert.deepEqual(decoders.parseRequest(JSON.stringify(request)), inputs);
  assert.equal(decoders.requestFor({ ...inputs, gain_db: '0' }, spec).options.gain_db, 0);
  assert.equal(decoders.requestFor({ ...inputs, gain_db: '49.6' }, spec).options.gain_db, 49.6);
  for (const change of [{ frequency_hz: '23999999' }, { frequency_hz: '1766000001' },
    { frequency_hz: '24000000.5' }, { gain_db: '49.7' }, { gain_db: ' ' }, { decoder: 'other' }]) {
    assert.equal(decoders.requestFor({ ...inputs, ...change }, spec), null);
  }
  assert.equal(decoders.parseRequest(JSON.stringify({ ...request, extra: true })), null);
});

test('CSV protects spreadsheet readers while JSONL preserves the original record', () => {
  const row = { ...fixture().sdr.records[job.id].rows[0], model: '=1+1', device_id: 'a,"b"' };
  const csv = decoders.exportText([row], 'csv');
  assert.ok(csv.includes("\"'=1+1\""));
  assert.ok(csv.includes('"a,""b"""'));
  assert.deepEqual(JSON.parse(decoders.exportText([row], 'jsonl')), row);
  assert.throws(() => decoders.exportText([row], 'html'));
});

const proof = process.env.DECODERS_PROOF;
if (proof || process.env.DECODERS_HEADLESS) test('offline shell, keyboard, job review, counts and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  async function exercise(options) {
    return withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
      const parts = ['kit/frame', 'kit/run-bar', 'kit/grid', 'pages/capture/decoders'];
      for (const part of ['kit/tokens', ...parts]) await page.addStyleTag({ content: read(part + '.css') });
      for (const part of ['kit/registry', 'kit/routes', ...parts]) await page.addScriptTag({ content: read(part + '.js') });
      await page.evaluate(async ({ catalog, snapshot, routes, fixture }) => {
        const router = WorkspaceRoutes.createRouter(routes);
        const route = router.resolve('/work/capture/decoders');
        const initial = { documentId: 'preview', revision: 1, role: 'operator', host: 'browser',
          connected: true, session: 'Offline fixture', page: 'Decoders', breadcrumb: 'Capture / Decoders',
          devices: fixture.sdr.receivers.rows };
        const frame = WorkspaceFrame.mount(document);
        frame.update(initial);
        let revision = initial.revision;
        document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
        const nav = document.querySelector('#navigation');
        for (const group of routes.stages) {
          const heading = document.createElement('h3');
          heading.textContent = group.label;
          nav.append(heading);
          if (group.id !== route.stage) continue;
          for (const child of group.pages) {
            const link = document.createElement('a');
            link.textContent = child.label;
            link.href = router.resolve('/work/capture/' + child.slug).href;
            if (child.slug === route.slug) link.setAttribute('aria-current', 'page');
            nav.append(link);
          }
        }
        window.calls = [];
        window.sample = fixture;
        window.view = await router.mountPage(route.slug, CCDecoders, document.querySelector('#document'), {
          ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          capabilities: { fixture: true }, fixture, stopAll() { calls.push('stop-all'); },
          emit(event) {
            if (event.type === 'status' && event.status === 'ready') {
              frame.update({ ...initial, revision: ++revision, document: {
                shown: event.matched, total: event.total, selected: event.selected, dropped: event.dropped
              } });
            }
          },
          simulate(event) {
            calls.push(event.id);
            const starting = event.id === 'decoders.start';
            const job = { ...fixture.sdr.jobs.rows[0], id: 'trial', records: 0, dropped: 0,
              state: starting ? 'running' : 'ended' };
            return { synthetic: true, job, stream: { rows: [] } };
          }
        });
      }, { catalog, snapshot, routes, fixture: fixture() });
      const panel = page.locator('.decoders');
      const button = label => panel.getByRole('button', { name: label, exact: true });
      const press = key => page.keyboard.press(key);
      const overflow = async () => {
        const wide = await page.evaluate(() => [...document.querySelectorAll(
          'html,body,main,#document,.decoders,.dc-job,.dc-line,.dc-actions,.rb-form,.rb-command,.cc-grid,.cg-bar,dialog[open]'
        )].filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className || el.tagName));
        assert.deepEqual(wide, []);
        assert.ok(await page.locator('#stop-all').isVisible());
      };
      assert.match(await panel.innerText(), /Synthetic fixture/);
      assert.match(await panel.innerText(), /Shown 5 · Records 5 · Dropped 2 · Unknown frames 1/);
      assert.ok(await button('Start decoder').isDisabled());
      await panel.getByRole('combobox', { name: 'Receiver', exact: true }).focus();
      await press('ArrowDown');
      for (let i = 0; i < 4; i++) await press('Tab');
      assert.ok(await button('Start decoder').evaluate(el => el.matches(':focus-visible')));
      const literal = panel.getByLabel('Literal request');
      assert.deepEqual(JSON.parse(await literal.inputValue()).options, job.options);
      await overflow();
      const cells = panel.getByRole('gridcell');
      await cells.first().focus();
      await press('ArrowDown');
      assert.match(await panel.innerText(), /Unknown frame · .*pulse_count/);
      await overflow();
      const png = await page.screenshot();
      await page.evaluate(() => {
        window.exportsSeen = [];
        document.addEventListener('click', event => {
          if (event.target.matches('a[download]')) {
            event.preventDefault();
            exportsSeen.push(event.target.download);
          }
        });
      });
      await button('CSV').first().press('Enter');
      await button('JSONL').first().press('Space');
      assert.deepEqual(await page.evaluate(() => exportsSeen), ['synthetic-records.csv', 'synthetic-records.jsonl']);
      await button('Records').last().press('Enter');
      assert.match(await panel.innerText(), /No record stream/);
      assert.match(await panel.innerText(), /Shown Unknown · Records Unknown · Dropped Unknown · Unknown frames Unknown/);
      assert.equal(await cells.count(), 0);
      assert.ok(await button('CSV').last().isDisabled());
      await button('Records').first().press('Space');
      const remove = panel.locator('.dc-jobs').getByRole('button', { name: 'Delete · ERASES' }).first();
      await remove.press('Enter');
      const dialog = panel.getByRole('dialog', { name: 'Delete rtl_433 job sample-01?' });
      assert.ok(await dialog.isVisible());
      assert.ok(await button('Cancel').evaluate(el => el === document.activeElement));
      await overflow();
      await press('Escape');
      await dialog.waitFor({ state: 'hidden' });
      assert.ok(await remove.evaluate(el => el === document.activeElement));
      await remove.press('Space');
      await dialog.getByRole('button', { name: 'Delete · ERASES' }).press('Enter');
      assert.match(await panel.innerText(), /saved records kept/);
      assert.equal(await button('Records').count(), 2);
      await button('Start decoder').press('Enter');
      assert.match(await panel.innerText(), /No records yet/);
      await panel.locator('.rb-command').getByRole('button', { name: 'Stop', exact: true }).press('Enter');
      assert.match(await panel.innerText(), /interrupted/);
      assert.deepEqual(await page.evaluate(() => calls), ['decoders.start', 'decoders.stop']);
      await remove.press('Enter');
      const update = (revision, changes = {}) => page.evaluate(({ revision, changes }) =>
        view.update({ documentId: 'preview', revision, fixture: sample, ...changes }), { revision, changes });
      await update(2, { role: 'viewer' });
      assert.equal(await panel.locator('dialog[open]').count(), 0);
      assert.equal(await button('Delete · ERASES').count(), 0);
      assert.equal(await button('Start decoder').count(), 0);
      await update(1, { role: 'operator' });
      assert.match(await panel.innerText(), /Read only/);
      await update(3, { role: 'operator', connected: false });
      assert.match(await panel.innerText(), /Stale snapshot/);
      assert.equal(await button('Delete · ERASES').count(), 0);
      await update(4, { connected: true, fixture: { ...fixture(), synthetic: false } });
      assert.match(await panel.innerText(), /Load a synthetic fixture/);
      const busy = fixture();
      busy.sdr.state.owners[job.receiver_id] = job.id;
      await update(5, { fixture: { ...busy, receiver_id: job.receiver_id } });
      assert.match(await panel.innerText(), /Receiver in use by sample-01/);
      assert.ok(await button('Start decoder').isDisabled());
      assert.equal(await panel.locator('.dc-job').first().getByRole('button', { name: /Delete/ }).count(), 0);
      const remote = fixture();
      remote.sdr.state.local = remote.sdr.state.can_delete = false;
      await update(6, { fixture: remote });
      assert.match(await panel.innerText(), /Start at this computer only/);
      assert.equal(await button('Delete · ERASES').count(), 0);
      await update(7, { denied: true });
      assert.doesNotMatch(await panel.innerText(), /sample-01/);
      await page.evaluate(() => view.destroy());
      assert.equal(await panel.count(), 0);
      return png;
    });
  }
  await exercise({ viewport: { width: 512, height: 384 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const png = await exercise({ viewport: { width: 1440, height: 900 } });
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
