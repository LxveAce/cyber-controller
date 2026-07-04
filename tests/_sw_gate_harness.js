/*
 * test_web_pwa.py checks the JSON from this script.
 * Run isShellAsset from sw.js with Node's URL parser.
 * An inverted return can leave every substring the
 * source tests look for in place.
 */
const fs = require('fs');
const path = require('path');

// sw.js registers handlers at load time. No events fire here.
globalThis.self = {
  location: { origin: 'https://cc.local' },
  addEventListener() {},
  skipWaiting() {},
  clients: { claim() {} },
};

const swPath = path.join(__dirname, '..', 'src', 'ui', 'web', 'static', 'sw.js');
let src = fs.readFileSync(swPath, 'utf8');
// Declarations inside eval may be local to it.
src += '\nglobalThis.__isShellAsset = isShellAsset;';
eval(src); // eslint-disable-line no-eval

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
const results = cases.map((c) => ({ name: c.name, got: gate({ method: c.method, url: c.url }), want: c.want }));
console.log(JSON.stringify(results));
