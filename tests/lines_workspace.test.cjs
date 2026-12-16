const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

function view(reply) {
  const nodes = new Map();
  function element(id) {
    if (!nodes.has(id)) {
      nodes.set(id, {
        textContent: '', hidden: false, disabled: false, checked: false,
        value: '', listeners: {},
        addEventListener(name, callback) { this.listeners[name] = callback; },
      });
    }
    return nodes.get(id);
  }
  const window = {};
  const document = { getElementById: element };
  const source = fs.readFileSync(path.join(__dirname, '..', 'src', 'ui', 'web',
    'static', 'views', 'device-identify.js'), 'utf8');
  vm.runInNewContext(source, { window, document });
  const ctx = {
    selectedPort: 'FAKE7', gateFor: () => false,
    refreshSafetyState: async () => {}, refreshDevices: async () => {},
    postForAnswer: async () => reply, setDevMsg: () => {},
  };
  window.CCViews['device-identify'](ctx);
  ctx.renderIdentifyPanel({ port: 'FAKE7', connected: true,
    port_state: 'unknown', firmware_forced: false });
  return { element, ctx };
}

test('firmware choice shows request and limits of its evidence', async () => {
  const { element } = view({ ok: true, data: { message: 'Choice saved.',
    firmware: 'flipper', firmware_forced: true } });
  element('firmware-choice-form').hidden = false;
  element('firmware-choice-confirm').checked = true;
  element('firmware-choice-name').value = 'flipper';
  await element('firmware-choice-set').listeners.click();
  assert.match(element('firmware-choice-status').textContent, /DTR requested high/);
  assert.match(element('firmware-choice-status').textContent, /host adapter result was not included/);
  assert.match(element('firmware-choice-status').textContent, /board pin state is unverified/);
});

test('Identify shows host evidence without claiming the board pin changed', async () => {
  const { element } = view({ ok: true, data: { identified: false, alive: false,
    note: 'DTR requested low; host adapter result: rejected; board pin state: unverified.' } });
  await element('identify-run').listeners.click();
  assert.match(element('identify-status').textContent, /DTR requested low/);
  assert.match(element('identify-status').textContent, /host adapter result: rejected/);
  assert.match(element('identify-status').textContent, /board pin state: unverified/);
});
