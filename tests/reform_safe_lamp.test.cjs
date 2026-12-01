// The SAFE lamps show the server's whole answer to /api/safety-state. They read SAFE only when it
// says nothing is armed and that it is sure. They read ARMED for a consent ticked on this page, a
// routing rule the server holds, a board that said it is armed or an attack the app saw start and
// not stop, and NOT SURE when the server is not sure or has not answered.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('  var safetyState');
const end = source.indexOf('  if (gatePanel) gatePanel.addEventListener("submit"', start);
assert(start >= 0 && end > start);
const html = fs.readFileSync(path.join(__dirname, '../src/ui/web/templates/reform.html'), 'utf8');
const css = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.css'), 'utf8');

const LAMPS = ['lamp-top', 'armlamp-sel', 'armlamp-op'];
const NOT_ANSWERED = 'The app has not answered whether anything is armed.';
const AIR = 'The board last said it is not armed. This firmware prints names and text from nearby ' +
  'devices as they come, so a device near it can write that line. The app cannot be sure. ' +
  'Disarm it at the board, or unplug it, to be sure.';
const sure = extra => Object.assign({ armed: false, sure: true, armed_rules: [], gates: [],
  armed_boards: [], still_running: [], not_known: [] }, extra);

function page(answers = []) {
  const elements = {};
  const lamp = id => {
    const classes = new Set();
    return { id, title: '', text: 'SAFE', classes,
      classList: { toggle(name, on) { if (on) classes.add(name); else classes.delete(name); } },
      querySelector() { return { set textContent(value) { elements[id].text = value; } }; } };
  };
  LAMPS.forEach(id => { elements[id] = lamp(id); });
  elements['bc-consent'] = { checked: false, addEventListener() {} };
  elements['macro-consent'] = { checked: false, addEventListener() {} };
  const context = vm.createContext({
    document: { getElementById: id => elements[id] || null },
    getJSON: () => { const next = answers.shift(); return next instanceof Error ? Promise.reject(next) : Promise.resolve(next); },
  });
  vm.runInContext(source.slice(start, end), context);
  const read = () => LAMPS.map(id => {
    const l = elements[id];
    return [l.text, l.classes.has('armed'), l.classes.has('unsure'), l.title];
  });
  return { context, elements, read };
}
const all = reading => Array(3).fill(reading);

test('a board whose last word is safe but which the server is not sure of reads NOT SURE', async () => {
  const p = page([{ armed: true, sure: false, armed_rules: [], gates: [], armed_boards: [], still_running: [],
    not_known: [{ port: 'COM7', why: 'air_can_write', said: 'safe', words: AIR }] }]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['NOT SURE', false, true, AIR]));
});

test('every entry the server is not sure of is in the tooltip', async () => {
  const other = 'COM9 has not said whether it is armed since it was connected. Ask it.';
  const p = page([sure({ armed: true, sure: false, not_known: [
    { port: 'COM7', why: 'air_can_write', said: 'safe', words: AIR },
    { port: 'COM9', why: 'not_said', words: other }] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['NOT SURE', false, true, AIR + ' ' + other]));
});

test('a board that said it is armed reads ARMED and is named', async () => {
  const p = page([sure({ armed: true, armed_boards: [{ port: 'COM7', state: 'armed', age_s: 3 }] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['ARMED', true, false, 'COM7 said it is armed.']));
});

test('a board waiting for its arm code is not taken for armed by the lamp alone', async () => {
  const p = page([sure({ armed_boards: [{ port: 'COM7', state: 'pending', age_s: 3 }] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['SAFE', false, false, '']));
});

test('an attack the app saw start and not stop reads ARMED and is named', async () => {
  const p = page([sure({ armed: true, still_running: [{ port: 'COM7', what: ['the evil portal'] },
    { port: 'COM9', what: ['the evil portal', 'the BLE keyboard'] }] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['ARMED', true, false,
    'The app saw the evil portal start on COM7 and has not seen it stop. ' +
    'The app saw the evil portal and the BLE keyboard start on COM9 and has not seen them stop.']));
});

test('a rule the server reports as armed turns every lamp to ARMED and names the rule', async () => {
  const p = page([sure({ armed: true, armed_rules: ['deauth-on-sight'] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['ARMED', true, false,
    'A routing rule can send a dangerous command on its own: deauth-on-sight']));
});

test('ARMED wins over NOT SURE, and the tooltip carries both', async () => {
  const p = page([sure({ armed: true, sure: false, armed_rules: ['r'],
    not_known: [{ port: 'COM7', why: 'air_can_write', said: 'safe', words: AIR }] })]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['ARMED', true, false,
    'A routing rule can send a dangerous command on its own: r ' + AIR]));
});

test('a ticked consent arms the lamp on its own', async () => {
  const p = page([sure()]);
  await p.context.refreshSafetyState();
  p.elements['macro-consent'].checked = true;
  p.context.refreshArmed();
  assert.deepEqual(p.read(), all(['ARMED', true, false, 'Authorized use is ticked for broadcasts or macros.']));
});

test('SAFE only when the server says nothing is armed and that it is sure', async () => {
  const p = page([sure()]);
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['SAFE', false, false, '']));
});

for (const [said, answer] of [
  ['armed with no reason the page can name', { armed: true, sure: true }],
  ['not armed and not sure', { armed: false, sure: false }],
  ['sure in a word that is not true', { armed: false, sure: 'yes' }],
  ['not armed in a word that is not false', { armed: 'no', sure: true }]]) {
  test(`an answer that says ${said} is never read as SAFE`, async () => {
    const p = page([sure(answer)]);
    await p.context.refreshSafetyState();
    for (const [text] of p.read()) assert.notEqual(text, 'SAFE');
  });
}

test('the lamp returns to SAFE when the server no longer reports an armed rule', async () => {
  const p = page([sure({ armed: true, armed_rules: ['r'] }), sure()]);
  await p.context.refreshSafetyState();
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['SAFE', false, false, '']));
});

test('before the server has answered the lamp reads NOT SURE', () => {
  const p = page();
  p.context.refreshArmed();
  assert.deepEqual(p.read(), all(['NOT SURE', false, true, NOT_ANSWERED]));
});

test('a failed read of the answer turns a SAFE lamp to NOT SURE', async () => {
  const p = page([sure(), new Error('offline')]);
  await p.context.refreshSafetyState();
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['NOT SURE', false, true, NOT_ANSWERED]));
});

test('an answer that is not the server\'s shape is no answer', async () => {
  const p = page([sure(), { error: 'internal' }]);
  await p.context.refreshSafetyState();
  await p.context.refreshSafetyState();
  assert.deepEqual(p.read(), all(['NOT SURE', false, true, NOT_ANSWERED]));
});

for (const [how, reply] of [['a failed read', new Error('offline')],
  ['an answer that is not the server\'s shape', { error: 'internal' }]]) {
  test(`${how} keeps the boards waiting at their prompt`, async () => {
    const gate = { port: 'COM7', prompt: 'suicide-gate: enter', notice: '', attempts_left: null };
    const p = page([sure({ gates: [gate] }), reply]);
    await p.context.refreshSafetyState();
    await p.context.refreshSafetyState();
    assert.deepEqual(JSON.parse(JSON.stringify(p.context.safetyState.gates)), [gate]);
  });
}

test('a late failure of an older read does not undo a newer answer', async () => {
  const replies = [];
  const p = page();
  p.context.getJSON = () => new Promise((resolve, reject) => replies.push({ resolve, reject }));
  const first = p.context.refreshSafetyState(), second = p.context.refreshSafetyState();
  replies[1].resolve(sure());
  await second;
  replies[0].reject(new Error('offline'));
  await first;
  assert.deepEqual(p.read(), all(['SAFE', false, false, '']));
});

test('the page as served starts with every lamp at NOT SURE, never SAFE', () => {
  for (const id of LAMPS) {
    const tag = html.slice(html.lastIndexOf('<span', html.indexOf(`id="${id}"`)), html.indexOf('</span></span>', html.indexOf(`id="${id}"`)));
    assert.match(tag, /class="(lamp|armlamp) unsure"/, id);
    assert.match(tag, /<span class="lt">NOT SURE$/, id);
    assert.ok(tag.includes(`title="${NOT_ANSWERED}"`), id);
  }
});

test('NOT SURE has a look of its own, neither the safe one nor the armed one', () => {
  assert.ok(/\.lamp\.unsure[,{]/.test(css));
  assert.ok(/\.armlamp\.unsure[,{]/.test(css));
  assert.ok(/\.lamp\.unsure \.dot\{/.test(css));
});

test('the page listens for the server saying the armed state changed', () => {
  assert.match(source, /s\.on\("safety_changed", refreshSafetyState\)/);
});
