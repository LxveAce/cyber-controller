'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const vm = require('node:vm');
const { fakeDocument } = require('./fake_dom.cjs');
const { createHarness } = require('./workspace/harness.cjs');
const { withOfflinePage } = require('./workspace/headless.cjs');
const workspace = path.resolve(__dirname, '../src/ui/web/workspace');
const manifest = require(path.join(workspace, 'pages/devices/lora.json'));
const extension = require(path.join(workspace, 'pages/devices/lora/lo-ra-health.json'));
const script = 'pages/devices/lora/lo-ra-health.js';
const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');

const state = {
  available: true, running: true, radio_id: 'lora:1-4', country: 'US', networks: ['longfast'],
  reason: 'Reception paused. Selected radio absent.', nodes: 4, packets: 28, dropped: 0,
  turns: [{ network: 'meshtastic', label: 'LongFast', freq_hz: 906875000, dwell_s: 0 }],
  health: { phase: 'paused', losses: 1, resumes: 0, attempts: 1, limit: 3, rssi_dbm: -81, snr_db: 0,
    counters: { crc_errors: 2, header_errors: 0, empty_buffers: 1, received: 28, rx_timeouts: null } },
};
const routes = {
  'GET /api/lora/state': { body: state },
  'GET /api/lora/nodes?cursor=0&limit=500': { status: 503, body: {} },
  'GET /api/lora/radios?cursor=0&limit=500': { body: { rows: [{ id: 'lora:1-7', label: 'USB receiver B' }] } },
  'POST /api/lora/listen/stop': { body: { ok: true } },
};

function panel(get) {
  let mount;
  vm.runInNewContext(read(script), { WorkspaceRoutes: {
    registerExtension(slug, name, fn) {
      assert.equal(slug, manifest.slug);
      assert.equal(name, extension.name);
      mount = fn;
    },
  } });
  const root = fakeDocument().createElement('div');
  const view = mount(root, { documentId: 'radio', revision: 1, connected: false, get,
    registry: { reason: () => null } });
  return { root, view };
}

test('one offline status snapshot keeps measured zero separate from missing evidence', async () => {
  const harness = createHarness({ routes });
  const { root, view } = panel(async url => (await harness.fetch(url)).json());
  assert.match(root.textContent, /Reconnect/);
  await view.update({ documentId: 'radio', revision: 2, connected: true });
  assert.match(root.textContent, /Last signal-to-noise ratio0 dB/);
  assert.match(root.textContent, /Header errors0CRC errors2Receive timeoutsUnknownEmpty buffers1Retries used1 of 3/);
  assert.match(root.textContent, /Selected radio absent/);
  assert.match(root.textContent, /Stop listening cancels recovery/);
  assert.match(root.textContent, /will not be resent/);
  await view.update({ documentId: 'radio', revision: 3, denied: true });
  await view.update({ documentId: 'radio', revision: 2, denied: false });
  assert.doesNotMatch(root.textContent, /CRC errors/);
  assert.match(root.textContent, /Access denied/);
  assert.deepEqual(harness.calls.map(call => call.key), ['GET /api/lora/state']);
});

test('unavailable counters and drive ownership do not suggest a standalone stop', async () => {
  const { root, view } = panel(async () => ({ available: true, session_id: 0,
    health: { phase: 'paused', rssi_dbm: Infinity, counters: { crc_errors: -1, received: false } } }));
  await view.update({ documentId: 'radio', revision: 2, connected: true });
  assert.match(root.textContent, /Drive controls/);
  assert.doesNotMatch(root.textContent, /Stop listening/);
  assert.match(root.textContent, /CRC errorsUnknown/);
  assert.match(root.textContent, /Received framesUnknown/);
});

test('a late reply cannot overwrite a newer revision or restore a closed panel', async () => {
  let reply;
  const { root, view } = panel(() => new Promise(resolve => { reply = resolve; }));
  const first = view.update({ documentId: 'radio', revision: 2, connected: true });
  const late = reply;
  const current = view.update({ documentId: 'radio', revision: 3 });
  reply({ available: false });
  await current;
  late(state);
  await first;
  assert.match(root.textContent, /Radio health unavailable/);
  assert.doesNotMatch(root.textContent, /CRC errors/);
  const loading = view.update({ documentId: 'radio', revision: 4 });
  view.unmount();
  reply(state);
  await loading;
  assert.equal(root.textContent, '');
});

const proof = process.env.LORA_HEALTH_PROOF;
if (proof || process.env.KIT_HEADLESS) test('keyboard cancellation, selection and offline recovery', async t => {
  const { chromium } = require('playwright-core');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('<head>', '<head><base href="https://workspace.invalid/">')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const fixture = { html, fixtures: { routes }, mount(harness) { window.offline = harness; } };
  const catalog = JSON.parse(read('kit/routes.json'));
  catalog.modules = [{ slug: manifest.slug, page: manifest.page, extensions: [script],
    panels: [{ name: extension.name, title: extension.title }] }];
  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce' }, fixture, async page => {
    for (const name of ['kit/tokens', 'kit/frame', 'pages/devices/lora']) {
      await page.addStyleTag({ content: read(name + '.css') });
    }
    await page.route('https://workspace.invalid/work/assets/' + script, route =>
      route.fulfill({ contentType: 'text/javascript', body: read(script) }));
    for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'pages/devices/lora']) {
      await page.addScriptTag({ content: read(name + '.js') });
    }
    await page.evaluate(async ({ commands, routes }) => {
      const catalog = { pages: ['lora'], contexts: ['document'], capabilities: [], roles: ['operator', 'viewer'],
        handlers: commands.map(command => command.handler) };
      const registry = CCCommandRegistry.createRegistry({ version: 1, commands, revision: 'test', disabled: {} }, catalog);
      const initial = { documentId: 'radio', revision: 1, role: 'operator', host: 'browser', connected: true,
        session: 'Offline sample', page: 'LoRa', breadcrumb: 'Devices / LoRa',
        jobs: [{ active: true, tx: false }], devices: [],
        recordings: 0, warnings: 1, age: 0, document: { shown: 28, total: 28, selected: 0, dropped: 0 },
        safety: { sure: false } };
      WorkspaceFrame.mount(document, { initial });
      const context = { ...initial, registry, emit() {}, copy() {},
        async get(url) {
          const response = await offline.fetch(url);
          if (!response.ok) throw response;
          const data = await response.json();
          if (url !== '/api/lora/state') return data;
          if (window.stopped) return { ...data, running: false, reason: '',
            health: { ...data.health, phase: 'selection' } };
          if (window.resumed) return { ...data, current: data.turns[0], radio_id: 'lora:1-9',
            reason: '', health: { ...data.health, resumes: 1, phase: 'listening' } };
          return { ...data, current: null };
        },
        async post(url) {
          const result = await (await offline.fetch(url, { method: 'POST' })).json();
          window.stopped = true;
          return result;
        } };
      const router = WorkspaceRoutes.createRouter(routes);
      const { slug } = router.resolve('/work/devices/lora');
      const original = CCLora;
      window.view = await router.mountPage(slug, CCLora, document.querySelector('#document'), context);
      if (original !== CCLora) throw Error('Host renderer replaced');
      await view.ready;
    }, { commands: manifest.commands, routes: catalog });

    const health = page.getByRole('region', { name: 'Radio health' });
    assert.match(await health.innerText(), /Retrying lora:1-4 only/);
    assert.match(await health.innerText(), /Receive timeouts\s+Unknown/);
    assert.match(await health.innerText(), /CRC errors\s+2/);
    assert.equal(await page.locator('.lr-current').count(), 0);
    const tab = page.getByRole('tab', { name: 'Radio', exact: true });
    await tab.focus();
    await page.keyboard.press('End');
    assert.equal(await page.getByRole('tab', { name: 'Nodes' }).getAttribute('aria-selected'), 'true');
    await page.keyboard.press('Home');
    assert.equal(await health.isVisible(), true);
    const stop = page.getByRole('button', { name: 'Stop listening', exact: true });
    await stop.focus();
    assert.equal(await stop.isEnabled(), true);
    const image = await page.screenshot();
    await page.evaluate(() => { window.resumed = true; });
    const refresh = health.getByRole('button', { name: 'Refresh health' });
    await refresh.focus();
    await page.keyboard.press('Enter');
    await health.getByText(/Reception resumed on lora:1-9/).waitFor();
    await page.evaluate(() => view.update({ documentId: 'radio', revision: 2 }));
    assert.match(await health.innerText(), /Reception resumed on lora:1-9/);
    assert.equal(await page.locator('.lr-current').count(), 1);
    await page.evaluate(async () => {
      window.resumed = false;
      await view.update({ documentId: 'radio', revision: 3 });
    });
    await stop.focus();
    await page.keyboard.press('Shift+F5');
    await page.getByText('Stop requested.', { exact: true }).waitFor();
    await page.evaluate(() => view.update({ documentId: 'radio', revision: 4 }));
    await health.getByText(/Choose a USB radio/).waitFor();
    assert.equal(await page.getByRole('button', { name: 'Listen', exact: true }).isEnabled(), false);
    await page.setViewportSize({ width: 600, height: 800 });
    assert.equal(await health.evaluate(el => el.scrollWidth <= el.clientWidth), true);
    await page.emulateMedia({ forcedColors: 'active' });
    await page.evaluate(() => { document.body.dataset.theme = 'light'; document.body.style.zoom = '200%'; });
    assert.equal(await health.evaluate(el => el.scrollWidth <= el.clientWidth), true);
    await page.evaluate(() => view.update({ documentId: 'radio', revision: 5, connected: false }));
    assert.doesNotMatch(await health.innerText(), /CRC errors|Retrying/);
    assert.match(await health.innerText(), /unknown/);
    assert.deepEqual(await page.evaluate(() => offline.calls.filter(c => c.key.startsWith('POST'))),
      [{ key: 'POST /api/lora/listen/stop', at: 0 }]);
    await page.evaluate(() => view.destroy());
    assert.equal(await health.count(), 0);
    return image;
  });
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
