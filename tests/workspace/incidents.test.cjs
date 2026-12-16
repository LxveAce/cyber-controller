'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const incidents = require(path.join(workspace, 'pages/reports/incidents.js'));
const manifest = require(path.join(workspace, 'pages/reports/incidents.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));
const { createRouter } = require(path.join(workspace, 'kit/routes.js'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const snapshot = { version: 1, revision: 'test', commands: manifest.commands, disabled: {} };
const access = { documentId: 'local', revision: 1, role: 'operator', host: 'browser',
  context: 'document', capabilities: { fixture: true } };

function sample(count = 5) {
  return {
    format: 'cc-incident-report-v1',
    report_identity: { file_sha256: 'a'.repeat(64), file_bytes: 840 },
    coverage: { total_lines: count + 3, admitted: count, blank: 1, unsupported: 1, malformed: 1,
      truncated: false, truncation_reason: null, final_line_without_newline: false },
    clock_uncertainty: { global_chronology: 'unsupported', ts: 'relative uptime',
      epoch: 'claimed RTC epoch', peer: 'receipt time' },
    events: Array.from({ length: count }, (_, i) => ({
      line: i ? i + 4 : 1, category: i % 2 ? 'PROBE_FLOOD' : 'EVILTWIN',
      ts: i === 0 ? 0 : 4025 - i, epoch: 1700000000 + i
    })),
    malformed: [{ line: 4, reason: 'invalid-json' }],
    unsupported: [{ line: 2, reason: 'unsupported-type' }]
  };
}

function caseReport() {
  const sources = ['verified', 'missing', 'changed', 'verified'].map((status, i) => ({
    citation: String(i + 1).repeat(64), kind: ['inventory', 'map', 'mesh', 'inventory'][i],
    sha256: 'bcde'[i].repeat(64), status, parser_version: 'sample/1'
  }));
  return { format: 'cc-case-export/1', sources, findings: sources.map(({ citation }, i) => ({
    record: String(i + 5).repeat(64), source: citation, kind: 'observation', severity: 'info'
  })) };
}

test('Reports route, registry ownership, fixture and role checks', () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  const route = router.resolve('/work/reports/incidents');
  assert.equal(route.stage, 'reports');
  assert.equal(route.slug, manifest.page);
  assert.equal(router.resolve('/reform#hunt-incidents').slug, route.slug);
  assert.equal(manifest.entry, 'CCIncidents.mount');
  const registry = createRegistry(snapshot, incidents.catalog);
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, role: 'guest' }));
    assert.match(registry.reason(item.id, { ...access, capabilities: {} }), /fixture/i);
    if (item.confirmation === 'required') assert.deepEqual(item.dangerClass, ['WRITES']);
  }
  const viewer = { ...access, role: 'viewer' };
  assert.equal(registry.reason('incidents.preview', viewer), null);
  assert.ok(registry.reason('incidents.export', viewer));
});

test('keeps physical order, zero clocks and exact redacted bytes across paging and filters', () => {
  const text = JSON.stringify(sample(103), null, 2) + '\n';
  const { rows, report, original } = incidents.parseReport(text);
  assert.deepEqual(rows.slice(0, 4).map(r => r.line), [1, 2, 4, 5]);
  assert.equal(rows[0].ts, 0);
  assert.equal(rows[1].ts, null);
  assert.equal(incidents.filterRows(rows, 'all', 'all', '  JSON ')[0].line, 4);
  assert.equal(incidents.filterRows(rows, 'unsupported', 'EVILTWIN', '').length, 0);
  assert.equal(incidents.filterRows(rows, 'admitted', 'PROBE_FLOOD', 'flood').length, 51);
  assert.throws(() => incidents.filterRows(rows, 'all', 'all', 'x'.repeat(257)), /256/);
  assert.equal(report.coverage.total_lines, 106);
  assert.equal(original, text);
});

test('rejects invalid projections, duplicate positions and unexpected private fields', () => {
  for (const mutate of [r => r.format = 'unknown', r => r.events[0].line = 2,
    r => r.events[0].raw = 'hidden', r => r.coverage.admitted++, r => r.events[0].ts = -1,
    r => r.report_identity.file_sha256 = 'invalid', r => r.unsupported[0].reason = '<b>',
    r => r.events[0].category = 'unrecognized']) {
    const report = sample();
    mutate(report);
    assert.throws(() => incidents.parseReport(JSON.stringify(report)));
  }
});

test('case selection retains expected hashes but omits unavailable evidence and private fields', () => {
  const report = caseReport();
  report.sources[0].path = 'private';
  report.findings[0].description = 'private';
  const ids = new Set(report.sources.slice(0, 3).map(s => s.citation));
  const output = incidents.selection(report, ids);
  assert.deepEqual(output.sources.map(s => s.status), ['verified', 'missing', 'changed']);
  assert.equal(output.sources[1].sha256, 'c'.repeat(64));
  assert.deepEqual(output.findings.map(f => f.source), [report.sources[0].citation]);
  assert.equal(output.synthetic, true);
  assert.doesNotMatch(JSON.stringify(output), /private/);
});

test('import sends only bounded bytes and requires the session header', async () => {
  const file = new Blob(['{}\n']);
  const controller = new AbortController();
  let calls = 0;
  const context = { csrf: () => 'sample', fetch(url, init) {
    calls++;
    assert.equal(url, '/api/incidents/import');
    assert.equal(init.method, 'POST');
    assert.equal(init.credentials, 'same-origin');
    assert.equal(init.headers['X-CSRF-Token'], 'sample');
    assert.equal(init.headers['Content-Type'], 'application/octet-stream');
    assert.equal(init.body, file);
    assert.equal(init.signal, controller.signal);
    return Response.json(sample());
  } };
  await assert.rejects(incidents.importFile(context, { size: 2097153 }), /2 MiB/);
  await assert.rejects(incidents.importFile({ ...context, csrf: () => '' }, file), /session/i);
  const result = await incidents.importFile(context, file, controller.signal);
  assert.equal(result.rows.length, 7);
  assert.equal(calls, 1);
  const refused = { ...context, fetch: () => Response.json({ error: 'incomplete-body' }, { status: 400 }) };
  await assert.rejects(incidents.importFile(refused, file), /ended early/);
});

const proof = process.env.INCIDENTS_PROOF;
if (proof || process.env.INCIDENTS_HEADLESS) test('offline shell, keyboard, exports and lifecycle', async t => {
  const { chromium } = require('playwright-core');
  const { withOfflinePage } = require('./headless.cjs');
  const browser = await chromium.launch({ channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
  t.after(() => browser.close());
  const read = file => fs.readFileSync(path.join(workspace, file), 'utf8');
  const html = read('shell.html').replace('{{ frame | tojson }}', read('kit/frame.json'))
    .replace('{% if standalone %} data-standalone{% endif %}', ' data-workspace');
  const viewport = { width: 1440, height: 900 };
  const text = JSON.stringify(sample(), null, 2) + '\n';
  const fixture = { documentId: access.documentId, revision: 1, synthetic: true,
    reportText: text, caseReport: caseReport() };
  await withOfflinePage(browser, { viewport }, { html, fixtures: {}, mount() {} }, async page => {
    const parts = ['kit/frame', 'kit/grid', 'kit/dock', 'pages/reports/incidents'];
    for (const part of ['kit/tokens', ...parts]) await page.addStyleTag({ content: read(part + '.css') });
    for (const part of ['kit/registry', 'kit/routes', ...parts]) {
      await page.addScriptTag({ content: read(part + '.js') });
    }
    await page.evaluate(async ({ access, routes, snapshot, fixture }) => {
      const router = WorkspaceRoutes.createRouter(routes, { available: ['incidents'] });
      const initial = { ...access, fixture, page: 'Incidents', breadcrumb: 'Reports / Incidents',
        session: 'Offline review', connected: false, devices: [], alerts: [], document: {},
        registry: CCCommandRegistry.createRegistry(snapshot, CCIncidents.catalog),
        csrf: () => 'sample', fetch: () => new Promise(resolve => { window.respond = resolve; }) };
      WorkspaceFrame.mount(document, { initial });
      CCDock.mount(document.querySelector('#dock'), initial);
      document.querySelector('.stage').hidden = document.querySelector('#page-name').hidden = true;
      const nav = document.querySelector('#navigation');
      for (const stage of routes.stages) {
        const heading = document.createElement('h3');
        heading.textContent = stage.label;
        nav.append(heading);
        if (stage.id !== 'reports') continue;
        for (const child of stage.pages) {
          const link = document.createElement('a');
          link.textContent = child.label;
          link.href = '/work/reports/' + child.slug;
          if (child.slug === 'incidents') link.setAttribute('aria-current', 'page');
          nav.append(link);
        }
      }
      window.view = await router.mountPage('incidents', CCIncidents, document.querySelector('#document'), initial);
      window.initial = initial;
      window.saved = [];
      HTMLAnchorElement.prototype.click = function () {
        window.saved.push({ name: this.download, blob: window.blob });
      };
      URL.createObjectURL = blob => { window.blob = blob; return 'blob:sample'; };
    }, { access, routes, snapshot, fixture });

    const panel = page.locator('.incidents');
    const button = name => panel.getByRole('button', { name, exact: true });
    const press = key => page.keyboard.press(key);
    const rows = panel.locator('tbody tr');
    const overflow = async () => {
      const bad = await page.evaluate(() => [...document.querySelectorAll(
        'html,body,main,#document,.incidents,.incidents section,.incidents label,.incidents button,.incidents pre'
      )].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1).map(el => el.outerHTML.slice(0, 100)));
      assert.deepEqual(bad, []);
    };
    await rows.first().waitFor();
    assert.equal(await rows.count(), 7);
    assert.match(await panel.innerText(), /Synthetic fixture/);
    assert.match(await panel.innerText(), /Missing attachment/);
    const boxes = panel.getByRole('checkbox');
    await boxes.first().focus();
    await press('Space');
    await press('Tab');
    await press('Space');
    assert.equal(await boxes.nth(1).isChecked(), true);
    assert.equal(await boxes.nth(1).evaluate(el => el.matches(':focus-visible')), true);
    assert.match(await panel.innerText(), /2 selected · 1 finding\b/);
    await overflow();
    const png = await page.screenshot();
    await panel.getByLabel('Search', { exact: true }).fill('invalid');
    assert.equal(await rows.count(), 1);
    await button('Preview full report').click();
    assert.equal(await panel.locator('pre').textContent(), text);
    for (const width of [980, 640, 480]) {
      await page.setViewportSize({ width, height: 720 });
      await overflow();
    }
    await page.setViewportSize(viewport);
    const save = async label => {
      const opener = button(label);
      await opener.click();
      assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Cancel');
      await press('Escape');
      await panel.locator('dialog').waitFor({ state: 'hidden' });
      assert.ok(await opener.evaluate(el => el === document.activeElement));
      await press('Enter');
      await press('Tab');
      await press('Enter');
      return page.evaluate(() => window.saved.at(-1).blob.text());
    };
    assert.equal(await save('Download report'), text);
    const result = JSON.parse(await save('Export selected artifacts'));
    assert.equal(result.sources.length, 2);
    assert.equal(result.findings.length, 1);
    assert.equal(await page.evaluate(() => window.saved.length), 2);
    await button('Export selected artifacts').click();
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('cancelConfirmation')));
    assert.equal(await panel.locator('dialog[open]').count(), 0);

    const chooser = panel.getByLabel('Choose incidents.jsonl report', { exact: true });
    const choose = () => chooser.setInputFiles({ name: 'incidents.jsonl', mimeType: 'application/octet-stream',
      buffer: Buffer.from('{}\n') });
    await choose();
    assert.doesNotMatch(await panel.innerText(), /aaaaaa/);
    await button('Clear').click();
    await page.evaluate(text => window.respond(new Response(text)), text);
    assert.equal(await rows.count(), 0);
    await choose();
    await page.evaluate(() => window.respond(new Response('bad')));
    await panel.getByText(/Malformed report/).waitFor();
    assert.doesNotMatch(await panel.innerText(), /aaaaaa/);
    await choose();
    await page.evaluate(data => window.respond(Response.json(data)), sample(103));
    await button('Next').click();
    assert.equal(await rows.count(), 5);
    await button('Prev').click();
    assert.equal(await rows.count(), 100);
    await panel.getByLabel('Status', { exact: true }).selectOption('unsupported');
    await panel.getByLabel('Category', { exact: true }).selectOption('PROBE_FLOOD');
    await panel.getByText(/No matches/).waitFor();
    assert.match(await panel.innerText(), /103 admitted/);
    await choose();
    const truncated = sample(0);
    Object.assign(truncated.coverage, { total_lines: 10000, blank: 9998, truncated: true,
      truncation_reason: 'file-exceeds-10000-lines; parsed the first 10000' });
    await page.evaluate(data => window.respond(Response.json(data)), truncated);
    await panel.getByText(/TRUNCATED/).waitFor();
    assert.match(await panel.innerText(), /not an all-clear/);
    await button('Download report').click();
    await page.evaluate(() => {
      view.update({ ...initial, revision: 2, role: 'viewer', fixture: { ...initial.fixture, revision: 2 } });
    });
    assert.equal(await panel.locator('dialog[open]').count(), 0);
    assert.equal(await page.evaluate(() => window.saved.length), 2);
    await boxes.first().check();
    assert.ok(await button('Export selected artifacts').isDisabled());
    await page.evaluate(() => {
      const next = { ...initial, revision: 3, fixture: { ...initial.fixture, revision: 3, synthetic: false } };
      view.update(next);
      view.update(initial);
    });
    assert.match(await panel.innerText(), /unavailable/i);
    assert.doesNotMatch(await panel.innerText(), /aaaaaa/);
    await page.evaluate(() => view.update({ ...initial, revision: 4, denied: true }));
    assert.match(await panel.innerText(), /denied/i);
    await page.evaluate(() => view.destroy());
    assert.equal(await panel.count(), 0);
    if (proof) fs.writeFileSync(proof, png);
  });
});
