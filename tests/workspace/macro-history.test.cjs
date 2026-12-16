'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.resolve(__dirname, '../../src/ui/web/workspace');
const pane = 'pages/operate/macro-history';
const history = require(path.join(dir, pane + '.js'));
const manifest = require(path.join(dir, pane + '.json'));
const routes = require(path.join(dir, 'kit/routes.json'));
const { createRegistry } = require(path.join(dir, 'kit/registry.js'));
const catalog = { pages: ['macros'], roles: ['operator', 'viewer'], contexts: ['document'],
  handlers: manifest.commands.map(c => c.id), capabilities: ['fixture'] };
const snapshot = { version: 1, revision: 'catalog-1', commands: manifest.commands, disabled: {} };

function sample() {
  const steps = [
    { command: 'private-line', masked_command: 'Read sample status', delay_ms: 0,
      masked_response: 'Ready', status: 'confirmed' },
    { command: 'private-line', masked_command: 'Sample input [masked]', delay_ms: 250,
      expected_response: 'private-response', status: 'sent' },
    { command: 'private-line', delay_ms: 500, expected_response: '', status: 'uncertain' },
    { masked_command: 'Finish sample', delay_ms: 100, expected_response: '', status: 'unsent' },
  ];
  const run = { id: 'Run 24', macro: 'Timing check', port: 'Demo A', speed: 1,
    started: '12:04:10 UTC', ended: '12:04:11 UTC', sent: 2, confirmed: 1, dropped: 0,
    danger: 'lab-only', steps, progress: { step: 2, total: 4, message: 'private-line' },
    done: { success: false, message: 'private-response' }, variables: { CHANNEL: 'private-value' } };
  const macro = { id: 'sample', name: 'Timing check', device_protocol: 'Sample', secured: true,
    danger: 'lab-only', steps: steps.map(({ status, ...step }) => step) };
  return {
    synthetic: true, selected: 'sample', port: 'Demo A',
    ports: [{ port: 'Demo A', connected: true }, { port: 'Demo B', connected: false }],
    macros: [macro, { id: 'bad', name: 'Unreadable sample', error: 'private-line' }],
    files: [{ id: 'draft', name: 'Reviewed sample' }],
    history: [run, { id: 'Run 23', macro: 'Timing check', status: 'cancelled', steps: [] }],
  };
}

test('History belongs to Macros and all commands require the preview registry', () => {
  const operate = routes.stages.find(s => s.id === 'operate');
  assert.equal(operate.pages.find(p => p.slug === manifest.page).panes.history, manifest.slug);
  const registry = createRegistry(snapshot, catalog);
  const current = { context: 'document', host: 'browser', role: 'operator', capabilities: { fixture: true } };
  assert.deepEqual(registry.commands.map(c => c.label), ['Load File...', 'Delete', 'Refresh List',
    'Refresh', 'Record', 'Stop', 'Play', 'Play', 'Play', 'Save']);
  for (const command of registry.commands) {
    assert.equal(command.page, 'macros');
    assert.equal(command.id, command.handler);
    assert.equal(registry.reason(command.id, current), null);
    assert.ok(registry.reason(command.id, { ...current, capabilities: {} }));
    assert.equal(!registry.reason(command.id, { ...current, role: 'viewer' }), command.dangerClass[0] === 'READ');
  }
  assert.deepEqual(registry.commands.filter(c => c.label === 'Play').map(c => c.qualifiers),
    [[], ['lab-only'], ['illegal-tx']]);
  assert.deepEqual(registry.commands.find(c => c.label === 'Delete').dangerClass, ['ERASES']);
  assert.deepEqual(registry.commands.find(c => c.label === 'Stop').dangerClass, ['STOP']);
});

test('only masked step fields reach the grid, including copy and filter data', () => {
  const run = sample().history[0];
  const rows = history.rows(run.steps);
  assert.doesNotMatch(JSON.stringify(rows), /private-/);
  assert.equal(rows[0].delay, 0);
  assert.equal(rows[1].response, 'Masked');
  assert.equal(rows[2].command, 'Masked');
  assert.deepEqual(rows.map(r => r.result), ['Confirmed', 'Sent', 'Uncertain write', 'Not sent']);
  assert.equal(history.rows([{}])[0].delay, null);
});

test('legacy progress starts at zero and unknown or uncertain steps stay explicit', () => {
  const run = sample().history[0];
  assert.equal(history.progress(run), 'Step 3 of 4');
  assert.equal(history.progress({ progress: { step: 0, total: 1 } }), 'Step 1 of 1');
  for (const step of [-1, 1, undefined]) {
    assert.equal(history.progress({ progress: { step, total: 1 } }), 'Step unknown');
  }
  assert.match(history.outcome(run), /Uncertain write/);
  assert.equal(history.outcome({ done: { success: true } }), 'Playback complete');
  assert.equal(history.outcome({ done: { success: false } }), 'Playback failed');
  assert.equal(history.outcome({ status: 'cancelled', done: { success: false } }), 'Playback cancelled');
  assert.equal(history.outcome({ status: 'stopping' }), 'Stopping · cancellation requested');
  assert.equal(history.outcome({ message: 'private-message' }), 'State unknown');
});

if (process.env.MACRO_HISTORY_PROOF) {
  test('offline shell masks history, reviews actions, cancels and rejects stale results', async t => {
    const { chromium } = require('playwright-core');
    const { withOfflinePage } = require('./headless.cjs');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
      args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const read = file => fs.readFileSync(path.join(dir, file), 'utf8');
    const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
      .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
    const png = await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } },
      { html, fixtures: {}, mount() {} }, async page => {
        for (const file of ['kit/tokens', 'kit/frame', 'kit/grid', pane]) {
          await page.addStyleTag({ content: read(file + '.css') });
        }
        for (const file of ['kit/registry', 'kit/routes', 'kit/frame', 'kit/grid', pane]) {
          await page.addScriptTag({ content: read(file + '.js') });
        }
        await page.evaluate(({ catalog, snapshot, fixture }) => {
          const start = { documentId: 'sample', revision: 1, host: 'browser', role: 'operator',
            session: 'Offline simulation', connected: true, page: 'Macros',
            breadcrumb: 'Operate / Macros / History', devices: [], document: {} };
          const frame = WorkspaceFrame.mount(document, {
            fetch: async () => ({ status: 503, json: async () => ({ error: 'Simulation only' }) }),
          });
          let revision = 1;
          frame.update(start);
          document.querySelector('.stage').hidden = true;
          const heading = document.createElement('h3');
          heading.textContent = 'Operate';
          document.querySelector('#page-name').before(heading);
          window.calls = [];
          window.queried = [];
          window.view = WorkspaceRoutes.mountComponent(CCMacroHistory, document.querySelector('#document'), {
            ...start, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            requestStop: frame.requestStop,
            emit(event) {
              if (event.type === 'status') frame.update({ ...start, revision: ++revision,
                document: { shown: event.matched, total: event.total, selected: event.selected,
                  dropped: event.dropped } });
            },
            queryFixture(url, query, rows) {
              if (url !== '/api/work/query') throw Error('Unexpected query');
              queried.push({ query, rows });
              return { revision: query.revision, requestRevision: query.requestRevision, valid: true,
                page: rows, total: rows.length, matched: rows.length, nextCursor: null };
            },
            simulate(event) {
              calls.push(event);
              if (window.hold) return new Promise(resolve => window.finish = resolve);
              return window.reply;
            },
          });
        }, { catalog, snapshot, fixture: sample() });
        const area = page.locator('.macro-history');
        const button = name => area.getByRole('button', { name, exact: true });
        const dialog = area.getByRole('dialog');
        const play = button('Play · TX · lab-only');
        const status = area.locator('.mh-notice');
        const key = name => page.keyboard.press(name);
        const focused = locator => locator.evaluate(el => el === document.activeElement);
        let revision = 1;
        const update = (fixture, role = 'operator') => page.evaluate(next => view.update(next),
          { documentId: 'sample', revision: ++revision, fixture, role });
        const fits = async () => assert.deepEqual(await area.evaluate(el =>
          [document.documentElement, el.closest('main'), el, ...el.querySelectorAll('*')]
            .filter(n => !n.closest('.cg-viewport') && n.clientWidth && n.scrollWidth > n.clientWidth)
            .map(n => n.className || n.tagName)), []);
        await area.locator('[role=gridcell][tabindex="0"]').focus();
        await key('ArrowRight');
        assert.equal(await focused(area.getByRole('gridcell', { name: 'Read sample status' })), true);
        await key('Space');
        await key('ArrowDown');
        assert.equal(await focused(area.getByRole('gridcell', { name: 'Sample input [masked]' })), true);
        assert.match(await area.innerText(), /Step 3 of 4/);
        assert.equal(await area.locator('.mh-facts div').filter({ hasText: 'Dropped' }).locator('dd').innerText(), '0');
        assert.doesNotMatch(await page.evaluate(() => JSON.stringify(queried) + document.body.innerHTML), /private-/);
        await fits();
        const proof = await page.screenshot();
        await area.getByRole('combobox', { name: 'Show', exact: true }).selectOption('Run 23');
        assert.equal(await area.getByRole('heading', { name: 'Playback cancelled' }).count(), 1);
        assert.equal(await page.evaluate(() => calls.length), 0);

        await area.getByLabel('TARGET_SSID:').fill('private-value');
        await area.getByRole('combobox', { name: 'Speed:' }).selectOption('2');
        await play.focus();
        await key('Enter');
        assert.equal(await focused(button('Cancel')), true);
        assert.match(await dialog.innerText(), /Arm this macro\?[\s\S]*TARGET_SSID/);
        assert.doesNotMatch(await dialog.innerText(), /private-/);
        await key('Escape');
        assert.equal(await focused(play), true);
        await key('Enter');
        await page.evaluate(() => document.dispatchEvent(new CustomEvent('deviceChanged')));
        assert.equal(await dialog.count(), 0);
        assert.equal(await play.isDisabled(), true);
        assert.match(await area.innerText(), /No Port/);
        await area.getByRole('combobox', { name: 'Port:' }).selectOption('Demo B');
        assert.match(await area.innerText(), /Not Connected/);
        await area.getByRole('combobox', { name: 'Port:' }).selectOption('Demo A');
        await play.click();
        await update(sample());
        assert.equal(await dialog.count(), 0);
        assert.equal(await page.evaluate(() => calls.length), 0);

        await area.getByLabel('CHANNEL:').fill('private-value');
        await play.click();
        await page.evaluate(() => window.reply = { status: 'started' });
        await key('Tab');
        await key('Enter');
        assert.equal(await status.textContent(), 'Playback started');
        assert.deepEqual(await page.evaluate(() => calls[0].request),
          { macro: 'sample', port: 'Demo A', speed: 1, inputs: 'CHANNEL' });
        assert.doesNotMatch(await page.evaluate(() => JSON.stringify(calls)), /private-/);

        const running = sample();
        running.active = 'Run 25';
        running.history.push({ id: running.active, status: 'running', port: 'Demo A' });
        await update(running);
        assert.equal(await play.isDisabled(), true);
        await page.evaluate(() => window.reply = { status: 'stopping' });
        await button('Stop').click();
        assert.equal(await page.evaluate(() => calls.at(-1).request.target), 'Run 25');
        assert.match(await status.textContent(), /Stopping/);
        assert.doesNotMatch(await status.textContent(), /stopped/i);

        await update(sample());
        await button('Delete · ERASES').click();
        assert.equal(await focused(button('Cancel')), true);
        await key('Enter');
        assert.equal(await page.evaluate(() => calls.length), 2);
        await button('Load File...').click();
        assert.equal(await dialog.getAttribute('aria-label'), 'Load Macro');
        await page.evaluate(() => window.reply = { error: 'private-line' });
        await button('Load').click();
        assert.match(await status.textContent(), /Load Error/);
        assert.equal(await button('Play · WRITES').isDisabled(), true);
        await update(sample());
        const recording = sample();
        recording.recording = { port: 'Demo A', steps: 0, dropped: 0 };
        await page.evaluate(reply => window.reply = reply,
          { status: 'recording', fixture: recording, revision: ++revision });
        await button('Record · WRITES').click();
        await dialog.getByRole('button', { name: 'Record · WRITES' }).click();
        assert.match(await area.innerText(), /Recording\.\.\. · Demo A · 0 steps · 0 dropped/);
        assert.equal(await play.isDisabled(), true);
        await page.evaluate(reply => window.reply = reply,
          { status: 'recorded', fixture: sample(), revision: ++revision });
        await button('Stop').click();
        assert.equal(await page.evaluate(() => calls.at(-1).request.target), 'recording');
        assert.equal(await status.innerText(), 'Recording stopped');
        await page.evaluate(() => window.reply = { error: 'private-message' });
        for (const label of ['Save · WRITES', 'Delete · ERASES']) {
          await button(label).click();
          await dialog.getByRole('button', { name: label }).click();
          assert.ok((await status.innerText()).startsWith(label.split(' ')[0] + ' Error'));
          assert.equal(await play.isEnabled(), true);
        }
        await page.evaluate(() => window.hold = true);
        await button('Refresh List').click();
        await update(sample(), 'viewer');
        await page.evaluate(() => finish({ status: 'saved' }));
        assert.equal(await status.textContent(), '');
        assert.equal(await area.locator('input[type=password]').count(), 0);
        assert.equal(await play.count(), 0);
        await update(sample());
        await page.setViewportSize({ width: 512, height: 480 });
        await fits();
        await play.click();
        await fits();
        await key('Control+Shift+F12');
        assert.equal(await dialog.count(), 0);
        await update({ synthetic: true, status: 'denied' });
        assert.match(await area.innerText(), /Access denied/);
        assert.doesNotMatch(await area.innerText(), /Timing check/);
        await page.evaluate(() => view.destroy());
        assert.equal(await area.count(), 0);
        return proof;
      });
    fs.writeFileSync(process.env.MACRO_HISTORY_PROOF, png);
  });
}
