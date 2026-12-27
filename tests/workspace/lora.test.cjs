'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/devices/lora.json'));
const lora = require(path.join(workspace, 'pages/devices/lora.js'));
const catalog = { pages: ['lora'], contexts: ['document'], capabilities: ['local'], roles: ['operator', 'viewer'],
  handlers: ['lora.refresh', 'lora.listen', 'lora.stop'] };
const commands = require('./declared_items.json').commands.filter(c => catalog.handlers.includes(c.id));
const snapshot = { version: manifest.version, revision: 'sample', commands, disabled: {} };
const options = { radio_id: 'lora:2-9', country: 'CA', networks: ['longfast'], lorawan: true };

test('Devices route keeps both legacy tabs and leaves the scan entry alone', () => {
  const router = createRouter(routes);
  assert.equal(router.resolve('/work/devices/lora').slug, manifest.slug);
  for (const subtab of ['lora-radio', 'lora-nodes']) {
    const location = router.resolve('/reform#subtab-' + subtab);
    assert.equal(location.slug, 'lora');
    assert.equal(location.subtab, subtab);
  }
  assert.equal(router.resolve('/reform#lora').slug, 'lora-packets');
});

test('registry checks role, revision and typed plan before opening a listener', () => {
  const registry = createRegistry(snapshot, catalog);
  const access = { documentId: 'radio', revision: 1, role: 'viewer', host: 'webview', context: 'document' };
  assert.equal(registry.reason('lora.refresh', access), null);
  for (const id of ['lora.listen', 'lora.stop']) assert.ok(registry.reason(id, access));
  const operator = { ...access, role: 'operator', capabilities: { local: true } };
  const request = { radio: 'a'.repeat(32), country: 'CA', plan: 'longfast', lorawan: true };
  const event = { id: 'lora.listen', documentId: 'radio', revision: 1, registryRevision: 'sample', request };
  assert.deepEqual(registry.resolve(event, operator).dangerClass, ['WRITES']);
  assert.deepEqual(registry.resolve({ ...event, id: 'lora.stop', request: {} }, operator).dangerClass, ['STOP']);
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, operator), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: options }, operator), /request/);
});

test('literal request admits one plan and an explicit radio choice only', () => {
  assert.deepEqual(lora.parseLine(JSON.stringify(options)), options);
  for (const change of [{ radio_id: '' }, { radio_id: 'other' }, { country: '123' }, { networks: ['fake'] },
    { networks: ['longfast', 'all'] }, { extra: true }, { lorawan: 'false' }]) {
    assert.equal(lora.parseLine(JSON.stringify({ ...options, ...change })), null);
  }
  assert.equal(lora.parseLine('{'), null);
});

test('listening status separates ownership, loss, off and missing evidence', () => {
  const state = { available: true, running: true, radio_id: options.radio_id };
  assert.equal(lora.listeningStatus(state), 'Listening · lora:2-9');
  assert.match(lora.listeningStatus({ ...state, session_id: 0, waiting_for_fix: true }), /Drive listening.*Waiting/);
  assert.match(lora.listeningStatus({ ...state, running: false, reason: 'reception failed' }, true),
    /Listener lost.*reception failed/);
  assert.equal(lora.listeningStatus({ available: true, running: false }), 'Off');
  assert.equal(lora.listeningStatus({ available: true }), 'Unknown');
  assert.match(lora.listeningStatus({ available: false }), /unavailable/);
});

test('node identity includes the network and preserves measured zeroes', () => {
  const peer = { network: 'meshcore', node_id: 'abc', best: { rssi: 0, snr: 0, hops: 0 }, last_seen: 5 };
  const row = lora.peerRow(peer, 5000);
  assert.deepEqual(Object.keys(row).sort(), lora.fields.map(f => f.id).sort());
  assert.equal(row['peer.hops'], 'Direct');
  assert.equal(row['peer.signal'], '0 dBm · 0 dB SNR');
  assert.equal(row['peer.age'], '0 s');
  const missing = lora.peerRow({ network: 'meshtastic', node_id: 'abc' });
  assert.notEqual(row['peer.key'], missing['peer.key']);
  for (const field of ['hops', 'signal', 'age']) assert.equal(missing['peer.' + field], null);
});

test('offline shell handles keyboard, listener changes, peer details and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/lora']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/grid', 'kit/frame', 'pages/devices/lora']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ snapshot, catalog }) => {
        window.radios = [{ id: 'lora:2-8', label: 'Receiver A' }, { id: 'lora:2-9', label: 'Receiver B' }];
        const turns = [
          { network: 'meshtastic', label: 'LongFast', freq_hz: 906875000, dwell_s: 10, receive_only: true },
          { network: 'lorawan', label: 'Uplink', freq_hz: 903900000, dwell_s: 5, receive_only: true },
        ];
        window.state = { available: true, running: false, country: 'US', networks: ['all'], lorawan: false,
          turns, current: turns[0], nodes: 2, packets: 18, dropped: 0 };
        const peer = { network: 'meshtastic', origin: 'air', first_seen: 12, last_seen: 32, heard: 3,
          reported: { lat: 0, lon: 0 }, best: { hops: 0, rssi: -78, snr: 5 } };
        window.peers = [{ ...peer, node_id: '11111111', name: '<b>North</b>' },
          { ...peer, node_id: '22222222', name: 'South', via_mqtt: true }];
        window.calls = [];
        window.events = [];
        const initial = { documentId: 'sample', revision: 1, connected: true, role: 'operator', host: 'browser',
          session: 'Offline sample', page: 'LoRa', breadcrumb: 'Devices / LoRa', jobs: [], devices: radios,
          currentDevice: radios[1].id, recordings: 0, warnings: 0, age: 0, document: { shown: 2, total: 2,
            selected: 1, dropped: 0 }, safety: { sure: false } };
        WorkspaceFrame.mount(document, { initial });
        let revision = initial.revision;
        const context = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          emit: event => events.push(event), copy: text => { window.copied = text; },
          async get(url) {
            if (url === '/api/lora/state') {
              if (window.delay) return new Promise(resolve => { window.reply = resolve; });
              if (window.fail) throw { status: 503 };
              return structuredClone(state);
            }
            if (url === '/api/lora/radios?cursor=0&limit=500') return { rows: radios };
            if (url === '/api/lora/nodes?cursor=0&limit=500') return { rows: peers, dropped: 2 };
            throw Error(url);
          },
          async post(url, data) {
            if (url === '/api/work/query') {
              if (data.tableRef !== 'lora.nodes' || data.cursor !== null) throw Error('Wrong query');
              if (window.denyQuery) return { status: 'denied' };
              const rows = data.expression ? [] : peers.map(p => CCLora.peerRow(p, 38000));
              return { valid: true, page: rows, revision: data.revision, total: peers.length,
                matched: rows.length, nextCursor: null };
            }
            calls.push([url, data]);
            if (window.refused) return { ok: false, reason: 'Receiver busy' };
            if (url === '/api/lora/listen') Object.assign(state, data, { running: true, reason: '' });
            else if (url === '/api/lora/listen/stop') state.running = false;
            else throw Error(url);
            return { ok: true };
          } };
        window.view = WorkspaceRoutes.mountComponent(CCLora, document.querySelector('#document'), context);
        window.update = extra => view.update({ documentId: 'sample', revision: ++revision, ...extra });
        await view.ready;
      }, { snapshot: { ...snapshot, commands: commands.map(command => command.id !== 'lora.listen' ? command :
        { ...command, dangerClass: ['READ'], confirmation: 'none', prerequisites: [],
          requestSchema: { radio_id: 'string', country: 'string', plan: 'string', lorawan: 'boolean' } }) }, catalog });

      const panel = page.locator('.lora');
      const button = name => panel.getByRole('button', { name, exact: true });
      const usb = panel.getByLabel('USB radio');
      const status = panel.getByRole('status', { name: 'Listening status' });
      const listen = button('Listen'), stop = button('Stop listening');
      const radio = panel.getByRole('tab', { name: 'Radio' });
      const line = panel.getByLabel('Literal request');
      const calls = () => page.evaluate(() => calls);
      async function layout(width, height, theme, zoom = 1) {
        await page.setViewportSize({ width, height });
        await page.evaluate(({ theme, zoom }) => {
          document.body.dataset.theme = theme;
          document.querySelector('#document').style.zoom = zoom;
        }, { theme, zoom });
        assert.deepEqual(await page.evaluate(() => {
          const roots = [document.documentElement, document.querySelector('main'), document.querySelector('.lora'),
            ...document.querySelectorAll('.lora .lr-line, .lora [role=tabpanel]')];
          return roots.filter(el => el.scrollWidth > el.clientWidth).map(el => el.className || el.tagName);
        }), [], 'overflow at ' + width + ' / ' + zoom);
      }
      assert.equal(await usb.inputValue(), options.radio_id);
      await radio.focus();
      await page.keyboard.press('Tab');
      assert.equal(await button('Refresh').evaluate(el => el.matches(':focus-visible')), true);
      await page.keyboard.press('Tab');
      assert.equal(await usb.evaluate(el => el === document.activeElement), true);
      await panel.getByLabel('Country code').fill('ca');
      await panel.getByRole('combobox', { name: 'Plan', exact: true }).selectOption('longfast');
      await panel.getByLabel('LoRaWAN').check();
      assert.deepEqual(JSON.parse(await line.inputValue()), options);
      await button('Copy').click();
      assert.deepEqual(await page.evaluate(() => JSON.parse(copied)), options);
      await line.fill('{}');
      assert.ok(await listen.isDisabled());
      await line.fill(JSON.stringify(options));
      await listen.press('Enter');
      assert.deepEqual(await calls(), [['/api/lora/listen', options]]);
      assert.equal(await status.textContent(), 'Listening · lora:2-9');
      assert.ok(await usb.isDisabled());
      assert.match(await panel.textContent(), /Now · Meshtastic.*Receive only/);
      await layout(1024, 768, 'light');
      await layout(640, 768, 'dark');
      await page.emulateMedia({ forcedColors: 'active' });
      await layout(1024, 768, 'light', 2);
      await page.emulateMedia({ forcedColors: 'none' });
      await layout(1440, 900, 'dark');
      await stop.focus();
      const png = await page.screenshot();
      await stop.press('Shift+F5');
      assert.equal(await status.textContent(), 'Off · lora:2-9');
      assert.deepEqual((await calls())[1], ['/api/lora/listen/stop', {}]);
      await panel.getByLabel('History').selectOption({ index: 1 });
      assert.equal((await calls()).length, 2);
      await button('Run').click();
      assert.equal((await calls()).length, 3);
      await page.evaluate(async () => {
        Object.assign(state, { running: false, reason: 'reception failed', ok: false });
        radios = radios.slice(0, 1);
        await update();
      });
      assert.match(await status.textContent(), /Listener lost.*reception failed/);
      assert.equal(await usb.inputValue(), options.radio_id);
      assert.ok(await listen.isDisabled());
      assert.match(await panel.textContent(), /Selected radio unavailable/);
      await usb.selectOption('lora:2-8');
      await page.evaluate(() => update({ currentDevice: 'lora:2-9' }));
      assert.equal(await usb.inputValue(), 'lora:2-8');
      assert.equal(JSON.parse(await line.inputValue()).radio_id, 'lora:2-8');
      await page.evaluate(async () => { window.fail = true; await update(); });
      assert.match(await status.textContent(), /Stale/);
      assert.ok(await listen.isDisabled() && await stop.isDisabled());
      await page.evaluate(async () => {
        window.fail = false;
        window.delay = true;
        window.late = update();
        window.delay = false;
        Object.assign(state, { session_id: 'drive', running: true, waiting_for_fix: true, reason: '' });
        await update();
        reply({ available: true, running: false });
        await late;
      });
      assert.match(await status.textContent(), /Drive listening.*Waiting for position/);
      assert.ok(await stop.isDisabled() && await listen.isDisabled());
      await page.evaluate(async () => {
        Object.assign(state, { running: false, session_id: null, waiting_for_fix: false });
        await update({ role: 'viewer' });
        await view.invoke('listen');
      });
      assert.ok(await listen.isDisabled());
      assert.equal((await calls()).length, 3);
      await page.evaluate(async () => { window.refused = true; await update({ role: 'operator' }); });
      await line.press('Control+Enter');
      assert.match(await panel.textContent(), /Receiver busy/);
      await radio.press('ArrowRight');
      assert.equal(await panel.getByRole('tab', { name: 'Nodes' }).getAttribute('aria-selected'), 'true');
      const first = panel.getByRole('gridcell', { name: '<b>North</b>' });
      await first.click();
      assert.equal(await panel.locator('b').count(), 0);
      assert.match(await panel.textContent(), /Reported position 0, 0/);
      assert.match(await panel.textContent(), /2 updates omitted/);
      await page.keyboard.press('ArrowDown');
      await panel.getByRole('heading', { name: /South/ }).waitFor();
      await page.evaluate(async () => { peers.reverse(); await update(); });
      assert.match(await panel.locator('.lr-details').textContent(), /South/);
      await button('Close details').press('Enter');
      assert.ok(await panel.locator('.lr-details').isHidden());
      assert.ok(await panel.locator('[role="gridcell"]:focus').count());
      await page.evaluate(() => update());
      assert.ok(await panel.locator('.lr-details').isHidden());
      await layout(640, 768, 'light');
      await page.evaluate(() => view.filter('peer.node == "Missing"'));
      assert.match(await panel.textContent(), /No matches/);
      await page.evaluate(async () => { window.denyQuery = true; await update(); });
      assert.equal(await status.textContent(), 'Access denied');
      assert.doesNotMatch(await panel.textContent(), /North|South|lora:2-9/);
      await page.evaluate(() => view.destroy());
      assert.equal(await panel.count(), 0);
      return png;
    });
  if (process.env.LORA_PROOF) fs.writeFileSync(process.env.LORA_PROOF, proof, { flag: 'wx' });
});
