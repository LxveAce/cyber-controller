'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { execFileSync } = require('node:child_process');
const { fakeDocument, tagged } = require('./fake_dom.cjs');
const { createHarness } = require('./workspace/harness.cjs');
const { withOfflinePage } = require('./workspace/headless.cjs');
const workspace = path.resolve(__dirname, '../src/ui/web/workspace');
const pageName = 'pages/devices/scanner-nodes';
const manifest = require(path.join(workspace, pageName + '.json'));
const extension = require(path.join(workspace, pageName, 'node-stats.json'));
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const script = pageName + '/node-stats.js';
let mount;
vm.runInNewContext(read(script), {
  WorkspaceRoutes: { registerExtension(slug, name, fn) {
    assert.equal(slug, manifest.slug);
    assert.equal(name, extension.name);
    mount = fn;
  } },
});

const hub = 'aaaa00000001';
const east = 'bbbb00000002';
const west = 'cccc00000003';
const base = {
  saved: true, board: 'c6', link_state: 'ready', wireless: true, role: 'air',
  health: { last_sweep_ms: 120, sweeps: 6, networks: 21, devices: 0, board_dropped: 2 },
};
const counts = {
  board_suppressed: null, sightings: 18, host_filtered: 3, replays: 1, late: 2,
  invalid_signal: 1, invalid_time: 0, seq_lost: 4, bad_lines: 1,
  via: west, hops: 2, frames: 38, retries: 7, age_ms: 300, route_age_ms: 1500,
};
const nodes = [
  { ...base, id: east, name: 'East', via: west, stats: counts },
  { ...base, id: west, name: 'West', via: hub, health: { last_sweep_ms: null, sweeps: 0 },
    stats: { ...counts, via: hub, hops: 1, frames: 12, retries: 0, seq_lost: 0, replays: 0,
      sightings: 12, bad_lines: 0, host_filtered: 0, late: 0, invalid_signal: 0,
      age_ms: 0, route_age_ms: 0 } },
];
const state = { available: true, loaded: true, links: [], candidates: [], nodes };

const preview = state => ({ role: 'viewer', fixture: { synthetic: true, state } });

function report(host) {
  const values = tagged(host, 'dd');
  const fields = tagged(host, 'dt').map((el, i) => [el.textContent, values[i].textContent]);
  return { text: host.textContent, fields: Object.fromEntries(fields) };
}

function display(node) {
  const host = fakeDocument().createElement('div');
  mount(host, preview({ nodes: [node] }));
  return report(host);
}

test('offline scanner snapshots keep measured zero, missing reports and origins distinct', async () => {
  const h = createHarness({ routes: { 'GET /api/scanners/state': { body: state } } });
  const data = await (await h.fetch('/api/scanners/state')).json();
  const host = fakeDocument().createElement('div');
  const panel = mount(host, preview(data));
  const [a, b] = host.children.map(report);
  assert.ok(a.text.includes(east));
  assert.ok(b.text.includes(west));
  assert.equal(a.fields.Devices, '0');
  assert.equal(a.fields['Board drops'], '2');
  assert.equal(a.fields.Suppressed, 'Unknown');
  assert.match(a.text, /does not report suppression/);
  assert.equal(a.fields.Retries, '7');
  assert.equal(a.fields.Lost, '4');
  assert.equal(a.fields['Host filtered'], '3');
  assert.equal(b.fields.Retries, '0');
  assert.equal(b.fields.Lost, '0');
  assert.equal(b.fields.Sweeps, 'Unknown');
  assert.match(b.text, /No survey status/);
  assert.match(b.text, /Route age 0 ms/);
  const first = tagged(host, 'details')[0];
  first.open = true;
  first.children[0].focus();
  panel.update(preview({ nodes: [data.nodes[1], data.nodes[0]] }));
  assert.equal(tagged(host, 'details')[1].open, true);
  assert.equal(host.ownerDocument.activeElement, tagged(host, 'summary')[1]);
  assert.equal(report(host.children[0]).fields.Retries, '0');
  panel.unmount();
  assert.equal(host.textContent, '');
  assert.deepEqual(data, state);
});

test('access changes discard previous board data and only marked fixtures render', () => {
  const host = fakeDocument().createElement('div');
  const panel = mount(host, { role: 'operator', fixture: { state } });
  assert.doesNotMatch(host.textContent, /East/);
  panel.update(preview(state));
  assert.match(host.textContent, /East/);
  panel.update({ status: 'denied' });
  assert.equal(host.textContent, '');
  panel.update({ status: 'ready' });
  assert.doesNotMatch(host.textContent, /East/);
  panel.update(preview({ nodes: [] }));
  assert.match(host.textContent, /No boards/);
  panel.update({ ...preview(state), role: 'guest' });
  assert.equal(host.textContent, '');
});

test('missing and invalid evidence stays unknown and board text stays text', () => {
  const absent = display({ ...nodes[0], stats: null });
  assert.equal(absent.fields.Lost, 'Unknown');
  assert.match(absent.text, /No delivery interval/);
  const partial = display({ ...nodes[0], stats: { via: '<img>', retries: '0',
    host_filtered: -1, frames: Infinity, route_age_ms: null } });
  assert.match(partial.text, /Via <img>/);
  assert.match(partial.text, /Route age Unknown/);
  assert.equal(partial.fields.Retries, 'Unknown');
  assert.equal(partial.fields['Host filtered'], 'Unknown');
  assert.equal(partial.fields.Frames, 'Unknown');
  assert.match(partial.text, /Frames, Retries · The hub has not reported/);
  const wired = display({ id: hub, wireless: false, is_hub: true, link_state: 'unplugged',
    stats: { hub_relayed: 42, hub_dropped: 0 } });
  assert.equal(wired.fields.Relayed, '42');
  assert.equal(wired.fields['Hub drops'], '0');
  assert.equal(wired.fields.Retries, undefined);
  assert.match(wired.text, /Last interval/);
});

if (process.env.NODE_STATS_PROOF) test('offline Boards preview with keyboard and narrow layout', async t => {
  const { chromium } = require('playwright-core');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const catalog = JSON.parse(execFileSync('py', ['-3.12', '-c',
    'import json; from src.ui.web.workspace.kit.routes import MANIFEST, discover; ' +
    'print(json.dumps(dict(MANIFEST, modules=discover())))'], { encoding: 'utf8' }));
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('<head>', '<head><base href="https://workspace.invalid/">')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const fixtures = { routes: { 'GET /api/scanners/state': { body: state } } };
  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 1150 } },
    { html, fixtures, mount() {} }, async (page, harness) => {
      await page.route('https://workspace.invalid/work/assets/' + script, route =>
        route.fulfill({ contentType: 'text/javascript', body: read(script) }));
      for (const name of ['kit/frame', 'kit/tokens', pageName]) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/routes', 'kit/registry', 'kit/frame', pageName]) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ harness, manifest, catalog }) => {
        const state = await (await harness.fetch('/api/scanners/state')).json();
        const initial = { documentId: 'desk', revision: 1, page: 'Scanner nodes',
          breadcrumb: 'Devices / Scanner nodes', session: 'Offline sample', host: 'browser',
          connected: false, devices: state.nodes.map(n => ({ id: n.id, label: n.name })),
          document: { shown: state.nodes.length, total: state.nodes.length, selected: 0 } };
        const frame = WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
        const router = WorkspaceRoutes.createRouter(catalog);
        window.view = await router.mountPage(manifest.slug, CCScannerNodes, document.querySelector('#document'), {
          ...initial, role: 'viewer', fixture: { synthetic: true, state },
          registry: CCScannerNodes.createRegistry(manifest), emit() {}, requestStop: frame.requestStop,
        });
      }, { harness, manifest, catalog });
      const root = page.locator('#document');
      assert.equal(await root.getByRole('heading', { name: extension.title }).count(), 1);
      assert.equal(await root.locator('details').count(), 2);
      assert.equal(await root.locator('[aria-label="Reported counts"]').count(), 2);
      const boards = root.getByRole('tab', { name: 'Boards' });
      await boards.focus();
      await page.keyboard.press('ArrowRight');
      assert.equal(await root.getByRole('tab', { name: 'Hub' }).getAttribute('aria-selected'), 'true');
      await page.keyboard.press('ArrowLeft');
      assert.equal(await boards.getAttribute('aria-selected'), 'true');
      await root.locator('summary').first().focus();
      await page.keyboard.press('Tab');
      assert.ok(await root.locator('summary').last().evaluate(el => el.matches(':focus-visible')));
      await page.keyboard.press('Shift+Tab');
      const details = root.locator('details').first();
      assert.ok(await details.locator('summary').evaluate(el => el.matches(':focus-visible')));
      await page.keyboard.press('Enter');
      assert.ok(await details.evaluate(el => el.open));
      assert.match(await details.innerText(), /Late 2/);
      assert.match(await root.innerText(), /Route age 1500 ms/);
      const proof = await page.screenshot();
      await page.keyboard.press('Space');
      assert.equal(await details.evaluate(el => el.open), false);
      await page.evaluate(() => document.body.dataset.theme = 'light');
      await page.setViewportSize({ width: 512, height: 384 });
      assert.ok(await root.evaluate(el => el.scrollWidth <= el.clientWidth));
      await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
      await page.keyboard.press('Enter');
      assert.ok(await details.evaluate(el => el.open));
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 1, status: 'denied' }));
      assert.equal(await root.locator('details').count(), 2);
      await page.evaluate(() => view.update({ documentId: 'desk', revision: 2, status: 'denied' }));
      assert.equal(await root.locator('details').count(), 0);
      assert.match(await root.innerText(), /Access denied/);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return proof;
    });
  fs.writeFileSync(process.env.NODE_STATS_PROOF, png, { flag: 'wx' });
});
