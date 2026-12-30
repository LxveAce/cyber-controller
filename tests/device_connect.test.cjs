const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const { dashboard } = require("./device_dash_groups.cjs");
const { fakeDocument } = require("./fake_dom.cjs");

const question = "Connect to USB-B?\n\nOpening the port can restart the board. " +
  "An optional probe may count as a password attempt.";

test("Devices asks before sending and leaves Connect available after cancellation", () => {
  const document = fakeDocument();
  const connect = document.createElement("button");
  connect.textContent = "Connect";
  connect.setAttribute("data-port", "USB-B");
  document.querySelectorAll = selector => selector === ".btn-connect" ? [connect] : [];
  const events = [];
  const window = { CSRF_TOKEN: "test", confirm(text) {
    events.push(text);
    if (events.length === 1) return false;
    connect.setAttribute("data-port", "USB-A");
    return true;
  } };
  const fetch = async (url, options) => {
    events.push([url, options.method, options.headers["X-CSRF-Token"], JSON.parse(options.body)]);
    throw new Error("offline");
  };
  const html = fs.readFileSync(require.resolve("../src/ui/web/templates/devices.html"), "utf8");
  const script = html.match(/<script nonce="[^"]+">([\s\S]*?)<\/script>/)[1];
  vm.runInNewContext(script, { window, document, fetch });

  connect.click();
  assert.deepEqual(events, [question]);
  assert.equal(connect.disabled, false);
  assert.equal(connect.textContent, "Connect");
  connect.click();
  assert.deepEqual(events, [question, question, ["/api/connect", "POST", "test", { port: "USB-B" }]]);
});

test("Dashboard asks once for the selected port and sends only for the port confirmed", async () => {
  const events = [];
  const dash = dashboard({
    confirm(text) {
      events.push(text);
      if (events.length === 1) return false;
      select("USB-A");
      return true;
    },
    async postJSON(url, body) {
      events.push([url, body.port]);
      throw new Error("offline");
    },
  });
  function select(port) {
    const row = dash.table.children.find(row => row.dataset.port === port);
    dash.table.fire("click", { target: { closest: () => row } });
  }
  await dash.refresh([{ port: "USB-A", connected: true }, { port: "USB-B", connected: false }]);
  const connect = dash.actions["dash-connect"];
  connect();
  assert.deepEqual(events, []);
  select("USB-B");
  connect();
  assert.deepEqual(events, [question]);
  connect();
  assert.deepEqual(events, [question, question, ["/api/connect", "USB-B"]]);
});
