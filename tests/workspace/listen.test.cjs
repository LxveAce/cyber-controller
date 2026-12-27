'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const listen = require(path.join(workspace, 'pages/capture/listen.js'));
const { commands } = require(path.join(workspace, 'pages/capture/listen.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const catalog = { pages: ['listen'], roles: ['operator', 'viewer'], contexts: ['document'],
  capabilities: ['fixture', 'localOnly', 'madeHere'], handlers: commands.map(c => c.id) };
const snapshot = { version: 1, revision: 'sample', commands, disabled: {} };
const capabilities = { fixture: true, localOnly: true, madeHere: true };
const request = { receiver_id: 'rtlsdr:two', acknowledged: true, freq_hz: 99100000,
  mode: 'wfm', gain: 'auto', squelch: 0 };

test('Listen owns its capture route and the original radio tab', () => {
  const router = createRouter(routes);
  assert.equal(router.resolve('/work/capture/listen').slug, 'listen');
  assert.equal(router.resolve('/reform#subtab-radio-listen').slug, 'listen');
});

test('remote viewers in preview can stop a receiver but cannot start or tune it', () => {
  const registry = createRegistry(snapshot, catalog);
  const ctx = { role: 'operator', host: 'browser', context: 'document', capabilities,
    documentId: 'example', revision: 1 };
  for (const command of commands) {
    assert.equal(registry.reason(command.id, ctx), null);
    if (command.id === 'listen.stop') {
      assert.deepEqual(command.dangerClass, ['STOP']);
      assert.equal(registry.reason(command.id, { ...ctx, role: 'viewer',
        capabilities: { fixture: true, localOnly: false, madeHere: false } }), null);
      assert.ok(registry.reason(command.id, { ...ctx, capabilities: { ...capabilities, fixture: false } }));
      continue;
    }
    assert.ok(registry.reason(command.id, { ...ctx, role: 'viewer' }));
    for (const cap of Object.keys(capabilities)) {
      assert.ok(registry.reason(command.id, { ...ctx, capabilities: { ...capabilities, [cap]: false } }));
    }
  }
  for (const [id, risk] of [['record', 'WRITES'], ['delete', 'ERASES']]) {
    const command = commands.find(c => c.id === 'listen.' + id);
    assert.deepEqual(command.dangerClass, [risk]);
    assert.equal(command.confirmation, 'required');
  }
  const event = { id: 'listen.delete', documentId: 'example', revision: 0,
    registryRevision: 'sample', request: { name: 'demo.wav' } };
  assert.throws(() => registry.resolve(event, ctx), /stale/);
});

test('literal request cannot change the receiver, consent or tuning bounds', () => {
  const parse = change => listen.parseLine(JSON.stringify({ ...request, ...change }), request.receiver_id);
  assert.deepEqual(parse({ gain: 0 }), { ...request, gain: 0 });
  for (const change of [{ receiver_id: 'rtlsdr:one' }, { acknowledged: false }, { gain: '12' },
    { freq_hz: 23999999 }, { freq_hz: 1766000001 }, { mode: 'fm' }, { squelch: 10 }, { unknown: 1 }]) {
    assert.equal(parse(change), null);
  }
  assert.equal(listen.parseLine('{', request.receiver_id), null);
  assert.equal(listen.frequency('99,1'), request.freq_hz);
  assert.equal(listen.frequency('1e2'), null);
});

test('byte cursors count only missing whole samples, including before the first chunk', () => {
  assert.equal(listen.gap(0, 160, 160), 0);
  assert.equal(listen.gap(0, 480, 160), 160);
  assert.equal(listen.gap(480, 484, 0), 2);
  for (const args of [[480, 478, 0], [0, 11, 4], [0, 8, 1], [0, null, 0], [0, 4, 6]]) {
    assert.equal(listen.gap(...args), null);
  }
});

test('the selected receiver needs explicit ownership evidence', () => {
  const radios = [{ id: 'rtlsdr:one', owner: null }, { id: request.receiver_id, owner: 'Spectrum' }];
  assert.match(listen.radioReason(radios, request.receiver_id), /Spectrum/);
  assert.equal(listen.radioReason(radios, radios[0].id), '');
  assert.match(listen.radioReason([{ id: 'rtlsdr:one' }], radios[0].id), /unknown/i);
  assert.match(listen.radioReason(radios, ''), /choose/i);
  assert.match(listen.radioReason([], request.receiver_id), /no receiver/i);
});

test('offline Listen in the shared shell', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/capture/listen']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/grid', 'kit/frame', 'pages/capture/listen']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ snapshot, catalog, capabilities, request, stage }) => {
        const devices = [{ id: 'rtlsdr:one', label: 'Receiver A', owner: 'Spectrum' },
          { id: request.receiver_id, label: 'Receiver B', owner: null }];
        const initial = { documentId: 'example', revision: 1, session: 'Synthetic preview',
          page: 'Listen', breadcrumb: 'Capture / Listen', connected: true, role: 'operator',
          host: 'browser', currentDevice: request.receiver_id, devices, capabilities, synthetic: true };
        const frame = WorkspaceFrame.mount(document, { initial, invoke() {} });
        document.querySelector('.stage').hidden = true;
        document.querySelector('#page-name').hidden = true;
        const nav = document.querySelector('#navigation');
        nav.appendChild(document.createElement('h3')).textContent = stage.label;
        for (const item of stage.pages) {
          const link = nav.appendChild(document.createElement('a'));
          link.textContent = item.label;
          if (item.slug === 'listen') link.setAttribute('aria-current', 'page');
        }
        const presets = [
          { key: 'fm', title: 'FM broadcast', low_hz: 87500000, high_hz: 108000000,
            start_hz: request.freq_hz, step_hz: 200000, mode: 'WFM' },
          { key: 'air', title: 'Air band', low_hz: 118000000, high_hz: 137000000,
            start_hz: 120000000, step_hz: 25000, mode: 'AM' },
        ];
        window.calls = [];
        window.total = 4;
        const adapter = {
          async get(url) {
            const { pathname, searchParams: q } = new URL(url, 'https://example.invalid');
            if (pathname === '/api/sdr/receivers') return { rows: devices };
            if (pathname === '/api/sdr/listen/state') {
              if (q.has('direction') && window.hold === 'step') await new Promise(resolve => { window.release = resolve; });
              if (q.has('direction')) return { freq_hz: +q.get('freq_hz') + q.get('step_hz') * q.get('direction') };
              return { available: true, presets, defaults: request, country: q.get('country') || 'US' };
            }
            if (pathname === '/api/sdr/recordings/demo-1.wav') return { available: true };
            throw Error(url);
          },
          async post(url, data) {
            if (window.hold === url) await new Promise(resolve => { window.release = resolve; });
            if (url === '/api/work/query') {
              const start = data.cursor || 0;
              const end = Math.min(total, start + data.limit);
              const rows = [];
              for (let n = start; n < end; n++) rows.push({ 'recording.name': 'demo-' + (n + 1) + '.wav',
                'recording.seconds': n + 12, 'recording.bytes': 48000 * (n + 12),
                'recording.state': n === 1 ? 'Unavailable' : 'Ready' });
              return { valid: true, revision: data.revision, page: rows, total, matched: total,
                nextCursor: end < total ? end : null };
            }
            calls.push([url, data]);
            if (url === '/api/sdr/listen') return { id: 'demo' };
            if (/^\/api\/sdr\/listen\/demo\/(record|stop|tune)$/.test(url)) return { ok: true };
            throw Error(url);
          },
          async remove(url, body) { calls.push([url, body]); return { ok: true }; },
        };
        const ctx = { ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
          listen: adapter, stopAll: frame.requestStop, copy(text) { window.copied = text; },
          emit(event) {
            if (event.type === 'status' && event.status === 'ready') {
              frame.update({ ...initial, revision: ++frameRevision, document: {
                shown: event.matched, total: event.total, selected: event.selected } });
            }
          } };
        let frameRevision = initial.revision;
        window.view = WorkspaceRoutes.mountComponent(CCListen, document.querySelector('#document'), ctx);
        window.revise = patch => view.update(Object.assign(ctx, { revision: ctx.revision + 1 }, patch));
        window.audio = patch => view.receive({ documentId: ctx.documentId, revision: ctx.revision,
          id: 'demo', nextCursor: 4800, byteLength: 2400, gate: true, level: 0.62, ...patch });
        await view.ready;
      }, { snapshot, catalog, capabilities, request, stage: routes.stages.find(s => s.id === 'capture') });
      const panel = page.locator('.listen');
      const command = id => panel.locator('[data-command="listen.' + id + '"]');
      const press = key => page.keyboard.press(key);
      const problem = panel.getByRole('alert');
      const cell = name => panel.getByRole('gridcell', { name, exact: true });
      const lastCall = () => page.evaluate(() => calls.at(-1));
      const focused = () => page.evaluate(() => document.activeElement.textContent);
      const layout = async (width, height, theme, zoom = 1) => {
        await page.setViewportSize({ width, height });
        await page.evaluate(({ theme, zoom }) => {
          document.body.dataset.theme = theme;
          document.querySelector('#document').style.zoom = zoom;
        }, { theme, zoom });
        assert.deepEqual(await page.evaluate(() => [document.documentElement, document.querySelector('main'),
          ...document.querySelectorAll('.listen, .listen-line, .listen-controls, .listen dialog[open]')]
          .filter(el => el.scrollWidth > el.clientWidth).map(el => el.className || el.tagName)), []);
      };
      assert.equal(await panel.getByRole('grid').count(), 0);
      async function stopDuring(path, start) {
        await page.evaluate(path => { window.hold = path; window.release = null; }, path);
        await start();
        await page.waitForFunction(() => window.release);
        await press('Control+Shift+F12');
        await page.evaluate(() => { window.hold = null; release(); });
        await page.locator('#hide-results').click();
      }
      await stopDuring('/api/work/query', () => command('acknowledge').click());
      assert.deepEqual(await page.evaluate(() => calls), []);
      assert.match(await problem.textContent(), /Playback cancelled/);
      await command('play').click();
      await stopDuring('step', () => command('down').click());
      assert.equal((await lastCall())[0], '/api/sdr/listen');
      await stopDuring('/api/sdr/listen/demo/stop', () => panel.getByLabel('Mode', { exact: true }).selectOption('am'));
      assert.equal((await lastCall())[0], '/api/sdr/listen/demo/stop');
      assert.match(await problem.textContent(), /Restart cancelled/);
      await page.evaluate(() => revise({}));
      await command('acknowledge').focus();
      await press('Enter');
      assert.deepEqual(await lastCall(), ['/api/sdr/listen', request]);
      assert.ok(await command('record').isDisabled());
      await page.evaluate(() => audio({ revision: 0 }));
      assert.ok(await command('record').isDisabled());
      await page.evaluate(() => audio({}));
      assert.match(await panel.innerText(), /Audio gap.*1,?200 samples/i);
      await command('record').focus();
      await press('r');
      assert.equal(await focused(), 'Cancel');
      await press('Escape');
      assert.match(await focused(), /Record/);
      await press('r');
      await panel.getByRole('dialog').getByRole('button', { name: 'Record', exact: true }).click();
      assert.deepEqual(await lastCall(), ['/api/sdr/listen/demo/record', { on: true, acknowledged: true }]);
      assert.ok(await command('tune').isDisabled());
      await command('stopRecording').click();
      await page.evaluate(() => audio({ nextCursor: 7200, recording: false, finishing: false }));
      await command('stop').focus();
      await press('z');
      assert.deepEqual(await lastCall(), ['/api/sdr/listen/demo/tune', { freq_hz: 98900000, acknowledged: true }]);
      await press('c');
      await press('o');
      await press('Escape');
      await press('1');
      await page.keyboard.type('20,0');
      await press('Enter');
      assert.equal(await panel.getByRole('combobox', { name: 'Mode', exact: true }).inputValue(), 'am');
      await command('stop').focus();
      await press('f');
      assert.equal(await panel.getByLabel('Squelch').inputValue(), '1');
      await press('x');
      await press('m');
      for (const [key, field] of [['p', 'Preset'], ['s', 'Step'], ['g', 'Gain'], ['v', 'Volume']]) {
        await command('stop').focus();
        await press(key);
        assert.equal(await page.evaluate(() => document.activeElement.getAttribute('aria-label')), field);
      }
      await command('stop').focus();
      await press('l');
      await cell('demo-2.wav').click();
      assert.ok(await command('wav').isDisabled());
      assert.ok(await command('delete').isDisabled());
      await press('d');
      assert.equal(await panel.getByRole('dialog').count(), 0);
      await page.evaluate(() => audio({}));
      await layout(1440, 900, 'dark');
      const png = await page.screenshot();
      await layout(1024, 768, 'light');
      await layout(640, 800, 'light', 2);
      await page.emulateMedia({ forcedColors: 'active' });
      await layout(390, 750, 'dark');
      await page.emulateMedia({ forcedColors: 'none' });
      await layout(1440, 900, 'dark');
      await command('stop').click();
      await cell('demo-1.wav').click();
      await command('wav').click();
      assert.match(await panel.innerText(), /Playing.*demo-1.wav/);
      assert.ok(await command('delete').isDisabled());
      await command('stop').click();
      await cell('demo-1.wav').click();
      await press('d');
      assert.equal(await focused(), 'Cancel');
      await press('Shift+Tab');
      assert.equal(await focused(), 'STOP ALL');
      await press('Shift+Tab');
      assert.equal(await focused(), 'Delete');
      await press('Escape');
      assert.equal(await focused(), 'demo-1.wav');
      await press('d');
      await panel.getByRole('dialog').getByRole('button', { name: 'Delete', exact: true }).click();
      assert.deepEqual(await lastCall(), ['/api/sdr/recordings/demo-1.wav', { confirm: true }]);
      const receiver = panel.getByRole('combobox', { name: 'Receiver', exact: true });
      await receiver.selectOption('rtlsdr:one');
      assert.match(await panel.innerText(), /Spectrum/);
      assert.ok(await command('play').isDisabled());
      await receiver.selectOption(request.receiver_id);
      await command('history').click();
      await panel.getByLabel('Request history').selectOption({ index: 1 });
      await command('copy').click();
      assert.deepEqual(JSON.parse(await page.evaluate(() => window.copied)), request);
      await panel.getByLabel('Literal request').fill('{}');
      assert.ok(await command('play').isDisabled());
      await panel.getByLabel('Literal request').fill(JSON.stringify(request));
      await command('play').click();
      await command('stop').click();
      await page.evaluate(() => { window.total = 1000000; });
      await command('refresh').click();
      await command('next').click();
      await command('previous').click();
      await panel.locator('.cc-grid input[type=number]').fill('1000000');
      await press('Enter');
      await cell('demo-1000000.wav').waitFor();
      assert.ok(await panel.getByRole('row').count() < 130);
      await page.evaluate(() => revise({ role: 'viewer' }));
      assert.match(await problem.innerText(), /denied/i);
      assert.doesNotMatch(await panel.innerText(), /demo-|Receiver B/);
      await page.evaluate(() => view.destroy());
      assert.equal(await panel.count(), 0);
      return png;
    });
  if (process.env.LISTEN_PROOF) fs.writeFileSync(process.env.LISTEN_PROOF, proof);
});
