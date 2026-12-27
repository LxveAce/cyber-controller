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
const remote = require(path.join(workspace, 'pages/devices/remote.js'));

const catalog = {
  pages: ['remote'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: [],
  handlers: ['remote.view', 'remote.open', 'remote.devices', 'remote.terminal', 'remote.send'],
};
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const registry = createRegistry(snapshot, catalog);
const context = { documentId: 'preview', revision: 1, context: 'document', role: 'operator', host: 'browser' };
const read = { label: 'Device status', command: 'sample.status', danger: '', dangerClass: 'READ' };
const lab = { label: 'Test signal', command: 'sample.signal', danger: 'lab-only' };
const illegal = { label: 'Range test', command: 'sample.range', danger: 'illegal-tx' };
const argument = { label: 'Set name', command: 'sample.name', needs_arg: true, danger: '' };
const sample = {
  id: 'A', name: 'North bench', firmware: 'Demo 2', port: 'SIM-A', connected: true,
  groups: [
    ['Device', [read, { ...read, label: 'Check power', command: 'sample.power' }]],
    ['Radio', [lab, illegal]],
    ['Settings', [{ ...read, label: 'Save preferences', command: 'sample.save', dangerClass: 'WRITES' }]],
  ],
  tree: { title: 'Demo 2', root: [{ label: 'Tools', children: [read, lab, argument] }, illegal] },
};
const remotes = [sample, { id: 'B', name: 'South bench', firmware: 'Demo 1',
  port: 'SIM-B', connected: true, groups: [], tree: null }];

test('only the view is available to a viewer, and roles cannot be supplied in a command', () => {
  assert.equal(manifest.slug, 'remote');
  assert.equal(registry.commands.length, 11);
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, { ...context, role: 'viewer' }) === null, item.id === 'remote.view');
    assert.ok(registry.reason(item.id, { ...context, role: 'restricted' }));
    assert.equal(registry.reason(item.id, context), null);
  }
  const event = { id: 'remote.read', request: { port: sample.port, command: read.command },
    documentId: context.documentId, revision: 1, registryRevision: registry.revision };
  assert.equal(registry.resolve(event, context).handler, 'remote.send');
  for (const extra of [{ role: 'operator' }, { confirm: true }]) {
    assert.throws(() => registry.resolve({ ...event, request: { ...event.request, ...extra } }, context));
  }
  assert.throws(() => registry.resolve(event, { ...context, role: 'viewer' }));
  assert.throws(() => registry.resolve(event, { ...context, revision: 2 }));
});

test('the restricted destination is external and device aliases require authorization', () => {
  const router = createRouter(routes, { resolvePort: () => 'A', authorize: slug => slug !== 'remote' });
  assert.deepEqual(router.resolve('/remote'), { href: '/remote', external: true });
  assert.throws(() => router.resolve('/device/SIM-A'));
  assert.throws(() => router.resolve('/remote?role=operator'));
});

test('only classified leaves bind and stronger qualifiers cannot fall back to READ', () => {
  for (const item of [lab, illegal]) {
    const action = remote.binding(registry, item);
    assert.deepEqual(action.qualifiers, [item.danger]);
    assert.equal(action.confirmation, 'required');
    assert.equal(remote.binding(registry, { ...item, dangerClass: 'READ' }), undefined);
  }
  for (const risk of ['READ', 'STOP', 'TX', 'WRITES', 'ERASES']) {
    assert.deepEqual(remote.binding(registry, { ...read, dangerClass: risk }).dangerClass, [risk]);
  }
  for (const bad of [argument, { ...read, command: 'a\nb' }, { ...lab, danger: 'unknown' },
    { ...read, dangerClass: undefined }, { ...read, danger: undefined }, { ...read, dangerClass: 'OTHER' }]) {
    assert.equal(remote.binding(registry, bad), undefined);
  }
});

test('only matching, complete writes show sent and retain the server note', () => {
  const request = { port: sample.port, command: read.command };
  const sent = { ...request, status: 'sent', disposition: 'host_write_complete', note: 'Line closed.' };
  assert.match(remote.receipt(sent, request), /Sent.*unverified.*Line closed/);
  for (const patch of [{ port: 'SIM-B' }, { command: 'other' }, { status: 'unknown' },
    { disposition: 'delivery_uncertain' }, { disposition: undefined }]) {
    assert.match(remote.receipt({ ...sent, ...patch }, request), /unknown/);
  }
  assert.match(remote.receipt({ disposition: 'definitely_not_written', error: 'Busy' }, request), /Failed.*Busy/);
  assert.match(remote.receipt(null, request), /unknown/);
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
        window.calls = [];
        window.boards = remotes;
        window.challenge = { status: 403, needs_confirm: true, label: 'Review sample signal',
          danger: 'lab-only', disposition: 'definitely_not_written' };
        const setup = { ...initial, refs: {}, remotes, denied: false,
          registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          router: WorkspaceRoutes.createRouter(routes, {
            authorize: slug => slug !== window.forbidden,
            resolvePort: port => remotes.find(board => board.port === port)?.id,
          }),
          requestStop: frame.requestStop,
          async post(url, body) {
            calls.push([url, body]);
            if (window.delay) return new Promise(resolve => { window.finish = resolve; });
            if (window.failure) throw window.failure;
            return { ...body, status: 'sent', disposition: 'host_write_complete' };
          },
        };
        window.view = WorkspaceRoutes.mountComponent(CCRemote, document.getElementById('document'), setup);
        window.change = (options = {}) => view.update({ ...setup, revision: ++revision, ...options });
      }, { context, remotes, snapshot, catalog, routes });

      const area = page.locator('.remote');
      const key = key => page.keyboard.press(key);
      const button = name => area.getByRole('button', { name });
      const links = () => area.locator('a').evaluateAll(anchors => anchors.map(a => a.getAttribute('href')));
      const calls = () => page.evaluate(() => calls);
      const change = options => page.evaluate(options => change(options), options);
      const focused = locator => locator.evaluate(el => document.activeElement === el && el.matches(':focus-visible')
        && getComputedStyle(el).outlineStyle !== 'none');
      const result = () => area.getByRole('status').textContent();
      const fit = async () => {
        assert.deepEqual(await page.evaluate(() => [document.documentElement, document.querySelector('main'),
          ...document.querySelectorAll('#document, .remote, .remote *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
          .map(el => el.className || el.tagName)), []);
      };
      assert.deepEqual(await links(), ['/remote', '/work/devices/remote?device=A',
        '/work/devices/remote?device=B', '/work/devices/inventory?device=B&pane=terminal']);
      assert.deepEqual(await area.locator('.remote-badge').allTextContents(), ['lab-only', 'illegal-tx']);
      assert.equal(await button(/Device status/).locator('.remote-badge').count(), 0);
      await area.getByRole('link', { name: 'Device View' }).first().focus();
      await key('Tab');
      assert.ok(await focused(button(/Device status/)));
      await fit();
      const screenshot = await page.screenshot({ scale: 'css' });
      await key('Enter');
      assert.match(await result(), /Sent.*unverified/);
      assert.deepEqual(await calls(), [['/api/command', { port: 'SIM-A', command: 'sample.status', confirm: false }]]);
      await button(/Test signal/).focus();
      await key('Space');
      assert.ok(await focused(button('Cancel')));
      await key('Shift+Tab');
      assert.ok(await focused(button('STOP ALL')));
      await key('Shift+Tab');
      assert.ok(await focused(button(/Send command/)));
      await key('Escape');
      await area.locator('dialog').waitFor({ state: 'hidden' });
      assert.ok(await focused(button(/Test signal/)));
      assert.match(await result(), /Cancelled/);
      assert.equal((await calls()).length, 1);
      await page.evaluate(() => { window.failure = challenge; });
      await key('Enter');
      await key('Tab');
      await key('Enter');
      assert.match(await area.locator('dialog').innerText(), /Review sample signal/);
      assert.ok(await focused(button('Cancel')));
      await page.evaluate(() => { window.failure = null; });
      await key('Tab');
      await key('Enter');
      assert.deepEqual((await calls()).slice(1), [false, true].map(confirm =>
        ['/api/command', { port: 'SIM-A', command: 'sample.signal', confirm }]));
      assert.match(await result(), /Sent/);

      await change({ refs: { device: 'A' } });
      assert.match(await area.innerText(), /SKIN/);
      assert.match(await area.innerText(), /Main Menu/);
      await button(/Tools/).focus();
      await key('Enter');
      assert.ok(await focused(button('Back')));
      assert.match(await area.innerText(), /Main Menu › Tools/);
      assert.ok(await button(/needs arg/).isDisabled());
      await key('Tab');
      await key('Space');
      assert.match(await result(), /Sent/);
      await key('Shift+Tab');
      await key('Enter');
      assert.ok(await focused(button(/Tools/)));
      await button(/Range test/).click();
      await key('Control+Shift+F12');
      assert.equal(await area.locator('dialog[open]').count(), 0);
      assert.equal((await calls()).length, 4);

      await change({ refs: { device: 'B' } });
      assert.match(await area.innerText(), /No reconstructed on-screen menu/);
      await change({ refs: { device: 'A' }, remotes: [{ ...sample, connected: false }] });
      assert.ok(await button(/Range test/).isDisabled());
      assert.match(await area.innerText(), /disconnected/);
      await change({ remotes: [] });
      assert.match(await area.innerText(), /No connected device/);
      assert.ok((await links()).includes('/work/devices/inventory'));
      await change({ connected: false });
      assert.deepEqual(await links(), []);
      assert.ok(await button(/Device status/).isDisabled());
      await change({ refs: { device: 'missing' } });
      assert.doesNotMatch(await area.innerText(), /North bench|SIM-A/);
      await page.evaluate(() => { window.forbidden = 'inventory'; change(); });
      assert.ok(!(await links()).some(link => link.includes('inventory')));
      await page.evaluate(() => { window.forbidden = 'remote'; change({ refs: { device: 'A' } }); });
      assert.match(await result(), /Access denied/);
      assert.doesNotMatch(await area.innerText(), /North bench|SIM-A/);
      await page.evaluate(() => { window.forbidden = null; change(); });

      await button(/Test signal/).click();
      await change({ role: 'viewer' });
      assert.equal(await area.locator('dialog[open]').count(), 0);
      assert.ok(await button(/Test signal/).isDisabled());
      assert.deepEqual(await links(), ['/work/devices/remote?device=A', '/work/devices/remote?device=B']);
      await page.evaluate(() => view.update({ documentId: 'preview', revision: 1, role: 'operator' }));
      assert.ok(await button(/Device status/).isDisabled());
      await change({ role: 'restricted' });
      assert.deepEqual(await links(), []);
      assert.doesNotMatch(await area.textContent(), /North bench|sample.signal|SIM-A/);
      assert.equal((await calls()).length, 4);
      await change();
      await page.evaluate(() => { window.delay = true; });
      await button(/Device status/).click();
      await change({ denied: true });
      await page.evaluate(() => { window.delay = false; finish(challenge); });
      assert.equal(await area.locator('dialog[open]').count(), 0);
      assert.match(await result(), /Access denied/);
      await change();
      await page.evaluate(() => { window.failure = { status: 409, error: 'Device busy' }; });
      await button(/Device status/).click();
      assert.match(await result(), /Failed.*busy/);
      await page.evaluate(() => { window.failure = { status: 502, disposition: 'delivery_uncertain' }; });
      await button(/Device status/).click();
      assert.match(await result(), /Delivery unknown/);
      await page.evaluate(() => { window.failure = challenge; });
      await button(/Device status/).click();
      assert.match(await result(), /Confirmation changed/);
      assert.equal(await area.locator('dialog[open]').count(), 0);
      assert.equal((await calls()).at(-1)[1].confirm, false);
      await page.evaluate(() => { window.failure = { status: 403 }; });
      await button(/Device status/).click();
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
      await button(/Range test/).click();
      await fit();
      await page.evaluate(() => document.dispatchEvent(new CustomEvent('deviceChanged')));
      assert.equal(await area.locator('dialog[open]').count(), 0);
      const receipt = page.locator('#receipts');
      const stop = page.locator('#stop-all');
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
