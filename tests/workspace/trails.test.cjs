'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry'));
const { createRouter } = require(path.join(workspace, 'kit/routes'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const base = path.join(workspace, 'pages/analyze/trails');
const trails = require(base);
const manifest = require(base + '.json');
const snapshot = { version: 1, revision: 'preview', commands: manifest.commands, disabled: {} };

test('Map owns Trails and all controls require a fixture and an allowed role', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['map', manifest.slug] });
  const route = router.resolve('/work/analyze/map?pane=trails');
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, manifest.slug);
  const registry = createRegistry(snapshot, trails.catalog);
  const state = { host: 'browser', context: 'map', role: 'operator',
    capabilities: { fixture: true, local: true } };
  for (const cmd of registry.commands) {
    assert.equal(cmd.page, 'map');
    assert.equal(registry.reason(cmd.id, state), null);
    assert.ok(registry.reason(cmd.id, { ...state, capabilities: { local: true } }));
    assert.ok(registry.reason(cmd.id, { ...state, role: 'guest' }));
    if (cmd.confirmation === 'required') assert.ok(registry.reason(cmd.id, { ...state, role: 'viewer' }));
  }
  assert.equal(registry.reason('trails.view', { ...state, role: 'viewer' }), null);
  assert.ok(registry.reason('trails.start', { ...state, role: 'viewer' }));
  assert.deepEqual(registry.commands.find(c => c.id === 'trails.stop').dangerClass, ['STOP']);
});

const fix = (time, lat = 0, lon = 0) => ({ time, lat, lon });

test('30 seconds is contiguous, longer gaps and clock resets break the line in source order', () => {
  const points = [0, 30, 61, 63, 4, 5, null, 6, 7].map(t => fix(t));
  const result = trails.analyze({ points, total: 28 });
  assert.deepEqual(result.segments.map(part => part.map(p => p.time)), [[0, 30], [61, 63], [4, 5], [null], [6, 7]]);
  assert.deepEqual(result.gaps, [{ from: 30, to: 61, seconds: 31 }]);
  assert.equal(result.resets, 1);
  assert.equal(result.untimed, 1);
  assert.equal(result.total, 28);
  assert.equal(result.placed, 9);
});

test('only placed fixes set bounds, including zero and the edges of the world', () => {
  const points = [fix(1, -90, 180), fix(2, 90, -180), fix(3, 91), fix(4, 0, -181),
    fix(5, '0'), fix(6, NaN), fix(7, 0, Infinity), fix(8), null, fix(9)];
  const result = trails.analyze({ points });
  assert.deepEqual(result.bounds, [-90, -180, 90, 180]);
  assert.equal(result.placed, 4);
  assert.deepEqual(result.segments.map(part => part.length), [1, 1, 1, 1]);
  assert.deepEqual(trails.analyze({ points: [fix(0)] }).bounds, [0, 0, 0, 0]);
});

test('unplaced samples never create a position or join neighboring runs', () => {
  const missing = [fix(1, null), { ...fix(2), reason: 'stale' }, { ...fix(3), sure: false },
    { ...fix(4), quality: 'none' }, { ...fix(5), reason: 'poor_accuracy' }];
  for (const points of [[], missing]) {
    const result = trails.analyze({ points });
    assert.equal(result.bounds, null);
    assert.deepEqual(result.segments, []);
    assert.equal(result.unplaced, points.length);
  }
  const points = [fix(0), ...missing, fix(6)];
  assert.equal(trails.analyze({ points }).segments.length, 2);
  assert.equal(trails.analyze({ points: [fix(1), fix(2)], snapshot_only: true }).segments.length, 2);
});

function sample() {
  const points = [
    [0, 0, 0], [6, 1, 2], [10, 1, 5], [15, 3, 7], [19, 6, 7], [22, 7, 8],
    [27, 7, 12], [31, 6, 13], [36, 4, 13], [41, 3, 14],
    [117, 3, 20], [120, 4, 21], [126, 7, 21], [131, 9, 23], [138, 9, 26],
    [143, 8, 27], [147, 6, 27], [151, 5, 28], [158, 5, 31], [165, 7, 33]
  ].map(([time, y, x]) => ({ time: 36000 + time, lat: 1 + y / 1000, lon: 2 + x / 1000 }));
  return {
    synthetic: true, documentId: 'drive', revision: 1,
    tracks: [{
      session: 'Loop 04', points, total: 24,
      cameras: [{ ...points[3], count: 1 }, { ...points[13], count: 9 }],
      wifi: [points[6], points[17]], gps: points.at(-1),
      streets: [[points[0], points[1], { lat: 1.001, lon: 2.035 }],
        [{ lat: 0.998, lon: 2.01 }, { lat: 1.012, lon: 2.01 }],
        [{ lat: 0.998, lon: 2.024 }, { lat: 1.012, lon: 2.024 }]],
      world: [[{ lat: 1.01, lon: 1.997 }, { lat: 1.011, lon: 2.012 }, { lat: 1.013, lon: 2.036 }]]
    },
    { session: 'No fix', points: [null, { lat: null, lon: null, time: 0 }], total: 2 }]
  };
}

function specimen() {
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const modules = ['kit/frame', 'kit/tokens', 'kit/routes', 'kit/registry', 'pages/analyze/trails'];
  const styles = ['kit/frame', 'kit/tokens', 'pages/analyze/trails'].map(name => read(name + '.css'));
  const scripts = modules.map(name => read(name + '.js'));
  scripts.push(sample.toString(), 'const snapshot = ' + JSON.stringify(snapshot),
    'const routes = ' + JSON.stringify(routes));
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if standalone %}.*{% endif %}/, '')
    .replace('</head>', () => '<style>' + styles.join('\n') + '</style></head>')
    .replace('</body>', () => '<script>' + scripts.join(';\n') + '</script></body>');
  return { html, fixtures: {}, async mount(harness) {
    const fixture = sample();
    const initial = { documentId: fixture.documentId, revision: 1, page: 'Map',
      breadcrumb: 'Analyze / Map / Trails', session: 'Synthetic data', connected: false,
      document: { file: 'Loop 04', shown: 20, total: 24, selected: 0 } };
    WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector('.stage').replaceChildren(CCWorkspaceTokens.symbol('analyze'), 'Analyze');
    const registry = CCCommandRegistry.createRegistry(snapshot, CCTrails.catalog);
    window.view = await WorkspaceRoutes.createRouter(routes).mountPage('trails', CCTrails,
      document.querySelector('#document'), { ...initial, fixture, registry, role: 'operator',
        host: 'browser', context: 'map', capabilities: { fixture: true, local: true } });
  } };
}

test('offline shell draws disjoint runs and preserves keyboard, access and layout boundaries',
  { skip: !process.env.TRAILS_PROOF && !process.env.TRAILS_HEADLESS }, async t => {
    const browser = await require('playwright-core').chromium.launch({ headless: true, channel: 'chrome',
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const viewport = { width: 1360, height: 860 };
    const image = await withOfflinePage(browser, { viewport }, specimen(), async page => {
      const pane = page.getByRole('region', { name: 'Trails' });
      const press = key => page.keyboard.press(key);
      const button = name => pane.getByRole('button', { name, exact: true });
      const map = pane.locator('svg');
      const lines = map.locator('.trail-run');
      assert.equal(await lines.count(), 2);
      assert.match(await pane.innerText(), /Synthetic fixture/);
      assert.match(await pane.innerText(), /76 s/);
      assert.match(await pane.innerText(), /20 of 24/);
      const original = await map.getAttribute('viewBox');
      await map.focus();
      await press('ArrowRight');
      assert.notEqual(await map.getAttribute('viewBox'), original);
      await press('+');
      assert.ok(await map.evaluate(el => el.matches(':focus-visible')));
      await press('Home');
      assert.equal(await map.getAttribute('viewBox'), original);
      const proof = await page.screenshot();
      const layer = pane.getByRole('checkbox', { name: 'Trail', exact: true });
      await layer.focus();
      await press('Space');
      assert.equal(await lines.count(), 0);
      await press('Space');
      assert.equal(await lines.count(), 2);
      await pane.getByLabel('My location (GPS)').check();
      await pane.getByLabel('Follow').check();
      assert.equal(await map.locator('.trail-gps').count(), 1);
      assert.notEqual(await map.getAttribute('viewBox'), original);
      await button('Reset view').click();
      assert.equal(await map.getAttribute('viewBox'), original);
      await button('Load trail…').focus();
      await press('Enter');
      assert.ok(await page.getByRole('dialog', { name: 'Load drive trail' }).isVisible());
      await press('Escape');
      assert.ok(await button('Load trail…').evaluate(el => el === document.activeElement));
      await button('Start scan · WRITES').click();
      await button('Preview Start scan · WRITES').click();
      assert.match(await pane.innerText(), /Simulated scan/);
      await button('Stop scan').click();
      assert.match(await pane.innerText(), /Simulation stopped/);
      await button('Start scan · WRITES').click();
      await press('Control+Shift+F12');
      assert.equal(await page.getByRole('dialog').count(), 0);
      assert.doesNotMatch(await pane.innerText(), /Simulated scan/);
      assert.ok(await page.locator('#receipts').isVisible());
      await page.locator('#hide-results').click();
      for (const width of [1360, 980, 640, 360]) {
        await page.setViewportSize({ width, height: 800 });
        assert.deepEqual(await page.evaluate(() =>
          [...document.querySelectorAll('html, body, main, #document, .trails, .trails *')]
            .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
            .map(el => el.tagName + '.' + el.className)), [], 'Overflow at ' + width);
      }
      await pane.getByLabel('Recording').selectOption({ index: 1 });
      assert.equal(await lines.count(), 0);
      assert.equal(await map.locator('.trail-gps').count(), 0);
      assert.ok(await button('Center on me').isDisabled());
      assert.match(await pane.innerText(), /No position/);
      assert.doesNotMatch(await pane.innerText(), /76 s/);
      await page.evaluate(() => {
        view.update({ documentId: 'other', revision: 2, denied: true });
        view.update({ documentId: 'drive', revision: 1, denied: true });
      });
      assert.match(await pane.innerText(), /No position/);
      await page.evaluate(() => {
        const commands = snapshot.commands.filter(cmd => cmd.roles.includes('viewer'));
        view.update({ documentId: 'drive', revision: 2, role: 'viewer',
          fixture: { ...sample(), revision: 2 },
          registry: CCCommandRegistry.createRegistry({ ...snapshot, commands }, CCTrails.catalog) });
      });
      assert.equal(await lines.count(), 2);
      assert.equal(await button('Start scan · WRITES').count(), 0);
      for (const [revision, change, expected] of [
        [3, { revision: 1 }, /stale/i], [4, { synthetic: false }, /unavailable/i],
        [5, { tracks: [] }, /No trails/], [6, { status: 'failed' }, /failed/i],
        [7, { status: 'denied' }, /denied/i]
      ]) {
        await page.evaluate(([revision, change]) => view.update({ documentId: 'drive', revision,
          fixture: { ...sample(), revision, ...change } }), [revision, change]);
        assert.match(await pane.innerText(), expected);
        assert.equal(await map.count(), 0);
      }
      await page.evaluate(() => view.destroy());
      assert.equal(await pane.count(), 0);
      return proof;
    });
    if (process.env.TRAILS_PROOF) fs.writeFileSync(process.env.TRAILS_PROOF, image, { flag: 'wx' });
  });
