'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/capture/drive-inputs.json'));
const inputs = require(path.join(workspace, 'pages/capture/drive-inputs.js'));

const risks = {
  drive: 'READ', map: 'READ', refresh: 'READ', preferences: 'WRITES', adapters: 'READ',
  sweep: 'TX', bluetoothStart: 'TX', bluetoothStop: 'STOP', deepStart: 'READ',
  deepStop: 'STOP', savePath: 'WRITES', clearPath: 'WRITES',
};
const catalog = {
  pages: ['drive'], contexts: ['document'], roles: ['operator', 'viewer'], capabilities: ['fixture', 'local'],
  handlers: Object.keys(risks).map(key => 'drive-inputs.' + key),
};
const snapshot = { version: 1, commands: manifest.commands, revision: 'demo', disabled: {} };

function sample() {
  return {
    synthetic: true,
    drive: {
      active: false, state: 'stopped', board_ports: ['Demo A', 'Demo B', 'Demo C'],
      position: { usable: true, source: 'gpsd', satellites: 6, age_seconds: 0 },
    },
    devices: [
      { id: 'a', port: 'Demo A', firmware: 'Sample 1', owners: ['Console', 'Survey'], shared: true },
      { id: 'b', port: 'Demo B', firmware: 'Sample 2' },
      { id: 'c', port: 'Demo C', owner: 'Listen', busy: true },
      { id: 'd', port: 'Demo D', connected: false },
    ],
    hardware: {
      boards: { ok: true }, scanners: { available: false, reason: 'No link' },
      sdr: { available: true }, receiver_owner: { jobs: [{ id: 'audio' }], owner: 'Listen' },
      listen: { running: true }, aircraft: { state: 'off' },
    },
    prefs: {
      drive: { row_policy: 'representative', part_rows: 5000, ignore: ['Demo name'] },
      gps: { source: 'gpsd', gpsd_host: 'localhost', gpsd_port: 2947, baud: 9600 },
    },
    hostradio: {
      local: true, wifi: { available: true, adapters_checked: true },
      adapters: [{ interface: 'Radio A', band_label: 'Dual band', connected: true },
        { interface: 'Radio B', band_label: 'Unknown' }],
      capabilities: [{ interface: 'Radio A', available: false, reason: 'In use' },
        { interface: 'Radio B', available: true }],
      ble: { running: false, available: true, observations: 0 },
      deepscan: { available: true, running: false }, tshark_configured: false,
    },
  };
}

function recording() {
  const data = sample();
  data.drive = {
    active: true, state: 'running', session: { id: 'demo', name: 'Recording 04' },
    position: { usable: false, reason: 'stale', age_seconds: 32, source: 'gpsd' },
    counts: { placed: 26, unplaced: 4 },
    boards: [
      { port: 'Demo A', started: true, first_at: 100, silent_s: 0, wifi: 20, ble: 0, firsts: 16 },
      { port: 'Demo B', started: true, first_at: 100, stale: true, silent_s: 24, wifi: 8, ble: 2, firsts: 5 },
      { port: 'Demo C', started: false, wifi: 0, ble: 0, firsts: 0 },
    ],
  };
  return data;
}

test('Sources belongs to Drive and every action resolves under its assigned class and role', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['drive', manifest.slug] });
  assert.equal(router.resolve('/#drive-sources').href, '/work/capture/drive?pane=inputs');
  assert.equal(manifest.page, 'drive');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), [...catalog.handlers].sort());
  for (const command of registry.commands) {
    const action = command.id.split('.')[1];
    assert.equal(command.handler, command.id);
    assert.deepEqual(command.dangerClass, [risks[action]]);
    const current = { role: 'viewer', context: 'document', host: 'browser',
      capabilities: { fixture: true, local: true } };
    assert.equal(!registry.reason(command.id, current), ['drive', 'map'].includes(action));
    assert.equal(registry.reason(command.id, { ...current, role: 'operator' }), null);
    if (!['drive', 'map'].includes(action)) {
      assert.match(registry.reason(command.id, { ...current, role: 'operator', capabilities: {} }), /fixture/);
    }
  }
});

test('shared readers stay distinct from busy, missing and ambiguous devices', () => {
  const data = sample();
  const rows = inputs.boardRows(data);
  assert.deepEqual(rows.map(r => r.eligible), [true, true, false, false]);
  assert.match(rows[0].status, /Shared.*Console.*Survey/);
  assert.match(rows[2].status, /Busy.*Listen/);
  assert.match(rows[3].status, /Disconnected/);
  data.devices.push({ id: 'another', port: 'Demo A' });
  assert.throws(() => inputs.boardRows(data), /Duplicate/);
});

test('one recording keeps individual evidence on location loss and does not invent counts', () => {
  const data = recording();
  const rows = inputs.boardRows(data);
  assert.deepEqual(rows.map(r => r.port), ['Demo A', 'Demo B', 'Demo C']);
  assert.match(rows[0].result, /Last sighting 0 s ago.*BLE 0/);
  assert.match(rows[1].result, /Silent for 24 s/);
  assert.match(rows[2].result, /Start failed/);
  assert.ok(rows.every(r => !r.eligible));
  data.drive.boards.push({ port: 'Demo E', started: true, first_at: null });
  assert.match(inputs.boardRows(data).at(-1).result, /Waiting for sightings.*Wi-Fi Unknown/);
  assert.match(inputs.locationText(data.drive.position), /Location lost.*stale.*32 s/);
  assert.match(inputs.locationText({}), /Unknown/);
  assert.match(inputs.locationText(sample().drive.position), /Usable.*6 satellites.*0 s/);
});

test('preference drafts preserve drive fields and validate before review', () => {
  const fields = { row_policy: 'full', part_rows: '1', ignore: ' a \n\n b', source: 'nmea',
    port: 'Demo GPS', baud: '9600', gpsd_host: 'localhost', gpsd_port: '2947' };
  const draft = inputs.preferences(fields);
  assert.equal(draft.source, 'nmea:Demo GPS');
  assert.equal(draft.ignore, 'a\nb');
  assert.equal(draft.part_rows, 1);
  for (const invalid of [{ port: '' }, { part_rows: '0' }, { baud: '-1' },
    { gpsd_port: '65536' }, { ignore: 'a'.repeat(65) }]) {
    assert.throws(() => inputs.preferences({ ...fields, ...invalid }));
  }
});

if (process.env.DRIVE_INPUTS_PROOF || process.env.DRIVE_INPUTS_HEADLESS) {
  test('offline shell exercises keyboard, consent, ownership, stale replies and overflow', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
    const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
      .replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } },
      { html, fixtures: {}, mount() {} }, async page => {
        const pane = 'pages/capture/drive-inputs';
        for (const name of ['kit/tokens', 'kit/frame', pane]) {
          await page.addStyleTag({ content: read(name + '.css') });
        }
        for (const name of ['kit/registry', 'kit/routes', 'kit/frame', pane]) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(({ catalog, snapshot, fixture }) => {
          const start = { documentId: 'inputs', revision: 1, host: 'browser', role: 'operator',
            connected: true, session: 'Offline fixture', page: 'Drive', breadcrumb: 'Capture / Drive / Inputs',
            devices: [], document: {} };
          WorkspaceFrame.mount(document).update(start);
          window.events = [];
          window.calls = [];
          window.view = WorkspaceRoutes.mountComponent(CCDriveInputs, document.querySelector('#document'), {
            ...start, registry: CCCommandRegistry.createRegistry(snapshot, catalog), fixture,
            emit: event => events.push(event), requestStop: () => events.push('stop'),
            simulate: async event => {
              calls.push(event);
              if (window.delay) return new Promise(resolve => { window.finish = resolve; });
              if (window.fail) return { ok: false };
              const radio = fixture.hostradio;
              if (event.id.endsWith('preferences')) fixture.prefs.drive.part_rows = event.request.part_rows;
              if (event.id.endsWith('bluetoothStart')) radio.ble.running = true;
              if (event.id.endsWith('bluetoothStop')) radio.ble.running = false;
              if (event.id.endsWith('deepStart')) radio.deepscan.running = true;
              if (event.id.endsWith('deepStop')) radio.deepscan.running = false;
              if (event.id.endsWith('savePath')) radio.tshark_configured = true;
              if (event.id.endsWith('clearPath')) radio.tshark_configured = false;
              return { fixture, ok: true };
            },
          });
        }, { catalog, snapshot, fixture: sample() });
        const root = page.locator('#document');
        const button = name => root.getByRole('button', { name, exact: true });
        const field = name => root.getByLabel(name, { exact: true });
        const key = k => page.keyboard.press(k);
        const update = (revision, fixture, extra = {}) => page.evaluate(data => view.update(data),
          { documentId: 'inputs', revision, fixture, ...extra });
        const fits = async () => assert.deepEqual(await root.evaluate(el =>
          [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')]
            .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth)
            .map(n => n.className || n.tagName)), []);
        const approve = async name => {
          await button(name).click();
          const dialog = root.getByRole('dialog');
          assert.ok(await dialog.getByText('Cancel').evaluate(el => el === document.activeElement));
          await dialog.getByRole('button', { name }).click();
        };
        assert.match(await root.innerText(), /Synthetic fixture/);
        await button('Refresh').focus();
        await key('Tab');
        assert.ok(await field('Demo A').evaluate(el => el.matches(':focus-visible')));
        await key('Space');
        await key('Tab');
        await key('Space');
        assert.deepEqual(await page.evaluate(() => events.at(-1).ports), ['Demo A', 'Demo B']);
        assert.ok(await field('Demo C').isDisabled());
        await button('Refresh').click();
        assert.ok(await field('Demo B').isChecked());
        const changed = sample();
        changed.devices[1].owner = 'Other recording';
        await update(2, changed);
        assert.ok(await field('Demo A').isChecked());
        assert.ok(!await field('Demo B').isChecked());
        assert.deepEqual(await page.evaluate(() => events.at(-1).ports), ['Demo A']);
        await update(3, sample());
        assert.ok(!await field('Demo B').isChecked());
        await field('Rows per part').fill('27');
        await button('Save preferences · WRITES').click();
        await key('Escape');
        assert.ok(await button('Save preferences · WRITES').evaluate(el => el === document.activeElement));
        assert.equal(await page.evaluate(() => calls.length), 1);
        await approve('Save preferences · WRITES');
        assert.equal(await page.evaluate(() => calls.at(-1).request.part_rows), 27);
        assert.equal(await field('Rows per part').inputValue(), '27');
        await field('Wi-Fi adapter').selectOption('Radio A');
        await button('Sweep now · TX').click();
        await root.getByRole('dialog').getByText('STOP ALL').click();
        assert.equal(await page.evaluate(() => events.at(-1)), 'stop');
        assert.equal(await page.evaluate(() => calls.length), 2);
        await approve('Start Bluetooth · TX');
        await button('Stop Bluetooth').click();
        await field('Adapter').selectOption('Radio A');
        assert.ok(await button('Start deep scan').isDisabled());
        await field('Adapter').selectOption('Radio B');
        await button('Start deep scan').click();
        await button('Stop deep scan').click();
        await field('tshark').fill('Demo path');
        await approve('Save path · WRITES');
        await approve('Clear path · WRITES');
        assert.equal(await page.evaluate(() => calls.length), 8);
        await page.evaluate(() => { window.delay = true; });
        await button('Refresh adapters').click();
        await update(4, recording());
        await page.evaluate(fixture => finish({ fixture, ok: true }), sample());
        await update(3, sample());
        const text = await root.innerText();
        for (const word of ['Recording 04', 'Location lost', 'Silent for 24 s', 'Start failed',
          'Shared', 'Console', 'Survey', 'Receiver use', 'Unplaced 4', 'owner-authorized']) {
          assert.ok(text.includes(word), word);
        }
        await button('Drive').focus();
        await page.evaluate(() => { document.querySelector('main').scrollTop = 0; });
        await fits();
        const proof = await page.screenshot();
        for (const width of [980, 640, 390]) {
          await page.setViewportSize({ width, height: 800 });
          await fits();
        }
        const restored = recording();
        restored.drive.position = sample().drive.position;
        await update(5, restored);
        assert.doesNotMatch(await root.innerText(), /Location lost/);
        assert.match(await root.innerText(), /Usable/);
        const remote = sample();
        remote.hostradio.local = false;
        await update(6, remote);
        assert.doesNotMatch(await root.innerText(), /Demo A|Radio A|Save path/);
        await field('gpsd host').fill('example.invalid');
        await button('Save preferences · WRITES').click();
        assert.match(await root.innerText(), /Set a network GPS service at this computer/);
        await update(7, sample(), { role: 'viewer' });
        assert.equal(await root.locator('input, select, textarea').count(), 0);
        await update(8, { ...sample(), synthetic: false }, { role: 'operator' });
        assert.doesNotMatch(await root.innerText(), /Demo A/);
        await update(9, sample(), { denied: true });
        assert.match(await root.innerText(), /Access denied/);
        await update(10, sample(), { denied: false, status: 'stale' });
        assert.ok(await field('Demo A').isDisabled());
        assert.ok(await button('Refresh adapters').isDisabled());
        await update(11, sample(), { status: 'ready' });
        await button('Save preferences · WRITES').click();
        await page.evaluate(() => document.dispatchEvent(new CustomEvent('cancelConfirmation')));
        assert.equal(await root.getByRole('dialog').count(), 0);
        await page.evaluate(() => { window.delay = false; window.fail = true; });
        await button('Refresh').click();
        assert.match(await root.innerText(), /Fixture request failed/);
        await button('Map').click();
        assert.deepEqual(await page.evaluate(() => events.at(-1)),
          { type: 'navigate', page: 'map', documentId: 'inputs', revision: 11 });
        await page.evaluate(() => view.destroy());
        assert.equal(await root.innerText(), '');
        return proof;
      });
    if (process.env.DRIVE_INPUTS_PROOF) fs.writeFileSync(process.env.DRIVE_INPUTS_PROOF, png, { flag: 'wx' });
  });
}
