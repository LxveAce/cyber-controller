'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createHarness } = require('./workspace/harness.cjs');
const { withOfflinePage } = require('./workspace/headless.cjs');
const workspace = path.resolve(__dirname, '../src/ui/web/workspace');
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const page = JSON.parse(read('pages/devices/nodes.json'));
const links = require(path.join(workspace, 'pages/devices/nodes/node-desk.js'));
const extension = JSON.parse(read('pages/devices/nodes/node-desk.json'));
const script = 'pages/devices/nodes/' + extension.name + '.js';
const commands = [...page.commands, ...extension.commands];
const snapshot = { version: 1, revision: 'offline', disabled: {}, commands };
const catalog = { pages: ['nodes'], contexts: ['document'], roles: ['operator', 'viewer'],
  capabilities: [], handlers: commands.map(item => item.handler) };
const relayPath = '/api/device/relayed-firmware';
const sample = {
  unlocked: true, usable: false, why: 'Offline sample. Wireless operation is unverified on hardware.',
  gateways: [{ port: 'USB A', name: 'North gateway' }, { port: 'Replay', simulated: true }],
  rows: [
    { node_id: 3, label: 'East stairs', role: 'host', port: 'node:3', tx_epoch: 2, rx_epoch: 1,
      attached: false, connected: false },
    { node_id: 7, label: 'Ridge', role: 'host', port: 'node:7', tx_epoch: 6, rx_epoch: 3,
      attached: true, connected: true, verified: true },
    { node_id: 9, label: 'Courtyard', role: 'host', port: 'node:9', tx_epoch: 4, rx_epoch: 1,
      attached: true, connected: true, verified: false },
    { node_id: 11, label: 'South hall', role: 'node', port: 'node:11', tx_epoch: 8, rx_epoch: 4,
      attached: true, connected: false, verified: true },
  ],
};
const relay = { connected: true, port: 'USB A', generation: 8, reported: 'marauder',
  simulated: false, relayed_firmware: '' };
const preview = { ...relay, port: 'Replay', generation: 2, simulated: true };
const choices = { parsers: ['lxveos', 'marauder'], relays: [relay, preview] };
const routes = {
  'GET /api/nodes-status': { body: sample },
  ['GET ' + relayPath]: { body: choices },
  'POST /api/nodes/pair': { status: 400, body: { error: 'private failure detail' } },
  'POST /api/nodes/status': { body: { status: 'ok' } },
};

test('the extension belongs only to Nodes and the registry enforces review and operator access', () => {
  assert.equal(extension.version, 1);
  assert.equal(extension.extends, page.slug);
  let registered;
  require('node:vm').runInNewContext(read(script), {
    WorkspaceRoutes: { registerExtension(...args) { registered = args; } },
  });
  assert.deepEqual(registered.slice(0, 2), [page.slug, extension.name]);
  assert.equal(typeof registered[2], 'function');
  assert.equal(page.slug, 'nodes');
  const registry = createRegistry(snapshot, catalog);
  const context = { documentId: 'sample', revision: 1, context: 'document', role: 'operator', host: 'browser' };
  for (const item of extension.commands) {
    assert.equal(item.page, 'nodes');
    assert.equal(item.confirmation, 'required');
    assert.equal(registry.reason(item.id, context), null);
    assert.ok(registry.reason(item.id, { ...context, role: 'viewer' }));
  }
  const event = { documentId: context.documentId, revision: 1, registryRevision: registry.revision,
    id: 'nodes.parser', request: { port: 'USB A', previous: '', generation: 8, firmware: 'lxveos' } };
  assert.deepEqual(registry.resolve(event, context).dangerClass, ['WRITES']);
  assert.throws(() => registry.resolve({ ...event, revision: 2 }, context), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: { port: 'USB A' } }, context), /request/);
});

test('stored, attached, verified and stale are independent observations', async () => {
  const harness = createHarness({ routes });
  const { rows } = await (await harness.fetch('/api/nodes-status')).json();
  const [stored, live, waiting, stale] = rows.map(links.evidence);
  assert.match(stored, /Stored: Yes · Attached: No · Authenticated: No/);
  assert.match(live, /Attached: Yes · Authenticated: Yes/);
  assert.match(waiting, /Attached: Yes · Authenticated: No/);
  assert.match(stale, /Authenticated: Unknown \(stale\)/);
  assert.match(links.evidence({ ...rows[1], simulated: true }), /Authenticated: No \(simulated\)/);
  assert.match(links.evidence({ node_id: 1 }), /Attached: Unknown · Authenticated: Unknown/);
});

test('a reported target cannot choose a parser or restore a simulated choice', () => {
  const data = { ...choices, relays: [relay, { ...preview, relayed_firmware: 'marauder' }] };
  const list = links.choices(data).relays;
  assert.equal(list.get('USB A').relayed_firmware, '');
  assert.equal(list.get('Replay').relayed_firmware, '');
  assert.throws(() => links.choices({ ...choices, relays: [relay, relay] }));
  assert.throws(() => links.choices({ ...choices, parsers: ['lxvenode'] }));
  assert.throws(() => links.choices({ ...choices, relays: [{ ...relay, simulated: null }] }));
});

test('offline Nodes workspace supports keyboard review, pairing failure, status and parser changes',
  { skip: !process.env.NODE_DESK_PROOF && !process.env.NODE_DESK_HEADLESS }, async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
      .replace('<head>', '<head><base href="https://workspace.invalid/">')
      .replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const image = await withOfflinePage(browser, { viewport: { width: 1440, height: 960 } },
      { html, fixtures: { routes }, mount(harness) { window.fixture = harness; } }, async browserPage => {
        const base = 'pages/devices/' + page.slug;
        for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', base]) {
          await browserPage.addStyleTag({ content: read(file + '.css') });
        }
        const manifest = JSON.parse(read('kit/routes.json'));
        manifest.modules = [{ slug: page.slug, page: page.page, extensions: [script],
          panels: [{ name: extension.name, title: extension.title }] }];
        await browserPage.route('https://workspace.invalid/work/assets/' + script, route =>
          route.fulfill({ contentType: 'text/javascript', body: read(script) }));
        for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', base]) {
          await browserPage.addScriptTag({ content: read(file + '.js') });
        }
        await browserPage.evaluate(async ({ snapshot, catalog, relayPath, manifest }) => {
          const initial = { documentId: 'wireless', revision: 1, host: 'browser', role: 'operator',
            connected: true, page: 'Nodes', breadcrumb: 'Devices / Nodes', session: 'Offline sample',
            devices: [{ id: 'USB A', label: 'North gateway', link: 'Connected' }],
            safety: { sure: false }, jobs: [], warnings: 0, recordings: 0, age: 1 };
          const frame = WorkspaceFrame.mount(document, { initial });
          const load = async path => (await fixture.fetch(path)).json();
          window.data = await load('/api/nodes-status');
          window.choices = await load(relayPath);
          window.writes = [];
          let revision = 1;
          let statusRevision = 1;
          const context = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            requestStop: frame.requestStop,
            emit(event) {
              if (event.type === 'status') frame.update({ ...initial, revision: ++statusRevision,
                document: { shown: event.matched, total: event.total, selected: event.selected } });
            },
            async get(path) {
              if (path === '/api/nodes-status') return structuredClone(data);
              if (path !== relayPath) throw Error(path);
              if (window.delay) return new Promise(resolve => { window.finish = resolve; });
              return structuredClone(choices);
            },
            async post(path, body) {
              if (path === '/api/work/query') {
                if (body.tableRef !== 'nodes') throw Error('Unexpected table');
                const rows = data.rows.map(CCNodes.row);
                const page = body.expression ? [] : rows;
                return { revision: body.revision, valid: true, page, total: rows.length,
                  matched: page.length, nextCursor: null };
              }
              writes.push([path, body]);
              if (path === relayPath) {
                const row = choices.relays.find(row => row.port === body.port);
                if (!row || row.simulated || row.generation !== body.generation) throw Error('Wrong relay');
                row.relayed_firmware = body.firmware;
                return { port: row.port, relayed_firmware: row.relayed_firmware };
              }
              if (window.paired && path === '/api/nodes/pair') return { status: 'ok' };
              const reply = await fixture.fetch(path, { method: 'POST' });
              if (!reply.ok) throw { status: reply.status, ...await reply.json() };
              return reply.json();
            },
          };
          const router = WorkspaceRoutes.createRouter(manifest);
          const route = router.resolve('/work/devices/nodes');
          window.view = await router.mountPage(route.slug, CCNodes, document.querySelector('#document'), context);
          window.change = extra => view.update({ ...initial, revision: ++revision, registry: context.registry, ...extra });
          await view.ready;
        }, { snapshot, catalog, relayPath, manifest });
        const area = browserPage.getByRole('region', { name: 'Pairing and gateway status' });
        const button = name => area.getByRole('button', { name, exact: true });
        const field = name => area.getByLabel(name, { exact: true });
        const stored = field('Stored node');
        const refresh = browserPage.getByRole('button', { name: 'Refresh links' });
        const key = chord => browserPage.keyboard.press(chord);
        const calls = () => browserPage.evaluate(() => writes);
        const dialog = area.getByRole('dialog');
        const active = target => target.evaluate(el => el === document.activeElement);
        const relayBox = field('Relay');
        const parser = field('Parser');
        const again = button('Pair again · ADMIN + WRITES');
        const apply = button('Apply parser · WRITES');
        const show = async words => browserPage.getByText(words).first().waitFor();
        assert.equal(await browserPage.getByRole('grid').count(), 1);
        await browserPage.getByRole('heading', { name: extension.title }).waitFor();
        await stored.focus();
        await key('ArrowDown');
        await show(/Stored: Yes · Attached: No · Authenticated: No/);
        await key('ArrowDown');
        await show(/Stored: Yes · Attached: Yes · Authenticated: Yes/);
        assert.equal(await area.getByText('Connected gateways · North gateway (USB A)').count(), 1);
        await again.focus();
        await key('Enter');
        assert.ok(await active(button('Cancel')));
        await key('Shift+Tab');
        assert.ok(await active(dialog.getByText('STOP ALL')));
        await key('Escape');
        await dialog.waitFor({ state: 'hidden' });
        assert.ok(await active(again));
        await key('Enter');
        await key('Control+Shift+F12');
        await dialog.waitFor({ state: 'hidden' });
        assert.deepEqual(await calls(), []);
        await browserPage.locator('#hide-results').click();
        await again.click();
        await button('Pair again').click();
        await show(/Pairing failed/);
        assert.doesNotMatch(await browserPage.locator('#document').innerText(), /private failure detail/);
        await stored.selectOption('7');
        await button('Request status · TX').click();
        await button('Request status').click();
        await show(/Requested\. Refresh/);
        assert.deepEqual(await calls(), [
          ['/api/nodes/pair', { node_id: 7, label: '', rotate: true }],
          ['/api/nodes/status', { node_id: 7 }],
        ]);
        await browserPage.evaluate(() => { window.paired = true; });
        await field('New node ID').fill('16');
        await field('New label (optional)').fill('Meadow');
        await key('Tab');
        await key('Enter');
        await button('Pair new node').click();
        await show(/Paired\. Verify/);
        assert.deepEqual((await calls())[2], ['/api/nodes/pair', { node_id: 16, label: 'Meadow', rotate: false }]);
        await relayBox.selectOption('USB A');
        assert.equal(await parser.inputValue(), '');
        await parser.focus();
        await key('ArrowDown');
        await key('Tab');
        assert.ok(await active(apply));
        await key('Enter');
        await key('Tab');
        await key('Enter');
        await show(/Parser selected/);
        await relayBox.selectOption('USB A');
        assert.equal(await parser.inputValue(), 'lxveos');
        await parser.selectOption('');
        await apply.click();
        await button('Apply parser').click();
        await show(/Parser cleared/);
        assert.deepEqual((await calls()).slice(3), [
          [relayPath, { port: 'USB A', generation: 8, previous: '', firmware: 'lxveos' }],
          [relayPath, { port: 'USB A', generation: 8, previous: 'lxveos', firmware: '' }],
        ]);
        await stored.selectOption('9');
        await show(/Stored: Yes · Attached: Yes · Authenticated: No/);
        await relayBox.selectOption('Replay');
        await parser.selectOption('lxveos');
        await button('Preview parser · WRITES').click();
        await button('Preview parser').click();
        await show(/Simulated link · No board authority · Reported firmware: marauder · Selected parser: lxveos/);
        assert.equal((await calls()).length, 5);
        await parser.focus();
        await area.evaluate(el => el.scrollIntoView({ block: 'end' }));
        const proof = await browserPage.screenshot();
        await browserPage.evaluate(() => { choices.relays.pop(); return change({}); });
        await relayBox.waitFor();
        assert.equal(await relayBox.locator('option').count(), 2);
        assert.doesNotMatch(await area.innerText(), /Selected parser: lxveos/);
        await browserPage.evaluate(prev => { choices.relays.push(prev); return change({}); }, preview);
        await relayBox.selectOption('Replay');
        assert.equal(await parser.inputValue(), '');
        await browserPage.evaluate(() => {
          data.rows[1].simulated = true;
          return change({});
        });
        await stored.selectOption('7');
        await show(/Authenticated: No \(simulated\)/);
        assert.ok(await again.isDisabled());
        assert.ok(await button('Request status · TX').isDisabled());
        await browserPage.evaluate(() => {
          data.rows[1].simulated = false;
          return change({});
        });
        await stored.selectOption('7');
        await again.click();
        await browserPage.evaluate(() => change({ role: 'viewer' }));
        assert.equal(await dialog.isVisible(), false);
        await stored.selectOption('7');
        assert.ok(await again.isDisabled());
        await browserPage.evaluate(({ snapshot, catalog }) => {
          snapshot.commands.find(item => item.id === 'nodes.status').dangerClass = ['WRITES'];
          return change({ registry: CCCommandRegistry.createRegistry(snapshot, catalog) });
        }, { snapshot, catalog });
        await stored.selectOption('7');
        const changed = button('Request status · WRITES');
        assert.ok(await changed.isDisabled());
        assert.match(await changed.getAttribute('aria-description'), /Command changed/);
        await browserPage.evaluate(() => change({}));
        await stored.selectOption('7');
        await refresh.click();
        await stored.waitFor();
        assert.equal(await stored.inputValue(), '');
        assert.ok(await again.isDisabled());
        await browserPage.evaluate(() => {
          document.body.dataset.theme = 'light';
          document.body.dataset.density = 'touch';
        });
        await browserPage.evaluate(() => { document.body.style.zoom = '200%'; });
        assert.ok(await area.evaluate(el => el.scrollWidth <= el.clientWidth));
        await browserPage.evaluate(() => { document.body.style.zoom = ''; });
        await browserPage.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
        for (const width of [1024, 640, 480]) {
          await browserPage.setViewportSize({ width, height: 768 });
          assert.ok(await area.evaluate(el => [el, ...el.querySelectorAll('.nodes-bar, .nodes-line')]
            .every(item => !item.clientWidth || item.scrollWidth <= item.clientWidth)));
        }
        await browserPage.evaluate(() => change({ connected: false }));
        assert.equal(await area.isVisible(), false);
        await browserPage.evaluate(async () => {
          window.delay = true;
          const pending = change({});
          await Promise.resolve();
          await change({ denied: true });
          finish(choices);
          await pending;
        });
        assert.equal(await area.isVisible(), false);
        await browserPage.evaluate(() => { data.unlocked = false; return change({ denied: false }); });
        assert.match(await browserPage.locator('#document').innerText(), /Vault locked/);
        assert.doesNotMatch(await browserPage.locator('#document').textContent(), /Ridge|Replay|USB A/);
        assert.equal((await calls()).length, 5);
        await browserPage.evaluate(() => { view.destroy(); view.destroy(); });
        assert.equal(await browserPage.locator('#document').evaluate(el => el.childElementCount), 0);
        assert.equal(await area.count(), 0);
        return proof;
      });
    if (process.env.NODE_DESK_PROOF) fs.writeFileSync(process.env.NODE_DESK_PROOF, image, { flag: 'wx' });
  });
