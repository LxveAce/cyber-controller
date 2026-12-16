'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/devices/receivers.json'));
const receivers = require(path.join(workspace, 'pages/devices/receivers.js'));

const catalog = {
  pages: ['receivers'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: [],
  handlers: ['refresh', 'stop', 'save', 'clear', 'samples', 'check', 'measure', 'apply', 'reset']
    .map(action => 'receivers.' + action),
};
const snapshot = { version: manifest.version, commands: manifest.commands, disabled: {}, revision: 'demo' };

function sample() {
  return {
    synthetic: true,
    sdr: {
      state: { local: true, available: true, active: 1, owners: { a: null, b: 'job7' },
        operations: [{ id: 'job7', receiver_id: 'b', kind: 'spectrum' }] },
      receivers: { rows: [
        { id: 'a', kind: 'rtlsdr', product: 'RTL-SDR', label: 'Bench A', index: 0, tuner: 'R820T',
          serial: 'DEMO01', ppm_applied: -2, ppm_pending: 3,
          measurement: { ok: true, detail: 'Stable clock measurement.', ppm_pending: 3 },
          last_check: { ok: true, sample_loss: 0, detail: 'Samples received.' } },
        { id: 'b', kind: 'hackrf', product: 'HackRF', label: 'Bench B', serial: 'DEMO02' },
      ] },
      programs: { local: true, rows: [
        { name: 'rtl_test', available: true, version: '2.0', path: 'C:/Demo/rtl_test.exe' },
        { name: 'hackrf_info', available: false, path: '' },
      ] },
    },
    hostradio: { available: true, wifi: { available: true, adapters_checked: true },
      adapters: [{ interface: 'Wi-Fi A' }],
      capabilities: [{ interface: 'Wi-Fi A', available: false, reason: 'Driver missing' }],
      ble: { available: false, reason: 'No adapter' } },
    radioInputs: [{ receiver_id: 'b', source: 'host/reader7', consumers: ['Spectrum', 'Recording 04'],
      power: { mw: 420, age_s: 91, stale: true } }],
    loadTrace: [{ source: 'host/reader7', start_ms: 1000, end_ms: 2000,
      cpu_percent: 21, queue_depth: 2, storage_percent: null, reader_loss: 0, counter_reset: false }],
  };
}

test('radio routes to Receivers with classified, role-bound commands', () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  assert.equal(router.resolve('/#radio').href, '/work/devices/receivers');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), [...catalog.handlers].sort());
  for (const command of registry.commands) {
    const viewer = { role: 'viewer', host: 'browser', context: 'document', capabilities: {} };
    assert.equal(!registry.reason(command.id, viewer), command.id === 'receivers.refresh');
    const action = command.id.split('.')[1];
    const write = ['save', 'clear', 'apply', 'reset'].includes(action);
    assert.deepEqual(command.dangerClass, [write ? 'WRITES' : action === 'stop' ? 'STOP' : 'READ']);
    assert.equal(command.confirmation, write ? 'required' : 'none');
  }
});

test('a shared reader uses its own loss window and blocks a second check', () => {
  const data = sample();
  data.loadTrace.unshift({ source: 'another', reader_loss: 5 });
  const [a, b] = receivers.inventory(data);
  assert.equal(a.reader, undefined);
  assert.equal(b.load.reader_loss, 0);
  assert.equal(b.operation.id, 'job7');
  assert.match(b.busy, /Shared reader/);
  data.sdr.state.operations = [];
  data.sdr.state.owners.b = null;
  assert.match(receivers.inventory(data)[1].busy, /Shared reader/);
  data.sdr.receivers.rows.push(a);
  assert.throws(() => receivers.inventory(data), /receiver/i);
});

test('power requires explicit freshness and preserves measured zero', () => {
  assert.equal(receivers.powerText(), 'Unknown');
  assert.equal(receivers.powerText({ mw: 9 }), 'Unknown');
  assert.equal(receivers.powerText({ stale: false, mw: 0, age_s: 0 }), '0 mW · 0 s ago');
  assert.match(receivers.powerText(sample().radioInputs[0].power), /Stale.*91 s/);
});

test('adapter support is scoped to the named interface', () => {
  const radio = sample().hostradio;
  assert.match(receivers.adapterStatus(radio, 'Wi-Fi A'), /Unavailable.*Driver missing/);
  assert.equal(receivers.adapterStatus(radio, 'Wi-Fi B'), 'Unknown');
  radio.wifi.available = false;
  radio.capabilities[0].available = true;
  assert.match(receivers.adapterStatus(radio, 'Wi-Fi A'), /Unavailable/);
});

const headless = process.env.RECEIVERS_PROOF || process.env.RECEIVERS_HEADLESS;
if (headless) test('offline shell handles keyboard, roles, revisions and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'pages/devices/receivers']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'pages/devices/receivers']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(({ snapshot, catalog, fixture }) => {
        const initial = { documentId: 'rx', revision: 1, role: 'operator', host: 'browser',
          connected: true, session: 'Offline fixture', page: 'Receivers', breadcrumb: 'Devices / Receivers',
          devices: fixture.sdr.receivers.rows, document: { shown: 2, total: 2, selected: 0 } };
        WorkspaceFrame.mount(document).update(initial);
        window.calls = [];
        window.approved = false;
        window.view = WorkspaceRoutes.mountComponent(CCReceivers, document.querySelector('#document'), {
          ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog), fixture,
          confirm: async () => window.approved,
          simulate: async event => {
            calls.push(event);
            if (event.id === 'receivers.stop') return { id: event.request.job_id, state: 'stopping' };
            if (window.delay) return new Promise(resolve => { window.finish = resolve; });
            if (event.id === 'receivers.refresh') return { fixture };
            if (event.request.name) {
              const program = fixture.sdr.programs.rows.find(p => p.name === event.request.name);
              program.path = event.request.path;
              return { name: program.name, run_only: true, fixture };
            }
            if ('ppm' in event.request) {
              const row = fixture.sdr.receivers.rows.find(r => r.id === event.request.receiver_id);
              row.ppm_applied = event.request.ppm;
              row.ppm_pending = null;
              return { ppm_applied: row.ppm_applied, fixture };
            }
            return { ok: false, detail: 'No response.' };
          },
        });
      }, { snapshot, catalog, fixture: sample() });

      const root = page.locator('#document');
      const button = name => root.getByRole('button', { name, exact: true });
      const calls = () => page.evaluate(() => calls);
      const change = (revision, fixture, extra = {}) => page.evaluate(args => view.update(args),
        { documentId: 'rx', revision, fixture, ...extra });
      const fits = async () => assert.deepEqual(await root.evaluate(el => {
        const all = [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')];
        return all.filter(n => n.clientWidth && n.scrollWidth > n.clientWidth)
          .map(n => n.className || n.tagName);
      }), []);
      const text = await root.innerText();
      for (const word of ['Synthetic', 'Shared reader', 'Recording 04', 'Stale', '91 s', 'Driver missing',
        'Unavailable', 'Reader loss', 'Sample loss 0', 'Pending 3 ppm', 'PortaPack', 'LoRa']) {
        assert.ok(text.includes(word), word);
      }
      assert.ok(await button('Check receiver').isDisabled());
      await button('Refresh').focus();
      await page.keyboard.press('Enter');
      assert.equal((await calls())[0].id, 'receivers.refresh');
      await button('Refresh').focus();
      await page.keyboard.press('Tab');
      assert.ok(await button('Check samples').evaluate(el => el.matches(':focus-visible')));
      await fits();
      const png = await page.screenshot();
      await page.keyboard.press('Space');
      assert.match(await root.innerText(), /No response/);
      await button('Measure clock').click();
      await button('Apply 3 ppm · WRITES').click();
      assert.match(await root.innerText(), /Cancelled/);
      assert.equal((await calls()).length, 3);
      await page.evaluate(() => { window.approved = true; });
      await button('Apply 3 ppm · WRITES').click();
      assert.match(await root.innerText(), /Applied 3 ppm · Pending none/);
      await button('Reset to 0 ppm · WRITES').click();
      assert.match(await root.innerText(), /Applied 0 ppm · Pending none/);
      assert.deepEqual((await calls()).slice(-2).map(e => e.request.ppm), [3, 0]);
      await button('Stop').click();
      assert.equal((await calls()).at(-1).request.job_id, 'job7');
      assert.match(await root.innerText(), /Stopping/);
      await root.getByLabel('rtl_test path').fill(' C:/Sample/rtl_test.exe ');
      await button('Save · WRITES').first().click();
      assert.deepEqual((await calls()).at(-1).request, { name: 'rtl_test', path: 'C:/Sample/rtl_test.exe' });
      assert.match(await root.innerText(), /until the app closes/);
      assert.ok((await root.innerText()).includes('C:/Sample/rtl_test.exe'));
      await button('Clear · WRITES').first().click();
      assert.equal((await calls()).at(-1).request.path, '');
      assert.ok(await button('Clear · WRITES').first().isDisabled());
      const data = sample();
      data.sdr.receivers.rows[0].label = '<b>' + 'long'.repeat(30);
      data.sdr.receivers.rows[0].ppm_pending = 0;
      data.sdr.receivers.rows[0].measurement.ppm_pending = 0;
      await change(2, data);
      assert.equal(await root.locator('b').count(), 0);
      assert.equal(await button('Apply 0 ppm · WRITES').count(), 1);
      for (const width of [1024, 640, 480]) {
        await page.setViewportSize({ width, height: 600 });
        await fits();
      }
      await page.evaluate(() => { window.delay = true; });
      await button('Measure clock').click();
      await button('Stop').click();
      await page.evaluate(() => finish({ ok: true, detail: 'Superseded' }));
      assert.match(await root.innerText(), /Stopping/);
      await button('Measure clock').click();
      await change(3, sample(), { role: 'viewer' });
      await page.evaluate(() => finish({ ok: true, detail: 'Late response' }));
      await change(2, sample(), { role: 'operator' });
      assert.doesNotMatch(await root.innerText(), /Late response|Demo\/rtl_test|DEMO01/);
      assert.equal(await root.locator('input').count(), 0);
      const remote = sample();
      remote.sdr.state.local = false;
      await change(4, remote, { role: 'operator' });
      assert.ok(await button('Check samples').isDisabled());
      assert.doesNotMatch(await root.innerText(), /Demo\/rtl_test/);
      await change(5, { ...sample(), synthetic: false });
      assert.doesNotMatch(await root.innerText(), /Bench A/);
      await change(6, sample(), { denied: true });
      assert.doesNotMatch(await root.innerText(), /Bench A|DEMO01|Demo\/rtl_test/);
      assert.match(await root.innerText(), /denied/i);
      const empty = sample();
      empty.sdr.receivers.rows = [];
      await change(7, empty, { denied: false });
      assert.match(await root.innerText(), /No receivers detected/);
      await change(8, sample(), { connected: false });
      assert.match(await root.innerText(), /Stale.*Reconnect/);
      assert.ok(await button('Stop').isDisabled());
      await page.evaluate(() => view.destroy());
      assert.equal(await root.locator('.receivers').count(), 0);
      return png;
    });
  if (process.env.RECEIVERS_PROOF) fs.writeFileSync(process.env.RECEIVERS_PROOF, proof, { flag: 'wx' });
});
