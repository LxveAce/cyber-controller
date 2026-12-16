'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../../src/ui/web/workspace');
const { createRegistry } = require(path.join(root, 'kit/registry'));
const { createRouter } = require(path.join(root, 'kit/routes'));
const routes = require(path.join(root, 'kit/routes.json'));
const inventory = require(path.join(root, 'pages/devices/inventory.json'));
const manifest = require(path.join(root, 'pages/devices/identity.json'));
const identity = require(path.join(root, 'pages/devices/identity'));
const commands = [...inventory.commands, ...manifest.commands];
const catalog = {
  pages: ['inventory'], roles: ['operator', 'viewer'], contexts: ['document'],
  handlers: commands.map(item => item.id), capabilities: [],
};
const snapshot = { version: 1, revision: 'sample', commands, disabled: {} };
const port = 'USB A';
const device = { id: 'a', port, name: 'Field receiver', connected: true,
  port_state: 'unknown', firmware: '', owner: null, health: 'no-reply' };
const gate = { port, sure: true, erase_asked: false, prompt: 'Password required', attempts_left: 2 };

test('identity extends Inventory with classified, operator-only commands', () => {
  assert.equal(manifest.page, 'inventory');
  assert.equal(manifest.slug, 'identity');
  assert.equal(identity.version, routes.version);
  const router = createRouter(routes, { available: [inventory.slug, manifest.slug],
    authorize: (page, refs) => page === 'inventory' && refs.pane === 'identity' });
  assert.equal(router.resolve('/work/devices/inventory?pane=identity').fallback, undefined);
  const registry = createRegistry(snapshot, catalog);
  const current = { role: 'operator', host: 'browser', context: 'document', capabilities: {} };
  for (const descriptor of manifest.commands) {
    assert.ok(registry.reason(descriptor.id, { ...current, role: 'viewer' }));
    assert.equal(registry.reason(descriptor.id, current), null);
    if (descriptor.id === 'identity.options') continue;
    assert.ok(descriptor.dangerClass.includes('WRITES'));
    assert.equal(descriptor.confirmation, 'required');
  }
  const unlock = manifest.commands.find(item => item.id === 'identity.unlock');
  assert.ok(unlock.dangerClass.includes('ERASES'));
  assert.ok(unlock.outputs[0].redact.includes('password'));
});

test('identification requires evidence for this port, even after a manual choice', () => {
  const read = reply => identity.result('identify', { port }, { port, ...reply });
  assert.match(read({ identified: false, alive: false }), /no reply/i);
  assert.match(read({ identified: false, alive: true, not_sure: 'two' }), /disagree/i);
  assert.match(read({ identified: false, proof_ended: true }), /no longer/i);
  assert.match(read({ identified: true, firmware: 'Sample', state: 'identified' }), /Identified as Sample/);
  assert.match(read({ port: 'USB B', identified: true, firmware: 'Sample' }), /unknown/i);
  assert.match(read({ overtaken: true, sent: 1 }), /overtook.*sent/i);
  assert.match(read({ gated: true }), /failed attempt/i);
});

test('unlock refusal, uncertain delivery and erase questions remain distinct', () => {
  for (const [status, pattern] of [
    ['refused', /refused/], ['no-answer', /did not answer/], ['not-sure', /node/i],
    ['erase-asked', /erase/], ['unknown', /may have counted/], ['unlocked', /unknown/i],
  ]) {
    assert.match(identity.result('unlock', { port }, { status }), pattern);
  }
  assert.match(identity.result('unlock', { port }, { status: 'unlocked', unlocked: true }), /Unlocked/);
  assert.match(identity.result('unlock', { port }, { status: 'not-sure', gate: { erase_asked: true } }),
    /erase/);
  assert.doesNotMatch(identity.result('unlock', { port }, { error: 'private input' }), /private input/);
});

test('a firmware choice reports the requested DTR level without claiming readback', () => {
  for (const [firmware, level] of [['flipper', 'high'], ['sample', 'low'], ['', 'low']]) {
    const reply = { port, firmware, firmware_forced: !!firmware, message: 'Selection changed.' };
    const result = identity.result(firmware ? 'choose' : 'clear', { port, firmware }, reply);
    assert.match(result, new RegExp('DTR requested ' + level));
    assert.match(result, /adapter.*unverified.*pin.*unverified/i);
  }
  assert.match(identity.result('choose', { port, firmware: 'sample' }, { port }), /unknown/i);
});

if (process.env.IDENTITY_PROOF || process.env.IDENTITY_HEADLESS) {
  test('offline Inventory pane, keyboard review, stale selection, role changes and overflow', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = name => fs.readFileSync(path.join(root, name), 'utf8');
    const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
      .replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const proof = await withOfflinePage(browser, { viewport: { width: 1024, height: 768 } },
      { html, fixtures: {}, mount() {} }, async page => {
        for (const name of ['kit/tokens', 'kit/frame', 'kit/grid', 'pages/devices/inventory',
          'pages/devices/identity']) await page.addStyleTag({ content: read(name + '.css') });
        for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid',
          'pages/devices/inventory', 'pages/devices/identity']) {
          await page.addScriptTag({ content: read(name + '.js') });
        }
        await page.evaluate(async ({ snapshot, catalog, device, gate }) => {
          const devices = [device, { id: 'b', port: 'USB B', name: 'Time source', connected: false }];
          const initial = { documentId: 'inventory', revision: 1, host: 'browser', role: 'operator',
            session: 'Offline sample', currentDevice: device.id, devices, connected: true,
            safety: { gates: [], unlocks_not_known: [] }, jobs: [],
            registry: CCCommandRegistry.createRegistry(snapshot, catalog) };
          window.events = [];
          window.calls = [];
          window.stops = 0;
          const frame = WorkspaceFrame.mount(document);
          const host = document.getElementById('document');
          const context = { ...initial, emit: e => events.push(e), requestStop: () => window.stops++,
            get: async url => {
              if (url !== '/api/device/firmware/options') throw Error(url);
              return { firmwares: ['sample', 'flipper'] };
            },
            post: async (url, body) => {
              if (url === '/api/work/query') {
                const rows = devices.map(CCInventory.row);
                return { revision: body.revision, valid: true, total: rows.length, matched: rows.length,
                  page: rows, nextCursor: null };
              }
              if (url === '/api/device/gate-unlock' && body.password !== 'sample input') {
                throw Error('Unexpected submission');
              }
              calls.push([url, body.port, body.firmware ?? null]);
              if (window.delay) return new Promise(resolve => { window.answer = resolve; });
              if (window.failure) throw window.failure;
              return window.reply;
            } };
          window.pane = WorkspaceRoutes.mountComponent(CCIdentity, host, context);
          const list = WorkspaceRoutes.mountComponent(CCInventory, host, context);
          await list.ready;
          window.change = async (patch = {}, extra = {}) => {
            devices[0] = { ...device, ...patch };
            const next = { ...initial, revision: ++initial.revision, ...extra };
            pane.update(next);
            await list.update(next);
            frame.update({ ...next, recordings: 0, warnings: next.safety?.unlocks_not_known?.length,
              document: { shown: 2, total: 2, selected: 1, dropped: 0 },
              devices: devices.map(d => ({ ...d, label: d.name,
                link: d.connected ? 'Connected' : 'Disconnected' })) });
          };
          window.lock = (update = {}, extra = {}) => change({ port_state: 'gated' },
            { safety: { gates: [{ ...gate, ...update }], unlocks_not_known: [], ...extra } });
          await change();
        }, { snapshot, catalog, device, gate });
        const pane = page.getByRole('region', { name: 'Device identity' });
        const button = name => pane.getByRole('button', { name });
        const dialog = page.getByRole('dialog');
        const password = pane.getByLabel("Dead Man's Switch password");
        const calls = () => page.evaluate(() => calls);
        const submit = async name => {
          await button(name).click();
          await dialog.getByRole('button', { name }).click();
        };
        const fit = async () => assert.deepEqual(await page.evaluate(() => {
          const root = document.querySelector('.identity');
          return [document.documentElement, document.querySelector('#document'), root,
            ...root.querySelectorAll('*')].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
            .map(el => el.className || el.tagName);
        }), []);
        assert.match(await pane.innerText(), /Connected. Not identified yet/);
        await button(/^Identify/).focus();
        await page.keyboard.press('Enter');
        assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
        await page.keyboard.press('Shift+Tab');
        assert.equal(await page.evaluate(() => document.activeElement.textContent), 'STOP ALL');
        await page.keyboard.press('Escape');
        assert.ok(await button(/^Identify/).evaluate(b => b.matches(':focus-visible')));
        await button(/^Identify/).click();
        await dialog.getByText('STOP ALL').click();
        assert.equal(await page.evaluate(() => stops), 1);
        assert.deepEqual(await calls(), []);
        await page.evaluate(() => { window.reply = { port: 'USB A', identified: false, alive: false }; });
        await submit(/^Identify/);
        assert.match(await pane.innerText(), /no reply/i);
        await page.evaluate(() => change());
        await button(/by hand/).click();
        await pane.getByRole('combobox').selectOption('flipper');
        assert.ok(await button(/^Use this firmware/).isDisabled());
        await pane.getByRole('checkbox').check();
        await page.evaluate(() => { window.reply = { port: 'USB A', firmware: 'flipper',
          firmware_forced: true, port_state: 'unknown', message: 'Choice saved.' }; });
        await submit(/^Use this firmware/);
        assert.match(await pane.innerText(), /DTR requested high.*unverified/i);
        assert.deepEqual((await calls()).at(-1), ['/api/device/firmware', port, 'flipper']);
        await page.evaluate(() => change({ firmware: 'flipper', firmware_forced: true }));
        assert.match(await pane.innerText(), /chosen by you, not proven/i);
        await page.evaluate(() => { window.reply = { port: 'USB A', firmware: '',
          firmware_forced: false, message: 'STOP ALL will skip this board.' }; });
        await submit(/^Remove my choice/);
        assert.match(await pane.innerText(), /STOP ALL will skip.*DTR requested low/);
        await page.evaluate(() => lock({ erase_asked: true, prompt: '<b>erase</b>' }));
        assert.match(await pane.innerText(), /restart/i);
        assert.equal(await password.isVisible(), false);
        assert.equal(await pane.locator('b').count(), 0);
        await page.evaluate(() => lock({ sure: false, why: 'Prompt uncertain' }));
        assert.match(await pane.innerText(), /Prompt uncertain/);
        await page.evaluate(() => lock());
        await password.fill('sample input');
        await page.keyboard.press('Enter');
        assert.doesNotMatch(await dialog.innerText(), /sample input/);
        await page.evaluate(() => change({}, { currentDevice: 'b' }));
        assert.equal(await dialog.count(), 0);
        assert.equal((await calls()).length, 3);
        await page.evaluate(() => {
          window.reply = { status: 'refused', unlocked: false,
            gate: { port: 'USB A', prompt: 'Password required', sure: true,
              erase_asked: false, attempts_left: 1 } };
          return lock();
        });
        await password.fill('sample input');
        await page.keyboard.press('Tab');
        assert.ok(await button(/^Unlock/).evaluate(b => b.matches(':focus-visible')));
        await page.keyboard.press('Enter');
        await page.keyboard.press('Tab');
        await page.keyboard.press('Enter');
        assert.equal(await password.inputValue(), '');
        assert.match(await pane.innerText(), /refused/);
        assert.match(await pane.innerText(), /1 attempt left/);
        assert.deepEqual((await calls()).at(-1), ['/api/device/gate-unlock', port, null]);
        assert.doesNotMatch(await page.evaluate(() => JSON.stringify(events)), /sample input/);
        await fit();
        const png = await page.screenshot();
        await page.evaluate(() => lock({}, { app_work: [{ port: 'USB A', words: 'Check active work.' }] }));
        await button(/put aside/i).click();
        assert.match(await dialog.innerText(), /stops nothing/);
        await page.keyboard.press('Escape');
        await page.evaluate(() => { window.reply = { port: 'USB A', status: 'put_aside' }; });
        await submit(/put aside/i);
        assert.deepEqual((await calls()).at(-1), ['/api/arm/remove-warning', port, null]);
        assert.match(await pane.innerText(), /Nothing was sent to the board/);
        await page.evaluate(() => {
          window.failure = { status: 502, error: 'sample input' };
          return lock();
        });
        await password.fill('sample input');
        await submit(/^Unlock/);
        assert.match(await pane.innerText(), /may have counted/);
        assert.doesNotMatch(await pane.innerText(), /sample input/);
        await page.evaluate(() => change({}, { currentDevice: 'b', safety: null }));
        assert.match(await pane.innerText(), /USB A.*may have counted/);
        const note = { port: 'USB C', words: 'Uncertain write. Check the board.', can_dismiss: true };
        await page.evaluate(note => lock({}, { unlocks_not_known: [note] }), note);
        await page.evaluate(() => change({}, { safety: null }));
        assert.match(await pane.innerText(), /Uncertain write/);
        assert.ok(await button(/Dismiss its note/).isDisabled());
        await page.evaluate(note => {
          window.failure = null;
          window.reply = { port: note.port, dismissed: true };
          return lock({}, { unlocks_not_known: [note] });
        }, note);
        await submit(/Dismiss its note/);
        assert.deepEqual((await calls()).at(-1), ['/api/device/gate-unlock/dismiss', 'USB C', null]);
        await page.evaluate(() => { window.delay = true; return change(); });
        await submit(/^Identify/);
        await page.evaluate(() => change({ serial_number: 'replacement' }));
        await page.evaluate(() => answer({ port: 'USB A', identified: true, firmware: 'Late answer' }));
        assert.doesNotMatch(await pane.innerText(), /Late answer/);
        await page.evaluate(() => lock({ prompt: 'sample'.repeat(100) }));
        await page.evaluate(() => { document.body.dataset.theme = 'light'; });
        await fit();
        await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
        await page.setViewportSize({ width: 512, height: 384 });
        await fit();
        await password.fill('sample input');
        await button(/^Unlock/).click();
        await fit();
        await page.keyboard.press('Escape');
        await page.evaluate(() => change({}, { role: 'viewer' }));
        assert.ok(await button(/^Identify/).isDisabled());
        assert.equal(await pane.getByRole('button', { disabled: false }).count(), 0);
        const before = await calls();
        await page.evaluate(() => pane.invoke('identify'));
        assert.equal(await dialog.count(), 0);
        assert.deepEqual(await calls(), before);
        await page.evaluate(() => change({}, { denied: true }));
        assert.doesNotMatch(await pane.innerText(), /USB A|sample|Password required/);
        await page.evaluate(() => pane.destroy());
        assert.equal(await pane.count(), 0);
        return png;
      });
    if (process.env.IDENTITY_PROOF) fs.writeFileSync(process.env.IDENTITY_PROOF, proof, { flag: 'wx' });
  });
}
