'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const map = require(path.join(workspace, 'pages/analyze/map.js'));
const { commands } = require(path.join(workspace, 'pages/analyze/map.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const snapshot = { version: 1, revision: 'preview', commands, disabled: {} };
const catalog = { pages: ['map'], handlers: commands.map(c => c.id), roles: ['viewer', 'operator'],
  contexts: ['map'], capabilities: ['fixture', 'madeHere', 'localOnly', 'picker'] };
const access = { documentId: 'demo', revision: 1, role: 'viewer', host: 'webview', context: 'map',
  capabilities: { fixture: true, madeHere: true, localOnly: true, picker: true } };

function sample() {
  const point = ([x, y]) => ({ lat: y / 1000, lon: x / 1000 });
  const points = [
    ['wifi', 'Harbor', -13, 4], ['mesh', 'Relay', -9, 7], ['ble', 'Buoy', -4, 4],
    ['wifi', 'Pier', 1, 6], ['bt', 'Beacon', 5, 2], ['aircraft', 'Flight 06', 14, 7],
    ['mesh', 'Hill', 10, -2], ['wifi', 'Depot', 8, -6], ['ble', 'Gate', 2, -4],
    ['alert', 'Signal', -6, -7], ['wifi', 'Library', -10, -3], ['bt', 'Unknown']
  ].map(([kind, label, x, y], i) => ({ id: 'M' + (i + 1), kind, label,
    session: i < 8 ? 'North' : 'South', count: i === 3 ? 4 : 1, ...(x == null ? {} : point([x, y])) }));
  const track = { session: 'North', points: [
    [-14, 2], [-10, 5], [-8, 5], [-4, 2], [-2, 2], [1, 4], [4, 3], [6, 0], [9, -1], [11, -4], [9, -7]
  ].map(point) };
  const outline = [
    [[-30, 20], [-30, -20], [20, -20], [12, -10], [14, -7], [13, -4], [15, -3], [13, 0],
      [9, 3], [8, 5], [5, 7], [3, 7], [1, 9], [-3, 8], [-6, 6], [-8, 9], [-14, 8], [-16, 11]],
    [[11, 10], [15, 11], [18, 8], [15, 6], [13, 6], [11, 8]]
  ].map(line => line.map(point));
  return {
    synthetic: true, live: true, geo: { points, sessions: [{ id: 'North' }, { id: 'South' }], tracks: [track] },
    gps: { has_fix: false }, drive: { position: { valid: true, usable: true, sure: true,
      latitude: 0, longitude: 0, source: 'Drive', age_seconds: 0 } },
    outline, retryOutline: outline, providers: [{ id: 'cache', label: 'Cached tiles', attribution: 'Example tiles' }],
    surveys: [{ name: 'survey.csv', points: points.slice(0, 1) }],
    trails: [{ name: 'loop', ...track }], driveTrail: track,
    flock: { cameras: [points[0], points[3]], attribution: '© OpenStreetMap contributors · ODbL' },
    log: { name: 'local.geojson', bytes: 2048, columns: ['source', 'lat', 'lon', 'utc', 'first_seen', 'last_seen'],
      rows: Array.from({ length: 26 }, (_, i) => ['Local file (unverified)', 0, i / 10000,
        '000012', '2026-01-01 00:00:00', '2026-01-01 00:00:12']) }
  };
}

test('Analyze route and read-only fixture commands respect scope, role, host and revision', () => {
  const router = createRouter(routes, { available: ['map'] });
  assert.equal(router.resolve('/work/analyze/map').slug, 'map');
  const registry = createRegistry(snapshot, catalog);
  for (const item of commands) {
    assert.deepEqual(item.dangerClass, ['READ']);
    for (const role of catalog.roles) assert.equal(registry.reason(item.id, { ...access, role }), null);
    for (const change of [{ role: 'guest' }, { host: 'other' }, { context: 'other' }, { capabilities: {} }]) {
      assert.ok(registry.reason(item.id, { ...access, ...change }));
    }
    for (const rule of item.prerequisites) {
      assert.equal(registry.reason(item.id, { ...access,
        capabilities: { ...access.capabilities, [rule.capability]: false } }), rule.reason);
    }
  }
  assert.ok(registry.reason('map.browse', { ...access, host: 'browser' }));
  assert.ok(registry.reason('map.log', { ...access, capabilities: { fixture: true, madeHere: true } }));
  const event = { id: 'map.point', registryRevision: 'preview', revision: 1, documentId: 'demo', request: { record: 'M1' } };
  assert.equal(registry.resolve(event, access).handler, event.id);
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, access), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: {} }, access), /request/);
});

test('GPS requires a valid certain fix, including at the equator and prime meridian', () => {
  const fix = { has_fix: true, sure: true, lat: 0, lon: 0, age_s: 0 };
  assert.equal(map.gpsState(fix, 'board').fix, fix);
  assert.equal(map.gpsState(fix, 'off').fix, undefined);
  assert.equal(map.gpsState(null, 'drive', sample().drive.position).fix.lon, 0);
  for (const change of [{ has_fix: false }, { stale: true }, { sure: false }, { lat: NaN },
    { lon: null }, { lon: 181 }, { lat: -91 }]) {
    assert.equal(map.gpsState({ ...fix, ...change }, 'board').fix, undefined);
  }
  const view = map.extent([fix], fix, 0);
  assert.deepEqual(view.xy(fix), [0.5, 0.5]);
  assert.ok(view.xy({ lat: 0.0001, lon: 0 })[1] < 0.5);
});

test('camera bounds and log heatmap exclude invalid, untimed and community rows', () => {
  assert.deepEqual(map.parseBounds(' -1, 0, 1, 2'), [-1, 0, 1, 2]);
  for (const text of ['', '0,,1,1', '0,1,0,0', '0,0,91,1', '0,0,1,Infinity', '3,2,1,0']) {
    assert.equal(map.parseBounds(text), null);
  }
  const log = sample().log;
  const local = 'Local file (unverified)';
  log.rows.push(['OpenStreetMap', 0, 0, '112233'], [local, '', 0, '112233'],
    [local, 0, 0, '256199', '2026-02-30 00:00:00'], [local, 100, 0, '112233']);
  const rows = map.localRows(log);
  assert.equal(rows.length, 26);
  assert.equal(rows[0].utc, '00:00:12');
  assert.equal(rows[0].lat, 0);
});

if (process.env.MAP_PROOF || process.env.MAP_HEADLESS) {
  test('offline shell links records and map by key across updates, keyboard, previews and compact tabs', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
    const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } },
      { html, fixtures: {}, mount() {} }, async page => {
        for (const name of ['kit/tokens', 'kit/frame', 'pages/analyze/map']) {
          await page.addStyleTag({ content: read(name + '.css') });
        }
        for (const name of ['kit/routes', 'kit/registry', 'kit/frame', 'kit/grid', 'kit/tree-split', 'pages/analyze/map']) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(async ({ routes, snapshot, catalog, access, fixture }) => {
          const frame = WorkspaceFrame.mount(document);
          let revision = 1;
          const initial = { ...access, session: 'Synthetic session', page: 'Map', breadcrumb: 'Analyze / Map',
            connected: true, devices: [], document: { shown: 12, total: 12, selected: 0, dropped: 0 } };
          frame.update(initial);
          document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
          const nav = document.querySelector('#navigation');
          for (const stage of routes.stages) {
            const title = document.createElement('h3');
            title.textContent = stage.label;
            nav.append(title);
            if (stage.id !== 'analyze') continue;
            for (const item of stage.pages) {
              const link = document.createElement('a');
              link.textContent = item.label;
              if (item.slug === 'map') link.setAttribute('aria-current', 'page');
              nav.append(link);
            }
          }
          window.events = [];
          const router = WorkspaceRoutes.createRouter(routes, { available: ['map'] });
          window.view = await router.mountPage('map', CCMap, document.querySelector('#document'), {
            ...initial, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            onEvent(event) {
              events.push(event);
              if (event.type === 'status' && event.status === 'ready') frame.update({ ...initial, revision: ++revision,
                document: { ...initial.document, shown: event.matched, total: event.total, selected: event.selected } });
            }
          });
        }, { routes, snapshot, catalog, access, fixture: sample() });
        const root = page.locator('.geo-map');
        const button = name => root.getByRole('button', { name, exact: true });
        const choice = (name, value) => root.getByRole('combobox', { name, exact: true }).selectOption(value);
        const key = name => page.keyboard.press(name);
        const update = (revision, fixture, changes) => page.evaluate(next => view.update(next),
          { revision, documentId: 'demo', fixture, ...changes });
        const fits = async () => assert.deepEqual(await root.evaluate(node => {
          const all = [document.documentElement, node.closest('main'), node, ...node.querySelectorAll('*')];
          return all.filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
            .map(n => [n.className || n.tagName, n.scrollWidth, n.clientWidth]);
        }), []);
        assert.match(await root.innerText(), /GPS: no fix/);
        assert.ok(await button('Center on GPS').isDisabled());
        assert.equal(await root.locator('.geo-marker').count(), 11);
        const bar = root.getByRole('separator');
        const before = Number(await bar.getAttribute('aria-valuenow'));
        await bar.focus();
        await key('ArrowRight');
        assert.equal(Number(await bar.getAttribute('aria-valuenow')), before + 8);
        await button('Point 2 · Relay').click();
        assert.equal(await button('2 · Relay').getAttribute('aria-pressed'), 'true');
        await page.mouse.move(0, 0);
        await button('2 · Relay').focus();
        await key('ArrowDown');
        assert.equal(await button('Point 3 · Buoy').getAttribute('aria-pressed'), 'true');
        assert.ok(await button('3 · Buoy').evaluate(n => n.matches(':focus-visible')));
        assert.match(await page.locator('#document-status').innerText(), /1 selected/);
        assert.deepEqual(await page.evaluate(() => events.filter(e => e.type === 'select').at(-1).keys), ['M3']);
        await fits();
        const png = await page.screenshot();
        await key('End');
        assert.match(await root.locator('.geo-detail').innerText(), /No position/);
        assert.equal(await root.locator('.geo-marker[aria-pressed=true]').count(), 0);
        const fresh = sample();
        fresh.geo.points.reverse();
        await update(2, fresh, { recordId: 'M3' });
        assert.equal(await button('Point 10 · Buoy').getAttribute('aria-pressed'), 'true');
        await update(1, sample());
        assert.equal(await button('10 · Buoy').getAttribute('aria-pressed'), 'true');
        await choice('Map GPS source', 'drive');
        await button('Center on GPS').click();
        assert.equal(await root.locator('.geo-fix').count(), 1);
        await button('Zoom in').click();
        await button('Zoom out').click();
        await button('Fit').click();
        await choice('Session', 'South');
        await choice('Layer', 'aircraft');
        assert.match(await root.innerText(), /No matches/);
        await choice('Layer', '');
        await choice('Session', '');
        await choice('Provider', 'cache');
        assert.match(await root.innerText(), /No cached tiles/);
        await choice('Provider', 'outline');
        await root.locator('summary').click();
        await button('Browse…').click();
        await button('Plot survey').click();
        await button('List saved trails').click();
        await button('Plot trail').click();
        await choice('Preview layer', 'gps');
        assert.equal(await root.locator('tbody tr').count(), 11);
        await button('Use trail loaded in Drive').click();
        await button('Clear preview and return to sessions').click();
        await button('Flock / ALPR camera map').click();
        await button('Follow GPS').click();
        assert.equal(await root.locator('.geo-marker').count(), 2);
        await root.getByLabel('Bounding box S,W,N,E').fill('0,0,1,1');
        await button('Load cameras').click();
        assert.equal(await root.locator('.geo-marker').count(), 1);
        await update(3, { ...sample(), outline: null });
        await root.getByLabel('Full local path').fill('local.geojson');
        await button('Open log').click();
        await button('Retry outline').click();
        assert.match(await root.innerText(), /Synthetic outline/);
        assert.ok(await root.locator('.geo-hot').count());
        await button('Next').click();
        assert.match(await root.innerText(), /26–26 of 26/);
        await button('Previous').click();
        await button('Clear').click();
        assert.equal(await root.locator('.geo-marker').count(), 1);
        await update(4, sample(), { capabilities: {}, host: 'browser' });
        assert.ok(await button('Open log').isDisabled());
        await button('Layers').click();
        await root.locator('summary').click();
        assert.equal(await button('Browse…').count(), 0);
        assert.ok(await button('Plot survey').isDisabled());
        await page.evaluate(() => { document.body.dataset.theme = 'light'; });
        for (const width of [1024, 640, 480]) {
          await page.setViewportSize({ width, height: 680 });
          await fits();
          if (width > 980) continue;
          await root.getByRole('tab', { name: 'Map', exact: true }).focus();
          await key('Home');
          assert.ok(await root.getByRole('grid').isVisible());
          await fits();
          await key('End');
          assert.ok(await root.locator('.geo-plot').isVisible());
        }
        await update(5, { ...sample(), synthetic: false });
        assert.doesNotMatch(await root.innerText(), /Harbor/);
        await update(6, sample(), { denied: true });
        assert.match(await root.innerText(), /Access denied/);
        await update(7, sample(), { denied: false, connected: false });
        assert.match(await root.innerText(), /Stale snapshot/);
        await page.evaluate(() => view.destroy());
        assert.equal(await root.count(), 0);
        return png;
      });
    if (process.env.MAP_PROOF) fs.writeFileSync(process.env.MAP_PROOF, proof);
  });
}
