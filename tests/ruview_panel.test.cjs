// RuView keeps the last reading visible when it goes stale.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const panel = require('../src/ui/web/static/ruview_panel.js');
const { fakeDocument, all, byId, tagged, button } = require('./fake_dom.cjs');

const STATUS = { source: 'simulated', source_state: 'synthetic', waiting_for_frames: false, last_frame_age_ms: 40 };
const LATEST = { state: 'fresh', source: 'simulated', tick: 42, timestamp: 1794445200.1, age_ms: 38, node_count: 1,
  motion_level: 'present_still', presence: true, confidence: 0.82, mean_rssi: -40, variance: 0.8,
  motion_band_power: 0.12, breathing_band_power: 0.03, dominant_freq_hz: 0.25, posture: null,
  signal_quality_score: null, quality_verdict: null };
const VITALS = { withheld: false, breathing_rate_bpm: null, heart_rate_bpm: null, breathing_confidence: null,
  heartbeat_confidence: null, signal_quality: null, authority: 'abstained',
  abstention_reason: 'fresh explicit calibration with exactly one occupant and qualified evidence required', source: 'simulated' };
const good = (extra = {}) => ({ configured: true, reachable: true, problem: null, status: STATUS,
  info: { version: '0.3.5', source: 'simulated' }, latest: LATEST, nodes: [], vitals: VITALS, recording: null, read_at: 1.5, ...extra });
const NOT_SET_UP = { configured: false, reachable: false, problem: null, status: null, info: null, latest: null,
  nodes: null, vitals: null, recording: null, read_at: null };
const unreachable = { configured: true, reachable: false,
  problem: { kind: 'unreachable', message: 'No RuView server answers at that address. Check that it is running and that the address and port are right.' },
  status: null, info: null, latest: null, nodes: null, vitals: null, recording: null, read_at: 2.5 };

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

// Reading labels

test('each source state has its label, and only one of them is Live', () => {
  const labels = ['synthetic', 'live_verified', 'live_unverified', 'stale', 'disconnected'].map(s => panel.sourceLabel(s));
  assert.deepEqual(labels.map(l => l.label), ['Simulation', 'Live', 'Live, not verified', 'Stale', 'Waiting for frames']);
  assert.deepEqual(labels.map(l => l.live), [false, true, false, false, false]);
});

test('a source state this page does not know is Unknown with the raw value, never Live', () => {
  for (const raw of ['live', 'LIVE_VERIFIED', 'live_verified ', 'replay', '']) {
    assert.deepEqual(panel.sourceLabel(raw), { label: 'Unknown', live: false, raw });
  }
  for (const raw of [null, undefined, 7, true, {}]) {
    assert.deepEqual(panel.sourceLabel(raw), { label: 'Unknown', live: false, raw: null });
  }
});

// Reading age

test('a reading is fresh for ten seconds and stale after that', () => {
  assert.deepEqual(panel.freshness(1000, 10000), { stale: false, text: 'As of 9 seconds ago.' });
  assert.deepEqual(panel.freshness(1000, 11000), { stale: false, text: 'As of 10 seconds ago.' });
  assert.deepEqual(panel.freshness(1000, 12000), { stale: true, text: 'Stale. Last read 11 seconds ago.' });
  assert.deepEqual(panel.freshness(1000, 2000), { stale: false, text: 'As of 1 second ago.' });
  assert.deepEqual(panel.freshness(null, 5000), { stale: false, text: '' });
  assert.equal(panel.freshness(5000, 1000).text, 'As of 0 seconds ago.', 'a clock that went back is not negative');
});

// Missing values must stay distinct from zero.

test('a value the server did not report is unknown, and a real zero is zero', () => {
  assert.equal(panel.shown(null, 'dBm', 1), null);
  assert.equal(panel.shown(undefined), null);
  assert.equal(panel.shown('12'), null);
  assert.equal(panel.shown(NaN), null);
  assert.equal(panel.shown(0), '0');
  assert.equal(panel.shown(0, 'dBm', 1), '0.0 dBm');
  assert.equal(panel.shown(-40, 'dBm', 1), '-40.0 dBm');
});

test('the rows of a reading carry null for what is unknown', () => {
  const rows = Object.fromEntries(panel.latestRows(LATEST));
  assert.equal(rows.Motion, 'present_still');
  assert.equal(rows.Presence, 'yes');
  assert.equal(rows.Confidence, '82%');
  assert.equal(rows['Mean signal'], '-40.0 dBm');
  assert.equal(rows.Posture, null);
  assert.equal(rows['Signal quality'], null);
  assert.deepEqual(panel.latestRows({ state: 'stale', age_ms: 15000 }), []);
  assert.equal(panel.latestNote({ state: 'stale', age_ms: 15000 }), "The server's newest reading is 15 seconds old.");
  assert.equal(panel.latestNote({ state: 'no_data' }), 'The server has no reading yet.');
  assert.equal(panel.latestNote(null), 'The server did not give a reading.');
});

test('a node that never sent a frame has no age, no signal, and people only when the count is valid', () => {
  const rows = panel.nodeRows([
    { node_id: 7, status: 'stale', last_seen_ms: null, rssi_dbm: null, motion_level: 'absent', person_count: 0, person_count_valid: null, position_configured: true },
    { node_id: 42, status: 'active', last_seen_ms: 120, rssi_dbm: -55, motion_level: 'absent', person_count: 2, person_count_valid: false, position_configured: false },
  ]);
  assert.deepEqual(rows[0], ['7', 'stale', null, null, 'absent', '0', 'configured']);
  assert.deepEqual(rows[1], ['42', 'active', '120 ms ago', '-55.0 dBm', 'absent', null, 'default']);
});

test('vital signs say why they are missing', () => {
  assert.deepEqual(panel.vitalRows(VITALS).map(row => row[1]), [null, null, null, null, null]);
  assert.match(panel.vitalsNote(VITALS), /^The server is not publishing vital signs: fresh explicit calibration/);
  assert.equal(panel.vitalsNote({ ...VITALS, withheld: true }), 'The server is in privacy mode and withholds vital signs.');
  const published = { ...VITALS, authority: 'explicit_calibration', breathing_rate_bpm: 14.5, heart_rate_bpm: 62, breathing_confidence: 0.9 };
  assert.deepEqual(panel.vitalRows(published).slice(0, 3).map(row => row[1]), ['14.5 per minute', '62.0 per minute', '90%']);
  assert.equal(panel.vitalsNote(published), '');
});

// Status messages

test('the connection line is a sentence for each state', () => {
  const line = extra => panel.connectionLine({ loading: false, configured: true, reachable: true, problem: null, info: { version: '0.3.5' }, ...extra });
  assert.equal(panel.connectionLine({ loading: true }), 'Connecting…');
  assert.equal(line({ configured: false }), 'No RuView server is set up.');
  assert.equal(line({}), 'Connected to RuView 0.3.5.');
  assert.equal(line({ info: null }), 'Connected to a RuView server.');
  assert.equal(line({ reachable: false, problem: unreachable.problem }), unreachable.problem.message);
  assert.equal(line({ info: null, problem: { kind: 'unauthorized', message: 'The RuView server refused the token.' } }),
    'Connected to a RuView server. The RuView server refused the token.');
});

test('stop says which recording it will stop, or that it cannot know', () => {
  assert.match(panel.stopWording(null).note, /cannot say whether it is recording/);
  assert.equal(panel.stopWording(null).button, 'Stop recording');
  assert.deepEqual(panel.stopWording({ id: 'walk-01', startedHere: true }),
    { button: 'Stop walk-01', note: 'Recording walk-01, started here. The server stops whichever recording is active.' });
  assert.match(panel.stopWording({ id: 'theirs', startedHere: false }).note, /was not started here/);
});

test('what the recorder said is repeated in its own words', () => {
  assert.equal(panel.recorderOutcome({ success: true, recording_id: 'walk-01', watermark: 'SYNTHETIC' }, true),
    'Recording walk-01. The server marks it SYNTHETIC.');
  assert.equal(panel.recorderOutcome({ success: true, recording_id: 'walk-01', watermark: null }, true), 'Recording walk-01.');
  assert.equal(panel.recorderOutcome({ success: true, recording_id: 'walk-01', duration_secs: 12 }, false), 'Stopped walk-01 after 12 seconds.');
  assert.equal(panel.recorderOutcome({ success: false, error: 'recording already in progress', recording_id: 'theirs' }, true),
    'The server is already recording theirs. Stop that one first.');
  assert.equal(panel.recorderOutcome({ success: false, error: 'no recording in progress' }, false), 'The server said: no recording in progress');
  assert.equal(panel.recorderOutcome({ success: false }, false), 'The server refused and gave no reason.');
  assert.equal(panel.recorderOutcome('nonsense', true), 'The app sent an answer this page could not read.');
});

test('an answer that does not say true or false is not called a refusal', () => {
  for (const reply of [{}, { success: null, error: null, recording_id: null }, { success: 'false' }]) {
    assert.equal(panel.recorderOutcome(reply, true), 'The app sent an answer this page could not read.');
  }
});

test('a reply that is not a state is refused, and a part of the wrong kind is dropped', () => {
  for (const bad of [null, [], 'x', {}, { configured: true }, { configured: 'yes', reachable: true }]) {
    assert.throws(() => panel.parseState(bad));
  }
  const parsed = panel.parseState({ configured: true, reachable: true, problem: 'x', status: [], info: 5, latest: null,
    nodes: [1, { node_id: 3 }, 'x'], vitals: 'x', recording: { id: 7 } });
  assert.deepEqual(parsed, { configured: true, reachable: true, problem: null, status: null, info: null, latest: null,
    nodes: [{ node_id: 3 }], vitals: null, recording: null });
});

// Rendered readings

function page({ states = [], config = { url: '', token_set: false }, recordings = { recordings: [], problem: null }, posts = {} } = {}) {
  const doc = fakeDocument();
  const root = doc.createElement('div');
  const calls = [];
  const timers = [];
  const clock = { now: 100000, visible: true };
  let last = states.length ? null : NOT_SET_UP;
  const world = { states, config, recordings, posts };
  const reply = (ok, data) => Promise.resolve({ ok, json: () => Promise.resolve(data) });
  const view = panel.mount(doc, root, {
    csrf: 'tok',
    now: () => clock.now,
    visible: () => clock.visible,
    setTimeout: (run, ms) => { timers.push({ run, ms }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].run = null; },
    fetch: (url, options = {}) => {
      calls.push({ url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null, headers: options.headers || {} });
      if (options.method === 'POST') {
        const made = world.posts[url];
        const answer = typeof made === 'function' ? made(JSON.parse(options.body)) : made;
        if (answer === 'broken') return Promise.reject(new TypeError('Failed to fetch'));
        return reply(!(answer && answer.status >= 400), answer && answer.body !== undefined ? answer.body : answer);
      }
      if (url === '/api/ruview/config') return reply(true, world.config);
      if (url === '/api/ruview/recordings') return reply(true, world.recordings);
      if (world.states.length) last = world.states.shift();
      if (last && typeof last.then === 'function') return last.then(data => ({ ok: true, json: () => Promise.resolve(data) }));
      return last === 'broken' ? Promise.reject(new Error('offline')) : reply(true, last);
    },
  });
  const tick = async () => {
    const due = timers.filter(t => t.run);
    for (const t of due) { const run = t.run; t.run = null; run(); }
    await settle();
  };
  const texts = () => all(root, node => node.children.length === 0 && node.shown && node.textContent).map(node => node.textContent);
  const cardOf = title => all(root, node => node.className.split(' ').includes('ruview-card') &&
    tagged(node, 'h3')[0].children[0].textContent === title)[0];
  const cells = title => tagged(cardOf(title), 'tr').map(row => row.children.map(td => td.textContent));
  return { doc, root, view, calls, timers, clock, world, tick, texts, cardOf, cells,
    gets: url => calls.filter(c => c.url === url && c.method === 'GET').length };
}

test('with nothing set up the page says what RuView is and how to start one', async () => {
  const p = page();
  p.view.syncVisibility();
  await settle();

  const said = p.texts().join('\n');
  assert.match(said, /No RuView server is set up\./);
  assert.match(said, /RuView is a Wi-Fi sensing server that you run yourself/);
  assert.match(said, /docker run --rm -p 127\.0\.0\.1:3000:3000 -e CSI_SOURCE=simulated/);
  for (const title of ['Source', 'Latest reading', 'Nodes', 'Vital signs', 'Recordings']) assert.equal(p.cardOf(title).hidden, true, title);
  assert.equal(byId(p.root, 'ruview-url').value, '');
});

test('a connected server shows its source, its reading and that the values are fresh', async () => {
  const p = page({ states: [good()], config: { url: 'http://127.0.0.1:3000', token_set: true } });
  p.view.syncVisibility();
  await settle();

  const said = p.texts().join('\n');
  assert.match(said, /Connected to RuView 0\.3\.5\./);
  assert.match(said, /Simulation/);
  assert.match(said, /The server reads from: simulated\./);
  assert.match(said, /As of 0 seconds ago\./);
  assert.doesNotMatch(said, /RuView is a Wi-Fi sensing server/);
  assert.equal(byId(p.root, 'ruview-url').value, 'http://127.0.0.1:3000');
  assert.equal(byId(p.root, 'ruview-token').value, panel.MASK, 'a saved token is shown masked, never itself');
  assert.deepEqual(p.cells('Latest reading')[0], ['Motion', 'present_still']);
  assert.deepEqual(p.cells('Latest reading')[4], ['Posture', '—unknown'], 'a dash, and the word for a screen reader');
  assert.match(said, /The server lists no nodes\. A simulated source has none\./);
  const scroll = title => all(p.cardOf(title), node => node.className === 'ruview-scroll')[0];
  assert.equal(scroll('Nodes').hidden, true, 'no column headings over an empty list');
  assert.equal(scroll('Recordings').hidden, true);
  assert.equal(scroll('Latest reading').hidden, false);
});

test('the source line is marked live only for a verified live source that is fresh', async () => {
  const p = page({ states: [good({ status: { ...STATUS, source_state: 'live_verified', source: 'esp32' } })] });
  p.view.syncVisibility();
  await settle();
  const line = all(p.root, node => node.className.split(' ').includes('ruview-source'))[0];
  assert.equal(line.textContent, 'Live');
  assert.equal(line.classList.contains('ruview-live'), true);

  p.clock.now += 11000;
  p.view.render();
  assert.equal(line.classList.contains('ruview-live'), false, 'not live once the reading is stale');
});

test('a source state the page does not know is shown as Unknown beside what the server said', async () => {
  const p = page({ states: [good({ status: { ...STATUS, source_state: 'replay' } })] });
  p.view.syncVisibility();
  await settle();
  const line = all(p.root, node => node.className.split(' ').includes('ruview-source'))[0];
  assert.equal(line.textContent, 'Unknown (replay)');
  assert.equal(line.classList.contains('ruview-live'), false);
});

test('it polls every two seconds while it is seen, one request at a time, and stops when hidden', async () => {
  const p = page({ states: [good()] });
  p.view.syncVisibility();
  await settle();
  assert.equal(p.gets('/api/ruview/state'), 1);
  assert.deepEqual(p.timers.filter(t => t.run).map(t => t.ms), [panel.POLL_MS]);

  await p.tick();
  await p.tick();
  assert.equal(p.gets('/api/ruview/state'), 3);
  assert.equal(p.gets('/api/ruview/recordings'), 1, 'the costly list is read once, not polled');

  p.clock.visible = false;
  p.view.syncVisibility();
  await p.tick();
  assert.equal(p.gets('/api/ruview/state'), 3);
  assert.equal(p.timers.filter(t => t.run).length, 0);

  p.clock.visible = true;
  p.view.syncVisibility();
  await settle();
  assert.equal(p.gets('/api/ruview/state'), 4);
});

test('when the server stops answering the values stay, turn stale, and are replaced on return', async () => {
  const p = page({ states: [good(), unreachable] });
  p.view.syncVisibility();
  await settle();
  p.clock.now += 2000;
  await p.tick();

  let said = p.texts().join('\n');
  assert.match(said, /No RuView server answers at that address\./);
  assert.match(said, /As of 2 seconds ago\./);
  assert.deepEqual(p.cells('Latest reading')[0], ['Motion', 'present_still'], 'the last reading is still shown');
  assert.equal(p.cardOf('Latest reading').classList.contains('ruview-stale'), false);

  p.clock.now += 9000;
  await p.tick();
  said = p.texts().join('\n');
  assert.match(said, /Stale\. Last read 11 seconds ago\./);
  for (const title of ['Source', 'Latest reading', 'Nodes', 'Vital signs']) {
    assert.equal(p.cardOf(title).classList.contains('ruview-stale'), true, title);
  }

  p.world.states.push(good({ latest: { state: 'no_data' }, nodes: [{ node_id: 42, status: 'active', last_seen_ms: 5 }] }));
  await p.tick();
  said = p.texts().join('\n');
  assert.match(said, /Connected to RuView 0\.3\.5\./);
  assert.match(said, /The server has no reading yet\./);
  assert.deepEqual(p.cells('Latest reading'), [], 'nothing of the old reading is kept');
  assert.equal(p.cardOf('Latest reading').classList.contains('ruview-stale'), false);
  assert.equal(p.cells('Nodes')[1][0], '42');
});

test('a page that cannot read the app keeps what it showed and says so', async () => {
  const p = page({ states: [good(), 'broken'] });
  p.view.syncVisibility();
  await settle();
  await p.tick();

  const said = p.texts().join('\n');
  assert.match(said, /This page could not read the app\. The values shown are the last ones read\./);
  assert.deepEqual(p.cells('Latest reading')[0], ['Motion', 'present_still']);
});

test('text from the server is text on the page', async () => {
  const hostile = '<img src=x onerror=alert(1)>';
  const p = page({ states: [good({ latest: { ...LATEST, motion_level: hostile },
    nodes: [{ node_id: 1, status: hostile, last_seen_ms: 5 }] })],
    recordings: { recordings: [{ id: hostile, frames: 1, size_bytes: 10, modified_epoch: 1794445212 }], problem: null } });
  p.view.syncVisibility();
  await settle();

  assert.equal(tagged(p.root, 'img').length, 0);
  assert.equal(p.cells('Latest reading')[0][1], hostile);
  assert.equal(p.cells('Nodes')[1][1], hostile);
  assert.equal(p.cells('Recordings')[1][0], hostile);
});

test('saving sends the address and the token and takes what the app made of them', async () => {
  const p = page({ posts: { '/api/ruview/config': { url: 'http://127.0.0.1:3000', token_set: true } }, states: [NOT_SET_UP, good()] });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-url').value = ' http://127.0.0.1:3000/ ';
  byId(p.root, 'ruview-token').value = 's3cret';

  const event = tagged(p.root, 'form')[0].fire('submit');
  await settle();

  assert.equal(event.prevented, true);
  const sent = p.calls.find(c => c.method === 'POST');
  assert.deepEqual(sent.body, { url: ' http://127.0.0.1:3000/ ', token: 's3cret' });
  assert.equal(sent.headers['X-CSRF-Token'], 'tok');
  assert.equal(byId(p.root, 'ruview-url').value, 'http://127.0.0.1:3000');
  assert.equal(byId(p.root, 'ruview-token').value, panel.MASK);
  assert.match(p.texts().join('\n'), /Saved\./);
  assert.match(p.texts().join('\n'), /Connected to RuView 0\.3\.5\./);
});

test('a RuView address held for this run warns with the file problem as text', async () => {
  const problem = 'Could not write <img src=x> in settings.json.';
  const p = page({ posts: { '/api/ruview/config': { url: 'http://127.0.0.1:3000', token_set: false,
    problem, run_only: true } }, states: [NOT_SET_UP] });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-url').value = 'http://127.0.0.1:3000';
  const note = all(p.root, node => node.className.includes('ruview-form-note'))[0];
  note.innerHTML = 'untouched';
  tagged(p.root, 'form')[0].fire('submit');
  await settle();
  assert.equal(note.textContent,
    'In use now, but not written to disk. This change will be lost when the app closes. ' + problem);
  assert.equal(note.style.color, 'var(--red)');
  assert.equal(note.innerHTML, 'untouched');
});

test('a RuView address saved with a problem says saved and shows it as text', async () => {
  const problem = 'An older file was kept as <b>settings.old</b>.';
  const p = page({ posts: { '/api/ruview/config': { url: 'http://127.0.0.1:3000', token_set: false,
    problem } }, states: [NOT_SET_UP] });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-url').value = 'http://127.0.0.1:3000';
  const note = all(p.root, node => node.className.includes('ruview-form-note'))[0];
  note.innerHTML = 'untouched';
  tagged(p.root, 'form')[0].fire('submit');
  await settle();
  assert.equal(note.textContent, 'Saved. ' + problem);
  assert.equal(note.innerHTML, 'untouched');
});

test('clearing a RuView address with a problem says saved', async () => {
  const p = page({ posts: { '/api/ruview/config': { url: '', token_set: false,
    problem: 'An older file was kept.' } }, states: [NOT_SET_UP] });
  p.view.syncVisibility();
  await settle();
  tagged(p.root, 'form')[0].fire('submit');
  await settle();
  const note = all(p.root, node => node.className.includes('ruview-form-note'))[0];
  assert.equal(note.textContent, 'Saved. Address cleared. An older file was kept.');
});

test('an address the app refuses is answered with the app\'s own sentence', async () => {
  const p = page({ posts: { '/api/ruview/config': { status: 400, body: { error: 'RuView servers are expected on this computer or your local network.' } } } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-url').value = 'http://8.8.8.8:8080';

  tagged(p.root, 'form')[0].fire('submit');
  await settle();

  assert.match(p.texts().join('\n'), /RuView servers are expected on this computer or your local network\./);
  assert.equal(byId(p.root, 'ruview-url').value, 'http://8.8.8.8:8080', 'what was typed is left to be corrected');
});

test('start names the recording, stop says which one, and the list is read again after each', async () => {
  const started = { success: true, recording_id: 'walk-01', watermark: 'SYNTHETIC', error: null, duration_secs: null,
    recording: { id: 'walk-01', started_here: true, watermark: 'SYNTHETIC' } };
  const stopped = { success: true, recording_id: 'walk-01', duration_secs: 12, error: null, watermark: null, recording: null };
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': started, '/api/ruview/recording/stop': stopped } });
  p.view.syncVisibility();
  await settle();
  assert.equal(button(p.root, 'Stop recording').textContent, 'Stop recording');

  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.deepEqual(p.calls.find(c => c.url === '/api/ruview/recording/start').body, { id: 'walk-01' });
  assert.match(p.texts().join('\n'), /Recording walk-01\. The server marks it SYNTHETIC\./);
  assert.ok(button(p.root, 'Stop walk-01'));
  assert.equal(byId(p.root, 'ruview-recording-id').value, '');
  assert.equal(p.gets('/api/ruview/recordings'), 2);

  p.world.recordings = { recordings: [{ id: 'walk-01', frames: 120, size_bytes: 52011, modified_epoch: 1794445212 }], problem: null };
  button(p.root, 'Stop walk-01').click();
  await settle();

  assert.match(p.texts().join('\n'), /Stopped walk-01 after 12 seconds\./);
  assert.ok(button(p.root, 'Stop recording'));
  assert.deepEqual(p.cells('Recordings')[1].slice(0, 3), ['walk-01', '120', '50.8 KB']);
});

const EXACT_NOTE = 'Without it, the app adds _ and six characters that no recording on the server\'s list has. ' +
  'A recording another program starts under that same name between the app\'s look at the list and the start can ' +
  'still be written over: only the server could rule that out. With it, the name goes as typed, and a name already ' +
  'on the list is refused. If another program records under that name at the same moment, the server writes over ' +
  'that recording and still answers that it started.';

test('a start whose name could not be checked against the list says so', async () => {
  const note = 'The app could not read the server\'s list of recordings, so the name was not checked against it.';
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': { success: true, recording_id: 'walk_3f9a2c',
    watermark: null, error: null, duration_secs: null, recording: { id: 'walk_3f9a2c', started_here: true, watermark: null }, note } } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes('Recording walk_3f9a2c. ' + note));
});

test('no word on the page says a recording cannot be written over', async () => {
  const p = page({ states: [good()] });
  p.view.syncVisibility();
  await settle();
  assert.match(p.texts().join('\n'), /Use this exact name/);
  assert.doesNotMatch(p.texts().join('\n'),/cannot write over|cannot be overwritten|never writes? over|never overwrites?/i);
});

test('the exact name is a box of its own, with the risk said, and each tick is one start', async () => {
  const sent = [];
  const answer = body => {
    sent.push(body);
    const id = body.exact === true ? body.id : body.id + '_3f9a2c';
    return { success: true, recording_id: id, watermark: null, error: null, duration_secs: null,
      recording: { id, started_here: true, watermark: null } };
  };
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': answer } });
  p.view.syncVisibility();
  await settle();
  const box = byId(p.root, 'ruview-recording-exact');
  assert.ok(box, 'the box is on the page');
  assert.equal(box.type, 'checkbox');
  assert.equal(box.checked, false);
  assert.ok(tagged(p.root, 'label').some(label => label.htmlFor === box.id && label.textContent === 'Use this exact name'));
  assert.ok(p.texts().includes(EXACT_NOTE));

  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  assert.match(p.texts().join('\n'), /Recording walk-01_3f9a2c\./);

  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  box.checked = true;
  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.deepEqual(sent, [{ id: 'walk-01' }, { id: 'walk-01', exact: true }]);
  assert.equal(box.checked, false, 'a started exact name asks again next time');
});

test('a refused exact start unticks the box and leaves the name to be corrected', async () => {
  const p = page({ states: [good()], posts: {
    '/api/ruview/recording/start': { status: 409, body: { error: 'A recording named "walk-01" is already on the server. Starting it again would overwrite it.' } } } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  byId(p.root, 'ruview-recording-exact').checked = true;

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.equal(byId(p.root, 'ruview-recording-exact').checked, false, 'one tick is one request');
  assert.equal(byId(p.root, 'ruview-recording-id').value, 'walk-01');
  assert.deepEqual(p.calls.find(c => c.url === '/api/ruview/recording/start').body, { id: 'walk-01', exact: true });
});

test('an exact start the server answered without beginning unticks the box', async () => {
  const p = page({ states: [good()], posts: {
    '/api/ruview/recording/start': { success: false, error: 'recording already in progress', recording_id: 'theirs',
      watermark: null, duration_secs: null, recording: { id: 'theirs', started_here: false, watermark: null } } } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  byId(p.root, 'ruview-recording-exact').checked = true;

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.match(p.texts().join('\n'), /The server is already recording theirs\./);
  assert.equal(byId(p.root, 'ruview-recording-exact').checked, false, 'one tick is one request');
  assert.equal(byId(p.root, 'ruview-recording-id').value, 'walk-01');
});

const MAYBE_BEGAN = 'The connection to the RuView server broke before it answered. The app cannot tell whether the ' +
  'server began recording "walk_3f9a2c". Refresh the list of recordings before you start again.';
const MAYBE_STOPPED = 'The connection to the RuView server broke before it answered. The app cannot tell whether the ' +
  'recording stopped. Press Stop again to stop whatever the server is recording then.';
const unknown = error => ({ status: 502, body: { error, problem: { kind: 'no_answer', message: 'x' }, recording: null } });

test('a start that may have begun drops the stop label at once and reads the state and the list again', async () => {
  const p = page({ states: [good({ recording: { id: 'theirs', started_here: false, watermark: null } }), good()],
    posts: { '/api/ruview/recording/start': unknown(MAYBE_BEGAN) } });
  p.view.syncVisibility();
  await settle();
  assert.ok(button(p.root, 'Stop theirs'));
  const [states, lists] = [p.gets('/api/ruview/state'), p.gets('/api/ruview/recordings')];
  byId(p.root, 'ruview-recording-id').value = 'walk';
  byId(p.root, 'ruview-recording-exact').checked = true;

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes(MAYBE_BEGAN));
  assert.ok(button(p.root, 'Stop recording'), 'the neutral label, not a recording the page no longer knows');
  assert.equal(p.gets('/api/ruview/state'), states + 1, 'the state is asked for at once, not at the next poll');
  assert.equal(p.gets('/api/ruview/recordings'), lists + 1);
  assert.equal(byId(p.root, 'ruview-recording-exact').checked, false, 'one tick is one request');
  assert.equal(byId(p.root, 'ruview-recording-id').value, 'walk');
});

test('a start that may have begun under a name that was not checked says both', async () => {
  const note = 'The app could not read the server\'s list of recordings, so the name was not checked against it.';
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start':
    { status: 502, body: { ...unknown(MAYBE_BEGAN).body, note } } } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes(MAYBE_BEGAN + ' ' + note));
});

test('a stop that may have happened drops the stop label at once and reads the state and the list again', async () => {
  const p = page({ states: [good({ recording: { id: 'walk_3f9a2c', started_here: true, watermark: null } }), good()],
    posts: { '/api/ruview/recording/stop': unknown(MAYBE_STOPPED) } });
  p.view.syncVisibility();
  await settle();
  const [states, lists] = [p.gets('/api/ruview/state'), p.gets('/api/ruview/recordings')];

  button(p.root, 'Stop walk_3f9a2c').click();
  await settle();

  assert.ok(p.texts().includes(MAYBE_STOPPED));
  assert.ok(button(p.root, 'Stop recording'));
  assert.equal(p.gets('/api/ruview/state'), states + 1);
  assert.equal(p.gets('/api/ruview/recordings'), lists + 1);
});

test('a failure that says nothing may have happened keeps the label and waits for the next poll', async () => {
  const p = page({ states: [good({ recording: { id: 'walk_3f9a2c', started_here: true, watermark: null } })],
    posts: { '/api/ruview/recording/stop': { status: 502, body: { error: 'No RuView server answers at that address.',
      problem: { kind: 'unreachable', message: 'No RuView server answers at that address.' } } } } });
  p.view.syncVisibility();
  await settle();
  const states = p.gets('/api/ruview/state');

  button(p.root, 'Stop walk_3f9a2c').click();
  await settle();

  assert.match(p.texts().join('\n'), /No RuView server answers at that address\./);
  assert.ok(button(p.root, 'Stop walk_3f9a2c'));
  assert.equal(p.gets('/api/ruview/state'), states);
});

const LOST = 'The page got no answer it could read from the app. Nothing is known about what the server did.';
const LOST_EXACT = LOST + ' The server may have begun recording "walk-01". Refresh the list of recordings before you start again.';
const LOST_MADE = LOST + ' The server may have begun recording under a name that starts with "walk_". ' +
  'Refresh the list of recordings before you start again.';
const LOST_STOP = LOST + ' The recording may have stopped. Press Stop again to stop whatever the server is recording then.';
const THEIRS = { id: 'theirs', started_here: false, watermark: null };
const WALK = { id: 'walk_3f9a2c', started_here: true, watermark: null };
const began = recording => ({ success: true, recording_id: recording.id, watermark: null, error: null,
  duration_secs: null, recording });

test('a start the page lost drops a named label, says the name sent, and reads the state and the list', async () => {
  const answers = ['broken', began(WALK)];
  const p = page({ states: [good({ recording: THEIRS })], posts: { '/api/ruview/recording/start': () => answers.shift() } });
  p.view.syncVisibility();
  await settle();
  assert.ok(button(p.root, 'Stop theirs'));
  const [states, lists] = [p.gets('/api/ruview/state'), p.gets('/api/ruview/recordings')];
  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  byId(p.root, 'ruview-recording-exact').checked = true;

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes(LOST_EXACT));
  assert.ok(button(p.root, 'Stop recording'), 'the neutral label at once');
  assert.equal(p.gets('/api/ruview/state'), states + 1, 'the state is asked for at once');
  assert.equal(p.gets('/api/ruview/recordings'), lists + 1);
  assert.equal(byId(p.root, 'ruview-recording-id').value, 'walk-01');

  await p.tick();
  assert.equal(p.gets('/api/ruview/state'), states + 2);
  assert.ok(button(p.root, 'Stop recording'), 'the hint from before the lost start does not name the button again');

  byId(p.root, 'ruview-recording-id').value = 'walk';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  assert.ok(button(p.root, 'Stop walk_3f9a2c'), 'a start the server answered names it again');
});

test('a start the page lost from a neutral label says the name is not known in full', async () => {
  const p = page({ states: [good(), good({ recording: THEIRS })], posts: { '/api/ruview/recording/start': 'broken' } });
  p.view.syncVisibility();
  await settle();
  assert.ok(button(p.root, 'Stop recording'));
  byId(p.root, 'ruview-recording-id').value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes(LOST_MADE));
  assert.ok(button(p.root, 'Stop recording'), 'a hint that a poll brings after the lost start names nothing');
  await p.tick();
  assert.ok(button(p.root, 'Stop recording'));
});

test('a stop the page lost drops a named label and reads the state and the list', async () => {
  const answers = ['broken', { success: true, recording_id: 'walk_3f9a2c', watermark: null, error: null,
    duration_secs: 12, recording: null }];
  const p = page({ states: [good({ recording: WALK })], posts: {
    '/api/ruview/recording/stop': () => answers.shift(), '/api/ruview/recording/start': began(WALK) } });
  p.view.syncVisibility();
  await settle();
  const [states, lists] = [p.gets('/api/ruview/state'), p.gets('/api/ruview/recordings')];

  button(p.root, 'Stop walk_3f9a2c').click();
  await settle();

  assert.ok(p.texts().includes(LOST_STOP));
  assert.ok(button(p.root, 'Stop recording'));
  assert.equal(p.gets('/api/ruview/state'), states + 1);
  assert.equal(p.gets('/api/ruview/recordings'), lists + 1);
  await p.tick();
  assert.ok(button(p.root, 'Stop recording'), 'the hint from before the lost stop does not name the button again');

  button(p.root, 'Stop recording').click();
  await settle();
  assert.match(p.texts().join('\n'), /Stopped walk_3f9a2c after 12 seconds\./);
  byId(p.root, 'ruview-recording-id').value = 'walk';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  assert.ok(button(p.root, 'Stop walk_3f9a2c'));
});

test('a stop the page lost from a neutral label keeps it neutral until the recorder answers', async () => {
  const p = page({ states: [good({ recording: THEIRS }), good(), good({ recording: THEIRS })], posts: {
    '/api/ruview/recording/start': unknown(MAYBE_BEGAN), '/api/ruview/recording/stop': 'broken' } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  assert.ok(button(p.root, 'Stop recording'));

  button(p.root, 'Stop recording').click();
  await settle();

  assert.ok(p.texts().includes(LOST_STOP));
  assert.ok(button(p.root, 'Stop recording'), 'the hint the app held before names nothing');
  await p.tick();
  assert.ok(button(p.root, 'Stop recording'));
  p.world.posts['/api/ruview/recording/stop'] = { success: false, error: 'no recording in progress',
    recording_id: null, recording: null };
  button(p.root, 'Stop recording').click();
  await settle();
  assert.match(p.texts().join('\n'), /The server said: no recording in progress/);
  await p.tick();
  assert.ok(button(p.root, 'Stop theirs'), 'once the recorder answered, what the app knows names the button again');
});

test('a lost start drops the label at once while a poll is still out, and the poll does not bring it back', async () => {
  let answer;
  const held = new Promise(resolve => { answer = resolve; });
  const p = page({ states: [good({ recording: THEIRS }), held], posts: { '/api/ruview/recording/start': 'broken' } });
  p.view.syncVisibility();
  await settle();
  await p.tick();
  assert.ok(button(p.root, 'Stop theirs'), 'the poll that is out has not answered');
  byId(p.root, 'ruview-recording-id').value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.ok(p.texts().includes(LOST_MADE));
  assert.ok(button(p.root, 'Stop recording'), 'the neutral label before the poll that is out answers');
  answer(good({ recording: THEIRS }));
  await settle();
  assert.ok(button(p.root, 'Stop recording'));
});

test('a hint from before a start that may have begun does not name the button again', async () => {
  const p = page({ states: [good({ recording: THEIRS })], posts: { '/api/ruview/recording/start': unknown(MAYBE_BEGAN) } });
  p.view.syncVisibility();
  await settle();
  byId(p.root, 'ruview-recording-id').value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  await p.tick();

  assert.ok(button(p.root, 'Stop recording'));
});

test('the box is unticked after every start, whatever its answer', async () => {
  const answers = [{ success: true, recording_id: 'walk', watermark: null, error: null, duration_secs: null,
    recording: { id: 'walk', started_here: true, watermark: null } }, unknown(MAYBE_BEGAN),
  { status: 409, body: { error: 'refused' } }, { status: 502, body: { error: 'turned away' } }];
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': () => answers.shift() } });
  p.view.syncVisibility();
  await settle();
  const box = byId(p.root, 'ruview-recording-exact');
  for (let n = 0; n < 4; n++) {
    byId(p.root, 'ruview-recording-id').value = 'walk';
    box.checked = true;
    tagged(p.root, 'form')[1].fire('submit');
    await settle();
    assert.equal(box.checked, false, 'answer ' + n);
  }
  assert.equal(answers.length, 0);
});

const NAME_NOTE = 'Up to 57 characters, or 64 with Use this exact name. Blanks at the ends are removed.';
const TOO_LONG = 'With the seven characters the app adds, a name can have up to 57 characters. ' +
  'Shorten it, or tick Use this exact name.';

test('the name field says its limit and that blanks at the ends are removed, and the box raises the limit', async () => {
  const p = page({ states: [good()] });
  p.view.syncVisibility();
  await settle();
  const [field, box] = [byId(p.root, 'ruview-recording-id'), byId(p.root, 'ruview-recording-exact')];

  assert.ok(p.texts().includes(NAME_NOTE));
  assert.equal(field.maxLength, 57);
  box.checked = true;
  box.fire('change');
  assert.equal(field.maxLength, 64);
  box.checked = false;
  box.fire('change');
  assert.equal(field.maxLength, 57);
});

test('a name over the limit is refused on the page and nothing is sent', async () => {
  const sent = [];
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': body => {
    sent.push(body);
    return { success: true, recording_id: body.id, watermark: null, error: null, duration_secs: null, recording: null };
  } } });
  p.view.syncVisibility();
  await settle();
  const [field, box] = [byId(p.root, 'ruview-recording-id'), byId(p.root, 'ruview-recording-exact')];
  const submit = async () => { tagged(p.root, 'form')[1].fire('submit'); await settle(); };

  field.value = 'x'.repeat(58);
  await submit();
  assert.ok(p.texts().includes(TOO_LONG));
  assert.deepEqual(sent, []);

  box.checked = true;
  field.value = 'x'.repeat(65);
  await submit();
  assert.ok(p.texts().includes('A recording name can have up to 64 characters.'));
  assert.equal(box.checked, true, 'nothing was sent, so the yes stands');
  field.value = 'x'.repeat(64);
  await submit();
  field.value = 'x'.repeat(57);
  await submit();
  assert.deepEqual(sent, [{ id: 'x'.repeat(64), exact: true }, { id: 'x'.repeat(57) }]);
});

test('blanks at the ends of a name are removed before it is sent', async () => {
  const sent = [];
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': body => {
    sent.push(body);
    return { status: 409, body: { error: 'refused' } };
  } } });
  p.view.syncVisibility();
  await settle();
  const field = byId(p.root, 'ruview-recording-id');
  for (const typed of ['  walk  ', ' ' + 'x'.repeat(57) + '\t']) {
    field.value = typed;
    tagged(p.root, 'form')[1].fire('submit');
    await settle();
  }
  assert.deepEqual(sent, [{ id: 'walk' }, { id: 'x'.repeat(57) }]);
});

test('a ticked start that is sent takes the limit back to 57', async () => {
  const p = page({ states: [good()], posts: { '/api/ruview/recording/start': { status: 409, body: { error: 'refused' } } } });
  p.view.syncVisibility();
  await settle();
  const [field, box] = [byId(p.root, 'ruview-recording-id'), byId(p.root, 'ruview-recording-exact')];
  box.checked = true;
  box.fire('change');
  field.value = 'walk';

  tagged(p.root, 'form')[1].fire('submit');
  await settle();

  assert.equal(box.checked, false);
  assert.equal(field.maxLength, 57);
});

test('a refusal of the recorder is shown in the server\'s words', async () => {
  const p = page({ states: [good()], posts: {
    '/api/ruview/recording/start': { status: 409, body: { error: 'A recording named "walk-01" is already on the server. Starting it again would overwrite it.' } },
    '/api/ruview/recording/stop': { success: false, error: 'no recording in progress', recording_id: null, recording: null } } });
  p.view.syncVisibility();
  await settle();

  byId(p.root, 'ruview-recording-id').value = 'walk-01';
  tagged(p.root, 'form')[1].fire('submit');
  await settle();
  assert.match(p.texts().join('\n'), /Starting it again would overwrite it\./);
  assert.equal(byId(p.root, 'ruview-recording-id').value, 'walk-01');

  button(p.root, 'Stop recording').click();
  await settle();
  assert.match(p.texts().join('\n'), /The server said: no recording in progress/);
});

test('every control has a label and the connection line is announced politely', () => {
  const p = page();
  const inputs = tagged(p.root, 'input');
  const labels = tagged(p.root, 'label');
  assert.equal(inputs.length, 4);
  for (const input of inputs) assert.ok(labels.some(label => label.htmlFor === input.id && label.textContent), input.id);
  assert.equal(byId(p.root, 'ruview-token').type, 'password');
  const status = all(p.root, node => node.className.split(' ').includes('ruview-connection'))[0];
  assert.equal(status.getAttribute('role'), 'status');
  assert.equal(status.getAttribute('aria-live'), 'polite');
});

test('the page puts no text in through markup', () => {
  const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/ruview_panel.js'), 'utf8');
  assert.equal(/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(source), false);
});
