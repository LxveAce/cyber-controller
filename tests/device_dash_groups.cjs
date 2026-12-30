const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { fakeDocument, tagged } = require("./fake_dom.cjs");
const { scripts } = require("./reform_views.cjs");

const source = scripts().get("views/device-dash.js");

function dashboard({ confirm, postJSON } = {}) {
  const document = fakeDocument(), window = { confirm }, actions = {};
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
    esc: text => String(text).replace(/[&<>"']/g, char => "&#" + char.charCodeAt(0) + ";"),
    wireBtn(id, handler) { actions[id] = handler; }, postJSON,
    bindTerminal() {}, unbindTerminalEl() {}, invalidateSubscription() {},
  };
  vm.runInNewContext(source, { window, document });
  window.CCViews["device-dash"](ctx);
  return {
    table, document, ctx, actions,
    refresh(list) { inventory = list; return ctx.refreshDevices(); },
    rows: () => table.children.map(row => [row.dataset.port ?? null, row.textContent]),
    button: port => tagged(table, "button").find(node => node.dataset.pickerPort === port),
  };
}

module.exports = { dashboard };

async function checkServerRows() {
  const dash = dashboard();
  for (const { devices, rows } of JSON.parse(fs.readFileSync(0, "utf8"))) {
    await dash.refresh(devices);
    assert.deepEqual(dash.rows(), rows);
  }
}

if (require.main === module) {
  checkServerRows().catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
