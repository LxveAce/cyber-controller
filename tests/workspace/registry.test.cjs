'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { createRegistry } = require('../../src/ui/web/workspace/kit/registry.js');

const catalog = {
  pages: ['inventory', 'help'], handlers: ['sample.review', 'help.open'],
  roles: ['operator', 'viewer'], contexts: ['grid', 'document'], capabilities: ['selected', 'saved'],
};
const current = {
  role: 'operator', host: 'browser', context: 'grid', documentId: 'file', revision: 2,
  capabilities: { selected: true, saved: true },
};
const event = {
  id: 'sample', registryRevision: 'rev1', documentId: 'file', revision: 2, request: { row: 4 },
};

function action(changes = {}) {
  return {
    id: 'sample', page: 'inventory', label: 'Review selection', menuPath: ['Tools', 'Review'],
    shortcut: 'F5', dangerClass: ['WRITES'], qualifiers: [], confirmation: 'required',
    roles: ['operator'], hosts: ['browser', 'webview'], context: ['grid'],
    prerequisites: [
      { capability: 'selected', equals: true, reason: 'Select a row.' },
      { capability: 'saved', equals: true, reason: 'Save the file.' },
    ],
    handler: 'sample.review', requestSchema: { row: 'integer' },
    outputs: [{ type: 'record', redact: ['name'] }], ...changes,
  };
}

function build(commands, changes = {}) {
  return createRegistry({ version: 1, revision: 'rev1', commands, disabled: {}, ...changes }, catalog);
}

const gaps = {
  'tools.install': 'ADMIN', 'tools.exclusion': 'ADMIN', 'tools.enable': 'ADMIN',
  'mesh.provision': 'WRITES', 'mesh.message': 'TX', 'scanner.restart': 'WRITES',
  'scanner.pair': 'WRITES', 'scanner.hub': 'WRITES', 'scanner.unpair': 'ERASES',
  'scanner.admit': 'WRITES', 'scanner.forget': 'ERASES', 'upload.queue': 'SHARES',
  'upload.enter': 'SHARES', 'upload.clear-key': 'ERASES', 'upload.retry': 'SHARES',
  'access.drop-pending': 'ERASES', 'access.remove-recovery': 'ERASES',
  'preferences.warnings': 'ADMIN', 'terminal.run': 'ADMIN', 'terminal.enter': 'ADMIN',
  'stop.withdraw': 'WRITES', 'device.flash': 'WRITES', 'nodes.provision': 'WRITES',
  'dashboard.clear-pool': 'ERASES', 'drive.upload': 'SHARES', 'firmware.flash': 'WRITES',
  'firmware.queue': 'WRITES', 'message.enter': 'TX', 'message.send': 'TX',
  'node.provision': 'WRITES', 'rules.accept': 'WRITES', 'rules.add': 'WRITES',
  'rules.remove': 'ERASES', 'rules.clear-history': 'ERASES',
};

assert.equal(Object.keys(gaps).length, 34);
for (const [id, risk] of Object.entries(gaps)) {
  test(id + ' requires classification on its own entry', () => {
    const item = action({ id, dangerClass: [risk] });
    const book = build([item]);
    assert.equal(book.resolve({ ...event, id }, current).confirmation, 'required');
    delete item.dangerClass;
    assert.throws(() => build([item]), /dangerClass/);
    assert.throws(() => build([{ ...item, dangerClass: [] }]), /dangerClass/);
  });
}

test('validates the bundled help manifest and standalone policies', () => {
  const bundle = require('../../src/ui/web/workspace/kit/registry.json');
  const book = build(bundle.commands, { version: bundle.version });
  assert.equal(book.commands[0].confirmation, 'none');
  const stop = action({
    menuPath: ['Run', 'STOP ALL'], context: ['global'], prerequisites: [],
    dangerClass: ['STOP'], confirmation: 'none', shortcut: 'Ctrl+Shift+F12',
  });
  assert.throws(() => build([{ ...stop, context: ['grid'] }]));
  assert.equal(build([stop]).resolve(event, current).confirmation, 'none');
  const tx = action({ dangerClass: ['TX', 'SHARES'], qualifiers: ['lab-only', 'illegal-tx'] });
  assert.deepEqual(build([tx]).resolve(event, current).qualifiers, tx.qualifiers);
});

test('invalid versions, references, risk combinations and descriptors fail closed', () => {
  assert.throws(() => build([], { version: 2 }));
  assert.throws(() => build([], { disabled: { orphan: 'Missing' } }));
  for (const field of Object.keys(action())) {
    const item = action();
    delete item[field];
    assert.throws(() => build([item]));
  }
  for (const changes of [
    { page: 'other' }, { handler: 'unknown' }, { context: [] }, { hosts: ['unknown'] },
    { roles: ['guest'] }, { shortcut: 'F99' }, { shortcut: 'Ctrl+Shift+F12' },
    { menuPath: ['Unknown', 'Review'] }, { menuPath: 'Tools/Review' },
    { dangerClass: ['OTHER'] }, { dangerClass: ['READ', 'TX'] }, { dangerClass: ['STOP', 'TX'] },
    { dangerClass: ['TX', 'TX'] }, { confirmation: 'none' }, { qualifiers: ['unknown'] },
    { prerequisites: [{ capability: 'saved', equals: 1, reason: 'Save.' }] },
    { prerequisites: [{ capability: 'other', equals: true, reason: 'Save.' }] },
    { requestSchema: { row: 'any' } }, { outputs: [{ type: 'row' }] }, { code: 'run' },
  ]) assert.throws(() => build([action(changes)]));
});

test('paths and ids are unique, chords may overlap only in disjoint contexts', () => {
  const other = action({ id: 'other', menuPath: ['Tools', 'Other'], context: ['document'] });
  assert.equal(build([action(), other]).commands.length, 2);
  for (const changes of [
    { id: 'sample' }, { menuPath: ['Tools', 'review'] }, { context: ['document', 'grid'] },
    { context: ['global'] },
  ]) assert.throws(() => build([action(), { ...other, ...changes }]));
});

test('frozen descriptors cannot be changed after registration', () => {
  const item = action();
  const book = build([item]);
  item.dangerClass.length = 0;
  assert.throws(() => book.commands[0].dangerClass.push('READ'));
  assert.deepEqual(book.resolve(event, current).dangerClass, ['WRITES']);
});

test('the server and current prerequisites both constrain availability', () => {
  const book = build([action()]);
  assert.equal(book.reason('sample', { ...current, capabilities: {} }), 'Select a row.');
  assert.equal(book.reason('sample', { ...current, capabilities: { selected: true } }), 'Save the file.');
  const locked = build([action()], { disabled: { sample: 'Select a row.' } });
  assert.equal(locked.reason('sample', current), 'Select a row.');
  assert.throws(() => locked.resolve(event, current));
  const reason = 'Access state could not be read.';
  const failed = build([action()], { disabled: { sample: reason } });
  const viewer = { ...current, role: 'viewer' };
  assert.equal(failed.reason('sample', viewer), reason);
  assert.throws(() => failed.resolve(event, viewer));
  for (const changes of [
    { role: 'viewer' }, { host: 'qtwebengine' }, { context: 'document' },
    { capabilities: { selected: 1, saved: true } }, { documentId: 'other' }, { revision: 3 },
  ]) assert.throws(() => book.resolve(event, { ...current, ...changes }));
});

test('resolution rejects stale, unknown and untyped requests', () => {
  const book = build([action()]);
  for (const changes of [
    { registryRevision: 'old' }, { id: 'unknown' }, { id: 'toString' }, { handler: 'other' },
    { request: { row: '4' } }, { request: { row: 4, extra: 1 } }, { request: {} },
  ]) assert.throws(() => book.resolve({ ...event, ...changes }, current));
});
