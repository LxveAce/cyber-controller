// The Captured Handshakes table's Password cell. A recovered key that is not text is shown as
// bytes in hex and named as such, so it is not read as a password that looks like hex.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../src/ui/web/static/reform.js'), 'utf8');
const start = source.indexOf('    function pwCell(c) {');
assert(start >= 0);
let depth = 0, end = start;
for (let i = source.indexOf('{', start); i < source.length; i++) {
  if (source[i] === '{') depth++;
  else if (source[i] === '}' && --depth === 0) { end = i + 1; break; }
}
const escStart = source.indexOf('function esc(');
assert(escStart >= 0);
const escEnd = source.indexOf('\n  }', escStart) + 4;
const context = vm.createContext({});
vm.runInContext(source.slice(escStart, escEnd) + '\n' + source.slice(start, end), context);
const cell = c => context.pwCell(c);

test('a text password is shown as it is', () => {
  assert.equal(cell({ crack_status: 'cracked', password: 'hunter2', password_hex: '' }),
    '<td class="con mono">hunter2</td>');
});

test('a key that is not text is shown as bytes in hex, and says so', () => {
  const html = cell({ crack_status: 'cracked', password: '', password_hex: 'c328706173737730' });
  assert.match(html, /bytes \(hex\) <\/span>c328706173737730<\/td>$/);
  assert.match(html, /title="This key is not text\. These are its bytes in hex\."/);
});

test('a password that reads like an encoding is still shown as the text it is', () => {
  const html = cell({ crack_status: 'cracked', password: '$HEX[c328706173737730]', password_hex: '' });
  assert.equal(html, '<td class="con mono">$HEX[c328706173737730]</td>');
  assert(!html.includes('bytes (hex)'));
});

test('a password is escaped, and an uncracked capture shows none', () => {
  assert.equal(cell({ crack_status: 'cracked', password: '<b>&', password_hex: '' }),
    '<td class="con mono">&lt;b&gt;&amp;</td>');
  assert.match(cell({ crack_status: 'running', password: '', password_hex: '' }), /cracking/);
  assert.match(cell({ crack_status: 'uncracked', password: '', password_hex: '' }), /class="dim"/);
  assert.match(cell({ crack_status: 'uncracked', password: 'leak', password_hex: 'c0ffee' }), /class="dim"/);
});
