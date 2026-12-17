'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/scan/spectrum.json'));
const spectrum = require(path.join(workspace, 'pages/scan/spectrum.js'));

const catalog = {
  pages: ['spectrum'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: ['fixture'],
  handlers: ['spectrum.open', 'spectrum.check', 'spectrum.start', 'spectrum.stop']
};
const snapshot = { version: manifest.version, commands: manifest.commands, disabled: {}, revision: 'preview' };
const band = { key: 'sample', title: 'Sample band', low_hz: 90000000, high_hz: 94000000 };
const receiver_id = 'rtlsdr:sample';
const request = { receiver_id, start_hz: band.low_hz, stop_hz: band.high_hz, bin_hz: 25000, seconds: 8 };

function result(id, offset = 0) {
  const bins = Array.from({ length: 161 }, (_, index) => {
    const distance = Math.min(...[23, 52 + offset, 96, 128].map(i => Math.abs(i - index)));
    const power = -95 + (index * 17 % 13) + Math.max(0, 55 - distance * 9);
    return { freq_hz: request.start_hz + index * request.bin_hz, width_hz: request.bin_hz,
      power_db: index === 52 + offset ? -21 + offset : power };
  });
  const peaks = [...bins].sort((a, b) => b.power_db - a.power_db).slice(0, 8);
  const { start_hz, stop_hz, bin_hz } = request;
  return { id, receiver_id, start_hz, stop_hz, bin_hz,
    rows: [[36000 + offset, bins]], peaks, state: 'ended', empty_reason: '' };
}

function fixture() {
  return { synthetic: true, sdr: {
    state: { local: true, owners: { [receiver_id]: null } },
    receivers: { rows: [{ id: receiver_id, kind: 'rtlsdr', label: 'Sample receiver' }] },
    bands: { rows: [band, { ...band, key: 'second', title: 'Upper band', low_hz: 92000000 }] },
    saved: [result('first'), result('second', 4)]
  } };
}

test('the Scan route resolves and the registry separates saved reads from local operations', () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  assert.equal(router.resolve('/work/scan/spectrum').slug, 'spectrum');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), catalog.handlers.slice().sort());
  const current = { host: 'browser', role: 'viewer', context: 'document', capabilities: { fixture: true } };
  for (const item of registry.commands) {
    assert.match(registry.reason(item.id, { ...current, role: 'operator', capabilities: {} }), /fixture/);
    assert.equal(!registry.reason(item.id, current), ['spectrum.open', 'spectrum.stop'].includes(item.id));
    assert.deepEqual(item.dangerClass, [item.id === 'spectrum.stop' ? 'STOP' : 'READ']);
  }
});

test('only positive, increasing bands up to 40 MHz yield a sweep request', () => {
  assert.deepEqual(spectrum.requestFor(receiver_id, band), request);
  const edge = { low_hz: 1, high_hz: 40000001 };
  assert.equal(spectrum.requestFor(receiver_id, edge).bin_hz, 200000);
  for (const low_hz of [0, -1, 0.5, NaN, edge.high_hz, edge.high_hz + 1]) {
    assert.equal(spectrum.requestFor(receiver_id, { ...edge, low_hz }), null);
  }
  assert.equal(spectrum.requestFor(receiver_id, { ...edge, high_hz: 40000002 }), null);
  assert.equal(spectrum.requestFor('', band), null);
});

test('centres at both edges survive, widths clip and measured zero stays present', () => {
  const sweep = result('edges');
  const bins = sweep.rows[0][1];
  bins[0].power_db = 0;
  bins.push({ ...bins[0], freq_hz: band.low_hz - 1 }, { ...bins[0], freq_hz: band.high_hz + 1 },
    { ...bins[1], power_db: null }, { ...bins[2], width_hz: 0 });
  sweep.peaks = [bins.at(-4), bins[0]];
  const view = spectrum.readSweep(sweep);
  assert.equal(view.bins.length, 161);
  assert.equal(view.peaks.length, 1);
  assert.equal(view.peaks[0].power_db, 0);
  assert.equal(view.bins[0].left, 0);
  assert.equal(view.bins[0].right, 0.003125);
  assert.equal(view.bins.at(-1).left, 0.996875);
  assert.equal(view.bins.at(-1).right, 1);
  assert.equal(spectrum.readSweep({ ...sweep, stop_hz: sweep.start_hz }), null);
});

test('empty, failed and mismatched results cannot establish a completed reading', () => {
  const sweep = result('empty');
  assert.equal(spectrum.readSweep({ ...sweep, rows: [], empty_reason: 'No samples' }).problem, 'No samples');
  assert.match(spectrum.readSweep({ ...sweep, state: 'failed' }).problem, /Incomplete/);
  assert.ok(spectrum.readSweep({ ...sweep, peaks: [] }).problem);
  assert.equal(spectrum.readSweep(sweep, { ...request, receiver_id: 'other' }), null);
  assert.equal(spectrum.readSweep(sweep, { ...request, stop_hz: 93000000 }), null);
});

const proof = process.env.SPECTRUM_PROOF;
if (proof || process.env.SPECTRUM_HEADLESS) test('offline shell exercises saved and simulated sweeps', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  async function exercise(options) {
    return withOfflinePage(browser, options,
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'kit/run-bar', 'pages/scan/spectrum']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/run-bar', 'pages/scan/spectrum']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(async ({ snapshot, catalog, routes, fixture }) => {
        const initial = { documentId: 'sweep', revision: 1, role: 'operator', host: 'browser',
          connected: true, session: 'Offline fixture', page: 'Spectrum', breadcrumb: 'Scan / Spectrum',
          devices: fixture.sdr.receivers.rows, document: { shown: 2, total: 2, selected: 0 } };
        WorkspaceFrame.mount(document).update(initial);
        const router = WorkspaceRoutes.createRouter(routes, { available: ['spectrum'] });
        const route = router.resolve('/work/scan/spectrum');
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
            link.href = router.resolve('/work/scan/' + child.slug).href;
            if (child.slug === route.slug) link.setAttribute('aria-current', 'page');
            nav.append(link);
          }
        }
        window.calls = [];
        window.view = await router.mountPage(route.slug, CCSpectrum, document.querySelector('#document'), {
          ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog), fixture,
          capabilities: { fixture: true },
          async simulate(event, signal) {
            calls.push(event);
            const [first, second] = fixture.sdr.saved;
            if (event.id === 'spectrum.start') {
              async function* sweeps() {
                if (window.full) {
                  for (let i = 0; i < 25; i++) yield first;
                  return;
                }
                yield first;
                yield second;
                await new Promise(done => signal.addEventListener('abort', done, { once: true }));
                yield first;
              }
              return { synthetic: true, sweeps: sweeps() };
            }
            if (window.delay) return new Promise(done => { window.finish = done; });
            const bytes = new TextEncoder().encode('Synthetic sample · first');
            return { synthetic: true, result: first, frames: [{ channel: 'stdout', bytes }] };
          }
        });
      }, { snapshot, catalog, routes, fixture: fixture() });

      const root = page.locator('#document');
      const button = name => root.getByRole('button', { name, exact: true });
      const change = (revision, data, extra = {}) => page.evaluate(next => view.update(next),
        { documentId: 'sweep', revision, fixture: data, ...extra });
      async function fits() {
        const overflow = await page.evaluate(() => [
          document.documentElement, ...document.querySelectorAll('main, #document, .spectrum, .sp-map, .run-bar')
        ].filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className || el.tagName));
        assert.deepEqual(overflow, []);
        assert.ok(await page.locator('#stop-all').isVisible());
      }

      assert.ok(await button('Check spectrum').isDisabled());
      const receiver = root.getByRole('combobox', { name: 'Receiver', exact: true });
      const bandPicker = root.getByRole('combobox', { name: 'Band', exact: true });
      await receiver.focus();
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('Tab');
      assert.ok(await bandPicker.evaluate(el => el.matches(':focus-visible')));
      await page.keyboard.press('Tab');
      assert.ok(await button('Check spectrum').evaluate(el => el.matches(':focus-visible')));
      const literal = root.getByLabel('Literal request');
      assert.deepEqual(JSON.parse(await literal.inputValue()), request);
      await literal.fill(JSON.stringify({ ...request, stop_hz: 98000000 }));
      assert.ok(await button('Check spectrum').isDisabled());
      await literal.fill(JSON.stringify(request));
      const cells = root.locator('.sp-map button');
      assert.equal(await cells.count(), 25);
      await cells.first().focus();
      await page.keyboard.press('ArrowRight');
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('Space');
      assert.equal(await cells.nth(6).getAttribute('aria-pressed'), 'true');
      await button('Check spectrum').press('Enter');
      assert.deepEqual(await page.evaluate(() => calls[0].request), request);
      assert.match(await cells.nth(6).innerText(), /-21\.0/);
      assert.match(await root.innerText(), /Synthetic sample · first/);
      assert.equal(await root.locator('.sp-chart span').count(), 161);
      await button('Start waterfall').press('Enter');
      assert.equal(await root.locator('.sp-strip').count(), 2);
      assert.match(await cells.nth(6).innerText(), /-17\.0/);
      await button('Stop waterfall').press('Space');
      assert.equal(await root.locator('.sp-strip').count(), 2);
      assert.match(await root.innerText(), /Waterfall stopped/);
      await button('Open A').press('Enter');
      await root.getByRole('combobox', { name: 'Time and receiver' }).selectOption('second');
      await button('Open B').press('Enter');
      assert.match(await root.innerText(), /B minus A · 100000 Hz · 4.0 dB/);
      await page.evaluate(() => document.querySelector('main').scrollTop = 0);
      await fits();
      const screenshot = await page.screenshot();
      if (options.deviceScaleFactor === 2) {
        assert.equal(await page.evaluate(() => devicePixelRatio), 2);
        return screenshot;
      }
      for (const [width, theme, colors] of [[1024, 'light', 'none'], [640, 'dark', 'active'],
        [512, 'dark', 'none'], [360, 'light', 'none']]) {
        await page.setViewportSize({ width, height: 600 });
        await page.emulateMedia({ forcedColors: colors, reducedMotion: 'reduce' });
        await page.evaluate(theme => { document.body.dataset.theme = theme; }, theme);
        await fits();
      }
      await page.setViewportSize({ width: 1024, height: 768 });
      await page.evaluate(() => { window.full = true; });
      await button('Start waterfall').click();
      assert.equal(await root.locator('.sp-strip').count(), 24);
      await button('New draft').click();
      await bandPicker.selectOption('second');
      assert.equal(await root.locator('.sp-strip').count(), 0);
      assert.equal(await cells.nth(6).getAttribute('aria-pressed'), 'false');
      assert.doesNotMatch(await cells.nth(6).innerText(), /-17/);
      await bandPicker.selectOption('sample');
      await page.evaluate(() => { window.delay = true; });
      await button('Run').click();
      await change(2, fixture(), { role: 'viewer' });
      await page.evaluate(() => finish({ synthetic: true, result: null }));
      await change(1, fixture(), { role: 'operator' });
      assert.equal(await button('Check spectrum').count(), 0);
      assert.doesNotMatch(await root.innerText(), /Sweep failed/);
      await button('Open A').click();
      assert.match(await root.innerText(), /Strongest bins/);
      const busy = fixture();
      busy.sdr.state.owners[receiver_id] = 'fixture-job';
      await change(3, busy, { role: 'operator' });
      await receiver.selectOption(receiver_id);
      assert.ok(await button('Start waterfall').isDisabled());
      assert.match(await root.innerText(), /fixture-job/);
      await page.evaluate(() => view.invoke('check'));
      assert.equal(await page.evaluate(() => calls.length), 4);
      const remote = fixture();
      remote.sdr.state.local = false;
      await change(4, remote);
      assert.match(await root.innerText(), /local only/);
      const empty = fixture();
      empty.sdr.receivers.rows = [];
      empty.sdr.saved[0].rows = [];
      empty.sdr.saved[0].empty_reason = '<b>Nothing recorded</b>';
      await change(5, empty);
      await button('Open A').click();
      assert.match(await root.innerText(), /No receivers detected/);
      assert.match(await root.innerText(), /<b>Nothing recorded<\/b>/);
      assert.equal(await root.locator('b').count(), 0);
      await change(6, { ...fixture(), synthetic: false });
      assert.doesNotMatch(await root.innerText(), /Sample receiver|Saved sweeps/);
      await change(7, fixture(), { denied: true });
      assert.match(await root.innerText(), /Access denied/);
      assert.equal(await root.locator('select').count(), 0);
      await change(8, fixture(), { denied: false, document: { file: 'saved' } });
      assert.equal(await root.locator('.run-bar').count(), 0);
      await button('Open A').click();
      assert.match(await root.innerText(), /Strongest bins/);
      await change(9, fixture(), { document: {}, connected: false });
      assert.match(await root.innerText(), /Stale snapshot/);
      assert.equal(await root.locator('.run-bar').count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.locator('.spectrum').count(), 0);
      return screenshot;
    });
  }
  await exercise({ viewport: { width: 512, height: 384 }, deviceScaleFactor: 2, reducedMotion: 'reduce' });
  const png = await exercise({ viewport: { width: 1440, height: 900 } });
  if (proof) fs.writeFileSync(proof, png, { flag: 'wx' });
});
