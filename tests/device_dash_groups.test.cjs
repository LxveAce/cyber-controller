const assert = require("node:assert/strict");
const test = require("node:test");
const { dashboard } = require("./device_dash_groups.cjs");
const { tagged } = require("./fake_dom.cjs");

const devices = [
  { port: "one", connected: true, firmware: " <b>Zulu</b> " },
  { port: "two", connected: false, firmware: null },
  { port: "three", connected: true, firmware: "__proto__" },
  { port: "four", connected: false, firmware: "<b>Zulu</b>", name: "<img> & reader" },
  { port: "five", connected: false, firmware: "  " },
  { port: 'six"><img>', connected: false },
];

function order(dash) {
  return dash.rows().map(([port, text]) => port ?? text);
}

test("a refresh groups devices by firmware in first-seen order", async () => {
  const dash = dashboard();
  await dash.refresh(devices);
  assert.deepEqual(tagged(dash.table, "h4").map(node => node.textContent),
    ["Firmware: <b>Zulu</b>", "Firmware: Unknown", "Firmware: __proto__"]);
  assert.deepEqual(order(dash), [
    "Firmware: <b>Zulu</b>", "one", "four",
    "Firmware: Unknown", "two", "five", 'six"><img>',
    "Firmware: __proto__", "three",
  ]);
  assert.equal(dash.button("four").textContent, "○four — <img> & reader");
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
  assert.deepEqual(order(dash), [
    "Firmware: <b>Zulu</b>", "one",
    "Firmware: Unknown", "two", "five", 'six"><img>',
    "Firmware: __proto__", "three", "four",
  ]);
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
