'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const images = require(path.join(workspace, 'pages/devices/os-images.js'));
const manifest = require(path.join(workspace, 'pages/devices/os-images.json'));
const drive = {
  device: 'Disk 4', name: 'Card Reader', identity: 'MEDIA-A17', medium_id: 'sample-a',
  bus: 'USB', size: 32000000000, removable: true, system: false, boot: false, fixed: false,
  labels_known: true, labels: ['FIELD', 'BOOT'], selection: 'sample-selection'
};
const file = { image: 'alpine-sample.iso', version: '3.20', size: 892000000,
  digest: '7f2bc846c5d84832a86dfc71c22a640b4f623bdc182ae04cab15677636629eec', verification: 'sha256' };
const report = { device: drive.device, identity: drive.identity, image: file.image };
const fixture = {
  synthetic: true, drives: [drive],
  images: [{ id: 'alpine', name: 'Alpine Linux', category: 'Linux',
    description: 'Lightweight installation image for x86-64 computers.',
    resolved: file, pinned: { ...file, verification: 'signature' },
    local: { ...file, path: '/samples/alpine.iso', verification: 'unverified' } }],
  releases: { pwnagotchi: [{ image: 'sample.img', size: 2700000000 }] },
  osProgress: [
    { ...report, work: 'stale', terminal: true, verified: true },
    { ...report, phase: 'read-back', percent: 75 },
    { ...report, terminal: true, phase: 'success', exit: 0 }
  ],
  sdProgress: [{ ...report, image: 'sample.img', done: true, verified: true }]
};

test('registry gates writes, desktop file review, local access and stale requests', () => {
  const registry = images.createRegistry(manifest);
  const current = { role: 'operator', host: 'browser', context: 'document', documentId: 'desk',
    revision: 1, capabilities: { fixture: true, local: true } };
  assert.equal(registry.commands.length, 11);
  for (const item of registry.commands) {
    assert.ok(registry.reason(item.id, { ...current, capabilities: { local: true } }));
    assert.ok(registry.reason(item.id, { ...current, capabilities: { fixture: true } }));
    assert.equal(registry.reason(item.id, { ...current, host: 'webview' }), null);
    assert.equal(Boolean(registry.reason(item.id, current)), item.id === 'os-images.browse');
  }
  for (const id of ['os-images.write', 'os-images.sd-write']) {
    const item = registry.commands.find(c => c.id === id);
    assert.equal(item.confirmation, 'required');
    assert.deepEqual(item.dangerClass, ['WRITES', 'ERASES']);
    assert.ok(registry.reason(id, { ...current, role: 'viewer' }));
    const event = { id, registryRevision: registry.revision, documentId: 'desk', revision: 1,
      request: Object.fromEntries(Object.keys(item.requestSchema).map(key => [key, 'sample'])) };
    assert.equal(registry.resolve(event, current), item);
    assert.throws(() => registry.resolve({ ...event, revision: 2 }, current), /stale/);
    assert.throws(() => registry.resolve({ ...event, request: {} }, current), /request/);
  }
  assert.deepEqual(registry.commands.find(c => c.id === 'os-images.sd-stop').dangerClass, ['STOP']);
  const unsafe = structuredClone(manifest);
  const write = unsafe.commands.find(c => c.id === 'os-images.write');
  write.dangerClass = ['READ'];
  write.confirmation = 'none';
  assert.throws(() => images.createRegistry(unsafe), /erasure/);
});

test('the address alone cannot identify a removable disk', () => {
  assert.equal(images.diskReason(drive, [drive], true), '');
  assert.match(images.diskReason(drive, []), /absent/);
  for (const change of [{ identity: 'replacement' }, { device: 'Disk 5' }, { labels: [] },
    { medium_id: 'other' }, { system: true }, { size: drive.size - 1 }, { labels_known: false }]) {
    const other = { ...drive, ...change };
    assert.ok(images.diskReason(drive, [other], true));
    assert.ok(images.diskReason(drive, [drive, other], true));
  }
  for (const change of [{ size: 0 }, { size: 256 * 2 ** 30 }, { identity: '' }, { boot: true },
    { removable: false }, { fixed: true }, { system: undefined }, { labels_known: false }]) {
    const invalid = { ...drive, ...change };
    assert.ok(images.diskReason(invalid, [invalid], true));
  }
  const external = { ...drive, fixed: true, removable: false };
  assert.equal(images.diskReason(external, [external], false), '');
  assert.ok(images.diskReason({ ...drive, selection: null }, [drive], false));
});

test('exit, progress, stop requests and incomplete reports never establish readback', () => {
  for (const event of [{}, { verified: true }, { terminal: true, phase: 'success', exit: 0 },
    { done: true, verified: true, may_be_incomplete: true }, { phase: 'stopping', percent: 100 },
    { phase: 'failed', verified: true, done: true }, { done: true, verified: 'true' }]) {
    assert.match(images.resultFor(event).message, /Uncertain write/);
  }
  assert.equal(images.resultFor({ done: true, verified: true }).state, 'completed');
  assert.equal(images.resultFor({ phase: 'failure', terminal: true }).state, 'failed');
});

test('offline shell, keyboard review, identity changes and readback', async t => {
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
      for (const name of ['kit/frame', 'kit/tokens', 'pages/devices/os-images']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/run-bar', 'kit/frame', 'pages/devices/os-images']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(({ fixture, manifest }) => {
        const initial = { documentId: 'desk', revision: 1, page: 'OS images', breadcrumb: 'Devices / OS images',
          session: 'Offline sample', host: 'browser', connected: false, devices: [] };
        const frame = WorkspaceFrame.mount(document, { initial,
          fetch: async () => ({ status: 503, json: async () => ({ error: 'Offline fixture' }) }) });
        const context = { ...initial, role: 'operator', capabilities: { local: true }, fixture,
          registry: CCOsImages.createRegistry(manifest), requestStop: frame.requestStop };
        window.mountPage = () => {
          window.view = CCOsImages.mount(document.querySelector('#document'), context);
        };
        let revision = 1;
        window.load = (changes, sample) => view.update({ ...context, revision: ++revision,
          fixture: { ...fixture, ...sample }, ...changes });
      }, { fixture, manifest });
      const setViewport = async (width, height, touch) => {
        await page.setViewportSize({ width, height });
        await page.evaluate(touch => {
          document.body.dataset.theme = touch ? 'light' : 'dark';
          document.body.dataset.density = touch ? 'touch' : 'default';
        }, touch);
      };
      const widths = [980, 640, 390];
      const shellWidth = () => page.evaluate(() => document.documentElement.scrollWidth);
      const baseline = new Map();
      for (const width of widths) {
        await setViewport(width, 760, true);
        baseline.set(width, await shellWidth());
        if (baseline.get(width) > width) t.diagnostic(
          'Empty touch shell at ' + width + 'px measures ' + baseline.get(width) + 'px');
      }
      await setViewport(1440, 900, false);
      await page.evaluate(() => window.mountPage());
      const root = page.locator('#document');
      const btn = name => root.getByRole('button', { name });
      const select = name => root.getByRole('combobox', { name, exact: true });
      const tab = name => root.getByRole('tab', { name });
      const press = key => page.keyboard.press(key);
      const dialog = root.getByRole('dialog');
      const write = btn(/Write image to reviewed drive/);
      const prepare = btn('Prepare image');
      const status = btn('Check status');
      const ack = root.getByRole('checkbox', { name: /I reviewed/ });
      const target = select('Target drive');
      const load = (changes = {}, sample = {}) => page.evaluate(args => window.load(...args), [changes, sample]);
      const fit = async () => {
        const { width } = page.viewportSize();
        assert.ok(await shellWidth() <= (baseline.get(width) || width), 'Page widened the shell');
        assert.deepEqual(await page.evaluate(() =>
          [...document.querySelectorAll('main, #document, #document *')]
            .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.tagName, el.className, el.scrollWidth, el.clientWidth])), []);
      };
      const focused = () => page.evaluate(() => document.activeElement.textContent);
      const ready = async () => {
        await target.selectOption('0');
        await prepare.click();
        assert.equal(await write.isDisabled(), true);
        assert.ok(await ack.evaluate(el => el === document.activeElement));
        await press('Space');
        assert.equal(await write.isEnabled(), true);
      };

      assert.match(await root.innerText(), /Offline fixture/);
      assert.equal(await prepare.isDisabled(), true);
      await tab('Software OS').focus();
      await press('ArrowRight');
      assert.equal(await focused(), 'SD card images');
      await press('Home');
      assert.equal(await focused(), 'Software OS');
      await btn('Check latest').click();
      assert.match(await root.innerText(), /Release 3.20/);
      await ready();
      assert.doesNotMatch(await root.innerText(), /No version resolved|1 images/);
      await fit();
      const proof = await page.screenshot();
      await press('Control+Enter');
      assert.equal(await focused(), 'Cancel');
      assert.match(await dialog.innerText(), /MEDIA-A17/);
      assert.match(await dialog.innerText(), /ERASES/);
      await press('Shift+Tab');
      assert.equal(await focused(), 'STOP ALL');
      await press('Shift+Tab');
      assert.match(await focused(), /Flash OS/);
      await press('Escape');
      assert.equal(await dialog.count(), 0);
      await write.click();
      await press('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      await btn('Discard preview').click();
      assert.equal(await target.inputValue(), '');

      await load({ host: 'webview' });
      await btn(/Use local image/).click();
      await dialog.getByRole('button', { name: /Use local image/ }).click();
      await target.selectOption('0');
      await prepare.click();
      await ack.check();
      assert.ok(await write.isDisabled());
      await root.getByRole('checkbox', { name: /no verified check/ }).check();
      assert.ok(await write.isEnabled());
      const literal = root.getByLabel('Literal request');
      assert.doesNotMatch(await literal.inputValue(), /samples|selection/);
      await literal.fill('{}');
      assert.ok(await write.isDisabled());
      assert.equal(await ack.isChecked(), false);
      await btn('Discard preview').click();
      await select('Image source').selectOption('resolved');
      await ready();
      await write.click();
      await load({}, { drives: [] });
      assert.equal(await dialog.count(), 0);
      assert.ok(await target.isDisabled());
      assert.match(await root.innerText(), /No eligible drives/);
      await load({}, { permission: 'Write permission denied.' });
      assert.ok(await target.isDisabled());
      await load({}, { recheck: [{ ...drive, identity: 'different' }] });
      await ready();
      await write.click();
      await btn(/Flash OS/).click();
      assert.match(await root.innerText(), /Drive changed/);
      assert.equal(await target.inputValue(), '');

      await load();
      await ready();
      await write.click();
      await btn(/Flash OS/).click();
      assert.ok(await tab('SD card images').isDisabled());
      await status.click();
      assert.match(await root.innerText(), /Ignored a report/);
      await status.click();
      assert.match(await root.innerText(), /Reading back/);
      await status.click();
      assert.match(await root.innerText(), /Uncertain write/);
      assert.doesNotMatch(await root.innerText(), /Readback verified/);
      await tab('SD card images').click();
      const profile = select('Image profile').locator('option[value="pwnagotchi"]');
      assert.match(await profile.textContent(), /Pwnagotchi.*lab-only/);
      assert.ok(await profile.isEnabled());
      await select('Image profile').selectOption('pwnagotchi');
      await btn('Find images').click();
      await select('Image release').selectOption('0');
      await btn('Find removable drives').click();
      await target.selectOption('0');
      await btn(/Review and write/).click();
      assert.match(await dialog.innerText(), /Write sample.img to Disk 4/);
      await dialog.getByRole('button', { name: /Write image/ }).click();
      await btn(/Request safe stop/).click();
      assert.match(await root.innerText(), /Safe stop requested/);
      assert.doesNotMatch(await root.innerText(), /Readback verified/);
      await status.click();
      assert.match(await root.innerText(), /Readback verified/);
      assert.ok(await target.isDisabled());

      await load({ pane: 'os' });
      await ready();
      for (const width of widths) {
        await setViewport(width, 760, true);
        await fit();
      }
      await write.click();
      await fit();
      await load({ role: 'viewer' });
      assert.equal(await dialog.count(), 0);
      await target.selectOption('0');
      assert.ok(await prepare.isDisabled());
      await load({ status: 'stale' });
      assert.match(await root.innerText(), /Stale/);
      await load({}, { synthetic: false });
      assert.doesNotMatch(await root.innerText(), /Alpine/);
      await load({ status: 'denied' });
      assert.match(await root.innerText(), /Access denied/);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return proof;
    });
  if (process.env.OS_IMAGES_PROOF) fs.writeFileSync(process.env.OS_IMAGES_PROOF, png);
});
