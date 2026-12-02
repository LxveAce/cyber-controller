const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { fakeDocument, button } = require("./fake_dom.cjs");

const source = fs.readFileSync(path.join(__dirname, "../src/ui/web/static/reform.js"), "utf8");
const start = source.indexOf("  function initRules() {");
const end = source.indexOf("  initRules();", start) + "  initRules();".length;
assert(start >= 0 && end > start);

function mounted() {
  const doc = fakeDocument();
  const make = doc.createElement;
  doc.createElement = tag => {
    const node = make(tag);
    node.style = {};
    Object.defineProperty(node, "innerHTML", {
      get() { return this.textContent; },
      set(value) { this.textContent = value; },
    });
    return node;
  };
  const nodes = {};
  doc.getElementById = id => nodes[id] || (nodes[id] = doc.createElement(
    id === "rule-add" ? "button" : id === "rule-port" ? "select" : "div"));
  const rules = [{ name: "Guide rule", command_template: "help", device_port: "FAKE-PORT",
    offensive: false, enabled: true }];
  const calls = [];
  const context = vm.createContext({
    document: doc, window: { confirm: () => true }, esc: value => value,
    getJSON: () => Promise.resolve(rules.map(rule => ({ ...rule }))),
    postJSON: (url, body) => {
      calls.push({ url, body });
      if (url === "/api/rules/toggle") rules[0].enabled = body.enabled;
      return Promise.resolve({});
    },
  });
  vm.runInContext(source.slice(start, end), context);
  const settle = async () => { for (let n = 0; n < 8; n++) await Promise.resolve(); };
  return { nodes, calls, settle };
}

test("a rule has visible Disable and Enable controls that toggle its server state", async () => {
  const page = mounted();
  await page.settle();
  const list = page.nodes["xc-rules"];
  assert.ok(button(list, "Disable"));
  button(list, "Disable").click();
  await page.settle();
  assert.ok(button(list, "Enable"));
  button(list, "Enable").click();
  await page.settle();
  assert.ok(button(list, "Disable"));
  assert.equal(JSON.stringify(page.calls), JSON.stringify([
    { url: "/api/rules/toggle", body: { name: "Guide rule", enabled: false } },
    { url: "/api/rules/toggle", body: { name: "Guide rule", enabled: true } },
  ]));
});
