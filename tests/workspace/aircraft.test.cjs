'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const aircraft = require(path.join(workspace, 'pages/scan/aircraft.js'));
const manifest = require(path.join(workspace, 'pages/scan/aircraft.json'));
const snapshot = { version: 1, revision: 'offline', commands: manifest.commands, disabled: {} };
const catalog = {
  pages: ['aircraft'], contexts: ['aircraft'], roles: ['operator', 'viewer'],
  capabilities: ['fixture', 'local'], handlers: manifest.commands.map(item => item.id)
};

function sample() {
  const rows = Array.from({ length: 6 }, (_, i) => ({
    icao: 'FA000' + i, callsign: 'DEMO' + (21 + i), source: 'Local file',
    first_seen: 100, last_seen: 999 - i * 4, pos_time: i ? 996 - i * 5 : 880,
    position_valid: true, lat: 0.04, lon: 0.08, distance_km: i ? 24 - i * 3 : 1, bearing: 'NE'
  }));
  Object.assign(rows[0], { category: 'A2', squawk: '1200', alt_baro_ft: 4200, alt_geom_ft: 4250,
    gs_kt: 148, airspeed_kt: 145, track_deg: 75, vert_rate_fpm: 0, placements: 9,
    messages: 128, rssi_strongest: -12, rssi_weakest: -35 });
  rows[5].position_valid = false;
  const points = [500, 515, 530, 545, 560, 835, 850, 865, 880].map((time_utc, i) => ({
    time_utc, gap_before: i === 5, alt_ft: 3800 + 50 * i, distance_km: 13 - i * 0.5,
    lat: -0.04 + i * 0.01, lon: -0.12 + i * 0.025
  }));
  return {
    synthetic: true, file: 'recording 04', now: 1000, dropped: 0, rows,
    state: { viewer: false, capture: { active: false } },
    routes: { FA0000: { rows: points, positions: 9, receiver: { lat: 0, lon: 0 } } },
    frames: [{ channel: 'stdout', text: 'Fixture opened' }, { channel: 'stdout', loss: 'gap', count: 7 }],
    captures: [{ stem: 'recording-04', bytes: 840, types: ['track', 'avr'],
      contents: { track: 'icao,alt_ft\nFA0000,4200', avr: 'Example frame', geojson: '{"type":"FeatureCollection","features":[]}' } }]
  };
}

test('Scan route and preview commands require the right role, host, scope and revision', () => {
  const router = createRouter(routes, { available: ['aircraft'] });
  assert.equal(router.resolve('/work/scan/aircraft').slug, 'aircraft');
  const registry = createRegistry(snapshot, catalog);
  const access = { documentId: 'air', revision: 3, role: 'operator', context: 'aircraft',
    host: 'browser', capabilities: { fixture: true, local: true } };
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, capabilities: { local: true } }));
    assert.ok(registry.reason(item.id, { ...access, host: 'other' }));
    const viewer = ['open', 'sort', 'route', 'captures', 'file'].includes(item.id.split('.')[1]);
    assert.equal(!registry.reason(item.id, { ...access, role: 'viewer' }), viewer);
    if (['aircraft.start', 'aircraft.join', 'aircraft.delete', 'aircraft.file'].includes(item.id)) {
      assert.ok(registry.reason(item.id, { ...access, capabilities: { fixture: true } }));
    }
  }
  const event = { id: 'aircraft.delete', documentId: 'air', revision: 3,
    registryRevision: 'offline', request: { stem: 'recording-04', confirm: true } };
  assert.deepEqual(registry.resolve(event, access).dangerClass, ['ERASES']);
  assert.throws(() => registry.resolve({ ...event, revision: 2 }, access), /stale/);
  assert.throws(() => registry.resolve({ ...event, request: { stem: 'x' } }, access), /request/);
});

test('range expires independently of hearing a message and preserves measured zero', () => {
  const { rows, now } = sample();
  const stale = aircraft.observation(rows[0], now);
  assert.equal(stale.heard, 1);
  assert.equal(stale.position, 'Stale position');
  assert.equal(stale.range, null);
  assert.equal(stale.bearing, 'Unknown');
  assert.equal(stale.seconds, 120);
  const zero = { ...rows[1], lat: 0, lon: 0, distance_km: 0, pos_time: now - 60 };
  assert.equal(aircraft.observation(zero, now).range, 0);
  for (const change of [{ pos_time: null }, { pos_time: now + 1 }, { lat: 91 },
    { position_valid: false }, { stale: true }, { pos_time: now - 61 }]) {
    assert.equal(aircraft.observation({ ...zero, ...change }, now).range, null);
  }
});

test('time gaps, missing fixes and reversed times break the sampled route', () => {
  const point = { lat: 0, lon: 0, time_utc: 100 };
  const gap = next => aircraft.samples([point, { ...point, ...next }])[1].gap;
  assert.equal(gap({ time_utc: 101 }), false);
  for (const next of [{ time_utc: 101, gap_before: true }, { time_utc: 221 },
    { time_utc: 99 }, { time_utc: null }, { lon: null, time_utc: 101 }]) assert.equal(gap(next), true);
});

if (process.env.AIRCRAFT_PROOF || process.env.AIRCRAFT_HEADLESS) {
  test('offline shell exercises keyboard, route, capture review, roles and responsive layout', async t => {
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
        for (const name of ['kit/tokens', 'kit/frame', 'kit/run-bar', 'pages/scan/aircraft']) {
          await page.addStyleTag({ content: read(name + '.css') });
        }
        for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', 'kit/run-bar', 'pages/scan/aircraft']) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(async ({ fixture, routes, snapshot, catalog }) => {
          const initial = { documentId: 'air', revision: 1, role: 'operator', host: 'browser',
            connected: true, capabilities: { local: true }, session: 'Synthetic fixture',
            page: 'Aircraft', breadcrumb: 'Scan / Aircraft', devices: [],
            document: { file: fixture.file, shown: 6, total: 6, selected: 0, dropped: 0 } };
          const frame = WorkspaceFrame.mount(document);
          let frameRevision = initial.revision;
          frame.update(initial);
          document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
          const nav = document.querySelector('#navigation');
          for (const group of routes.stages) {
            const title = document.createElement('h3');
            title.textContent = group.label;
            nav.append(title);
            if (group.id !== 'scan') continue;
            for (const item of group.pages) {
              const link = document.createElement('a');
              link.textContent = item.label;
              if (item.slug === 'aircraft') link.setAttribute('aria-current', 'page');
              nav.append(link);
            }
          }
          const router = WorkspaceRoutes.createRouter(routes, { available: ['aircraft'] });
          window.view = await router.mountPage('aircraft', CCAircraft, document.querySelector('#document'), {
            ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog), fixture,
            onEvent(event) {
              if (event.type === 'select') frame.update({ ...initial, revision: ++frameRevision,
                document: { ...initial.document, selected: event.keys.length } });
            }
          });
        }, { fixture: sample(), routes, snapshot, catalog });
        const root = page.locator('.aircraft');
        const button = name => root.getByRole('button', { name, exact: true });
        const press = key => page.keyboard.press(key);
        const update = (revision, fixture, extra) => page.evaluate(next => view.update(next),
          { documentId: 'air', revision, fixture, ...extra });
        const fits = async () => assert.deepEqual(await root.evaluate(node => {
          const all = [document.documentElement, node.closest('main'), node, ...node.querySelectorAll('*')];
          return all.filter(n => n.clientWidth && n.scrollWidth > n.clientWidth + 1)
            .map(n => [n.className || n.tagName, n.scrollWidth, n.clientWidth]);
        }), []);
        assert.match(await root.innerText(), /Offline record · recording 04/);
        assert.equal(await root.locator('.run-bar').count(), 0);
        await button('FA0001').focus();
        await press('ArrowUp');
        await press('Enter');
        assert.equal(await button('FA0000').getAttribute('aria-pressed'), 'true');
        assert.match(await page.locator('#document-status').innerText(), /1 selected/);
        await press('r');
        assert.match(await root.innerText(), /Stale position · 120 s/);
        assert.match(await root.innerText(), /Time gap · 275 s/);
        assert.equal(await root.locator('svg line').count(), 7);
        assert.ok(await button('Hide route').evaluate(n => n.matches(':focus-visible')));
        await fits();
        const png = await page.screenshot();
        await button('Next').click();
        assert.match(await root.innerText(), /9–9 of 9/);
        await button('Previous').click();
        await button('Nearest first').click();
        assert.equal(await root.locator('[data-icao]').first().innerText(), 'FA0004');
        await press('l');
        await button('Track CSV').click();
        assert.match(await root.innerText(), /FA0000,4200/);
        assert.equal(await button('Delete · ERASES').count(), 0);
        for (const width of [1024, 640, 480]) {
          await page.setViewportSize({ width, height: 650 });
          await fits();
        }
        await page.setViewportSize({ width: 1280, height: 800 });
        const live = { ...sample(), file: null };
        await update(2, live);
        const source = root.getByRole('combobox', { name: 'Source', exact: true });
        await source.selectOption('file');
        assert.equal(await root.getByLabel('Literal request').inputValue(), '{"source":"file"}');
        await source.focus();
        await press('s');
        assert.equal(await root.locator('dialog[open]').count(), 0);
        await button('Start viewer').click();
        assert.match(await root.innerText(), /Viewer simulation running/);
        await button('Start capture · WRITES').focus();
        await press('s');
        const review = root.locator('dialog[open]');
        assert.equal(await review.locator(':focus').innerText(), 'Cancel');
        await review.getByRole('button', { name: 'Start capture · WRITES' }).click();
        await press('s');
        assert.match(await root.innerText(), /Simulation finished/);
        await button('Delete · ERASES').click();
        assert.match(await review.innerText(), /Delete all local files for recording-04\?/);
        await press('Escape');
        await review.waitFor({ state: 'hidden' });
        assert.equal(await button('Delete · ERASES').evaluate(n => n === document.activeElement), true);
        await button('Delete · ERASES').click();
        await review.getByRole('button', { name: 'Delete · ERASES' }).click();
        assert.match(await root.innerText(), /No files changed/);
        await button('Close viewer').click();
        await button('Delete · ERASES').click();
        await update(3, live, { role: 'viewer' });
        await update(2, live, { role: 'operator' });
        assert.equal(await review.count(), 0);
        assert.doesNotMatch(await root.innerText(), /ERASES|Start viewer|WRITES/);
        await update(4, { ...live, synthetic: false });
        assert.doesNotMatch(await root.innerText(), /FA0000/);
        await update(5, live, { denied: true });
        assert.match(await root.innerText(), /Access denied/);
        await update(6, { ...live, rows: [] }, { denied: false, connected: false });
        assert.match(await root.innerText(), /Stale snapshot/);
        assert.match(await root.innerText(), /No aircraft heard/);
        const drive = { ...live, state: { drive: true, viewer: true, shared: true } };
        await update(7, drive, { connected: true, role: 'operator' });
        await button('Close viewer').click();
        await button('Join drive').click();
        assert.equal(await source.inputValue(), 'auto');
        assert.ok(await source.isDisabled());
        await update(8, live, { capabilities: { local: false } });
        assert.ok(await button('Start viewer').isDisabled());
        assert.ok(await button('Delete · ERASES').isDisabled());
        await page.evaluate(() => view.destroy());
        assert.equal(await root.count(), 0);
        return png;
      });
    if (process.env.AIRCRAFT_PROOF) fs.writeFileSync(process.env.AIRCRAFT_PROOF, proof);
  });
}
