// The firmware card runs on a fake page with scripted server replies.
// The server can ask which build to use in response to a flash request.
// No hardware is flashed.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = require("./reform_views.cjs").source();
const start = source.indexOf('  // Firmware card: how a flash ended.');
const end = source.indexOf('  initFirmware();', start);
assert(start >= 0 && end > start);
const template = require("./reform_views.cjs").template();

async function settle() { for (let n = 0; n < 16; n++) await Promise.resolve(); }
// Compare values in the host realm so VM prototypes don't affect equality.
const plain = value => JSON.parse(JSON.stringify(value));

class El {
  constructor(fields = {}) {
    this.style = {}; this.dataset = {}; this.textContent = ''; this.value = '';
    this.children = []; this.listeners = {}; this.html = ''; this.focused = 0;
    Object.assign(this, fields);
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  fire(type, event = {}) { for (const fn of this.listeners[type] || []) fn(event); }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  set innerHTML(value) {
    this.html = value;
    if (value === '') { for (const child of this.children) child.parentNode = null; this.children = []; }
  }
  append(...nodes) { for (const node of nodes) this.appendChild(node); }
  after(node) { this.nextElementSibling = node; }
  remove() { this.parentNode.children = this.parentNode.children.filter(node => node !== this); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get lastChild() { return this.children.at(-1) || null; }
  get innerHTML() { return this.html; }
  querySelectorAll() { return []; }
  focus() { this.focused += 1; }
  get options() { return this.children.map(child => [child.value, child.textContent]); }
}

const ESP32_BUILDS = [{ name: 'fw_old_hardware.bin', label: 'ESP32 with an ILI9341' },
                      { name: 'fw_cyd_2432S028.bin', label: '' }];
const EVERY_BUILD = [...ESP32_BUILDS, { name: 'fw_multiboardS3.bin', label: 'ESP32-S3 boards' }];
const ASKS = { port: 'COM9', percent: 0, done: true, success: false, wrote: false, verified: false,
  chip: 'esp32', choose_from: ESP32_BUILDS,
  message: 'Nothing was written yet. This firmware has 2 builds for an ESP32. Choose the one for '
    + 'your board and press Flash again.' };
const NO_ANSWER = { port: 'COM9', percent: 0, done: true, success: false, wrote: false, verified: false,
  chip: '', choose_from: [],
  message: 'Nothing was written. The board did not answer, so its chip is not known. Hold BOOT '
    + 'while you press Flash, and check the cable and the port.' };

function page(answer = {}, listed = { variants: EVERY_BUILD }, modes = []) {
  const byId = {};
  for (const id of ['fw-jobs', 'fw-ports', 'fw-port-msg', 'fw-log', 'fw-bar', 'fw-status', 'fw-pct', 'fw-bootcallout']) {
    byId[id] = new El();
  }
  byId['fw-bootcallout'].style.display = 'none';
  byId['fw-version'] = new El({ dataset: { profile: 'Marauder' } });
  byId['fw-running'] = new El();
  byId['fw-update'] = new El({ hidden: true });
  byId['fw-full'] = new El({ hidden: true });
  byId['fw-update-note'] = new El();
  const picker = new El({ dataset: { profile: 'Marauder' } });
  picker.appendChild(new El({ value: '', textContent: 'No build chosen' }));
  const other = new El({ dataset: { profile: 'Bruce' } });
  const button = new El({ dataset: { profile: 'Marauder' } });
  const orphan = new El({ dataset: { profile: 'No Picker' } });
  let identity = {};
  const gets = [], posts = [], notes = [], timers = [], handlers = {};
  const context = vm.createContext({
    Array, String, Promise, encodeURIComponent,
    document: {
      getElementById: id => byId[id] || null,
      createElement: () => new El(),
      querySelectorAll: selector => ({ '.fw-variant': [picker, other], '.fw-flash': [button, orphan],
        '.fw-mode': modes }[selector] || []),
      querySelector: selector => ({ '.fw-variant[data-profile="Marauder"]': picker,
        '.fw-variant[data-profile="Bruce"]': other }[selector] || null),
    },
    window: { confirm: () => true },
    getJSON: url => { gets.push(url); return Promise.resolve(listed); },
    postJSON: (url, body) => {
      posts.push({ url, body });
      // A refusal comes as postJSON rejects one: with the server's error, or its status. A
      // reply per address is a table of them.
      const said = answer[url] || answer;
      if ('rejects' in said) return Promise.reject(said.rejects);
      if (url === '/api/flash') {
        identity = { port: body.port, profile: body.profile_id, flash: 'aabbccdd', ...said };
        return Promise.resolve(identity);
      }
      return Promise.resolve(said);
    },
    appendLine: (el, kind, text) => { el.appendChild(new El({ className: kind, textContent: text })); },
    ensureSocket: () => {},
    socket: { on: (name, handler) => { handlers[name] = handler; } },
    notifyDesktop: (title, body) => notes.push([title, body]),
    replacePickerRows: () => {}, devicePickerRow: () => '',
    setTimeout: (fn, delay) => timers.push({ fn, delay }), clearTimeout: () => {},
  });
  context.ctx = context;
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../src/ui/web/static/firmware_end.js'), 'utf8'), context);
  vm.runInContext(source.slice(start, end), context);
  context.initFirmware();
  byId['fw-ports'].fire('click', { target: { closest: () => ({ dataset: { port: 'COM9' } }) } });
  return { handlers, context, byId, picker, other, button, orphan, gets, posts, notes, timers,
    log: () => byId['fw-log'].children.map(line => [line.className, line.textContent]),
    status: () => [byId['fw-status'].textContent, byId['fw-status'].style.color],
    says: message => handlers.flash_progress({ ...identity, port: 'COM9', percent: 0, message }),
    ends: event => handlers.flash_progress({ ...identity, ...event }) };
}

// Flash results

test('a flash ends in words that say what happened', () => {
  const { context } = page();
  const ending = event => { const e = context.flashEnding(event); return [e.text, e.cls, !!e.choose]; };
  assert.deepEqual(ending({ success: true, wrote: true, verified: true }),
    ['Written and verified.', 'ok', false]);
  assert.deepEqual(ending({ success: true, wrote: true, verified: false }),
    ['Write reported. Contents unverified.', 'ok', false]);
  assert.deepEqual(ending(ASKS), [ASKS.message, '', true]);
  assert.deepEqual(ending(NO_ANSWER), [NO_ANSWER.message, 'er', false]);
  assert.deepEqual(ending({ success: false, wrote: true, choose_from: [] }), [unknown, 'er', false]);
});

const unknown = 'Board state unknown. Check the board before retrying.';
const target = 'Marauder on COM9';

test('a tool error leaves the board contents unknown on the card', () => {
  const { context } = page();
  const ending = context.flashEnding({ success: false, wrote: true,
    message: 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.' });
  assert.equal(ending.text, 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.');
  assert.equal(ending.good, false);
});

test('a partition name with markup reaches the flash card as text', () => {
  const p = page();
  const message = 'Nothing was written. The partition "<svg onload=1>" overlaps the app.';
  p.ends({ port: 'COM9', percent: 0, done: true, success: false, wrote: false,
    verified: false, choose_from: [], message });

  assert.deepEqual(p.log().at(-1), ['er', message]);
  const line = p.byId['fw-log'].lastChild;
  assert.equal(line.textContent, message);
  assert.equal(line.innerHTML, '');
});

test('a tool error leaves the board contents unknown on the card', () => {
  const { context } = page();
  const ending = context.flashEnding({ success: false, wrote: true,
    message: 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.' });
  assert.equal(ending.text, 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.');
  assert.equal(ending.good, false);
});

test('a partition name with markup reaches the flash card as text', () => {
  const p = page();
  const message = 'Nothing was written. The partition "<svg onload=1>" overlaps the app.';
  p.ends({ port: 'COM9', percent: 0, done: true, success: false, wrote: false,
    verified: false, choose_from: [], message });

  assert.deepEqual(p.log().at(-1), ['er', message]);
  const line = p.byId['fw-log'].lastChild;
  assert.equal(line.textContent, message);
  assert.equal(line.innerHTML, '');
});

test('builds that come with a flash that did write are not a question', () => {
  const { context } = page();
  const ending = context.flashEnding({ success: false, wrote: true, choose_from: ESP32_BUILDS });
  assert.equal(ending.text, unknown);
  assert.equal(ending.choose, undefined);
});

test('an unknown write does not claim failure or offer another build', () => {
  // A backend that answers yes or no does not say whether it wrote, and the route sends null.
  const { context } = page();
  const ending = context.flashEnding({ success: false, wrote: null, verified: false, choose_from: [] });
  assert.deepEqual([ending.text, ending.cls, ending.good], [unknown, 'er', false]);
  assert.equal(context.flashEnding({ success: true, wrote: null, verified: false }).text,
    unknown);
  assert.equal(context.flashEnding({ success: false, wrote: null, choose_from: ESP32_BUILDS }).text,
    unknown,
    'builds are a question only when it is known that nothing was written');
});

test('an answer without complete outcome fields makes no physical claim', () => {
  const { context } = page();
  for (const event of [{ success: true }, { success: false },
    { success: false, choose_from: ESP32_BUILDS }]) {
    assert.equal(context.flashEnding(event).text,
      unknown);
  }
});

test('no ending claims a verification that was not reported', () => {
  assert.equal(source.includes('Flashed + verified'), false);
  assert.equal((source.match(/Flashed and verified/g) || []).length, 0);
});

// Build picker

test('the builds for the chip take the place of what the picker held, and the keyboard goes there', () => {
  const { context, picker } = page();
  picker.appendChild(new El({ value: 'stale.bin', textContent: 'stale.bin' }));
  picker.value = 'stale.bin';

  context.offerBuilds(picker, ESP32_BUILDS);

  assert.deepEqual(picker.options, [['', 'Choose a build…'],
    ['fw_old_hardware.bin', 'fw_old_hardware.bin — ESP32 with an ILI9341'],
    ['fw_cyd_2432S028.bin', 'fw_cyd_2432S028.bin']]);
  assert.equal(picker.value, '');
  assert.equal(picker.dataset.loaded, '1');
  assert.equal(picker.focused, 1);
});

test('the connected version is compared numerically and cleared on a port change', async () => {
  // A read with no matching reply offers the full flash alone: an update needs the board's answer.
  for (const [running, expected, offered, full = offered] of [
    ['v1.9.0', /older than the listed release v1\.21\.1/, true],
    ['v1.21.1', /^Running v1\.21\.1\. Up to date/, false], ['v1.22.0', /newer/, false],
    [null, /^Running version unknown\. No matching reply\. An update needs a version the board answered\./, false, true]]) {
    const p = page({ running, reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
    p.picker.fire('focus');
    await settle();
    p.byId['fw-version'].fire('click');
    await settle();
    assert.deepEqual(plain(p.posts), [{ url: '/api/command', body: {
      port: 'COM9', command: 'protocolinfo', read_version: true } }]);
    assert.match(p.byId['fw-running'].textContent, expected);
    assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [!offered, !full]);
    if (offered) assert.equal(p.byId['fw-update'].textContent, 'Update to v1.21.1');
    p.byId['fw-ports'].fire('click', { target: { closest: () => ({ dataset: { port: 'Other' } }) } });
    assert.equal(p.byId['fw-running'].textContent, '');
    assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true]);
  }
});

test('a refused version read offers no update, and a board of another firmware no flash either', async () => {
  for (const [rejects, expected, full] of [
    ['not_marauder', /^Version not read\. The app does not know this board as a Marauder board, so no update is offered\. To put Marauder on it, flash it in full from its row\.$/, false],
    ['No active connection on COM9', /^Version not read\. No active connection on COM9\. An update needs the version read first\. A full flash sets up any board\.$/, true],
    [500, /^Version not read\. Check the connection\. An update needs the version read first\./, true]]) {
    const p = page({ rejects }, { variants: EVERY_BUILD, release: 'v1.21.1' });
    p.picker.fire('focus');
    await settle();
    p.byId['fw-version'].fire('click');
    await settle();

    assert.match(p.byId['fw-running'].textContent, expected, String(rejects));
    assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, !full],
      String(rejects));
    assert.equal(p.byId['fw-update-note'].textContent, '');
    assert.equal(p.byId['fw-version'].disabled, false);
  }
});

test('a version read across a change of the board offers nothing and asks for another read', async () => {
  const p = page({ rejects: 'stale_read' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  p.picker.fire('focus');
  await settle();
  p.byId['fw-version'].fire('click');
  await settle();

  assert.equal(p.byId['fw-running'].textContent, 'Version not read. The connection or the board ' +
    'on this port changed while it was read, so no update is offered. Read the version again.');
  assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true]);
});

test('a reading the server did not name offers no update', async () => {
  const p = page({ running: 'v1.20.0' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  p.picker.fire('focus');
  await settle();
  p.byId['fw-version'].fire('click');
  await settle();

  assert.match(p.byId['fw-running'].textContent, /older than the listed release/);
  assert.equal(p.byId['fw-update'].hidden, true);
});

test('the update offer ends when the device list shows its connection changed', async () => {
  const COM9 = { port: 'COM9', connected: true, firmware: 'marauder' };
  for (const [label, devices] of [['disconnected', [{ ...COM9, connected: false }]],
    ['gone', []], ['another firmware', [{ ...COM9, firmware: 'ghostesp' }]]]) {
    const p = page({ running: 'v1.20.0', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
    p.context.window.__fwSyncPorts([COM9]);
    p.picker.fire('focus');
    await settle();
    p.byId['fw-version'].fire('click');
    await settle();
    p.context.window.__fwSyncPorts([COM9]);
    assert.equal(p.byId['fw-update'].hidden, false, label);

    p.context.window.__fwSyncPorts(devices);
    assert.equal(p.byId['fw-running'].textContent,
      'The connection on COM9 changed. Read the version again.', label);
    assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true], label);
    p.byId['fw-update'].fire('click');
    await settle();
    assert.deepEqual(p.posts.map(post => post.url), ['/api/command'], label);
  }
});

test('an update the server finds stale writes nothing and asks for another read', async () => {
  const p = page({ '/api/command': { running: 'v1.20.0', reading: 'r1' },
    '/api/flash': { rejects: 'stale_read' } }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  p.picker.fire('focus');
  await settle();
  p.byId['fw-version'].fire('click');
  await settle();
  p.byId['fw-update'].fire('click');
  await settle();

  const said = 'The connection or the board on COM9 changed after its version was read. ' +
    'Nothing was written. Read the version again.';
  assert.equal(plain(p.posts.at(-1).body).reading, 'r1');
  assert.equal(p.byId['fw-running'].textContent, said);
  assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true]);
  assert.deepEqual(p.log().at(-1), ['er', said]);
});

test('an older board is offered the update first, which writes the app alone and says what it keeps', async () => {
  const p = page({ running: 'v1.20.0', flash: 'f1', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  const asked = [];
  p.context.window.confirm = text => { asked.push(text); return true; };
  p.picker.fire('focus');
  await settle();
  p.picker.value = 'fw_multiboardS3.bin';
  p.byId['fw-version'].fire('click');
  await settle();

  assert.equal(p.byId['fw-update'].hidden, false);
  assert.match(p.byId['fw-update-note'].textContent, /empties the data that says which slot to start/);
  p.byId['fw-update'].fire('click');
  await settle();

  assert.deepEqual(plain(p.posts.at(-1)), { url: '/api/flash', body: { port: 'COM9',
    profile_id: 'Marauder', variant: 'fw_multiboardS3.bin', mode: 'app', reading: 'r1' } });
  assert.equal(asked.length, 1);
  assert.match(asked[0], /^Update Marauder on COM9\?\n\nRunning v1\.20\.0\. Update to v1\.21\.1\. /);
  assert.match(asked[0], /into the app partition that the board's own partition table gives/);
  assert.match(asked[0], /Not written: the bootloader, the partition table, NVS, the SPIFFS partition where Marauder keeps its settings, and the SD card\./);
  assert.match(asked[0], /nothing is written and a full flash is offered/);
});

test('the full flash beside the update asks for the whole boot chain', async () => {
  const p = page({ running: null, flash: 'f1', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  const asked = [];
  p.context.window.confirm = text => { asked.push(text); return true; };
  p.picker.fire('focus');
  await settle();
  p.byId['fw-version'].fire('click');
  await settle();
  p.byId['fw-full'].fire('click');
  await settle();

  assert.deepEqual(plain(p.posts.at(-1).body), { port: 'COM9', profile_id: 'Marauder', variant: '',
    mode: 'full' });
  assert.match(asked[0], /^Flash Marauder to COM9\?\n\nFull requests the app and boot files/);
});

test('a version read before the build list asks for the list and then compares', async () => {
  const p = page({ running: 'v1.21.1', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });

  p.byId['fw-version'].fire('click');
  await settle();

  assert.deepEqual(p.gets, ['/api/variants?profile=Marauder']);
  assert.match(p.byId['fw-running'].textContent, /Up to date/);
  assert.equal(p.byId['fw-update'].hidden, true);
});

test('a board written after a read is no longer said to run the version read', async () => {
  const p = page({ running: 'v1.20.0', flash: 'f1', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
  p.picker.fire('focus');
  await settle();
  p.picker.value = 'fw_multiboardS3.bin';
  p.byId['fw-version'].fire('click');
  await settle();
  p.byId['fw-update'].fire('click');
  await settle();

  p.ends({ port: 'COM9', profile: 'Marauder', flash: 'f1', percent: 100, done: true, success: true,
    wrote: true, verified: true, chip: 'esp32s3', mode: 'app', message: 'Flash complete' });

  assert.equal(p.byId['fw-running'].textContent,
    'The board was written. Connect and read the running version again.');
  assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true]);
});

test('a flash whose write is not known clears the version read without saying the board was written', async () => {
  for (const [ending, said] of [
    [{ success: false, wrote: null, verified: false }, 'The board may have been written.'],
    [{ success: false, wrote: true, verified: false }, 'The board may have been written.'],
    [{ success: true, wrote: null, verified: false }, 'The board may have been written.'],
    [{ success: false, wrote: false, verified: false }, null]]) {
    const p = page({ running: 'v1.20.0', flash: 'f1', reading: 'r1' }, { variants: EVERY_BUILD, release: 'v1.21.1' });
    p.picker.fire('focus');
    await settle();
    p.picker.value = 'fw_multiboardS3.bin';
    p.byId['fw-version'].fire('click');
    await settle();
    p.byId['fw-update'].fire('click');
    await settle();

    p.ends({ port: 'COM9', profile: 'Marauder', flash: 'f1', percent: 0, done: true,
      chip: 'esp32s3', mode: 'app', choose_from: [], message: 'The board contents are not known.',
      ...ending });

    const running = p.byId['fw-running'].textContent;
    if (said) {
      assert.equal(running, said + ' Connect and read the running version again.',
        JSON.stringify(ending));
      assert.deepEqual([p.byId['fw-update'].hidden, p.byId['fw-full'].hidden], [true, true]);
    } else {
      assert.match(running, /^Running v1\.20\.0, older than the listed release/,
        'nothing written leaves the version read');
    }
  }
});

test('the picker is filled with every build once, when it is first opened', async () => {
  const p = page();

  p.picker.fire('focus');
  await settle();
  p.picker.fire('focus');
  await settle();

  assert.deepEqual(p.gets, ['/api/variants?profile=Marauder']);
  assert.deepEqual(p.picker.options.map(option => option[0]),
    ['', 'fw_old_hardware.bin', 'fw_cyd_2432S028.bin', 'fw_multiboardS3.bin']);
});

test('the picker says why the profile has no compatible release build', async () => {
  const reason = 'This profile\'s board rules do not accept any build in this release. Nothing is offered for flashing.';
  const p = page({}, { variants: [], fetched: true, problem: reason });

  p.picker.fire('focus');
  await settle();

  assert.deepEqual(p.picker.options, [['', reason]]);
});

test('a board-rule refusal names no physical board and offers no rejected build', () => {
  const p = page();
  const message = 'Nothing was written. This profile\'s board rules do not accept fw.dfu for Pico or Tiny. Choose a build accepted by this profile.';

  p.ends({ port: 'COM9', percent: 0, done: true, success: false, wrote: false, verified: false,
    chip: 'rp2040', choose_from: [], message });

  assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
  assert.deepEqual(p.status(), [message, 'var(--red)']);
  assert.deepEqual(p.log().at(-1), ['er', message]);
});

// Build selection during a flash request

test('with no build chosen the card flashes, is asked, offers the builds and flashes the one chosen', async () => {
  const p = page();

  p.button.fire('click');
  await settle();
  assert.deepEqual(plain(p.posts),
    [{ url: '/api/flash', body: { port: 'COM9', profile_id: 'Marauder', variant: '' } }]);

  p.ends(ASKS);
  assert.deepEqual(p.status(), [ASKS.message, 'var(--tx)']);
  assert.deepEqual(p.picker.options.map(option => option[0]), ['', 'fw_old_hardware.bin', 'fw_cyd_2432S028.bin']);
  assert.equal(p.picker.focused, 1);
  assert.equal(p.byId['fw-pct'].textContent, '');
  assert.deepEqual(p.notes, [[target, ASKS.message]]);
  assert.deepEqual(p.log().at(-1), ['rx', ASKS.message], 'a question is not an error');
  assert.deepEqual(p.other.options, [], 'another firmware\'s picker was filled');

  p.picker.fire('focus');
  await settle();
  assert.deepEqual(p.gets, [], 'the builds for the chip were replaced by the list of every build');

  p.picker.value = 'fw_cyd_2432S028.bin';
  p.button.fire('click');
  await settle();
  assert.deepEqual(plain(p.posts[1].body),
    { port: 'COM9', profile_id: 'Marauder', variant: 'fw_cyd_2432S028.bin' });
  assert.equal(p.posts.length, 2);

  p.ends({ port: 'COM9', percent: 100, done: true, success: true, wrote: true, verified: true,
    chip: 'esp32', choose_from: [], message: 'Flash complete' });
  assert.deepEqual(p.status(), ['Flash complete', 'var(--green)']);
  assert.equal(p.byId['fw-pct'].textContent, '100%');
  assert.deepEqual(p.notes[1], [target, 'Flash complete']);
});

test('a flash names the board the device list showed on its port when the person confirmed', async () => {
  const p = page();
  const COM9 = { port: 'COM9', connected: true, firmware: 'marauder', board: 'b'.repeat(64) };
  p.context.window.__fwSyncPorts([COM9]);
  p.context.window.confirm = () => {
    // Another board is put on the port while the person reads the question.
    p.context.window.__fwSyncPorts([{ ...COM9, board: 'c'.repeat(64) }]);
    return true;
  };
  p.button.fire('click');
  await settle();
  assert.deepEqual(plain(p.posts), [{ url: '/api/flash', body: { port: 'COM9', profile_id: 'Marauder',
    variant: '', board: 'b'.repeat(64) } }]);
});

const MODE_WORDS = {
  '': 'The profile chooses the mode and may erase the whole flash. Settings and user data are not guaranteed to remain.',
  app: 'App only leaves the boot files in place and requests no full erase. It does not promise to preserve settings or user data. A profile requiring an erase is refused.',
  full: 'Full requests the app and boot files where available. It may replace boot files and erase settings and user data. A missing boot chain is refused.',
};

function modeControl(value, own) {
  const review = new El();
  const select = new El({ value, dataset: { profile: 'Marauder', mode: own },
    parentElement: { parentElement: { querySelector: selector => selector === '.fw-mode-review' ? review : null } } });
  return { select, review };
}

for (const [value, own, words, mode] of [
  ['', 'full', 'The profile chooses Full. ' + MODE_WORDS.full, 'full'],
  ['', 'app', 'The profile chooses App only. ' + MODE_WORDS.app, 'app'],
  ['app', 'full', MODE_WORDS.app, 'app'],
  ['full', 'app', MODE_WORDS.full, 'full'],
  [undefined, undefined, MODE_WORDS[''], undefined]]) {
  test(`the question names the mode that is sent: chosen ${value}, the profile's ${own}`, async () => {
    const select = own && modeControl(value, own).select;
    const p = page({}, undefined, own ? [select] : []);
    const asked = [];
    p.context.window.confirm = text => {
      asked.push(text);
      // The mode control changes while the person reads the question.
      if (select) select.value = select.dataset.mode = mode === 'app' ? 'full' : 'app';
      return true;
    };
    p.button.fire('click');
    await settle();
    assert.equal(asked.length, 1);
    assert.ok(asked[0].startsWith('Flash Marauder to COM9?\n\n' + words + '\n\n'), asked[0]);
    assert.deepEqual(plain(p.posts), [{ url: '/api/flash',
      body: { port: 'COM9', profile_id: 'Marauder', variant: '', ...(mode ? { mode } : {}) } }]);
  });
}

test('the line under the mode control names the mode the profile chooses', () => {
  const { select, review } = modeControl('', 'full');
  page({}, undefined, [select]);
  assert.equal(review.textContent, 'The profile chooses Full. ' + MODE_WORDS.full);
  select.value = 'app';
  select.fire('change');
  assert.equal(review.textContent, MODE_WORDS.app);
  select.value = '';
  select.fire('change');
  assert.equal(review.textContent, 'The profile chooses Full. ' + MODE_WORDS.full);
});

test('a flash that was written and not verified says only that it was flashed', async () => {
  const p = page();
  p.button.fire('click');
  await settle();

  p.ends({ port: 'COM9', percent: 100, done: true, success: true, wrote: true, verified: false,
    chip: 'esp32', choose_from: [], message: 'Flash complete' });

  assert.deepEqual(p.status(), ['Flash complete', 'var(--green)']);
});

test('a board that did not answer: nothing was written, the BOOT hint shows, the picker is left alone', async () => {
  const p = page();
  p.button.fire('click');
  await settle();

  p.ends(NO_ANSWER);

  assert.deepEqual(p.status(), [NO_ANSWER.message, 'var(--red)']);
  assert.equal(p.byId['fw-bootcallout'].style.display, '');
  assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
  assert.equal(p.picker.focused, 0);
  assert.deepEqual(p.notes, [[target, NO_ANSWER.message]]);
});

test('a write without a successful end says to check the board, with no BOOT hint', async () => {
  const p = page();
  p.button.fire('click');
  await settle();

  p.ends({ port: 'COM9', percent: 0, done: true, success: false, wrote: true, verified: false,
    chip: 'esp32', choose_from: [], message: 'Flash failed' });

  assert.deepEqual(p.status(), ['Flash failed', 'var(--red)']);
  assert.equal(p.byId['fw-status'].nextElementSibling.children[0].textContent,
    'The board may have changed. Check it before retrying.');
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
});

test('the builds of a flash on another port are not offered here', async () => {
  const p = page();
  p.button.fire('click');
  await settle();

  p.ends({ ...ASKS, port: 'COM3' });

  assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
  assert.deepEqual(p.status(), ['Starting…', 'var(--tx)']);
});

test('a firmware with no picker on the page is asked about without an error', async () => {
  const p = page();
  p.orphan.fire('click');
  await settle();

  p.ends(ASKS);

  assert.deepEqual(p.status(), [ASKS.message, 'var(--tx)']);
  assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
});

test('builds offered before any flash was started here go nowhere', () => {
  const p = page();
  p.ends(ASKS);
  assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
});

// Only one final log entry per flash

const COMPLETE = { port: 'COM9', percent: 100, done: true, success: true, wrote: true, verified: true,
  chip: 'esp32', choose_from: [], message: 'Flash complete' };
const FAILED = { port: 'COM9', percent: 0, done: true, success: false, wrote: true, verified: false,
  chip: 'esp32', choose_from: [], message: 'Flash failed' };

function assertBootHelp(p) {
  const callout = p.byId['fw-bootcallout'];
  assert.equal(callout.style.display, '');
  assert.match(callout.textContent, /hold BOOT/i);
}

test('download mode instructions are visible before confirming a flash', () => {
  assert.match(template, /<details class="fw-help notebar" open>.*Hold BOOT/);
  const p = page();
  let prompt = '';
  p.context.window.confirm = text => { prompt = text; return false; };
  p.button.fire('click');
  assert.match(prompt, /hold BOOT/i);
  assert.deepEqual(p.posts, []);
});

for (const marker of ['Failed to connect', 'Wrong boot mode', 'No serial data received',
  'Invalid head of packet', 'A fatal error occurred', 'Could not open', 'The board did not answer']) {
  test(marker + ' in the output keeps BOOT help visible through the final failure', async () => {
    const p = page();
    p.button.fire('click');
    await settle();
    p.says('esptool: ' + marker + '.');
    assertBootHelp(p);
    p.says('[exit 2]');
    assertBootHelp(p);
    p.ends(FAILED);
    assertBootHelp(p);
  });

  test(marker + ' in the outcome alone shows BOOT help', async () => {
    const p = page();
    p.button.fire('click');
    await settle();
    p.ends({ ...FAILED, message: 'Flash failed. ' + marker + '.' });
    assertBootHelp(p);
  });
}

test('a matching flash with no progress offers BOOT help after twelve seconds', async () => {
  const request = { port: 'COM9', profile: 'Marauder', flash: 'abc12345' };
  const p = page(request);
  p.button.fire('click');
  await settle();
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  assert.equal(p.timers[0].delay, 12000);
  p.timers[0].fn();
  assert.match(p.status()[0], /may not be in download mode/i);
  assert.match(p.log().at(-1)[1], /hold BOOT and try again/i);
  assertBootHelp(p);
  p.ends({ ...COMPLETE, ...request });
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
});

test('progress cancels the timeout and a port error keeps its own advice alongside BOOT help', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  p.says('Connecting...');
  p.timers[0].fn();
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  p.ends({ ...NO_ANSWER, not_read: 'no port', message: 'Could not open COM9' });
  assert.match(p.byId['fw-bootcallout'].textContent, /serial monitor/);
  assertBootHelp(p);
});

test('a download mode marker stays with its flash and clears on success', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  p.ends({ port: 'COM3', message: 'Wrong boot mode' });
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  p.says('Wrong boot mode');
  assertBootHelp(p);
  p.ends(COMPLETE);
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
});

test('the last word of a flash is in the log once, in the colour of how it ended', async () => {
  for (const [final, kind] of [[COMPLETE, 'ok'], [NO_ANSWER, 'er'], [ASKS, 'rx']]) {
    const p = page();
    p.button.fire('click');
    await settle();
    p.says('Connecting...');
    p.says(final.message);

    p.ends(final);

    assert.deepEqual(p.log().slice(-2), [['rx', 'Connecting...'], [kind, final.message]]);
    assert.equal(p.log().length, 4);
  }
});

test('a reason the flash did not send as a line is added to the log', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  p.says('[error] download failed: no network');

  p.ends(FAILED);

  assert.deepEqual(p.log().slice(-2),
    [['rx', '[error] download failed: no network'], ['er', 'Flash failed']]);
});

test('the last word keeps its place when the answer to the request comes after it', async () => {
  const p = page();
  p.button.fire('click');
  p.says('Flash complete');
  await settle();

  p.ends(COMPLETE);

  assert.deepEqual(p.log(),
    [['p', '[Flashing Marauder → COM9]'], ['ok', 'Flash complete'], ['tx', 'flash started…']]);
});

test('a line of the flash before is not taken for the last word of this one', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  p.says('Flash failed');
  p.ends(FAILED);

  p.button.fire('click');
  await settle();
  p.ends(FAILED);

  assert.deepEqual(p.log(),
    [['p', '[Flashing Marauder → COM9]'], ['tx', 'flash started…'], ['er', 'Flash failed']]);
});

// Portless flashes while the card follows a port

// The events of a copy to a UF2 drive that was named COM9, as the flash route sends them
// (tests/test_web_flash_no_port.py holds the route to this file).
const WITH_NO_PORT = JSON.parse(fs.readFileSync(
  path.join(__dirname, 'fixtures/flash_with_no_port.json'), 'utf8'));

test('a flash with no port does not end the flash this card follows on its port', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  const before = p.log();

  for (const event of WITH_NO_PORT) p.ends(event);

  assert.deepEqual(p.log(), before);
  assert.deepEqual(p.status(), ['Starting…', 'var(--tx)']);
  assert.deepEqual(p.notes, []);
  assert.equal(p.byId['fw-bar'].style.width, '0');

  p.ends(COMPLETE);
  assert.deepEqual(p.status(), ['Flash complete', 'var(--green)']);
  assert.deepEqual(p.notes, [[target, 'Flash complete']]);
});

// The reply names Meshtastic while the request named Marauder. The returned flash ID
// belongs to another profile, even if its events arrive before the timer fires.
test('a mismatched flash reply stays visible without copy results or BOOT advice', async () => {
  const p = page({ status: 'flashing', port: '', profile: 'Meshtastic', flash: '5ca1ab1e' });
  p.button.fire('click');
  await settle();
  assert.deepEqual(plain(p.posts),
    [{ url: '/api/flash', body: { port: 'COM9', profile_id: 'Marauder', variant: '' } }]);
  assert.equal(p.timers.length, 0);
  for (const event of WITH_NO_PORT) p.ends(event);

  assert.deepEqual(p.status(), [unknown, 'var(--red)']);
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  assert.equal(p.log().some(line => line[1].includes('BOOT')), false);
  assert.equal(p.log().some(line => line[1].includes('Copied to')), false);
  assert.deepEqual(p.notes, []);
});

// Firmware card integration

test('the picker starts with no build chosen, and says what it is for', () => {
  assert.match(template, /class="field fw-variant" data-profile="\{\{ row\.name \}\}" aria-label="Build of \{\{ row\.name \}\} for your board"><option value="">No build chosen<\/option><\/select>/);
  assert.equal(template.includes('Default (auto)'), false);
});

test('the note under the list says what happens with no build chosen', () => {
  assert.equal(template.includes('With no build chosen, the app uses a sole build only when its '
    + 'checks allow it. It asks you to choose among multiple builds, and says why when the '
    + 'profile&#8217;s board rules accept none.'), true);
  assert.equal(template.includes('Leave on'), false);
});

test('the older flash page does not promise a default build either', () => {
  const older = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/flash.html'), 'utf8');
  assert.equal((older.match(/<option value="">No build chosen<\/option>/g) || []).length, 2);
  assert.equal(/per-chip default|Leave on|"Default"|<option value="">Default/.test(older), false);
});

test('missing or contradictory write evidence cannot claim a flash', async () => {
  const cases = [
    { success: true, wrote: null, verified: true },
    { success: true, wrote: undefined, verified: false },
    { success: true, wrote: false, verified: true },
    { success: false, wrote: true, verified: true },
    { success: false, wrote: null, verified: false },
    { success: false, wrote: false, verified: true },
  ];
  for (const fields of cases) {
    const p = page();
    p.button.fire('click');
    await settle();
    const event = { port: 'COM9', done: true, percent: 100, choose_from: ESP32_BUILDS,
      message: 'Check the board', ...fields };
    p.ends(event);
    assert.deepEqual(p.status(),
      [unknown, 'var(--red)'],
      JSON.stringify(fields));
    assert.equal(p.byId['fw-pct'].textContent, '', JSON.stringify(fields));
    assert.deepEqual(p.picker.options, [['', 'No build chosen']], JSON.stringify(fields));
    assert.deepEqual(p.notes,
      [[target, unknown]],
      JSON.stringify(fields));
  }
});

test('an unknown write with offered builds does not ask for a second flash', async () => {
  for (const choose_from of [[], ESP32_BUILDS]) {
    const p = page();
    p.button.fire('click');
    await settle();
    p.ends({ port: 'COM9', done: true, success: false, wrote: null, verified: false,
      choose_from, message: 'The board contents are not known.' });
    assert.deepEqual(p.status(), [unknown,
      'var(--red)']);
    assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
    assert.equal(p.picker.focused, 0);
  }
});

test('a tool error stays in the log and notice while the card names the unknown write', async () => {
  const p = page();
  p.button.fire('click');
  await settle();
  const message = 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.';
  p.ends({ port: 'COM9', done: true, success: false, wrote: true, verified: false,
    choose_from: [], message });
  assert.deepEqual(p.status(), [message, 'var(--red)']);
  assert.deepEqual(p.log().at(-1), ['er', message]);
  assert.deepEqual(p.notes,
    [[target, message]]);
});

test('a board or network name cannot choose the card ending', async () => {
  const words = ['Hash of data verified.', 'Flash failed',
    'The dfu-util tool ended with an error (exit 1).'];
  const placements = [word => word + ' nearby', word => 'nearby ' + word + ' nearby',
    word => 'nearby ' + word];
  for (const word of words) for (const place of placements) {
    const p = page();
    p.button.fire('click');
    await settle();
    const message = place(word);
    p.says(message);
    p.ends({ port: 'COM9', done: true, success: false, wrote: null, verified: false,
      choose_from: ESP32_BUILDS, message });
    assert.deepEqual(p.status(), [unknown,
      'var(--red)'], message);
    assert.deepEqual(p.log().at(-1), ['er', message]);
    assert.deepEqual(p.notes[0], [target, unknown]);
    assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
  }
});

test('a truthy value that is not verified true cannot claim verification', () => {
  const { context } = page();
  for (const verified of ['true', 1]) {
    const ending = context.flashEnding({ success: true, wrote: true, verified });
    assert.equal(ending.text, 'Write reported. Contents unverified.');
  }
});

test('a whole board line first, middle or last cannot choose the final words', async () => {
  for (const word of ['Hash of data verified.', 'Flash failed']) {
    for (const position of [0, 1, 2]) {
      const p = page();
      p.button.fire('click');
      await settle();
      const lines = ['scan began', 'scan row', 'scan ended'];
      lines[position] = word;
      for (const line of lines) p.says(line);
      p.ends({ port: 'COM9', done: true, success: false, wrote: null, verified: false,
        choose_from: ESP32_BUILDS, message: word });
      assert.deepEqual(p.status(), [unknown,
        'var(--red)'], `${word} at ${position}`);
      assert.deepEqual(p.log().at(-1), ['er', word]);
      assert.deepEqual(p.notes[0], [target, unknown]);
      assert.deepEqual(p.picker.options, [['', 'No build chosen']]);
    }
  }
});

test('a successful write with unavailable verification says Flashed', async () => {
  for (const verified of [null, undefined]) {
    const p = page();
    p.button.fire('click');
    await settle();
    const event = { port: 'COM9', done: true, success: true, wrote: true,
      message: 'Flash complete' };
    if (verified !== undefined) event.verified = verified;
    const ending = p.context.flashEnding(event);
    assert.deepEqual([ending.text, ending.cls, ...ending.facts], ['Flash complete', 'ok', 'Contents unverified.']);
    p.ends(event);
    assert.deepEqual(p.status(), ['Flash complete', 'var(--green)']);
    assert.equal(p.byId['fw-pct'].textContent, '100%');
    assert.deepEqual(p.notes, [[target, 'Flash complete']]);
  }
});

test('the tool error sentence remains text in the Flash output beside its headline', async () => {
  const output = template.match(/<section class="card fw-output"[\s\S]*?<\/section>/)?.[0];
  assert.match(output, /id="fw-status"/);
  assert.match(output, /id="fw-log"/);
  const p = page();
  p.button.fire('click');
  await settle();
  const message = 'The dfu-util tool ended with an error (exit 1). What is on the board now is not known.';
  p.ends({ port: 'COM9', done: true, success: false, wrote: true, verified: false,
    message });
  assert.equal(p.byId['fw-status'].textContent, message);
  assert.equal(p.byId['fw-log'].lastChild.textContent, message);
  assert.equal(p.byId['fw-log'].lastChild.innerHTML, '');
});

test('masked job lines keep the phases, amounts, BOOT help and verdict', async () => {
  const lines = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/flash_tool_lines.json'), 'utf8'));
  const here = page(), away = page();
  for (const p of [here, away]) p.button.fire('click');
  await settle();
  const shown = p => [p.status(), p.byId['fw-pct'].textContent, p.byId['fw-bar'].style.width,
    p.byId['fw-bootcallout'].textContent, p.byId['fw-bootcallout'].style.display, p.notes];
  for (const line of lines) {
    const event = { ...(line.done ? FAILED : { port: 'COM9', percent: 0 }), ...line };
    here.ends(event);
    away.ends({ ...event, message: line.masked });
    assert.deepEqual(plain(shown(away)), plain(shown(here)));
    if (line.message.startsWith('[arriving]')) assert.equal(away.byId['fw-pct'].textContent, '2 MB of 8 MB');
    if (line.percent) assert.equal(away.byId['fw-pct'].textContent, '37%');
  }
  assertBootHelp(away);
  assert.deepEqual(away.log().at(-1), ['er', 'Flash failed']);
});

const fixed = [
  "The tool was stopped. No write was observed; whether the board changed is not known.",
  "The tool was stopped. Whether the board changed is not known.",
  "The tool ended without a result. No write was observed; whether the board changed is not known.",
  "The tool ended without a result. Whether the board changed is not known.",
  "The app stopped a program the tool started. Whether the board changed is not known.",
  "The app could not see the tool end, and it may still hold the port. No write was observed so far; whether the board changed is not known.",
  "The app could not see the tool end, and it may still hold the port. Whether the board changed is not known.",
];
const startedWrite = "The tool had begun to write and was not seen to finish. The board may hold part of the new firmware.";
const ticket = { port: 'COM9', profile: 'Marauder', flash: 'ab012345' };
test('a final before the receipt clears BOOT help and supplies the entire notification body', async () => {
  for (const message of [...fixed, startedWrite, ' <strong>Flashed and verified</strong> ']) {
    const p = page(ticket);
    p.button.fire('click');
    const event = { ...ticket, message, done: true, success: false, stopped: 'not gone',
      wrote: fixed.includes(message) ? null : true, choose_from: ESP32_BUILDS };
    p.handlers.flash_progress({ port: ticket.port, done: true, message: 'Id-less' });
    p.handlers.flash_progress({ ...event, profile: 'wrong', message: 'Wrong profile' });
    p.handlers.flash_progress({ ...ticket, message: 'Wrong boot mode' });
    p.handlers.flash_progress(event);
    await settle();
    p.handlers.flash_progress({ ...ticket, percent: 100, message: 'Late' });
    assert.deepEqual(p.status(), [message, 'var(--red)']);
    assert.equal(p.byId['fw-status'].dataset.end, '');
    assert.deepEqual(p.notes, [['Marauder on COM9', message]]);
    assert.equal(p.log().filter(line => line[1] === message).length, 1);
    assert.equal(p.picker.focused, 0);
    if (fixed.includes(message)) assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  }
});

test('a tool that may still be writing leaves no earlier BOOT or reset advice', async () => {
  const p = page(ticket);
  p.button.fire('click');
  await settle();
  p.handlers.flash_progress({ ...ticket, message: 'Wrong boot mode' });
  const message = 'The tool had begun to write. The app could not see it end, and it may still be writing. Leave the board connected.';
  p.handlers.flash_progress({ ...ticket, done: true, success: false, wrote: true, stopped: 'cancelled', message });
  assert.deepEqual(p.status(), [message, 'var(--red)']);
  assert.deepEqual(p.notes, [[target, message]]);
  assert.equal(p.byId['fw-bootcallout'].style.display, 'none');
  assert.doesNotMatch(p.byId['fw-status'].nextElementSibling.children.map(n => n.textContent).join(' '), /retry/i);
});

test('a requested stop shows the matching final even if cancellation answers late', async () => {
  for (const channel of ['flash_progress', 'backup_progress', 'restore_progress', 'erase_progress', 'flash_file_progress']) {
    for (const message of [...fixed, startedWrite, ' <end> ']) {
      const p = page({ '/api/flash': ticket, '/api/cancel': { cancel_requested: true, work: ticket.flash, port: ticket.port } });
      const id = channel === 'flash_progress' ? ticket : { work: ticket.flash, port: ticket.port };
      if (channel === 'flash_progress') {
        p.button.fire('click');
        await settle();
      } else p.handlers[channel]({ ...id, percent: 5 });
      const row = p.byId['fw-jobs'].lastChild;
      const [stop, status] = row.children;
      stop.fire('click');
      const written = fixed.includes(message) ? null : true;
      const text = channel === 'restore_progress' ? message.replace('new firmware', 'backup') :
        channel === 'erase_progress' && message === startedWrite ?
          'The tool had begun to erase and was not seen to finish. Part of what was on the board may be gone.' : message;
      p.handlers[channel]({ ...id, done: true, started: written, wrote: written, message: text, stopped: 'cancelled' });
      await settle();
      assert.equal(status.textContent, text, channel);
      assert.equal(status.dataset.end, '');
      assert.match(status.nextElementSibling.children.map(node => node.textContent).join(' '), /COM9.*ab012345/);
    }
  }
});

test('the card separates a refused start from a lost receipt or connection', async () => {
  for (const rejects of ['board_changed', 409, 'Closing', 408, 503, new SyntaxError('HTML'), Error('lost')]) {
    const p = page({ rejects });
    p.button.fire('click');
    await settle();
    if (typeof rejects === 'string' || rejects === 409) assert.match(p.status()[0], /Couldn't start/);
    else assert.equal(p.status()[0], unknown);
    assert.equal(p.posts.length, 1);
  }
  const p = page(ticket);
  p.button.fire('click');
  await settle();
  p.handlers.disconnect();
  assert.equal(p.status()[0], unknown);
  p.handlers.flash_progress({ ...ticket, done: true, message: fixed[0] });
  assert.equal(p.status()[0], fixed[0]);
  p.handlers.disconnect();
  assert.equal(p.status()[0], fixed[0]);
});

test('a portless copy still cannot establish board acceptance', async () => {
  const p = page({ ...ticket, port: '' });
  p.button.dataset.port = 'none';
  p.button.fire('click');
  await settle();
  for (const event of WITH_NO_PORT) p.handlers.flash_progress({ ...event, flash: ticket.flash, profile: ticket.profile });
  assert.equal(p.status()[0], WITH_NO_PORT.at(-1).message);
  assert.equal(p.byId['fw-status'].nextElementSibling.children[0].textContent, 'Contents unverified.');
});

test('an erase stop cannot turn a missing start field into a refusal', async () => {
  for (const started of [null, undefined, true, false]) {
    const p = page();
    const id = { port: 'COM9', work: '00112233' };
    p.handlers.erase_progress(id);
    const [button, status] = p.byId['fw-jobs'].lastChild.children;
    button.fire('click');
    p.handlers.erase_progress({ ...id, done: true, started });
    await settle();
    assert.equal(status.textContent, started === false ? 'Nothing was erased.' : unknown);
  }
});
