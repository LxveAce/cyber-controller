// A name the page did not write (a network, a device, a capture) is shown as the text it is.
// Markup goes through esc(); a place that does not read markup gets the text as it came.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

// A Windows checkout has CRLF line ends.
const source = require("./reform_views.cjs").source()
  .replace(/\r\n/g, '\n');

function fn(name) {
  const start = source.indexOf('function ' + name + '(');
  assert(start >= 0, 'reform.js has no function ' + name);
  let depth = 0;
  for (let i = source.indexOf('{', start); i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error('unbalanced function ' + name);
}

const IMG = '<img src=//no-such-host.invalid/a>';
const BOLD = '\'"><b>x';

function element() {
  return { innerHTML: '', textContent: '', hidden: false, style: {}, parentElement: { hidden: false },
    addEventListener() {} };
}

function page(extra) {
  const els = {};
  const document = {
    getElementById(id) { return els[id] || (els[id] = element()); },
    querySelector(selector) { return els[selector] || (els[selector] = element()); },
  };
  const context = vm.createContext(Object.assign({
    document,
    window: {
      CCTargetSelection: require('../src/ui/web/static/target_selection.js'),
      CCTargetSnapshots: require('../src/ui/web/static/target_snapshots.js'),
    },
  }, extra));
  return { context, els };
}

const esc = (() => {
  const { context } = page();
  vm.runInContext(fn('esc'), context);
  return context.esc;
})();

test('a single quote is escaped too', () => {
  assert.equal(esc("'"), '&#39;');
  assert.equal(esc('&<>"\''), '&amp;&lt;&gt;&quot;&#39;');
});

test('a tag is never left in what esc gives', () => {
  assert(!esc(IMG).includes('<'));
  assert.equal(esc(IMG), '&lt;img src=//no-such-host.invalid/a&gt;');
  assert.equal(esc(null), '');
  assert.equal(esc(0), '0');
});

test('a tile shows each of its three values as text', () => {
  const { context } = page();
  vm.runInContext(fn('esc') + '\n' + fn('tile'), context);
  const html = context.tile(BOLD, IMG, BOLD);
  assert(!html.includes('<img'), html);
  assert(!html.includes('<b>'), html);
  assert(html.startsWith('<div class="tile &#39;&quot;&gt;&lt;b&gt;x">'), html);
  assert.equal(context.tile('green', 3, 'APs'),
    '<div class="tile green"><div class="n">3</div><div class="l">APs</div></div>');
});

test('the device picker shows a board named as a tag as its text', () => {
  const { context } = page();
  vm.runInContext(fn('esc') + '\n' + fn('devicePickerRow'), context);
  const html = context.devicePickerRow({ port: 'COM9', name: IMG, connected: true }, 'COM9') +
    context.devicePickerRow({ port: BOLD, firmware: BOLD }, 'COM9');
  assert(!html.includes('<img'), html);
  assert(!html.includes('<b>'), html);
  assert(html.includes('COM9 — &lt;img src=//no-such-host.invalid/a&gt;'), html);
});

test('the hunt tables show a network named as a tag as its text', () => {
  const { context, els } = page();
  vm.runInContext([fn('esc'), fn('ageOf'), fn('tile'), fn('targetSignalText'), fn('targetRowStart'),
    fn('renderHunt')].join('\n'), context);
  context.renderHunt([
    { target_type: 'ap', mac: '02:00:00:00:00:01', ssid: IMG, vendor: BOLD, channel: 6, rssi: -50,
      encryption: 'OPEN' },
    { target_type: 'ble', mac: '02:00:00:00:00:02', ssid: BOLD, vendor: IMG, rssi: -60 },
  ]);
  const shown = ['hunt-wifi-rows', 'hunt-ble-rows', 'hunt-targets-rows', '#hunt-ble-spark .bars']
    .map(id => els[id].innerHTML);
  for (const html of shown) {
    assert(html.length > 0);
    assert(!html.includes('<img'), html);
    assert(!html.includes('<b>'), html);
  }
  assert(shown[0].includes('&lt;img src=//no-such-host.invalid/a&gt;'));
  assert(shown[1].includes('&#39;&quot;&gt;&lt;b&gt;x'));
});

test('the captures table shows a capture named as a tag as its text', async () => {
  let answer;
  const { context, els } = page({
    getJSON() { return answer; },
    crackSel: null,
    crackSelect() {},
  });
  answer = Promise.resolve({ captures: [
    { key: 'a', ssid: BOLD, bssid: IMG, type: 'pmkid', source: IMG, captured: BOLD,
      crack_status: 'cracked', password: IMG, password_hex: '' },
    { key: 'b', ssid: IMG, bssid: BOLD, type: BOLD, source: 'COM9', captured: '',
      crack_status: 'uncracked', password: '', password_hex: '' },
  ] });
  vm.runInContext(fn('esc') + '\n' + fn('initCaptures') + '\ninitCaptures();', context);
  await answer;
  await new Promise(resolve => setImmediate(resolve));
  const html = els['crack-captures-body'].innerHTML;
  assert(html.includes('<tr data-i="0"'), html);
  assert(!html.includes('<img'), html);
  assert(!html.includes('<b>'), html);
  assert(html.includes('<td>&#39;&quot;&gt;&lt;b&gt;x</td>'), html);
});

async function uploadToWigle(reply) {
  const handlers = {};
  const { context, els } = page({
    wireBtn(id, handler) { handlers[id] = handler; },
    postJSON(url, body) {
      assert.equal(url, '/api/wardrive/upload');
      assert.equal(body.path, 'C:/scans/survey.csv');
      assert.equal(body.donate, false);
      return Promise.resolve(reply);
    },
    notifyDesktop() {},
    nativePick() {},
    revealNativeControls() {},
  });
  vm.runInContext(fn('initWardrive') + '\ninitWardrive();', context);
  assert.deepEqual(Object.keys(handlers).sort(), ['wd-upload', 'wd-upload-browse', 'wd-upload-go']);
  els['wd-upload-row'].hidden = true;
  handlers['wd-upload']();
  assert.equal(els['wd-upload-row'].hidden, false);
  els['wd-upload-path'].value = 'C:/scans/survey.csv';
  handlers['wd-upload-go']();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(els['wd-upload-row'].hidden, reply.ok === true);
  assert.equal(els['wd-msg'].style.color, reply.ok === true ? 'var(--green)' : 'var(--amber)');
  return els['wd-msg'].textContent;
}

test("WiGLE's reply is shown as the server wrote it", async () => {
  assert.equal(await uploadToWigle({ ok: true, message: 'a & b <c>' }), '✓ a & b <c>');
  assert.equal(await uploadToWigle({ ok: true, message: 'Done & queued', transid: '20261130-<1>&2' }),
    '✓ Done & queued (transid 20261130-<1>&2)');
  assert.match(await uploadToWigle({}), /Check your uploads/);
  assert.match(await uploadToWigle({ ok: 1, message: 'accepted' }), /Check your uploads/);
});
