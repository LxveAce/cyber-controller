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
const base = path.join(workspace, 'pages/analyze/statistics');
const statistics = require(base);
const manifest = require(base + '.json');
const snapshot = { version: 1, revision: 'preview', commands: manifest.commands, disabled: {} };

function sample() {
  const tcp = { packets: 8, bytes: 2180 };
  const udp = { packets: 4, bytes: 480 };
  const small = { packets: 3, bytes: 180 };
  const medium = { packets: 3, bytes: 600 };
  const large = { packets: 2, bytes: 1400 };
  return {
    synthetic: true, documentId: 'sample', revision: 1, file: 'sample.pcapng',
    expression: 'exists(tcp.srcport)', dropped: null,
    all: {
      packets: 12, bytes: 2660,
      protocol_hierarchy: { 'IPv4 / TCP': tcp, 'IPv4 / UDP': udp },
      length_distribution: { '<= 64': small, '<= 128': udp, '<= 256': medium, '<= 1024': large }
    },
    displayed: { ...tcp, protocol_hierarchy: { 'IPv4 / TCP': tcp },
      length_distribution: { '<= 64': small, '<= 256': medium, '<= 1024': large } },
    streams: [
      { label: '192.0.2.10 → 192.0.2.20', ranges: [
        { start: 0, end: 64, kind: 'data', frames: [2] },
        { start: 64, end: 82, kind: 'gap' },
        { start: 82, end: 192, kind: 'data', frames: [4] },
        { start: 192, end: 194, kind: 'conflict', frames: [4, 6] }
      ], duplicates: [{ start: 90, end: 112, kind: 'duplicate', frames: [4, 6] }] },
      { label: '192.0.2.20 → 192.0.2.10', ranges: [], limited: true }
    ],
    frame: 6,
    rules: [
      { name: 'Overlap', colour: 'warning', matches: true },
      { name: 'TCP', colour: 'focus', matches: true },
      { name: 'UDP', colour: 'focus', matches: false },
      { name: 'Delay', colour: 'warning', diagnostic: 'Unknown field' }
    ],
    export: { selected: 8, omitted_frames: 4, omitted_fields: 2 }
  };
}

test('Statistics belongs to Packets and exposes only read-only preview commands', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['packets', manifest.slug] });
  const route = router.resolve('/work/analyze/packets?pane=statistics');
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, manifest.slug);
  const registry = createRegistry(snapshot, statistics.catalog);
  for (const command of registry.commands) {
    assert.equal(command.page, route.slug);
    assert.deepEqual(command.dangerClass, ['READ']);
    const context = { host: 'browser', context: 'packets', capabilities: { fixture: true } };
    for (const role of ['viewer', 'operator']) {
      assert.equal(registry.reason(command.id, { ...context, role }), null);
      assert.ok(registry.reason(command.id, { ...context, role, capabilities: {} }));
    }
    assert.ok(registry.reason(command.id, { ...context, role: 'guest' }));
  }
});

test('moving a rule first skips disabled and unmatched rules without changing the document', () => {
  const { rules } = sample();
  rules[3].matches = true;
  assert.equal(statistics.priorityOrder(rules, 'Delay').match.name, 'Overlap');
  assert.equal(statistics.priorityOrder(rules, 'TCP').match.name, 'TCP');
  assert.equal(statistics.priorityOrder(rules, 'UDP').match.name, 'Overlap');
  assert.equal(statistics.priorityOrder(rules.slice(2), 'Delay').match, undefined);
  assert.equal(rules[0].name, 'Overlap');
});

test('export reconciles both counts against the document, including zero matches', () => {
  const data = sample();
  assert.match(statistics.exportSummary(data), /8 selected.*4 frames omitted.*2 fields omitted/);
  data.export.selected = 7;
  data.export.omitted_frames = 5;
  assert.match(statistics.exportSummary(data), /mismatch/i);
  data.displayed.packets = 0;
  data.export = { selected: 0, omitted_frames: 12, omitted_fields: 0 };
  assert.match(statistics.exportSummary(data), /0 selected/);
  data.export.omitted_frames = 0;
  assert.match(statistics.exportSummary(data), /mismatch/i);
  data.export = null;
  assert.match(statistics.exportSummary(data), /unavailable/i);
});

function specimen() {
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const css = ['kit/frame.css', 'kit/tokens.css', 'pages/analyze/statistics.css'].map(read);
  const js = ['kit/frame.js', 'kit/routes.js', 'kit/tokens.js', 'kit/registry.js',
    'pages/analyze/statistics.js'].map(read);
  const html = read('shell.html')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if standalone %}.*{% endif %}/, '')
    .replace('</head>', () => '<style>' + css.join('\n') + '</style></head>')
    .replace('</body>', () => '<script>' + [...js, sample.toString(),
      'const snapshot = ' + JSON.stringify(snapshot),
      'const routes = ' + JSON.stringify(routes)].join(';\n') + '</script></body>');
  return { html, fixtures: {}, async mount(harness) {
    const fixture = sample();
    const initial = { documentId: fixture.documentId, revision: fixture.revision,
      page: 'Packets', breadcrumb: 'Analyze / Packets / Statistics', session: 'Synthetic data',
      connected: false, document: { file: fixture.file, total: 12, shown: 8, selected: 0 } };
    WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector('.stage').replaceChildren(CCWorkspaceTokens.symbol('analyze'), 'Analyze');
    const router = WorkspaceRoutes.createRouter(routes);
    const registry = CCCommandRegistry.createRegistry(snapshot, CCStatistics.catalog);
    window.view = await router.mountPage('statistics', CCStatistics, document.querySelector('#document'),
      { ...initial, registry, fixture, capabilities: { fixture: true }, context: 'packets',
        role: 'viewer', host: 'browser' });
  } };
}

test('synthetic shell keeps comparisons independent, marks gaps and respects colour priority',
  { skip: !process.env.STATISTICS_PROOF && !process.env.STATISTICS_HEADLESS }, async t => {
    const browser = await require('playwright-core').chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const viewport = { width: 1280, height: 800 };
    const png = await withOfflinePage(browser, { viewport }, specimen(), async page => {
      const pane = page.getByRole('region', { name: 'Packet statistics' });
      const all = pane.getByRole('figure', { name: 'All packets' });
      const displayed = pane.getByRole('figure', { name: 'Displayed packets' });
      const press = key => page.keyboard.press(key);
      assert.match(await pane.innerText(), /Synthetic fixture/);
      assert.match(await pane.innerText(), /Unknown dropped/);
      const trace = pane.locator('.stat-trace');
      assert.match(await trace.textContent(), /Gap\[64, 82\) · 18 bytes/);
      assert.match(await trace.textContent(), /Conflict\[192, 194\) · 2 bytes/);
      assert.match(await trace.textContent(), /Duplicate\[90, 112\) · 22 bytes/);
      const left = await all.innerText();
      assert.match(left, /12 packets/);
      assert.match(await displayed.innerText(), /8 packets/);
      await displayed.getByLabel('Measure').focus();
      await press('End');
      assert.equal(await displayed.getByLabel('Measure').inputValue(), 'bytes');
      assert.equal(await displayed.getByRole('meter').first().getAttribute('aria-valuenow'), '180');
      assert.equal(await all.innerText(), left);
      await pane.getByLabel('First rule').focus();
      const winner = pane.locator('output[data-colour]');
      assert.match(await winner.innerText(), /Frame 6.*Overlap/);
      assert.equal(await winner.getAttribute('data-colour'), 'warning');
      await press('ArrowDown');
      assert.match(await winner.innerText(), /Frame 6.*TCP/);
      assert.equal(await winner.getAttribute('data-colour'), 'focus');
      await pane.getByRole('button', { name: 'Preview export count' }).focus();
      await press('Enter');
      assert.match(await pane.innerText(), /8 selected.*4 frames omitted/);
      assert.ok(await page.evaluate(() => document.activeElement.matches(':focus-visible')));
      const proof = await page.screenshot();
      for (const width of [1280, 980, 640, 360]) {
        await page.setViewportSize({ width, height: 720 });
        assert.deepEqual(await page.evaluate(() =>
          [...document.querySelectorAll('html, body, main, #document, .statistics, .statistics *')]
            .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
            .map(el => el.className || el.tagName)), [], 'Overflow at width ' + width);
      }
      await pane.getByLabel('Direction').selectOption({ index: 1 });
      assert.match(await trace.innerText(), /limit/i);
      assert.doesNotMatch(await trace.textContent(), /Gap\[64/);
      await page.evaluate(() => {
        view.update({ documentId: 'other', revision: 8, denied: true });
        view.update({ documentId: 'sample', revision: 1, denied: true });
      });
      assert.match(await pane.innerText(), /sample.pcapng/);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 2, fixture: sample() }));
      assert.match(await pane.innerText(), /stale/i);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 3,
        fixture: { ...sample(), revision: 3, synthetic: false } }));
      assert.match(await pane.innerText(), /unavailable/i);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 4,
        fixture: { ...sample(), revision: 4, displayed: { packets: 0, bytes: 0 } } }));
      assert.match(await displayed.innerText(), /No matches/);
      assert.match(await all.innerText(), /12 packets/);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 5, role: 'guest',
        fixture: { ...sample(), revision: 5 } }));
      assert.match(await pane.innerText(), /denied/i);
      assert.doesNotMatch(await pane.innerText(), /sample.pcapng/);
      await page.evaluate(() => view.destroy());
      assert.equal(await pane.count(), 0);
      return proof;
    });
    if (process.env.STATISTICS_PROOF) fs.writeFileSync(process.env.STATISTICS_PROOF, png, { flag: 'wx' });
  });
