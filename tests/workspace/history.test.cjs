'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const base = 'pages/reports/history';
const history = require(path.join(workspace, base + '.js'));
const manifest = require(path.join(workspace, base + '.json'));
const routes = require(path.join(workspace, 'kit/routes.json'));

function sample() {
  const at = 1704196800;
  const actions = Array.from({ length: 12 }, (_, i) => ({
    sequence: i + 3, at: at + i, target: 'Sample ' + (i + 1), action: 'Read status',
    port: 'Demo A', command: 'private-line', detail: 'private-detail',
    status: ['sent', 'unknown', 'partial', 'success', 'failed', 'skipped', 'held'][i % 7],
  }));
  const records = [
    ['target.added', 'Orchard'], ['target.updated', 'Orchard'], ['target.added', 'Birch'],
    ['route.refused', 'Review required'], ['target.removed', 'Orchard'],
    ['target.updated', 'Birch'], ['target.added', 'Willow'], ['target.updated', 'Willow'],
    ['route.fired', 'Sample notification'], ['target.updated', 'Birch'],
    ['route.uncertain', 'No response from Demo A'], ['target.added', 'Cedar'],
  ].map(([topic, words], i) => ({ sequence: i + 5, at: at + i * 60, topic, words }));
  const chain = { whole: false, first_bad: 1, records: 3, unread: 0, unchecked: 0 };
  const entries = ['app_start', 'device_connect', 'board_read'].map((action, i) =>
    ({ action, at: new Date((at + i) * 1000).toISOString() }));
  return {
    chain,
    eventLog: { kept: true, latest: 16, records,
      targets: { limit: 1000, dropped: 3, gap: true }, rules: { limit: 200, dropped: 1, gap: true },
      actions: { latest: 14, limit: 200, dropped: 2, records: actions } },
    export: { chain, records: entries, omitted: 0, full: false, not_written: null },
    sessionActivity: { schema: 'cc.session-activity.v1', state: 'available', scope: 'runtime',
      observations: 'writer_returns_only', totals: { recorded: 1, evicted: 0, dropped: 2, saturated: false },
      records: [{ sequence: 1, outcome: 'returned', source: 'http_broadcast' }] },
  };
}

test('Reports owns History', () => {
  const reports = routes.stages.find(group => group.id === 'reports');
  assert.equal(reports.pages.find(p => p.slug === manifest.slug).label, 'History');
  assert.deepEqual(manifest, { version: 1, slug: 'history' });
});

test('hidden rows stay retained across pages, arrivals, drops and a sequence reset', () => {
  const log = sample().eventLog;
  const original = structuredClone(log);
  assert.equal(history.pageOf(log).rows[0].sequence, 16);
  assert.deepEqual(history.pageOf(log, 0, 10).rows.map(r => r.sequence), [6, 5]);
  const hidden = history.pageOf(log, log.latest);
  assert.equal(hidden.hidden, 12);
  assert.equal(hidden.total, 0);
  const changed = { latest: 17, records: [...log.records.slice(2), { sequence: 17 }] };
  const next = history.pageOf(changed, hidden.through);
  assert.deepEqual([next.retained, next.hidden, next.total], [11, 10, 1]);
  assert.equal(next.rows[0].sequence, 17);
  assert.equal(history.pageOf({ latest: 1, records: [{ sequence: 1 }] }, hidden.through).through, 0);
  assert.equal(history.pageOf({ kept: false }), null);
  assert.deepEqual(log, original);
});

test('action rows preserve distinct results and omit command text', () => {
  const rows = sample().eventLog.actions.records.map(r => history.displayRow(r, true));
  assert.deepEqual(rows.slice(0, 7).map(r => r.status),
    ['sent', 'unknown', 'partial', 'success', 'failed', 'skipped', 'held']);
  assert.equal(history.displayRow({ status: 'invalid' }, true).status, 'unknown');
  assert.doesNotMatch(JSON.stringify(rows), /private-/);
  assert.match(history.displayRow({ topic: 'target.cleared', count: 0, rssi: 0 }, false).event,
    /0 removed.*0 dBm/);
});

test('chain failures count from the oldest and partial evidence cannot show a pass', () => {
  const failed = sample().chain;
  assert.match(history.chainStatus(failed).text, /failed at record 2 of 3.*oldest/);
  const intact = { ...failed, whole: true, first_bad: -1 };
  assert.match(history.chainStatus(intact).text, /intact.*rewritten/);
  for (const data of [null, {}, { ...failed, first_bad: 3 }, { ...intact, records: 0 },
    { ...intact, unread: 1, unchecked: 1 }, { ...intact, unchecked: undefined }]) {
    assert.equal(history.chainStatus(data).tone, 'ws-warning');
  }
});

test('redacted review keeps the original verdict and excludes arbitrary fields', () => {
  const data = sample().export;
  data.records[0].details = 'private-text';
  data.records[1].records = 0;
  data.chain.path = 'private-path';
  const safe = history.redactedExport(data);
  assert.equal(safe.chain.whole, false);
  assert.equal(safe.records[1].records, 0);
  assert.doesNotMatch(JSON.stringify(safe), /private-/);
  assert.equal(history.redactedExport({ ...data, omitted: 1 }), null);
  for (const change of [{ action: 'private-other' }, { at: 'private-date' }, { repeats: -1 }]) {
    const broken = structuredClone(data);
    Object.assign(broken.records[0], change);
    assert.equal(history.redactedExport(broken), null);
  }
});

test('session counts cover returned writes only', () => {
  const data = sample().sessionActivity;
  assert.match(history.sessionSummary(data), /2 dropped.*Broadcast writes 1/);
  data.records[0].outcome = 'confirmed';
  assert.match(history.sessionSummary(data), /unavailable/);
});
