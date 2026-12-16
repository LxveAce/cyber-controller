'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const health = require(path.join(workspace, 'pages/devices/health.js'));
const manifest = require(path.join(workspace, 'pages/devices/health.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));

const handlers = ['refresh', 'files', 'drive', 'decoders', 'spectrum', 'receiver',
  'updates', 'os', 'hardware', 'home', 'dismiss', 'recovery'].map(name => 'health.' + name);
const catalog = { pages: ['inventory'], contexts: ['document'], roles: ['viewer', 'operator'],
  handlers, capabilities: [] };
const snapshot = { version: 1, commands: manifest.commands, revision: 'sample', disabled: {} };

const devices = [
  { port: 'USB A', connected: true, firmware: 'Receiver 2.1', uptime: 640, signal_strength: -58,
    last_seen: '09:41:20', readiness: { label: 'Ready', summary: 'Receiving data' }, link: { vbus: true } },
  { port: 'USB B', connected: true, firmware: 'Tracker 1.4', health: 'no-reply',
    readiness: { label: 'No reply', summary: 'Check the connection' } },
  { port: 'USB C', connected: false, firmware: 'Relay 1.2', readiness: { label: 'Disconnected' } },
];
const host = { cpu_percent: 0, memory_percent: 50, memory_used_mb: 4096, memory_total_mb: 8192,
  disk_percent: 32, disk_used_gb: 80, disk_total_gb: 250, battery_percent: 12,
  gps: { has_fix: false, stale: true, age_s: 74 } };
const ports = { busy_ports: ['USB A'], held_ports: ['USB B'] };
const scanners = { available: true, links: [{ port: 'USB A', node_id: 'node' }],
  nodes: [{ id: 'node', link_state: 'lost', last_heard_at: 15 }], candidates: [] };
const radio = { available: true, active: 2, owners: { SDR: 'job' },
  operations: [{ kind: 'spectrum', receiver_id: 'SDR' }, { kind: 'check', receiver_id: 'RX' }] };
const saved = [{ id: 'drive-07', origin: 'recovered', state: 'incomplete' },
  { id: 'drive-08', origin: 'live', state: 'running' }];

test('Inventory owns the health pane and its read-only commands', () => {
  assert.equal(routes.stages[0].pages.find(p => p.slug === 'inventory').panes.health, manifest.slug);
  assert.equal(manifest.page, 'inventory');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), handlers.slice().sort());
  const router = createRouter(routes, { authorize: () => true });
  for (const command of registry.commands) {
    assert.deepEqual(command.dangerClass, ['READ']);
    const ctx = { context: 'document', host: 'browser', role: 'viewer' };
    assert.equal(registry.reason(command.id, ctx), null);
    assert.ok(registry.reason(command.id, { ...ctx, role: 'guest' }));
  }
  for (const address of Object.values(health.destinations)) assert.equal(router.resolve(address).href, address);
});

test('stale GPS takes priority over fix flags, and uncertainty keeps the reason', () => {
  assert.match(health.gps(host.gps), /Stale fix.*74 s/);
  assert.match(health.gps({ ...host.gps, has_fix: true, sure: true }), /Stale/);
  assert.match(health.gps({ has_fix: true, sure: false, why: 'Sources disagree' }), /Uncertain.*Sources disagree/);
  assert.match(health.gps({ has_fix: true, sure: true, age_s: 0, port: 'USB A' }), /Fix acquired.*USB A.*0 s/);
  assert.equal(health.gps({ has_fix: false }), 'No Fix');
  assert.equal(health.gps(null), 'Unknown');
});

test('host readings preserve measured zero, absent battery, stale CPU and capacity', () => {
  const metric = (change, name) => health.metrics({ ...host, ...change }).find(m => m.label === name);
  assert.equal(metric({}, 'CPU').value, '0%');
  assert.equal(metric({ cpu_stale: true }, 'CPU').value, 'Stale');
  assert.equal(metric({ battery_percent: 0 }, 'Battery').value, '0%');
  assert.equal(metric({}, 'Battery').tone, 'ws-danger');
  assert.equal(metric({ battery_percent: null }, 'Battery').value, 'Unknown');
  assert.equal(metric({ battery_percent: 101 }, 'Battery').value, 'Unknown');
  assert.equal(metric({}, 'RAM').detail, '4096 / 8192 MB');
  assert.equal(metric({}, 'Disk').detail, '80 / 250 GB');
});

test('recovery excludes the active drive and never guesses when live state is missing', () => {
  const active = { active: true, session: { id: 'drive-08' } };
  assert.deepEqual(health.recovery(saved, active).ids, ['drive-07']);
  assert.deepEqual(health.recovery(saved, { active: false }).ids, ['drive-07', 'drive-08']);
  assert.deepEqual(health.recovery(saved, null).ids, ['drive-07']);
  assert.equal(health.recovery(saved, null).pending, true);
  assert.equal(health.recovery(saved, { active: true }).pending, true);
  assert.equal(health.recovery([{ state: 'other' }], active).available, false);
  assert.match(health.recovery([], null).summary, /No saved drives/);
  assert.equal(health.recovery([...Array(20).fill({ state: 'stopped' }), ...saved], active).ids.length, 0);
});

test('one port retains board, power and scanner evidence without declaring a free port', () => {
  const lines = health.connections(devices, ports, scanners, radio, null);
  const shared = lines.filter(line => line.startsWith('USB A'));
  assert.equal(shared.length, 1);
  assert.match(shared[0], /Connected.*USB power present.*board job.*scanner.*link lost/i);
  assert.ok(lines.some(line => /USB B.*no reply.*may still hold/i.test(line)));
  assert.ok(lines.some(line => /SDR.*spectrum/.test(line)));
  assert.ok(!lines.some(line => /reservations unavailable/i.test(line)));
  assert.match(health.connections(null, null, null, null, null).join(' '), /reservations unavailable/);
  const row = health.row({ ...devices[0], serial_number: 'private', signal_strength: 0 });
  assert.equal(row['device.signal'], 0);
  assert.equal(health.row(devices[1])['device.uptime'], null);
  assert.ok(!JSON.stringify(row).includes('private'));
});

if (process.env.HEALTH_PROOF) test('offline shell, keyboard, routes, overflow and snapshot lifecycle', async t => {
  const { withOfflinePage } = require('./headless.cjs');
  const { chromium } = require('playwright-core');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const replies = {
    '/api/devices': devices, '/api/health': ports, '/api/system-health': host,
    '/api/drive/sessions?cursor=0&limit=21': { rows: saved },
    '/api/drive/state': { active: true, session: { id: 'drive-08' } },
    '/api/sdr/state': radio, '/api/scanners/state': scanners,
    '/api/hostradio/state?brief=1': { wifi: { available: true }, ble: { available: true },
      deepscan: { available: false }, health: { restoration_uncertain: true } },
    '/api/updates/install': { phase: 'staged' },
    '/api/logs': { launcher_faults: [{ at: 100, stage: 'desktop', detail: 'private' }] },
  };
  const proof = await withOfflinePage(browser, { viewport: { width: 1536, height: 864 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/health']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', 'pages/devices/health']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ replies, snapshot, catalog, routes }) => {
        const initial = { documentId: 'inventory', revision: 1, connected: true, host: 'browser',
          role: 'operator', session: 'Offline sample', osPhase: 'paused', jobs: [],
          devices: replies['/api/devices'].map(d => ({ id: d.port, label: d.port })),
          safety: { sure: false } };
        WorkspaceFrame.mount(document, { initial });
        window.data = replies;
        window.visits = [];
        window.reads = [];
        window.queries = [];
        window.events = [];
        const context = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          router: WorkspaceRoutes.createRouter(routes, { authorize: () => true }),
          navigate: href => visits.push(href), emit: event => events.push(event),
          get: async url => {
            reads.push(url);
            if (window.delay && url === '/api/system-health') return new Promise(r => { window.late = r; });
            return data[url];
          },
          post: async (url, body) => {
            queries.push({ url, body });
            const rows = data['/api/devices'].map(CCHealth.row);
            return { valid: true, revision: body.revision, total: rows.length, matched: rows.length,
              page: rows, nextCursor: null };
          } };
        window.view = WorkspaceRoutes.mountComponent(CCHealth, document.querySelector('#document'), context);
        await view.ready;
        window.change = (revision, more = {}) => view.update({ ...context, revision, ...more });
      }, { replies, snapshot, catalog, routes });
      const root = page.locator('#document');
      const button = name => root.getByRole('button', { name, exact: true });
      const fit = async () => assert.deepEqual(await page.evaluate(() => {
        const elements = [document.documentElement, document.querySelector('#document'),
          ...document.querySelectorAll('.health :is(button, summary, p, .health-section, .health-metric)')];
        return elements.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
          .map(el => el.className || el.tagName);
      }), []);
      assert.match(await root.innerText(), /Stale fix.*74 s/);
      assert.match(await root.innerText(), /drive-07/);
      assert.doesNotMatch(await root.innerText(), /drive-08/);
      await button('Refresh').focus();
      await page.keyboard.press('Tab');
      assert.match(await page.evaluate(() => document.activeElement.textContent), /^Startup recovery/);
      await page.keyboard.press('Tab');
      assert.equal(await button('Review drive files').evaluate(b => b.matches(':focus-visible')), true);
      await page.keyboard.press('Enter');
      assert.deepEqual(await page.evaluate(() => visits), ['/work/capture/library']);
      await root.locator('summary').filter({ hasText: 'Accessories and connections' }).focus();
      await page.keyboard.press('Space');
      await root.getByText(/USB A.*board job/).waitFor();
      await fit();
      const png = await page.screenshot();
      await root.getByRole('gridcell', { name: 'USB A' }).focus();
      await page.keyboard.press('ArrowDown');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'USB B');
      await root.locator('summary').filter({ hasText: 'Fault history' }).click();
      await root.getByText(/Desktop window/).waitFor();
      assert.doesNotMatch(await root.innerText(), /private/);
      await page.evaluate(() => window.dispatchEvent(new Event('error')));
      await button('Return to Home').click();
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Home');
      for (const name of ['Check drive status', 'Active decoders', 'Spectrum sweep', 'Receiver check',
        'Update notice', 'Check OS status', 'View Drive hardware']) await button(name).click();
      assert.deepEqual(await page.evaluate(() => visits.slice(1)), [
        '/work/capture/drive', '/work/capture/decoders', '/work/scan/spectrum',
        '/work/devices/receivers', '/work/settings/updates', '/work/devices/os-images',
        '/work/capture/drive?pane=inputs']);
      await page.setViewportSize({ width: 512, height: 384 });
      await page.evaluate(() => { document.body.dataset.theme = 'light'; });
      await fit();
      await button('Dismiss').click();
      assert.equal(await button('Review drive files').count(), 0);
      await page.evaluate(() => {
        window.delay = true;
        window.first = change(2);
        window.delay = false;
        data['/api/system-health'] = { gps: { has_fix: false }, battery_percent: null };
        data['/api/drive/state'] = null;
        data['/api/devices'] = [];
        return change(3);
      });
      await page.evaluate(() => { late({ battery_percent: 99 }); return first; });
      assert.match(await root.innerText(), /No Fix/);
      assert.match(await root.innerText(), /No connected devices/);
      assert.match(await root.innerText(), /pending/i);
      assert.doesNotMatch(await root.innerText(), /99%/);
      await button('Open recovery').click();
      assert.match(await page.evaluate(() => document.activeElement.textContent), /^Startup recovery/);
      await page.evaluate(() => change(4, { connected: false }));
      assert.match(await root.innerText(), /Stale/);
      await page.evaluate(() => change(5, { denied: true }));
      assert.doesNotMatch(await root.innerText(), /USB A|drive-07|Desktop window/);
      const calls = await page.evaluate(() => ({ reads, queries }));
      assert.ok(calls.reads.every(url => Object.hasOwn(replies, url)));
      assert.equal(calls.queries[0].body.tableRef, 'health');
      assert.ok(calls.queries.every(q => q.url === '/api/work/query'));
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return png;
    });
  fs.writeFileSync(process.env.HEALTH_PROOF, proof, { flag: 'wx' });
});
