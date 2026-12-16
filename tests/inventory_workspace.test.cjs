'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.join(__dirname, '../src/ui/web/workspace');
const extension = 'pages/devices/health/inventory';
const inventory = require(path.join(workspace, extension));
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const manifest = JSON.parse(read(extension + '.json'));
const health = JSON.parse(read('pages/devices/health.json'));
const seen = 1700000000;
const reading = (value, age_s) => ({ value, observed_at: seen - age_s, age_s });
const reports = {
  startup: 'USB-B', next_start: 'USB-B', observed_at: seen, expires_s: 60,
  ports: [
    { port: 'USB-A', owners: ['Web', 'Terminal'], readings: {
      power: reading(true, 2), battery: reading(84, 9), clock: reading('22:13:15', 5),
    } },
    { port: 'USB-B', owners: ['Drive'], readings: {
      power: reading(false, 8), battery: reading(null, 92), clock: reading(null, 92),
    } },
  ],
};

test('the script registers the extension declared for Health', () => {
  let registered;
  const WorkspaceRoutes = { registerExtension: (...args) => { registered = args; } };
  require('node:vm').runInNewContext(read(extension + '.js'), { WorkspaceRoutes });
  assert.equal(manifest.extends, health.slug);
  assert.deepEqual(registered.slice(0, 2), [health.slug, manifest.name]);
  assert.equal(typeof registered[2], 'function');
});

test('each measurement has its own timestamp and expiry', () => {
  assert.equal(inventory.display('battery', reading(0, 0), 0, 60).value, '0%');
  assert.equal(inventory.display('power', reading(false, 2), 0, 60).value, 'Absent');
  assert.equal(inventory.display('battery', reading(90, 56), 4, 60).value, 'Unknown');
  assert.equal(inventory.display('clock', undefined, 0, 60).value, 'Unknown');
  assert.equal(inventory.display('power', { value: true }, 0, 60).value, 'Unknown');
  assert.equal(inventory.display('battery', reading(null, 5), 0, 60).value, 'Unknown');
});

if (process.env.INVENTORY_PROOF) test('Home extension, offline keyboard and preference review', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./workspace/headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('<head>', '<head><base href="https://workspace.invalid/">')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const routes = JSON.parse(read('kit/routes.json'));
  const { name, title } = manifest;
  routes.modules = [{ slug: health.slug, page: health.page, panels: [{ name, title }],
    extensions: [extension + '.js'] }];
  const commands = [...health.commands, ...manifest.commands];
  const proof = await withOfflinePage(browser, { viewport: { width: 1366, height: 1024 } },
    { html, fixtures: {}, mount() {} }, async page => {
      await page.clock.install({ time: new Date((seen - 60) * 1000) });
      await page.clock.pauseAt(new Date(seen * 1000));
      for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'kit/dock', 'pages/devices/health']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', 'kit/dock',
        'pages/devices/health']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.route('https://workspace.invalid/work/assets/' + extension + '.js',
        route => route.fulfill({ contentType: 'text/javascript', body: read(extension + '.js') }));
      await page.evaluate(async ({ routes, commands, reports }) => {
        const devices = reports.ports.map(({ port }) => ({ port, id: port, label: port, connected: true }));
        const initial = { documentId: 'inventory', revision: 1, role: 'operator', host: 'browser',
          session: 'Offline replay', connected: true, devices, safety: { sure: false }, jobs: [] };
        WorkspaceFrame.mount(document, { initial });
        const registry = CCCommandRegistry.createRegistry({
          version: 1, commands, revision: 'fixture', disabled: {},
        }, { pages: ['inventory'], roles: ['viewer', 'operator'], contexts: ['document'],
          handlers: commands.map(c => c.handler), capabilities: [] });
        const replies = {
          '/api/system-health': { cpu_percent: 8, memory_percent: 44, disk_percent: 38,
            battery_percent: 71, gps: { has_fix: false } },
          '/api/devices': devices, '/api/health': { busy_ports: [], held_ports: [] },
          '/api/updates/install': { phase: 'idle' }, '/api/sdr/state': { available: true, active: 0, operations: [] },
          '/api/drive/sessions?cursor=0&limit=21': { rows: [] },
          '/api/health/inventory': reports,
        };
        window.writes = [];
        window.reads = [];
        window.context = { ...initial, registry, emit() {},
          get: async url => { reads.push(url); return structuredClone(replies[url]); },
          post: async (url, change) => {
            if (url === '/api/work/query') return { valid: true, revision: change.revision,
              total: devices.length, matched: devices.length, page: devices.map(CCHealth.row), nextCursor: null };
            writes.push([url, change]);
            reports.next_start = change.serial.default_port;
            return { ok: true, settings: change };
          } };
        const host = document.getElementById('document');
        window.router = WorkspaceRoutes.createRouter(routes);
        window.panel = await router.mountPage('health', CCHealth, host, context);
        await panel.ready;
      }, { routes, commands, reports });
      const panel = page.getByRole('region', { name: 'Top board and shared ports' });
      const text = () => panel.innerText();
      assert.match(await text(), /84%/);
      assert.match(await text(), /22:13:15/);
      assert.match(await text(), /92 s old/);
      assert.match(await text(), /Unknown/);
      assert.match(await text(), /Web.*Terminal/);
      assert.deepEqual(await page.evaluate(() => reads.filter(url => url === '/api/health/inventory')),
        ['/api/health/inventory']);
      assert.deepEqual(await page.evaluate(() => writes), []);
      const select = panel.getByRole('combobox');
      await select.focus();
      await page.keyboard.press('ArrowUp');
      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter');
      const dialog = page.getByRole('dialog');
      assert.match(await dialog.innerText(), /USB-A.*Web.*Terminal/s);
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      await page.keyboard.press('Escape');
      assert.deepEqual(await page.evaluate(() => writes), []);
      await page.keyboard.press('Enter');
      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter');
      assert.deepEqual(await page.evaluate(() => writes),
        [['/api/settings', { serial: { default_port: 'USB-A' } }]]);
      assert.match(await text(), /Pending.*USB-A/);
      assert.match(await text(), /USB-B/);
      assert.match(await text(), /Web.*Terminal/);
      await panel.evaluate(el => el.scrollIntoView({ block: 'end' }));
      const png = await page.screenshot();
      const before = await page.evaluate(() => reads);
      await page.clock.fastForward(61000);
      assert.deepEqual(await panel.locator('.health-metric strong').allTextContents(),
        Array(6).fill('Unknown'));
      assert.match(await text(), /Expired .*22:13:15 UTC/);
      assert.match(await text(), /Owner report expired/);
      assert.deepEqual(await page.evaluate(() => reads), before);
      await panel.getByRole('button', { name: 'Refresh reports' }).click();
      assert.match(await text(), /84%/);
      assert.deepEqual(await page.evaluate(() => reads), [...before, '/api/health/inventory']);
      await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
      await page.setViewportSize({ width: 480, height: 800 });
      assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
      await page.evaluate(() => panel.update({ revision: 2, documentId: 'inventory', connected: false }));
      assert.doesNotMatch(await text(), /84%/);
      assert.match(await text(), /Offline/);
      await page.evaluate(() => panel.update({ revision: 3, documentId: 'inventory', connected: true,
        role: 'viewer', get: async url => {
          const data = await context.get(url);
          return url === '/api/health/inventory'
            ? { ...data, startup: null, next_start: '', run_only: true } : data;
        } }));
      assert.ok(await select.isDisabled());
      assert.match(await text(), /At startup · Unknown/);
      assert.match(await text(), /Next start unconfirmed/);
      await page.evaluate(async () => {
        const pending = panel.update({ revision: 4, documentId: 'inventory',
          get: url => url === '/api/health/inventory'
            ? new Promise(resolve => { window.reply = resolve; }) : context.get(url) });
        await panel.update({ revision: 5, documentId: 'inventory', denied: true });
        reply(await context.get('/api/health/inventory'));
        await pending;
      });
      assert.doesNotMatch(await text(), /USB-A/);
      await page.evaluate(() => panel.destroy());
      assert.equal(await panel.count(), 0);
      await page.emulateMedia({ forcedColors: 'none', colorScheme: 'light' });
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.evaluate(async () => {
        document.body.dataset.theme = 'light';
        document.body.style.zoom = '200%';
        window.dock = WorkspaceRoutes.mountComponent(CCDock, document.getElementById('dock'), context);
        window.panel = await router.mountPage('health', CCHealth, document.getElementById('document'),
          context, dock);
        await panel.ready;
      });
      const tab = page.getByRole('tab', { name: manifest.title });
      await tab.click();
      assert.match(await text(), /84%/);
      await select.focus();
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('Tab');
      await page.keyboard.press('Enter');
      assert.match(await dialog.innerText(), /USB-B.*Drive/s);
      await page.keyboard.press('Escape');
      assert.equal(await tab.getAttribute('aria-selected'), 'true');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Save preference · WRITES');
      await page.keyboard.press('Enter');
      await page.evaluate(() => panel.destroy());
      assert.equal(await dialog.count(), 0);
      assert.equal(await tab.count(), 0);
      assert.equal(await page.evaluate(() => writes.length), 1);
      await page.evaluate(() => dock.destroy());
      return png;
    });
  fs.writeFileSync(process.env.INVENTORY_PROOF, proof);
});
