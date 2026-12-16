'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const protocols = require(path.join(workspace, 'pages/analyze/protocols.js'));
const manifest = require(path.join(workspace, 'pages/analyze/protocols.json'));
const fields = require(path.join(workspace, 'pages/analyze/packets/wire-fields.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { indexFields } = require(path.join(workspace, 'kit/tree-split.js'));

const catalog = {
  pages: ['packets'], roles: ['viewer', 'operator'], contexts: ['grid'],
  handlers: ['packets.fields'], capabilities: ['local']
};
const commands = { version: 1, revision: 'sample', disabled: {}, commands: fields.commands };
const context = {
  documentId: 'example', revision: 1, context: 'grid', role: 'operator', host: 'browser',
  hasTable: true, capabilities: { local: true }, fixture: { synthetic: true }
};

function replay() {
  const bytesHex = '0200000000020200000000010800' +
    '450000240000000040110000c0000201c6336402' +
    'c000232800100000' + '7265706c61792031';
  const paths = [], byteSpans = [];
  function field(path, label, type, value, start, end) {
    paths.push({ path, label, type, value, expanded: type === 'protocol' });
    byteSpans.push({ path, start, end });
  }
  field([0], 'eth', 'protocol', null, 0, 50);
  field([0, 0], 'eth.dst', 'string', '02:00:00:00:00:02', 0, 6);
  field([0, 1], 'eth.src', 'string', '02:00:00:00:00:01', 6, 12);
  field([0, 2], 'eth.type', 'number', 2048, 12, 14);
  field([0, 3], 'ipv4', 'protocol', null, 14, 50);
  field([0, 3, 0], 'ipv4.df', 'boolean', false, 20, 21);
  field([0, 3, 1], 'ipv4.ttl', 'number', 64, 22, 23);
  field([0, 3, 2], 'ipv4.src', 'string', '192.0.2.1', 26, 30);
  field([0, 3, 3], 'ipv4.dst', 'string', '198.51.100.2', 30, 34);
  field([0, 3, 4], 'udp', 'protocol', null, 34, 50);
  field([0, 3, 4, 0], 'udp.src_port', 'number', 49152, 34, 36);
  field([0, 3, 4, 1], 'udp.dst_port', 'number', 9000, 36, 38);
  field([0, 3, 4, 2], 'udp.length', 'number', 16, 38, 40);
  field([0, 3, 4, 3], 'udp.checksum', 'number', 0, 40, 42);
  field([0, 3, 4, 4], 'Undecoded data', 'bytes', 'unknown', 42, 50);
  return { kind: 'fields', readOnly: true, frame: 17, bytesHex, captured: 50, original: 50,
    bytesWithheld: 0, paths, byteSpans };
}

test('Protocols belongs to Analyze / Packets and uses the existing local read command', () => {
  const router = createRouter(routes, {
    available: [manifest.page, manifest.slug],
    authorize: (slug, refs) => slug === 'packets' && refs.pane === 'protocols'
  });
  const route = router.resolve('/work/analyze/packets?pane=protocols');
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, manifest.slug);
  assert.equal(route.fallback, undefined);
  assert.equal(manifest.version, protocols.version);
  assert.deepEqual(manifest.commands, []);
  const registry = createRegistry(commands, catalog);
  assert.deepEqual(registry.commands[0].dangerClass, ['READ']);
  assert.equal(registry.reason('packets.fields', context), null);
  assert.ok(registry.reason('packets.fields', { ...context, role: 'viewer' }));
  assert.ok(registry.reason('packets.fields', { ...context, capabilities: { local: false } }));
});

test('nested half-open ranges select the smallest field, including opaque bytes', () => {
  const source = replay();
  const snapshot = structuredClone(source);
  const view = protocols.frameView(source);
  const { covering } = indexFields(view);
  const at = (start, end) => covering({ start, end });
  assert.equal(at(36, 38).label, 'udp.dst_port');
  assert.equal(at(35, 37).label, 'udp');
  assert.equal(at(20, 21).value, false);
  assert.equal(at(40, 42).value, 0);
  assert.equal(at(42, 50).value, 'unknown');
  assert.equal(at(42, 50).label, 'Undecoded data');
  assert.equal(at(50, 51), null);
  assert.deepEqual([...view.bytes.slice(36, 38)], [35, 40]);
  assert.deepEqual(source, snapshot);
});

function shortHeader() {
  return { kind: 'fields', readOnly: true, frame: 18, captured: 3, original: 20,
    bytesHex: '450000', bytesWithheld: 0,
    paths: [
      { path: [0], type: 'protocol', label: 'ipv4', expanded: true, truncated: true },
      { path: [0, 0], type: 'number', label: 'ipv4.version', value: 4 },
      { path: [0, 1], type: 'number', label: 'ipv4.length' },
      { path: [0, 2], type: 'boolean', label: 'Complete', value: false, derived: true }
    ],
    byteSpans: [
      { path: [0], start: 0, end: 3 }, { path: [0, 0], start: 0, end: 1 },
      { path: [0, 1], start: 2, end: 4 }, { path: [0, 2], start: 0, end: 1 }
    ] };
}

test('truncated headers keep captured ranges but never invent missing or derived bytes', () => {
  const view = protocols.frameView(shortHeader());
  const { roots, covering } = indexFields(view);
  const [version, length, complete] = roots[0].children;
  assert.equal(roots[0].truncated, true);
  assert.equal(length.truncated, true);
  assert.equal(length.span, null);
  assert.equal(complete.span, null);
  assert.equal(covering({ start: 0, end: 1 }), version);
  assert.equal(covering({ start: 2, end: 3 }), roots[0]);
  assert.equal(covering({ start: 2, end: 4 }), null);
});

test('a withheld suffix is distinct from a short capture and malformed hex is rejected', () => {
  const full = replay();
  const partial = protocols.frameView({ ...full, bytesHex: full.bytesHex.slice(0, 72),
    bytesWithheld: 14 });
  assert.equal(partial.bytes.length, 36);
  assert.ok(partial.paths.every(item => !item.truncated));
  assert.equal(indexFields(partial).covering({ start: 36, end: 37 }), null);
  for (const bytesHex of ['ff', 'g0' + full.bytesHex.slice(2), full.bytesHex.slice(1)]) {
    assert.throws(() => protocols.frameView({ ...full, bytesHex }), /Invalid/);
  }
});

const proof = process.env.PROTOCOLS_PROOF;
if (proof || process.env.PROTOCOLS_HEADLESS) test('offline shell links keyboard focus, fields and bytes', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if standalone %}.*{% endif %}/, ' data-workspace');
  const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 820 },
    reducedMotion: 'reduce' }, { html, fixtures: {}, mount() {} }, async page => {
    for (const asset of ['kit/frame', 'kit/tokens', 'kit/tree-split', 'pages/analyze/protocols']) {
      await page.addStyleTag({ content: read(asset + '.css') });
    }
    for (const asset of ['kit/routes', 'kit/registry', 'kit/frame', 'kit/tokens',
      'kit/tree-split', 'pages/analyze/protocols']) {
      await page.addScriptTag({ content: read(asset + '.js') });
    }
    await page.evaluate(async ({ routes, context, catalog, commands, result }) => {
      const router = WorkspaceRoutes.createRouter(routes, {
        available: ['packets', 'protocols'],
        authorize: (slug, refs) => slug === 'packets' && refs.pane === 'protocols'
      });
      const route = router.resolve('/work/analyze/packets?pane=protocols');
      const initial = { ...context, session: 'Synthetic replay', breadcrumb: 'Analyze / Packets',
        page: 'Packets', connected: false, document: { readOnly: true, result,
          file: 'example.pcap', selected: 1 } };
      const frame = WorkspaceFrame.mount(document, { initial });
      document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
      const nav = document.querySelector('#navigation');
      for (const stage of routes.stages) {
        const heading = document.createElement('h3');
        heading.textContent = stage.label;
        nav.append(heading);
        if (stage.id !== route.stage) continue;
        for (const item of stage.pages) {
          const link = document.createElement('a');
          link.textContent = item.label;
          if (item.slug === route.slug) link.setAttribute('aria-current', 'page');
          nav.append(link);
        }
      }
      window.events = [];
      let revision = 1;
      const registry = CCCommandRegistry.createRegistry(commands, catalog);
      window.pane = await router.mountPage(route.refs.pane, CCProtocols,
        document.getElementById('document'), { ...initial, registry, emit(event) {
          events.push(event);
          if (event.type === 'select') frame.update({ ...initial, revision: ++revision,
            document: { ...initial.document, field: event.label } });
        } });
      window.refresh = (revision, result, patch = {}) => pane.update({
        ...initial, registry, revision, document: { readOnly: true, result }, ...patch
      });
    }, { routes, context, catalog, commands, result: replay() });

    async function layout() {
      const overflow = await page.evaluate(async () => {
        // The splitter and the byte grid reflow in ResizeObserver after the first frame callback.
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const selectors = 'html, body, main, #document, .protocols, .protocols *, #toolbar';
        return [...document.querySelectorAll(selectors)].filter(el => el.clientWidth &&
          el.scrollWidth > el.clientWidth && el instanceof HTMLElement).map(el => el.className || el.tagName);
      });
      assert.deepEqual(overflow, []);
    }
    const pane = page.locator('.protocols');
    const selected = pane.locator('[role=treeitem][aria-selected=true]');
    const highlighted = pane.locator('[role=gridcell][aria-selected=true]');
    const press = key => page.keyboard.press(key);
    await pane.getByRole('treeitem').first().focus();
    await press('ArrowLeft');
    assert.equal(await pane.getByRole('treeitem').count(), 1);
    await press('ArrowRight');
    await press('End');
    assert.match(await selected.textContent(), /Undecoded data/);
    assert.equal(await highlighted.count(), 8);
    await press('ArrowLeft');
    assert.equal(await selected.textContent(), 'udp');
    await press('ArrowRight');
    await press('ArrowDown');
    assert.match(await selected.textContent(), /udp.dst_port/);
    assert.equal(await highlighted.count(), 2);
    assert.equal(await pane.locator(':focus-visible').getAttribute('role'), 'treeitem');
    assert.match(await pane.textContent(), /Synthetic/);
    assert.match((await pane.getByRole('status').allTextContents()).join(' '),
      /eth \/ ipv4 \/ udp \/ udp.dst_port/);
    await layout();
    const png = await page.screenshot();
    await press('Tab');
    assert.equal(await pane.locator(':focus').getAttribute('role'), 'separator');
    await press('Tab');
    await press('ArrowLeft');
    await press('Shift+ArrowRight');
    assert.equal(await selected.textContent(), 'udp');
    assert.deepEqual(await page.evaluate(() => events.at(-1).byteSpan), { start: 35, end: 37 });
    await page.setViewportSize({ width: 480, height: 520 });
    await page.evaluate(() => { document.body.dataset.theme = 'light'; });
    await layout();
    await pane.getByRole('tab', { name: 'Bytes' }).focus();
    await press('ArrowLeft');
    assert.equal(await pane.getByRole('tree').isVisible(), true);
    const short = shortHeader();
    short.paths.push({ path: [0, 3], type: 'unknown', label: '<img src=x>' });
    await page.evaluate(result => refresh(2, result), short);
    assert.match(await pane.textContent(), /17 bytes not captured/);
    assert.equal(await pane.locator('img').count(), 0);
    await pane.getByRole('treeitem').first().focus();
    await press('End');
    assert.match(await selected.textContent(), /<img src=x>/);
    await press('ArrowUp');
    await press('ArrowUp');
    assert.match(await selected.textContent(), /Truncated/);
    assert.equal(await page.evaluate(() => events.at(-1).span), null);
    await layout();
    assert.equal(await page.evaluate(result => refresh(1, result), replay()), false);
    assert.equal(await page.evaluate(result => refresh(3, result, { documentId: 'other' }), replay()), false);
    assert.match(await pane.textContent(), /Frame 18/);
    await page.evaluate(result => refresh(3, result, { role: 'viewer' }), replay());
    assert.equal(await pane.getByRole('tree').count(), 0);
    assert.doesNotMatch(await pane.textContent(), /Frame 18|ipv4/);
    await page.evaluate(() => refresh(4, { kind: 'fields', query: { valid: true, total: 5, matched: 0 } }));
    assert.match(await pane.textContent(), /No matching frames/);
    await page.evaluate(() => refresh(5, { valid: true, total: 0, matched: 0 }));
    assert.match(await pane.textContent(), /No frames/);
    await page.evaluate(result => {
      window.capture = { readOnly: true, result };
      refresh(6, null, { document: capture });
    }, { ...shortHeader(), paths: [{ path: [0, 1], type: 'number', label: 'Orphan' }] });
    assert.match(await pane.textContent(), /Invalid field data/);
    await page.evaluate(result => {
      capture.result = result;
      document.getElementById('document').dispatchEvent(new CustomEvent('result', { detail: result }));
    }, replay());
    assert.equal(await pane.getByRole('tree').count(), 1);
    assert.match(await pane.textContent(), /Frame 17/);
    await page.evaluate(() => {
      document.getElementById('document').dispatchEvent(new CustomEvent('result', { detail: {} }));
    });
    assert.match(await pane.textContent(), /Frame 17/);
    await page.evaluate(() => pane.destroy());
    assert.equal(await pane.count(), 0);
    return png;
  });
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
