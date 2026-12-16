'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const pane = 'pages/analyze/map-files';
const maps = require(path.join(workspace, pane + '.js'));
const manifest = require(path.join(workspace, pane + '.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const raster = require(path.join(workspace, '../static/map_raster.js'));
const outline = require(path.join(workspace, '../static/map_outline.js'));
const loader = require(path.join(workspace, '../static/map_raster_loader.js'));

const catalog = {
  pages: ['map'], contexts: ['document'], roles: ['operator', 'viewer'], capabilities: ['fixture', 'local'],
  handlers: 'offline coarse tiles area world retry show stop reset source download files folder choose review previous next save'
    .split(' ').map(key => 'map-files.' + key)
};
const snapshot = { version: 1, revision: 'preview', commands: manifest.commands, disabled: {} };

test('Map owns the files pane and checks role, locality and consequences before invocation', () => {
  const router = createRouter(routes, { available: ['map', 'map-files'], authorize: () => true });
  const route = router.resolve('/work/analyze/map?pane=files');
  assert.equal(route.fallback, undefined);
  assert.equal(manifest.slug, 'map-files');
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, 'files');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(item => item.handler), catalog.handlers);
  const current = { context: 'document', role: 'operator', host: 'browser',
    documentId: 'preview', revision: 1, capabilities: { local: true, fixture: true } };
  for (const item of registry.commands) {
    const key = item.id.split('.')[1];
    const local = ['source', 'download', 'files', 'folder', 'choose', 'review', 'previous', 'next', 'save'].includes(key);
    assert.equal(item.id, item.handler);
    assert.equal(registry.reason(item.id, current), null);
    assert.equal(!!registry.reason(item.id, { ...current, role: 'viewer' }), local);
    assert.equal(!!registry.reason(item.id, { ...current, capabilities: { fixture: true } }), local);
    assert.ok(registry.reason(item.id, { ...current, capabilities: { local: true } }));
    assert.deepEqual(item.dangerClass, key === 'download' ? ['WRITES', 'SHARES'] :
      ['save', 'source'].includes(key) ? ['WRITES'] : ['READ']);
  }
  const event = { documentId: 'preview', revision: 1, registryRevision: 'preview',
    id: 'map-files.save', request: { path: 'demo.geojson', digest: 'demo' } };
  assert.equal(registry.resolve(event, current).confirmation, 'required');
  assert.throws(() => registry.resolve({ ...event, request: { path: 'demo.geojson' } }, current), /request/);
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, current), /stale/);
});

test('review keeps zero, missing evidence, source and row identity separate', () => {
  const data = { columns: ['source', 'lat', 'count', 'ssid'], digest: 'sample', rejected: 2,
    rows: [['OpenStreetMap', '0.000000', 0, '<sample>'], ['Local file (unverified)', '-1.25', '', '']] };
  const { records, fields } = maps.cameraTable(data);
  assert.deepEqual(records[0], { row: 1, source: 'OpenStreetMap', lat: 0, count: 0, ssid: '<sample>' });
  assert.equal(records[1].count, null);
  assert.equal(records[1].row, 2);
  assert.equal(fields[2].type, 'number');
  for (const change of [{ columns: ['unknown'] }, { rows: [[1]] }, { rejected: 5000 }, { digest: '' }]) {
    assert.throws(() => maps.cameraTable({ ...data, ...change }));
  }
});

test('cache distinguishes 204 from bad image data, failed reads and invalid coordinates', async () => {
  const calls = [];
  const reader = loader.createLoader({ fetch: async url => {
    calls.push(url);
    return [new Response(null, { status: 204 }), new Response('bad image'),
      new Response(null, { status: 502 })][calls.length - 1];
  } });
  for (const [x, expected] of ['missing', 'decode-error', 'http-error', 'invalid'].entries()) {
    const tile = await reader.loadTile(x === 3 ? '../other' : 'osm', 2, x, 1);
    assert.equal(tile.status, expected);
  }
  assert.deepEqual(calls, [0, 1, 2].map(x => '/api/map-tiles/osm/2/' + x + '/1.png'));
  assert.match(maps.cacheStatus(3, 0, 1), /1 missing · 2 failed/);
  assert.match(maps.cacheStatus(3, 0, 3), /No tiles cached/);
  assert.match(maps.cacheStatus(3, 1, 1), /Partial/);
  assert.match(maps.cacheStatus(3, 3, 0), /Complete/);
});

test('tiles touching only the viewport edge stay outside the review', () => {
  const viewport = { width: raster.TILE_SIZE, height: raster.TILE_SIZE };
  const plan = raster.planView({ bbox: [0, -180, raster.MERC_LAT_LIMIT, 0], provider: 'osm', viewport });
  const visible = maps.visiblePlan(plan, viewport);
  assert.equal(visible.tiles.length, 1);
  assert.deepEqual(maps.tileReview(visible, [[0, 0]]).bounds, [0, 0, 0, 0]);
});

test('review accepts only the chosen provider, missing count and bounded offer', () => {
  assert.equal(outline.parseBbox('0,,10,10'), null);
  const plan = raster.planView({ bbox: outline.parseBbox('-20,-20,20,20'),
    viewport: { width: 1280, height: 360 }, provider: 'osm' });
  assert.ok(plan.ok && plan.tiles.length <= 64);
  const { x, y } = plan.tiles[0];
  const request = maps.tileReview(plan, [[x, y]]);
  const reply = { provider: 'osm', count: 1, cap: 64, review: 'sample', attribution: plan.attribution };
  assert.deepEqual(maps.confirmation(reply, request), { review: 'sample', count: 1 });
  for (const change of [{ count: 2 }, { cap: 65 }, { provider: 'osm-de' }, { review: '' }, { attribution: '' }]) {
    assert.equal(maps.confirmation({ ...reply, ...change }, request), null);
  }
});

function specimen() {
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const styles = ['kit/frame', 'kit/tokens', 'kit/grid', pane];
  const scripts = ['kit/frame', 'kit/registry', 'kit/routes', 'kit/grid', '../static/map_outline',
    '../static/map_raster', '../static/map_raster_loader', pane];
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace')
    .replace('</head>', styles.map(name => '<style>' + read(name + '.css') + '</style>').join('') + '</head>')
    .replace('</body>', scripts.map(name => '<script>' + read(name + '.js') + '</script>').join('') + '</body>');
  return { html, fixtures: {}, mount() {} };
}

async function preview({ catalog, snapshot, routes }) {
  const ctx = window.start = { documentId: 'demo', revision: 1, page: 'Map', role: 'operator',
    host: 'browser', context: 'document', breadcrumb: 'Analyze / Map / Files', session: 'Offline review',
    connected: true, devices: [], document: {}, capabilities: { fixture: true, local: true },
    registry: CCCommandRegistry.createRegistry(snapshot, catalog) };
  WorkspaceFrame.mount(document).update(ctx);
  document.querySelector('.stage').hidden = true;
  const router = WorkspaceRoutes.createRouter(routes);
  window.calls = [];
  window.mode = 'partial';
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = CCMapRaster.TILE_SIZE;
  const pen = canvas.getContext('2d');
  pen.fillStyle = getComputedStyle(document.body).getPropertyValue('--ws-selection');
  pen.fillRect(0, 0, canvas.width, canvas.height);
  const image = await new Promise(done => canvas.toBlob(done));
  const review = {
    ok: true, digest: 'demo-digest', rejected: 2, attribution: '© OpenStreetMap contributors · ODbL',
    columns: ['source', 'lat', 'lon', 'detection_method', 'count', 'first_seen', 'ssid'],
    rows: Array.from({ length: 26 }, (_, i) => [i % 2 ? 'Local file (unverified)' : 'OpenStreetMap',
      (i / 100).toFixed(6), (-i / 50).toFixed(6), i % 2 ? 'File' : 'Community', i % 2 ? i : '',
      i % 2 ? '12:00 UTC' : '', '<sample>'])
  };
  let tiles = 0;
  ctx.fixture = {
    documentId: ctx.documentId, revision: 1, synthetic: true,
    async fetch(url, options) {
      calls.push({ url });
      if (url === '/api/maps/world-outline') {
        if (calls.length === 1) return new Response(null, { status: 503 });
        return Response.json({ type: 'FeatureCollection', features: [{ geometry: {
          type: 'Polygon', coordinates: [[[-20, -20], [20, -20], [20, 20], [-20, -20]]]
        } }] });
      }
      if (!url.startsWith('/api/map-tiles/')) throw Error('Unexpected path');
      if (mode === 'delay') return new Promise(done => {
        options.signal.addEventListener('abort', () => done(new Response(image)));
      });
      if (mode === 'empty') return new Response(null, { status: 204 });
      if (mode === 'failure') return new Response(null, { status: 502 });
      tiles++;
      if (tiles === 1) return new Response(null, { status: 204 });
      if (tiles === 2) return new Response(null, { status: 502 });
      return new Response(image);
    },
    async post(url, body) {
      calls.push({ url, body });
      if (url === '/api/maps/tile-cache') {
        if (body.action === 'review') return { count: body.missing.length, provider: body.provider,
          attribution: CCMapRaster.getProvider(body.provider).attribution, review: 'sample', cap: 64 };
        return { saved: 1, cached: 0, failed: 0 };
      }
      if (url !== '/api/maps/camera-file') throw Error('Unexpected path');
      if (body.action === 'folder') return { ok: true, folder: '/demo', truncated: true,
        files: [{ name: 'sample.geojson', size: 1200 }, { name: 'notes.csv', size: 90 }] };
      if (body.action === 'export') return { ok: true, saved: 'sample.csv' };
      if (mode === 'late') return new Promise(done => { window.finish = () => done(review); });
      return review;
    }
  };
  window.view = await router.mountPage('map-files', CCMapFiles, document.querySelector('#document'), ctx);
}

if (process.env.MAP_FILES_PROOF || process.env.MAP_FILES_HEADLESS) {
  test('offline shell handles keyboard, cache gaps, one-time review, file pages and stale replies', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const viewport = { width: 1360, height: 860 };
    const png = await withOfflinePage(browser, { viewport }, specimen(), async page => {
      await page.evaluate(preview, { catalog, snapshot, routes });
      const panel = page.locator('.map-files');
      const command = key => panel.locator('[data-command="map-files.' + key + '"]');
      const press = key => page.keyboard.press(key);
      const tab = async key => {
        await press('Tab');
        assert.ok(await command(key).evaluate(el => el === document.activeElement &&
          el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none'), key);
      };
      const overflow = async () => assert.deepEqual(await page.evaluate(() =>
        ['html', 'main', '#document', '.map-files', '.mf-bar', '.mf-line', '.mf-table'].flatMap(selector =>
          [...document.querySelectorAll(selector)].filter(el => el.scrollWidth > el.clientWidth)
            .map(el => [selector, el.scrollWidth, el.clientWidth]))), []);
      const confirm = async key => {
        await command(key).click();
        assert.equal(await page.locator('dialog[open] :focus').textContent(), 'Cancel');
        await press('Tab');
        await press('Enter');
      };
      await command('retry').click();
      await panel.locator('svg[role="img"] path').waitFor();
      assert.match(await panel.innerText(), /Natural Earth · public domain/);
      const bounds = panel.getByLabel('Area', { exact: true }).first();
      await bounds.fill('1,,3,4');
      await press('Enter');
      assert.match(await panel.innerText(), /Enter S,W,N,E/);
      await bounds.fill('-20,-20,20,20');
      await press('Enter');
      await command('world').click();
      assert.equal(await bounds.inputValue(), '');
      await command('coarse').focus();
      await tab('tiles');
      await press('Enter');
      assert.equal(await page.evaluate(() => calls.length), 2);
      const area = panel.getByLabel('Area', { exact: true }).last();
      await area.fill('-20,-20,20,20');
      await tab('show');
      await press('Enter');
      await panel.getByText(/Partial ·/).waitFor();
      assert.match(await panel.innerText(), /1 missing · 1 failed/);
      assert.match(await panel.innerText(), /© OpenStreetMap contributors © CARTO/);
      await overflow();
      await confirm('source');
      assert.equal(await page.evaluate(() => calls.at(-1).body.missing.length), 1);
      await command('download').click();
      await press('Escape');
      await page.locator('dialog[open]').waitFor({ state: 'detached' });
      assert.equal(await page.evaluate(() => calls.at(-1).body.action), 'review');
      await confirm('download');
      assert.deepEqual(await page.evaluate(() => calls.at(-1).body),
        { action: 'download', review: 'sample', count: 1, confirm: true });
      assert.match(await panel.innerText(), /1 saved · 0 already cached/);
      assert.ok(await command('download').isHidden());
      await page.evaluate(() => { window.mode = 'failure'; });
      await command('show').click();
      await panel.getByText(/Could not load tiles/).waitFor();
      assert.ok(await command('source').isDisabled());
      await page.evaluate(() => { window.mode = 'empty'; });
      await command('show').click();
      await panel.getByText(/No tiles cached/).waitFor();
      assert.ok(await panel.getByRole('img', { name: /coastline/ }).isVisible());
      await confirm('source');
      await panel.locator('select').selectOption('osm');
      assert.ok(await command('download').isHidden());
      await page.evaluate(() => { window.mode = 'delay'; });
      await command('show').click();
      await command('stop').click();
      assert.match(await panel.innerText(), /Stopped/);
      await command('reset').click();
      assert.equal(await area.inputValue(), '');
      await command('offline').focus();
      await tab('files');
      await press('Enter');
      await command('folder').click();
      assert.match(await panel.innerText(), /limited to 200/);
      assert.equal(await command('choose').count(), 1);
      await command('choose').click();
      const file = panel.getByLabel('Full local path');
      assert.equal(await file.inputValue(), '/demo/sample.geojson');
      await press('Enter');
      await panel.getByRole('grid').waitFor();
      assert.match(await panel.innerText(), /26 camera rows · 2 rejected features/);
      assert.match(await panel.innerText(), /© OpenStreetMap contributors · ODbL/);
      assert.ok(await command('previous').isDisabled());
      await tab('review');
      await tab('next');
      await overflow();
      const proof = await page.screenshot();
      await press('Enter');
      assert.match(await panel.innerText(), /Rows 26 to 26 of 26/);
      assert.ok(await command('next').isDisabled());
      await command('previous').click();
      await panel.locator('[role="gridcell"][tabindex="0"]').focus();
      await press('ArrowDown');
      assert.equal(await panel.locator('[role="gridcell"]:focus').textContent(), '2');
      await command('save').click();
      await page.evaluate(() => document.dispatchEvent(new CustomEvent('cancelConfirmation')));
      assert.equal(await panel.getByRole('dialog').count(), 0);
      await confirm('save');
      assert.deepEqual(await page.evaluate(() => calls.at(-1).body),
        { action: 'export', path: '/demo/sample.geojson', digest: 'demo-digest' });
      assert.match(await panel.innerText(), /Saved to sample.csv/);
      await page.setViewportSize({ width: 512, height: 460 });
      await overflow();
      await page.evaluate(() => { window.mode = 'late'; });
      await command('review').click();
      await file.fill('/demo/other.geojson');
      await page.evaluate(() => finish());
      assert.equal(await panel.getByRole('grid').count(), 0);
      await page.evaluate(() => {
        view.update({ ...start, role: 'viewer', revision: 2, fixture: { ...start.fixture, revision: 2 } });
        view.update(start);
      });
      assert.ok(await command('files').isDisabled());
      await command('tiles').click();
      await overflow();
      assert.ok(await command('source').isDisabled());
      await page.evaluate(() => view.update({ ...start, revision: 3 }));
      assert.match(await panel.innerText(), /Stale/);
      await page.evaluate(() => view.update({ ...start, revision: 4, denied: true }));
      assert.match(await panel.innerText(), /Access denied/);
      await page.evaluate(() => view.destroy());
      assert.equal(await panel.count(), 0);
      return proof;
    });
    if (process.env.MAP_FILES_PROOF) fs.writeFileSync(process.env.MAP_FILES_PROOF, png, { flag: 'wx' });
  });
}
