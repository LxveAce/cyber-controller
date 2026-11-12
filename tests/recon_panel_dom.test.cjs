const test = require("node:test");
const assert = require("node:assert/strict");
const recon = require("../src/ui/web/static/recon_panel.js");

// ── a document small enough to read, and just large enough for the panel ─────

class FakeNode {
  constructor(doc, tag) {
    this.ownerDocument = doc; this.tagName = tag.toUpperCase();
    this.children = []; this.parentNode = null; this.attributes = {}; this.listeners = {};
    this.own = ""; this.className = ""; this.id = ""; this.hidden = false; this.disabled = false;
    this.value = ""; this.checked = false; this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0;
  }
  append(...nodes) { for (const node of nodes) { node.remove(); node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.children = []; this.own = "";
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
    this.parentNode = null;
  }
  get textContent() { return this.own + this.children.map(child => child.textContent).join(""); }
  set textContent(value) { for (const child of this.children) child.parentNode = null; this.children = []; this.own = String(value); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  fire(type, fields = {}) {
    const event = { type, target: this, key: "", prevented: false, preventDefault() { event.prevented = true; }, ...fields };
    for (const handler of this.listeners[type] || []) handler(event);
    return event;
  }
  click() { if (!this.disabled) this.fire("click"); }
  focus() { this.ownerDocument.activeElement = this; }
  get shown() { for (let node = this; node; node = node.parentNode) if (node.hidden) return false; return true; }
}

function walk(node, visit) { visit(node); for (const child of node.children) walk(child, visit); }
function all(root, wanted) { const found = []; walk(root, node => { if (wanted(node)) found.push(node); }); return found; }
const byId = (root, id) => all(root, node => node.id === id)[0];
const tagged = (root, tag) => all(root, node => node.tagName === tag.toUpperCase());
const button = (root, label) => all(root, node => node.tagName === "BUTTON" && node.textContent === label && node.shown)[0];

const ID = "20261112-140000-a3f9";
const OLD = "20261112-130000-0b1c";

function summary(over = {}) {
  return { id: ID, engine: "builtin", label: "Built-in scan", command: "builtin -p common 10.0.0.0/30",
    targets: ["10.0.0.0/30"], state: "running", started_at: "2026-11-12T14:00:00+00:00",
    finished_at: null, elapsed_s: null, scanner: "", message: "", hosts_up: null, hosts_down: null,
    hosts_total: null, warnings: [], ...over };
}
function host(addr, over = {}) {
  return { status: "up", reason: "syn-ack", addresses: [{ addr, type: "ipv4", vendor: "" }],
    hostnames: [], ports: [], os_matches: [], uptime_s: null, distance: null, trace: null, scripts: [],
    ...over };
}
const port = number => ({ protocol: "tcp", port: number, state: "open", reason: "syn-ack", service: null, scripts: [] });

/* The panel on a fake document, with a server the test scripts and timers the test runs. */
function rig({ nmap = false, scans = [] } = {}) {
  const doc = { activeElement: null };
  doc.createElement = tag => new FakeNode(doc, tag);
  const root = doc.createElement("div");
  const calls = [], pending = [];
  const server = { visible: true, scans, routes: {} };
  server.routes["GET /api/recon/engines"] = () => [200, {
    nmap: { available: nmap, path: nmap ? "/usr/bin/nmap" : "", version: nmap ? "7.95" : "" },
    builtin: { available: true } }];
  server.routes["GET /api/recon/profiles"] = () => [200, { profiles: [
    { id: "quick", label: "Common ports", args: ["-F"], description: "" }] }];
  server.routes["GET /api/recon/scans"] = () => [200, { scans: server.scans }];
  const fetch = (path, options = {}) => {
    const call = { method: options.method, path, body: options.body ? JSON.parse(options.body) : undefined,
      headers: options.headers };
    calls.push(call);
    const route = server.routes[call.method + " " + path.split("?")[0]];
    if (route === "offline") return Promise.reject(new Error("offline"));
    const [status, data] = route ? route(call) : [404, { error: "not_found", id: "" }];
    return Promise.resolve({ ok: status >= 200 && status < 300, status,
      json: () => data === "html" ? Promise.reject(new Error("not json")) : Promise.resolve(data) });
  };
  const panel = recon.mount(doc, root, {
    fetch, csrf: "tok", visible: () => server.visible,
    setTimeout: (run, ms) => { const timer = { run, ms }; pending.push(timer); return timer; },
    clearTimeout: timer => { const at = pending.indexOf(timer); if (at >= 0) pending.splice(at, 1); },
  });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return {
    doc, root, calls, pending, server, panel, settle,
    async open() { panel.syncVisibility(); await settle(); },
    async runTimers() { for (const timer of pending.splice(0)) timer.run(); await settle(); },
    async type(id, value) { const input = byId(root, id); input.value = value; input.fire("input"); await settle(); },
    sent: (method, path) => calls.filter(call => call.method === method && call.path.split("?")[0] === path),
  };
}

test("on a computer without Nmap the built-in scanner is offered and the page says why", async () => {
  const r = rig();
  await r.open();
  const engine = byId(r.root, "recon-engine");
  assert.deepEqual(engine.children.map(option => option.textContent), ["Built-in scanner"]);
  assert.equal(engine.value, "builtin");
  assert.ok(all(r.root, node => node.textContent === recon.NMAP_MISSING && node.shown).length);
  assert.equal(byId(r.root, "recon-ports").shown, true);
  assert.equal(byId(r.root, "recon-command").shown, false);
  assert.ok(all(r.root, node => node.textContent === "No scans yet. Enter targets above and press Scan.").length);
  assert.ok(r.calls.every(call => call.headers["X-CSRF-Token"] === "tok"));
});

test("a built-in scan starts, its hosts arrive over two polls, and what they are called is shown as text", async () => {
  const r = rig();
  await r.open();
  const replies = [
    { scan: { ...summary(), hosts: [host("10.0.0.1", { ports: [port(22)] })] },
      progress: { task: "", percent: 50, remaining_s: null } },
    { scan: { ...summary({ state: "done", hosts_up: 2 }), hosts: [host("10.0.0.1", { ports: [port(22)] }),
      host("10.0.0.2", { hostnames: [{ name: "<img src=x onerror=alert(1)>", type: "PTR" }] })] },
    progress: null },
  ];
  const outputs = [{ text: "Scanning\n", next: 9, done: false }, { text: "Done\n", next: 14, done: true }];
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary() }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, replies.shift()];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, outputs.shift()];

  await r.type("recon-targets", "10.0.0.0/30");
  button(r.root, "Scan").click();
  await r.settle();

  assert.deepEqual(r.sent("POST", "/api/recon/scans")[0].body, { engine: "builtin", targets: "10.0.0.0/30",
    options: { ports: "common", discovery: true, services: true } });
  const live = all(r.root, node => node.getAttribute("aria-live") === "polite")[0];
  assert.equal(live.textContent, "Scan started.");
  assert.ok(all(r.root, node => node.textContent === "50%" && node.shown).length, "progress is shown");
  assert.ok(button(r.root, "Cancel scan"));
  assert.equal(byId(r.root, "recon-panel").textContent, "Scanning\n", "the output tab is open first");

  button(r.root, "Hosts").click();
  let rows = tagged(byId(r.root, "recon-panel"), "tr").slice(1);
  assert.deepEqual(rows.map(row => row.children.map(cell => cell.textContent)), [["10.0.0.1", "", "", "", "1"]]);

  await r.runTimers();

  rows = tagged(byId(r.root, "recon-panel"), "tr").slice(1);
  assert.deepEqual(rows.map(row => row.children.map(cell => cell.textContent)), [
    ["10.0.0.1", "", "", "", "1"], ["10.0.0.2", "<img src=x onerror=alert(1)>", "", "", "0"]]);
  assert.deepEqual(tagged(r.root, "img"), [], "a host name never becomes an element");
  assert.equal(live.textContent, "Scan finished: 2 hosts up.");
  assert.equal(button(r.root, "Cancel scan"), undefined);
  assert.deepEqual(r.pending, [], "nothing is polled once the scan and its output have ended");

  button(r.root, "Output").click();
  assert.equal(byId(r.root, "recon-panel").textContent, "Scanning\nDone\n");
  assert.equal(r.sent("GET", "/api/recon/scans/" + ID + "/output").length, 2);
});

test("a scan that needs a yes asks in the page, and Run scan sends the same request with confirm", async () => {
  const r = rig({ nmap: true });
  await r.open();
  r.server.routes["POST /api/recon/scans"] = call => call.body.confirm === true
    ? [202, { scan: summary({ engine: "nmap", label: "Nmap scan" }) }]
    : [409, { error: "confirm_required", level: "disruptive",
      reasons: ["The --script expression includes dos, which can take a service down."], notes: [] }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, { scan: { ...summary({ engine: "nmap" }), hosts: [] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  assert.equal(byId(r.root, "recon-engine").value, "nmap");
  await r.type("recon-targets", "10.0.0.5");
  await r.type("recon-command", "--script dos");
  const scan = button(r.root, "Scan");
  scan.focus();
  scan.click();
  await r.settle();

  const box = all(r.root, node => node.getAttribute("role") === "alertdialog")[0];
  assert.ok(box, "no dialog was opened");
  assert.match(box.textContent, /can take a service down/);
  assert.equal(r.doc.activeElement.textContent, "Cancel", "focus moves into the dialog");
  assert.equal(r.sent("POST", "/api/recon/scans").length, 1);

  assert.equal(box.fire("keydown", { key: "Escape" }).prevented, true);
  assert.equal(all(r.root, node => node.getAttribute("role") === "alertdialog").length, 0);
  assert.equal(r.doc.activeElement, scan, "focus goes back where it was");
  assert.equal(r.sent("POST", "/api/recon/scans").length, 1, "Escape started nothing");

  scan.click();
  await r.settle();
  button(r.root, "Run scan").click();
  await r.settle();
  const sent = r.sent("POST", "/api/recon/scans");
  assert.deepEqual(sent[2].body, { engine: "nmap", targets: "10.0.0.5", command: "--script dos", confirm: true });
  assert.equal(r.panel.state().selected, ID);
});

test("a refusal is shown beside the form and tied to its field", async () => {
  const r = rig();
  await r.open();
  r.server.routes["POST /api/recon/scans"] = () => [400, { error: "invalid", field: "targets",
    message: "Target '10.0.0.999' is not a valid address or hostname." }];
  await r.type("recon-targets", "10.0.0.999");
  button(r.root, "Scan").click();
  await r.settle();
  const targets = byId(r.root, "recon-targets");
  assert.equal(byId(r.root, "recon-error").textContent, "Target '10.0.0.999' is not a valid address or hostname.");
  assert.equal(targets.getAttribute("aria-invalid"), "true");
  assert.match(targets.getAttribute("aria-describedby"), /recon-error/);
  assert.equal(button(r.root, "Scan").disabled, false);

  await r.type("recon-targets", "10.0.0.9");
  assert.equal(targets.getAttribute("aria-invalid"), null, "typing clears the mark");
});

test("pressing Scan with no targets asks for them and sends nothing", async () => {
  const r = rig();
  await r.open();
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-error").textContent, "Enter the targets.");
  assert.equal(r.sent("POST", "/api/recon/scans").length, 0);
});

test("two scans already running, and an app that does not answer, each have their sentence", async () => {
  const r = rig();
  await r.open();
  await r.type("recon-targets", "10.0.0.5");
  r.server.routes["POST /api/recon/scans"] = () => [409, { error: "busy",
    message: "2 scans are already running. Wait for one or cancel it." }];
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-error").textContent, "2 scans are already running. Wait for one or cancel it.");

  r.server.routes["POST /api/recon/scans"] = "offline";
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-error").textContent, recon.NO_ANSWER);
});

test("an answer the page cannot read becomes a sentence, not an exception", async () => {
  const r = rig();
  r.server.routes["GET /api/recon/scans"] = () => [200, { scans: "none" }];
  await r.open();
  assert.ok(all(r.root, node => node.textContent === recon.UNREADABLE && node.shown).length);

  r.server.routes["POST /api/recon/scans"] = () => [500, "html"];
  await r.type("recon-targets", "10.0.0.5");
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-error").textContent, recon.UNREADABLE);
});

test("after a pause in typing the page asks what the scan would do", async () => {
  const r = rig();
  await r.open();
  r.server.routes["POST /api/recon/check"] = () => [200, { level: "routine", reasons: [],
    notes: ["These addresses are on the public internet. Scan only what you are authorized to test."],
    estimate: 2048 }];
  await r.type("recon-targets", "8.8.8.0/24");
  await r.type("recon-targets", "8.8.8.0/25");
  assert.equal(r.sent("POST", "/api/recon/check").length, 0, "nothing is asked while typing");
  assert.equal(r.pending.length, 1, "one pause is waited for, not one per keystroke");
  await r.runTimers();
  assert.equal(r.sent("POST", "/api/recon/check").length, 1);
  assert.equal(byId(r.root, "recon-check").textContent,
    "These addresses are on the public internet. Scan only what you are authorized to test." +
    "Up to 2,048 port checks.");
});

test("an older scan is selected, read in full, and deleted after a yes", async () => {
  const r = rig({ scans: [summary({ id: OLD, state: "done", hosts_up: 1, label: "Lab bench" })] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD, state: "done", hosts_up: 1 }),
    hosts: [host("10.0.0.7", { ports: [{ ...port(80), service: { name: "http", product: "nginx", version: "1.25", extrainfo: "" },
      scripts: [{ id: "http-title", output: "Welcome <b>home</b>" }] }],
    os_matches: [{ name: "Linux 5.x", accuracy: 96 }] })] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "old output\n", next: 11, done: true }];
  r.server.routes["DELETE /api/recon/scans/" + OLD] = () => [204, null];
  await r.open();

  all(r.root, node => node.className.includes("recon-scan") && node.tagName === "BUTTON")[0].click();
  await r.settle();
  const row = tagged(byId(r.root, "recon-panel"), "tr")[1];
  assert.equal(row.getAttribute("tabindex"), "0");
  row.fire("keydown", { key: "Enter" });
  const panel = byId(r.root, "recon-panel");
  assert.match(panel.textContent, /Linux 5\.x \(96%\)/);
  assert.match(panel.textContent, /80\/tcpopenhttpnginx1\.25/);
  assert.match(panel.textContent, /Welcome <b>home<\/b>/);
  assert.deepEqual(tagged(panel, "b"), []);
  assert.deepEqual(r.pending, [], "a finished scan is read once and not polled");

  button(r.root, "Delete scan").click();
  assert.equal(r.sent("DELETE", "/api/recon/scans/" + OLD).length, 0, "deleting asks first");
  button(all(r.root, node => node.getAttribute("role") === "alertdialog")[0], "Delete scan").click();
  await r.settle();
  assert.equal(r.sent("DELETE", "/api/recon/scans/" + OLD).length, 1);
  assert.equal(r.panel.state().selected, null);
  assert.equal(all(r.root, node => node.getAttribute("aria-live") === "polite")[0].textContent, "Scan deleted.");
});

test("nothing is polled while the view is hidden, and a late answer is dropped", async () => {
  const r = rig();
  await r.open();
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary() }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, { scan: { ...summary(), hosts: [] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  await r.type("recon-targets", "10.0.0.5");
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(r.pending.filter(timer => timer.ms >= 1000).length, 2, "both pollers wait for their next turn");

  r.server.visible = false;
  r.panel.syncVisibility();
  assert.deepEqual(r.pending.filter(timer => timer.ms >= 1000), []);
  const before = r.calls.length;
  await r.runTimers();
  assert.equal(r.calls.length, before, "a hidden view asks for nothing");

  r.server.visible = true;
  await r.open();
  assert.ok(r.calls.length > before, "coming back reads the scan again");
});

test("the result tabs move with the arrow keys and the sort button says what it does", async () => {
  const r = rig({ scans: [summary({ id: OLD, state: "done" })] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD, state: "done" }),
    hosts: [host("10.0.0.10"), host("10.0.0.9")] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  all(r.root, node => node.className.includes("recon-scan") && node.tagName === "BUTTON")[0].click();
  await r.settle();

  const tabs = all(r.root, node => node.getAttribute("role") === "tab");
  assert.deepEqual(tabs.map(tab => tab.getAttribute("aria-selected")), ["true", "false", "false", "false", "false"]);
  tabs[0].fire("keydown", { key: "ArrowRight" });
  assert.equal(r.doc.activeElement, tabs[1]);
  assert.equal(tabs[1].getAttribute("aria-selected"), "true");
  tabs[1].fire("keydown", { key: "ArrowLeft" });

  const cells = () => tagged(byId(r.root, "recon-panel"), "tr").slice(1).map(row => row.children[0].textContent);
  assert.deepEqual(cells(), ["10.0.0.9", "10.0.0.10"]);
  const sort = all(r.root, node => node.getAttribute("aria-label") === "Address, sorted ascending")[0];
  sort.click();
  assert.deepEqual(cells(), ["10.0.0.10", "10.0.0.9"]);
  assert.ok(all(r.root, node => node.getAttribute("aria-label") === "Address, sorted descending").length);
  assert.equal(tagged(byId(r.root, "recon-panel"), "th")[0].getAttribute("aria-sort"), "descending");
});

async function opened(hosts, over = {}) {
  const r = rig({ scans: [summary({ id: OLD, state: "done", ...over })] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD, state: "done", ...over }), hosts },
    progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  all(r.root, node => node.className.includes("recon-scan") && node.tagName === "BUTTON")[0].click();
  await r.settle();
  return r;
}

test("the host table is one stop for Tab, and the arrow keys move between its rows", async () => {
  const r = await opened([host("10.0.0.1"), host("10.0.0.2"), host("10.0.0.3")]);
  const rows = () => tagged(byId(r.root, "recon-panel"), "tr").slice(1);
  assert.deepEqual(rows().map(row => row.getAttribute("tabindex")), ["0", "-1", "-1"]);

  assert.equal(rows()[0].fire("keydown", { key: "ArrowDown" }).prevented, true);
  assert.equal(r.doc.activeElement, rows()[1]);
  rows()[1].fire("keydown", { key: "ArrowUp" });
  assert.equal(r.doc.activeElement, rows()[0]);
  assert.equal(rows()[0].fire("keydown", { key: "ArrowUp" }).prevented, false, "nothing is above the first row");

  rows()[2].fire("keydown", { key: " " });
  assert.equal(r.panel.state().hostKey, "10.0.0.3");
  button(r.root, "Hosts").click();
  assert.deepEqual(rows().map(row => row.getAttribute("tabindex")), ["-1", "-1", "0"],
    "the selected row is the one in the tab order");
  assert.deepEqual(rows().map(row => row.getAttribute("aria-selected")), ["false", "false", "true"]);
});

test("controls that would be a second stop for one action are out of the tab order", async () => {
  const r = await opened([host("10.0.0.1")]);
  assert.equal(byId(r.root, "recon-import-file").getAttribute("tabindex"), "-1");
  assert.equal(byId(r.root, "recon-panel").getAttribute("tabindex"), null);
  button(r.root, "Output").click();
  const log = all(r.root, node => node.getAttribute("aria-label") === "Scanner output")[0];
  assert.deepEqual([log.getAttribute("role"), log.getAttribute("tabindex")], ["region", "0"]);
});

test("a built-in scan that found no host says what to try, and the down hosts can be listed", async () => {
  const r = await opened([host("127.0.0.1", { status: "down", reason: "no-response" })],
    { hosts_up: 0, command: "builtin -p common 127.0.0.1" });
  const panel = byId(r.root, "recon-panel");
  assert.match(panel.textContent, /^No host answered the check for live hosts\. 1 host did not answer/);
  assert.match(panel.textContent, /Turn off “Find live hosts first”/);

  const down = byId(r.root, "recon-show-down");
  down.checked = true;
  down.fire("change");
  assert.deepEqual(tagged(panel, "tr").slice(1).map(row => row.children.map(cell => cell.textContent)),
    [["127.0.0.1", "", "", "", "down"]]);
});

test("the Scan button comes after the options in the page", async () => {
  const r = rig();
  await r.open();
  const order = [];
  walk(r.root, node => { if (["recon-targets", "recon-engine", "recon-ports", "recon-identify", "recon-scan"].includes(node.id)) order.push(node.id); });
  assert.deepEqual(order, ["recon-targets", "recon-engine", "recon-ports", "recon-identify", "recon-scan"]);
});
