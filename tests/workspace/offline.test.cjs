'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
const base = 'pages/analyze/offline';
const { catalog, analyze } = require(path.join(workspace, base));
const { createRegistry } = require(path.join(workspace, 'kit/registry'));
const manifest = JSON.parse(read(base + '.json'));
const snapshot = { version: 1, revision: 'example', commands: manifest.commands, disabled: {} };
const access = { context: 'offline', role: 'viewer', host: 'browser', capabilities: { fixture: true } };
const metadata = {
  global: { 'core:version': '1.2.6', 'core:datatype': 'ci16_le', 'core:sample_rate': 48000 },
  captures: [{ 'core:sample_start': 0 }], annotations: []
};
const text = JSON.stringify(metadata, null, 2);

function file(name, bytes) {
  const blob = new Blob([bytes]);
  return { name, size: blob.size, arrayBuffer: () => blob.arrayBuffer(), slice: (...args) => blob.slice(...args) };
}

test('offline-data resolves to the fixture page for both read roles and all hosts', () => {
  assert.equal(JSON.parse(read('kit/routes.json')).anchors['offline-data'], manifest.slug);
  const registry = createRegistry(snapshot, catalog);
  assert.deepEqual(registry.commands.map(c => c.id).sort(),
    ['offline.analyze', 'offline.clear', 'offline.replay', 'offline.view']);
  for (const command of registry.commands) {
    assert.equal(command.page, 'offline');
    assert.deepEqual(command.dangerClass, ['READ']);
    for (const role of ['viewer', 'operator']) {
      for (const host of ['browser', 'webview', 'qtwebengine']) {
        assert.equal(registry.reason(command.id, { ...access, role, host }), null);
      }
    }
    assert.ok(registry.reason(command.id, { ...access, capabilities: {} }));
    assert.ok(registry.reason(command.id, { ...access, role: 'guest' }));
  }
});

test('local checks reject unsupported, empty, malformed and oversized input', async () => {
  for (const [kind, value, expected] of [
    ['unknown', text, 'unsupported'], ['sigmf', '  ', 'empty'],
    ['sigmf', text.slice(0, -1), 'invalid'], ['sigmf', '{}', 'invalid'],
    ['sigmf', text.replace('1.2.6', '2.0.0'), 'unsupported'],
    ['sigmf', text.replace('48000', '-1'), 'invalid'],
    ['sigmf', 'é'.repeat(131073), 'unsupported'], ['subghz', '[1,0]', 'invalid'],
    ['ble', '00ff0', 'invalid'], ['ble', 'ffff', 'unsupported'],
    ['replay', '{"simulated":false}', 'unsupported']
  ]) assert.equal((await analyze(kind, value)).status, expected, kind);
  const bad = await analyze('sigmf', '', [file('test.sigmf-meta', Uint8Array.of(255))]);
  assert.equal(bad.status, 'invalid');
  assert.match(bad.message, /UTF-8/);
});

test('file type, name and length checks precede reads and never reveal paths', async () => {
  let reads = 0;
  for (const name of ['bad.exe', 'AUX.txt', 'C:private.txt', '../bad.txt', 'bad\u202etxt.txt']) {
    const result = await analyze('ble', '', [{ name, size: 1, arrayBuffer() { reads++; } }]);
    assert.equal(result.status, 'unsupported');
    assert.ok(!JSON.stringify(result).includes(name));
  }
  const tooBig = { name: 'x.pcap', size: 16777217, arrayBuffer() { reads++; } };
  assert.equal((await analyze('pcap', '', [tooBig])).status, 'unsupported');
  assert.equal(reads, 0);
  const short = { ...file('x.txt', '00'), size: 3 };
  assert.equal((await analyze('ble', '', [short])).status, 'request-failure');
});

test('SigMF reads a bounded sample preview only for matching, complete pairs', async () => {
  const descriptor = file('wave.sigmf-meta', text);
  const samples = file('wave.sigmf-data', new Int16Array([1, -2, 3, 4]));
  const result = await analyze('sigmf', '', [samples, descriptor]);
  assert.equal(result.status, 'summarized');
  assert.match(result.detail, /1, -2/);
  assert.match(result.detail, /48000/);
  assert.equal((await analyze('sigmf', '', [descriptor, file('wave.sigmf-data', '1')])).status, 'invalid');
  assert.equal((await analyze('sigmf', '', [descriptor, { ...samples, name: 'other.sigmf-data' }])).status, 'invalid');
});

test('classic PCAP distinguishes short records from snapshot loss and rejects PCAPNG', async () => {
  const bytes = Buffer.alloc(42);
  bytes.writeUInt32LE(0xa1b2c3d4);
  bytes.writeUInt16LE(2, 4);
  bytes.writeUInt16LE(4, 6);
  bytes.writeUInt32LE(64, 16);
  bytes.writeUInt32LE(2, 32);
  bytes.writeUInt32LE(3, 36);
  const inspect = data => analyze('pcap', '', [file('sample.pcap', data)]);
  const full = await inspect(bytes);
  assert.equal(full.status, 'summarized');
  assert.match(full.detail, /2 \/ 3/);
  for (const end of [3, 18, 34, 41]) {
    const result = await inspect(bytes.subarray(0, end));
    assert.equal(result.status, 'invalid');
    assert.match(result.message, /truncated/i);
    assert.ok(!result.detail);
  }
  bytes.writeUInt32LE(0x0a0d0d0a);
  assert.equal((await inspect(bytes)).status, 'unsupported');
});

test('signal previews keep identifiers and markup out of the summary', async () => {
  for (const [kind, value] of [
    ['remote-id', '{"mac":"02:00:00:00:00:01","basic_id":"<img>"}'],
    ['subghz', JSON.stringify(Array(50).fill(100))],
    ['ble', '20 00 0b b8 00 00 00 00 00 00 00 00 00 00']
  ]) {
    const result = await analyze(kind, value);
    assert.equal(result.status, 'summarized');
    assert.doesNotMatch(result.detail, /02:00|<img>/);
  }
});

function specimen() {
  const css = ['kit/frame.css', 'kit/tokens.css', base + '.css'].map(read);
  const js = ['kit/frame.js', 'kit/routes.js', 'kit/registry.js', base + '.js'].map(read);
  const html = read('shell.html')
    .replace(/{% if boot %}[^]*?{% endif %}/, () => '<style>' + css.join('\n') + '</style>')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if not boot %}.*{% endif %}/, '')
    .replace(/{% if standalone %}.*{% endif %}/, '')
    .replace('</body>', () => '<script>' + js.join(';\n') +
      ';window.sample = ' + JSON.stringify({ access, snapshot }) + ';</script></body>');
  return {
    html, fixtures: {},
    mount(harness) {
      const initial = { documentId: 'example', revision: 1, session: 'Synthetic data',
        page: 'Offline data', breadcrumb: 'Analyze / Offline data', connected: false, document: {} };
      WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
      document.querySelector('.stage').textContent = 'Analyze';
      const registry = CCCommandRegistry.createRegistry(sample.snapshot, CCOffline.catalog);
      window.view = WorkspaceRoutes.mountComponent(CCOffline, document.querySelector('#document'), {
        ...initial, ...sample.access, registry, invoke() { throw Error('Unexpected dispatch'); }
      });
    }
  };
}

const proof = process.env.OFFLINE_PROOF;
test('shell keyboard, responsive layout, stale reads and access changes',
  { skip: !proof && !process.env.OFFLINE_HEADLESS }, async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const png = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, specimen(), async page => {
      const root = page.locator('.offline');
      const decoder = root.getByLabel('Decoder', { exact: true });
      const paste = root.getByRole('textbox');
      const go = root.getByRole('button', { name: 'Analyze' });
      const clear = root.getByRole('button', { name: 'Clear' });
      const summary = root.getByRole('region', { name: 'Decoder summary' });
      const status = root.getByRole('status');
      const key = name => page.keyboard.press(name);
      const checkWidth = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, body, main, #document, .offline, .offline *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth).map(el => el.tagName)), []);
      assert.match(await root.innerText(), /Synthetic fixture/);
      assert.match(await status.textContent(), /Paste SigMF metadata/);
      await decoder.focus();
      await key('Tab');
      assert.ok(await root.locator('input[type=file]').evaluate(el => el.matches(':focus-visible')));
      await key('Tab');
      assert.ok(await paste.evaluate(el => el.matches(':focus-visible')));
      await paste.fill(text);
      await key('Tab');
      assert.ok(await go.evaluate(el => el.matches(':focus-visible')));
      await key('Enter');
      assert.match(await summary.innerText(), /48000/);
      await key('Tab');
      assert.ok(await clear.evaluate(el => el.matches(':focus-visible')));
      await key('Tab');
      assert.ok(await summary.evaluate(el => el.matches(':focus-visible')));
      await key('Tab');
      await key('Space');
      assert.match(await root.innerText(), /Wireshark/);
      await checkWidth();
      const image = await page.screenshot();
      await page.setViewportSize({ width: 390, height: 700 });
      await checkWidth();
      await clear.click();
      assert.equal(await paste.inputValue(), '');
      assert.doesNotMatch(await summary.innerText(), /48000/);
      await decoder.selectOption('pcap');
      assert.ok(await paste.isHidden());
      const picker = root.locator('input[type=file]');
      await picker.setInputFiles({ name: 'short.cap', mimeType: 'application/octet-stream', buffer: Buffer.alloc(2) });
      await go.click();
      await page.waitForFunction(() => document.querySelector('.offline').dataset.state === 'invalid');
      assert.match(await status.innerText(), /truncated/i);
      await checkWidth();
      await picker.evaluate(el => {
        el.files[0].arrayBuffer = () => new Promise(resolve => { window.finish = resolve; });
      });
      await go.click();
      assert.equal(await root.getAttribute('data-state'), 'busy');
      await clear.click();
      await page.evaluate(() => finish(new ArrayBuffer(2)));
      assert.equal(await root.getAttribute('data-state'), 'empty');
      await decoder.selectOption('ble');
      await picker.setInputFiles({ name: 'wrong.bin', mimeType: 'application/octet-stream', buffer: Buffer.alloc(2) });
      await go.click();
      assert.match(await status.innerText(), /Unsupported file type/);
      await paste.fill('20 00');
      assert.equal(await picker.inputValue(), '');
      await go.click();
      assert.match(await status.innerText(), /Truncated beacon/);
      for (const kind of ['tag', 'tunnel', 'pulse', 'memory']) {
        await decoder.selectOption(kind);
        await go.click();
        assert.match(await summary.innerText(), /Synthetic fixture/);
        await checkWidth();
      }
      await decoder.selectOption('replay');
      await paste.fill(JSON.stringify({
        schema: 'CyberControllerTransportTranscript@1', scenario_id: 'example',
        device: { port: 'sim://example', simulated: true, firmware: 'sample', name: 'Example' },
        connection: { mode: 'text', baud: 9600, encoding: 'utf-8', line_ending: 'LF' },
        basis: null, events: [{ kind: 'connect', at_ms: 0 }, { kind: 'disconnect', at_ms: 1 }]
      }));
      await root.getByRole('button', { name: 'Replay' }).click();
      assert.match(await summary.innerText(), /No events replayed/);
      await page.evaluate(() => view.update({ documentId: 'example', revision: 1, capabilities: {} }));
      assert.match(await summary.innerText(), /No events replayed/);
      await page.evaluate(() => view.update({ documentId: 'example', revision: 2, capabilities: {} }));
      assert.equal(await root.locator('input, textarea, button').count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.count(), 0);
      return image;
    });
    if (proof) fs.writeFileSync(proof, png);
  });
