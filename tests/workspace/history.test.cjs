'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const base = 'pages/reports/history';
const history = require(path.join(workspace, base + '.js'));
const manifest = require(path.join(workspace, base + '.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const catalog = { pages: ['history'], roles: ['operator', 'viewer'], contexts: ['document'],
  handlers: manifest.commands.map(c => c.id), capabilities: ['fixture', 'localOnly', 'madeHere'] };
const snapshot = { version: 1, revision: 'demo-1', commands: manifest.commands, disabled: {} };
const capabilities = { fixture: true, localOnly: true, madeHere: true };

function sample() {
  const at = 1704196800;
  const actions = Array.from({ length: 12 }, (_, i) => ({
    sequence: i + 3, at: at + i, target: 'Sample ' + (i + 1), action: 'Read status',
    port: 'Demo A', command: 'private-line', detail: 'private-detail',
    status: ['sent', 'unknown', 'partial', 'success', 'failed', 'skipped', 'held'][i % 7],
  }));
  const records = [
    ['target.added', 'Orchard'], ['target.updated', 'Orchard'], ['target.added', 'Birch'],
    ['route.refused', 'Review required'], ['target.removed', 'Orchard'],
    ['target.updated', 'Birch'], ['target.added', 'Willow'], ['target.updated', 'Willow'],
    ['route.fired', 'Sample notification'], ['target.updated', 'Birch'],
    ['route.uncertain', 'No response from Demo A'], ['target.added', 'Cedar'],
  ].map(([topic, words], i) => ({ sequence: i + 5, at: at + i * 60, topic, words }));
  const chain = { whole: false, first_bad: 1, records: 3, unread: 0, unchecked: 0 };
  const entries = ['app_start', 'device_connect', 'board_read'].map((action, i) =>
    ({ action, at: new Date((at + i) * 1000).toISOString() }));
  return {
    synthetic: true, sessionId: 'demo', accessProved: true, chain,
    eventLog: { kept: true, latest: 16, records,
      targets: { limit: 1000, dropped: 3, gap: true }, rules: { limit: 200, dropped: 1, gap: true },
      actions: { latest: 14, limit: 200, dropped: 2, records: actions } },
    stream: { latest: 16, records, dropped: 0 },
    activityLog: { kept: true, storage: 'disk', bytes: 600, limit_bytes: 4096, unread: 0,
      words: { app_start: 'App started', device_connect: 'Demo A connected', board_read: 'Status read' },
      records: entries.slice().reverse().map(r => ({ ...r, details: { command: 'private-command' } })),
      files: [{ name: 'older.log', bytes: 400, first: 'record-1' }, { name: 'active.log', bytes: 200 }],
      path: 'private-path', older_records: true },
    export: { chain, records: entries, omitted: 0, full: false, not_written: null },
    sessionActivity: { schema: 'cc.session-activity.v1', state: 'available', scope: 'runtime',
      observations: 'writer_returns_only', totals: { recorded: 1, evicted: 0, dropped: 2, saturated: false },
      records: [{ sequence: 1, outcome: 'returned', source: 'http_broadcast' }] },
    applicationLogs: { files: [{ name: 'app-old.log', current: false, size: 64 },
      { name: 'app.log', current: true, size: 12 }] },
    results: { clear: 'cleared_in_part' },
  };
}

test('Reports owns History and every command requires the fixture registry', () => {
  const reports = routes.stages.find(group => group.id === 'reports');
  assert.equal(reports.pages.find(p => p.slug === manifest.slug).label, 'History');
  const registry = createRegistry(snapshot, catalog);
  const state = { context: 'document', host: 'browser', role: 'operator', capabilities };
  assert.equal(registry.commands.length, 25);
  for (const command of registry.commands) {
    assert.equal(command.id, command.handler);
    assert.equal(command.page, 'history');
    assert.equal(registry.reason(command.id, state), null);
    assert.ok(registry.reason(command.id, { ...state, capabilities: {} }));
    assert.equal(!registry.reason(command.id, { ...state, role: 'viewer' }), command.confirmation === 'none');
  }
  for (const key of ['clear', 'delete']) {
    assert.deepEqual(registry.commands.find(c => c.id === 'history.' + key).dangerClass, ['ERASES', 'ADMIN']);
    for (const missing of ['madeHere', 'localOnly']) assert.ok(registry.reason('history.' + key,
      { ...state, capabilities: { ...capabilities, [missing]: false } }));
  }
  assert.deepEqual(registry.commands.find(c => c.id === 'history.remove').dangerClass, ['ERASES']);
  assert.deepEqual(registry.commands.find(c => c.id === 'history.download').dangerClass, ['SHARES']);
});

test('hidden rows stay retained across pages, arrivals, drops and a sequence reset', () => {
  const log = sample().eventLog;
  const original = structuredClone(log);
  assert.equal(history.pageOf(log).rows[0].sequence, 16);
  assert.deepEqual(history.pageOf(log, 0, 10).rows.map(r => r.sequence), [6, 5]);
  const hidden = history.pageOf(log, log.latest);
  assert.equal(hidden.hidden, 12);
  assert.equal(hidden.total, 0);
  const changed = { latest: 17, records: [...log.records.slice(2), { sequence: 17 }] };
  const next = history.pageOf(changed, hidden.through);
  assert.deepEqual([next.retained, next.hidden, next.total], [11, 10, 1]);
  assert.equal(next.rows[0].sequence, 17);
  assert.equal(history.pageOf({ latest: 1, records: [{ sequence: 1 }] }, hidden.through).through, 0);
  assert.equal(history.pageOf({ kept: false }), null);
  assert.deepEqual(log, original);
});

test('action rows preserve distinct results and omit command text', () => {
  const rows = sample().eventLog.actions.records.map(r => history.displayRow(r, true));
  assert.deepEqual(rows.slice(0, 7).map(r => r.status),
    ['sent', 'unknown', 'partial', 'success', 'failed', 'skipped', 'held']);
  assert.equal(history.displayRow({ status: 'invalid' }, true).status, 'unknown');
  assert.doesNotMatch(JSON.stringify(rows), /private-/);
  assert.match(history.displayRow({ topic: 'target.cleared', count: 0, rssi: 0 }, false).event,
    /0 removed.*0 dBm/);
});

test('chain failures count from the oldest and partial evidence cannot show a pass', () => {
  const failed = sample().chain;
  assert.match(history.chainStatus(failed).text, /failed at record 2 of 3.*oldest/);
  const intact = { ...failed, whole: true, first_bad: -1 };
  assert.match(history.chainStatus(intact).text, /intact.*rewritten/);
  for (const data of [null, {}, { ...failed, first_bad: 3 }, { ...intact, records: 0 },
    { ...intact, unread: 1, unchecked: 1 }, { ...intact, unchecked: undefined }]) {
    assert.equal(history.chainStatus(data).tone, 'ws-warning');
  }
});

test('redacted review keeps the original verdict and excludes arbitrary fields', () => {
  const data = sample().export;
  data.records[0].details = 'private-text';
  data.records[1].records = 0;
  data.chain.path = 'private-path';
  const safe = history.redactedExport(data);
  assert.equal(safe.chain.whole, false);
  assert.equal(safe.records[1].records, 0);
  assert.doesNotMatch(JSON.stringify(safe), /private-/);
  assert.equal(history.redactedExport({ ...data, omitted: 1 }), null);
  for (const change of [{ action: 'private-other' }, { at: 'private-date' }, { repeats: -1 }]) {
    const broken = structuredClone(data);
    Object.assign(broken.records[0], change);
    assert.equal(history.redactedExport(broken), null);
  }
});

test('session counts cover returned writes only', () => {
  const data = sample().sessionActivity;
  assert.match(history.sessionSummary(data), /2 dropped.*Broadcast writes 1/);
  data.records[0].outcome = 'confirmed';
  assert.match(history.sessionSummary(data), /unavailable/);
});

if (process.env.HISTORY_PROOF) {
  test('offline shell exercises keyboard, retention, reviews, access and overflow', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
    const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 },
      locale: 'en-US', timezoneId: 'UTC' }, { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', base]) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', base]) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ catalog, snapshot, capabilities, fixture, routes }) => {
        const start = { documentId: 'sample', revision: 1, host: 'browser', role: 'operator',
          session: 'Offline replay', connected: false, page: 'History',
          breadcrumb: 'Reports / History', devices: [], document: {
            total: fixture.eventLog.records.length + fixture.eventLog.actions.records.length,
            dropped: fixture.eventLog.actions.dropped + fixture.eventLog.targets.dropped + fixture.eventLog.rules.dropped,
          } };
        const frame = WorkspaceFrame.mount(document, {
          initial: start,
          fetch: async () => ({ status: 503, json: async () => ({ error: 'Offline' }) }),
        });
        document.querySelector('.stage').hidden = true;
        const heading = document.createElement('div');
        heading.className = 'stage';
        heading.textContent = 'Reports';
        document.querySelector('#page-name').before(heading);
        window.events = [];
        window.queries = [];
        window.view = await WorkspaceRoutes.createRouter(routes).mountPage('history', CCHistory,
          document.querySelector('#document'), {
            ...start, fixture, capabilities, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            requestStop: frame.requestStop,
            emit(event) { events.push(event); },
            queryFixture(url, query, rows) {
              if (url !== '/api/work/query') throw Error('Unexpected query');
              queries.push({ query, rows });
              if (query.expression) return { revision: query.revision, requestRevision: query.requestRevision,
                valid: false, diagnostic: { start: 0, end: query.expression.length } };
              return { revision: query.revision, requestRevision: query.requestRevision,
                valid: true, page: rows, total: rows.length, matched: rows.length, nextCursor: null };
            },
          });
      }, { catalog, snapshot, capabilities, fixture: sample(), routes });

      const area = page.locator('.report-history');
      const button = (name, scope = area) => scope.getByRole('button', { name, exact: true });
      const tab = name => area.getByRole('tab', { name, exact: true });
      const dialog = area.getByRole('dialog');
      const key = name => page.keyboard.press(name);
      const focused = el => el.evaluate(node => node === document.activeElement);
      const fits = async () => assert.deepEqual(await area.evaluate(el =>
        [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')]
          .filter(n => n.clientWidth && !n.closest('.cg-viewport') && n.scrollWidth > n.clientWidth)
          .map(n => [n.className || n.tagName, n.scrollWidth, n.clientWidth])), []);
      let revision = 1;
      const update = (fixture, role = 'operator') => page.evaluate(next => view.update(next),
        { documentId: 'sample', revision: ++revision, fixture, role });
      const actions = area.getByRole('region', { name: 'Action history', exact: true }).first();
      const grid = area.getByRole('grid', { name: 'Action history' });
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      assert.equal(await page.locator('#breadcrumb').innerText(), 'Reports / History');
      assert.equal(await page.locator('#page-name').innerText(), 'History');
      await grid.locator('[role=gridcell][tabindex="0"]').focus();
      await key('ArrowRight');
      await key('ArrowRight');
      await key('Space');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Read status');
      await key('ArrowDown');
      await key('/');
      assert.equal(await focused(area.getByLabel('Filter Action history')), true);
      await page.keyboard.type('bad');
      await key('Enter');
      assert.match(await actions.innerText(), /Invalid filter.*Showing all rows/);
      await key('Escape');
      assert.equal(await area.getByLabel('Filter Action history').inputValue(), '');
      await button('Clear', actions).click();
      await button('Older', actions).click();
      assert.match(await actions.innerText(), /11–12 of 12/);
      await button('Newer', actions).click();
      await button('Clear actions').focus();
      await key('Enter');
      assert.equal(await focused(button('Show retained')), true);
      await button('Refresh').click();
      assert.match(await actions.innerText(), /12 retained · 12 hidden · 2 dropped/);
      assert.equal(await grid.count(), 0);
      await button('Check the chain').focus();
      await key('Enter');
      assert.match(await area.innerText(), /Chain check failed at record 2 of 3/);
      assert.match(await area.innerText(), /Rule outcome uncertain/);
      assert.equal(await area.locator('.cg-body [role=row]').count(), 10);
      await fits();
      const proof = await page.screenshot();
      const newer = sample();
      newer.eventLog.actions.records.push({ sequence: 15, action: '<b>New entry</b>', status: 'sent' });
      newer.eventLog.actions.latest = 15;
      await update(newer);
      assert.match(await actions.innerText(), /13 retained · 12 hidden.*<b>New entry<\/b>/s);
      assert.equal(await actions.locator('b').count(), 0);
      await button('Show retained').click();
      assert.match(await actions.innerText(), /13 retained · 0 hidden/);
      await button('Clear events').click();
      assert.match(await area.innerText(), /12 retained · 12 hidden · 4 dropped/);
      await tab('History').focus();
      await key('ArrowRight');
      assert.equal(await focused(tab('Stream')), true);
      await button('Clear live events').click();
      assert.match(await area.innerText(), /12 retained · 12 hidden/);
      await key('Tab');
      await tab('Stream').focus();
      await key('ArrowRight');
      assert.equal(await focused(tab('Activity Log')), true);
      await button('Read session activity').click();
      assert.match(await area.innerText(), /Broadcast writes 1/);
      await button('Review export').click();
      await button('Download JSON · SHARES').click();
      assert.equal(await focused(button('Cancel export', dialog)), true);
      await key('Escape');
      assert.equal(await focused(button('Download JSON · SHARES')), true);
      await key('Enter');
      await button('Download JSON · SHARES', dialog).click();
      const exported = await page.evaluate(() => events.find(event => event.id === 'history.download'));
      assert.equal(exported.synthetic, true);
      assert.equal(exported.redacted.chain.first_bad, 1);
      await button('Cancel export').click();
      const clear = button('Clear the log… · ERASES · ADMIN');
      await clear.click();
      assert.equal(await focused(button('Keep it')), true);
      assert.equal(await dialog.locator('input[type=password]').isDisabled(), true);
      await button('Clear the log · ERASES · ADMIN').click();
      assert.match(await area.innerText(), /Partial clear/);
      const older = button('Delete older file… · ERASES · ADMIN');
      await older.click();
      assert.match(await dialog.innerText(), /older.log/);
      await update(sample());
      assert.equal(await dialog.count(), 0);
      await older.click();
      await page.evaluate(() => document.dispatchEvent(new CustomEvent('deviceChanged')));
      assert.equal(await dialog.count(), 0);
      await update({ ...sample(), accessProved: false });
      await older.click();
      assert.equal(await button('Delete this older file · ERASES · ADMIN').isDisabled(), true);
      await key('Escape');
      await update(sample(), 'viewer');
      assert.equal(await clear.isDisabled(), true);
      assert.equal(await older.isDisabled(), true);
      await update(sample());
      await tab('Application Logs').click();
      const remove = button('Remove · ERASES');
      assert.equal(await remove.count(), 1);
      await remove.click();
      assert.match(await dialog.innerText(), /app-old.log/);
      await button('Keep file').click();
      assert.deepEqual(await page.evaluate(() => events.filter(e => e.type === 'simulation').map(e => e.id)),
        ['history.download', 'history.clear']);
      assert.doesNotMatch(await page.evaluate(() => JSON.stringify(queries) + document.body.innerHTML), /private-/);
      await page.setViewportSize({ width: 512, height: 480 });
      await fits();
      await tab('History').click();
      await fits();
      await tab('Activity Log').click();
      await clear.click();
      await fits();
      await key('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      await update({ synthetic: true, status: 'denied' });
      assert.match(await area.innerText(), /Access denied/);
      await page.evaluate(fixture => view.update({ documentId: 'sample', revision: 1, fixture }), sample());
      assert.doesNotMatch(await area.innerText(), /older.log/);
      await update({ ...sample(), synthetic: false });
      assert.match(await area.innerText(), /marked synthetic session/);
      await page.evaluate(() => view.destroy());
      assert.equal(await area.count(), 0);
      return proof;
    });
    fs.writeFileSync(process.env.HISTORY_PROOF, png);
  });
}
