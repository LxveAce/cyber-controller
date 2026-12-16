'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/capture/capture-packets.json'));
const capture = require(path.join(workspace, 'pages/capture/capture-packets.js'));

const slug = 'capture-packets';
const start = slug + '.start', stop = slug + '.stop';
const catalog = { pages: [slug], handlers: [start, stop], contexts: [slug],
  capabilities: ['fixture'], roles: ['operator', 'viewer'] };
const snapshot = { version: manifest.version, revision: 'preview', commands: manifest.commands, disabled: {} };
const access = { host: 'browser', role: 'operator', context: slug, capabilities: { fixture: true } };
const request = { interface: 'all', max_frames: 10000, max_bytes: 1048576 };
const ids = ['Loopback A', 'Loopback B'];
const fixture = { synthetic: true, max_frames: request.max_frames, max_bytes: request.max_bytes,
  interfaces: ids.map(source_id => ({ source_id, owner: null })) };
const sample = {
  synthetic: true, state: 'running', runId: 'sample', recording: 'recording 04', file: 'sample.pcapng',
  sources: [
    { source_id: ids[1], frames: 346, captured_bytes: 27680, reported_loss: 3, limit_loss: 0 },
    { source_id: ids[0], frames: 512, captured_bytes: 32768, reported_loss: 0, limit_loss: 0 }
  ]
};

test('Capture resolves separately from Analyze and only operators can simulate a run', () => {
  const router = createRouter(routes, { available: [slug, 'packets'] });
  assert.equal(router.resolve('/work/capture/capture-packets').slug, slug);
  assert.equal(router.resolve('/work/analyze/packets').slug, 'packets');
  const registry = createRegistry(snapshot, catalog);
  for (const [id, kind, shortcut] of [[start, 'READ', 'F5'], [stop, 'STOP', 'Shift+F5']]) {
    const event = { id, registryRevision: registry.revision, documentId: 'demo', revision: 1,
      request: id === start ? request : { runId: sample.runId } };
    const current = { ...access, documentId: 'demo', revision: 1 };
    const item = registry.resolve(event, current);
    assert.deepEqual(item.dangerClass, [kind]);
    assert.equal(item.handler, id);
    assert.equal(item.shortcut, shortcut);
    assert.ok(registry.reason(id, { ...current, role: 'viewer' }));
    assert.match(registry.reason(id, { ...current, capabilities: {} }), /fixture/);
    assert.throws(() => registry.resolve({ ...event, revision: 0 }, current), /stale/);
    assert.throws(() => registry.resolve({ ...event, request: {} }, current), /request/);
  }
});

test('capture limits are exact nonnegative integers', () => {
  const input = { interface: 'all', max_frames: '10000', max_bytes: '1048576' };
  assert.deepEqual(capture.requestFor(input), request);
  assert.equal(capture.requestFor({ ...input, max_bytes: '0' }).max_bytes, 0);
  for (const max_frames of ['', ' ', '1.2', '-1', '2e2', '9007199254740992']) {
    assert.equal(capture.requestFor({ ...input, max_frames }).max_frames, null);
  }
});

test('loss stays attached to the right interface and a missing count stays unknown', () => {
  const read = changes => capture.recording({ ...sample, ...changes }, 'sample', ids, request);
  const result = read({});
  assert.deepEqual(result.rows.map(row => row.source_id), ids);
  assert.deepEqual(result.rows.map(row => row.reported_loss), [0, 3]);
  const sources = [{ ...sample.sources[0], limit_loss: 1, reported_loss: undefined }, sample.sources[1]];
  const limited = read({ sources, state: 'completed', stop_reason: 'byte_limit' });
  assert.equal(limited.reason, 'Byte limit reached');
  assert.equal(limited.rows[1].reported_loss, null);
  assert.equal(limited.rows[1].limit_loss, 1);
  for (const changes of [{ synthetic: false }, { runId: 'other' }, { state: 'done' },
    { sources: [sources[0], sources[0]] }, { sources: [sources[1]] }]) {
    assert.equal(read(changes), null);
  }
  assert.equal(capture.recording(sample, 'sample', ids, { ...request, max_frames: 857 }), null);
});

test('only a matching explicit stop confirmation can complete a stop', () => {
  const confirmed = { synthetic: true, runId: 'sample', sent: true, stop_confirmed: true };
  assert.equal(capture.stopResult(confirmed, 'sample').state, 'completed');
  for (const reply of [null, {}, { ...confirmed, runId: 'other' }, { ...confirmed, synthetic: false },
    { ...confirmed, sent: false }, { ...confirmed, stop_confirmed: 'true' }, { ...confirmed, stop_confirmed: null }]) {
    assert.equal(capture.stopResult(reply, 'sample').state, 'state unknown');
  }
});

const proof = process.env.CAPTURE_PACKETS_PROOF;
if (proof || process.env.CAPTURE_PACKETS_HEADLESS) test('offline capture in the shared shell', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const desktop = { width: 1280, height: 800 };
  const modes = [
    { viewport: desktop, colorScheme: 'dark' },
    { viewport: { width: 1024, height: 768 }, colorScheme: 'light' },
    { viewport: desktop, forcedColors: 'active', reducedMotion: 'reduce' },
    { viewport: { width: 512, height: 384 }, deviceScaleFactor: 2, reducedMotion: 'reduce' }
  ];

  let png;
  for (const options of modes) {
    await withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
      const module = 'pages/capture/capture-packets';
      for (const file of ['kit/tokens', 'kit/frame', 'kit/run-bar', module]) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/routes', 'kit/registry', 'kit/frame', 'kit/run-bar', module]) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ routes, snapshot, catalog, fixture, sample, access }) => {
        document.body.dataset.theme = matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
        const router = WorkspaceRoutes.createRouter(routes, { available: ['capture-packets'] });
        const route = router.resolve('/work/capture/capture-packets');
        const initial = { ...access, documentId: 'demo', revision: 1, connected: true,
          session: 'Offline fixture', breadcrumb: 'Capture / Packets', page: 'Packets', devices: [] };
        WorkspaceFrame.mount(document, { initial });
        document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
        const nav = document.querySelector('#navigation');
        for (const group of routes.stages) {
          const heading = document.createElement('h3');
          heading.textContent = group.label;
          nav.append(heading);
          if (group.id !== route.stage) continue;
          for (const child of group.pages) {
            const link = document.createElement('a');
            link.textContent = child.label;
            link.href = '/work/capture/' + child.slug;
            if (child.slug === route.slug) link.setAttribute('aria-current', 'page');
            nav.append(link);
          }
        }

        window.calls = [];
        window.ctx = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog), fixture,
          copy(line) { window.copied = line; },
          save(output) { window.saved = output; },
          async simulate(event, signal, runId) {
            calls.push(event);
            if (event.id === 'capture-packets.stop') {
              return { synthetic: true, runId, sent: true, stop_confirmed: window.confirmStop };
            }
            const sources = sample.sources.filter(row =>
              event.request.interface === 'all' || row.source_id === event.request.interface);
            const output = sources.map(row => ({ channel: 'stdout',
              bytes: new TextEncoder().encode(JSON.stringify(row)) }));
            const reply = { ...sample, runId, sources, output };
            if (window.delay) await new Promise(resolve => { window.release = resolve; });
            return reply;
          }
        };
        window.view = await router.mountPage(route.slug, CCCapturePackets, document.querySelector('#document'), ctx);
      }, { routes, snapshot, catalog, fixture, sample, access });

      const panel = page.locator('.capture-packets');
      const line = panel.getByLabel('Literal request');
      const select = panel.locator('.rb-form select');
      const summary = panel.locator('.cp-summary');
      const press = key => page.keyboard.press(key);
      const layout = async () => {
        assert.deepEqual(await panel.evaluate(root => {
          const errors = [];
          for (const node of [document.documentElement, document.querySelector('main'), root, ...root.querySelectorAll('*')]) {
            if (node.clientWidth && node.scrollWidth > node.clientWidth && node.tagName !== 'INPUT') {
              errors.push(node.className || node.tagName);
            }
          }
          const stop = document.querySelector('#stop-all').getBoundingClientRect();
          if (stop.left < 0 || stop.right > innerWidth || stop.bottom > innerHeight) errors.push('STOP ALL');
          return errors;
        }), []);
      };
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      assert.match(await panel.innerText(), /Synthetic fixture/);
      await select.focus();
      await press('ArrowDown');
      assert.equal(JSON.parse(await line.inputValue()).interface, ids[0]);
      await press('Home');
      await press('Tab');
      assert.equal(await panel.getByLabel('Packet limit').evaluate(el =>
        el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none'), true);
      await line.fill('{"interface":"other"}');
      await press('Control+Enter');
      assert.equal(await page.evaluate(() => calls.length), 0);
      await line.fill(JSON.stringify(request));
      await layout();
      await press('F5');
      assert.match(await summary.innerText(), /recording 04/);
      assert.equal(await line.evaluate(el => el.readOnly), true);
      assert.deepEqual(await summary.locator('dd').allTextContents(), ['858', '60448', '3', '0']);
      assert.deepEqual(await panel.locator('.cp-sources dd').allTextContents(),
        ['512', '32768', '0', '0', '346', '27680', '3', '0']);
      await layout();
      await press('Shift+F5');
      assert.match(await summary.innerText(), /Stop unconfirmed/);
      assert.match(await panel.innerText(), /state unknown/);
      assert.equal(await panel.locator('.rb-output code').count(), 2);
      await layout();
      if (!png) png = await page.screenshot();
      await panel.getByRole('button', { name: 'Restart' }).click();
      assert.deepEqual(await page.evaluate(() => calls.map(event => event.id)), [start, stop, stop]);
      await page.evaluate(() => { window.confirmStop = true; });
      await line.focus();
      await press('Shift+F5');
      assert.match(await summary.innerText(), /Stop confirmed/);
      await panel.getByRole('button', { name: 'Save output' }).click();
      assert.equal(await page.evaluate(() => saved.frames.length), 2);
      await panel.getByRole('button', { name: 'New draft' }).click();
      await select.selectOption(ids[1]);
      await press('Control+Enter');
      assert.deepEqual(await summary.locator('dd').allTextContents(), ['346', '27680', '3', '0']);
      assert.match(await panel.innerText(), /Outside scope/);
      await page.evaluate(() => {
        view.update({ ...ctx, revision: 2, fixture: { ...ctx.fixture, synthetic: false } });
        view.update(ctx);
      });
      assert.match(await panel.innerText(), /unavailable/);
      assert.equal(await line.count(), 0);
      await page.evaluate(() => {
        view.update({ ...ctx, revision: 3 });
        window.delay = true;
        window.confirmStop = false;
        view.invoke('capture-packets.start');
        view.invoke('capture-packets.stop');
      });
      await page.evaluate(() => window.release());
      assert.match(await summary.innerText(), /Stop unconfirmed/);
      assert.equal(await panel.locator('.rb-output code').count(), 0);
      await page.evaluate(() => view.update({ ...ctx, revision: 4, role: 'viewer' }));
      assert.match(await panel.innerText(), /Read only/);
      assert.equal(await line.count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await panel.count(), 0);
    });
  }
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
