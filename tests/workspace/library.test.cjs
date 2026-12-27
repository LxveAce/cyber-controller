'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../src/ui/web/workspace');
const library = require(path.join(root, 'pages/capture/library.js'));
const { commands, slug, version } = require(path.join(root, 'pages/capture/library.json'));
const { createRegistry } = require(path.join(root, 'kit/registry.js'));
const routes = require(path.join(root, 'kit/routes.json'));
const { createRouter } = require(path.join(root, 'kit/routes.js'));

const catalog = {
  pages: ['library'], contexts: ['document'], roles: ['operator', 'viewer'],
  capabilities: ['madeHere', 'localOnly'],
  handlers: ['file', 'eraseFile',
    'resume', 'download', 'erase', 'browse', 'open', 'analyze', 'saveKML', 'saveGPX', 'saveGeoJSON',
    'list', 'snapshot', 'trail', 'saveTrail', 'choose', 'folder', 'import', 'clear', 'connect',
    'unlock', 'preview', 'refresh', 'disconnect'].map(key => 'library.' + key)
};
const snapshot = { version, revision: 'sample', commands, disabled: {} };
const current = { documentId: 'sample', revision: 1, context: 'document', role: 'operator',
  host: 'browser', capabilities: { madeHere: true, localOnly: true } };

const track = { id: '20250103-152000', name: 'North loop', origin: 'live', state: 'stopped',
  counts: { rows: 1284, dropped: 0 }, warnings: [],
  parts: [{ filename: 'north-01.csv', index: 1, kind: 'wigle', state: 'complete',
    rows: 1284, bytes: 147328, privacy: 'local_only', sha256: 'ab'.repeat(32) }],
  outcomes: { 'north-01.csv': {} }
};
const interrupted = { id: '20250102-081000', name: 'Riverside', origin: 'recovered', state: 'incomplete',
  counts: { rows: 32 }, warnings: [{ text: 'Recording interrupted. Check the final part.' }],
  parts: [{ filename: 'recording-04.wav', kind: 'wav', state: 'incomplete', bytes: 65536,
    pair: { alignment: 'missing_pair', header: { sample_rate: 48000 } } }] };
const imported = { id: '20250101-123000', name: 'East ridge', origin: 'import', state: 'stopped',
  counts: { rows: 84 }, files: [{ name: 'ridge.csv', rows_ok: 84, rows_bad: 2, bytes: 8800,
    kind: 'wigle', sha256: 'cd'.repeat(32), privacy: 'shareable' }],
  outcomes: { 'ridge.csv': { wigle: { state: 'retry', detail: 'Service unavailable' } } } };
const staged = { name: 'ridge.csv', kind: 'wigle', id: 'file1', rows_ok: 90, rows_bad: 1,
  bytes: 9600, sha256: 'ef'.repeat(32) };
const fixtures = {
  sessions: { rows: [track, interrupted, imported] },
  logs: { files: [{ name: 'sample.log', size: 0, current: true, written: 1735689600 }] },
  tracks: [{ session: track.id, points: [{ lat: 1, lon: 2 }, { lat: 3, lon: 4 }], total: 10 }],
  trails: [{ name: 'Loop', points: [[5, 6]] }],
  surveys: [{ path: 'sample:/north.csv', id: 'north', format: 'WiGLE CSV', ok: true, count: 10,
    rejected: 1, rejected_rows: [6], analyses: { 3: { ok: true, digest: 'sample', count: 10,
      summary: { networks: 12, with_gps: 10, open: 0, wpa: 10, wep: 0, other: 2, band_24ghz: 6, band_5ghz: 6 },
      plan: 'Sample coverage for three nodes' } } }],
  folder: { id: 'sample', path: 'sample:/survey', files: [staged, { ...staged, id: 'file2' },
    { id: 'file3', name: 'other.txt', kind: 'unknown' }], skipped: 1 },
  imports: [staged], peer: { address: '192.0.2.1', port: 8642, logs: [staged] }
};

test('the workspace routes both Files and the canonical address to Library', () => {
  assert.equal(slug, 'library');
  const router = createRouter(routes, { available: [slug] });
  const href = '/work/capture/library';
  assert.equal(router.resolve(href).fallback, undefined);
  assert.equal(router.resolve('/reform#drive-files').href, href);
});

test('registry enforces local, desktop, role, classification and revision constraints', () => {
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(commands.map(c => c.id).sort(), catalog.handlers.slice().sort());
  for (const command of commands) {
    assert.equal(command.handler, command.id);
    if (command.confirmation === 'required') {
      assert.ok(registry.reason(command.id, { ...current, role: 'viewer' }));
    }
  }
  assert.ok(registry.reason('library.browse', current));
  assert.equal(registry.reason('library.browse', { ...current, host: 'webview' }), null);
  for (const key of ['connect', 'unlock', 'folder', 'analyze', 'file', 'eraseFile']) {
    assert.ok(registry.reason('library.' + key, { ...current, capabilities: { madeHere: true } }));
  }
  const event = { id: 'library.eraseFile', documentId: 'sample', revision: 1,
    registryRevision: 'sample', request: { session: track.id, group: 'parts', file: 'north-01.csv' } };
  assert.deepEqual(registry.resolve(event, current).dangerClass, ['ERASES']);
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, current), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: {} }, current), /request/);
});

test('closed and interrupted drives keep their distinct state and imported files cannot resume', () => {
  const { sessionInfo } = library;
  assert.equal(sessionInfo(track).state, 'Closed');
  assert.equal(sessionInfo(track).options['wigle:1'], 'WiGLE part 1');
  assert.equal(sessionInfo(interrupted).state, 'Interrupted');
  assert.equal(sessionInfo(interrupted).resume, true);
  assert.equal(sessionInfo(imported).origin, 'Imported');
  assert.equal(sessionInfo(imported).resume, false);
  for (const state of ['running', 'discarded', 'unrecognized']) {
    assert.equal(sessionInfo({ ...track, state }).closed, false);
  }
});

test('import conflicts and changed files require separate decisions', () => {
  assert.match(library.selectionReason([]), /Choose/);
  assert.match(library.selectionReason([staged, { name: 'RIDGE.csv' }], true), /separate/);
  assert.match(library.selectionReason([{ ...staged, changed: true }], false), /confirm/);
  assert.equal(library.selectionReason([{ ...staged, changed: true }], true), '');
});

test('offline shell, keyboard, reviews, artifacts and responsive layout', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = name => fs.readFileSync(path.join(root, name), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', '');
  await withOfflinePage(browser, { viewport: { width: 1280, height: 1080 }, reducedMotion: 'reduce' },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'pages/capture/library']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'pages/capture/library']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(({ current, fixtures, snapshot, catalog }) => {
        const initial = { ...current, synthetic: true, library: fixtures, page: 'Library',
          breadcrumb: 'Capture / Library', devices: [], session: 'Synthetic session',
          document: { shown: 3, total: 3, selected: 0 } };
        const frame = WorkspaceFrame.mount(document, { initial, fetch: async () => ({
          status: 200, json: async () => ({ results: [], skipped_boards: [] })
        }) });
        window.sample = { ...initial, stopAll: frame.requestStop,
          registry: CCCommandRegistry.createRegistry(snapshot, catalog) };
        window.view = WorkspaceRoutes.mountComponent(CCLibrary, document.querySelector('#document'), sample);
      }, { current, fixtures, snapshot, catalog });
      const host = page.locator('.capture-library');
      const command = key => host.locator('[data-command="library.' + key + '"]:visible').first();
      const click = key => command(key).click();
      const key = name => page.keyboard.press(name);
      const dialog = host.locator('dialog[open]');
      const summary = host.locator('.lib-sessions > details > summary');
      const active = () => page.evaluate(() => document.activeElement.textContent);
      const text = () => host.innerText();
      const layout = async () => {
        const overflow = await host.evaluate(el => {
          const nodes = [document.documentElement, document.querySelector('main'), el, ...el.querySelectorAll('*')];
          return nodes.filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)
            .map(node => node.className || node.tagName);
        });
        assert.deepEqual(overflow, []);
        assert.equal(await page.locator('#stop-all').evaluate(el => {
          const rect = el.getBoundingClientRect();
          return rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight;
        }), true);
      };
      assert.match(await text(), /Synthetic data/);
      await host.getByRole('tab', { name: 'Files' }).focus();
      await key('Tab');
      assert.match(await active(), /North loop/);
      await key('Enter');
      await summary.nth(1).click();
      await summary.nth(2).click();
      await key('Tab');
      assert.match(await active(), /Download file/);
      assert.equal(await page.evaluate(() => {
        const el = document.activeElement;
        return el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none';
      }), true);
      assert.match(await text(), /Missing annotation file/);
      assert.match(await text(), /Retry needed/);
      assert.match(await text(), /Unknown dropped/);
      assert.match(await text(), /0 dropped/);
      assert.equal(await host.locator('[data-command="library.resume"]').count(), 2);
      await layout();
      await page.screenshot({ path: process.env.LIBRARY_PROOF });
      await click('eraseFile');
      assert.equal(await active(), 'Cancel');
      assert.match(await dialog.innerText(), /north-01.csv/);
      await key('Escape');
      assert.match(await active(), /Delete file/);
      await click('erase');
      assert.match(await dialog.innerText(), /Permanently delete local drive/);
      await dialog.getByRole('button', { name: 'Delete drive', exact: true }).click();
      assert.match(await text(), /all files retained/);
      assert.equal(await summary.count(), 3);
      await click('resume');
      assert.match(await dialog.innerText(), /probe requests/);
      await key('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      await page.locator('#hide-results').click();
      await host.getByRole('tab', { name: 'Files' }).focus();
      await key('ArrowRight');
      assert.equal(await active(), 'Wardrive logs');
      await key('Tab');
      await key('Enter');
      assert.match(await text(), /Rejected rows 6/);
      const nodes = host.getByLabel('Nodes to plan for');
      await nodes.fill('0');
      await click('analyze');
      assert.match(await text(), /whole number/);
      await nodes.fill('3');
      await click('analyze');
      assert.match(await text(), /Other or unknown 2/);
      await click('saveKML');
      await dialog.getByRole('button', { name: 'Save KML', exact: true }).click();
      assert.match(await text(), /Simulated local export/);
      await host.getByLabel('Full local file path').fill('sample:/unknown');
      await key('Enter');
      assert.match(await text(), /Unknown file/);
      assert.equal(await command('saveKML').count(), 0);
      await host.getByRole('tab', { name: 'Drive trails' }).click();
      await click('list');
      await click('snapshot');
      assert.match(await text(), /2 of 10 GPS fixes/);
      await host.getByLabel('Trail name').fill('Loop');
      await click('saveTrail');
      assert.match(await dialog.innerText(), /Replace the saved trail/);
      await dialog.getByRole('button', { name: 'Replace trail', exact: true }).click();
      await click('trail');
      assert.equal(await host.getByLabel('Latitude, longitude').inputValue(), '1, 2\n3, 4');
      await host.getByRole('tab', { name: 'Import' }).click();
      await click('folder');
      assert.match(await text(), /Duplicate. Skipped/);
      assert.match(await text(), /Unsupported. Skipped/);
      assert.equal(await command('import').isDisabled(), true);
      await host.getByLabel('Save changed files in this new session').check();
      await click('import');
      await dialog.getByRole('button', { name: 'Save selected as one session', exact: true }).click();
      assert.match(await text(), /Saved in preview/);
      await click('connect');
      await dialog.getByRole('button', { name: 'Connect', exact: true }).click();
      await click('unlock');
      await dialog.getByRole('button', { name: 'Unlock and list logs', exact: true }).click();
      await click('preview');
      assert.match(await text(), /Preview ready/);
      await click('disconnect');
      await host.getByRole('tab', { name: 'Files' }).click();
      assert.equal(await summary.count(), 4);
      await page.evaluate(() => {
        document.body.dataset.density = 'touch';
        document.body.dataset.theme = 'light';
        view.update({ ...sample, revision: 2 });
      });
      await summary.first().click();
      for (const width of [980, 640, 360]) {
        await page.setViewportSize({ width, height: 800 });
        for (const name of ['Files', 'Wardrive logs', 'Drive trails', 'Import']) {
          await host.getByRole('tab', { name, exact: true }).click();
          await layout();
        }
      }
      await host.getByRole('tab', { name: 'Files' }).click();
      await click('erase');
      await page.evaluate(() => view.update({ ...sample, revision: 3, role: 'viewer' }));
      assert.equal(await dialog.count(), 0);
      assert.equal(await host.locator('[data-command="library.erase"]').count(), 0);
      await page.evaluate(() => view.update(sample));
      assert.equal(await host.getByRole('tab', { name: 'Import' }).count(), 0);
      await page.evaluate(() => view.update({ ...sample, revision: 4, synthetic: false }));
      assert.doesNotMatch(await text(), /North loop/);
      await page.evaluate(() => {
        const rows = Array.from({ length: 21 }, (_, index) => ({
          ...sample.library.sessions.rows[0], id: String(index), name: 'Sample ' + index
        }));
        view.update({ ...sample, revision: 5, capabilities: {}, library: { sessions: { rows } } });
      });
      assert.equal(await summary.count(), 20);
      await host.getByRole('button', { name: 'Next', exact: true }).click();
      assert.equal(await summary.count(), 1);
      assert.match(await active(), /Sample 20/);
      await host.getByRole('button', { name: 'Previous', exact: true }).click();
      await key('Enter');
      assert.equal(await command('eraseFile').isDisabled(), true);
      await page.evaluate(() => view.update({ ...sample, revision: 6, role: 'unrecognized' }));
      assert.match(await text(), /Access denied/);
      assert.equal(await summary.count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await host.count(), 0);
    });
});
