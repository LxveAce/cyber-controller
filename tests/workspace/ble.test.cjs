'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const ble = require(path.join(workspace, 'pages/scan/ble.js'));
const manifest = JSON.parse(read('pages/scan/ble.json'));
const routes = JSON.parse(read('kit/routes.json'));
const registry = ble.createRegistry(manifest);
const now = Date.parse('2025-01-02T12:00:00Z') / 1000;
const status = { available: true, storage: 'memory', requested_mode: 'memory', effective_mode: 'memory',
  run_id: 'example', full: true, kept: 4096, limit: 4096, counters: { full_rejected: 3 } };
const row = seq => ({ seq, label: 'Report ' + seq, rssi: seq === 12 ? null : -54,
  kind: 'ble_observation', source: { port: 'Reader A', firmware: 'Demo' },
  observed_at: new Date((now - 86400 + seq) * 1000).toISOString(), addressable: false });
const history = { status, rows: [row(12), row(13)], has_more: true, earliest_seq: 12, cursor: 'old' };

test('Scan / BLE registers preview commands with typed requests and review boundaries', () => {
  const router = require(path.join(workspace, 'kit/routes.js')).createRouter(routes);
  assert.equal(router.resolve('/work/scan/ble').slug, manifest.slug);
  assert.equal(router.resolve('/reform#hunt').slug, manifest.slug);
  const access = { role: 'operator', context: 'ble', host: 'browser', revision: 3,
    documentId: 'doc', capabilities: { fixture: true, local: true } };
  for (const item of registry.commands) {
    assert.equal(item.page, 'ble');
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, capabilities: { local: true } }));
    assert.ok(registry.reason(item.id, { ...access, role: 'guest' }));
    if (item.dangerClass[0] !== 'READ') assert.ok(registry.reason(item.id, { ...access, role: 'viewer' }));
  }
  for (const id of ['ble.storage', 'ble.segment']) {
    assert.ok(registry.reason(id, { ...access, capabilities: { fixture: true } }));
  }
  const event = { id: 'ble.remove', revision: 3, documentId: 'doc', registryRevision: registry.revision,
    request: { observation_id: 'r' } };
  assert.deepEqual(registry.resolve(event, access).dangerClass, ['ERASES']);
  assert.throws(() => registry.resolve({ ...event, revision: 1 }, access), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: {} }, access), /request/);
  assert.deepEqual(registry.commands.filter(c => c.confirmation === 'required').map(c => c.id),
    ['ble.start', 'ble.remove', 'ble.clearReports', 'ble.clearHistory', 'ble.storage', 'ble.segment']);
});

test('missing signal stays unknown, measured zero survives and aged devices cannot win', () => {
  const snapshot = { now, rows: [{ addr: 'a', rssi: null, last_seen: now },
    { addr: 'b', rssi: -12, last_seen: now - 31 }], series: { a: [[now, null]], b: [[now, NaN]] } };
  const { stats, traces, rows } = ble.analyze(snapshot);
  assert.equal(rows[0].rssi, null);
  assert.equal(stats.Strongest, 'Unknown');
  assert.equal(stats.Present, 1);
  assert.equal(traces.length, 0);
  snapshot.rows[0].rssi = 0;
  snapshot.series.a = [[now - 61, -45], [now, 0]];
  assert.equal(ble.analyze(snapshot).stats.Strongest, '0 dBm');
  assert.deepEqual(ble.analyze(snapshot).traces[0].points, [[now, 0]]);
  assert.equal(ble.analyze(snapshot, now).traces.length, 0);
  snapshot.series.a = [[now - 61, -45]];
  assert.equal(ble.analyze(snapshot).traces.length, 0);
});

test('aged history, a full journal, view trimming and expired cursors remain distinct', () => {
  const first = ble.historyPage(history);
  assert.match(first.message, /Oldest retained report #12/);
  assert.match(first.message, /Reports refused.*storage full/);
  assert.equal(first.status.kept, first.status.limit);
  const more = { ...history, rows: Array.from({ length: 256 }, (_, i) => row(i + 14)) };
  const recent = ble.historyPage(more, first);
  assert.equal(recent.rows[0].seq, 14);
  assert.match(recent.message, /256 loaded/);
  assert.equal(first.rows.length, 2);
  const changed = ble.historyPage({ ...history, status: { ...status, run_id: 'next' } }, recent);
  assert.match(changed.message, /Session changed/);
  assert.deepEqual(changed.rows, []);
  for (const error of ['expired', 'denied', 'unavailable']) {
    assert.deepEqual(ble.historyPage({ error }, recent).rows, []);
  }
  assert.match(ble.historyPage({ status: { effective_mode: 'disabled' } }).message, /off/);
});

function fixture() {
  const names = ['Bench sensor', 'Desk clock', 'Sample tag', 'Thermometer', 'Hall light', 'Meter', '', 'Beacon'];
  const rows = names.map((name, i) => ({
    name, addr: '02:00:00:00:00:0' + i, vendor: i % 2 ? 'Example' : 'Demo',
    last_seen: now - [0, 1, 3, 5, 9, 12, 41, 2][i], tracker: i === 2,
    hits: 35 - i * 4, rssi: i === 7 ? null : -36 - i * 7
  }));
  const series = Object.fromEntries(rows.slice(0, 3).map((device, i) => [device.addr,
    Array.from({ length: 21 }, (_, j) => [device.last_seen - (20 - j) * 3,
      device.rssi + Math.round(Math.sin(j * (i + 1)) * 9)])]));
  const analyzer = { now, rows, series };
  return { synthetic: true, now, analyzer, devices: ['Reader A'],
    replay: { 'Reader A': { lines: ['Synthetic replay started\n'], analyzer } },
    history, storage: { status, segments: [] }, pages: {
      old: { ...history, cursor: 'end', rows: [row(14)], has_more: false }
    }, reports: { available: true, dropped: 2, observations: [1, 2].map(n => ({
      observation_id: 'item' + n, label: '<b>Label</b>', device_source: 'Reader A', rssi: n === 2 ? 0 : null,
      format: 'list', reported_index: n, observed_at: row(n).observed_at, connection_epoch: 1, scan_epoch: 2
    })) } };
}

test('offline shell, keyboard, consent, data isolation and overflow', async t => {
  let chromium;
  try { ({ chromium } = require('playwright-core')); }
  catch (error) {
    if (process.env.BLE_PROOF || error.code !== 'MODULE_NOT_FOUND') throw error;
    return t.skip('Headless proof requires playwright-core.');
  }
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const png = await withOfflinePage(browser, { viewport: { width: 1366, height: 868 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/frame', 'kit/tokens', 'kit/grid', 'kit/run-bar', 'pages/scan/ble']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/frame', 'kit/routes', 'kit/grid', 'kit/query', 'kit/run-bar', 'pages/scan/ble']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ routes, manifest, fixture }) => {
        fixture.post = (path, request, rows) => {
          if (path !== '/api/work/query') throw Error('Unexpected request');
          const { revision, requestRevision, expression, sort, cursor, limit } = request;
          const samples = new Map([['', rows], ['name == "missing"', []],
            ['name == "Meter"', rows.filter(r => r.name === 'Meter')]]);
          if (!samples.has(expression)) return { revision, requestRevision, valid: false,
            diagnostic: { start: 0, end: 1, message: 'Unsupported fixture expression' } };
          const result = [...samples.get(expression)];
          if (sort.length) {
            const { id, direction } = sort[0];
            result.sort((a, b) => {
              if (a[id] == null || b[id] == null) return Number(a[id] == null) - Number(b[id] == null);
              const delta = typeof a[id] === 'number' ? a[id] - b[id] : a[id].localeCompare(b[id]);
              return direction === 'asc' ? delta : -delta;
            });
          }
          return { revision, requestRevision, valid: true, matched: result.length, total: rows.length,
            page: result.slice(cursor, cursor + limit), nextCursor: null };
        };
        const initial = { documentId: 'preview', revision: 1, page: 'BLE', host: 'browser',
          session: 'Synthetic fixture', breadcrumb: 'Scan / BLE', connected: false,
          devices: [{ id: 'sample', label: 'Reader A' }], document: { shown: 8, total: 8, selected: 0 } };
        const frame = WorkspaceFrame.mount(document, { initial, fetch: async () => ({ status: 503,
          json: async () => ({ error: 'Offline' }) }) });
        const stage = document.querySelector('.stage');
        stage.hidden = true;
        const router = WorkspaceRoutes.createRouter(routes);
        window.sample = fixture;
        window.view = await router.mountPage('ble', CCBle, document.querySelector('#document'), {
          ...initial, role: 'operator', capabilities: { local: true }, fixture, requestStop: frame.requestStop,
          registry: CCBle.createRegistry(manifest)
        });
      }, { routes, manifest, fixture: fixture() });
      const root = page.locator('#document');
      const by = (role, name) => root.getByRole(role, { name, exact: true });
      const btn = name => by('button', name);
      const key = k => page.keyboard.press(k);
      const text = () => root.innerText();
      const cells = root.getByRole('gridcell');
      const fit = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, main, #document, .ble-page, .ble-line, .ble-trace, .cg-bar, .cg-status, .run-bar')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.className || el.tagName)), []);
      await cells.first().waitFor();
      assert.match(await text(), /Strongest\s+-36 dBm/);
      assert.match(await text(), /Unknown/);
      assert.equal(await root.locator('.ble-trace path').count(), 3);
      await fit();
      await cells.first().focus();
      const proof = await page.screenshot();
      await key('ArrowDown');
      assert.equal(await page.evaluate(() => document.activeElement.parentElement.getAttribute('aria-rowindex')), '3');
      assert.ok(await page.evaluate(() => document.activeElement.matches(':focus-visible')));
      await key('/');
      const filter = root.getByLabel('Display filter');
      assert.ok(await filter.evaluate(el => el === document.activeElement));
      await filter.fill('name == "missing"');
      await key('Enter');
      assert.match(await text(), /No matches/);
      await filter.fill('bad');
      await key('Enter');
      assert.match(await text(), /Invalid filter.*missing/);
      await key('Escape');
      assert.equal(await filter.inputValue(), 'name == "missing"');
      await btn('Clear filter').click();
      await btn('Select visible').click();
      await btn('Actions').click();
      await btn('Create local device drafts').click();
      assert.match(await text(), /Reader A \(8\)/);
      await btn('Pause plot').click();
      await btn('Clear plot').click();
      assert.equal(await root.locator('.ble-trace').count(), 0);
      await btn('Resume plot').click();
      await by('tab', 'BLE Analyzer').focus();
      await key('F5');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      await btn('Start · TX').click();
      assert.match(await text(), /Synthetic replay started/);
      await root.getByLabel('Literal request').focus();
      await key('Shift+F5');
      assert.match(await text(), /interrupted/i);
      await root.locator('summary').click();
      await by('tab', 'BLE Analyzer').focus();
      await key('ArrowRight');
      assert.match(await text(), /2 reports · 2 dropped/);
      assert.equal(await root.locator('b').count(), 0);
      assert.equal(await cells.first().textContent(), '<b>Label</b>');
      await cells.first().click();
      await btn('Remove · ERASES').click();
      await key('Escape');
      assert.match(await text(), /2 reports · 2 dropped/);
      await btn('Remove · ERASES').click();
      await page.locator('dialog[open] .ws-danger').click();
      assert.match(await text(), /1 report · 2 dropped/);
      await by('tab', 'BLE scan reports').focus();
      await key('ArrowRight');
      assert.match(await text(), /Memory history is full/);
      assert.match(await text(), /Oldest retained report #12/);
      assert.match(await text(), /86388/);
      await btn('Load more (newer)').click();
      assert.match(await text(), /3 reports loaded/);
      await btn('Check for newer').click();
      assert.match(await text(), /Caught up/);
      await root.getByLabel('History storage').selectOption('persistent');
      assert.ok(await btn('Save storage choice · WRITES').isDisabled());
      await root.getByRole('checkbox').check();
      await btn('Save storage choice · WRITES').click();
      await page.locator('dialog[open] .ws-danger').click();
      assert.match(await text(), /Persistent disk takes effect after restart/);
      await btn('Clear session history · ERASES').click();
      await key('Control+Shift+F12');
      assert.equal(await page.locator('dialog[open]').count(), 0);
      assert.match(await text(), /3 reports loaded/);
      await btn('Clear session history · ERASES').click();
      await page.locator('dialog[open] .ws-danger').click();
      assert.match(await text(), /No session history loaded/);
      await by('tab', 'BLE scan reports').click();
      assert.match(await text(), /1 report · 2 dropped/);
      await page.evaluate(() => {
        const status = { ...sample.history.status, storage: 'persistent', effective_mode: 'persistent' };
        view.update({ documentId: 'preview', revision: 2, fixture: { ...sample, history: { ...sample.history, status },
          storage: { status, segments: [{ name: 'demo-1', active: false }, { name: 'demo-2', active: true }] } } });
      });
      await by('tab', 'BLE session history').click();
      assert.match(await text(), /Disk history is full/);
      assert.ok(await btn('Clear session history · ERASES').isDisabled());
      assert.ok(await btn('Delete segment · ERASES').last().isDisabled());
      await btn('Delete segment · ERASES').first().click();
      assert.match(await page.locator('dialog[open]').innerText(), /demo-1/);
      await page.locator('dialog[open] .ws-danger').click();
      assert.equal(await btn('Delete segment · ERASES').count(), 1);
      assert.ok(await btn('Delete segment · ERASES').isDisabled());
      await by('tab', 'BLE scan reports').click();
      await btn('Clear scan reports · ERASES').click();
      await page.evaluate(() => view.update({ documentId: 'preview', revision: 3, role: 'viewer' }));
      assert.equal(await page.locator('dialog[open]').count(), 0);
      await by('tab', 'BLE session history').click();
      assert.ok(await btn('Delete segment · ERASES').first().isDisabled());
      for (const width of [980, 640, 420]) {
        await page.setViewportSize({ width, height: 720 });
        for (const tab of ['BLE session history', 'BLE scan reports', 'BLE Analyzer']) {
          await by('tab', tab).click();
          await fit();
        }
      }
      await page.evaluate(() => view.update({ documentId: 'preview', revision: 4, role: 'operator',
        fixture: { ...sample, pages: { old: { reason: 'cursor_expired' } },
          errors: { clearReports: 'Removal unconfirmed.' } } }));
      await by('tab', 'BLE session history').click();
      await btn('Load more (newer)').click();
      assert.match(await text(), /History expired/);
      assert.equal(await cells.count(), 0);
      await by('tab', 'BLE scan reports').click();
      await btn('Clear scan reports · ERASES').click();
      await page.locator('dialog[open] .ws-danger').click();
      assert.match(await text(), /Removal unconfirmed/);
      assert.match(await text(), /2 reports · 2 dropped/);
      await page.evaluate(() => {
        view.update({ documentId: 'preview', revision: 5, status: 'denied' });
        view.update({ documentId: 'preview', revision: 2, status: 'ready', fixture: sample });
      });
      assert.match(await text(), /Access denied/);
      assert.equal(await cells.count(), 0);
      await page.evaluate(() => view.update({ documentId: 'preview', revision: 6, status: 'ready',
        fixture: { ...sample, synthetic: false } }));
      assert.match(await text(), /marked synthetic fixture/);
      await page.evaluate(() => view.destroy());
      assert.equal(await text(), '');
      return proof;
    });
  if (process.env.BLE_PROOF) fs.writeFileSync(process.env.BLE_PROOF, png);
});
