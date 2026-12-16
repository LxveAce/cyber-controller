'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
const base = 'pages/reports/drive-report';
const report = require(path.join(workspace, base));
const manifest = JSON.parse(read(base + '.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry'));
const snapshot = { version: 1, revision: 'sample', disabled: {}, commands: manifest.commands };
const access = { context: manifest.slug, role: 'viewer', host: 'browser', capabilities: { fixture: true } };

test('Drive reports require read access and a synthetic fixture', () => {
  const routes = JSON.parse(read('kit/routes.json'));
  assert.equal(routes.subtabs['drive-report'], manifest.slug);
  assert.ok(routes.stages.find(stage => stage.id === 'reports').pages.some(p => p.slug === manifest.slug));
  const registry = createRegistry(snapshot, report.catalog);
  assert.deepEqual(registry.commands.map(c => c.label).sort(),
    ['Cancel', 'Compare sessions', 'Read report', 'Refresh sessions', 'Report']);
  for (const command of registry.commands) {
    assert.deepEqual(command.dangerClass, ['READ']);
    for (const host of ['browser', 'webview', 'qtwebengine']) {
      for (const role of ['operator', 'viewer']) {
        assert.equal(registry.reason(command.id, { ...access, role, host }), null);
      }
    }
    assert.ok(registry.reason(command.id, { ...access, capabilities: {} }));
    assert.ok(registry.reason(command.id, { ...access, role: 'guest' }));
  }
});

test('saved comparison is directional and has no share without a baseline', () => {
  const forward = report.fixtureGet('/api/drive/compare?a=morning&b=evening');
  const reverse = report.fixtureGet('/api/drive/compare?a=evening&b=morning');
  assert.equal(forward.state, 'ok');
  assert.ok(forward.bands.some(b => b.regression));
  for (const [i, band] of forward.bands.entries()) {
    assert.equal(band.a, reverse.bands[i].b);
    assert.equal(band.union, band.a + band.b - band.shared);
    assert.equal(band.shared_fraction, band.a ? band.shared / band.a : null);
  }
  assert.equal(forward.bands.at(-1).shared_fraction, null);
  assert.equal(report.fixtureGet('/api/drive/compare?a=morning&b=archive').state, 'missing');
});

test('a partial WiGLE part has usable rows and unknown speed', () => {
  const part = report.fixtureGet('/api/drive/sessions/morning/report?part=1');
  assert.equal(part.state, 'damaged');
  assert.ok(part.rows > 0 && part.damaged_rows > 0);
  assert.equal(part.journey.top_kmh, null);
  assert.equal(report.fixtureGet('/api/drive/sessions/archive/report').state, 'missing');
});

function specimen() {
  const css = ['kit/frame.css', 'kit/tokens.css', base + '.css'].map(read).join('\n');
  const scripts = ['kit/frame.js', 'kit/routes.js', 'kit/registry.js', base + '.js'].map(read).join(';\n');
  const html = read('shell.html')
    .replace(/{% if boot %}[^]*?{% endif %}/, () => '<style>' + css + '</style>')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace(/{% if not boot %}.*{% endif %}/, '')
    .replace(/{% if standalone %}.*{% endif %}/, '')
    .replace('</body>', () => '<script>' + scripts + ';window.sample=' +
      JSON.stringify({ access, snapshot }) + ';</script></body>');
  return {
    html, fixtures: {},
    mount(harness) {
      const initial = { documentId: 'saved', revision: 1, session: 'Synthetic data', page: 'Drive',
        breadcrumb: 'Reports / Drive', connected: false, document: {} };
      WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
      document.querySelector('.stage').textContent = 'Reports';
      const registry = CCCommandRegistry.createRegistry(sample.snapshot, CCDriveReport.catalog);
      window.view = WorkspaceRoutes.mountComponent(CCDriveReport, document.querySelector('#document'), {
        ...initial, ...sample.access, registry, invoke() { throw Error('Unexpected dispatch'); }
      });
    }
  };
}

const proof = process.env.DRIVE_REPORT_PROOF;
test('keyboard selection, cancellation, unavailable records and responsive results',
  { skip: !proof && !process.env.DRIVE_REPORT_HEADLESS }, async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const options = { locale: 'en-US', viewport: { width: 1280, height: 800 } };
    const png = await withOfflinePage(browser, options, specimen(), async page => {
      const root = page.locator('.drive-report');
      const select = name => root.getByRole('combobox', { name, exact: true });
      const a = select('Session A');
      const part = select('WiGLE part');
      const b = select('Compare with B');
      const button = name => root.getByRole('button', { name, exact: true });
      const key = name => page.keyboard.press(name);
      const width = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, body, main, #document, .drive-report, .drive-report *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth).map(el => el.tagName)), []);
      const status = root.getByRole('status');
      assert.match(await root.innerText(), /Synthetic fixture/);
      await a.focus();
      await key('Tab');
      assert.ok(await part.evaluate(el => el.matches(':focus-visible')));
      await key('ArrowDown');
      assert.equal(await part.inputValue(), '1');
      await key('Tab');
      assert.ok(await b.evaluate(el => el.matches(':focus-visible')));
      await key('Tab');
      await key('Enter');
      assert.match(await status.innerText(), /damaged/i);
      for (const name of ['Overview', 'Security', 'Signal', 'Journey', 'Findings']) {
        assert.equal(await root.getByRole('heading', { name, exact: true }).count(), 1);
      }
      assert.match(await root.innerText(), /Partial journey/);
      assert.match(await root.innerText(), /Unknown/);
      await width();
      await key('Shift+Tab');
      await key('ArrowDown');
      assert.equal(await b.inputValue(), 'evening');
      assert.ok(await part.isDisabled());
      assert.equal(await part.inputValue(), '');
      await key('Tab');
      assert.ok(await button('Compare sessions').evaluate(el => el.matches(':focus-visible')));
      await key('Enter');
      assert.match(await root.innerText(), /Wi-Fi comparison/);
      assert.match(await root.innerText(), /Fewer networks in B/);
      const comparison = root.getByRole('table', { name: 'Wi-Fi comparison' });
      assert.deepEqual(await comparison.getByRole('row', { name: /^Share of A in B/ })
        .getByRole('cell').allTextContents(), ['58.3%', '75%', 'Unknown']);
      assert.deepEqual(await comparison.getByRole('row', { name: /^A 12/ })
        .getByRole('cell').allTextContents(), ['12', '8', '0']);
      assert.doesNotMatch(await root.innerText(), /Partial journey/);
      await width();
      const image = await page.screenshot();
      await page.setViewportSize({ width: 390, height: 740 });
      await width();
      await a.selectOption('archive');
      await button('Read report').click();
      assert.match(await status.innerText(), /unavailable/i);
      assert.doesNotMatch(await root.innerText(), /Wi-Fi comparison/);
      await button('Refresh sessions').click();
      await a.selectOption('morning');
      await button('Read report').click();
      assert.match(await root.innerText(), /Whole session/);
      await width();
      await page.evaluate(() => view.update({ documentId: 'saved', revision: 2,
        fixtureGet(path, signal) {
          if (path.includes('/report')) return new Promise(resolve => {
            window.pendingSignal = signal;
            window.finish = () => resolve(CCDriveReport.fixtureGet(path));
          });
          return CCDriveReport.fixtureGet(path);
        }
      }));
      await button('Read report').click();
      await button('Cancel').click();
      await page.evaluate(() => finish());
      assert.ok(await page.evaluate(() => pendingSignal.aborted));
      assert.match(await status.innerText(), /cancelled/i);
      assert.doesNotMatch(await root.innerText(), /Overview/);
      await button('Read report').click();
      await a.selectOption('evening');
      await page.evaluate(() => finish());
      assert.doesNotMatch(await root.innerText(), /Overview/);
      await page.evaluate(() => view.update({ documentId: 'saved', revision: 2, capabilities: {} }));
      assert.equal(await a.inputValue(), 'evening');
      await page.evaluate(() => view.update({ documentId: 'saved', revision: 3,
        fixtureGet() { return { rows: [], next_cursor: 0 }; }
      }));
      assert.match(await status.innerText(), /No saved sessions/);
      assert.ok(await button('Read report').isDisabled());
      await page.evaluate(() => view.update({ documentId: 'saved', revision: 4,
        fixtureGet() { throw Error('Synthetic read failure'); }
      }));
      assert.match(await status.innerText(), /Unable to read/);
      assert.ok(await button('Refresh sessions').isEnabled());
      await page.evaluate(() => view.update({ documentId: 'saved', revision: 5, capabilities: {} }));
      assert.equal(await root.locator('select, button').count(), 0);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.count(), 0);
      return image;
    });
    if (proof) fs.writeFileSync(proof, png);
  });
