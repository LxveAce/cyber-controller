'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const nodes = require(path.join(workspace, 'pages/devices/nodes.js'));
const manifest = require(path.join(workspace, 'pages/devices/nodes.json'));
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const catalog = {
  pages: ['nodes'], contexts: ['document'], roles: ['operator', 'viewer'], capabilities: [],
  handlers: ['nodes.refresh', 'nodes.provision', 'nodes.rotate', 'nodes.deprovision', 'nodes.attach', 'nodes.detach'],
};

const sample = {
  unlocked: true, usable: false, why: 'Wireless operation has yet to be verified on hardware.',
  gateways: [{ port: 'USB A', name: 'North relay' }, { port: 'USB B', name: 'East relay' }],
  rows: [
    { node_id: 0, label: 'North roof', role: 'host', tx_epoch: 0, rx_epoch: null,
      attached: false, connected: false, port: 'node:0' },
    { node_id: 12, label: 'West stair', role: 'node', tx_epoch: 8, rx_epoch: 6,
      attached: true, connected: false, verified: false, port: 'node:12' },
    { node_id: 27, label: 'Courtyard', role: 'node', tx_epoch: 9, rx_epoch: 0,
      attached: true, connected: true, verified: false, port: 'node:27' },
    { node_id: 32, label: 'Annex', role: 'host', tx_epoch: 15, rx_epoch: 13,
      attached: true, connected: true, verified: true, port: 'node:32' },
  ],
};

test('registry restricts writes to operators and checks class, schema and revision', () => {
  const registry = createRegistry(snapshot, catalog);
  assert.equal(manifest.slug, 'nodes');
  assert.deepEqual(registry.commands.map(item => item.id).sort(), [...catalog.handlers].sort());
  const viewer = { documentId: 'links', revision: 2, host: 'browser', role: 'viewer', context: 'document' };
  for (const item of registry.commands) {
    const read = item.id === 'nodes.refresh';
    assert.equal(!registry.reason(item.id, viewer), read);
    assert.equal(item.confirmation, read ? 'none' : 'required');
    assert.equal(item.dangerClass.includes('READ'), read);
    assert.equal(item.dangerClass.includes('ERASES'), item.id === 'nodes.deprovision');
  }
  const current = { ...viewer, role: 'operator' };
  const event = { id: 'nodes.attach', registryRevision: registry.revision, revision: 2,
    documentId: 'links', request: { node_id: 0, gateway_port: 'USB A' } };
  assert.equal(registry.resolve(event, current).handler, 'nodes.attach');
  assert.throws(() => registry.resolve({ ...event, request: { node_id: 0 } }, current), /request/);
  assert.throws(() => registry.resolve({ ...event, revision: 1 }, current), /stale/);
});

test('locked and ambiguous snapshots cannot supply rows or gateways', () => {
  const locked = nodes.readStatus({ ...sample, unlocked: false });
  assert.equal(locked.nodes.size, 0);
  assert.equal(locked.gateways.size, 0);
  assert.throws(() => nodes.readStatus({ ...sample, unlocked: 1 }));
  assert.throws(() => nodes.readStatus({ ...sample, rows: [...sample.rows, sample.rows[0]] }));
  assert.throws(() => nodes.readStatus({ ...sample, gateways: [...sample.gateways, sample.gateways[0]] }));
});

test('connection, local attachment, stale links, verification and gateway evidence stay separate', () => {
  const state = nodes.readStatus(sample);
  assert.equal(state.nodes.get(0)['node.tx_epoch'], 0);
  assert.equal(state.nodes.get(0)['node.rx_epoch'], null);
  assert.equal(state.nodes.get(12)['node.connected'], 'No');
  assert.equal(state.nodes.get(12)['node.attached'], 'Yes');
  assert.equal(state.nodes.get(12)['node.link'], 'Stale');
  assert.equal(state.nodes.get(27)['node.link'], 'Unverified');
  assert.equal(state.nodes.get(32)['node.link'], 'Verified');
  assert.equal(nodes.row({ ...sample.rows[3], stale: true })['node.link'], 'Stale');
  assert.equal(nodes.row({ verified: true })['node.link'], null);
  const row = nodes.row({ ...sample.rows[0], key: 'excluded' });
  assert.deepEqual(Object.keys(row).sort(), nodes.fields.map(f => f.id).sort());
  assert.ok(!JSON.stringify(row).includes('excluded'));
});

test('provision accepts both roles and whole 16-bit IDs including zero', () => {
  const status = nodes.readStatus({ ...sample, rows: [] });
  const provision = (id, role = 'host', label = '') => nodes.draft('provision', status, null, '', { id, role, label });
  assert.deepEqual(provision('0'), { node_id: 0, role: 'host', label: '' });
  assert.deepEqual(provision('65535', 'node', 'South'), { node_id: 65535, role: 'node', label: 'South' });
  for (const id of ['', '-1', '2.2', '1e3', '65536', '5x']) assert.match(provision(id), /Node ID/);
  assert.match(provision('2', 'admin'), /host or node/);
  assert.match(provision('3', 'node', 'a'.repeat(65)), /64/);
});

test('attach needs an explicit live gateway while stale local links can still detach', () => {
  const status = nodes.readStatus(sample);
  assert.match(nodes.draft('rotate', status), /No node selected/);
  assert.match(nodes.draft('attach', status, 0, ''), /Choose/);
  assert.match(nodes.draft('attach', status, 12, 'USB A'), /detached/);
  assert.deepEqual(nodes.draft('attach', status, 0, 'USB B'), { node_id: 0, gateway_port: 'USB B' });
  assert.deepEqual(nodes.draft('detach', status, 12), { node_id: 12 });
  const missing = nodes.readStatus({ ...sample, gateways: [
    { port: 'node:0' }, { port: 'USB B', connected: false }, { port: 'USB A', stale: true },
  ] });
  assert.match(nodes.draft('attach', missing, 0, 'USB A'), /No connected gateway/);
});

test('only explicit receipts support completed removal or detachment', () => {
  for (const [action, flag] of [['deprovision', 'removed'], ['detach', 'detached']]) {
    assert.match(nodes.result(action, { status: 'ok', [flag]: false }), /^No /);
    assert.match(nodes.result(action, { status: 'ok', [flag]: true }), /removed|Detached/);
    assert.match(nodes.result(action, { status: 'ok' }), /unknown/);
    assert.match(nodes.result(action, { [flag]: true }), /unknown/);
  }
  assert.match(nodes.result('attach', { status: 'ok' }), /unconfirmed/);
  assert.match(nodes.result('rotate', { status: 'ok' }), /re-flashed/);
});

if (process.env.NODES_PROOF) test('offline shell, keyboard review, access changes and overflow', async t => {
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
      for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/nodes']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', 'pages/devices/nodes']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ sample, snapshot, catalog }) => {
        const initial = { documentId: 'links', revision: 1, connected: true,
          page: 'Nodes', breadcrumb: 'Devices / Nodes', host: 'browser', role: 'operator',
          session: 'Offline sample', devices: sample.gateways.map(g => ({
            id: g.port, label: g.name, link: 'Connected',
          })), safety: { sure: false }, jobs: [], warnings: 0, recordings: 0, age: 2 };
        const frame = WorkspaceFrame.mount(document, { initial });
        let revision = 1;
        let frameRevision = 1;
        window.sample = sample;
        window.calls = [];
        window.data = sample;
        const context = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          requestStop: frame.requestStop,
          emit(event) {
            if (event.type === 'status') frame.update({ ...initial, revision: ++frameRevision,
              document: { shown: event.matched, total: event.total, selected: event.selected } });
          },
          get: async url => {
            if (url !== '/api/nodes-status') throw Error(url);
            if (window.delay) return new Promise(resolve => { window.finish = resolve; });
            return window.data;
          },
          post: async (url, body) => {
            if (url === '/api/work/query') {
              if (body.tableRef !== 'nodes' || body.schemaVersion !== 1) throw Error('Wrong table');
              if (window.queryDenied) throw { status: 403 };
              const rows = window.data.rows.map(CCNodes.row);
              const matched = body.expression ? [] : rows;
              if (window.mismatch) rows[0]['node.label'] = 'Different snapshot';
              return { revision: body.revision, valid: true, page: matched, total: rows.length,
                matched: matched.length, nextCursor: null };
            }
            calls.push([url, body]);
            if (window.failure) throw window.failure;
            return { status: 'ok', removed: false, detached: true };
          },
        };
        window.view = WorkspaceRoutes.mountComponent(CCNodes, document.querySelector('#document'), context);
        window.change = (data, extra = {}) => {
          window.data = data;
          return view.update({ ...initial, revision: ++revision, ...extra });
        };
        await view.ready;
      }, { sample, snapshot, catalog });
      const area = page.locator('.nodes');
      const cell = name => area.getByRole('gridcell', { name, exact: true });
      const button = name => area.getByRole('button', { name, exact: true });
      const key = name => page.keyboard.press(name);
      const calls = () => page.evaluate(() => calls);
      const fit = async () => {
        assert.deepEqual(await page.evaluate(() => {
          const elements = [document.documentElement, document.querySelector('main'),
            ...document.querySelectorAll('#document, .nodes, .nodes-line, .nodes-bar, .nodes-bar button, .cg-bar, dialog')];
          return elements.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
            .map(el => el.id || el.className || el.tagName);
        }), []);
      };
      const dialog = area.getByRole('dialog');
      const gateway = area.getByRole('combobox', { name: 'Gateway', exact: true });
      const rotate = button('Rotate key · ADMIN + WRITES');
      const remove = button('Deprovision · ADMIN + ERASES');
      const attach = button('Attach · WRITES');
      const detach = button('Detach · WRITES');
      await cell('North roof').click();
      await key('ArrowDown');
      assert.equal(await cell('West stair').evaluate(el => el === document.activeElement &&
        el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none'), true);
      assert.equal(await detach.isEnabled(), true);
      assert.equal(await attach.isEnabled(), false);
      assert.equal(await gateway.inputValue(), '');
      assert.match(await area.innerText(), /Stale link/);
      await fit();
      const screenshot = await page.screenshot();
      await rotate.focus();
      await key('Enter');
      assert.match(await dialog.innerText(), /old key stops working/);
      assert.equal(await button('Cancel').evaluate(el => el === document.activeElement), true);
      await key('Shift+Tab');
      assert.equal(await dialog.getByText('STOP ALL').evaluate(el => el === document.activeElement), true);
      await key('Escape');
      await dialog.waitFor({ state: 'hidden' });
      assert.equal(await rotate.evaluate(el => el === document.activeElement), true);
      await remove.click();
      assert.match(await dialog.innerText(), /delete it and its key/);
      await key('Control+Shift+F12');
      assert.equal(await dialog.isVisible(), false);
      await page.locator('#hide-results').click();
      await detach.click();
      await page.evaluate(() => change(sample));
      assert.equal(await dialog.isVisible(), false);
      assert.deepEqual(await calls(), []);
      await cell('North roof').click();
      assert.equal(await attach.isEnabled(), false);
      await gateway.selectOption('USB B');
      await attach.click();
      assert.match(await dialog.innerText(), /USB B/);
      await button('Attach').click();
      assert.deepEqual(await calls(), [['/api/nodes/attach', { node_id: 0, gateway_port: 'USB B' }]]);
      assert.match(await area.innerText(), /unconfirmed/);
      await area.getByRole('textbox', { name: 'Node ID' }).fill('65535');
      await area.getByRole('combobox', { name: 'Role', exact: true }).selectOption('node');
      await area.getByRole('textbox', { name: 'Label (optional)' }).fill('<sample>');
      await button('Provision · ADMIN + WRITES').click();
      assert.equal(await dialog.locator('sample').count(), 0);
      await button('Provision').click();
      assert.deepEqual((await calls())[1], ['/api/nodes/provision', { node_id: 65535, role: 'node', label: '<sample>' }]);
      await cell('West stair').click();
      await page.evaluate(() => { window.failure = { status: 409, error: 'excluded' }; });
      await detach.click();
      await button('Detach').click();
      assert.match(await area.innerText(), /failed/);
      assert.doesNotMatch(await area.innerText(), /excluded/);
      await page.evaluate(() => { window.failure = null; });
      await cell('North roof').click();
      await page.evaluate(() => view.filter('node.id == 99'));
      assert.equal(await rotate.isEnabled(), false);
      assert.match(await area.innerText(), /No matches/);
      await page.evaluate(() => change({ ...sample, rows: [], gateways: [] }));
      assert.match(await area.innerText(), /No nodes provisioned yet/);
      assert.match(await area.innerText(), /No connected gateway/);
      await page.evaluate(() => change(sample, { role: 'viewer' }));
      await cell('North roof').click();
      assert.equal(await rotate.isEnabled(), false);
      await page.evaluate(() => change(sample, { connected: false }));
      assert.match(await area.innerText(), /Offline/);
      await page.evaluate(async () => {
        window.delay = true;
        view.update({ documentId: 'links', revision: 20, connected: true });
        window.delay = false;
        await view.update({ documentId: 'links', revision: 21, denied: true });
        finish(sample);
      });
      assert.match(await area.innerText(), /Access denied/);
      assert.equal(await area.getByRole('grid').count(), 0);
      await page.evaluate(async () => {
        window.data = { ...sample, unlocked: false };
        await view.update({ documentId: 'links', revision: 22, denied: false });
      });
      assert.match(await area.innerText(), /Vault locked/);
      assert.doesNotMatch(await area.textContent(), /North roof|USB A|West stair/);
      await page.evaluate(async () => {
        window.data = sample;
        window.mismatch = true;
        await view.invoke('refresh');
      });
      assert.match(await area.innerText(), /Stale node list/);
      await page.evaluate(async () => {
        window.mismatch = false;
        await view.invoke('refresh');
      });
      for (const width of [1120, 980, 640, 480]) {
        await page.setViewportSize({ width, height: 720 });
        await fit();
      }
      await page.evaluate(() => {
        document.body.dataset.theme = 'light';
        document.body.dataset.density = 'touch';
      });
      await cell('North roof').click();
      await remove.click();
      await fit();
      await key('Escape');
      await page.evaluate(async () => {
        window.queryDenied = true;
        await view.invoke('refresh');
      });
      assert.match(await area.innerText(), /Access denied/);
      assert.doesNotMatch(await area.textContent(), /North roof|USB A/);
      assert.equal((await calls()).length, 3);
      await page.evaluate(() => view.destroy());
      assert.equal(await area.count(), 0);
      return screenshot;
    });
  fs.writeFileSync(process.env.NODES_PROOF, proof, { flag: 'wx' });
});
