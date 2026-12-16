'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRouter } = require(path.join(workspace, 'kit/routes'));
const { createRegistry } = require(path.join(workspace, 'kit/registry'));
const { createGrid } = require(path.join(workspace, 'kit/grid'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const base = path.join(workspace, 'pages/analyze/followers');
const followers = require(base);
const manifest = require(base + '.json');
const snapshot = { version: 1, revision: 'sample', disabled: {}, commands: manifest.commands };
const identity = { documentId: 'sample', revision: 1, context: 'followers', host: 'browser',
  capabilities: { fixture: true }, role: 'viewer' };
const rows = [
  ['Sample A', 'Watch', 0.95, 19], ['Sample B', 'Headphones', 0.85, 17],
  ['Sample C', 'Fitness band', 0.75, 15], ['Sample D', null, 0.65, 13],
  ['Sample E', 'Tablet', 0.55, 11], ['Sample F', 'Phone', 0.5, 10]
].map(([device, label, persistence, windows]) => ({ device, label, persistence, windows }));

test('Followers and the old Tail Detect link use the same read-only preview', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['followers'] });
  assert.equal(router.resolve('/work/analyze/followers').slug, manifest.slug);
  assert.equal(router.resolve('/reform#hunt-tail').slug, manifest.slug);
  const registry = createRegistry(snapshot, followers.catalog);
  assert.deepEqual(registry.commands.map(item => item.handler), followers.catalog.handlers);
  for (const item of registry.commands) {
    assert.deepEqual(item.dangerClass, ['READ']);
    for (const role of ['operator', 'viewer']) {
      assert.equal(registry.reason(item.id, { ...identity, role }), null);
    }
    assert.ok(registry.reason(item.id, { ...identity, role: 'guest' }));
    assert.ok(registry.reason(item.id, { ...identity, capabilities: {} }));
  }
  const action = { id: 'followers.ignore', documentId: 'sample', revision: 1,
    registryRevision: registry.revision, request: { device: 'Sample A' } };
  assert.equal(registry.resolve(action, identity).label, 'Ignore');
  assert.throws(() => registry.resolve({ ...action, revision: 0 }, identity), /stale/);
});

test('tab choices preserve both ends of the range and quote ignored names as values', () => {
  const { preferences, expression } = followers;
  for (const threshold of [0, 1]) assert.equal(preferences({ threshold }).threshold, threshold);
  for (const threshold of [-1, 2, null, '0', NaN]) {
    assert.equal(expression(preferences({ threshold })), 'persistence >= 0.50');
  }
  const device = 'sample"} or exists(label) or {"';
  const saved = preferences({ threshold: 0.73, ignored: [device, device, '', false, null] });
  assert.deepEqual([...saved.ignored], [device]);
  assert.equal(expression(saved, 'windows == 9'),
    'persistence >= 0.73 and not (device in {' + JSON.stringify(device) + '}) and (windows == 9)');
  assert.equal(preferences().ignored.size, 0);
});

test('stale snapshots and expired or malformed observations do not become current rows', () => {
  const read = (row, extra = {}) => followers.observations({
    ...identity, valid: true, page: [row], ...extra
  }, { ...identity, requestRevision: 2 });
  for (const extra of [{ documentId: 'other' }, { revision: 0 }, { requestRevision: 1 }]) {
    assert.equal(read(rows[0], extra).status, 'stale');
  }
  for (const flag of ['stale', 'expired']) assert.equal(read({ ...rows[0], [flag]: true }).status, 'stale');
  for (const changes of [{ persistence: 1.1 }, { windows: -1 }, { device: '' }, { label: {} }]) {
    assert.equal(read({ ...rows[0], ...changes }).status, 'failed');
  }
  assert.deepEqual(read(rows[0], { status: 'denied' }), { status: 'denied' });
  assert.equal(read(rows[3]).page[0].label, null);
});

test('a late response cannot replace empty groups or restore a hidden selection', async () => {
  const pending = [];
  const grid = createGrid({ ...identity, ...followers.schema, table: 'tails', emit() {},
    post(url, request) {
      assert.equal(url, '/api/work/query');
      assert.equal(request.table, 'tails');
      return new Promise(resolve => pending.push((page, total) => resolve({
        revision: request.revision, requestRevision: request.requestRevision, valid: true,
        page, total, matched: page.length, nextCursor: null
      })));
    }
  });
  const load = grid.load();
  pending.shift()(rows, rows.length);
  await load;
  await grid.select(0);
  assert.equal(grid.state().actionable, true);
  const slow = grid.load();
  const recent = grid.load({ expression: 'persistence >= 1.00' });
  pending.pop()([], rows.length);
  await recent;
  pending.pop()(rows, rows.length);
  await slow;
  assert.equal(grid.state().status, 'noMatches');
  assert.equal(grid.state().actionable, false);
  const empty = grid.load({ revision: 2 });
  pending.shift()([], 0);
  await empty;
  assert.equal(grid.state().status, 'noRows');
  assert.deepEqual(grid.state().page, []);
  grid.destroy();
});

function specimen() {
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const css = ['kit/frame', 'kit/tokens', 'kit/grid', 'pages/analyze/followers'];
  const scripts = ['kit/frame', 'kit/tokens', 'kit/routes', 'kit/registry', 'kit/grid', 'pages/analyze/followers'];
  const html = read('shell.html')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if standalone %}.*{% endif %}/, '')
    .replace('</head>', () => '<style>' + css.map(name => read(name + '.css')).join('\n') + '</style></head>')
    .replace('</body>', () => '<script>' + scripts.map(name => read(name + '.js')).join(';\n') +
      ';\nconst sample = ' + JSON.stringify({ identity, snapshot, rows, routes }) + ';</script></body>');
  return { html, fixtures: {}, async mount(harness) {
    const { identity, snapshot, rows, routes } = sample;
    const initial = { ...identity, page: 'Followers', breadcrumb: 'Analyze / Followers',
      session: 'Synthetic observations', devices: [], connected: false,
      document: { file: 'Sample group', total: rows.length, shown: rows.length, dropped: 0, selected: 0 } };
    WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector('.stage').replaceChildren(CCWorkspaceTokens.symbol('analyze'), 'Analyze');
    const registry = CCCommandRegistry.createRegistry(snapshot, CCFollowers.catalog);
    const router = WorkspaceRoutes.createRouter(routes, { available: ['followers'] });
    const fixture = { synthetic: true, documentId: identity.documentId, revision: 1 };
    window.saved = new Map();
    const post = (url, request) => {
      if (url !== '/api/work/query' || request.table !== 'tails') throw Error('Unexpected query');
      const samples = {
        'persistence >= 0.50': rows,
        'persistence >= 0.51': rows.slice(0, -1),
        'persistence >= 1.00': [],
        'persistence >= 0.50 and not (device in {"Sample B"})': rows.filter(row => row !== rows[1]),
        'persistence >= 0.50 and (device == "Sample B")': [rows[1]]
      };
      const page = samples[request.expression];
      return { valid: true, revision: request.revision, requestRevision: request.requestRevision,
        page, matched: page.length, total: rows.length, nextCursor: null };
    };
    window.view = await router.mountPage('followers', CCFollowers, document.querySelector('#document'), {
      ...initial, registry, fixture, post,
      storage: { getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value) }
    });
    await view.ready;
    window.change = (revision, options = {}) => view.update({ documentId: identity.documentId,
      revision, fixture: { ...fixture, revision }, ...options });
  } };
}

test('offline shell supports keyboard selection, threshold, ignore, restore and revision changes',
  { skip: !process.env.FOLLOWERS_PROOF && !process.env.FOLLOWERS_HEADLESS }, async t => {
    const browser = await require('playwright-core').chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const png = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } },
      specimen(), async page => {
        const pane = page.locator('.followers');
        const press = key => page.keyboard.press(key);
        const cells = pane.getByRole('gridcell');
        const slider = pane.getByRole('slider', { name: 'Minimum persistence' });
        const ignore = pane.getByRole('button', { name: 'Ignore', exact: true });
        const checkLayout = async () => {
          assert.deepEqual(await page.evaluate(() =>
            [...document.querySelectorAll('html, body, main, #document, .followers, .followers-line, ' +
              '.followers-table, .cc-grid, .cg-bar, .followers details, .followers summary')]
              .filter(node => node.scrollWidth > node.clientWidth)
              .map(node => node.className || node.tagName)), []);
        };
        assert.equal(await cells.count(), 24);
        assert.equal(await ignore.isDisabled(), true);
        await slider.focus();
        await press('ArrowRight');
        assert.equal(await pane.locator('output').textContent(), '0.51');
        assert.equal(await cells.count(), 20);
        await press('ArrowLeft');
        await checkLayout();
        const proof = await page.screenshot();
        await cells.first().focus();
        await press('ArrowDown');
        assert.match(await pane.locator('[aria-selected=true]').innerText(), /Sample B/);
        await press('Tab');
        assert.equal(await ignore.evaluate(el => el === document.activeElement && el.matches(':focus-visible')), true);
        await press('Enter');
        assert.equal(await cells.count(), 20);
        assert.deepEqual(await page.evaluate(() => JSON.parse(saved.values().next().value)),
          { threshold: 0.5, ignored: ['Sample B'] });
        assert.equal(await pane.locator('summary').innerText(), 'Ignored personal devices (1)');
        await press('Enter');
        await press('Tab');
        assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Restore Sample B');
        await press('Space');
        assert.equal(await cells.count(), 24);
        assert.equal(await pane.locator('summary').innerText(), 'Ignored personal devices (0)');
        await cells.nth(4).click();
        await pane.getByRole('button', { name: 'Filter by this value' }).click();
        assert.equal(await cells.count(), 4);
        await pane.getByRole('button', { name: 'Clear filter' }).click();
        assert.equal(await cells.count(), 24);
        await page.evaluate(() => { saved.set = () => { throw Error('Storage unavailable'); }; });
        await slider.focus();
        await press('End');
        assert.match(await pane.innerText(), /Tab storage unavailable/);
        assert.match(await pane.innerText(), /No devices match/);
        assert.equal(await ignore.isDisabled(), true);
        assert.equal(await cells.count(), 0);
        await page.setViewportSize({ width: 480, height: 400 });
        await checkLayout();
        await slider.evaluate(el => {
          el.value = '0.50';
          el.dispatchEvent(new Event('change'));
        });
        await page.evaluate(() => change(2, { density: 'touch', theme: 'light' }));
        assert.equal(await pane.getByRole('grid').getAttribute('aria-rowcount'), '7');
        await cells.first().focus();
        await press('End');
        assert.match(await pane.locator('[aria-selected=true]').innerText(), /Sample F/);
        await checkLayout();
        await page.evaluate(() => change(3, { post: () => ({ valid: true, revision: 3, total: 0,
          matched: 0, page: [], nextCursor: null }) }));
        assert.match(await pane.innerText(), /Nothing keeps reappearing/);
        await page.evaluate(() => change(4, { post: () => ({ revision: 3, page: sample.rows }) }));
        assert.match(await pane.innerText(), /Stale observations/);
        assert.equal(await cells.count(), 0);
        await page.evaluate(() => change(3));
        assert.match(await pane.innerText(), /Stale observations/);
        await page.evaluate(() => change(5, { post: () => ({ status: 'denied', page: sample.rows }) }));
        assert.match(await pane.innerText(), /Access denied/);
        assert.equal(await cells.count(), 0);
        assert.equal(await pane.locator('details').isVisible(), false);
        await page.evaluate(() => change(6, { denied: true }));
        assert.match(await pane.innerText(), /Access denied/);
        assert.equal(await slider.count(), 0);
        await page.evaluate(() => view.destroy());
        assert.equal(await pane.count(), 0);
        return proof;
      });
    if (process.env.FOLLOWERS_PROOF) fs.writeFileSync(process.env.FOLLOWERS_PROOF, png);
  });
