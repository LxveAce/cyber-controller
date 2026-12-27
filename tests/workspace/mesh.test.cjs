'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const mesh = require(path.join(workspace, 'pages/devices/mesh.js'));
const manifest = require(path.join(workspace, 'pages/devices/mesh.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
// The synthetic replay uses the original port-based payloads. Live actions have their own offers.
const replay = require('./declared_items.json').commands.filter(item =>
  ['mesh.send', 'mesh.remove', 'mesh.clear'].includes(item.id)).map(item => ({
    ...item, page: 'mesh', requestSchema: {
      'mesh.send': {port: 'string', channel: 'integer', to: 'string', text: 'string'},
      'mesh.clear': {port: 'string', confirm: 'boolean'},
      'mesh.remove': {port: 'string', id: 'string'}
    }[item.id]
  }));
const actions = ['refresh', 'choose', 'inbox', 'send', 'clear', 'remove',
  'attach', 'detach', 'rotate', 'deprovision', 'provision'];
const catalog = { pages: ['mesh'], contexts: ['document'], roles: ['operator', 'viewer'],
  capabilities: [], handlers: actions.map(name => 'mesh.' + name) };
const registryData = { version: manifest.version, revision: 'example', commands: [...manifest.commands, ...replay], disabled: {} };
const port = 'Sample A';
const now = 1720094400;
const local = { num: 101, node_id: '!00000065', long_name: 'Meadow', role: 'CLIENT', is_local: true };
const peer = { num: 102, node_id: '!00000066', long_name: 'Orchard', short_name: 'ORCH',
  hops_away: 0, via_mqtt: false, snr_db: 0, last_heard_epoch: now - 83,
  hardware: 'Sample radio', role: 'CLIENT', battery: { state: 'percent', percent: 65 } };
const status = { available: true, port, identity: { num: local.num, name: local.long_name,
  node_id: local.node_id, hardware: 'Sample radio' }, readiness: { transport: 'bound' },
  radio: { region: 'US', preset: 'LongFast' }, mesh: { nodes_known: 3, heard_directly: 1 },
  freshness: { age_s: 5, last_word_epoch: now - 5, read_at_epoch: now },
  battery: { state: 'percent', percent: 82, voltage: 4 } };
const nodes = { available: true, port, my_node_num: local.num,
  nodes: [local, peer, { ...peer, num: 103, node_id: '!00000067', long_name: 'Lake', short_name: 'LAKE',
    hops_away: 2, snr_db: -4, role: 'ROUTER', battery: { state: 'external' } },
  { num: 104, node_id: '!00000068', long_name: 'Hill', hops_away: 0, via_mqtt: true }],
  channels: [{ index: 0, name: 'Field', role: 'PRIMARY' }, { index: 1, name: 'Team', role: 'SECONDARY' }] };
const edge = { sender: '00000066', receiver: port, network: 'meshtastic', at: now - 42, path: 'direct', hops: 0 };
const history = { at: now, edges: [edge] };
const inbox = { port, kept: 2, dropped: 3, limit: 100, messages: [
  { port, id: '1', at: now - 240, direction: 'out', channel: 0, direct: false, state: 'sent',
    text: 'Meet at the trailhead.' },
  { port, id: '2', at: now - 42, direction: 'in', channel: 1, direct: true, from_id: peer.node_id,
    to_id: local.node_id, text: 'At the east entrance.' },
] };
const provisioned = { unlocked: true, usable: true, gateways: [{ port: 'Gateway A' }], rows: [
  { node_id: 8, label: 'North', role: 'node', attached: true, port: 'Gateway A' },
  { node_id: 9, label: 'South', role: 'host', attached: false },
] };

test('Devices / Mesh resolves through the shell with classified, role-bound commands', () => {
  assert.equal(manifest.slug, 'mesh');
  const router = createRouter(routes, { available: ['mesh'] });
  assert.equal(router.resolve('/work/devices/mesh').slug, 'mesh');
  const registry = createRegistry(registryData, catalog);
  assert.deepEqual(registry.commands.map(item => item.id).sort(), catalog.handlers.slice().sort());
  const current = { role: 'viewer', context: 'document', host: 'webview', capabilities: {} };
  for (const item of registry.commands) {
    assert.equal(item.page, 'mesh');
    assert.equal(item.handler, item.id);
    assert.equal(!registry.reason(item.id, current), ['mesh.refresh', 'mesh.choose', 'mesh.inbox'].includes(item.id));
    assert.equal(item.confirmation, item.dangerClass.includes('READ') ? 'none' : 'required');
  }
  const risk = name => registry.commands.find(item => item.id === 'mesh.' + name).dangerClass;
  assert.deepEqual(risk('send'), ['TX']);
  for (const name of ['clear', 'remove', 'deprovision']) assert.ok(risk(name).includes('ERASES'));
  for (const name of ['attach', 'detach', 'provision', 'rotate']) assert.ok(risk(name).includes('WRITES'));
});

test('a matching receiver and explicit zero hops without MQTT establish a direct link', () => {
  const report = mesh.report(status, nodes, port);
  assert.equal(report.peers.length, 3);
  assert.deepEqual(report.peers.filter(mesh.direct), [peer]);
  for (const via_mqtt of [null, undefined, 0, true]) assert.equal(mesh.direct({ ...peer, via_mqtt }), false);
  for (const hops_away of [null, undefined, '0', 2]) assert.equal(mesh.direct({ ...peer, hops_away }), false);
  for (const bad of [{ port: 'Other' }, { my_node_num: peer.num }, { nodes: [peer] },
    { nodes: [local, peer, peer] }, { available: false }]) {
    assert.equal(mesh.report(status, { ...nodes, ...bad }, port), null);
  }
  assert.equal(mesh.report(status, nodes, 'Other'), null);
});

test('link age uses receiver history only, preserves zero and rejects ambiguous paths and future times', () => {
  assert.equal(mesh.linkAge(history, port, peer), '42 s');
  assert.equal(mesh.linkAge({ at: edge.at, edges: [edge] }, port, peer), '0 s');
  for (const change of [{ receiver: 'Other' }, { network: 'meshcore' }, { at: now + 2 },
    { path: 'reported' }, { sender: '00000067' }, { hops: null }]) {
    assert.equal(mesh.linkAge({ at: now, edges: [{ ...edge, ...change }] }, port, peer), 'Unknown');
  }
  assert.equal(mesh.linkAge(history, port, { ...peer, via_mqtt: true }), 'Unknown');
  assert.equal(mesh.linkAge(null, port, peer), 'Unknown');
  assert.equal(mesh.battery({ state: 'percent', percent: 0 }), '0%');
  assert.equal(mesh.battery({ state: 'unknown' }), 'Unknown');
});

test('only active channels and matching nonlocal node IDs are destinations', () => {
  const report = mesh.report(status, { ...nodes, channels: [...nodes.channels, { index: 2, role: 'DISABLED' }],
    nodes: [local, peer, { ...peer, num: 109 }, { ...peer, num: 110, is_local: true }] }, port);
  assert.deepEqual(report.destinations, [peer]);
  assert.deepEqual(report.channels, nodes.channels);
});

test('inbox is newest first, port scoped and never treats a send as delivery', () => {
  assert.deepEqual(mesh.inboxRows(inbox, port).map(m => m.id), ['2', '1']);
  assert.equal(inbox.messages[0].id, '1');
  for (const bad of [{ kept: 0 }, { port: 'B' }, { messages: [inbox.messages[0], inbox.messages[0]] },
    { kept: 1, messages: [{ id: '1', port: 'B' }] }, { kept: 1, messages: [{ id: 'x', port }] }]) {
    assert.equal(mesh.inboxRows({ ...inbox, ...bad }, port), null);
  }
  assert.match(mesh.outcome({ state: 'sent' }), /Delivery unconfirmed/);
  assert.match(mesh.outcome({ state: 'uncertain' }), /Send uncertain/);
  assert.match(mesh.outcome({ gated: true }), /refused/);
  assert.match(mesh.outcome({}), /unknown/);
});

test('offline shell, keyboard, overflow, review, stale data and access changes', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1536, height: 1152 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/mesh']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/query', 'kit/grid', 'pages/devices/mesh']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ registryData, catalog, status, nodes, history, inbox, provisioned }) => {
        const initial = { documentId: 'mesh-test', revision: 1, connected: true, host: 'browser',
          role: 'operator', page: 'Mesh', breadcrumb: 'Devices / Mesh', session: 'Synthetic replay',
          devices: [{ id: 'meadow', port: status.port, label: 'Meadow · Sample A', link: 'Replay' }],
          currentDevice: 'meadow', document: { shown: 3, total: 3, selected: 0, dropped: inbox.dropped } };
        const frame = WorkspaceFrame.mount(document, { initial });
        let frameRevision = initial.revision;
        window.requests = [];
        window.reviews = [];
        window.stops = 0;
        window.sample = { status, nodes, inbox, provisioned };
        const fixture = {
          synthetic: true, history,
          get(path) {
            requests.push(path);
            if (path === '/api/nodes-status') return sample.provisioned;
            if (path === '/api/mesh/status' && window.ambiguous) {
              return { available: false, reason: 'port-required', ports: ['Sample A', 'Sample B'] };
            }
            if (path.startsWith('/api/mesh/status')) return sample.status;
            if (path === '/api/mesh/nodes?port=Sample%20A') return sample.nodes;
            if (path === '/api/mesh/messages?port=Sample%20A') {
              if (window.delay) return new Promise(resolve => { window.resume = () => resolve(sample.inbox); });
              return sample.inbox;
            }
            throw Error('Unexpected fixture read');
          },
          post(path, request, rows) {
            requests.push(path);
            if (path !== '/api/work/query' || request.table !== 'mesh.peers') throw Error('Unexpected table');
            const page = request.expression ? [] : rows;
            return { revision: request.revision, requestRevision: request.requestRevision,
              valid: true, total: rows.length, matched: page.length, page, nextCursor: null };
          },
          replay(event) {
            reviews.push(event);
            return event.id === 'mesh.send' ? { state: 'uncertain' } : { status: 'ok' };
          },
        };
        window.view = WorkspaceRoutes.mountComponent(CCMesh, document.querySelector('#document'), {
          ...initial, fixture, registry: CCCommandRegistry.createRegistry(registryData, catalog),
          emit(event) {
            if (event.type === 'status' && event.status === 'ready') {
              frame.update({ ...initial, revision: ++frameRevision, document: { ...initial.document,
                shown: event.matched, total: event.total, selected: event.selected } });
            }
          },
          stopAll() { window.stops++; },
        });
        await view.ready;
        window.change = (revision, patch) => view.update({ documentId: initial.documentId, revision, ...patch });
      }, { registryData, catalog, status, nodes, history, inbox, provisioned });
      const root = page.locator('.mesh-page');
      const button = name => root.getByRole('button', { name, exact: true });
      const text = () => root.innerText();
      const press = key => page.keyboard.press(key);
      const fit = async () => {
        const overflow = await root.evaluate(root => {
          const issues = [];
          if (document.documentElement.scrollWidth > innerWidth ||
              document.documentElement.scrollHeight > innerHeight) issues.push('window');
          for (const el of [root, ...root.querySelectorAll('section, .mesh-line, summary, button, table, td, label')]) {
            if (el.clientWidth && !el.closest('.cg-viewport') && el.scrollWidth > el.clientWidth) {
              issues.push(el.className || el.textContent);
            }
          }
          return issues;
        });
        assert.deepEqual(overflow, []);
      };
      assert.match(await text(), /Synthetic data/);
      assert.match(await text(), /Direct link unknown \(2\)/);
      assert.match(await text(), /Orchard \(102\) → Meadow \(101\).*Link age 42 s/);
      assert.match(await text(), /Battery measurement age\s+Unknown/);
      await button('Refresh').focus();
      await press('Tab');
      assert.equal(await button('Choose another node').evaluate(b => b.matches(':focus-visible')), true);
      await press('/');
      assert.equal(await root.getByLabel('Filter peers').evaluate(el => el === document.activeElement), true);
      await root.getByRole('gridcell', { name: 'Orchard' }).click();
      await press('ArrowDown');
      assert.match(await root.locator('[role=row][aria-selected=true]').innerText(), /Lake/);
      assert.match(await page.locator('#document-status').innerText(), /1 selected/);
      await root.locator('summary').first().focus();
      await press('Enter');
      assert.match(await text(), /Hops 0 · MQTT No/);
      await root.locator('summary').nth(1).focus();
      await press('Space');
      assert.match(await text(), /Relay identities unknown/);
      await button('Read messages').click();
      assert.deepEqual(await page.evaluate(() => requests.slice().sort()), [
        '/api/mesh/status', '/api/mesh/nodes?port=Sample%20A', '/api/work/query', '/api/nodes-status',
        '/api/mesh/status', '/api/mesh/messages?port=Sample%20A', '/api/mesh/nodes?port=Sample%20A',
      ].sort());
      assert.match(await text(), /Older messages dropped since the last clear · 3/);
      assert.match(await text(), /Delivery unconfirmed/);
      assert.match(await root.locator('tbody tr').first().innerText(), /east entrance/);
      await fit();
      const png = await page.screenshot();
      for (const width of [1024, 512, 390]) {
        await page.setViewportSize({ width, height: 768 });
        await fit();
      }
      await page.setViewportSize({ width: 1536, height: 1080 });
      const draft = root.locator('textarea');
      const dialog = root.getByRole('dialog');
      await draft.fill('é'.repeat(117));
      await press('Enter');
      assert.match(await text(), /Enter a message of 1 to 233/);
      await draft.fill('é'.repeat(116) + 'a');
      await press('Enter');
      assert.equal(await button('Cancel').evaluate(b => b === document.activeElement), true);
      assert.match(await dialog.innerText(), /Everyone on this channel/);
      await press('Escape');
      assert.equal(await draft.evaluate(el => el === document.activeElement), true);
      await press('Enter');
      await dialog.getByRole('button', { name: 'Send message · TX' }).click();
      assert.match(await text(), /Send uncertain/);
      assert.equal(await page.evaluate(() => reviews.length), 1);
      await button('Clear local list · ERASES').click();
      assert.match(await dialog.innerText(), /including any new arrivals/);
      await button('STOP ALL').click();
      assert.equal(await page.evaluate(() => stops), 1);
      await button('Remove · ERASES').first().click();
      assert.match(await dialog.innerText(), /id · "2"/);
      await press('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      await button('Attach locally · WRITES').click();
      assert.match(await dialog.innerText(), /Gateway A/);
      await press('Escape');
      await root.getByLabel('Node ID').fill('65536');
      await button('Provision… · WRITES · ADMIN').click();
      assert.match(await text(), /whole number/);
      await page.evaluate(() => { window.ambiguous = true; });
      await button('Choose another node').click();
      await button('Sample A').click();
      assert.match(await text(), /Owned node ready/);
      await page.evaluate(() => { window.delay = true; });
      await button('Read messages').click();
      await root.getByLabel('Inbox port').fill('Sample B');
      await page.evaluate(() => window.resume());
      assert.doesNotMatch(await text(), /east entrance/);
      await button('Rotate · WRITES · ADMIN').first().click();
      await page.evaluate(() => change(2, { role: 'viewer', port: 'Sample A' }));
      assert.equal(await dialog.count(), 0);
      assert.doesNotMatch(await text(), /Provisioned Nodes|Rotate/);
      assert.equal(await page.evaluate(() => reviews.length), 1);
      await page.evaluate(() => change(3, { fixture: { synthetic: false } }));
      assert.match(await text(), /Load a synthetic mesh fixture/);
      await page.evaluate(() => change(4, { denied: true }));
      await page.evaluate(() => change(2, { denied: false }));
      assert.match(await text(), /Access denied/);
      assert.doesNotMatch(await text(), /Meadow|Orchard/);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.count(), 0);
      return png;
    });
  if (process.env.MESH_PROOF) fs.writeFileSync(process.env.MESH_PROOF, proof);
});
