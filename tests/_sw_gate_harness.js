/*
 * test_web_pwa.py checks the JSON from this script.
 * Run isShellAsset from sw.js with Node's URL parser.
 * An inverted return can leave every substring the
 * source tests look for in place.
 */
const fs = require('fs');
const path = require('path');

// Leave stdout for the JSON that pytest reads.
// Timings on stderr help locate a timeout. They
// only make sense within this process. A missing
// marker tells us little about startup. Even the
// last one can't confirm a flush or process exit.
// Write synchronously so we can catch errors here
// without a stream error handler. A write can still
// block or stop partway through a line. In either
// case the diagnostics may be incomplete.
let _t0;
try { _t0 = process.hrtime.bigint(); } catch (e) { /* The clock is optional. */ }
function _mark(phase, extra) {
  if (_t0 === undefined) return;   // Elapsed time needs a start reading.
  try {
    const ms = Number(process.hrtime.bigint() - _t0) / 1e6;
    fs.writeSync(2, '[sw-gate-harness] ' + phase + ' +' + ms.toFixed(1) + 'ms'
      + (extra ? ' ' + extra : '') + '\n');
  } catch (e) { /* Diagnostics must leave the gate result alone. */ }
}
_mark('start');

// sw.js registers handlers at load time. No events fire here.
globalThis.self = {
  location: { origin: 'https://cc.local' },
  addEventListener() {},
  skipWaiting() {},
  clients: { claim() {} },
};

const swPath = path.join(__dirname, '..', 'src', 'ui', 'web', 'static', 'sw.js');
_mark('load:begin');
let src = fs.readFileSync(swPath, 'utf8');
_mark('load:end', 'bytes=' + src.length);
// Declarations inside eval may be local to it.
src += '\nglobalThis.__isShellAsset = isShellAsset;';
_mark('eval:begin');
eval(src); // eslint-disable-line no-eval
_mark('eval:end');

const gate = globalThis.__isShellAsset;
const o = self.location.origin;
const cases = [
  { name: 'css',          url: o + '/static/style.css',            method: 'GET',  want: true  },
  { name: 'manifest',     url: o + '/manifest.webmanifest',        method: 'GET',  want: true  },
  { name: 'icon',         url: o + '/static/icons/ace-192.png',    method: 'GET',  want: true  },
  { name: 'api',          url: o + '/api/devices',                 method: 'GET',  want: false },
  { name: 'api_qs',       url: o + '/api/devices?x=1',             method: 'GET',  want: false },
  { name: 'socketio',     url: o + '/socket.io/?EIO=4',            method: 'GET',  want: false },
  { name: 'dashboard',    url: o + '/',                            method: 'GET',  want: false },
  { name: 'terminal',     url: o + '/terminal/COM5',               method: 'GET',  want: false },
  { name: 'nodes',        url: o + '/nodes',                       method: 'GET',  want: false },
  { name: 'traversal',    url: o + '/static/../api/devices',       method: 'GET',  want: false },
  { name: 'enc_traversal',url: o + '/%2e%2e/api/devices',          method: 'GET',  want: false },
  { name: 'crossorigin',  url: 'https://evil.example/static/style.css', method: 'GET', want: false },
  { name: 'post_shell',   url: o + '/static/style.css',            method: 'POST', want: false },
];
_mark('cases:begin', 'n=' + cases.length);
const results = cases.map((c) => ({ name: c.name, got: gate({ method: c.method, url: c.url }), want: c.want }));
_mark('cases:end');
_mark('output:begin');
console.log(JSON.stringify(results));
_mark('output:end');
