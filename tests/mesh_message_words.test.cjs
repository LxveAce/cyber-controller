// The activity log's words for a Meshtastic message sent and for the messages of a port cleared.
const test = require('node:test');
const assert = require('node:assert/strict');

const log = require('../src/ui/web/static/activity_log.js');

const says = (action, details) => log.sentence({ at: '2026-11-23T10:00:00+00:00', action, details });

test('a message sent says on which port, and says when the app cannot tell it went', () => {
  assert.equal(says('mesh_message_sent', { port: 'COM7', channel: 1, direct: true, state: 'sent' }),
    'Sent a Meshtastic message on COM7.');
  assert.equal(says('mesh_message_sent', { port: 'COM7', channel: 0, direct: false, state: 'uncertain' }),
    'Sent a Meshtastic message on COM7. The app cannot tell whether it reached the node.');
  assert.equal(says('mesh_message_sent', {}), 'Sent a Meshtastic message.');
});

test('a clear says how many messages of which port went', () => {
  assert.equal(says('mesh_messages_cleared', { port: 'COM7', count: 12 }),
    'Removed 12 Meshtastic messages of COM7.');
  assert.equal(says('mesh_messages_cleared', { port: 'COM7', count: 1 }),
    'Removed 1 Meshtastic message of COM7.');
  assert.equal(says('mesh_messages_cleared', { port: 'COM7', count: 0 }),
    'Removed 0 Meshtastic messages of COM7.');
  assert.equal(says('mesh_messages_cleared', { count: -1 }), 'Removed the Meshtastic messages.');
});
