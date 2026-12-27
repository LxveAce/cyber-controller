'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const accessories = require(path.join(workspace, 'pages/devices/accessories.js'));
const manifest = require(path.join(workspace, 'pages/devices/accessories.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const operations = ['update', 'backup', 'restore', 'erase', 'wipe'];
const catalog = {
  handlers: ['flipper.status', 'flipper.install', ...operations.map(op => 'flipper.' + op),
    'orbic.status', 'orbic.refresh', 'orbic.snapshot', 'orbic.dashboard', 'orbic.install',
    'orbic.report', 'orbic.export'].map(key => 'accessories.' + key),
  pages: ['accessories'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: ['madeHere'],
};
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const tools = { present: true, cli: true, source: 'local', control_ops: operations.map(op => ({ op })) };
const summary = {
  warning_classes: { High: 0, Medium: 1, Low: 2 },
  timeline: [
    { kind: 'report', start: '08:00 UTC', end: '08:12 UTC', daemon_version: '0.12.0',
      coverage: 'complete', warning_classes: { High: 0, Medium: 1, Low: 1 } },
    { kind: 'gap', start: '08:12 UTC', end: '08:15 UTC' },
    { kind: 'report', start: '08:15 UTC', end: '08:30 UTC', daemon_version: '0.12.0',
      coverage: 'incomplete', coverage_reasons: ['truncated'], warning_classes: { High: 0, Medium: 0, Low: 1 } },
  ],
};
const localReport = { name: 'recording-04', summary };
const offline = { flipperConnected: false, qflipper: { present: true, cli: true }, localReport };
const online = { flipperConnected: true, qflipper: tools, localReport,
  rayhunter: { installer_present: true, status: { running: true, reachable: true, version: '0.12.0' },
    conflict: { conflict: true } } };

test('registry classifies every operation and restricts writes, dashboard and local folders', () => {
  assert.equal(manifest.slug, 'accessories');
  const registry = createRegistry(snapshot, catalog);
  const current = { documentId: 'a', revision: 1, context: 'document', host: 'browser',
    role: 'viewer', capabilities: { madeHere: true } };
  assert.deepEqual(registry.commands.map(item => item.id).sort(), catalog.handlers.slice().sort());
  for (const item of registry.commands) {
    assert.equal(item.id, item.handler);
    assert.equal(item.confirmation, item.dangerClass.includes('READ') ? 'none' : 'required');
    assert.equal(!registry.reason(item.id, current),
      item.confirmation === 'none' && !item.id.endsWith('.dashboard'));
  }
  for (const op of operations) {
    const id = 'accessories.flipper.' + op;
    const folder = ['backup', 'restore'].includes(op);
    const event = { id, documentId: 'a', registryRevision: 'sample', revision: 1,
      request: folder ? { op, path: 'synthetic-folder' } : { op } };
    const operator = { ...current, role: 'operator' };
    assert.deepEqual(registry.resolve(event, operator).dangerClass,
      ['erase', 'wipe'].includes(op) ? ['ERASES'] : ['WRITES']);
    assert.throws(() => registry.resolve({ ...event, revision: 0 }, operator), /stale/);
    if (folder) assert.match(registry.reason(id, { ...operator, capabilities: {} }), /computer/);
  }
});

test('tool discovery and explicit operation support are independent of the USB link', () => {
  assert.equal(accessories.flipperStatus({ gui: true }), 'qFlipper GUI only');
  assert.match(accessories.flipperStatus({ present: false }), /not installed/);
  assert.match(accessories.flipperStatus({}), /unknown/);
  assert.match(accessories.operationReason(offline, 'backup'), /Disconnected/);
  assert.match(accessories.operationReason({ ...offline, flipperConnected: true }, 'wipe'), /unknown/);
  assert.match(accessories.operationReason(online, 'unlisted'), /does not list/);
  for (const op of operations) assert.equal(accessories.operationReason(online, op), '');
});

test('local report uses deduplicated totals, preserves gaps and escapes exported text', () => {
  const details = accessories.reportDetails(summary);
  assert.equal(details.coverage, 'Incomplete');
  assert.deepEqual(details.facts, [['Warnings', 3], ['High', 0], ['Medium', 1], ['Low', 2]]);
  assert.match(details.intervals[1], /Gap/);
  const html = accessories.localHtml({ ...summary, events: ['private-event'],
    timeline: [{ ...summary.timeline[0], start: '<script>' }] });
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>|private-event/);
  assert.match(html, /false positives/);
});

test('partial daemon reports distinguish missing evidence from measured zero', () => {
  const details = accessories.reportDetails({ counts: { warnings: 0, skipped: 2, by_level: { Low: 0 } },
    complete: false, coverage: 'truncated' });
  assert.match(details.coverage, /Incomplete.*truncated/);
  assert.deepEqual(Object.fromEntries(details.facts),
    { Warnings: 0, High: 'Unknown', Medium: 'Unknown', Low: 0, Informational: 'Unknown', Skipped: 2 });
});

test('tool success cannot verify device writes and failed operations keep their exit code', () => {
  assert.match(accessories.outcome('flipper.wipe', { ok: true, rc: 0, wrote: true }), /Uncertain write/);
  assert.match(accessories.outcome('orbic.install', { ok: false, rc: 2 }), /Failed.*exit 2.*Uncertain/);
  assert.doesNotMatch(accessories.outcome('flipper.backup', { ok: true }), /Uncertain/);
});

test('offline workspace, keyboard, commands, revocation and layout', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  await withOfflinePage(browser, { viewport: { width: 1280, height: 768 }, reducedMotion: 'reduce' },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'kit/run-bar', 'pages/devices/accessories']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/run-bar', 'pages/devices/accessories']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(({ snapshot, catalog, offline, online }) => {
        const initial = { documentId: 'sample', revision: 1, connected: true, host: 'browser',
          role: 'operator', synthetic: true, safety: null, capabilities: { madeHere: true }, session: 'Offline example',
          breadcrumb: 'Devices / Accessories', page: 'Accessories', accessories: offline,
          devices: [{ id: 'flipper', label: 'Flipper Zero', link: 'Disconnected' },
            { id: 'orbic', label: 'Orbic RC400L', link: 'Unknown' }],
          currentDevice: 'flipper', document: { file: 'recording-04' } };
        window.calls = [];
        window.events = [];
        window.exports = [];
        const frame = WorkspaceFrame.mount(document, { initial, fetch: async (url, options) => {
          calls.push(url === '/api/broadcast/intent' && JSON.parse(options.body).verb === 'stop_all'
            ? 'stop' : 'unexpected request');
          return { status: 200, json: async () => ({ results: [], skipped_boards: [] }) };
        } });
        const context = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          emit: event => events.push(event), stopAll: frame.requestStop,
          pickFolder: async () => window.folder || 'synthetic-folder', openDashboard: () => calls.push('dashboard'),
          async saveHtml(name, html) {
            window.exports.push({ name, html });
            if (window.writing) await new Promise(resolve => { window.saved = resolve; });
          },
          get: async url => {
            calls.push(url);
            if (window.delay) return new Promise(resolve => { window.respond = resolve; });
            if (window.blocked) throw { status: 403 };
            if (url === '/api/qflipper') return online.qflipper;
            if (url === '/api/rayhunter') return online.rayhunter;
            if (url === '/api/rayhunter/snapshot') return { transport: 'ok', recording: 'stopped',
              recording_name: 'demo', battery: { level: 0 } };
            if (url === '/api/rayhunter/report?name=demo') return { complete: false, coverage: 'limited',
              counts: { warnings: 1, by_level: { Medium: 1 }, informational: 3, skipped: 0 } };
            if (url === '/api/rayhunter/export?name=demo') return { html: '<p>Redacted example</p>' };
            throw Error(url);
          },
          post: async (url, request) => {
            calls.push([url, request.op, request.confirm === true]);
            return { op: request.op, rc: 0, ok: true, wrote: true, log: ['Synthetic output'] };
          },
        };
        window.view = WorkspaceRoutes.mountComponent(CCAccessories, document.querySelector('#document'), context);
        window.change = (revision, accessories = online, extra = {}) =>
          view.update({ ...context, revision, accessories, ...extra });
      }, { snapshot, catalog, offline, online });
      const content = page.locator('.accessories');
      const button = action => content.locator('[data-command="accessories.' + action + '"]');
      const press = key => page.keyboard.press(key);
      const focus = () => page.evaluate(() => document.activeElement.textContent);
      const fit = async () => assert.deepEqual(await page.evaluate(() => {
        const nodes = [document.documentElement, document.querySelector('main'),
          ...document.querySelectorAll('#document, .accessories, .accessories :is(button, section, dl, .acc-body, .acc-actions, dialog)')];
        return nodes.filter(node => node.clientWidth && node.scrollWidth > node.clientWidth)
          .map(node => node.className || node.tagName);
      }), []);
      assert.deepEqual(await page.evaluate(() => calls), []);
      assert.match(await content.innerText(), /Disconnected/);
      assert.match(await content.innerText(), /Capabilities unknown/);
      assert.ok(await button('flipper.wipe').isDisabled());
      await button('flipper.status').focus();
      await press('Tab');
      assert.equal(await focus(), 'Check status');
      await press('Tab');
      assert.equal(await focus(), 'Report');
      await press('Enter');
      assert.match(await content.innerText(), /Incomplete/);
      assert.match(await content.innerText(), /Gap/);
      assert.equal(await focus(), 'Report');
      await fit();
      if (process.env.ACCESSORIES_PROOF) fs.writeFileSync(process.env.ACCESSORIES_PROOF, await page.screenshot());
      await button('orbic.export').click();
      assert.match(await page.evaluate(() => window.exports[0].html), /Gap/);
      assert.deepEqual(await page.evaluate(() => calls), []);
      await button('flipper.status').click();
      await button('orbic.status').click();
      assert.match(await content.innerText(), /different device/);
      await button('orbic.refresh').click();
      await button('orbic.dashboard').click();
      await button('orbic.snapshot').click();
      assert.match(await content.innerText(), /Battery 0/);
      await page.getByLabel('Recording', { exact: true }).selectOption('device');
      await button('orbic.report').click();
      assert.match(await content.innerText(), /limited/);
      await page.evaluate(() => { window.writing = true; });
      await button('orbic.export').click();
      await page.waitForFunction(() => window.saved);
      await press('Control+Shift+F12');
      await page.evaluate(() => { window.writing = false; saved(); });
      assert.match(await content.innerText(), /Simulation complete/);
      await page.locator('#hide-results').click();
      assert.deepEqual(await page.evaluate(() => window.exports[1]),
        { name: 'rayhunter-report.html', html: '<p>Redacted example</p>' });
      assert.ok(await page.evaluate(() => calls.includes('dashboard')));

      await page.evaluate(() => { window.delay = true; });
      await button('orbic.export').click();
      await press('Control+Shift+F12');
      await page.evaluate(() => { window.delay = false; respond({ html: '<p>Redacted example</p>' }); });
      assert.equal(await page.evaluate(() => window.exports.length), 2);
      await page.locator('#hide-results').click();
      await page.evaluate(() => change(2));
      await button('flipper.wipe').focus();
      await press('Enter');
      assert.equal(await focus(), 'Cancel');
      await press('Shift+Tab');
      assert.equal(await focus(), 'STOP ALL');
      await press('Escape');
      assert.match(await focus(), /Wipe MCU flash/);
      await press('Enter');
      await press('Control+Shift+F12');
      assert.equal(await content.locator('dialog[open]').count(), 0);
      assert.deepEqual(await page.evaluate(() => calls.filter(c => c === 'stop' || Array.isArray(c))), ['stop', 'stop', 'stop']);
      await page.locator('#hide-results').click();
      for (const op of ['backup', 'restore']) {
        await page.evaluate(() => {
          window.folder = new Promise(resolve => { window.choose = resolve; });
        });
        await button('flipper.' + op).click();
        await press('Control+Shift+F12');
        await page.evaluate(() => { choose('synthetic-folder'); window.folder = null; });
        assert.equal(await content.locator('dialog[open]').count(), 0);
        assert.match(await content.innerText(), /Folder selection cancelled/);
        await page.locator('#hide-results').click();
      }
      for (const op of operations) {
        await button('flipper.' + op).click();
        assert.equal(await focus(), 'Cancel');
        await press('Tab');
        await press('Enter');
        assert.deepEqual(await page.evaluate(() => calls.at(-1)),
          ['/api/qflipper/control', op, op !== 'backup']);
        if (op !== 'backup') assert.match(await content.innerText(), /Uncertain write/);
      }
      await button('orbic.install').click();
      await page.getByLabel('Orbic admin password').fill('example-only');
      await press('Control+Enter');
      assert.equal(await focus(), 'Cancel');
      assert.match(await content.innerText(), /reboots/);
      await press('Tab');
      await press('Enter');
      assert.equal(await page.evaluate(() => calls.at(-1)[0]), '/api/rayhunter/install');
      assert.doesNotMatch(await page.evaluate(() => JSON.stringify(events) + document.body.innerText),
        /example-only|synthetic-folder/);
      await page.evaluate(() => change(3, { qflipper: { gui: true, can_provision: true } }));
      await button('flipper.install').click();
      await press('Tab');
      await press('Enter');
      assert.equal(await page.evaluate(() => calls.at(-1)[0]), '/api/qflipper/install');
      assert.match(await content.innerText(), /Synthetic output/);
      await page.evaluate(() => change(4));
      await button('flipper.erase').click();
      await page.evaluate(() => change(5));
      assert.equal(await content.locator('dialog[open]').count(), 0);
      await page.evaluate(() => { window.delay = true; view.invoke('orbic.refresh'); });
      await page.evaluate(data => {
        change(6, data, { role: 'viewer', connected: false });
        change(5);
        respond({ status: { version: 'stale', running: true } });
      }, offline);
      assert.equal(await button('flipper.wipe').isVisible(), false);
      await button('orbic.report').click();
      assert.doesNotMatch(await content.innerText(), /stale/);
      assert.match(await content.innerText(), /Gap/);
      for (const width of [1024, 640, 360]) {
        await page.setViewportSize({ width, height: 768 });
        await page.evaluate(() => { document.body.dataset.theme = 'light'; document.body.dataset.density = 'touch'; });
        await fit();
      }
      await page.emulateMedia({ forcedColors: 'active' });
      await page.evaluate(() => { document.querySelector('#document').style.zoom = '200%'; });
      await fit();
      await page.evaluate(() => { window.delay = false; window.blocked = true; change(7); });
      await page.evaluate(() => view.invoke('orbic.refresh'));
      assert.match(await content.innerText(), /Access denied/);
      assert.doesNotMatch(await content.textContent(), /recording-04/);
      await page.evaluate(() => view.destroy());
      assert.equal(await content.count(), 0);
    });
});
