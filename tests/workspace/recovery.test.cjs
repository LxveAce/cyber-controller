'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
const base = 'pages/analyze/recovery';
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const manifest = JSON.parse(read(base + '.json'));
const recovery = require(path.join(workspace, base + '.js'));
const snapshot = { version: 1, commands: manifest.commands, revision: 'sample', disabled: {} };
const access = { context: 'recovery', role: 'operator', host: 'browser',
  capabilities: { fixture: true, madeHere: true, picker: true } };

test('Analyze / Recovery keeps all commands in the fixture registry', () => {
  const routes = JSON.parse(read('kit/routes.json'));
  assert.equal(routes.anchors.crack, manifest.slug);
  assert.equal(manifest.page, 'recovery');
  const registry = createRegistry(snapshot, recovery.catalog);
  for (const command of registry.commands) {
    assert.equal(command.page, 'recovery');
    assert.ok(registry.reason(command.id, { ...access, capabilities: { ...access.capabilities, fixture: false } }));
    if (command.id !== 'recovery.view') {
      assert.ok(registry.reason(command.id, { ...access, role: 'viewer' }));
    }
    if (!['READ', 'STOP'].includes(command.dangerClass[0])) {
      assert.equal(command.confirmation, 'required');
    }
  }
  for (const [id, risk] of Object.entries({ recover: 'WRITES', install: 'WRITES', enable: 'WRITES',
    exclusion: 'ADMIN', download: 'WRITES', export: 'SHARES', removeCapture: 'ERASES',
    removeList: 'ERASES', stop: 'STOP', cancel: 'STOP' })) {
    assert.ok(registry.commands.find(c => c.id === 'recovery.' + id).dangerClass.includes(risk));
  }
  for (const key of ['madeHere', 'picker']) {
    assert.ok(registry.reason('recovery.browse', { ...access, capabilities: { ...access.capabilities, [key]: false } }));
  }
});

test('file preview accepts metadata only and never returns a name or path', () => {
  for (const ext of ['pcapng', 'pcap', 'cap', 'hc22000']) {
    const file = { name: 'private.' + ext.toUpperCase(), size: 12, get path() { assert.fail(); } };
    assert.deepEqual(recovery.preview(file, 'capture'), { format: ext, bytes: 12 });
  }
  for (const name of ['private.cap.exe', 'AUX.cap', 'folder/private.cap', '..\\private.cap',
    'C:private.cap', '.cap', 'a\u202e.cap']) {
    assert.ok(recovery.preview({ name, size: 12 }, 'capture').error);
  }
  assert.ok(recovery.preview({ name: 'empty.pcap', size: 0 }, 'capture').error);
  assert.ok(recovery.preview({ name: 'sample.txt', size: 1 }, 'wordlist').bytes);
});

function specimen() {
  const styles = ['kit/frame.css', 'kit/tokens.css', base + '.css'].map(read);
  const scripts = ['kit/frame.js', 'kit/routes.js', 'kit/registry.js', 'pages/analyze/offline.js', base + '.js'].map(read);
  const html = read('shell.html')
    .replace(/{% if boot %}[^]*?{% endif %}/, () => '<style>' + styles.join('\n') + '</style>')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if not boot %}.*{% endif %}/, '')
    .replace(/{% if standalone %}.*{% endif %}/, ' data-workspace')
    .replace('</body>', () => '<script>' + scripts.join(';\n') +
      ';window.sample = ' + JSON.stringify({ snapshot, access }) + ';</script></body>');
  return {
    html, fixtures: {},
    mount(harness) {
      const initial = { documentId: 'sample', revision: 1, session: 'Synthetic data',
        page: 'Recovery', breadcrumb: 'Analyze / Recovery', connected: false, document: {} };
      WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
      document.querySelector('.stage').textContent = 'Analyze';
      window.openSample = (overrides = {}) => {
        window.view?.destroy();
        const registry = CCCommandRegistry.createRegistry(sample.snapshot, CCRecovery.catalog);
        window.view = WorkspaceRoutes.mountComponent(CCRecovery, document.querySelector('#document'), {
          ...initial, ...sample.access, registry, ...overrides,
          invoke() { throw Error('Unexpected dispatch'); }
        });
      };
      openSample();
    }
  };
}

function overflow() {
  return [...document.querySelectorAll('html, body, main, #document, .recovery, .recovery section, .recovery button')]
    .filter(el => el.scrollWidth > el.clientWidth).map(el => el.className || el.tagName);
}

const proof = process.env.RECOVERY_PROOF;
test('offline shell checks private selection, consent, keyboard and unavailable tools',
  { skip: !proof && !process.env.RECOVERY_HEADLESS }, async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const png = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, specimen(), async page => {
      const root = page.locator('.recovery');
      const action = id => root.locator('[data-command="recovery.' + id + '"]');
      const consent = root.getByRole('checkbox', { name: /explicitly authorized/ });
      const dialog = root.getByRole('dialog');
      const press = key => page.keyboard.press(key);
      const file = name => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.alloc(128) });
      assert.match(await root.innerText(), /fixture/i);
      assert.ok(await action('recover').isDisabled());
      await action('browse').focus();
      const [chooser] = await Promise.all([page.waitForEvent('filechooser'), press('Enter')]);
      await chooser.setFiles(file('private.pcapng'));
      assert.match(await root.innerText(), /PCAPNG.*128 bytes/);
      assert.equal(await root.locator('input[type=file]').first().inputValue(), '');
      await consent.focus();
      await press('Space');
      assert.ok(await action('recover').isEnabled());
      await press('Tab');
      assert.ok(await action('recover').evaluate(el => el.matches(':focus-visible')));
      await press('Enter');
      assert.ok(await dialog.getByRole('button', { name: 'Cancel' }).evaluate(el => el.matches(':focus')));
      await press('Shift+Tab');
      assert.ok(await dialog.getByRole('button', { name: 'STOP ALL' }).evaluate(el => el.matches(':focus')));
      await press('Shift+Tab');
      assert.ok(await dialog.getByRole('button', { name: 'Check availability' }).evaluate(el => el.matches(':focus')));
      await press('Escape');
      assert.ok(await action('recover').evaluate(el => el.matches(':focus')));
      assert.ok(!await consent.isChecked());
      await consent.check();
      await action('recover').click();
      await dialog.getByRole('button', { name: 'Check availability' }).click();
      assert.match(await root.getByRole('log').innerText(), /unavailable.*No run started/i);
      assert.ok(!await consent.isChecked());
      assert.doesNotMatch(await root.innerHTML(), /private\.pcapng/);
      assert.deepEqual(await page.evaluate(overflow), []);
      const image = await page.screenshot();
      await consent.check();
      await root.locator('input[type=file]').first().setInputFiles(file('bad.exe'));
      assert.ok(!await consent.isChecked());
      assert.match(await root.innerText(), /Unsupported/);
      assert.doesNotMatch(await root.innerText(), /128 bytes/);
      await root.locator('input[type=file]').first().setInputFiles(file('valid.cap'));
      await consent.check();
      await root.getByLabel('Crack engine').selectOption({ index: 1 });
      assert.ok(!await consent.isChecked());
      await action('tools').click();
      assert.ok(await action('exclusion').isDisabled());
      await action('own').click();
      await root.locator('input[type=file]').last().setInputFiles(file('hidden.txt'));
      await action('add').press('Enter');
      assert.doesNotMatch(await root.innerHTML(), /hidden\.txt/);
      await action('removeList').click();
      assert.match(await dialog.innerText(), /Remove installed wordlist/);
      await press('Escape');
      const saved = root.getByLabel('Captured Handshakes', { exact: true });
      await saved.selectOption({ index: 1 });
      assert.match(await root.innerText(), /Recovered \(key withheld\)/);
      const capture = root.locator('input[type=file]').first();
      await capture.setInputFiles(file('local.cap'));
      assert.doesNotMatch(await root.innerText(), /Recovered \(key withheld\)/);
      await consent.check();
      await capture.dispatchEvent('cancel');
      assert.ok(!await consent.isChecked());
      assert.match(await root.innerText(), /Selection cancelled/);
      await saved.selectOption({ index: 2 });
      assert.match(await root.innerText(), /No match/);
      await action('export').click();
      await dialog.getByRole('button', { name: 'Preview CSV' }).click();
      assert.match(await root.getByRole('log').innerText(), /03,Handshake,State unknown/);
      await consent.check();
      await action('recover').click();
      await press('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      assert.ok(!await consent.isChecked());
      assert.ok(await page.locator('#receipts').isVisible());
      await action('removeCapture').click();
      assert.match(await dialog.innerText(), /source file/i);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 2, role: 'viewer' }));
      assert.equal(await dialog.count(), 0);
      assert.equal(await root.locator('input').count(), 0);
      await page.evaluate(() => view.update({ documentId: 'sample', revision: 1, role: 'operator' }));
      assert.equal(await action('browse').count(), 0);
      await page.evaluate(() => openSample({ capabilities: { fixture: true, madeHere: false, picker: true } }));
      assert.ok(await action('browse').isDisabled());
      await page.evaluate(() => openSample({ role: 'guest' }));
      assert.match(await root.innerText(), /Access denied/);
      await page.evaluate(() => openSample({ capabilities: {} }));
      assert.equal(await root.locator('button').count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.count(), 0);
      return image;
    });
    for (const [width, theme, density] of [[980, 'light', 'compact'], [640, 'dark', 'touch'], [480, 'dark', 'default']]) {
      await withOfflinePage(browser, { viewport: { width, height: 450 }, deviceScaleFactor: 2,
        forcedColors: width === 480 ? 'active' : 'none' }, specimen(), async page => {
        await page.evaluate(data => Object.assign(document.body.dataset, data), { theme, density });
        for (const id of ['tools', 'own', 'catalog']) {
          await page.locator('[data-command="recovery.' + id + '"]').click();
        }
        assert.deepEqual(await page.evaluate(overflow), []);
      });
    }
    if (proof) {
      fs.mkdirSync(path.dirname(proof), { recursive: true });
      fs.writeFileSync(proof, png, { flag: 'wx' });
    }
  });
