'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const scanner = require(path.join(workspace, 'pages/devices/scanner-nodes.js'));
const manifest = require(path.join(workspace, 'pages/devices/scanner-nodes.json'));
const board = {
  id: 'aaaa00000001', name: 'North', board: 'c6', port: 'USB A', saved: true,
  ble_enabled: true, link_state: 'ready', role: 'hub', is_hub: true, firmware: 'sample',
  health: { run_state: 'idle', last_sweep_ms: 90, sweeps: 8, networks: 14, devices: 0,
    board_dropped: 2, seq_lost: 1, bad_lines: 0, plan_version: 3, plan_state: 'accepted' },
};
const link = { node_id: board.id, state: 'ready', port: board.port };
const state = { nodes: [board], links: [link], candidates: [], available: true, loaded: true };
const hub = { last_hub: board.id, members: [], discrepancies: [] };
const uncertain = { ...hub, discrepancies: [{ id: board.id, kind: 'hub_role_unconfirmed' }] };

test('a remembered hub needs fresh wired identity and explicit role evidence', () => {
  assert.equal(scanner.hubRole(state, null).status, 'unavailable');
  assert.equal(scanner.hubRole(state, { ...hub, last_hub: null }).status, 'absent');
  assert.equal(scanner.hubRole({ ...state, links: [] }, hub).status, 'absent');
  for (const change of [{ via: 'relay' }, { link_state: 'lost' }, { port: 'USB B' }]) {
    assert.equal(scanner.hubRole({ ...state, nodes: [{ ...board, ...change }] }, hub).status, 'absent');
  }
  assert.equal(scanner.hubRole(state, uncertain).status, 'unconfirmed');
  const wired = { ...board, role: 'usb', is_hub: false, name: 'Active hub' };
  assert.equal(scanner.hubRole({ ...state, nodes: [wired] }, hub).status, 'unconfirmed');
  assert.equal(scanner.hubRole(state, hub).status, 'confirmed');
});

test('reported counts preserve measured zero, loss and missing evidence separately', () => {
  assert.deepEqual(scanner.counts(board.health), [8, 14, 0, 2, 1, 0]);
  assert.deepEqual(scanner.counts({ last_sweep_ms: null, sweeps: 0, networks: 0,
    devices: 0, board_dropped: 0, seq_lost: 3, bad_lines: 0 }), [null, null, null, null, 3, null]);
  assert.deepEqual(scanner.counts({ last_sweep_ms: 0, sweeps: 0, networks: -1,
    devices: '5', bad_lines: Infinity }), [0, null, null, null, null, null]);
  assert.deepEqual(scanner.counts(), Array(6).fill(null));
});

test('the registry checks fixture access, role, target, revision and consequences', () => {
  const registry = scanner.createRegistry(manifest);
  const current = { documentId: 'desk', revision: 1, role: 'operator', host: 'browser',
    context: 'document', capabilities: { fixture: true, local: true } };
  assert.equal(registry.commands.length, 17);
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, current), null);
    assert.ok(registry.reason(item.id, { ...current, capabilities: {} }));
    assert.equal(!registry.reason(item.id, { ...current, role: 'viewer' }), item.label === 'Open flash list');
    if (!['Open flash list', 'Check folder', 'Stop'].includes(item.label)) {
      assert.equal(item.confirmation, 'required');
    }
  }
  const event = { id: 'scanners.pair', documentId: 'desk', revision: 1,
    registryRevision: registry.revision, request: { hub: board.id, seconds: 60 } };
  assert.ok(registry.resolve(event, current).dangerClass.includes('TX'));
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, current), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: { seconds: 60 } }, current), /request/);
  assert.ok(registry.reason('scanners.folder', { ...current, capabilities: { fixture: true } }));
});

if (process.env.SCANNER_NODES_PROOF) test('offline shell, keyboard, reviews and responsive panes', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const second = { id: 'bbbb00000002', name: 'West', board: 's3', saved: false,
    role: 'usb', port: 'USB B', link_state: 'ready', led: { kind: 'gpio', gpio: 4 },
    health: { plan_version: 2, plan_state: 'rejected:busy', run_state: 'idle' } };
  const fixture = {
    synthetic: true, hub: { ...uncertain, members: [
      { id: 'cccc00000003', state: 'pending', foreign: true, rssi: -72 },
      { id: 'dddd00000004', state: 'admitted', rssi: 0 },
    ] },
    state: { ...state, nodes: [board, second], links: [link, { ...link, node_id: second.id, port: second.port }],
      candidates: [{ port: 'USB C', in_use: true }, { port: 'USB D', in_use: false }],
      firmware: { name: 'Sample build', version: '1', boards: [], builds: [], verification: 'Sample only.' } },
    events: { dropped: 2, rows: [{ id: board.id, kind: 'Plan', detail: 'Accepted' },
      { id: second.id, kind: 'Note', detail: 'Waiting for report' }] },
    results: [
      { id: 'scanners.stop', request: { id: board.id }, reply: { outcome: 'Stop unconfirmed.' } },
      { id: 'scanners.restart', request: { id: board.id },
        reply: { error: 'confirm_required', reasons: ['Example warning.'], notes: ['Check the board.'] } },
    ],
    folder: { path: 'sample', name: 'Example', version: '2', first: [{ chip: 'c6', file: 'sample.bin' }],
      verification: 'Example check', update: { why: 'Update unavailable.' } },
  };
  const png = await withOfflinePage(browser, { viewport: { width: 1366, height: 768 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/frame', 'kit/tokens', 'pages/devices/scanner-nodes']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/frame', 'pages/devices/scanner-nodes']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(({ fixture, manifest }) => {
        const initial = { documentId: 'desk', revision: 1, page: 'Scanner nodes',
          breadcrumb: 'Devices / Scanner nodes', session: 'Offline sample', host: 'browser',
          connected: false, devices: fixture.state.nodes.map(n => ({ id: n.id, label: n.name })),
          document: { shown: 2, total: 2, selected: 0 } };
        const frame = WorkspaceFrame.mount(document, { initial,
          fetch: async () => ({ status: 503, json: async () => ({ error: 'Offline fixture' }) }) });
        window.events = [];
        window.sample = fixture;
        window.view = CCScannerNodes.mount(document.querySelector('#document'), {
          ...initial, role: 'operator', capabilities: { local: true }, fixture,
          registry: CCScannerNodes.createRegistry(manifest), emit: e => events.push(e),
          requestStop: frame.requestStop,
        });
      }, { fixture, manifest });
      const root = page.locator('#document');
      const button = name => root.getByRole('button', { name });
      const key = name => page.keyboard.press(name);
      const fit = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, main, #document, #document *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.className || el.tagName)), []);
      assert.match(await root.innerText(), /Fixture/);
      assert.match(await root.innerText(), /Waiting for report/);
      assert.match(await root.innerText(), /rejected.*busy/);
      assert.equal(await button(/In use/).isDisabled(), true);
      await root.getByRole('tab', { name: 'Boards' }).focus();
      await key('ArrowRight');
      assert.match(await root.innerText(), /Hub role not confirmed/);
      assert.equal(await button(/Pair for/).isDisabled(), true);
      await key('ArrowLeft');
      assert.ok(await root.getByRole('tab', { name: 'Boards' }).evaluate(el => el.matches(':focus-visible')));
      await fit();
      const proof = await page.screenshot();
      assert.deepEqual(await root.locator('dd').allTextContents(),
        ['8', '14', '0', '2', '1', '0', ...Array(6).fill('Unknown')]);
      await button(/^Stop/).first().click();
      assert.match(await root.innerText(), /Stop unconfirmed/);
      await root.getByLabel('Name', { exact: true }).first().fill('East');
      await button(/^Save/).first().click();
      assert.match(await root.getByRole('dialog').innerText(), /East/);
      await key('Escape');
      await button(/Remove/).click();
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      assert.match(await root.getByRole('dialog').innerText(), /Remove aaaa00000001 from saved boards/);
      await key('Escape');
      assert.match(await root.innerText(), /Cancelled/);
      await button(/Restart/).first().click();
      assert.match(await root.getByRole('dialog').innerText(), /Example warning/);
      await key('Control+Shift+F12');
      assert.equal(await root.getByRole('dialog').count(), 0);
      assert.equal(await page.locator('#receipts').isVisible(), true);
      await page.locator('#hide-results').click();
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 2,
        fixture: { ...sample, events: { rows: [{ detail: '<b>Waiting for report</b>' }] },
          hub: { ...sample.hub, last_hub: null, discrepancies: [] } } }));
      assert.match(await root.innerText(), /<b>Waiting for report<\/b>/);
      await root.getByRole('tab', { name: 'Hub' }).click();
      assert.match(await root.innerText(), /No hub/);
      assert.equal(await button(/Admit/).isDisabled(), true);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 3,
        fixture: { ...sample, hub: { ...sample.hub, discrepancies: [] } } }));
      await button(/Pair for/).click();
      assert.match(await root.getByRole('dialog').innerText(), /TX/);
      await root.getByRole('dialog').getByRole('button', { name: /Pair for/ }).click();
      assert.match(await root.innerText(), /No request sent/);
      await button(/Admit/).click();
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 4, fixture: sample }));
      assert.equal(await root.getByRole('dialog').count(), 0);
      await page.setViewportSize({ width: 512, height: 384 });
      for (const name of ['Hub', 'Boards', 'Firmware']) {
        await root.getByRole('tab', { name }).click();
        await fit();
      }
      await root.getByLabel('Folder', { exact: true }).fill('sample');
      await button(/Check folder/).click();
      assert.match(await root.innerText(), /sample.bin/);
      await root.getByLabel('Folder', { exact: true }).fill('other');
      assert.doesNotMatch(await root.innerText(), /sample.bin/);
      await button(/Open flash list/).click();
      assert.equal(await page.evaluate(() => events.at(-1).page), 'firmware');
      await page.evaluate(() => {
        view.update({ documentId: 'desk', revision: 5, role: 'viewer', pane: 'boards' });
        view.update({ documentId: 'desk', revision: 4, role: 'operator' });
      });
      assert.equal(await button(/Remove/).isDisabled(), true);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 6, role: 'operator', status: 'stale' }));
      assert.equal(await button(/Remove/).isDisabled(), true);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 7, status: 'denied' }));
      assert.match(await root.innerText(), /Access denied/);
      assert.doesNotMatch(await root.innerText(), /North/);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 8, status: 'ready',
        fixture: { ...sample, synthetic: false } }));
      assert.doesNotMatch(await root.innerText(), /North/);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 9,
        fixture: { synthetic: true, state: { available: true, loaded: true, nodes: [], links: [], candidates: [] } } }));
      assert.match(await root.innerText(), /Connect a scanner board by USB/);
      assert.match(await root.innerText(), /No boards saved/);
      await root.getByRole('tab', { name: 'Hub' }).click();
      assert.match(await root.innerText(), /Hub report unavailable/);
      assert.equal(await button(/Pair for/).isDisabled(), true);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return proof;
    });
  fs.writeFileSync(process.env.SCANNER_NODES_PROOF, png);
});
