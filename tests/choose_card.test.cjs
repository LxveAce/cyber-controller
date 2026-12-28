const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/views/device-identify.js'), 'utf8');
const template = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/views/device-identify.html'), 'utf8');

function page() {
  const elements = new Map();
  const posts = [];
  const gets = [];
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      hidden: true, disabled: false, checked: false, value: '', textContent: '', children: [], listeners: {},
      addEventListener(kind, fn) { this.listeners[kind] = fn; },
      replaceChildren() { this.children = []; },
      appendChild(child) { this.children.push(child); },
    });
    return elements.get(id);
  };
  const ctx = {
    selectedPort: 'COM7', gateFor: () => false, refreshSafetyState: () => Promise.resolve(),
    getJSON(url) { gets.push(url); return Promise.resolve({ firmwares: ['marauder', 'ghost-esp'] }); },
    postForAnswer(url, body) { posts.push({ url, body }); return Promise.resolve({ ok: true, data: { message: 'Done' } }); },
    refreshDevices: () => Promise.resolve(), setDevMsg: () => {},
  };
  const sandbox = { window: {}, document: { getElementById: element, createElement: () => ({}) } };
  vm.runInNewContext(source, sandbox);
  sandbox.window.CCViews['device-identify'](ctx);
  const click = id => element(id).listeners.click();
  return { ctx, element, click, posts, gets };
}

async function settle() { for (let i = 0; i < 12; i++) await Promise.resolve(); }
const board = extra => ({ port: 'COM7', connected: true, port_state: 'unknown', ...extra });

test('the choice appears only for a connected unidentified board', () => {
  const p = page();
  p.ctx.renderIdentifyPanel(board());
  assert.equal(!!p.element('firmware-choice-start').hidden, false);
  for (const dev of [board({ connected: false }), board({ port_state: 'identified' }), null]) {
    p.ctx.renderIdentifyPanel(dev);
    assert.equal(p.element('firmware-choice-start').hidden, true);
  }
  assert.deepEqual(p.gets, []);
});

test('the consequences precede an unticked confirmation and no choice posts without it', async () => {
  assert.match(template, /wrong dialect may do nothing or something else/);
  assert.match(template, /failed password/);
  assert.match(template, /your word, not the board's/);
  assert.ok(template.indexOf('wrong dialect') < template.indexOf('firmware-choice-confirm'));
  const p = page();
  p.ctx.renderIdentifyPanel(board());
  p.click('firmware-choice-open');
  await settle();
  assert.deepEqual(p.gets, ['/api/device/firmware/options']);
  assert.equal(p.element('firmware-choice-confirm').checked, false);
  assert.deepEqual(p.element('firmware-choice-name').children.map(x => x.value), ['', 'marauder', 'ghost-esp']);
  p.element('firmware-choice-name').value = 'marauder';
  p.click('firmware-choice-set');
  assert.deepEqual(p.posts, []);
  p.element('firmware-choice-confirm').checked = true;
  p.click('firmware-choice-set');
  await settle();
  assert.deepEqual(JSON.parse(JSON.stringify(p.posts)), [{ url: '/api/device/firmware', body: { port: 'COM7', firmware: 'marauder' } }]);
});

test('what a name does to a waiting stop is said before the tick and before the removal', () => {
  const said = "A STOP ALL may be waiting for this board's port. It sends nothing before the port is " +
    'free. What it sends then depends on the name the board has at that moment: under lxvenode, a ' +
    "node's port, nothing; under a name with stop lines of its own, only those lines; under any " +
    'other name, or no name, only the lines STOP ALL had for the board when it was pressed. It may ' +
    'send only some of these lines, or none. ';
  const found = [...template.matchAll(/<p>([^<]*STOP ALL[^<]*)<\/p>/g)];
  assert.deepEqual(found.map(match => match[1]), [
    said + 'Choosing a name now can change what it sends.',
    said + 'Removing your choice now can change what it sends.']);
  const [choosing, removing] = found.map(match => match.index);
  assert.ok(choosing > template.indexOf('id="firmware-choice-form"'));
  assert.ok(choosing < template.indexOf('firmware-choice-confirm'));
  assert.ok(removing > template.indexOf('id="firmware-choice-made"'));
  assert.ok(removing < template.indexOf('firmware-choice-clear'));
  for (const match of found) assert.ok(!/\bgets\b/.test(match[1]));
});

test('a choice is labelled unproven and can be removed', async () => {
  const p = page();
  p.ctx.renderIdentifyPanel(board({ firmware: 'marauder', firmware_forced: true }));
  assert.equal(p.element('firmware-choice-made').hidden, false);
  assert.match(p.element('firmware-choice-label').textContent, /Chosen by you, not proven/);
  assert.match(template, /Pressing Identify may prove it/);
  p.click('firmware-choice-clear');
  await settle();
  assert.deepEqual(JSON.parse(JSON.stringify(p.posts)), [{ url: '/api/device/firmware', body: { port: 'COM7', firmware: '' } }]);
});

test('a contested Identify answer names both and says the app cannot tell', async () => {
  const p = page();
  p.ctx.renderIdentifyPanel(board());
  p.ctx.postForAnswer = () => Promise.resolve({ ok: true, data: {
    identified: false, alive: true, not_sure: 'two',
    note: 'The answer named both Marauder and Bruce.',
  } });
  p.click('identify-run');
  await settle();
  assert.match(p.element('identify-status').textContent, /both Marauder and Bruce/);
  assert.match(p.element('identify-status').textContent, /cannot tell which firmware/);
});
