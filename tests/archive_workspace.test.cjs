'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../src/ui/web/workspace');
const library = require(path.join(root, 'pages/capture/library.json'));
const archive = require(path.join(root, 'pages/capture/library/archive.json'));
const { createRegistry } = require(path.join(root, 'kit/registry.js'));

const commands = [...library.commands, ...archive.commands];
const catalog = {
  pages: ['library'], contexts: ['document'], roles: ['operator', 'viewer'],
  handlers: [...library.commands.map(item => item.handler), 'library.archivePreview', 'library.archiveRecover'],
  capabilities: ['madeHere', 'localOnly']
};
const current = {
  documentId: 'sample', revision: 1, context: 'document', role: 'operator', host: 'browser',
  capabilities: { madeHere: true, localOnly: true }
};

test('the extension belongs to Library and requires a local operator and a reviewed write', () => {
  assert.equal(archive.extends, library.slug);
  assert.equal(archive.name, 'archive');
  const registry = createRegistry({ version: 1, revision: 'sample', commands, disabled: {} }, catalog);
  const [preview, recover] = archive.commands;
  assert.deepEqual(preview.dangerClass, ['READ']);
  assert.deepEqual(recover.dangerClass, ['WRITES']);
  assert.equal(recover.confirmation, 'required');
  for (const item of [preview, recover]) {
    assert.equal(item.page, library.slug);
    assert.equal(registry.reason(item.id, current), null);
    assert.ok(registry.reason(item.id, { ...current, role: 'viewer' }));
    for (const key of ['madeHere', 'localOnly']) {
      assert.ok(registry.reason(item.id, {
        ...current, capabilities: { ...current.capabilities, [key]: false }
      }));
    }
  }
});

test('the script registers the mount named by the sibling manifest', () => {
  const registrations = [];
  const script = fs.readFileSync(path.join(root, 'pages/capture/library/archive.js'), 'utf8');
  require('node:vm').runInNewContext(script, {
    WorkspaceRoutes: { registerExtension(...args) { registrations.push(args); } }
  });
  assert.equal(registrations.length, 1);
  const [slug, name, mount] = registrations[0];
  assert.deepEqual([slug, name], [archive.extends, archive.name]);
  assert.equal(typeof mount, 'function');
});

const base = 'POST /api/qm/import/archive/';
const review = {
  present: ['morning.aircraft.csv'], missing: ['morning.aircraft.json.gz'],
  rejected: ['File 1 has invalid rows 3, 5.', 'File 3 has an incomplete journal.'],
  accepted: 8, conflicts: [], revision: 'ab'.repeat(32)
};

test('offline Library preview, keyboard consent and stale replies', {
  skip: !process.env.ARCHIVE_PROOF && !process.env.KIT_HEADLESS && 'Requires playwright-core and Chrome'
}, async t => {
  const { execFileSync } = require('node:child_process');
  const [manifest, bundle] = JSON.parse(execFileSync('py', ['-3.12', '-c', `
import json
from src.ui.web.workspace.kit.routes import MANIFEST, ROOT, module_bundles
(module, bundle), = module_bundles(ROOT, {"pages/capture/library.json"})
print(json.dumps([{**MANIFEST, "modules": [module]}, bundle]))
`], { encoding: 'utf8' }));
  const snapshot = { ...bundle, revision: 'sample', disabled: {} };
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./workspace/headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = name => fs.readFileSync(path.join(root, name), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('<head>', '<head><base href="https://workspace.invalid/">')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', '');
  const routes = {
    [base + 'preview']: { body: review },
    [base + 'commit']: { body: { id: 'local-1', files: review.missing } }
  };
  await withOfflinePage(browser, { viewport: { width: 1280, height: 980 }, reducedMotion: 'reduce' },
    { html, fixtures: { routes }, mount() {} }, async (page, harness) => {
      for (const file of ['kit/tokens', 'kit/frame', 'pages/capture/library']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      const asset = 'pages/capture/library/archive.js';
      await page.route('https://workspace.invalid/work/assets/' + asset, route =>
        route.fulfill({ contentType: 'text/javascript', body: read(asset) }));
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'pages/capture/library']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ current, snapshot, catalog, harness, manifest }) => {
        const initial = { ...current, page: 'Library', breadcrumb: 'Capture / Library', devices: [],
          synthetic: true, library: { sessions: { rows: [] } }, session: 'Synthetic session' };
        const frame = WorkspaceFrame.mount(document, { initial, fetch: async () => ({
          status: 200, json: async () => ({ results: [], skipped_boards: [] })
        }) });
        document.querySelector('.stage').replaceChildren('Capture ', document.querySelector('#device-count'));
        window.calls = [];
        window.sample = { ...initial, stopAll: frame.requestStop, csrf: 'test',
          registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          archiveFixture: (url, init) => {
            calls.push({ url, headers: init.headers, files: init.body.getAll('files').map(f => f.name) });
            return harness.fetch(url, init);
          }
        };
        const router = WorkspaceRoutes.createRouter(manifest);
        const { slug } = router.resolve('/work/capture/library');
        window.view = await router.mountPage(slug, CCLibrary, document.querySelector('#document'), sample);
      }, { current, snapshot, catalog, harness, manifest });
      const key = name => page.keyboard.press(name);
      const focused = () => page.evaluate(() => document.activeElement.textContent);
      assert.equal(await page.getByRole('heading', { name: archive.title }).count(), 1);
      const host = page.getByRole('region', { name: 'Aircraft recovery' });
      const preview = host.getByRole('button', { name: 'Preview recovery' });
      const recover = host.getByRole('button', { name: /Recover missing files/ });
      const dialog = host.locator('dialog[open]');
      const choose = () => host.locator('input[type=file]').setInputFiles(
        ['.morning.aircraft.json.part', 'morning.aircraft.csv', '.evening.aircraft.json.part']
          .map(name => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.from('sample') }))
      );
      await choose();
      await preview.focus();
      await key('Enter');
      await host.getByText(review.rejected[0], { exact: true }).waitFor();
      assert.match(await host.innerText(), /morning.aircraft.json.gz/);
      assert.match(await host.innerText(), /morning.aircraft.csv/);
      await key('Tab');
      assert.equal(await focused(), 'Staged files · 3');
      await key('Enter');
      assert.match(await host.innerText(), /File 3 · .evening.aircraft.json.part/);
      await key('Enter');
      await key('Tab');
      assert.match(await focused(), /Recover missing files/);
      if (process.env.ARCHIVE_PROOF) await page.screenshot({ path: process.env.ARCHIVE_PROOF });
      await key('Enter');
      assert.equal(await focused(), 'Cancel');
      assert.match(await dialog.innerText(), /WRITES/);
      assert.match(await dialog.innerText(), /morning.aircraft.json.gz/);
      await key('Shift+Tab');
      assert.equal(await focused(), 'STOP ALL');
      await key('Escape');
      assert.match(await focused(), /Recover missing files/);
      assert.equal(await page.evaluate(() => calls.length), 1);
      await key('Enter');
      await key('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      await page.locator('#hide-results').click();
      await recover.click();
      await key('Tab');
      await key('Enter');
      await host.getByText(/local-1/).waitFor();
      const calls = await page.evaluate(() => window.calls);
      assert.equal(calls.length, 2);
      assert.deepEqual(calls[0].files, calls[1].files);
      assert.equal(calls[1].headers['X-Review'], review.revision);
      assert.equal(calls[1].headers['X-Confirm'], 'true');
      assert.equal(calls[1].headers['X-CSRF-Token'], 'test');
      await page.evaluate(() => {
        document.body.dataset.theme = 'light';
        for (const node of document.querySelectorAll('[data-workspace]')) node.dataset.theme = 'light';
      });
      await page.setViewportSize({ width: 640, height: 490 });
      assert.equal(await host.evaluate(el => el.scrollWidth <= el.clientWidth), true);
      await page.emulateMedia({ forcedColors: 'active' });
      await page.setViewportSize({ width: 360, height: 800 });
      await choose();
      await preview.click();
      await recover.click();
      assert.equal(await host.evaluate(el => el.scrollWidth <= el.clientWidth), true);
      await page.evaluate(() => view.update({ ...sample, revision: 2, role: 'viewer' }));
      assert.equal(await dialog.count(), 0);
      assert.equal(await preview.count(), 0);
      await page.evaluate(review => view.update({ ...sample, revision: 3,
        archiveFixture: async () => Response.json({ ...review, conflicts: ['morning.aircraft.csv'] })
      }), review);
      await choose();
      await preview.click();
      await host.getByText('Conflicts', { exact: true }).waitFor();
      assert.equal(await recover.isDisabled(), true);
      await page.evaluate(() => {
        window.started = new Promise(start => view.update({ ...sample, revision: 4,
          archiveFixture: () => new Promise(resolve => { window.reply = resolve; start(); })
        }));
      });
      await choose();
      await preview.click();
      await page.evaluate(() => window.started);
      await page.evaluate(review => {
        view.update({ ...sample, revision: 5, capabilities: {} });
        reply(Response.json(review));
      }, review);
      assert.doesNotMatch(await host.innerText(), /morning/);
      await page.evaluate(() => view.destroy());
      assert.equal(await host.count(), 0);
    });
});
