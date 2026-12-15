const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const test = require("node:test");
const vm = require("node:vm");
const { fakeDocument, tagged } = require("./fake_dom.cjs");
const { scripts } = require("./reform_views.cjs");

const source = scripts().get("views/device-dash.js");
const devices = [
  { port: "one", connected: true, firmware: " <b>Zulu</b> " },
  { port: "two", connected: false, firmware: null },
  { port: "three", connected: true, firmware: "__proto__" },
  { port: "four", connected: false, firmware: "<b>Zulu</b>", name: "<img> & reader" },
  { port: "five", connected: false, firmware: "  " },
  { port: 'six"><img>', connected: false },
];

function firstRender(devices) {
  const python = process.platform === "win32" ? ["py", "-3.12"] : ["python3"];
  const render = `
import json, sys
from pathlib import Path
from xml.etree import ElementTree
from jinja2 import Environment

source = Path("../src/ui/web/templates/views/device-dash.html").read_text(encoding="utf-8")
start = source.index('<tbody id="dash-devices"')
picker = Environment(autoescape=True).from_string(source[start:source.index("</tbody>", start)] + "</tbody>")
rows = ElementTree.fromstring(picker.render(devices=json.load(sys.stdin)))
print(json.dumps([[row.get("data-port"), "".join(row.itertext()).strip()] for row in rows]))
`;
  return JSON.parse(execFileSync(python[0], [...python.slice(1), "-X", "utf8", "-c", render], {
    cwd: __dirname, encoding: "utf8", input: JSON.stringify(devices),
  }));
}

function dashboard() {
  const document = fakeDocument(), window = {};
  const create = document.createElement;
  document.createElement = tag => {
    const node = create(tag);
    node.dataset = {};
    node.querySelector = selector => selector === ".device-pick" ? tagged(node, "button")[0] : null;
    return node;
  };
  const table = document.createElement("tbody");
  table.contains = node => tagged(table, "button").includes(node);
  table.getClientRects = () => [{}];
  document.getElementById = id => id === "dash-devices" ? table : null;
  document.querySelectorAll = selector => selector === "#dash-devices .dev-row"
    ? table.children.filter(row => row.classList.contains("dev-row")) : [];
  let inventory;
  const ctx = {
    getJSON: async () => inventory,
    wireBtn() {}, bindTerminal() {}, unbindTerminalEl() {}, invalidateSubscription() {},
  };
  vm.runInNewContext(source, { window, document });
  window.CCViews["device-dash"](ctx);
  return {
    table, document, ctx,
    refresh(list) { inventory = list; return ctx.refreshDevices(); },
    rows: () => table.children.map(row => [row.dataset.port ?? null, row.textContent]),
    button: port => tagged(table, "button").find(node => node.dataset.pickerPort === port),
  };
}

test("a refresh matches the server's firmware headings and device order", async () => {
  const dash = dashboard();
  await dash.refresh(devices);
  assert.deepEqual(dash.rows(), firstRender(devices));
  assert.deepEqual(tagged(dash.table, "h4").map(node => node.textContent),
    ["Firmware: <b>Zulu</b>", "Firmware: Unknown", "Firmware: __proto__"]);
  assert.equal(tagged(dash.table, "img").length, 0);
});

test("a firmware change moves the device without changing selection or keyboard focus", async () => {
  const dash = dashboard();
  await dash.refresh(devices);
  const selected = dash.table.children.find(row => row.dataset.port === "two");
  dash.table.fire("click", { target: { closest: () => selected } });
  dash.button("four").focus();
  const focused = dash.document.activeElement;
  await dash.refresh(devices.map(d => ({ ...d })));
  assert.equal(dash.button("four"), focused);
  const moved = devices.map(d => d.port === "four" ? { ...d, firmware: "__proto__" } : d);
  await dash.refresh(moved);
  assert.deepEqual(dash.rows(), firstRender(moved));
  assert.equal(dash.ctx.selectedPort, "two");
  assert.equal(dash.button("two").getAttribute("aria-pressed"), "true");
  assert.equal(dash.document.activeElement, dash.button("four"));
});

test("the last device leaving restores the empty picker", async () => {
  const dash = dashboard();
  await dash.refresh(devices);
  dash.button("one").focus();
  await dash.refresh([]);
  assert.deepEqual(dash.rows(), [[null, "○ no devices — press Scan Ports"]]);
  assert.equal(dash.document.activeElement, dash.table);
});
