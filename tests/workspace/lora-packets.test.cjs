'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const report = require(path.join(workspace, 'pages/scan/lora-packets.js'));
const manifest = require(path.join(workspace, 'pages/scan/lora-packets.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));

const catalog = { pages: ['lora-packets'], roles: ['viewer', 'operator'], contexts: ['document'],
  handlers: ['lora.packets', 'lora.operators'], capabilities: ['fixture'] };
const snapshot = { version: 1, commands: manifest.commands, revision: 'sample', disabled: {} };
const now = 1800000000;
const packet = { seq: 20, time_utc: now, network: 'meshtastic', kind: 'Position',
  node_id: '000000ab', freq_hz: 915125000, rssi: -88, snr: 0 };
const operator = { net_id: 'aa0001', operator: 'Sample network', exact: false,
  last_seen: now - 18, count: 4, rssi_best: -73 };
const feed = rows => ({ rows, next_cursor: rows.length, dropped: 0 });

test('the shell resolves Scan and restores both legacy tabs', () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  assert.equal(router.resolve('/reform#lora').href, '/work/scan/lora-packets');
  for (const subtab of ['lora-packets', 'lora-operators']) {
    const target = router.resolve('/reform#subtab-' + subtab);
    assert.equal(target.slug, manifest.page);
    assert.equal(target.fallback, undefined);
    assert.equal(router.resolve(target.href, target.subtab).subtab, subtab);
  }
});

test('only viewers and operators with the fixture capability can read the two reports', () => {
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(item => item.label), ['Packets', 'Operators']);
  for (const item of registry.commands) {
    assert.equal(item.page, manifest.slug);
    assert.deepEqual(item.dangerClass, ['READ']);
    for (const role of ['viewer', 'operator', 'guest']) {
      for (const fixture of [true, false]) {
        const context = { host: 'browser', role, context: 'document', capabilities: { fixture } };
        assert.equal(!registry.reason(item.id, context), fixture && role !== 'guest');
      }
    }
  }
});

test('distinct receptions survive repeats and missing times without invented measurements', () => {
  const item = Object.freeze(packet);
  const page = { rows: [item, item, { ...item, seq: 0, time_utc: null, freq_hz: '900', rssi: 0 },
    null, [], {}, { ...item, seq: '20' }, { ...item, seq: -1 }], next_cursor: 20, dropped: 7 };
  const result = report.readPage('packets', page, now);
  assert.equal(result.dropped, 7);
  assert.equal(result.malformed, 5);
  assert.equal(result.repeated, 1);
  assert.deepEqual(result.rows.map(r => r['packet.seq']), [20, 0]);
  assert.deepEqual(result.rows[0], { 'packet.seq': 20, 'packet.network': 'Meshtastic',
    'packet.kind': 'Position', 'packet.source': '000000ab', 'packet.mhz': 915.125,
    'packet.signal': '-88 dBm · 0 dB SNR', 'packet.age': 0 });
  assert.equal(result.rows[1]['packet.age'], null);
  assert.equal(result.rows[1]['packet.mhz'], null);
  assert.equal(result.rows[1]['packet.signal'], '0 dBm · 0 dB SNR');
});

test('bad or future times are unknown and packet source falls back to the decoded NetID', () => {
  for (const time_utc of [undefined, -1, '123', NaN, Infinity, now + 1]) {
    const data = feed([{ ...packet, time_utc, network: 'lorawan', node_id: null,
      decoded: { net_id: 'aa0001' }, name: [], snr: '0', rssi: null }]);
    const [row] = report.readPage('packets', data, now).rows;
    assert.equal(row['packet.age'], null);
    assert.equal(row['packet.signal'], null);
    assert.equal(row['packet.source'], 'AA0001');
  }
  assert.equal(report.readPage('packets', feed([packet])).rows[0]['packet.age'], null);
});

test('network matches use one NetID per summary and distinguish estimates from absent evidence', () => {
  const data = feed([operator, { ...operator, net_id: 'AA0001' }, null, { net_id: 'bad' },
    { ...operator, net_id: 'aa0002', exact: true, rssi_best: 0, count: 0 },
    { net_id: 'aa0003', exact: 'false', count: -1 }]);
  const { repeated, rows, malformed } = report.readPage('operators', data, now);
  assert.equal(repeated, 1);
  assert.equal(malformed, 2);
  assert.deepEqual(rows.map(r => r['operator.match']), ['Estimate', 'Exact', null]);
  assert.deepEqual(rows.map(r => r['operator.count']), [4, 0, null]);
  assert.deepEqual(rows.map(r => r['operator.age']), [18, 18, null]);
  assert.equal(rows[1]['operator.rssi'], 0);
});

test('failed envelopes, empty results, unknown losses and radio states stay distinct', () => {
  for (const data of [null, {}, { rows: {} }, { rows: [], next_cursor: -1 }, feed(Array(501))]) {
    assert.throws(() => report.readPage('packets', data, now), /Invalid LoRa page/);
  }
  assert.equal(report.readPage('operators', feed([]), now).rows.length, 0);
  assert.equal(report.readPage('packets', { rows: [], next_cursor: 0 }, now).dropped, null);
  assert.equal(report.listening({ available: false }), 'LoRa unavailable');
  assert.equal(report.listening({ available: true, running: false }), 'Off');
  assert.equal(report.listening({ available: true }), 'Unknown');
  assert.equal(report.listening({ available: true, running: true, session_id: 0,
    waiting_for_fix: true, radio_id: 'Sample' }), 'Drive listening · Sample · Waiting for position');
});

const proof = process.env.LORA_PACKETS_PROOF;
if (proof || process.env.LORA_PACKETS_HEADLESS) test('offline shell, keyboard, layout and access changes', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const packets = Array.from({ length: 16 }, (_, i) => ({
    ...packet, seq: 20 - i, time_utc: i === 6 ? null : now - 3 * i,
    network: ['meshtastic', 'meshcore', 'lorawan', 'meshtastic'][i % 4],
    kind: ['Position', 'Advert', 'Data', 'Telemetry'][i % 4],
    name: ['Orchard', 'Ridge', 'AA0001', 'Meadow', 'Lake', 'East gate', 'AA0002', 'Summit'][i % 8],
    rssi: -88 + i % 7 * 3, snr: i % 9 - 4,
  }));
  const data = { packets: { ...feed([...packets, null, packets[0]]), dropped: 3 },
    operators: feed([operator, { ...operator, operator: '<img src=x>', net_id: 'aa0002', exact: true }]) };

  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 850 }, reducedMotion: 'reduce' },
    { html, fixtures: {}, mount() {} }, async page => {
      const component = 'pages/scan/lora-packets';
      for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', 'kit/filter', component]) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/query', 'kit/filter', 'kit/grid', component]) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ data, now, routes, catalog, snapshot }) => {
        const router = WorkspaceRoutes.createRouter(routes, { available: catalog.pages });
        const route = router.resolve('/work/scan/lora-packets');
        const initial = { documentId: 'example', revision: 1, role: 'viewer', host: 'browser',
          capabilities: { fixture: true }, connected: true, session: 'Synthetic replay',
          breadcrumb: 'Scan / LoRa packets', page: 'LoRa packets', devices: [] };
        const frame = WorkspaceFrame.mount(document, { initial });
        document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
        const nav = document.querySelector('#navigation');
        for (const stage of routes.stages) {
          const title = document.createElement('h3');
          title.textContent = stage.label;
          nav.append(title);
          if (stage.id !== route.stage) continue;
          for (const page of stage.pages) {
            const link = document.createElement('a');
            link.textContent = page.label;
            if (page.slug === route.slug) link.setAttribute('aria-current', 'page');
            nav.append(link);
          }
        }
        window.samples = data;
        window.reads = [];
        window.events = [];
        window.fixture = {
          synthetic: true, now,
          get(url) {
            reads.push(url);
            if (url === '/api/lora/state') return { available: true, running: false, radio_id: 'Sample A' };
            if (url === '/api/lora/packets?cursor=0&limit=500') return samples.packets;
            if (url === '/api/lora/operators?cursor=0&limit=500') return samples.operators;
            throw Error('Unexpected read');
          },
          post(url, request, rows) {
            if (url !== '/api/work/query') throw Error('Unexpected query');
            const { revision, requestRevision, expression, cursor, limit } = request;
            if (window.denyQuery) return { status: 'denied' };
            if (expression === 'bad') return { revision, requestRevision, valid: false,
              diagnostic: { start: 0, end: 3, message: 'Unknown field.' } };
            const matches = expression === 'packet.network == "MeshCore"' ?
              rows.filter(row => row['packet.network'] === 'MeshCore') : expression ? [] : rows;
            return { revision, requestRevision, valid: true, total: rows.length, matched: matches.length,
              page: matches.slice(cursor, cursor + limit), nextCursor: null };
          },
        };
        let revision = 1, frameRevision = 1;
        window.view = await router.mountPage(route.slug, CCLoraPackets, document.querySelector('#document'), {
          ...initial, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          emit(event) {
            events.push(event);
            if (event.type === 'status') frame.update({ ...initial, revision: ++frameRevision,
              document: { shown: event.matched, total: event.total, selected: event.selected, dropped: event.dropped } });
          },
        });
        window.update = patch => view.update({ documentId: initial.documentId, revision: ++revision, ...patch });
        await view.ready;
      }, { data, now, routes, catalog, snapshot });

      const area = page.locator('.lora-packets');
      const tab = name => area.getByRole('tab', { name, exact: true });
      const cells = area.getByRole('gridcell');
      const filter = area.getByRole('combobox', { name: 'Display filter' });
      async function layout(width, height, theme) {
        await page.setViewportSize({ width, height });
        const overflow = await page.evaluate(async theme => {
          document.body.dataset.theme = theme;
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const roots = document.querySelectorAll('body, main, #document, .lora-packets, .lp-heading, ' +
            '.work-filter-bar, .lp-table, .cc-grid, .cg-bar, .cg-status, #toolbar, footer');
          return [...roots].filter(node => node.scrollWidth > node.clientWidth)
            .map(node => node.id || node.className || node.tagName);
        }, theme);
        assert.deepEqual(overflow, [], 'horizontal overflow at ' + width);
        assert.ok(await page.locator('#stop-all').isVisible());
      }

      assert.match(await area.innerText(), /Synthetic recording/);
      assert.match(await area.innerText(), /3 updates omitted.*1 malformed record skipped.*1 duplicate skipped/);
      assert.equal(await cells.count(), 96);
      assert.equal(await cells.nth(41).textContent(), 'Unknown');
      await tab('Packets').focus();
      await page.keyboard.press('ArrowRight');
      await area.getByRole('grid', { name: 'Operator table' }).waitFor();
      assert.ok(await tab('Operators').evaluate(node => node.matches(':focus-visible')));
      assert.equal(await area.locator('img').count(), 0);
      assert.match(await area.innerText(), /<img src=x>/);
      assert.match(await area.innerText(), /Estimate/);
      await layout(512, 384, 'light');
      await page.keyboard.press('Home');
      await area.getByRole('grid', { name: 'Packet table' }).waitFor();
      await layout(1024, 768, 'light');
      await page.keyboard.press('Tab');
      assert.ok(await filter.evaluate(node => node.matches(':focus-visible')));
      await filter.fill('packet.network == "MeshCore"');
      await filter.press('Enter');
      assert.equal(await cells.count(), 24);
      await filter.fill('bad');
      await filter.press('Enter');
      assert.equal(await filter.getAttribute('aria-invalid'), 'true');
      assert.equal(await cells.count(), 24);
      await filter.press('Escape');
      assert.equal(await filter.inputValue(), 'packet.network == "MeshCore"');
      await filter.fill('packet.age == 600');
      await filter.press('Enter');
      assert.match(await area.innerText(), /No matches/);
      await area.getByRole('button', { name: 'Clear', exact: true }).click();
      await layout(1440, 850, 'dark');
      await cells.first().focus();
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('ArrowRight');
      assert.equal(await area.locator('[role="gridcell"]:focus-visible').textContent(), 'Advert');
      assert.equal(await area.locator('[role="row"][aria-selected="true"]').count(), 1);
      const image = await page.screenshot();
      await page.keyboard.press('/');
      assert.ok(await filter.evaluate(node => node === document.activeElement));
      await page.evaluate(() => {
        samples.operators = new Promise(resolve => { window.resume = resolve; });
        window.pending = view.invoke('lora.operators');
      });
      await page.evaluate(() => update({ subtab: 'lora-packets' }));
      await page.evaluate(async rows => { resume(rows); await pending; }, data.operators);
      assert.equal(await cells.count(), 96);
      await page.evaluate(() => view.update({ documentId: 'example', revision: 1, denied: true }));
      assert.equal(await cells.count(), 96);
      await page.evaluate(() => { window.denyQuery = true; });
      await filter.press('Enter');
      assert.match(await area.innerText(), /Access denied/);
      assert.equal(await cells.count(), 0);
      await page.evaluate(() => { window.denyQuery = false; });
      await page.evaluate(() => update({ stale: true }));
      assert.equal(await cells.count(), 0);
      assert.match(await area.innerText(), /Stale/);
      await page.evaluate(() => {
        samples.packets = { rows: [], next_cursor: 0, dropped: 0 };
        return update({ stale: false });
      });
      assert.match(await area.innerText(), /No packets heard yet/);
      await page.evaluate(() => {
        samples.operators = { rows: [], next_cursor: 0, dropped: 0 };
        return update({ subtab: 'lora-operators' });
      });
      assert.match(await area.innerText(), /No LoRaWAN operators heard yet/);
      const before = await page.evaluate(() => reads.length);
      await page.evaluate(() => update({ fixture: { ...fixture, synthetic: false } }));
      assert.match(await area.innerText(), /Unavailable/);
      await page.evaluate(() => update({ fixture, role: 'guest' }));
      assert.equal(await page.evaluate(() => reads.length), before);
      assert.match(await area.innerText(), /Access denied/);
      await page.evaluate(() => view.destroy());
      assert.equal(await area.count(), 0);
      return image;
    });
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
