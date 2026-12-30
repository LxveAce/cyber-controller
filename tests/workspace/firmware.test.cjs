'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const firmware = require(path.join(workspace, 'pages/devices/firmware.js'));
const manifest = require(path.join(workspace, 'pages/devices/firmware.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const snapshot = { version: manifest.version, commands: manifest.commands, revision: 'demo', disabled: {} };
const catalog = { pages: ['firmware'], roles: ['operator', 'viewer'], contexts: ['document'],
  capabilities: ['fixture', 'local'], handlers: manifest.commands.map(item => item.id) };
const access = { role: 'operator', host: 'browser', context: 'document',
  capabilities: { fixture: true, local: true } };
const serial = { name: 'Field recorder', cat: 'Recording', id: 'recorder', backend: 'esptool',
  port: 'handed', label: 'Serial', tool: 'Writer', tool_found: true, danger: 'lab-only',
  reason: 'This combination has no hardware proof.', why: 'not shown',
  requirements: { hardware_proven: false }, coverage: { channel: 'Serial', view: 'Recorder' } };
const card = { ...serial, id: 'card', name: 'Weather display', backend: 'uf2', port: 'none',
  cat: 'Displays', label: 'UF2', tool: '', tool_found: null, reason: '', why: '', danger: '' };
const port = { port: 'Sample A', chip: 'Recorder' };
const build = { name: 'field-en', label: 'Field edition', chip: 'Recorder',
  language: 'English', mode: 'Standard', kept: 'Demo release' };
const draft = { row: serial, device: port, build, local: true, mode: 'app', backup: true, unproven: true };

test('legacy and workspace addresses share registered commands and role boundaries', () => {
  const router = createRouter(require(path.join(workspace, 'kit/routes.json')), { available: [manifest.slug] });
  for (const url of ['/flash', '/work/devices/firmware']) assert.equal(router.resolve(url).slug, 'firmware');
  const registry = createRegistry(snapshot, catalog);
  for (const item of registry.commands) {
    assert.equal(item.page, 'firmware');
    assert.equal(item.handler, item.id);
    assert.ok(registry.reason(item.id, { ...access, capabilities: {} }));
    assert.equal(registry.reason(item.id, access), null);
  }
  const flash = registry.commands.find(item => item.id === 'firmware.flash');
  assert.deepEqual(flash.dangerClass, ['WRITES', 'ERASES']);
  assert.equal(flash.confirmation, 'required');
  for (const id of ['flash', 'cancel', 'drives', 'check', 'check-recon', 'version']) {
    assert.ok(registry.reason('firmware.' + id, { ...access, role: 'viewer' }));
  }
  assert.match(registry.reason('firmware.drives', { ...access, capabilities: { fixture: true } }), /local/i);
});

test('serial requests use the display name and need an exact target and explicit acknowledgement', () => {
  assert.deepEqual(firmware.plan(draft).request, { profile_id: serial.name, port: port.port,
    variant: build.name, mode: 'app', pre_backup: true, unproven: true, uf2_drive: '' });
  for (const [change, reason] of [
    [{ device: null }, /port/i], [{ device: { ...port, owner: 'Monitor' } }, /Monitor/],
    [{ build: null }, /build/i], [{ unproven: false }, /unproven/i],
    [{ build: { ...build, chip: 'Other' } }, /No matching build/],
    [{ local: false }, /local/i], [{ mode: 'other' }, /mode/i],
    [{ row: { ...serial, why: 'no tool', reason: 'Writer missing' } }, /Writer missing/],
  ]) assert.match(firmware.plan({ ...draft, ...change }).reason, reason);
});

test('a UF2 build never carries a serial target, serial options or a default drive', () => {
  const selection = { ...draft, build: { ...build, backend: 'uf2' }, drive: 'Sample disk' };
  assert.deepEqual(firmware.plan(selection).request, { profile_id: serial.name, port: '',
    variant: build.name, mode: '', pre_backup: false, unproven: true, uf2_drive: 'Sample disk' });
  assert.match(firmware.plan({ ...selection, local: false }).reason, /local/i);
  assert.match(firmware.plan({ ...selection, drive: '' }).reason, /drive/i);
});

test('a process exit or a copy alone cannot verify a write', () => {
  for (const answer of [{ success: true }, { exit: 0 }, { wrote: true, verified: false }, {}]) {
    assert.match(firmware.outcome(answer), /unverified|unknown|uncertain/i);
  }
  assert.match(firmware.outcome({ error: 'Missing tool' }), /Missing tool/);
  assert.match(firmware.outcome({ status: 'flashing' }), /accepted/i);
  assert.match(firmware.outcome({ busy: true }), /Busy/);
  const message = 'Nothing was written. The profile has no boot files for this chip.';
  assert.equal(firmware.outcome({ wrote: false, message }), message);
  assert.match(firmware.outcome({ choose_from: [build], chip: port.chip }), /Choose a build for Recorder/);
  assert.match(firmware.outcome({ stopped: 'cancelled' }), /Cancelled/);
});

test('a running version is offered an update only when it is older or unknown', () => {
  assert.deepEqual(firmware.offer('v1.20.0', 'v1.21.1'), { update: true, full: true,
    text: 'Running v1.20.0, older than the listed release v1.21.1.' });
  assert.deepEqual(firmware.offer('v1.9.9', 'v1.21.1').update, true, 'compared as numbers');
  assert.deepEqual(firmware.offer('v1.21.1', 'v1.21.1'),
    { text: 'Running v1.21.1. Up to date with the listed release.' });
  assert.deepEqual(firmware.offer('v1.22.0', 'v1.21.1'),
    { text: 'Running v1.22.0, newer than the listed release v1.21.1.' });
  assert.match(firmware.offer('v1.21.1', '').text, /listed release is unknown/);
  const unknown = firmware.offer(null, 'v1.21.1', 'No active connection on Sample A.');
  assert.deepEqual([unknown.update, unknown.full], [true, true]);
  assert.match(unknown.text, /^Running version unknown\. No active connection on Sample A\. /);
});

// Enough of a page for the firmware page to draw itself without a browser.
class Node {
  constructor(tag, doc) {
    Object.assign(this, { tagName: tag.toUpperCase(), ownerDocument: doc, children: [],
      attributes: {}, className: '', textContent: '', value: '', hidden: false,
      disabled: false, open: false, parentElement: null });
  }
  append(...nodes) { for (const node of nodes) { node.parentElement = this; this.children.push(node); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(c => c !== this); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  contains(node) { return node === this || this.children.some(child => child.contains(node)); }
  focus() { this.ownerDocument.activeElement = this; }
  select() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  querySelectorAll() { return []; }
  get options() { return this.children.filter(child => child.tagName === 'OPTION'); }
  *walk() { yield this; for (const child of this.children) yield* child.walk(); }
}

async function settle() { for (let n = 0; n < 16; n++) await Promise.resolve(); }

function firmwarePage(row, answers = {}) {
  const doc = { activeElement: null, defaultView: {}, getElementById: () => null,
    addEventListener() {}, removeEventListener() {} };
  doc.createElement = tag => new Node(tag, doc);
  const host = doc.createElement('main');
  const replays = [];
  const fixture = { synthetic: true, devices: [port], rows: [row],
    get: async () => ({ fetched: true, release: 'v1.21.1', variants: [build] }),
    replay: async value => {
      replays.push(plain(value));
      return value.id === 'firmware.flash' ? { status: 'flashing', flash: 'demo-job',
        port: value.request.port, profile: value.request.profile_id } : answers.version;
    } };
  firmware.mount(host, { ...access, documentId: 'demo', revision: 1, connected: true, fixture,
    registry: createRegistry(snapshot, catalog) });
  const nodes = () => [...host.walk()];
  const named = name => nodes().find(node => node.tagName === 'BUTTON' && node.textContent === name);
  const labelled = name => nodes().find(node => node.getAttribute('aria-label') === name);
  const says = text => nodes().some(node => node.textContent === text);
  return { doc, replays, nodes, named, labelled, says };
}
const marauderPage = answers => firmwarePage(
  { ...serial, name: 'Marauder', id: 'marauder', danger: '', reason: '', why: '' }, answers);
const plain = value => JSON.parse(JSON.stringify(value));

test('the workspace reads a Marauder board and offers the update first, as the app alone', async () => {
  const answers = { version: { running: 'v1.20.0' } };
  const p = marauderPage(answers);
  p.named('Marauder').onclick();
  await settle();
  p.labelled('Port').value = port.port;
  p.labelled('Port').onchange();

  p.named('Read running version').onclick();
  await settle();

  assert.deepEqual(p.replays.map(event => [event.id, event.request]), [['firmware.version',
    { port: port.port, command: 'protocolinfo', read_version: true }]]);
  assert.ok(p.says('Running v1.20.0, older than the listed release v1.21.1.'));
  const update = p.named('Update to v1.21.1');
  const full = p.named('Flash in full');
  assert.deepEqual([update.hidden, full.hidden], [false, false]);
  const order = p.nodes();
  assert.ok(order.indexOf(update) < order.indexOf(p.labelled('Build of Marauder for your board')),
    'the update comes before the build and the flash');

  update.onclick();
  assert.equal(p.doc.activeElement, p.labelled('Build of Marauder for your board'),
    'with no build chosen, the build is asked for');
  p.labelled('Build of Marauder for your board').value = build.name;
  p.labelled('Build of Marauder for your board').onchange();
  update.onclick();

  assert.equal(p.labelled('Flash mode for Marauder').value, 'app');
  const review = p.nodes().find(node => node.tagName === 'DIALOG');
  assert.equal(review.open, true);
  const words = [...review.walk()].map(node => node.textContent).join(' ');
  assert.match(words, /into the app partition that the board's own partition table gives/);
  assert.match(words, /Not written: the bootloader, the partition table, NVS, the SPIFFS partition where Marauder keeps its settings, and the SD card\./);
  p.named('Simulate flash').onclick();
  await settle();

  assert.deepEqual(p.replays.at(-1).request, { profile_id: 'Marauder', port: port.port,
    variant: build.name, mode: 'app', pre_backup: false, unproven: false, uf2_drive: '' });
  assert.ok(p.says('The board was written. Connect and read the running version again.'));
  assert.deepEqual([update.hidden, full.hidden], [true, true]);
});

test('the workspace says up to date, or that the version is unknown and offers both', async () => {
  const answers = { version: { running: 'v1.21.1' } };
  const p = marauderPage(answers);
  p.named('Marauder').onclick();
  await settle();
  p.labelled('Port').value = port.port;
  p.labelled('Port').onchange();

  p.named('Read running version').onclick();
  await settle();
  assert.ok(p.says('Running v1.21.1. Up to date with the listed release.'));
  assert.deepEqual([p.named('Update to v1.21.1').hidden, p.named('Flash in full').hidden], [true, true]);

  answers.version = { running: null };
  p.named('Read running version').onclick();
  await settle();
  assert.ok(p.nodes().some(node => /^Running version unknown\. No matching reply\./.test(node.textContent)));
  assert.deepEqual([p.named('Update to v1.21.1').hidden, p.named('Flash in full').hidden], [false, false]);

  p.named('Flash in full').onclick();
  assert.equal(p.labelled('Flash mode for Marauder').value, 'full');

  p.labelled('Port').value = '';
  p.labelled('Port').onchange();
  assert.deepEqual([p.named('Update to v1.21.1').hidden, p.named('Flash in full').hidden], [true, true]);
});

test('a labelled firmware shows its label in the list, when chosen and in its capabilities', () => {
  for (const id of ['m5gotchi', 'minigotchi', 'pwnagotchi']) {
    const { name, danger } = JSON.parse(fs.readFileSync(
      path.join(workspace, `../../../config/profiles/${id}.json`), 'utf8'));
    assert.equal(danger, 'lab-only', id);
    for (const row of [{ ...serial, id, name, danger, reason: '', why: '' },
      { ...serial, id, name, danger, reason: 'Not flashed from here.', why: 'no image' }]) {
      const p = firmwarePage(row);
      const beside = node => node.parentElement.children.some(child =>
        child.tagName === 'STRONG' && child.textContent === 'lab-only');
      const pick = p.named(name);
      assert.ok(beside(pick), `${id} in the list`);
      pick.onclick();
      const title = p.nodes().find(node => node.tagName === 'H3' && node.textContent === name);
      assert.ok(beside(title), `${id} when chosen`);
      p.nodes().find(node => node.tagName === 'BUTTON' && /capabilities/i.test(node.textContent))
        .onclick();
      const dialog = p.nodes().find(node => node.tagName === 'DIALOG');
      assert.ok([...dialog.walk()].some(node => node.textContent === 'lab-only'),
        `${id} in its capabilities`);
    }
  }
});

test('offline shell, keyboard, selection, review and stale replies', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const png = await withOfflinePage(browser, { viewport: { width: 1366, height: 900 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const file of ['kit/tokens', 'kit/frame', 'pages/devices/firmware']) {
        await page.addStyleTag({ content: read(file + '.css') });
      }
      for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/run-bar', 'pages/devices/firmware']) {
        await page.addScriptTag({ content: read(file + '.js') });
      }
      await page.evaluate(({ serial, card, port, build, access, snapshot, catalog }) => {
        window.calls = [];
        window.reads = [];
        window.sample = {
          synthetic: true, devices: [port, { port: 'Sample B', owner: 'Monitor' }],
          rows: [serial, card, { ...serial, name: 'Station logger', id: 'station', danger: '',
            reason: '', why: '', requirements: {} },
          { ...card, name: 'Panel kit', id: 'kit', why: 'no tool', reason: 'Install the panel writer.' }],
          get(url) {
            reads.push(url);
            if (url === '/api/uf2/drives') return { drives: [{ label: 'Sample volume', drive: 'Demo disk' }] };
            if (url.includes('requirements')) return { hardware_proven: false, requirements: [
              { id: 'Writer', state: 'installed', version: url.endsWith('=1') ? 'Demo version' : null }] };
            if (window.hold) return new Promise(resolve => { window.release = resolve; });
            if (url.endsWith('Station%20logger')) return { variants: [], fetched: true };
            if (url.endsWith('Weather%20display')) return { variants: [{ name: 'Weather UF2' }], fetched: true };
            if (url === '/api/variants?profile=Field%20recorder') return { fetched: true,
              release: 'v1.21.1', note: 'Showing the newest build for each board. 27 older builds hidden.',
              variants: [build, { ...build, name: 'field-fr', label: 'Field edition FR', language: 'French' }] };
            throw Error('Unexpected fixture read');
          },
          replay(event) {
            calls.push(event);
            return event.id === 'firmware.flash' ? { status: 'flashing', flash: 'demo-job',
              port: event.request.port, profile: event.request.profile_id } :
              { ...event.request, cancel_requested: true };
          }
        };
        const initial = { ...access, documentId: 'demo', revision: 1, page: 'Firmware',
          connected: true, breadcrumb: 'Devices / Firmware', session: 'Synthetic replay',
          devices: [{ id: 'sample', label: 'Sample A', port: port.port, link: 'Replay' }] };
        WorkspaceFrame.mount(document, { initial });
        window.view = WorkspaceRoutes.mountComponent(CCFirmware, document.querySelector('#document'),
          { ...initial, fixture: sample, registry: CCCommandRegistry.createRegistry(snapshot, catalog) });
      }, { serial, card, port, build, access, snapshot, catalog });
      const root = page.locator('#document');
      const button = name => root.getByRole('button', { name, exact: true });
      const label = name => root.getByLabel(name, { exact: true });
      const keys = page.keyboard;
      const focused = locator => locator.evaluate(el => el === document.activeElement &&
        el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none');
      const fits = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, main, #document, #document *')].filter(el =>
          el.clientWidth && el.tagName !== 'INPUT' && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.className || el.tagName)), []);
      await label('Port').focus();
      await keys.press('ArrowDown');
      assert.equal(await label('Port').inputValue(), port.port);
      await keys.press('Tab');
      assert.ok(await focused(root.getByText('Download mode help', { exact: true })));
      await keys.press('Tab');
      assert.ok(await focused(button('Find UF2 drives')));
      await keys.press('Tab');
      assert.equal(await focused(label('Search firmware')), true);
      await button('Station logger').click();
      assert.match(await root.innerText(), /No matching build/);
      await button('Field recorder').click();
      assert.match(await root.innerText(), /Listed release v1\.21\.1.*27 older builds hidden/);
      await label('Filter builds for Field recorder').fill('missing');
      assert.match(await root.innerText(), /No matching builds/);
      await label('Filter builds for Field recorder').fill('English');
      await button('Choose').click();
      await button('Capabilities').click();
      assert.match(await root.getByRole('dialog').innerText(), /lab-only/);
      await keys.press('Escape');
      assert.equal(await focused(button('Capabilities')), true);
      await button('Tools').click();
      await button('Run local version check').click();
      assert.match(await root.getByRole('dialog').innerText(), /Demo version/);
      await button('Close').click();
      await label('Filter builds for Field recorder').fill('');
      const flash = button('Flash · WRITES · ERASES');
      assert.ok(await flash.isDisabled());
      await label('I acknowledge this unproven build').check();
      await label('Back up this board before flashing').check();
      assert.ok(await flash.isDisabled());
      await label('I acknowledge this unproven build').check();
      assert.ok(await flash.isEnabled());
      await flash.focus();
      await keys.press('Enter');
      assert.ok(await focused(button('Cancel')));
      assert.match(await root.getByRole('dialog').innerText(), /WRITES · ERASES · lab-only/);
      await keys.press('Escape');
      assert.ok(await focused(flash));
      await fits();
      const proof = await page.screenshot();
      await keys.press('Control+Enter');
      await keys.press('Control+Shift+F12');
      assert.equal(await root.getByRole('dialog').count(), 0);
      assert.equal(await page.evaluate(() => calls.length), 0);
      await flash.click();
      await button('Simulate flash').click();
      assert.equal(await page.evaluate(() => calls[0].request.pre_backup), true);
      await button('Cancel demo-job').click();
      await button('Request safe stop').click();
      assert.match(await root.innerText(), /Stop requested/);
      await label('Back up this board before flashing').uncheck();
      await label('History').selectOption('0');
      assert.ok(await label('Back up this board before flashing').isChecked());
      assert.equal(await label('I acknowledge this unproven build').isChecked(), false);
      assert.ok(await flash.isDisabled());
      await button('Recon tools').click();
      await button('Check Recon tools').click();
      assert.equal(await page.evaluate(() => reads.at(-1)), '/api/recon/requirements');
      await button('Close').click();
      await button('Panel kit').click();
      assert.equal(await flash.count(), 0);
      await button('Weather display').click();
      await label('Build of Weather display for your board').selectOption('Weather UF2');
      assert.ok(await flash.isDisabled());
      await button('Find UF2 drives').click();
      assert.ok(await flash.isDisabled());
      await label('UF2 bootloader drive').selectOption('Demo disk');
      assert.equal(JSON.parse(await label('Literal request').inputValue()).port, '');
      const original = await label('Literal request').inputValue();
      await label('Literal request').fill('{}');
      assert.ok(await flash.isDisabled());
      await label('Literal request').fill(original);
      await page.setViewportSize({ width: 512, height: 384 });
      await fits();
      await flash.click();
      await fits();
      await keys.press('Escape');
      await page.evaluate(() => { window.hold = true; });
      await button('Station logger').click();
      await page.evaluate(() => { window.hold = false; });
      await button('Weather display').click();
      await page.evaluate(() => release({ variants: [{ name: 'Stale' }] }));
      assert.doesNotMatch(await root.innerText(), /Stale/);
      await page.evaluate(() => view.update({ documentId: 'demo', revision: 2, role: 'viewer' }));
      assert.ok(await button('Find UF2 drives').isDisabled());
      await button('Weather display').click();
      await label('Build of Weather display for your board').selectOption('Weather UF2');
      assert.ok(await flash.isDisabled());
      assert.equal(await page.evaluate(() => calls.length), 2);
      await page.evaluate(() => view.update({ documentId: 'demo', revision: 3, fixture: {} }));
      assert.doesNotMatch(await root.innerText(), /Field recorder/);
      assert.match(await root.innerText(), /fixture/i);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return proof;
    });
  if (process.env.FIRMWARE_PROOF) fs.writeFileSync(process.env.FIRMWARE_PROOF, png, { flag: 'wx' });
});
