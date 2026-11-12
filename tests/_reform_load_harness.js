/* Runs the parts of reform.js whose status reads start processes or reach the network on the host
 * (crack-tool detection, the Orbic / rayhunter card, the removable-drive scan) against a stub DOM,
 * and records which API paths they request and when.
 *
 * Used by page_load_requests.test.cjs. Run directly, it prints the paths requested at script load as
 * JSON, which test_web_page_load.py replays against the real server.
 */
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");

// A Windows checkout has CRLF line ends; the markers below are written with LF.
const source = fs.readFileSync(path.join(__dirname, "../src/ui/web/static/reform.js"), "utf8")
  .replace(/\r\n/g, "\n");

function cut(startText, endAfter, endText) {
  const start = source.indexOf(startText);
  const from = endAfter ? source.indexOf(endAfter, start) : start;
  const end = source.indexOf(endText, from);
  if (start < 0 || from < 0 || end < 0) throw new Error("reform.js marker not found: " + startText);
  return source.slice(start, end + endText.length);
}

const helperStart = source.indexOf("function whenFirstShown(el, fn) {");
const code = [
  helperStart < 0 ? "" : source.slice(helperStart, source.indexOf("\n  }\n", helperStart) + 5),
  cut("var crackJobPanel = null;", "(function wireCrack() {", "\n  })();"),
  cut("function orbicLog(text, isErr) {", "(function wireOrbic() {", "\n  })();"),
  cut("function initSoftwareOS() {", null, "\n  initSoftwareOS();"),
].join("\n");

// options.shown: ids of views or sub-tab panels that are already active when the script runs.
function start(options) {
  const requests = [], observers = [], els = {};

  function notify(el) {
    observers.forEach(function (o) { if (o.targets.has(el)) o.callback(); });
  }
  function makeEl(id) {
    const handlers = {}, classes = new Set();
    const el = {
      id, hidden: false, open: false, disabled: false, innerHTML: "", textContent: "", value: "", style: {},
      classList: {
        contains(c) { return classes.has(c); },
        add(c) { classes.add(c); notify(el); },
        remove(c) { classes.delete(c); notify(el); },
      },
      addEventListener(type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
      fire(type, target) {
        const event = { preventDefault() {}, target: { closest(selector) { return target === selector ? {} : null; } } };
        (handlers[type] || []).forEach(function (fn) { fn(event); });
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      getAttribute() { return null; },
      setAttribute() {},
    };
    return el;
  }
  const document = { getElementById(id) { return els[id] || (els[id] = makeEl(id)); } };
  class MutationObserver {
    constructor(callback) { this.callback = callback; this.targets = new Set(); observers.push(this); }
    observe(target) { this.targets.add(target); }
    disconnect() { this.targets.clear(); }
  }
  ((options && options.shown) || []).forEach(function (id) { document.getElementById(id).classList.add("on"); });
  const pending = function (url) { requests.push(url); return new Promise(function () {}); };
  vm.runInContext(code, vm.createContext({
    document, MutationObserver, window: {}, getJSON: pending, postJSON: pending,
    esc: String, appendLine() {},
  }));
  return {
    requests,
    el: document.getElementById,
    count(url) { return requests.filter(function (r) { return r === url; }).length; },
  };
}

module.exports = { start };

if (require.main === module) process.stdout.write(JSON.stringify(start().requests));
