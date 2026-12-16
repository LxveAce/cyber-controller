'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const pane = 'pages/analyze/recovery-records';
const manifest = require(path.join(workspace, pane + '.json'));
const records = require(path.join(workspace, pane + '.js'));
const snapshot = { version: 1, commands: manifest.commands, revision: 'preview', disabled: {} };
const catalog = {
  pages: ['recovery'], contexts: ['document'], roles: ['operator', 'viewer'],
  capabilities: ['fixture', 'local'], handlers: manifest.commands.map(command => command.id),
};
const access = { role: 'operator', context: 'document', host: 'browser',
  capabilities: { fixture: true, local: true } };

function sample() {
  return {
    synthetic: true,
    captures: [
      { id: 11, kind: 'file', state: 'completed', path: 'private-sentinel' },
      { id: 12, kind: 'hashline', state: 'interrupted', data: 'private-sentinel' },
      { id: 13, kind: 'pmkid', state: 'failed' },
      { id: 14, kind: 'missing', state: 'unknown' },
      { id: 15, kind: 'file', state: 'recovered', result: 'private-sentinel' },
    ],
    tools: { optional: false, version: 'private-sentinel', installed: true },
    history: [{ state: 'completed', command: 'private-sentinel', output: 'private-sentinel' },
      { state: 'cancelled' }, { state: 'interrupted' }, { state: 'private-sentinel' }],
    running: true,
  };
}

test('records resolves under Recovery and preview commands retain access and review', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['recovery', manifest.slug] });
  const href = '/work/analyze/recovery?pane=records';
  assert.equal(router.resolve(href).href, href);
  assert.equal(manifest.slug, 'recovery-records');
  assert.equal(manifest.page, 'recovery');
  const registry = createRegistry(snapshot, catalog);
  const risks = { lab: 'READ', tools: 'READ', catalog: 'READ', capture: 'READ', wordlist: 'READ',
    load: 'READ', stop: 'STOP', export: 'SHARES', install: 'WRITES', enable: 'ADMIN',
    copy: 'ADMIN', exclusion: 'ADMIN' };
  assert.equal(registry.commands.length, Object.keys(risks).length);
  for (const [key, risk] of Object.entries(risks)) {
    const id = 'recovery-records.' + key;
    const item = registry.commands.find(c => c.id === id);
    assert.deepEqual(item.dangerClass, [risk]);
    assert.equal(item.confirmation, ['READ', 'STOP'].includes(risk) ? 'none' : 'required');
    assert.ok(registry.reason(id, { ...access, capabilities: { local: true } }));
    assert.equal(!registry.reason(id, { ...access, role: 'viewer' }),
      ['lab', 'tools', 'catalog'].includes(key));
    if (!['lab', 'tools', 'catalog'].includes(key)) {
      assert.ok(registry.reason(id, { ...access, capabilities: { fixture: true } }));
    }
  }
});

test('only synthetic records with distinct numeric references and known labels reach the grid', () => {
  const fixture = sample();
  assert.equal(records.preview({ ...fixture, synthetic: false }), null);
  assert.equal(records.preview({ ...fixture, captures: [fixture.captures[0], fixture.captures[0]] }), null);
  assert.equal(records.preview({ ...fixture, captures: [{ id: 'private-sentinel' }] }), null);
  fixture.captures.push({ id: 16, kind: 'private-sentinel', state: 'private-sentinel' });
  const data = records.preview(fixture);
  assert.equal(data.captures.length, 6);
  assert.equal(data.captures[5].kind, 'Unknown');
  assert.equal(data.history.at(-1), 'State unknown');
  assert.equal(data.optional, 'Missing tool');
  assert.equal(records.preview({ ...fixture, tools: {} }).optional, 'Unknown');
  assert.equal(records.preview({ ...fixture, running: null }).run, 'State unknown');
  assert.doesNotMatch(JSON.stringify(data), /private-sentinel/);
});

const proof = process.env.RECOVERY_RECORDS_PROOF;
if (proof || process.env.RECOVERY_RECORDS_HEADLESS) {
  test('offline frame checks keyboard, cancellation, redaction, revisions and overflow', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
    const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const png = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } },
      { html, fixtures: {}, mount() {} }, async page => {
        for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', pane]) {
          await page.addStyleTag({ content: read(name + '.css') });
        }
        for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', pane]) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(async ({ catalog, snapshot, fixture, routes, access }) => {
          const frame = WorkspaceFrame.mount(document);
          const start = { ...access, documentId: 'records', revision: 1, connected: true,
            session: 'Synthetic fixture', page: 'Recovery', breadcrumb: 'Analyze / Recovery / Records',
            devices: [], document: { shown: 5, total: 5, selected: 0 } };
          frame.update(start);
          document.querySelector('.stage').replaceChildren('Analyze');
          const router = WorkspaceRoutes.createRouter(routes, { available: ['recovery', 'recovery-records'] });
          window.fixture = fixture;
          window.events = [];
          window.view = await router.mountPage('recovery-records', CCRecoveryRecords,
            document.querySelector('#document'), { ...start, fixture,
              registry: CCCommandRegistry.createRegistry(snapshot, catalog),
              emit: e => events.push(e), requestStop: () => events.push('stop') });
        }, { catalog, snapshot, fixture: sample(), routes, access });
        const area = page.locator('.recovery-records');
        const button = name => area.getByRole('button', { name, exact: true });
        const dialog = area.getByRole('dialog');
        const status = area.locator('.rr-result');
        const press = key => page.keyboard.press(key);
        const layout = async () => {
          assert.deepEqual(await page.evaluate(() =>
            ['html', 'main', '#document', '.recovery-records', '.rr-line', 'dialog[open]']
              .filter(s => [...document.querySelectorAll(s)].some(n => n.scrollWidth > n.clientWidth))), []);
        };
        await area.getByRole('gridcell', { name: 'Inline hashline' }).waitFor();
        assert.match(await area.innerText(), /Missing tool/);
        assert.match(await area.innerText(), /Redacted/);
        const choose = button('Choose a Wi-Fi capture');
        await choose.focus();
        await press('Enter');
        assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
        await press('Escape');
        assert.ok(await choose.evaluate(n => n === document.activeElement && n.matches(':focus-visible')));
        assert.match(await status.innerText(), /Import cancelled/);
        await layout();
        const shot = await page.screenshot();
        await area.getByRole('gridcell').first().focus();
        await press('ArrowDown');
        await press('Enter');
        assert.match(await status.innerText(), /Inline hashline/);
        await area.getByRole('gridcell', { name: 'No file' }).dblclick();
        assert.match(await status.innerText(), /No file/);
        await button('Export').click();
        assert.match(await dialog.innerText(), /1 record.*14/);
        await press('Escape');
        assert.match(await status.innerText(), /Review cancelled/);
        await button('Export… · SHARES').click();
        assert.match(await dialog.innerText(), /Export captures · 5 records/);
        await dialog.getByRole('button', { name: 'Preview export' }).click();
        assert.match(await status.innerText(), /No file written/);
        await button('Stop').click();
        assert.match(await status.innerText(), /Stop requested/);
        await button('Optional external engines').click();
        assert.ok(await button('Add exclusion (admin) · ADMIN').isDisabled());
        assert.match(await dialog.innerText(), /Windows Defender/);
        assert.doesNotMatch(await area.innerHTML(), /private-sentinel/);
        await button('Enable… · ADMIN').click();
        assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
        await button('Preview enable').click();
        assert.match(await area.innerText(), /Sample engine · Detected/);
        await button('Wordlist catalog').click();
        assert.ok(await button('Installed ✓ · WRITES').isDisabled());
        await press('Escape');
        await button('Choose a wordlist').click();
        await dialog.getByRole('combobox').selectOption('Sample B');
        await button('Import sample').click();
        await button('Choose a wordlist').click();
        assert.equal(await dialog.getByRole('combobox').inputValue(), 'Sample B');
        await page.setViewportSize({ width: 512, height: 480 });
        await layout();
        await press('Escape');
        await layout();
        await button('Export… · SHARES').click();
        await page.evaluate(() => view.update({ documentId: 'records', revision: 2, fixture, role: 'viewer' }));
        assert.equal(await dialog.count(), 0);
        assert.equal(await choose.count(), 0);
        await page.evaluate(() => {
          view.update({ documentId: 'records', revision: 1, fixture, role: 'operator' });
          view.invoke('recovery-records.export');
        });
        assert.equal(await dialog.count(), 0);
        assert.doesNotMatch(await page.evaluate(() => JSON.stringify(events)), /private-sentinel/);
        await page.evaluate(() => view.update({ documentId: 'records', revision: 3,
          role: 'operator', fixture: { ...fixture, exportFailed: true } }));
        await button('Export… · SHARES').click();
        await button('Preview export').click();
        assert.match(await status.innerText(), /Export failed/);
        await page.evaluate(() => view.update({ documentId: 'records', revision: 4,
          fixture: { ...fixture, synthetic: false } }));
        assert.match(await area.innerText(), /unavailable/);
        await page.evaluate(() => view.update({ documentId: 'records', revision: 5, status: 'denied', fixture }));
        assert.match(await area.innerText(), /denied/);
        assert.equal(await area.getByRole('grid').count(), 0);
        await page.evaluate(() => view.destroy());
        assert.equal(await area.count(), 0);
        return shot;
      });
    if (proof) {
      assert.equal(path.basename(proof), 'recovery-records.png');
      fs.writeFileSync(proof, png);
    }
  });
}
