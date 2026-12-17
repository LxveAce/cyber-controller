'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const manifest = require(path.join(workspace, 'pages/capture/drive.json'));
const drive = require(path.join(workspace, 'pages/capture/drive.js'));
const classes = {
  inputs: 'READ', map: 'READ', start: 'TX WRITES', all: 'WRITES', single: 'WRITES',
  pause: 'WRITES', resume: 'TX WRITES', stop: 'STOP', stopAll: 'STOP', save: 'STOP',
  discard: 'ERASES', refresh: 'READ', browse: 'READ', upload: 'SHARES',
};
const catalog = {
  handlers: Object.keys(classes).map(k => 'drive.' + k), pages: ['drive'], contexts: ['drive'],
  roles: ['viewer', 'operator'], capabilities: ['fixture', 'local'],
};
const snapshot = { version: 1, revision: 'sample', disabled: {}, commands: manifest.commands };
const ports = ['Board A', 'Board B', 'Board C'];
const fix = { usable: true, satellites: 7, quality: '3d', age_seconds: 0 };
function sample() {
  return {
    synthetic: true, hostradio: { local: true }, gps_ports: ['GPS A'],
    devices: ports.map((port, i) => ({ port, id: 'board-' + i })),
    drive: { active: false, state: 'stopped', board_ports: ports, position: fix },
  };
}

function recording() {
  const data = sample();
  Object.assign(data.drive, {
    active: true, state: 'running', session: { id: 'recording-04', name: 'North loop', mode: 'start' },
    boards: [
      { port: ports[0], started: true, first_at: 1, silent_s: 0, wifi: 18, ble: 3, bt: 1, firsts: 17, aps: 12 },
      { port: ports[1], started: true, first_at: 1, silent_s: 24, stale: true, wifi: 9, ble: 2, bt: 0, firsts: 5, aps: 4 },
      { port: ports[2], started: false, error: 'Reader unavailable' },
    ],
    total_aps: 16, counts: { wifi: 27, ble: 5, bt: 1, aircraft: 0, mesh: 0, alerts: 1, stored: 32,
      pending: 1, rows: 33, placed: 29, unplaced: 4, ignored: 2, dropped: 0 },
    log: ['09:14:02  Recording started with three boards and shared GPS.',
      '09:14:04  Board C could not start its reader.', '09:15:11  GPS lost. Four observations have no position.'],
  });
  data.live = { dropped: 1, rows: ['Orchard', 'Marker 7', 'Workshop', 'Bench 4', 'Guest', 'Lab'].map((name, i) => ({
    seq: i, address: 'demo-' + i, session_id: 'recording-04', name, heard_at: 30 - i,
    kind: i % 2 ? 'ble' : 'wifi', band: i % 2 ? null : 2.4, channel: [1, 37, 6, 39, 11, 38][i],
    auth: i % 2 ? null : 'WPA2', rssi: -48 - i * 5, rssi_estimated: i === 1, placed: i > 1,
  })) };
  return data;
}

test('Drive route and registry restrict every action to a marked fixture and its role', () => {
  const router = createRouter(routes, { authorize: () => true, available: ['drive', 'drive-inputs'] });
  assert.equal(router.resolve('/#drive').href, '/work/capture/drive');
  assert.equal(router.resolve('/#drive-sources').href, '/work/capture/drive?pane=inputs');
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(), [...catalog.handlers].sort());
  for (const item of registry.commands) {
    const key = item.id.split('.')[1];
    const current = { role: 'operator', host: 'browser', context: 'drive', capabilities: { fixture: true, local: true } };
    assert.equal(item.handler, item.id);
    assert.equal(item.dangerClass.join(' '), classes[key]);
    assert.equal(registry.reason(item.id, current), null);
    assert.match(registry.reason(item.id, { ...current, capabilities: {} }), /synthetic/);
    assert.equal(!registry.reason(item.id, { ...current, role: 'viewer' }), ['map', 'inputs', 'save'].includes(key));
  }
});

test('a disconnected, busy or duplicate board cannot be substituted through the command line', () => {
  const data = sample();
  data.devices[0].owner = 'Console';
  data.devices[0].shared = true;
  data.devices[1].busy = true;
  data.devices[2].connected = false;
  const boards = drive.choices(data);
  assert.deepEqual(boards.map(b => b.blocked), ['', 'Busy', 'Disconnected']);
  const valid = { name: 'Loop', sources: ['boards'], ports: [ports[0]] };
  const check = (edit, preflight) => drive.validate(JSON.stringify({ ...valid, ...edit }), 'start', boards, [], preflight);
  assert.equal(check({}), '');
  assert.equal(check({}, { ok: false, reason: 'Storage unavailable' }), 'Storage unavailable');
  for (const edit of [{ sources: [] }, { sources: ['other'] }, { ports: [] }, { ports: [ports[1]] },
    { sources: ['lora'] }, { extra: true }, { ports: [ports[0], ports[0]] }]) assert.ok(check(edit));
  data.devices.push({ port: ports[0] });
  assert.match(drive.choices(data)[0].blocked, /Ambiguous/);
});

test('single and multiple boards share one GPS and a validated fixture file name', () => {
  const data = sample();
  const check = (mode, patch) => drive.validate(JSON.stringify({
    ports, baud: 115200, gps: 'GPS A', gps_baud: 9600, file: 'route.csv', ...patch,
  }), mode, drive.choices(data), data.gps_ports);
  assert.equal(check('all'), '');
  assert.ok(check('single'));
  assert.equal(check('single', { ports: [ports[0]] }), '');
  for (const patch of [{ gps: 'other' }, { gps_baud: -1 }, { baud: 0 }, { file: '../out.csv' }]) {
    assert.ok(check('all', patch));
  }
});

test('board failures, silence, missing evidence and GPS transitions stay distinct', () => {
  assert.deepEqual(recording().drive.boards.map(drive.result),
    ['Last sighting 0 s ago', 'Silent · 24 s', 'Start failed · Reader unavailable']);
  assert.equal(drive.result({}), 'Unknown');
  assert.equal(drive.result({ started: true }), 'Waiting for sightings');
  assert.match(drive.gpsText(), /unknown/);
  assert.match(drive.gpsText({ usable: false }), /No Fix/);
  assert.match(drive.gpsText({ usable: false }, true), /lost/);
  assert.match(drive.gpsText(fix, false), /recovered.*0 s/);
});

test('recent observations keep the newest reading by kind and address within one recording', () => {
  const { live } = recording();
  live.rows.push({ ...live.rows[0], heard_at: 40, name: 'Updated' },
    { ...live.rows[0], heard_at: 50, session_id: 'elsewhere' });
  assert.equal(drive.recent(live, 'recording-04', 'wifi')[0].name, 'Updated');
  assert.equal(drive.recent(live, 'recording-04', 'ble').length, 3);
  assert.equal(drive.recent(live, 'recording-04', 'all').length, 6);
  assert.deepEqual(drive.recent(live, 'missing', 'all'), []);
});

if (process.env.DRIVE_PROOF || process.env.DRIVE_HEADLESS) {
  test('offline shell handles review, keyboard, pause, GPS loss and recovery, access and layout', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
    const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 960 } },
      { html, fixtures: {}, mount() {} }, async page => {
        const module = 'pages/capture/drive';
        for (const name of ['kit/tokens', 'kit/frame', module]) await page.addStyleTag({ content: read(name + '.css') });
        for (const name of ['kit/registry', 'kit/routes', 'kit/frame', module]) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(({ catalog, snapshot, fixture, recording, stages }) => {
          const state = { documentId: 'drive', revision: 1, host: 'browser', role: 'operator', connected: true,
            session: 'Offline fixture', page: 'Drive', breadcrumb: 'Capture / Drive', devices: [], document: {} };
          WorkspaceFrame.mount(document).update(state);
          document.querySelector('.stage').hidden = true;
          document.getElementById('page-name').hidden = true;
          const nav = document.getElementById('navigation');
          for (const stage of stages) {
            const title = document.createElement('h3');
            title.textContent = stage.label;
            nav.append(title);
            if (stage.id !== 'capture') continue;
            for (const page of stage.pages) {
              const link = document.createElement('a');
              link.textContent = page.label;
              if (page.slug === 'drive') link.setAttribute('aria-current', 'page');
              nav.append(link);
            }
          }
          window.events = [];
          window.calls = [];
          window.fixture = fixture;
          window.view = WorkspaceRoutes.mountComponent(CCDrive, document.querySelector('#document'), {
            ...state, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            emit: event => events.push(event), requestStop: () => events.push('stop'),
            simulate: async event => {
              calls.push(event);
              if (window.delay) return new Promise(resolve => { window.finish = resolve; });
              const key = event.id.split('.')[1];
              const next = structuredClone(event.request.literal ? recording : window.fixture);
              const drive = next.drive;
              if (event.request.literal) drive.session.mode = key;
              if (key === 'pause') drive.state = 'paused';
              if (key === 'resume') drive.state = 'running';
              if (['stop', 'stopAll', 'save', 'discard'].includes(key)) {
                drive.active = false;
                drive.state = drive.session.state = key === 'discard' ? 'discarded' : 'stopped';
                drive.session.parts = [{ filename: 'loop.csv', state: 'complete', rows: 29, bytes: 4096 }];
              }
              window.fixture = next;
              return { ok: true, fixture: next, message: key === 'upload' ? 'Upload simulated.' : '' };
            },
          });
        }, { catalog, snapshot, fixture: sample(), recording: recording(), stages: routes.stages });
        const root = page.locator('#document');
        const button = name => root.getByRole('button', { name, exact: true });
        const field = name => ['Show', 'Recording mode', 'ESP32 (Marauder)', 'GPS (NMEA)'].includes(name)
          ? root.getByRole('combobox', { name, exact: true }) : root.getByLabel(name, { exact: true });
        const dialog = root.getByRole('dialog');
        const press = key => page.keyboard.press(key);
        const update = (revision, fixture, extra = {}) => page.evaluate(data => {
          window.fixture = data.fixture;
          view.update(data);
        }, { documentId: 'drive', revision, fixture, ...extra });
        const fits = async () => assert.deepEqual(await root.evaluate(el =>
          [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')]
            .filter(n => n.clientWidth && n.scrollWidth > n.clientWidth)
            .map(n => n.className || n.tagName)), []);
        const approve = async name => {
          await button(name).click();
          assert.ok(await dialog.getByText('Cancel').evaluate(el => el === document.activeElement));
          await dialog.getByRole('button', { name, exact: true }).click();
        };
        const start = 'Start drive · TX · WRITES';
        const pause = 'Pause · WRITES';
        assert.ok(await button(start).isDisabled());
        await field('Session name').fill('North loop');
        await press('Tab');
        assert.ok(await field('Host radio').evaluate(el => el.matches(':focus-visible')));
        await press('Tab');
        await press('Space');
        for (const port of ports) await field(port).check();
        await press('F5');
        assert.equal(await dialog.count(), 1);
        await press('Escape');
        assert.equal(await page.evaluate(() => calls.length), 0);
        await field('Command').focus();
        await press('Control+Enter');
        await dialog.getByRole('button', { name: 'STOP ALL' }).click();
        assert.equal(await page.evaluate(() => events.at(-1)), 'stop');
        await approve(start);
        assert.deepEqual(await page.evaluate(() => JSON.parse(calls[0].request.literal).ports), ports);
        await approve(pause);
        assert.match(await root.innerText(), /Paused/);
        const loss = recording();
        loss.drive.state = 'paused';
        loss.drive.position = { usable: false, reason: 'stale', age_seconds: 32 };
        await update(2, loss);
        assert.match(await root.innerText(), /GPS lost/);
        assert.ok(await button('Resume · TX · WRITES').isVisible());
        await field('Show').selectOption('ble');
        assert.doesNotMatch(await root.innerText(), /Orchard/);
        await field('Show').selectOption('all');
        await fits();
        await button('Inputs').focus();
        await page.evaluate(() => { document.querySelector('main').scrollTop = 0; });
        const png = await page.screenshot();
        for (const width of [980, 640, 390]) {
          await page.setViewportSize({ width, height: 800 });
          await fits();
        }
        const restored = recording();
        restored.drive.state = 'paused';
        restored.drive.log.push('09:15:30  GPS recovered.');
        await update(3, restored);
        assert.match(await root.getByRole('heading', { name: 'Live status' }).locator('..').innerText(), /GPS recovered/);
        assert.match(await root.innerText(), /Paused/);
        await approve('Resume · TX · WRITES');
        assert.match(await root.innerText(), /Recording.*North loop/);
        await button('View on map').click();
        assert.equal(await page.evaluate(() => events.at(-1).record), 'recording-04');
        await button('Discard… · ERASES').click();
        await update(4, recording());
        assert.equal(await dialog.count(), 0);
        await button('Stop and save').focus();
        await press('Shift+F5');
        assert.match(await root.innerText(), /Kept parts/);
        await fits();
        await approve('Upload · SHARES');
        assert.match(await root.innerText(), /Upload simulated/);
        await field('Recording mode').selectOption('single');
        await field('ESP32 (Marauder)').selectOption('Board A');
        await field('GPS (NMEA)').selectOption('GPS A');
        await button('Browse…').click();
        await field('CSV path').fill('test.csv');
        await dialog.getByText('Select', { exact: true }).click();
        assert.equal(await field('Output CSV').inputValue(), 'test.csv');
        await fits();
        await approve('Start wardrive · WRITES');
        await button('Stop').click();
        await field('Recording mode').selectOption('all');
        await field('Board A').check();
        await field('Board B').check();
        await approve('Start all · WRITES');
        await button('Stop all').click();
        await page.evaluate(() => { window.delay = true; });
        await button('Refresh ports').click();
        await update(5, recording(), { role: 'viewer' });
        await page.evaluate(data => finish({ ok: true, fixture: data }), sample());
        await update(4, sample());
        assert.doesNotMatch(await root.innerText(), /Board A|Stop and save|loop.csv/);
        await update(6, recording(), { role: 'operator', status: 'stale' });
        assert.ok(await button(pause).isDisabled());
        await update(7, recording(), { denied: true });
        assert.match(await root.innerText(), /Access denied/);
        await update(8, { ...recording(), synthetic: false }, { denied: false, status: 'ready' });
        assert.doesNotMatch(await root.innerText(), /North loop/);
        await page.evaluate(() => view.destroy());
        assert.equal(await root.innerText(), '');
        return png;
      });
    if (process.env.DRIVE_PROOF) fs.writeFileSync(process.env.DRIVE_PROOF, proof, { flag: 'wx' });
  });
}
