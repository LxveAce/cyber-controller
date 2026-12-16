'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { fakeDocument } = require('./fake_dom.cjs');
const { withOfflinePage } = require('./workspace/headless.cjs');
const root = path.join(__dirname, '../src/ui/web/workspace');
const pane = 'pages/capture/drive-inputs';
const manifest = require(path.join(root, pane + '.json'));
const extension = require(path.join(root, pane + '/options.json'));
const options = require(path.join(root, pane + '/options.js'));
const script = pane + '/' + extension.name + '.js';
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const routes = require(path.join(root, 'kit/routes.json'));

function sample() {
  const current = {
    sources: ['scanners', 'hostradio'],
    drive: { ignore_count: 1, part_rows: 50000, row_policy: 'representative' },
    scanners: { country: 'GB' }, hostradio: { log_hidden: false },
  };
  return {
    synthetic: true, drive: { active: true, session: { name: 'Recording 04' } },
    prefs: {
      drive: { ignore: ['Example'], part_rows: 50000, row_policy: 'representative' },
      gps: { source: 'off', gpsd_host: 'localhost', gpsd_port: 2947 },
    },
    review: {
      current, requested: { ...structuredClone(current), lora: { country: 'US' },
        drive: { ignore: ['Example'], part_rows: 50000, row_policy: 'representative' } },
      sources: {
        scanners: { ok: true }, hostradio: { ok: true }, aircraft: { ok: true },
        boards: { ok: false, reason: 'No connected boards' },
        lora: { ok: false, reason: 'Receiver in use' },
      },
      issues: [],
    },
  };
}

test('the kit mounts and releases the review alongside Drive inputs', async () => {
  const WorkspaceRoutes = require(path.join(root, 'kit/routes.js'));
  const doc = fakeDocument();
  const host = doc.createElement('main');
  vm.runInNewContext(read(script), { WorkspaceRoutes });
  const modules = [{ slug: manifest.slug, page: manifest.page, panels: [extension] }];
  const router = WorkspaceRoutes.createRouter({ ...routes, modules });
  const component = { version: 1, mount: () => ({ update() {}, destroy() {} }) };
  const context = { documentId: 'demo', revision: 1, role: 'operator', host: 'browser',
    registry: manifest, status: 'loading' };
  const view = await router.mountPage(extension.extends, component, host, context);
  assert.match(host.textContent, /Loading recording preferences/);
  view.update({ ...context, revision: 2, status: 'denied' });
  assert.match(host.textContent, /require operator access/);
  view.destroy();
  assert.equal(host.children.length, 0);
});

test('a requested input needs positive availability and never selects a replacement', () => {
  const { sources } = sample().review;
  const request = ['lora', 'aircraft', 'boards', 'hostradio'];
  assert.deepEqual(options.usable(request, sources), ['aircraft', 'hostradio']);
  assert.deepEqual(options.usable(request, {}), []);
  assert.deepEqual(request, ['lora', 'aircraft', 'boards', 'hostradio']);
});

test('ignore filters keep names intact and identify the first excess entry', () => {
  assert.deepEqual(options.readFilter(' Example \n\n Sample ').entries, ['Example', 'Sample']);
  const value = 'A\n'.repeat(64) + 'A';
  assert.equal(options.readFilter(value).diagnostic.start, 128);
  assert.equal(options.readFilter('x'.repeat(65)).diagnostic.end, 65);
});

if (process.env.OPTIONS_PROOF || process.env.OPTIONS_HEADLESS) {
  test('offline Drive inputs review, keyboard editing, undo and access changes', async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const fixture = sample();
    const html = '<!DOCTYPE html><html data-workspace><base href="https://workspace.invalid/">' +
      '<body><main></main></body></html>';
    const fixtures = { routes: { 'POST /api/drive/preflight': { body: fixture.review } } };
    const png = await withOfflinePage(browser, { viewport: { width: 1080, height: 760 } },
      { html, fixtures, mount() {} }, async (page, harness) => {
        for (const base of ['kit/tokens', pane]) {
          await page.addStyleTag({ content: read(base + '.css') });
        }
        for (const base of ['kit/routes', 'kit/registry', 'kit/query', pane]) {
          await page.addScriptTag({ content: read(base + '.js') });
        }
        await page.route('https://workspace.invalid/work/assets/' + script, route =>
          route.fulfill({ contentType: 'application/javascript', body: read(script) }));
        await page.evaluate(async ({ harness, fixture, manifest, routes, extension, script }) => {
          fixture.review = await (await harness.fetch('/api/drive/preflight', { method: 'POST' })).json();
          window.fixture = fixture;
          window.events = [];
          const registry = CCCommandRegistry.createRegistry(
            { version: 1, commands: manifest.commands, revision: 'demo', disabled: {} },
            { pages: ['drive'], contexts: ['document'], roles: ['operator', 'viewer'],
              handlers: manifest.commands.map(c => c.id), capabilities: ['fixture', 'local'] });
          const modules = [{ slug: manifest.slug, page: manifest.page,
            extensions: [script], panels: [extension] }];
          const router = WorkspaceRoutes.createRouter({ ...routes, modules });
          window.view = await router.mountPage(manifest.slug, CCDriveInputs, document.querySelector('main'), {
            documentId: 'example', revision: 1, role: 'operator', host: 'browser', fixture,
            registry, connected: true, emit: event => events.push(event),
          });
        }, { harness, fixture, manifest, routes, extension, script });
        const review = page.getByRole('region', { name: 'Recording preferences' });
        const field = name => review.getByLabel(name, { exact: true });
        const row = name => review.getByRole('row').filter({ hasText: name });
        const originalRows = page.getByRole('region', { name: 'Sources' })
          .getByLabel('Rows', { exact: true });
        assert.equal(await originalRows.inputValue(), 'representative');
        await field('Scanner nodes').focus();
        await page.keyboard.press('Tab');
        assert.ok(await field('Aircraft').evaluate(input => input === document.activeElement));
        await field('Aircraft').press('Space');
        await field('LoRa radios').press('Space');
        await field('Scanner country').fill('CA');
        await field('Log hidden networks').press('Space');
        await field('Rows').selectOption('full');
        const filter = field('Ignore filter');
        await filter.fill('Example\nSample');
        await filter.press('Enter');
        assert.match(await row('Aircraft').innerText(), /Include/);
        assert.match(await row('LoRa radios').innerText(), /Unavailable.*Receiver in use/s);
        assert.match(await row('Scanner country').innerText(), /GB.*CA/s);
        assert.match(await row('Log hidden networks').innerText(), /Off.*On/s);
        assert.match(await row('Ignore filter').innerText(), /1 entry.*2 entries/s);
        assert.doesNotMatch(await row('Ignore filter').innerText(), /Sample/);
        assert.deepEqual(await page.evaluate(() => window.fixture), fixture);
        const undo = page.getByRole('button', { name: 'Undo pending changes' });
        await undo.focus();
        const proof = await review.screenshot();
        await undo.press('Enter');
        assert.ok(await field('Host radios').evaluate(input => input === document.activeElement));
        assert.equal(await originalRows.inputValue(), 'representative');
        assert.deepEqual(await page.evaluate(() => events), []);
        assert.equal(await field('Aircraft').isChecked(), false);
        assert.equal(await field('LoRa radios').isChecked(), false);
        assert.equal(await filter.inputValue(), 'Example');
        assert.equal(await field('Rows').inputValue(), 'representative');
        assert.equal(await field('Scanner country').inputValue(), 'GB');
        assert.equal(await field('Log hidden networks').isChecked(), false);
        assert.deepEqual(await page.evaluate(() => window.fixture), fixture);
        await filter.fill('x'.repeat(65));
        await filter.press('Enter');
        assert.match(await page.getByRole('alert').innerText(), /64/);
        await filter.press('Escape');
        assert.equal(await filter.inputValue(), 'Example');
        await page.setViewportSize({ width: 480, height: 700 });
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.evaluate(() => {
          view.update({ documentId: 'example', revision: 2, fixture, connected: false });
          view.update({ documentId: 'example', revision: 1, fixture, connected: true });
        });
        assert.equal(await field('Aircraft').isDisabled(), true);
        await page.evaluate(() => view.update({ documentId: 'example', revision: 3,
          fixture, role: 'viewer' }));
        assert.equal(await filter.count(), 0);
        await page.evaluate(() => view.destroy());
        assert.equal(await page.locator('main').innerText(), '');
        return proof;
      });
    if (process.env.OPTIONS_PROOF) fs.writeFileSync(process.env.OPTIONS_PROOF, png, { flag: 'wx' });
  });
}
