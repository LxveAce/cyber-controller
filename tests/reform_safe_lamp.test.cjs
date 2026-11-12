// The SAFE lamp reads ARMED whenever something can transmit without a further question: a consent
// ticked on this page, or a routing rule the server holds that can send a dangerous command on its
// own. The rule case has to come from the server, because it outlives a reload.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('  var safetyState = { armed: false, armed_rules: [], gates: [] };');
const end = source.indexOf('  ["bc-consent", "macro-consent"].forEach(', start);
assert(start >= 0 && end > start);

function page() {
  const elements = {};
  const lamp = id => ({ id, title: '', armed: false, text: 'SAFE',
    classList: { toggle(name, on) { elements[id].armed = on; } },
    querySelector() { return { set textContent(value) { elements[id].text = value; } }; } });
  ['lamp-top', 'armlamp-sel', 'armlamp-op'].forEach(id => { elements[id] = lamp(id); });
  elements['bc-consent'] = { checked: false };
  elements['macro-consent'] = { checked: false };
  const context = vm.createContext({ document: { getElementById: id => elements[id] || null } });
  vm.runInContext(source.slice(start, end), context);
  const lamps = () => ['lamp-top', 'armlamp-sel', 'armlamp-op'].map(id => elements[id]);
  return { context, elements, lamps };
}

test('all three lamps read SAFE with nothing armed', () => {
  const p = page();
  p.context.refreshArmed();
  assert.deepEqual(p.lamps().map(l => [l.text, l.armed, l.title]), Array(3).fill(['SAFE', false, '']));
});

test('a rule the server reports as armed turns every lamp to ARMED and names the rule', () => {
  const p = page();
  p.context.safetyState = { armed: true, armed_rules: ['deauth-on-sight'], gates: [] };
  p.context.refreshArmed();
  for (const lamp of p.lamps()) {
    assert.equal(lamp.text, 'ARMED');
    assert.equal(lamp.armed, true);
    assert.equal(lamp.title, 'A routing rule can send a dangerous command on its own: deauth-on-sight');
  }
});

test('the lamp returns to SAFE when the server no longer reports an armed rule', () => {
  const p = page();
  p.context.safetyState = { armed: true, armed_rules: ['r'], gates: [] };
  p.context.refreshArmed();
  p.context.safetyState = { armed: false, armed_rules: [], gates: [] };
  p.context.refreshArmed();
  assert.deepEqual(p.lamps().map(l => l.text), ['SAFE', 'SAFE', 'SAFE']);
});

test('a ticked consent still arms the lamp on its own', () => {
  const p = page();
  p.elements['macro-consent'].checked = true;
  p.context.refreshArmed();
  assert.deepEqual(p.lamps().map(l => l.text), ['ARMED', 'ARMED', 'ARMED']);
  assert.equal(p.lamps()[0].title, 'Authorized use is ticked for broadcasts or macros.');
});

test('the page listens for the server saying the armed state changed', () => {
  assert.match(source, /s\.on\("safety_changed", refreshSafetyState\)/);
});
