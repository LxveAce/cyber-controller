/* The Recon panel on a fake document, for the tests of its view: a server the test scripts,
   timers the test runs, and the answers a server gives. */
const recon = require("../src/ui/web/static/recon_panel.js");
const { fakeDocument, byId } = require("./fake_dom.cjs");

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
// The services the firmware knows by name (WiFiScan.cpp:11744-11757), as the server sends them.
const SERVICES = { ssh: 22, telnet: 23, smtp: 25, dns: 53, http: 80, https: 443, rdp: 3389 };

function rig({ nmap = false, scans = [], boards = [], services = SERVICES } = {}) {
  const doc = fakeDocument();
  const root = doc.createElement("div");
  const calls = [], pending = [];
  const server = { visible: true, scans, boards, routes: {} };
  server.routes["GET /api/recon/engines"] = () => [200, {
    nmap: { available: nmap, path: nmap ? "/usr/bin/nmap" : "", version: nmap ? "7.95" : "" },
    builtin: { available: true },
    radio: { available: server.boards.length > 0, boards: server.boards, services } }];
  server.routes["GET /api/recon/profiles"] = () => [200, { profiles: [
    { id: "quick", label: "Common ports", args: ["-F"], description: "" }] }];
  server.routes["GET /api/recon/scans"] = () => [200, { scans: server.scans }];
  const fetch = (path, options = {}) => {
    const call = { method: options.method, path, body: typeof options.body === "string" ? JSON.parse(options.body) : options.body,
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
    async choose(id, value) { const input = byId(root, id); input.value = value; input.fire("change"); await settle(); },
    async type(id, value) { const input = byId(root, id); input.value = value; input.fire("input"); await settle(); },
    sent: (method, path) => calls.filter(call => call.method === method && call.path.split("?")[0] === path),
  };
}

module.exports = { ID, OLD, SERVICES, summary, host, port, rig };
