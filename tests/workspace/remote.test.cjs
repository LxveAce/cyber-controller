'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const manifest = require(path.join(workspace, 'pages/devices/remote.json'));

const catalog = {
  pages: ['remote'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: [],
  handlers: ['remote.view'],
};
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const registry = createRegistry(snapshot, catalog);
const context = { documentId: 'preview', revision: 1, context: 'document', role: 'operator', host: 'browser' };
const sample = { id: 'A', name: 'North bench', firmware: 'Demo 2', port: 'SIM-A', connected: true };
const remotes = [sample, { id: 'B', name: 'South bench', firmware: 'Demo 1',
  port: 'SIM-B', connected: true, groups: [], tree: null }];

test('only the view is available to a viewer, and roles cannot be supplied in a command', () => {
  assert.equal(manifest.slug, 'remote');
  assert.deepEqual(registry.commands.map(c => c.id), ['remote.view']);
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, { ...context, role: 'viewer' }) === null, item.id === 'remote.view');
    assert.ok(registry.reason(item.id, { ...context, role: 'restricted' }));
    assert.equal(registry.reason(item.id, context), null);
  }
  const event = { id: 'remote.view', request: {},
    documentId: context.documentId, revision: 1, registryRevision: registry.revision };
  assert.equal(registry.resolve(event, context).handler, 'remote.view');
  for (const extra of [{ role: 'operator' }, { confirm: true }]) {
    assert.throws(() => registry.resolve({ ...event, request: { ...event.request, ...extra } }, context));
  }
  assert.throws(() => registry.resolve(event, { ...context, role: 'restricted' }));
  assert.throws(() => registry.resolve(event, { ...context, revision: 2 }));
});

test('the restricted destination is external and device aliases require authorization', () => {
  const router = createRouter(routes, { resolvePort: () => 'A', authorize: slug => slug !== 'remote' });
  assert.deepEqual(router.resolve('/remote'), { href: '/remote', external: true });
  assert.throws(() => router.resolve('/device/SIM-A'));
  assert.throws(() => router.resolve('/remote?role=operator'));
});

test('offline Remote in the shell', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const source = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = source('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', source('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce',
    deviceScaleFactor: 2 },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'pages/devices/remote']) {
        await page.addStyleTag({ content: source(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'pages/devices/remote']) {
        await page.addScriptTag({ content: source(file + '.js') });
      }
      await page.evaluate(({ context, remotes, snapshot, catalog, routes }) => {
        const initial = { ...context, page: 'Remote', breadcrumb: 'Devices / Remote', connected: true,
          session: 'Offline sample', safety: { sure: false }, jobs: [], recordings: 0, warnings: 0, age: 1,
          devices: remotes.map(({ id, name }) => ({ id, label: name, link: 'Connected' })) };
        const frame = WorkspaceFrame.mount(document, { initial });
        let revision = 1;
        const setup = { ...initial, refs: {}, remotes, denied: false,
          registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          router: WorkspaceRoutes.createRouter(routes, {
            authorize: slug => slug !== window.forbidden,
            resolvePort: port => remotes.find(board => board.port === port)?.id,
          }),
        };
        window.view = WorkspaceRoutes.mountComponent(CCRemote, document.getElementById('document'), setup);
        window.change = (options = {}) => view.update({ ...setup, revision: ++revision, ...options });
      }, { context, remotes, snapshot, catalog, routes });

      const area = page.locator('.remote');
      const key = key => page.keyboard.press(key);
      const focused = locator => locator.evaluate(el => document.activeElement === el && el.matches(':focus-visible')
        && getComputedStyle(el).outlineStyle !== 'none');
      const links = () => area.locator('a').evaluateAll(anchors => anchors.map(a => a.getAttribute('href')));
      const change = options => page.evaluate(options => change(options), options);
      const result = () => area.getByRole('status').textContent();
      const fit = async () => {
        assert.deepEqual(await page.evaluate(() => [document.documentElement, document.querySelector('main'),
          ...document.querySelectorAll('#document, .remote, .remote *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
          .map(el => el.className || el.tagName)), []);
      };
      assert.deepEqual(await links(), ['/work/devices/remote?device=A', '/work/devices/remote?device=B']);
      assert.equal(await area.getByRole('button').count(), 0);
      await fit();
      const screenshot = await page.screenshot({ scale: 'css' });
      await change({ refs: { device: 'A' } });
      assert.match(await area.innerText(), /North bench/);
      assert.doesNotMatch(await area.innerText(), /South bench/);
      assert.deepEqual(await links(), ['/work/devices/remote']);
      await change({ refs: { device: 'A' }, remotes: [{ ...sample, connected: false }] });
      assert.match(await area.innerText(), /disconnected/);
      await change({ remotes: [] });
      assert.match(await area.innerText(), /No connected device/);
      await change({ connected: false });
      assert.deepEqual(await links(), []);
      await change({ refs: { device: 'missing' } });
      assert.doesNotMatch(await area.innerText(), /North bench|SIM-A/);
      await page.evaluate(() => { window.forbidden = 'remote'; change({ refs: { device: 'A' } }); });
      assert.match(await result(), /Access denied/);
      assert.doesNotMatch(await area.innerText(), /North bench|SIM-A/);
      await page.evaluate(() => { window.forbidden = null; change(); });

      await change({ role: 'viewer' });
      assert.equal(await area.locator('dialog[open]').count(), 0);
      assert.match(await area.innerText(), /View only/);
      assert.deepEqual(await links(), ['/work/devices/remote?device=A', '/work/devices/remote?device=B']);
      await page.evaluate(() => view.update({ documentId: 'preview', revision: 1, role: 'operator' }));
      assert.match(await area.innerText(), /View only/);
      await change({ role: 'restricted' });
      assert.deepEqual(await links(), []);
      assert.doesNotMatch(await area.textContent(), /North bench|sample.signal|SIM-A/);
      await change({ denied: true });
      assert.match(await result(), /Access denied/);
      assert.deepEqual(await links(), []);
      await change();

      await page.evaluate(() => {
        document.body.dataset.theme = 'light';
        document.body.dataset.density = 'touch';
      });
      await page.setViewportSize({ width: 1024, height: 768 });
      await fit();
      await page.setViewportSize({ width: 512, height: 384 });
      assert.equal(await page.evaluate(() => devicePixelRatio), 2);
      await fit();
      await page.emulateMedia({ forcedColors: 'active' });
      await change({ remotes: [{ ...sample, name: '<sample>' + 'x'.repeat(100) }] });
      assert.equal(await area.locator('sample').count(), 0);
      await fit();
      assert.equal(await area.getByRole('button').count(), 0);
      await key('Control+Shift+F12');
      const receipt = page.locator('#receipts');
      const stop = page.locator('#stop-all');
      await receipt.getByText(/Latest request/).waitFor();
      await page.locator('#drawer').focus();
      await key('Tab');
      assert.ok(await focused(receipt));
      const pageScroll = await page.locator('#document').evaluate(el => el.scrollTop);
      await key('End');
      await page.waitForFunction(() => {
        const box = document.querySelector('#receipts');
        return box.scrollTop > 0 && box.scrollTop + box.clientHeight >= box.scrollHeight - 1;
      });
      assert.equal(await page.locator('#document').evaluate(el => el.scrollTop), pageScroll);
      await stop.click();
      assert.ok(await receipt.evaluate(box => {
        const latest = box.querySelector('#stop-status').getBoundingClientRect();
        const warning = box.querySelector('.warning').getBoundingClientRect();
        const bounds = box.getBoundingClientRect();
        return bounds.height <= box.parentElement.clientHeight * 0.4 + 1 &&
          latest.top >= bounds.top && latest.bottom <= bounds.bottom && warning.bottom <= bounds.bottom;
      }));
      await page.locator('#drawer').focus();
      await key('Tab');
      await key('Tab');
      assert.ok(await focused(page.locator('#hide-results')));
      await key('Enter');
      assert.ok(await focused(page.locator('#history')));
      assert.ok(await receipt.isHidden());
      await stop.click();
      assert.ok(await receipt.isVisible());
      await page.evaluate(() => view.destroy());
      assert.equal(await area.count(), 0);
      return screenshot;
    });
  if (process.env.REMOTE_PROOF) fs.writeFileSync(process.env.REMOTE_PROOF, proof, { flag: 'wx' });
});
