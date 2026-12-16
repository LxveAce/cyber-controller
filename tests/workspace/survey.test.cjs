'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const survey = require('../../src/ui/web/workspace/pages/operate/survey.js');
const manifest = require('../../src/ui/web/workspace/pages/operate/survey.json');
const routes = require('../../src/ui/web/workspace/kit/routes.json');
const { createRouter } = require('../../src/ui/web/workspace/kit/routes.js');

const options = { country: 'US', bands: ['2.4', '5'], ble: false };
const north = 'aaaa00000001';
const west = 'bbbb00000002';
const fixture = {
  synthetic: true,
  state: {
    available: true, loaded: true,
    nodes: [
      { id: north, name: 'North', saved: true, link_state: 'ready',
        health: { plan_version: 3, plan_state: 'accepted', run_state: 'idle' } },
      { id: west, name: 'West', saved: true, link_state: 'ready',
        health: { plan_version: 3, plan_state: 'rejected:busy', run_state: 'idle' } },
    ],
    run: { running: false, session_id: null, nodes: { [west]: { run_state: 'unanswered' } } },
  },
  previews: [
    { ...options, plans: {
      [north]: { version: 4, country: 'US', ble: false, channels: [1, 6, 11] },
      [west]: { version: 4, country: 'US', ble: false, channels: [36, 40, 44, 48] },
    } },
    { ...options, ble: true, plans: {
      [north]: { version: 5, country: 'US', ble: true, channels: [6, 44] },
    } },
  ],
  recording: { id: 'Recording 04', channel_counts: [
    { receiver: north, channel: 6, observations: 18, duplicates: 2, dwell_s: 12, missing_s: 0 },
    { receiver: west, channel: 36, observations: 0, duplicates: 0, dwell_s: 8, missing_s: 4 },
  ] },
  results: [
    { request: { action: 'start', ...options }, reply: { ok: true, running: true,
      nodes: { [north]: { version: 4, plan_state: 'sent', run_state: 'starting' } } } },
    { request: { action: 'stop' }, reply: { ok: false, reason: 'Stop unconfirmed.' } },
  ],
};

test('Plan resolves in Operate and registry limits reviewed TX and immediate STOP to operators', () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  assert.equal(router.resolve('/reform#scanners-plan').href, '/work/operate/survey');
  const registry = survey.createRegistry(manifest);
  const access = { host: 'browser', context: 'survey', role: 'viewer', capabilities: { fixture: true },
    documentId: 'desk', revision: 4 };
  const event = { id: 'survey.preview', registryRevision: registry.revision, revision: 4,
    documentId: 'desk', request: { country: 'US', wifi24: true, wifi5: true, ble: false } };
  assert.deepEqual(registry.resolve(event, access).dangerClass, ['READ']);
  const start = { ...event, id: 'survey.start' };
  const stop = { ...event, id: 'survey.stop', request: {} };
  for (const action of [start, stop]) assert.throws(() => registry.resolve(action, access));
  const operator = { ...access, role: 'operator' };
  assert.equal(registry.resolve(start, operator).confirmation, 'required');
  assert.deepEqual(registry.resolve(start, operator).dangerClass, ['TX']);
  assert.deepEqual(registry.resolve(stop, operator).dangerClass, ['STOP']);
  assert.equal(registry.resolve(stop, operator).confirmation, 'none');
  assert.throws(() => registry.resolve({ ...start, revision: 3 }, operator), /stale/);
  for (const action of [event, start, stop]) {
    assert.throws(() => registry.resolve(action, { ...operator, capabilities: {} }), /fixture/i);
  }
});

test('only the exact recorded options supply assignments, including an empty plan', () => {
  assert.deepEqual(survey.preview(fixture, options), fixture.previews[0].plans);
  assert.deepEqual(survey.preview(fixture, { ...options, ble: true }), fixture.previews[1].plans);
  assert.equal(survey.preview(fixture, { ...options, country: 'CA' }), undefined);
  assert.equal(survey.preview(fixture, { ...options, bands: ['5'] }), undefined);
  assert.equal(survey.preview({ ...fixture, synthetic: false }, options), undefined);
  assert.deepEqual(survey.preview({ synthetic: true, previews: [{ ...options, plans: {} }] }, options), {});
});

test('literal edits round trip the scanner request without accepting extra fields or other actions', () => {
  const line = JSON.stringify({ action: 'start', ...options });
  assert.equal(survey.format(survey.parse(line)), line);
  for (const changes of [{ action: 'stop' }, { confirm: true }, { bands: ['unknown'] }, { ble: 1 }]) {
    assert.throws(() => survey.parse(JSON.stringify({ action: 'start', ...options, ...changes })));
  }
});

test('recorded responses keep plan and run evidence separate and retain uncertain results', () => {
  const [a, b] = fixture.state.nodes;
  assert.deepEqual(survey.response(b, fixture.state.run), { plan: 'Plan 3 rejected · busy', run: 'unanswered' });
  assert.deepEqual(survey.response(a, fixture.results[0].reply), { plan: 'Plan 4 sent', run: 'starting' });
  assert.deepEqual(survey.response({ id: north }, null), { plan: 'Unknown', run: 'Unknown' });
});

if (process.env.SURVEY_PROOF) test('offline shell, keyboard review, recorded results and overflow', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(__dirname, '../../src/ui/web/workspace', file), 'utf8');
  const html = read('shell.html').replace(/<link .*?>|<script defer.*?<\/script>/g, '')
    .replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const proof = await withOfflinePage(browser, { viewport: { width: 1366, height: 768 } },
    { html, fixtures: {}, mount() {} }, async page => {
      for (const name of ['kit/frame', 'kit/tokens', 'pages/operate/survey']) {
        await page.addStyleTag({ content: read(name + '.css') });
      }
      for (const name of ['kit/registry', 'kit/frame', 'kit/routes', 'kit/run-bar', 'pages/operate/survey']) {
        await page.addScriptTag({ content: read(name + '.js') });
      }
      await page.evaluate(async ({ fixture, manifest, routes }) => {
        const initial = { documentId: 'desk', revision: 1, page: 'Survey', breadcrumb: 'Operate / Survey',
          session: 'Offline sample', host: 'browser', connected: false,
          devices: fixture.state.nodes.map(n => ({ id: n.id, label: n.name })) };
        const frame = WorkspaceFrame.mount(document, { initial });
        const router = WorkspaceRoutes.createRouter(routes, { available: [manifest.slug] });
        window.sample = fixture;
        window.view = await router.mountPage('survey', CCSurvey, document.querySelector('#document'), {
          ...initial, fixture, role: 'operator', registry: CCSurvey.createRegistry(manifest),
          requestStop: frame.requestStop,
        });
      }, { fixture, manifest, routes });
      const root = page.locator('#document');
      const key = name => page.keyboard.press(name);
      const button = name => root.getByRole('button', { name });
      const line = root.getByLabel('Literal request');
      const update = patch => page.evaluate(patch => view.update({ documentId: 'desk', ...patch }), patch);
      const fit = async () => assert.deepEqual(await page.evaluate(() =>
        [...document.querySelectorAll('html, main, #document, #document *')]
          .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map(el => el.className || el.tagName)), []);
      await root.getByRole('tab', { name: 'Plan' }).focus();
      await key('Tab');
      assert.ok(await root.getByLabel('Country').evaluate(el => el.matches(':focus-visible')));
      for (const label of ['2.4 GHz', '5 GHz', 'Bluetooth LE']) {
        await key('Tab');
        assert.ok(await root.getByLabel(label, { exact: true }).evaluate(el => el.matches(':focus-visible')));
      }
      await key('Space');
      assert.doesNotMatch(await root.innerText(), /1, 6, 11/);
      assert.equal(JSON.parse(await line.inputValue()).ble, true);
      await key('Tab');
      await key('Enter');
      assert.match(await root.innerText(), /6, 44/);
      await key('Shift+Tab');
      await key('Space');
      await key('Tab');
      await key('Enter');
      const text = await root.innerText();
      for (const pattern of [/Synthetic fixture/, /1, 6, 11/, /rejected · busy/, /unanswered/,
        /Recording 04/, /4 s/, /probe requests/]) assert.match(text, pattern);
      await fit();
      const png = await page.screenshot();
      await key('F5');
      const dialog = root.getByRole('dialog');
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      assert.match(await dialog.innerText(), /TX/);
      assert.match(await dialog.innerText(), /aaaa00000001/);
      await key('Escape');
      assert.equal(await dialog.count(), 0);
      await key('Control+Enter');
      await key('Control+Shift+F12');
      assert.equal(await dialog.count(), 0);
      assert.ok(await page.locator('#receipts').isVisible());
      await page.locator('#hide-results').click();
      await line.fill('{"action":"stop"}');
      assert.ok(await button(/^Start run/).isDisabled());
      assert.match(await root.innerText(), /Custom/);
      await line.fill(JSON.stringify({ action: 'start', ...options }));
      await button(/^Start run/).click();
      await dialog.getByRole('button', { name: /Start run/ }).click();
      assert.match(await root.innerText(), /No request sent/);
      assert.match(await root.innerText(), /Plan 4 sent/);
      await button(/Stop run/).focus();
      await key('Shift+F5');
      assert.match(await root.innerText(), /Stop unconfirmed/);
      assert.ok(await button(/Stop run/).isEnabled());
      await root.getByLabel('Country').fill('ca');
      await button('Preview').click();
      assert.match(await root.innerText(), /No recorded preview/);
      assert.doesNotMatch(await root.innerText(), /1, 6, 11/);
      await root.getByLabel('History').selectOption({ index: 1 });
      assert.equal(await root.getByLabel('Country').inputValue(), 'US');
      assert.equal(await dialog.count(), 0);
      assert.ok(await button(/Stop run/).isEnabled());
      await update({ revision: 2, fixture });
      await button(/^Start run/).click();
      await update({ revision: 3, role: 'viewer' });
      assert.equal(await dialog.count(), 0);
      await update({ revision: 2, role: 'operator' });
      assert.ok(await button(/^Start run/).isDisabled());
      assert.ok(await button('Preview').isEnabled());
      await page.setViewportSize({ width: 512, height: 384 });
      await fit();
      assert.ok(await line.evaluate(el => el.scrollHeight <= el.clientHeight + 1));
      await update({ revision: 4, role: 'operator', fixture: { ...fixture, state: { ...fixture.state,
        run: { running: true, session_id: 'drive', nodes: {} } } } });
      assert.match(await root.innerText(), /Running in Drive/);
      assert.ok(await button(/Stop run/).isDisabled());
      await update({ revision: 5, fixture: { synthetic: true, state: { ...fixture.state, nodes: [] },
        previews: [{ ...options, plans: {} }] } });
      assert.match(await root.innerText(), /No saved boards are ready/);
      assert.match(await root.innerText(), /No boards connected/);
      assert.ok(await button(/^Start run/).isDisabled());
      await fit();
      await update({ revision: 6, fixture, status: 'stale' });
      assert.ok(await button('Preview').isDisabled());
      await update({ revision: 7, status: 'denied' });
      assert.doesNotMatch(await root.innerText(), /North|Recording 04/);
      await update({ revision: 8, status: 'ready', fixture: { ...fixture, synthetic: false } });
      assert.doesNotMatch(await root.innerText(), /North|Recording 04/);
      await page.evaluate(() => view.destroy());
      assert.equal(await root.innerText(), '');
      return png;
    });
  fs.writeFileSync(process.env.SURVEY_PROOF, proof, { flag: 'wx' });
});
