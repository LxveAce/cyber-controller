// The activity log card when the log is full: the count of what was not written, and the files
// the log keeps until a person deletes the oldest.
const test = require('node:test');
const assert = require('node:assert/strict');

const log = require('../src/ui/web/static/activity_log.js');

const says = (action, details) => log.sentence({ at: '2026-11-12T23:33:41+00:00', action, details });
const at = (hours, minutes, seconds) => new Date(2026, 10, 12, hours, minutes, seconds).toISOString();

test('a count of records a full log did not write says how many, and between which times', () => {
  assert.equal(says('log_not_written', { records: 412, from: at(18, 30, 0), to: at(18, 33, 41) }),
    'The activity log was full, and 412 records were not written between 2026-11-12 18:30:00 and 2026-11-12 18:33:41.');
  assert.equal(says('log_not_written', { records: 1, from: at(18, 30, 0), to: at(18, 30, 0) }),
    'The activity log was full, and 1 record was not written at 2026-11-12 18:30:00.');
  assert.equal(says('log_not_written', { records: 3, from: 'yesterday', to: at(18, 30, 0) }),
    'The activity log was full, and 3 records were not written.');
  assert.equal(says('log_not_written', {}), 'The activity log was full, and records were not written.');
});

test('a deleted older file of the log is named with the records it held', () => {
  assert.equal(says('activity_log_file_deleted', { name: 'audit-trail.3.jsonl', records: 9120 }),
    'Deleted the older activity log file audit-trail.3.jsonl, with 9120 records.');
  assert.equal(says('activity_log_file_deleted', { name: 'audit-trail.3.jsonl', records: 1 }),
    'Deleted the older activity log file audit-trail.3.jsonl, with 1 record.');
  assert.equal(says('activity_log_file_deleted', {}), 'Deleted the older activity log file.');
});
