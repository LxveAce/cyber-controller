'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const inventory = require(path.join(workspace, 'pages/devices/inventory.js'));
const manifest = require(path.join(workspace, 'pages/devices/inventory.json'));
const catalog = {
  pages: ['inventory'], roles: ['operator', 'viewer'], contexts: ['document'],
  handlers: ['inventory.scan', 'inventory.connect', 'inventory.disconnect',
    'inventory.terminal', 'inventory.passive'],
  capabilities: [],
};
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const receiver = {
  id: 'rx', port: 'USB A', name: 'Field receiver', board_type: 'Receiver', protocol: 'Serial',
  firmware: 'Example 2.1', connected: true, port_state: 'identified', health: 'alive',
  vid: '0000', pid: '0001', owner: null, passive: true, arm_state: 'unknown',
  readiness: { label: 'Ready', summary: 'Receive only' }, runtime_capabilities: ['rx', 'gps'],
  telemetry: { board: 'Receiver', chip: 'Sample', heap: 32768 }, detected_chip: 'Sample',
};
const busy = { ...receiver, id: 'log', port: 'USB B', name: 'Time source', owner: 'Recording 04' };
const offline = { id: 'hub', port: 'USB C', name: 'Relay', connected: false, firmware: 'Example 1.5' };

test('route manifest supplies classified commands with role and request checks', () => {
  assert.equal(manifest.slug, 'inventory');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), catalog.handlers.slice().sort());
  const viewer = { role: 'viewer', host: 'browser', context: 'document', capabilities: {} };
  for (const id of catalog.handlers) {
    assert.equal(!registry.reason(id, viewer), id === 'inventory.scan');
  }
  const event = { id: 'inventory.passive', request: { port: 'USB A', mode: 'passive' },
    documentId: 'devices', revision: 2, registryRevision: registry.revision };
  const current = { ...viewer, ...event, role: 'operator' };
  assert.deepEqual(registry.resolve(event, current).dangerClass, ['READ']);
  assert.throws(() => registry.resolve({ ...event, request: {} }, current), /request/);
  assert.throws(() => registry.resolve({ ...event, revision: 1 }, current), /stale/);
});

test('inventory rejects ambiguous rows and exposes only declared display fields', () => {
  assert.throws(() => inventory.indexDevices([receiver, receiver]));
  assert.throws(() => inventory.indexDevices([{ port: ' ', connected: true }]));
  assert.throws(() => inventory.indexDevices([{ port: 'USB D', connected: 'yes' }]));
  const row = inventory.row({ ...receiver, serial_number: 'hidden' });
  assert.equal(row['device.port'], receiver.port);
  assert.equal(row['device.link'], 'Connected');
  assert.equal(row['device.usb'], '0000:0001');
  assert.ok(!JSON.stringify(row).includes('hidden'));
});

test('default needs an eligible, idle connection and never substitutes another device', () => {
  assert.equal(inventory.passiveReason(receiver), null);
  assert.match(inventory.passiveReason(busy), /Recording 04/);
  assert.match(inventory.passiveReason(offline), /Connect/);
  assert.ok(inventory.passiveReason({ ...receiver, passive: undefined }));
  assert.ok(inventory.passiveReason({ ...receiver, port_state: 'gated' }));
  assert.ok(inventory.passiveReason({ ...receiver, busy: true }));
});

test('a lost Web connection keeps the warning about a probe that met a gate', () => {
  const receipt = inventory.result('connect', receiver.port, {
    port: receiver.port, ownership: 'lost', connected: false, gate: null,
    probe: { sent: 1, gated: true, stale: true },
  });
  assert.match(receipt, /identification command was sent/i);
  assert.match(receipt, /failed password attempt/i);
  assert.match(receipt, /disconnected/i);
});

test('connection results distinguish uncertainty and the wrong port', () => {
  const reply = { port: receiver.port, status: 'connected', probe: { sent: null } };
  assert.match(inventory.result('connect', receiver.port, reply), /unknown/i);
  assert.match(inventory.result('connect', receiver.port, { ...reply, gate: {}, probe: { sent: 1 } }),
    /failed password attempt/i);
  assert.match(inventory.result('connect', busy.port, reply), /match/i);
  assert.match(inventory.result('connect', receiver.port, { ...reply, gate: {}, probe: null }),
    /Waits for its password\. Unlock it below, under Locked and unnamed boards\./);
});

test('offline shell, hot plug, actions, keyboard and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1536, height: 864 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/inventory']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', 'pages/devices/inventory']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ snapshot, catalog, devices }) => {
        const initial = { documentId: 'devices', revision: 1, connected: true,
          session: 'Offline sample', host: 'browser', role: 'operator', devices,
          systemHealth: 'CPU 12% · RAM 42%', pool: { count: 0 }, jobs: [],
          safety: { sure: false, app_work: [{ port: 'USB B', words: 'Check this board.' }] } };
        const frame = WorkspaceFrame.mount(document);
        let currentDevice;
        let revision = 0;
        window.rows = devices;
        window.calls = [];
        window.events = [];
        window.access = CCCommandRegistry.createRegistry(snapshot, catalog);
        const context = { ...initial, registry: access, emit(e) {
          events.push(e);
          if (e.type === 'deviceChanged') currentDevice = e.deviceId;
          if (e.type !== 'status') return;
          frame.update({ ...initial, revision: ++revision, currentDevice, recordings: 1, warnings: 0,
            document: { shown: e.matched, total: e.total, selected: e.selected, dropped: 0 },
            devices: rows.map(d => ({ id: d.id, label: d.name, owner: d.owner,
              link: d.connected ? 'Connected' : 'Disconnected' })) });
        },
          get: async url => {
            if (url !== '/api/devices') throw Error(url);
            return rows;
          },
          post: async (url, body) => {
            if (url === '/api/work/query') {
              if (window.denied) return { status: 'denied' };
              const page = rows.map(CCInventory.row);
              return { revision: body.revision, valid: true, total: page.length,
                matched: body.expression ? 0 : page.length, page: body.expression ? [] : page,
                nextCursor: null };
            }
            calls.push([url, body]);
            if (window.delay) return new Promise(resolve => { window.answer = resolve; });
            if (window.failure) {
              await new Promise(resolve => { window.refuse = resolve; });
              throw { status: 409, error: 'Busy with maintenance' };
            }
            const target = rows.find(d => d.port === body.port);
            target.connected = url === '/api/connect';
            return { port: body.port, status: target.connected ? 'connected' : 'disconnected', probe: null };
          },
          startPassive: event => { calls.push(['capture', event.request]); return { status: 'accepted' }; },
          openTerminal: event => calls.push(['terminal', event.request]),
          confirm: async (item, event, consequence) => {
            window.consequence = consequence;
            return window.approval || window.approved === true;
          },
        };
        window.view = WorkspaceRoutes.mountComponent(CCInventory, document.querySelector('#document'), context);
        await view.ready;
        window.change = async (devices, revision, extra = {}) => {
          rows = devices;
          await view.update({ ...initial, devices, revision, ...extra });
        };
      }, { snapshot, catalog, devices: [receiver, busy, offline] });
      const cell = name => page.getByRole('gridcell', { name, exact: true });
      const button = name => page.locator('#document').getByRole('button', { name, exact: true });
      const selected = () => page.locator('#document [role=row][aria-selected=true]').allTextContents();
      const calls = () => page.evaluate(() => calls);
      const fit = async () => assert.equal(await page.evaluate(() => {
        const root = document.querySelector('#document');
        return document.documentElement.scrollWidth <= innerWidth &&
          document.documentElement.scrollHeight <= innerHeight && root.scrollWidth <= root.clientWidth &&
          [...root.querySelectorAll('button, .inv-pair, .inv-line, p')].every(el =>
            !el.clientWidth || el.scrollWidth <= el.clientWidth);
      }), true);
      assert.deepEqual(await selected(), []);
      await cell('Field receiver').click();
      await page.keyboard.press('ArrowDown');
      assert.match((await selected())[0], /Time source/);
      await page.keyboard.press('Enter');
      assert.match(await page.locator('#document').innerText(), /Busy.*Recording 04/);
      assert.deepEqual(await calls(), []);
      await page.locator('[role=gridcell][tabindex="0"]').focus();
      await page.keyboard.press('ArrowUp');
      await page.keyboard.press('Enter');
      await page.evaluate(() => change([rows[1], rows[2], rows[0]], 2));
      assert.match((await selected())[0], /Field receiver/);
      assert.equal(await page.evaluate(() => document.activeElement.textContent), receiver.name);
      await cell('Field receiver').dblclick();
      const start = ['capture', { port: receiver.port, mode: 'passive' }];
      assert.deepEqual(await calls(), [start, start]);
      assert.equal(await page.locator('#device').inputValue(), receiver.id);
      await button('Terminal').click();
      assert.deepEqual((await calls()).at(-1), ['terminal', { port: receiver.port }]);
      assert.equal(await button('Read board').count(), 0);
      await button('Scan Ports').focus();
      await page.keyboard.press('Enter');
      await button('Scan Ports').focus();
      await page.keyboard.press('Tab');
      assert.ok(await page.evaluate(() => document.activeElement.matches(':focus-visible')));
      await fit();
      const png = await page.screenshot();
      await page.evaluate(() => change(rows.slice(0, 2), 3));
      assert.deepEqual(await selected(), []);
      await page.evaluate(device => change([...rows, device], 4), receiver);
      assert.deepEqual(await selected(), []);
      await cell('Relay').click();
      const before = await calls();
      await button('Connect · WRITES').click();
      assert.deepEqual(await calls(), before);
      assert.match(await page.evaluate(() => window.consequence), /probe/);
      await page.evaluate(() => {
        window.approval = new Promise(resolve => { window.approve = resolve; });
      });
      await button('Connect · WRITES').click();
      await page.keyboard.press('Control+Shift+F12');
      await page.evaluate(() => { approve(true); window.approval = null; });
      assert.deepEqual(await calls(), before);
      assert.match(await page.locator('#document').innerText(), /Cancelled/);
      await page.evaluate(() => { window.approved = true; window.failure = true; });
      await button('Connect · WRITES').click();
      await page.waitForFunction(() => window.refuse);
      await page.keyboard.press('Control+Shift+F12');
      await page.evaluate(() => refuse());
      assert.match(await page.locator('#document').innerText(), /Busy with maintenance/);
      assert.ok(await page.evaluate(() => events.some(event => event.type === 'connectionError' &&
        event.action === 'connect' && event.message === 'Busy with maintenance')));
      await page.evaluate(() => { window.failure = false; });
      await button('Connect · WRITES').click();
      assert.deepEqual((await calls()).at(-1), ['/api/connect', { port: offline.port }]);
      await button('Disconnect · WRITES').click();
      assert.match(await page.evaluate(() => window.consequence), /Other owners/);
      assert.deepEqual((await calls()).at(-1), ['/api/disconnect', { port: offline.port }]);
      await cell(receiver.name).click();
      await page.evaluate(() => { window.delay = true; });
      await button('Disconnect · WRITES').click();
      await page.evaluate(() => change(rows.slice(0, 2), 5));
      await page.evaluate(() => answer({ port: 'USB A', error: 'Late answer' }));
      assert.doesNotMatch(await page.locator('#document').innerText(), /Late answer/);
      await cell(busy.name).click();
      await page.evaluate(() => view.filter('device.name == "missing"'));
      assert.ok(await button('Disconnect · WRITES').isDisabled());
      await page.evaluate(() => view.filter(''));
      await cell(busy.name).click();
      await page.setViewportSize({ width: 512, height: 384 });
      await button('Selected Device').click();
      await fit();
      await button('Devices').click();
      await fit();
      await page.evaluate(() => change([], 6));
      assert.match(await page.locator('#document').innerText(), /No devices/);
      await page.evaluate(d => change([d], 7), receiver);
      await cell(receiver.name).click();
      await page.evaluate(() => change(rows, 8, { connected: false }));
      assert.ok(await button('Disconnect · WRITES').isDisabled());
      await page.evaluate(() => view.update({ documentId: 'devices', revision: 7, devices: [] }));
      assert.match(await page.locator('#document').innerText(), /Offline/);
      await page.evaluate(() => { window.denied = true; return change(rows, 9); });
      assert.doesNotMatch(await page.locator('#document').innerText(), /Field receiver|Check this board/);
      await page.evaluate(() => view.destroy());
      assert.equal(await page.locator('#document').innerText(), '');
      return png;
    });
  if (process.env.INVENTORY_PROOF) fs.writeFileSync(process.env.INVENTORY_PROOF, proof, { flag: 'wx' });
});
