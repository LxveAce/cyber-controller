'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.resolve(__dirname, '../../src/ui/web/workspace');
const manifest = require(path.join(dir, 'pages/scan/target-actions.json'));
const actions = require(path.join(dir, 'pages/scan/target-actions.js'));
const { createRegistry } = require(path.join(dir, 'kit/registry.js'));
const routes = require(path.join(dir, 'kit/routes.json'));

const catalog = { pages: ['targets'], roles: ['operator', 'viewer'], contexts: ['document'],
  handlers: manifest.commands.map(c => c.id), capabilities: ['fixture'] };
const snapshot = { version: 1, revision: 'sample', commands: manifest.commands, disabled: {} };
const mac = '02:00:00:00:00:01';
const key = 'ap:' + mac;
const port = 'Demo A';
const firmware = 'Sample 1';
function sample() {
  const action = { name: 'Sample signal', description: 'Simulate a transmission.',
    category: 'Test', danger: 'lab-only', uses_index: true, needs_argument: false,
    label: 'Review the sample row.', doubt: 'Incomplete sample scan.', check: 'Sample identity check',
    names: [{ row: 0, name: 'Orchard' }], lines: ['Sample first line', 'Sample second line'] };
  return {
    synthetic: true, dropped: 0,
    targets: [
      { mac, ssid: 'Orchard', target_type: 'ap', device_source: port, extra: { index: 0 },
        rssi: -47, channel: 6, vendor: 'Sample', last_seen: '12:30:12', age: 4 },
      { mac, ssid: '<b>Sample</b>', target_type: 'ble', device_source: 'Demo B',
        rssi: 0, channel: 37, last_seen: '12:29:02', age: 74 },
    ],
    channels: { recommend_24: 1, recommend_24_load: 0, per_channel: { 6: 1 } },
    freshness: { fresh: 1, recent: 0, stale: 1, newest_age_sec: 4, oldest_age_sec: 74 },
    offers: [{ target: key, boards: [{ port, firmware, actions: [action] }] },
      { target: 'ble:' + mac, boards: [], none: 'No actions for this target.' }],
    boardRows: [{ port, firmware, row: 0, mac }],
  };
}

test('Actions is a Targets pane with fixture-only classified commands', () => {
  assert.equal(routes.stages.flatMap(s => s.pages).find(p => p.slug === 'targets').panes.actions,
    manifest.slug);
  const registry = createRegistry(snapshot, catalog);
  const access = { context: 'document', role: 'operator', host: 'browser', capabilities: { fixture: true } };
  for (const c of registry.commands) {
    assert.equal(c.page, 'targets');
    assert.equal(c.handler, c.id);
    assert.equal(registry.reason(c.id, access), null);
    assert.ok(registry.reason(c.id, { ...access, capabilities: {} }));
    if (c.confirmation === 'required') assert.ok(registry.reason(c.id, { ...access, role: 'viewer' }));
  }
  assert.deepEqual(registry.commands.filter(c => c.qualifiers.length).flatMap(c => c.qualifiers).sort(),
    ['illegal-tx', 'lab-only']);
  assert.deepEqual(registry.commands.find(c => c.label === 'Clear Pool').dangerClass, ['ERASES']);
});

test('row zero is valid, but a stale or ambiguous board identity cannot be reviewed', () => {
  const reason = f => actions.refusal(f, f.targets[0], f.offers[0].boards[0],
    f.offers[0].boards[0].actions[0]);
  assert.equal(reason(sample()), '');
  for (const mutate of [
    f => f.boardRows[0].mac = 'another',
    f => f.boardRows[0].row = 1,
    f => f.boardRows[0].firmware = 'replacement',
    f => f.boardRows.push({ ...f.boardRows[0] }),
    f => f.targets[0].device_source = 'Demo B',
    f => f.offers[0].boards[0].actions[0].names[0].name = 'Another',
    f => f.offers[0].boards.push(f.offers[0].boards[0]),
    f => f.offers[0].boards[0].actions[0].danger = 'unexpected',
    f => f.offers[0].boards[0].actions[0].needs_argument = true,
  ]) {
    const f = sample();
    mutate(f);
    assert.ok(reason(f));
  }
});

test('receipt wording preserves uncertainty, partial writes and separate consent', () => {
  const request = { port, action: 'Sample', lines: '["one","two"]' };
  const sent = { status: 'sent', port, action: 'Sample', lines: ['one', 'two'], note: 'Sample note' };
  assert.match(actions.outcome(sent, request), /Sent.*unconfirmed.*Sample note/);
  for (const mismatch of [{ port: 'Other' }, { action: 'Other' }, { lines: ['one'] }]) {
    assert.match(actions.outcome({ ...sent, ...mismatch }, request), /unknown/i);
  }
  assert.match(actions.outcome({ sent: 0, error: 'Row changed' }, request), /No action lines.*Row changed/);
  assert.match(actions.outcome({ status: 'partly', written: 1, of: 2 }, request), /Partial.*1 of 2/);
  assert.match(actions.outcome({ status: 'unknown', written: 0, of: 2 }, request), /Uncertain.*0 of 2/);
  assert.match(actions.outcome({ number_doubt: true, label: 'Question' }, request), /Question/);
  assert.match(actions.outcome(null, request), /unknown/i);
});

test('offline shell reviews one visible selection and cancels stale consent', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(dir, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } },
    { html, fixtures: {}, mount() {} }, async page => {
      const pane = 'pages/scan/target-actions';
      for (const module of ['kit/tokens', 'kit/frame', 'kit/grid', pane]) {
        await page.addStyleTag({ content: read(module + '.css') });
      }
      for (const module of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', pane]) {
        await page.addScriptTag({ content: read(module + '.js') });
      }
      await page.evaluate(({ catalog, snapshot, fixture }) => {
        const start = { documentId: 'pool', revision: 1, host: 'browser', role: 'operator',
          session: 'Offline sample', connected: true, page: 'Targets', breadcrumb: 'Scan / Targets / Actions',
          devices: [], document: {} };
        const frame = WorkspaceFrame.mount(document);
        let frameRevision = 1;
        frame.update(start);
        document.querySelector('.stage').hidden = true;
        const scan = document.createElement('h3');
        scan.textContent = 'Scan';
        document.querySelector('#page-name').before(scan);
        window.calls = [];
        window.view = WorkspaceRoutes.mountComponent(CCTargetActions, document.querySelector('#document'), {
          ...start, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          requestStop() { window.stopRequested = true; },
          emit(event) {
            if (event.type === 'status') frame.update({ ...start, revision: ++frameRevision,
              document: { shown: event.matched, total: event.total, selected: event.selected,
                dropped: event.dropped } });
          },
          queryFixture(url, q, rows) {
            if (url !== '/api/work/query') throw Error('Unexpected query');
            if (window.changedSource) rows[0].device_source = 'Replacement';
            const filtered = q.expression === 'age <= 45' ? rows.filter(r => r.age <= 45) : rows;
            return { valid: true, revision: q.revision, requestRevision: q.requestRevision,
              matched: filtered.length, total: rows.length, page: filtered, nextCursor: null };
          },
          simulate(event) {
            calls.push(event);
            if (window.hold) return new Promise(resolve => window.finish = resolve);
            return window.reply;
          },
        });
      }, { catalog, snapshot, fixture: sample() });
      const area = page.locator('.target-actions');
      const button = name => area.getByRole('button', { name, exact: true });
      const cell = name => area.getByRole('gridcell', { name, exact: true });
      const keypress = k => page.keyboard.press(k);
      const dialog = area.getByRole('dialog');
      const update = (revision, fixture, extra = {}) => page.evaluate(next => view.update(next),
        { documentId: 'pool', revision, fixture, ...extra });
      const fits = async () => assert.deepEqual(await area.evaluate(el =>
        [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')]
          .filter(n => !n.closest('.cg-viewport') && n.clientWidth && n.scrollWidth > n.clientWidth)
          .map(n => n.className || n.tagName)), []);
      await cell('Orchard').focus();
      await keypress('Space');
      const run = button('Review action · TX · lab-only');
      await run.focus();
      await keypress('Enter');
      assert.equal(await dialog.getByRole('button', { name: 'Cancel' }).evaluate(el =>
        el === document.activeElement), true);
      assert.match(await dialog.innerText(), /Sample second line/);
      await fits();
      await keypress('Escape');
      assert.ok(await run.evaluate(el => el === document.activeElement));
      await button('Export').click();
      assert.match(await dialog.innerText(), /selected rows only/);
      assert.ok((await dialog.innerText()).includes(key));
      await keypress('Escape');
      await button('Export CSV… · WRITES').click();
      assert.match(await dialog.innerText(), /Export all 2 targets/);
      await keypress('Escape');
      await run.click();
      const changed = sample();
      changed.boardRows[0].mac = 'other';
      await update(2, changed);
      assert.equal(await dialog.count(), 0);
      await cell('Orchard').click();
      assert.ok(await run.isDisabled());
      assert.match(await area.innerText(), /identity/i);
      assert.equal(await page.evaluate(() => calls.length), 0);
      await update(3, sample());
      await cell('<b>Sample</b>').click();
      assert.equal(await area.locator('b').count(), 0);
      await area.getByLabel('Live view', { exact: false }).check();
      await area.getByText(/1 hidden/).first().waitFor();
      assert.ok(await button('Copy MAC').isDisabled());
      await cell('Orchard').click();
      await run.click();
      await page.evaluate(() => window.reply = { number_doubt: true, label: 'Check row again' });
      await button('Simulate action').click();
      assert.match(await dialog.innerText(), /Check row again/);
      assert.equal(await page.evaluate(() => calls.length), 1);
      await page.evaluate(() => window.reply = { status: 'unknown', written: 1, of: 2 });
      await button('Acknowledge row and simulate').click();
      assert.match(await area.innerText(), /Uncertain.*1 of 2/);
      assert.equal(await page.evaluate(() => calls[1].request.acknowledge_number_doubt), true);
      await area.getByLabel('Live view', { exact: false }).uncheck();
      await cell('<b>Sample</b>').waitFor();
      await run.focus();
      const proof = await page.screenshot();
      await run.click();
      await button('STOP ALL').click();
      assert.ok(await page.evaluate(() => window.stopRequested));
      assert.equal(await dialog.count(), 0);
      assert.match(await area.innerText(), /Uncertain write/);
      assert.equal(await page.evaluate(() => calls.length), 2);
      await button('Clear Pool · ERASES').click();
      assert.match(await dialog.innerText(), /2 targets/);
      await keypress('Escape');
      await page.evaluate(() => window.hold = true);
      await run.click();
      await button('Simulate action').click();
      await keypress('Control+Shift+F12');
      await page.evaluate(() => finish({ number_doubt: true, label: 'Check row again' }));
      assert.equal(await dialog.count(), 0);
      assert.match(await area.innerText(), /Review cancelled/);
      await run.click();
      await button('Simulate action').click();
      await keypress('Control+Shift+F12');
      await page.evaluate(() => finish({ status: 'unknown', written: 2, of: 2 }));
      assert.match(await area.innerText(), /Uncertain.*2 of 2/);
      await run.click();
      await button('Simulate action').click();
      await update(4, sample(), { role: 'viewer' });
      await page.evaluate(() => finish({ sent: 0, error: 'Late reply' }));
      await cell('Orchard').waitFor();
      assert.doesNotMatch(await area.innerText(), /Late reply|lab-only|Clear Pool/);
      await page.setViewportSize({ width: 640, height: 720 });
      await fits();
      await update(5, sample(), { role: 'operator' });
      await cell('Orchard').click();
      await run.click();
      await fits();
      await page.evaluate(() => window.changedSource = true);
      await update(6, sample());
      await cell('Orchard').click();
      assert.match(await area.innerText(), /Target identity changed/);
      assert.ok(await button('Copy MAC').isDisabled());
      assert.equal(await run.count(), 0);
      await update(7, sample(), { denied: true });
      assert.doesNotMatch(await area.innerText(), /Orchard/);
      await page.evaluate(() => view.destroy());
      assert.equal(await area.count(), 0);
      return proof;
    });
  if (process.env.TARGET_ACTIONS_PROOF) fs.writeFileSync(process.env.TARGET_ACTIONS_PROOF, png);
});
