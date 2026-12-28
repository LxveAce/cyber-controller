'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const accessories = require(path.join(workspace, 'pages/devices/accessories.js'));
const manifest = require(path.join(workspace, 'pages/devices/accessories.json'));
const { createRegistry } = require(path.join(workspace, 'kit/registry.js'));
const catalog = {
  handlers: ['accessories.flipper.status'],
  pages: ['accessories'], roles: ['operator', 'viewer'], contexts: ['document'], capabilities: ['madeHere'],
};
const snapshot = { version: manifest.version, revision: 'sample', commands: manifest.commands, disabled: {} };
const summary = {
  warning_classes: { High: 0, Medium: 1, Low: 2 },
  timeline: [
    { kind: 'report', start: '08:00 UTC', end: '08:12 UTC', daemon_version: '0.12.0',
      coverage: 'complete', warning_classes: { High: 0, Medium: 1, Low: 1 } },
    { kind: 'gap', start: '08:12 UTC', end: '08:15 UTC' },
    { kind: 'report', start: '08:15 UTC', end: '08:30 UTC', daemon_version: '0.12.0',
      coverage: 'incomplete', coverage_reasons: ['truncated'], warning_classes: { High: 0, Medium: 0, Low: 1 } },
  ],
};

test('the page itself keeps only the qFlipper check', () => {
  const registry = createRegistry(snapshot, catalog);
  const [command, ...others] = registry.commands;
  assert.deepEqual([command.id, command.dangerClass, others], ['accessories.flipper.status', ['READ'], []]);
  assert.ok(!registry.reason(command.id, { documentId: 'a', revision: 1, context: 'document', host: 'browser',
    role: 'viewer', capabilities: {} }));
});

test('tool discovery tells the CLI, the desktop app and an unknown answer apart', () => {
  assert.equal(accessories.flipperStatus({ gui: true }), 'qFlipper GUI only');
  assert.match(accessories.flipperStatus({ present: false }), /not installed/);
  assert.match(accessories.flipperStatus({}), /unknown/);
});

test('local report uses deduplicated totals and preserves gaps', () => {
  const details = accessories.reportDetails(summary);
  assert.equal(details.coverage, 'Incomplete');
  assert.deepEqual(details.facts, [['Warnings', 3], ['High', 0], ['Medium', 1], ['Low', 2]]);
  assert.match(details.intervals[1], /Gap/);
});

test('partial daemon reports distinguish missing evidence from measured zero', () => {
  const details = accessories.reportDetails({ counts: { warnings: 0, skipped: 2, by_level: { Low: 0 } },
    complete: false, coverage: 'truncated' });
  assert.match(details.coverage, /Incomplete.*truncated/);
  assert.deepEqual(Object.fromEntries(details.facts),
    { Warnings: 0, High: 'Unknown', Medium: 'Unknown', Low: 0, Informational: 'Unknown', Skipped: 2 });
});
