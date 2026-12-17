'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(root, 'kit/registry'));
const { createRouter } = require(path.join(root, 'kit/routes'));
const routes = require(path.join(root, 'kit/routes.json'));
const hosts = require(path.join(root, 'kit/host-adapters.json'));
const files = require(path.join(root, 'pages/devices/firmware-files'));
const manifest = require(path.join(root, 'pages/devices/firmware-files.json'));
const commands = [...manifest.commands, ...hosts.commands];
const catalog = {
  pages: ['firmware', 'inventory'], handlers: commands.map(c => c.handler),
  roles: ['operator', 'viewer'], contexts: ['document', 'filePath', 'folderPath', 'savePath', 'tray'],
  capabilities: [],
};
const snapshot = { version: 1, revision: 'sample', commands, disabled: {} };

test('Firmware owns the files pane and the registry protects every consequential action', () => {
  const router = createRouter(routes, { available: ['firmware', manifest.slug], authorize: () => true });
  assert.equal(router.resolve('/work/devices/firmware?pane=files').fallback, undefined);
  const registry = createRegistry(snapshot, catalog);
  const current = { documentId: 'files', revision: 2, context: 'document', role: 'operator',
    host: 'browser', capabilities: {} };
  assert.equal(manifest.commands.length, 19);
  for (const item of manifest.commands) {
    assert.equal(item.page, 'firmware');
    const event = { documentId: 'files', revision: 2, registryRevision: 'sample', id: item.id,
      request: Object.fromEntries(Object.keys(item.requestSchema).map(k => [k, 'example'])) };
    assert.equal(registry.resolve(event, current).handler, item.id);
    assert.throws(() => registry.resolve({ ...event, revision: 1 }, current), /stale/);
    if (!item.dangerClass.includes('READ')) {
      assert.equal(item.confirmation, 'required');
      assert.ok(registry.reason(item.id, { ...current, role: 'viewer' }));
    }
  }
});

test('image ranges preserve gaps, zero and exclusive ends, refusing malformed spans', () => {
  assert.equal(files.ranges([{ start: 0, end: 1 }, { start: 16, end: 32 }]),
    '0x0 to 0x1 (1 byte) · 0x10 to 0x20 (16 bytes) (end excluded)');
  for (const bad of [null, [{ start: 4, end: 4 }], [{ start: 0, end: 16 }, { start: 15, end: 20 }],
    [{ start: 0, end: 2 ** 32 + 1 }], [{ start: '0', end: 2 }]]) {
    assert.equal(files.ranges(bad), 'Unknown');
  }
  const comparison = { target_match: false, verified: false, changed: [], issues: ['target metadata differs'] };
  assert.match(files.comparison(comparison), /differ.*unverified.*compatibility unknown/);
  assert.doesNotMatch(files.comparison(comparison), /Changed ranges/);
});

test('automatic placement, named local addresses and self-addressed images stay distinct', () => {
  assert.equal(files.placement('app', '', false), '');
  assert.equal(files.placement('raw', '0x0', true), '');
  assert.match(files.placement('raw', '', true), /Enter/);
  assert.match(files.placement('raw', '0x1000', false), /remote/);
  assert.match(files.placement('intel hex', '0x1000', true), /cannot flash/);
  for (const place of ['10', '0x123', '0x10000000000000000', '-0x1000']) {
    assert.match(files.placement('raw', place, true), /boundary/);
  }
});

test('process success alone never confirms a write or erasure', () => {
  const done = { done: true, success: true };
  for (const action of ['restore', 'flash']) {
    assert.equal(files.result(action, done).uncertain, true);
    assert.match(files.result(action, { ...done, wrote: true, verified: false }).message, /unconfirmed/);
    assert.match(files.result(action, { ...done, wrote: false }).message, /Nothing written/);
    assert.match(files.result(action, { ...done, wrote: true, verified: true }).message, /Written and verified/);
  }
  assert.equal(files.result('erase', done).uncertain, true);
  assert.match(files.result('backup', { ...done, size_detected: false }).message, /incomplete/);
  assert.match(files.result('detect', { ...done, status: 'not_cyd', firmware_changed: true }).message, /replaced/);
  assert.equal(files.result('restore', { percent: 0 }).message, '0%');
});

async function mountSample({ snapshot, catalog }) {
  const device = { id: 'board-a', port: 'USB A', label: 'Test board A', connected: true };
  const sample = {
    documentId: 'files', revision: 1, connected: true, localOnly: true, madeHere: true,
    fixture: true, role: 'operator', host: 'qtwebengine', devices: [device], currentDevice: device.id,
    registry: CCCommandRegistry.createRegistry(snapshot, catalog), session: 'Offline sample',
    page: 'Firmware', breadcrumb: 'Devices / Firmware · Files', jobs: [], recordings: 0, warnings: 0,
    safety: null,
  };
  window.calls = [];
  window.stops = 0;
  document.addEventListener('stopRequested', () => window.stops++);
  const frame = WorkspaceFrame.mount(document, { initial: sample });
  const stores = {
    '/api/backups': { backups: [{ name: 'baseline.bin', chip: 'Sample A', label: 'Before update',
      size: 65536, size_detected: false, taken: '2026-01-02', sha256: 'a1'.repeat(32) }] },
    '/api/downloads': { storage_warning: 'Recovery copy pending. Check storage.',
      downloads: [{ name: 'display.bin', release: '2.0', label: 'Display', size: 2048 }] },
    '/api/firmware-files': { files: [{ name: 'display-test.bin', kind: 'app', chip: 'Sample A',
      version: '1.2', size: 4096 }, { name: 'map.hex', kind: 'intel hex', size: 120 }] },
    '/api/firmware-files?coverage=1': { coverage: [{ name: 'Display', status: 'Verified offline' },
      { name: 'Sensor', status: 'Incomplete', reason: 'Missing file' }] },
  };
  const adapters = {
    requestStop: frame.requestStop,
    async chooseFile(kind, stamp) {
      const name = kind === 'backup' ? 'external.bin' : 'layout.uf2';
      const privatePath = 'X:/synthetic-private/' + name;
      const fakeHost = new EventTarget();
      fakeHost.ccbridge = { pick: (_, done) => done(window.cancelPick ? '' : privatePath) };
      const picker = CCHostAdapters.createAdapter(fakeHost, { ...sample, ...stamp, picker: { mode: 'file', kind } });
      const picked = await picker.choose();
      picker.destroy();
      if (picked.state !== 'selected' || picked.path !== privatePath) return picked;
      return { ...stamp, state: 'selected', name, ref: kind + '-approved', size: 1024 };
    },
    async get(url) {
      calls.push([url]);
      if (window.deny) throw { status: 403 };
      if (window.failRefresh === url) throw Error('Unavailable');
      return structuredClone(stores[url]);
    },
    async post(url, body) {
      calls.push([url, body]);
      if (url === '/api/backups/check') return { status: 'ok' };
      if (url === '/api/firmware-updates') return { firmwares: [{ firmware: 'Display',
        kept: ['2.0'], said: 'New release available', current: false }], unknown: ['other.bin'] };
      throw Error(url);
    },
    async compareBackup(request) {
      calls.push(['comparison', request]);
      return { verified: true, target_match: true, issues: [], changed: [{ start: 32, end: 36 }],
        omitted_left: [], omitted_right: [{ start: 256, end: 512 }] };
    },
    async firmwareFile(url, ref) {
      calls.push([url, ref]);
      if (window.delay) return new Promise(resolve => { window.finish = resolve; });
      return { name: 'layout.uf2', kind: 'uf2', size: 1024, sha256: 'b2'.repeat(32),
        ranges: [{ start: 0, end: 256 }, { start: 512, end: 768 }] };
    },
    async remove(url) {
      calls.push([url]);
      return { deleted: url.split('/').at(-1) };
    },
    async boardJob(url, body, channel) {
      calls.push([url, body, channel]);
      const status = url === '/api/board/cyd' ? 'cyd-detect' : url.slice(5);
      const job = { work: 'sample-' + status, port: body.port, status };
      const done = { ...job, done: true, success: true, started: true, status: 'cyd', variant: 'Sample',
        firmware_changed: true, wrote: true, verified: status !== 'restore' };
      return { ...job, events: [{ ...done, work: 'other', verified: true },
        { ...done, port: 'USB B', verified: true }, { ...job, percent: 50 }, done] };
    },
  };
  window.pane = WorkspaceRoutes.mountComponent(CCFirmwareFiles, document.getElementById('document'),
    { ...sample, ...adapters });
  await pane.ready;
  window.change = patch => {
    Object.assign(sample, patch);
    sample.revision++;
    frame.update({ ...sample });
    return pane.update({ ...sample });
  };
}

if (process.env.FIRMWARE_FILES_PROOF || process.env.FIRMWARE_FILES_HEADLESS) {
  test('offline shell exercises selections, all commands, consent, progress, access and layout', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = name => fs.readFileSync(path.join(root, name), 'utf8');
    const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
      .replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const proof = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 },
      reducedMotion: 'reduce' }, { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/tokens', 'kit/frame', 'pages/devices/firmware-files']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/host-adapters',
        'pages/devices/firmware-files']) await page.addScriptTag({ content: read(name + '.js') });
      await page.evaluate(mountSample, { snapshot, catalog });
      const panel = page.locator('.firmware-files');
      const dialog = panel.locator('dialog');
      const action = key => panel.locator('[data-action="' + key + '"]');
      const press = key => page.keyboard.press(key);
      const focused = () => page.evaluate(() => document.activeElement.textContent);
      const lastCall = () => page.evaluate(() => calls.at(-1));
      const confirm = async key => {
        await action(key).click();
        assert.equal(await focused(), 'Cancel', key);
        await press('Tab');
        assert.ok((await focused()).includes('WRITES') || /ERASES|SHARES/.test(await focused()));
        await press('Enter');
        assert.equal(await dialog.isVisible(), false);
      };
      const layout = async () => {
        assert.deepEqual(await panel.evaluate(el => [document.documentElement, document.querySelector('main'),
          el, ...el.querySelectorAll('*')].filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)
          .map(node => node.className || node.tagName)), []);
      };

      assert.equal(await panel.locator('[data-action]').count(), manifest.commands.length);
      await action('external').click();
      await action('compare').click();
      assert.deepEqual(await lastCall(), ['comparison', { name: 'baseline.bin', ref: 'backup-approved' }]);
      assert.match(await panel.innerText(), /external.bin[\s\S]*0x20 to 0x24.*compatibility unknown/);
      await action('choose').click();
      await action('inspect').click();
      assert.deepEqual(await lastCall(), ['/api/firmware-files?inspect=1', 'firmware-approved']);
      assert.match(await panel.innerText(), /0x0 to 0x100.*0x200 to 0x300.*Nothing saved/);
      assert.doesNotMatch(await panel.innerText(), /synthetic-private/);
      await action('check').click();
      await action('restore').focus();
      await press('Enter');
      assert.equal(await focused(), 'Cancel');
      assert.match(await dialog.innerText(), /Restore backup.*WRITES.*ERASES[\s\S]*USB A.*baseline.bin.*65.?536.*incomplete.*Matches/);
      assert.doesNotMatch(await dialog.innerText(), /external.bin/);
      await press('Shift+Tab');
      assert.equal(await focused(), 'STOP ALL');
      await press('Tab');
      await press('Escape');
      assert.ok(await action('restore').evaluate(el => el === document.activeElement && el.matches(':focus-visible')));
      assert.equal((await lastCall())[0], '/api/backups/check');
      await layout();
      const png = await page.screenshot();
      await page.evaluate(() => { window.cancelPick = true; });
      await action('external').click();
      await action('choose').click();
      assert.match(await panel.innerText(), /Selection cancelled/);
      assert.doesNotMatch(await panel.innerText(), /layout.uf2|external.bin|Changed ranges/);
      for (const key of ['compare', 'inspect', 'keep']) assert.ok(await action(key).isDisabled());

      await action('restore').click();
      await page.evaluate(() => change({ currentDevice: null }));
      assert.ok(await dialog.isHidden());
      assert.ok(await action('restore').isDisabled());
      await page.evaluate(() => {
        window.devices = [{ id: 'board-a', port: 'USB A', connected: true }];
        return change({ currentDevice: 'board-a', devices: [...devices, { id: 'board-b', port: 'USB A' }] });
      });
      assert.ok(await action('restore').isDisabled());
      await page.evaluate(() => change({ devices }));
      await action('erase').click();
      await press('Control+Shift+F12');
      assert.ok(await dialog.isHidden());
      assert.equal(await page.evaluate(() => stops), 1);
      assert.ok(await page.evaluate(() => calls.every(([url]) => url !== '/api/erase' && url !== '/api/restore')));
      await page.locator('#hide-results').click();
      await confirm('restore');
      assert.deepEqual(await lastCall(), ['/api/restore',
        { port: 'USB A', board: 'board-a', name: 'baseline.bin', confirm: true }, 'restore_progress']);
      assert.match(await panel.innerText(), /Uncertain write/);
      await panel.getByLabel('Backup label').fill('Lab');
      await confirm('backup');
      assert.ok(await page.evaluate(() => calls.some(([url, body]) => url === '/api/backup' && body.label === 'Lab')));
      await confirm('detect');
      assert.match(await panel.innerText(), /CYD panel Sample/);
      await confirm('erase');
      assert.match(await panel.innerText(), /Erase completed/);
      assert.deepEqual(await lastCall(), ['/api/erase', { port: 'USB A', board: 'board-a', confirm: true },
        'erase_progress']);
      for (const url of ['/api/backup', '/api/board/cyd']) {
        assert.equal(await page.evaluate(u => calls.findLast(([called]) => called === u)[1].board, url), 'board-a');
      }
      // Another board on the same port has another name. The review of the first one ends, and a
      // start names the board on the port now, which is the one this page shows.
      const erases = () => page.evaluate(() => calls.filter(([url]) => url === '/api/erase').length);
      const before = await erases();
      await action('erase').click();
      await page.evaluate(() => change({ currentDevice: 'board-c',
        devices: [{ id: 'board-c', port: 'USB A', label: 'Test board C', connected: true }] }));
      assert.ok(await dialog.isHidden());
      assert.equal(await erases(), before);
      await confirm('erase');
      assert.deepEqual(await lastCall(), ['/api/erase', { port: 'USB A', board: 'board-c', confirm: true },
        'erase_progress']);
      await panel.getByLabel('Flash address').fill('0x123');
      assert.ok(await action('flash').isDisabled());
      await panel.getByLabel('Flash address').fill('0x1000');
      await confirm('flash');
      assert.deepEqual(await lastCall(), ['/api/flash-file',
        { port: 'USB A', board: 'board-c', name: 'display-test.bin', place: '0x1000', confirm: true },
        'flash_file_progress']);
      await panel.getByLabel('Stored firmware files').selectOption('map.hex');
      assert.ok(await action('flash').isDisabled());
      await action('coverage').click();
      assert.match(await panel.innerText(), /1 of 2 definitions verified offline/);
      await confirm('updates');
      assert.match(await panel.innerText(), /New release available/);
      await page.evaluate(() => { window.cancelPick = false; });
      await action('choose').click();
      await confirm('keep');
      assert.match(await panel.innerText(), /Kept as layout.uf2/);
      for (const key of ['remove', 'delete', 'forget']) await confirm(key);
      assert.deepEqual(await page.evaluate(() => calls.map(c => c[0]).filter(url => url.endsWith('.bin') ||
        url.endsWith('.hex'))), ['/api/firmware-files/map.hex', '/api/backups/baseline.bin', '/api/downloads/display.bin']);
      assert.doesNotMatch(JSON.stringify(await page.evaluate(() => calls)), /synthetic-private/);

      for (const [width, height] of [[1024, 768], [512, 384], [360, 640]]) {
        await page.setViewportSize({ width, height });
        await page.evaluate(() => { document.body.dataset.theme = 'light'; });
        await layout();
        await action('restore').click();
        await layout();
        assert.ok(await dialog.getByText('STOP ALL').evaluate(el => {
          const box = el.getBoundingClientRect();
          return box.top >= 0 && box.bottom <= innerHeight && box.right <= innerWidth;
        }));
        await press('Escape');
      }
      await page.emulateMedia({ forcedColors: 'active' });
      await layout();
      await page.evaluate(() => { window.failRefresh = '/api/backups'; });
      await confirm('delete');
      assert.ok(await action('restore').isDisabled());
      assert.doesNotMatch(await panel.getByLabel('Completed backups').textContent(), /baseline.bin/);
      await page.evaluate(() => { window.failRefresh = null; });
      await action('backups').click();
      assert.ok(await action('restore').isEnabled());
      await action('choose').click();
      await page.evaluate(() => { window.delay = true; pane.invoke('inspect'); });
      await page.evaluate(() => change({ localOnly: false }));
      await page.evaluate(() => window.finish({ version: 'stale inspection' }));
      assert.doesNotMatch(await panel.innerText(), /stale inspection|baseline.bin/);
      assert.ok(await action('detect').isDisabled());
      await page.evaluate(() => change({ role: 'viewer', localOnly: true }));
      assert.ok(await action('restore').isHidden());
      assert.ok(await action('flash').isHidden());
      assert.doesNotMatch(await panel.innerText(), /baseline.bin|layout.uf2/);
      await page.evaluate(() => { window.deny = true; return change({ role: 'operator' }); });
      assert.match(await panel.innerText(), /Access denied/);
      assert.doesNotMatch(await panel.textContent(), /baseline.bin|layout.uf2|USB A/);
      await page.evaluate(() => pane.destroy());
      assert.equal(await panel.count(), 0);
      return png;
    });
    if (process.env.FIRMWARE_FILES_PROOF) fs.writeFileSync(process.env.FIRMWARE_FILES_PROOF, proof, { flag: 'wx' });
  });
}
