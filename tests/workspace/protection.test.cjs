'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const protection = require(path.join(workspace, 'pages/devices/protection.js'));
const manifest = require(path.join(workspace, 'pages/devices/protection.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const folders = require(path.join(workspace, 'kit/host-adapters.json')).commands.find(c => c.id === 'host.pickFolder');
const snapshot = { version: manifest.version, revision: 'sample', commands: [...manifest.commands, folders], disabled: {} };
const catalog = {
  pages: ['protection', 'inventory'], contexts: ['document', 'folderPath'], roles: ['operator', 'viewer'],
  handlers: ['protection.ordinary', 'protection.steps', 'protection.setup', 'protection.provision', 'host.pickFolder'],
  capabilities: [],
};
const local = { role: 'operator', host: 'qtwebengine', connected: true, madeHere: true, localOnly: true,
  context: 'document', documentId: 'review', revision: 1 };

test('registry keeps setup and provisioning separate and restricts each action to operators', () => {
  const registry = createRegistry(snapshot, catalog);
  assert.equal(manifest.page, 'protection');
  assert.deepEqual(registry.commands.map(c => c.id), catalog.handlers);
  for (const item of manifest.commands) {
    assert.equal(registry.reason(item.id, local), null);
    assert.ok(registry.reason(item.id, { ...local, role: 'viewer' }));
    assert.equal(item.handler, item.id);
    assert.equal(item.confirmation, item.dangerClass.includes('READ') ? 'none' : 'required');
  }
  const setup = { id: 'protection.setup', registryRevision: registry.revision,
    documentId: local.documentId, revision: 1, request: {} };
  assert.deepEqual(registry.resolve(setup, local).dangerClass, ['ADMIN']);
  assert.throws(() => registry.resolve({ ...setup, revision: 0 }, local), /stale/);
  assert.throws(() => registry.resolve({ ...setup, id: 'protection.provision' }, local), /request/);
  const provision = registry.commands.find(c => c.id === 'protection.provision');
  assert.deepEqual(provision.dangerClass, ['ADMIN', 'WRITES', 'ERASES']);
  assert.deepEqual(provision.outputs[0].redact, ['password', 'out_dir', 'build_dir']);
});

test('local setup needs affirmative host evidence and both backend methods', () => {
  const context = { ...local, setupBundle: { preflight() {}, provision() {} } };
  assert.equal(protection.availability(context), '');
  for (const key of ['madeHere', 'localOnly', 'connected']) {
    for (const bad of [false, undefined, 'true']) assert.ok(protection.availability({ ...context, [key]: bad }));
  }
  assert.match(protection.availability({ ...context, denied: true }), /denied/);
  assert.match(protection.availability(local), /unavailable/);
  assert.match(protection.availability({ ...local, setupBundle: { provision() {} } }), /unavailable/);
});

test('only explicit creation reports Done, and no receipt verifies a board flash', () => {
  const draft = { build_dir: 'sample' };
  const done = { status: 'ok', created: true, preview: false, missing: 0 };
  for (const reply of [null, {}, { status: 'ok' }, { created: true }]) {
    assert.match(protection.receipt(reply, draft), /unknown/);
  }
  for (const status of ['failed', 'refused', 'unavailable']) {
    const message = protection.receipt({ ...done, status, error: 'private detail' }, draft);
    assert.match(message, new RegExp(status));
    assert.doesNotMatch(message, /private detail|Done/);
  }
  assert.match(protection.receipt(done, draft), /Done.*No board was flashed/);
  assert.match(protection.receipt({ ...done, missing: 1 }, draft), /not flashable/);
  assert.match(protection.receipt(done, { build_dir: '', armed: true, brick: true }), /preview.*ARM.*T2/);
});

if (process.env.PROTECTION_PROOF) test('offline workspace reviews, refusals, keyboard and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const viewport = { width: 1366, height: 768 };
  const png = await withOfflinePage(browser, { viewport }, { html, fixtures: {}, mount() {} }, async page => {
    for (const name of ['kit/tokens', 'kit/frame', 'pages/devices/protection']) {
      await page.addStyleTag({ content: read(name + '.css') });
    }
    for (const name of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/host-adapters', 'pages/devices/protection']) {
      await page.addScriptTag({ content: read(name + '.js') });
    }
    await page.evaluate(({ local, snapshot, catalog }) => {
      const initial = { ...local, page: 'Protection', breadcrumb: 'Devices / Protection',
        session: 'Offline sample', firmware: 'ESP32 Marauder', devices: [], jobs: [], safety: { sure: false },
        authenticationRequired: false };
      const frame = WorkspaceFrame.mount(document, { initial, fetch: async () => ({
        status: 200, json: async () => ({ boards: [] }),
      }) });
      const registry = CCCommandRegistry.createRegistry(snapshot, catalog);
      window.events = [];
      window.resolved = [];
      window.writes = [];
      window.checks = 0;
      window.answer = { status: 'ready', owner: true };
      window.ccbridge = { pickFolder(kind, draft, done) { done('sample-' + kind); } };
      const service = {
        async preflight() {
          window.checks++;
          if (window.delay) return new Promise(resolve => { window.finish = resolve; });
          return window.answer;
        },
        async provision(scope, draft, value) {
          if (value !== 'synthetic') throw Error('Missing test value');
          window.writes.push({ scope, draft });
          return { status: 'ok', created: true, preview: true };
        },
      };
      let revision = initial.revision;
      const context = { ...initial, registry: { ...registry, resolve(event, current) {
        window.resolved.push(event);
        return registry.resolve(event, current);
      } }, emit: event => window.events.push(event), requestStop: frame.requestStop };
      window.view = WorkspaceRoutes.mountComponent(CCProtection, document.querySelector('#document'), context);
      window.change = extra => view.update({ ...context, setupBundle: service, revision: ++revision, ...extra });
    }, { local, snapshot, catalog });

    const area = page.locator('.protection');
    const dialog = area.getByRole('dialog');
    const button = (name, parent = area) => parent.getByRole('button', { name, exact: true });
    const field = name => area.getByLabel(name, { exact: true });
    const steps = button('Show setup preparation steps');
    const setup = button("Dead Man's Switch Setup · ADMIN");
    const provision = button('Provision Bundle · ADMIN + WRITES + ERASES');
    const status = () => area.getByRole('status').innerText();
    const change = extra => page.evaluate(extra => change(extra), extra);
    const key = name => page.keyboard.press(name);
    const focus = node => node.evaluate(el => document.activeElement === el && el.matches(':focus-visible'));
    const approveSetup = async () => {
      await setup.click();
      await button("Dead Man's Switch Setup", dialog).click();
    };
    const fit = async () => {
      assert.deepEqual(await area.evaluate(root => {
        const nodes = [document.documentElement, document.querySelector('main'), root, ...root.querySelectorAll('*')];
        return nodes.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.id || el.className || el.tagName);
      }), []);
    };

    await steps.click();
    assert.match(await status(), /Provisioning unavailable/);
    assert.equal(await setup.isDisabled(), true);
    assert.equal(await area.locator('input').count(), 0);
    await change({ madeHere: false });
    await steps.click();
    assert.match(await status(), /this computer/);
    assert.equal(await setup.isDisabled(), true);
    await change({ role: 'viewer', firmware: 'private selection' });
    assert.match(await area.innerText(), /Access denied/);
    assert.doesNotMatch(await area.textContent(), /private selection/);
    await change({ authenticationRequired: true });
    assert.equal(await area.getByRole('link').getAttribute('href'), '/work/devices/inventory?pane=identity');
    await button('Continue with ordinary flash').click();
    assert.deepEqual(await page.evaluate(() => events.map(e => e.choice)), ['ordinary']);
    await change({});
    await button('Cancel').click();
    assert.match(await status(), /Cancelled/);
    await change({});
    await steps.focus();
    await key('Enter');
    assert.ok(await focus(setup));
    await key('Space');
    assert.ok(await focus(button('Cancel', dialog)));
    await key('Shift+Tab');
    assert.ok(await focus(button('STOP ALL', dialog)));
    await key('Shift+Tab');
    assert.ok(await focus(button("Dead Man's Switch Setup", dialog)));
    await key('Escape');
    assert.ok(await focus(setup));
    assert.equal(await page.evaluate(() => checks), 0);

    await page.evaluate(() => { window.answer = { status: 'ready', owner: false }; });
    await approveSetup();
    assert.match(await status(), /Preflight refused/);
    assert.equal(await area.locator('input').count(), 0);
    await page.evaluate(() => { window.answer = { status: 'ready', owner: true }; window.delay = true; });
    await approveSetup();
    await change({});
    await page.evaluate(() => { window.delay = false; window.finish(window.answer); });
    assert.equal(await area.locator('input').count(), 0);

    await steps.click();
    await approveSetup();
    assert.equal(await field('Password').getAttribute('type'), 'password');
    await field('Variant').selectOption('guardian');
    assert.deepEqual(await field('Flash size').locator('option').allTextContents(), ['8MB', '16MB']);
    await field('Chip').selectOption('esp32s3');
    await button('Bundle output directory').click();
    assert.equal(await field('Bundle out').inputValue(), 'sample-out_dir');
    await button('Firmware build directory').click();
    assert.equal(await field('Firmware build dir').inputValue(), 'sample-build_dir');
    await field('Attempts before wipe').focus();
    await key('Tab');
    await fit();
    const proof = await page.screenshot();
    for (const width of [1024, 640, 375]) {
      await page.setViewportSize({ width, height: 720 });
      await fit();
    }
    await page.setViewportSize(viewport);
    await provision.click();
    assert.match(await status(), /Passwords/);
    await field('Password').fill('synthetic');
    await field('Confirm').fill('synthetic');
    await field('Show password').check();
    assert.equal(await field('Confirm').getAttribute('type'), 'text');
    await field('Show password').uncheck();
    await area.getByRole('checkbox', { name: /ARM this board/ }).check();
    await area.getByRole('checkbox', { name: /Brick boot/ }).check();
    await provision.click();
    assert.ok(await button('Cancel', dialog).evaluate(el => el === document.activeElement));
    assert.match(await dialog.innerText(), /Confirm ARM.*ERASES/s);
    assert.match(await dialog.innerText(), /permanently/);
    assert.doesNotMatch(await dialog.innerText(), /synthetic/);
    await key('Control+Shift+F12');
    assert.equal(await dialog.count(), 0);
    assert.equal(await area.locator('input').count(), 0);
    assert.equal(await page.evaluate(() => writes.length), 0);

    const review = async () => {
      await approveSetup();
      await field('Password').fill('synthetic');
      await field('Confirm').fill('synthetic');
      await provision.click();
    };
    await review();
    await page.evaluate(() => { window.answer = { status: 'refused' }; });
    await button('Provision Bundle', dialog).click();
    assert.match(await status(), /Preflight refused/);
    assert.equal(await page.evaluate(() => writes.length), 0);
    await page.evaluate(() => { window.answer = { status: 'ready', owner: true }; });
    await review();
    await button('Provision Bundle', dialog).click();
    assert.match(await status(), /Done.*preview.*not flashable/);
    assert.equal(await page.evaluate(() => writes.length), 1);
    assert.equal(await area.locator('input').count(), 0);
    assert.doesNotMatch(await page.evaluate(() => JSON.stringify([events, resolved])), /synthetic|sample-out_dir|sample-build_dir/);
    await review();
    await change({ denied: true });
    assert.equal(await dialog.count(), 0);
    assert.equal(await area.locator('input').count(), 0);
    assert.equal(await page.evaluate(() => writes.length), 1);
    await page.evaluate(() => view.destroy());
    assert.equal(await area.count(), 0);
    return proof;
  });
  fs.writeFileSync(process.env.PROTECTION_PROOF, png, { flag: 'wx' });
});
