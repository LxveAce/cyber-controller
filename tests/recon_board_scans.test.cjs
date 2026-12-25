const test = require("node:test");
const assert = require("node:assert/strict");
const recon = require("../src/ui/web/static/recon_panel.js");
const { all, byId, tagged, button } = require("./fake_dom.cjs");
const { ID, OLD, SERVICES, summary, host, port, rig } = require("./recon_page_rig.cjs");

const BOARD = { port: "COM7", version: "v1.20.0" };
const SCANNER = "ESP32 Marauder v1.20.0 on COM7";
const SWEEP = { engine: "radio", label: "Ping sweep", command: "pingscan", targets: [], scanner: SCANNER };
const PORTS = { engine: "radio", label: "All ports of 192.168.1.20", command: "", targets: [],
  scanner: SCANNER };
const NMAP = { nmap: { available: false, path: "", version: "" }, builtin: { available: true } };
const FORM = ["recon-targets", "recon-radio-mode", "recon-radio-service", "recon-radio-address",
  "recon-radio-seconds"];

const live = r => all(r.root, node => node.getAttribute("aria-live") === "polite")[0].textContent;
const says = (r, sentence) => all(r.root, node => node.textContent === sentence && node.shown).length > 0;
const shown = r => FORM.map(id => byId(r.root, id).shown);
const shownTabs = r => all(r.root, node => node.getAttribute("role") === "tab" && node.shown)
  .map(tab => tab.textContent);
const listed = r => all(r.root, node => node.className.includes("recon-scan") && node.tagName === "BUTTON");
const rows = r => tagged(byId(r.root, "recon-panel"), "tr").slice(1)
  .map(row => row.children.map(cell => cell.textContent));
const answered = (addr, ...ports) => host(addr, { reason: "marauder-ping-success",
  ports: ports.map(number => port(number)) });

/* Start on the given job with one board selected as the engine. */
async function onBoard(mode, options = {}) {
  const r = rig({ boards: [BOARD], ...options });
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  if (mode) await r.choose("recon-radio-mode", mode);
  return r;
}

/* A running scan of *kind* that the page has just started. */
async function started(mode, scan, replies, more = {}) {
  const r = await onBoard(mode);
  if (mode === "ports") await r.type("recon-radio-address", "192.168.1.20");
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary(scan) }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, replies.length > 1 ? replies.shift() : replies[0]];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  r.server.routes["POST /api/recon/scans/" + ID + "/cancel"] = () => [200, { cancelled: true }];
  Object.assign(r.server.routes, more);
  button(r.root, "Scan").click();
  await r.settle();
  return r;
}
const reply = (scan, hosts, over = {}, progress = null) =>
  ({ scan: { ...summary({ ...scan, ...over }), hosts }, progress, sightings: [],
    sightings_not_kept: 0, sightings_unreadable: false });

test("the network warning cannot approve a different board job", async () => {
  const r = await onBoard("ping");
  const path = "/api/recon/scans";
  r.server.routes["POST " + path] = call => call.body.confirm
    ? [409, { error: "busy", message: "Board busy." }]
    : [409, { error: "confirm_required", level: "intrusive",
      reasons: ["This command sends network traffic."], notes: [] }];
  const ask = async () => { button(r.root, "Scan").click(); await r.settle(); };
  await ask();
  assert.match(byId(r.root, "recon-dialog-text").textContent, /network traffic/);
  button(r.root, "Cancel").click();
  assert.equal(r.sent("POST", path).length, 1);
  await ask();
  await r.choose("recon-radio-mode", "arp");
  button(r.root, "Run scan").click();
  await r.settle();
  assert.equal(r.sent("POST", path).length, 2, "changing the job voids the old approval");
  await ask();
  button(r.root, "Run scan").click();
  await r.settle();
  const sent = r.sent("POST", path);
  assert.equal(sent.length, 4);
  assert.deepEqual(sent[3].body, { ...sent[2].body, confirm: true });
});

// Server replies

test("the services a board can sweep for are read with the engines, each with its port", () => {
  const engines = recon.parseEngines({ ...NMAP, radio: { available: true, boards: [BOARD],
    services: { ssh: 22, http: 80 } } });
  assert.deepEqual(engines.services, [{ name: "ssh", port: 22 }, { name: "http", port: 80 }]);
  const sorted = recon.parseEngines({ ...NMAP, radio: { boards: [], services: { dns: 53, http: 80,
    https: 443, rdp: 3389, smtp: 25, ssh: 22, telnet: 23 } } }).services;
  assert.deepEqual(sorted.map(known => known.name), ["ssh", "telnet", "smtp", "dns", "http", "https", "rdp"],
    "the server may send them in any order, and they are offered by port");
  assert.deepEqual(recon.parseEngines({ ...NMAP, radio: { boards: [] } }).services, [],
    "an answer that names no services has none");
  assert.deepEqual(recon.parseEngines(NMAP).services, []);
});

for (const [name, services] of [["that are a list", ["ssh"]], ["with a port that is text", { ssh: "22" }],
  ["with a port that is nothing", { ssh: null }], ["that are a text", "ssh"],
  ["that are a list of numbers", [22, 80]]]) {
  test("services " + name + " are refused", () => {
    assert.throws(() => recon.parseEngines({ ...NMAP, radio: { boards: [], services } }),
      { message: recon.UNREADABLE });
  });
}

// Board jobs

test("a sweep is a board working through its network, and stopping it is how it ends", () => {
  const scan = over => recon.parseSummary(summary({ ...SWEEP, ...over }));
  const words = over => [recon.isSweep(scan(over)), recon.stopWords(scan(over))];
  assert.deepEqual(words({}), [true, "Stop sweep"]);
  assert.deepEqual(words({ command: "arpscan" }), [true, "Stop sweep"]);
  assert.deepEqual(words({ command: "portscan -s ssh" }), [true, "Stop sweep"]);
  assert.deepEqual(words({ command: "portscan -a -t 1" }), [false, "Cancel scan"]);
  assert.deepEqual(words({ command: "" }), [false, "Cancel scan"], "every port, before the board's list is read");
  assert.deepEqual(words({ command: "scanall" }), [false, "Stop listening"]);
  assert.deepEqual(words({ command: "pingscan now" }), [false, "Cancel scan"]);
  assert.deepEqual(words({ engine: "builtin" }), [false, "Cancel scan"], "only a board sweeps");
  assert.equal(recon.isSurvey(scan({})), false);
  assert.deepEqual(recon.tabsFor(scan({})), ["hosts", "services", "host", "output", "compare"]);
});

test("a board's hosts are counted as what answered, and another scan's as what is up", () => {
  const say = (hosts, over) => recon.describeState(recon.parseScan(reply(SWEEP, hosts, over)).scan);
  assert.equal(say([], {}), "Running. 0 hosts answered so far.");
  assert.equal(say([answered("192.168.1.7")], {}), "Running. 1 host answered so far.");
  assert.equal(say([answered("192.168.1.7"), answered("192.168.1.9")], { state: "done" }),
    "Done. 2 hosts answered.");
  assert.equal(say([answered("192.168.1.7")], { state: "cancelled", message: "Stopped at port 2,000 of 65,535." }),
    "Cancelled. What it found before that is kept: 1 host answered.");
  assert.equal(recon.hostCount(recon.parseScan(reply({}, [host("10.0.0.5")])).scan), "1 host up");
  assert.equal(recon.hostCount(recon.parseSummary(summary(SWEEP))), "", "a list entry has no hosts to count");
});

test("a board's scan is named by the subnet the board printed, and by the board until then", () => {
  assert.equal(recon.subject(recon.parseSummary(summary(SWEEP))), SCANNER);
  assert.equal(recon.subject(recon.parseSummary(summary({ ...SWEEP, targets: ["192.168.1.0/24"] }))),
    "192.168.1.0/24");
  assert.equal(recon.subject(recon.parseSummary(summary({ targets: [], scanner: "Nmap 7.95", engine: "import" }))), "");
});

test("an empty host table of a board's scan says that nothing answered", () => {
  const scan = over => recon.parseSummary(summary({ ...SWEEP, ...over }));
  assert.equal(recon.noHosts(scan({}), 0, false), "Nothing has answered yet.");
  assert.equal(recon.noHosts(scan({ state: "done" }), 0, false), "Nothing answered.");
  assert.equal(recon.noHosts(scan({ state: "done" }), 0, true), "No host matches the filter.");
});

// Form state

test("each job of a board shows the fields it takes and no others", async () => {
  const r = await onBoard();
  const mode = byId(r.root, "recon-radio-mode");
  assert.deepEqual(mode.children.map(group => [group.getAttribute("label"),
    group.children.map(option => option.textContent)]), [
    ["Listen", ["Wi-Fi: access points and stations", "Bluetooth"]],
    ["Scan the network the board has joined", ["Ping sweep", "ARP sweep",
      "One service on every address", "Every port of one address"]]]);
  const now = () => [...shown(r), byId(r.root, "recon-scan").textContent];

  assert.deepEqual(now(), [false, true, false, false, true, "Listen"]);
  await r.choose("recon-radio-mode", "bluetooth");
  assert.deepEqual(now(), [false, true, false, false, true, "Listen"]);
  await r.choose("recon-radio-mode", "ping");
  assert.deepEqual(now(), [false, true, false, false, true, "Scan"]);
  await r.choose("recon-radio-mode", "arp");
  assert.deepEqual(now(), [false, true, false, false, true, "Scan"]);
  await r.choose("recon-radio-mode", "service");
  assert.deepEqual(now(), [false, true, true, false, true, "Scan"]);
  await r.choose("recon-radio-mode", "ports");
  assert.deepEqual(now(), [false, true, false, true, false, "Scan"], "every port takes no length");
  await r.choose("recon-engine", "builtin");
  assert.deepEqual(now(), [true, false, false, false, false, "Scan"]);
});

test("a scan of the joined network says beside the job, before it starts, that it sends stopscan first", async () => {
  const STOP_FIRST = "A scan of the joined network first sends stopscan, which ends a survey the " +
    "board is running.";
  const r = await onBoard();
  const beside = () => all(byId(r.root, "recon-radio-mode").parentNode,
    node => node.textContent === STOP_FIRST && node.shown).length === 1;

  assert.equal(says(r, STOP_FIRST), false, "a survey sends no stopscan first");
  for (const mode of ["ping", "arp", "service", "ports"]) {
    await r.choose("recon-radio-mode", mode);
    assert.ok(beside(), mode);
  }
  await r.choose("recon-radio-mode", "bluetooth");
  assert.equal(says(r, STOP_FIRST), false);
  await r.choose("recon-radio-mode", "arp");
  await r.choose("recon-engine", "builtin");
  assert.equal(says(r, STOP_FIRST), false, "the built-in scanner sends nothing to a board");
  assert.equal(r.sent("POST", "/api/recon/scans").length, 0);
});

test("the services offered are the ones the server names, each with its port", async () => {
  const r = await onBoard("service");
  const service = byId(r.root, "recon-radio-service");
  assert.deepEqual(service.children.map(option => [option.value, option.textContent]),
    Object.entries(SERVICES).map(([name, number]) => [name, name + " (port " + number + ")"]));
  assert.equal(service.value, "ssh", "the first one is chosen");

  const alphabetical = await onBoard("service", { services: { dns: 53, http: 80, ssh: 22 } });
  assert.deepEqual(byId(alphabetical.root, "recon-radio-service").children.map(option => option.value),
    ["ssh", "dns", "http"]);
  assert.equal(byId(alphabetical.root, "recon-radio-service").value, "ssh");

  const few = await onBoard("service", { services: { http: 80 } });
  assert.deepEqual(byId(few.root, "recon-radio-service").children.map(option => option.value), ["http"]);
  assert.equal(byId(few.root, "recon-radio-service").value, "http");
});

test("each job is sent with what it takes and nothing of another job", async () => {
  const r = await onBoard("ping");
  const sent = [];
  r.server.routes["POST /api/recon/scans"] = call => { sent.push(call.body); return [400, {
    error: "invalid", field: "mode", message: "Not started: this is a test of what is sent." }]; };
  const send = async () => { button(r.root, "Scan").click(); await r.settle(); };

  await send();
  await r.type("recon-radio-seconds", "45");
  await send();
  await r.choose("recon-radio-mode", "arp");
  await send();
  await r.choose("recon-radio-mode", "service");
  await send();
  await r.choose("recon-radio-service", "https");
  await r.type("recon-radio-seconds", "");
  await send();
  await r.choose("recon-radio-mode", "ports");
  await r.type("recon-radio-address", " 192.168.1.20 ");
  await r.type("recon-radio-seconds", "45");          // typed while it was shown for another job
  await send();

  const base = { engine: "radio", board: "COM7" };
  assert.deepEqual(sent, [
    { ...base, mode: "ping" },
    { ...base, mode: "ping", seconds: 45 },
    { ...base, mode: "arp", seconds: 45 },
    { ...base, mode: "service", service: "ssh", seconds: 45 },
    { ...base, mode: "service", service: "https" },
    { ...base, mode: "ports", address: "192.168.1.20" }]);
});

test("every port of one address needs an address before anything is sent or asked", async () => {
  const r = await onBoard("ports");
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary(PORTS) }];
  const address = byId(r.root, "recon-radio-address");

  for (const wrong of ["", "192.168.1", "router.lan", "192.168.1.0/24", "192.168.1.20 80"]) {
    await r.type("recon-radio-address", wrong);
    assert.deepEqual(r.pending, [], "nothing is asked about an address that cannot be sent");
    button(r.root, "Scan").click();
    await r.settle();
    assert.equal(byId(r.root, "recon-error").textContent, "Enter the address whose ports the board " +
      "is to try. An address the board found in a ping sweep or an ARP sweep.");
    assert.equal(address.getAttribute("aria-invalid"), "true");
    assert.equal(r.doc.activeElement, address);
  }
  assert.equal(r.sent("POST", "/api/recon/scans").length, 0);

  await r.type("recon-radio-address", "192.168.1.20");
  assert.equal(address.getAttribute("aria-invalid"), null, "typing clears the mark");
  assert.equal(r.pending.length, 1, "an address that can be sent is asked about");
});

test("a refusal that names the service or the address is tied to that field", async () => {
  const r = await onBoard("service");
  r.server.routes["POST /api/recon/scans"] = () => [400, { error: "invalid", field: "service",
    message: "The service must be one of dns, http, https, rdp, smtp, ssh, telnet." }];
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-radio-service").getAttribute("aria-invalid"), "true");
  assert.match(byId(r.root, "recon-error").textContent, /^The service must be one of/);

  await r.choose("recon-radio-mode", "ports");
  await r.type("recon-radio-address", "192.168.1.20");
  r.server.routes["POST /api/recon/scans"] = () => [400, { error: "invalid", field: "address",
    message: "Enter one IPv4 address that the board has found, such as 192.168.1.20." }];
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-radio-address").getAttribute("aria-invalid"), "true");
  assert.equal(byId(r.root, "recon-radio-service").getAttribute("aria-invalid"), null);
});

test("the page asks what a board's scan would do and shows what the server says", async () => {
  const r = rig({ boards: [BOARD] });
  const notes = ["The board scans the network it has joined, and prints its own address and subnet when it starts.",
    "The board does not say when a sweep is finished."];
  r.server.routes["POST /api/recon/check"] = () => [200, { level: "routine", reasons: [], notes }];
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  await r.choose("recon-radio-mode", "service");
  await r.choose("recon-radio-service", "http");
  await r.runTimers();

  assert.deepEqual(r.sent("POST", "/api/recon/check").at(-1).body,
    { engine: "radio", board: "COM7", mode: "service", service: "http" }, "choosing a service asks again");
  assert.equal(byId(r.root, "recon-check").textContent, notes.join(""));
});

test("choosing another service asks the check again, and does not wait for the next change", async () => {
  const r = rig({ boards: [BOARD] });
  r.server.routes["POST /api/recon/check"] = () => [200, { level: "routine", reasons: [], notes: [] }];
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  await r.choose("recon-radio-mode", "service");
  await r.runTimers();
  const asked = () => r.sent("POST", "/api/recon/check").map(call => call.body)
    .filter(body => body.mode === "service").map(body => body.service);
  assert.deepEqual(asked(), ["ssh"]);

  await r.choose("recon-radio-service", "http");
  await r.runTimers();
  assert.deepEqual(asked(), ["ssh", "http"]);
});

test("the service chosen is kept when the engines are read again, and dropped when it is no longer offered", async () => {
  const r = await onBoard("service");
  const offered = services => { r.server.routes["GET /api/recon/engines"] = () => [200, { ...NMAP,
    radio: { available: true, boards: [BOARD], services } }]; };
  const sent = [];
  r.server.routes["POST /api/recon/scans"] = call => { sent.push(call.body.service); return [400, {
    error: "invalid", field: "mode", message: "Not started: this is a test of what is sent." }]; };
  const send = async () => { button(r.root, "Scan").click(); await r.settle(); };
  await r.choose("recon-radio-service", "http");

  await r.open();                       // the view is shown again, so the engines are read again
  assert.equal(byId(r.root, "recon-radio-service").value, "http", "the first service took its place");
  await send();

  offered({ ssh: 22 });
  await r.open();
  assert.equal(byId(r.root, "recon-radio-service").value, "ssh");
  await send();

  offered({});
  await r.open();
  await send();

  assert.deepEqual(sent, ["http", "ssh", ""], "a service that is not offered is not sent");
});

test("a length that is no number, left from another job, does not keep every port of one address from starting", async () => {
  const r = await onBoard("ping");
  await r.type("recon-radio-seconds", "soon");
  await r.choose("recon-radio-mode", "ports");
  await r.type("recon-radio-address", "192.168.1.20");
  r.server.routes["POST /api/recon/scans"] = () => [400, {
    error: "invalid", field: "mode", message: "Not started: this is a test of what is sent." }];

  button(r.root, "Scan").click();
  await r.settle();

  assert.deepEqual(r.sent("POST", "/api/recon/scans").map(call => call.body),
    [{ engine: "radio", board: "COM7", mode: "ports", address: "192.168.1.20" }]);
});

test("what the check said of one job is not left under the form when another is chosen", async () => {
  const r = rig({ boards: [BOARD] });
  r.server.routes["POST /api/recon/check"] = call => [200, { level: "routine", reasons: [],
    notes: ["What the server says of " + (call.body.mode || call.body.engine) + "."] }];
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  await r.runTimers();
  const said = () => byId(r.root, "recon-check").textContent;
  assert.equal(said(), "What the server says of wifi.");

  await r.choose("recon-radio-mode", "arp");
  assert.equal(said(), "", "the answer for the job before is gone at once");
  await r.runTimers();
  assert.equal(said(), "What the server says of arp.");

  await r.choose("recon-engine", "builtin");
  assert.equal(said(), "", "and so is the answer for the engine before");
});

test("the state of a scan in the list has its own class, which keeps a long reason short", async () => {
  const long = "The board does not have 192.168.1.99 in its list of addresses. It tries every port " +
    "only of an address in that list, which a ping sweep or an ARP sweep fills. Run a sweep first.";
  const r = rig({ scans: [summary({ id: OLD, state: "failed", message: long, ...PORTS })] });
  await r.open();
  const state = listed(r)[0].children[2];
  assert.equal(state.textContent, "Failed. " + long, "the whole reason is still what is said");
  assert.equal(state.className, "dim recon-scan-state");
});

// Board scan results

test("a sweep opens on its output, has the tabs of a scan and is stopped, not cancelled", async () => {
  const r = await started("ping", SWEEP, [
    reply(SWEEP, [answered("192.168.1.7")]),
    reply(SWEEP, [answered("192.168.1.7"), answered("192.168.1.9")], { state: "done",
      targets: ["192.168.1.0/24"], warnings: ["The board does not say when a sweep is finished."] })]);

  assert.deepEqual(r.sent("POST", "/api/recon/scans")[0].body, { engine: "radio", board: "COM7", mode: "ping" });
  assert.equal(live(r), "Scan started.");
  assert.deepEqual(shownTabs(r), ["Hosts", "Services", "Host", "Output", "Compare"]);
  assert.ok(says(r, SCANNER + " · pingscan"), "the head names the board and what it was sent");
  assert.ok(says(r, "Running. 1 host answered so far."));
  assert.ok(says(r, recon.BOARD_NOTE));
  assert.deepEqual(listed(r)[0].children.slice(1).map(part => part.textContent), [SCANNER, "Running."]);
  assert.equal(button(r.root, "Cancel scan"), undefined);
  assert.equal(button(r.root, "Stop listening"), undefined);

  button(r.root, "Hosts").click();
  assert.deepEqual(rows(r), [["192.168.1.7", "", "", "", "0"]]);
  button(r.root, "Stop sweep").click();
  await r.settle();
  assert.equal(r.sent("POST", "/api/recon/scans/" + ID + "/cancel").length, 1);
  await r.runTimers();

  assert.equal(live(r), "Scan finished: 2 hosts answered.");
  assert.ok(says(r, "Done. 2 hosts answered."));
  assert.ok(says(r, "The board does not say when a sweep is finished."));
  assert.deepEqual(rows(r).map(row => row[0]), ["192.168.1.7", "192.168.1.9"]);
  assert.equal(listed(r)[0].children[1].textContent, "192.168.1.0/24", "the subnet, once the board printed it");
  assert.deepEqual(tagged(r.root, "a").map(link => link.textContent), ["JSON", "CSV"]);
  assert.ok(button(r.root, "Delete scan"), "a board's scan of hosts is deleted as a scan");
});

test("a sweep that has heard nothing yet says so, and one that ended with nothing too", async () => {
  const r = await started("arp", { ...SWEEP, label: "ARP sweep", command: "arpscan" }, [
    reply({ ...SWEEP, command: "arpscan" }, []),
    reply({ ...SWEEP, command: "arpscan" }, [], { state: "done" })]);
  button(r.root, "Hosts").click();
  assert.equal(byId(r.root, "recon-panel").textContent, "Nothing has answered yet.");

  await r.runTimers();
  assert.equal(byId(r.root, "recon-panel").textContent, "Nothing answered.");
  assert.equal(live(r), "Scan finished: 0 hosts answered.");
});

test("every port of one address shows how far the board is and is cancelled, not stopped", async () => {
  const running = { ...PORTS, command: "portscan -a -t 1" };
  const r = await started("ports", PORTS, [
    reply(running, [answered("192.168.1.20", 22)], {},
      { task: "Port 2,000 of 65,535", percent: 3.05, remaining_s: 1260 }),
    reply(running, [answered("192.168.1.20", 22)], { state: "cancelled",
      message: "Stopped at port 2,000 of 65,535." })]);

  assert.deepEqual(r.sent("POST", "/api/recon/scans")[0].body,
    { engine: "radio", board: "COM7", mode: "ports", address: "192.168.1.20" });
  assert.ok(says(r, "3% · Port 2,000 of 65,535 · about 21 min 0 s left"));
  assert.ok(says(r, SCANNER + " · portscan -a -t 1"));
  assert.equal(button(r.root, "Stop sweep"), undefined);

  button(r.root, "Cancel scan").click();
  await r.settle();
  await r.runTimers();
  assert.ok(says(r, "Cancelled. What it found before that is kept: 1 host answered."));
  assert.equal(live(r), "Cancelled. What it found before that is kept: 1 host answered.");
});

test("a kept sweep can be compared with another scan, and is not a survey", async () => {
  const r = rig({ scans: [summary({ id: ID, state: "done", ...SWEEP, targets: ["192.168.1.0/24"] }),
    summary({ id: OLD, state: "done" })] });
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, reply(SWEEP, [answered("192.168.1.7", 22)],
    { state: "done", targets: ["192.168.1.0/24"] })];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();

  assert.deepEqual(shownTabs(r), ["Hosts", "Services", "Host", "Output", "Compare"]);
  assert.deepEqual(rows(r), [["192.168.1.7", "", "", "", "1"]]);
  button(r.root, "Compare").click();
  assert.deepEqual(byId(r.root, "recon-compare-with").children.map(option => option.value), [OLD]);
  assert.ok(says(r, recon.BOARD_NOTE));
});

test("a board's hosts are counted as answered beside the table, with no word of hosts that are down", async () => {
  const r = await started("ping", SWEEP, [reply(SWEEP, [answered("192.168.1.7"), answered("192.168.1.9")])]);
  button(r.root, "Hosts").click();

  assert.equal(byId(r.root, "recon-host-counts").textContent, "2 answered");
  assert.equal(byId(r.root, "recon-show-down-field").shown, false, "a board reports no host as down");
  assert.equal(all(r.root, node => node.shown && /\bdown\b/.test(node.textContent)
    && node.textContent !== recon.BOARD_NOTE && !node.children.length).length, 0,
  "nothing on the page of a board's scan speaks of a host that is down");
});

test("a scan of another engine still counts hosts that are up and down, and can show the down ones", async () => {
  const kept = summary({ id: OLD, state: "done" });
  const r = rig({ scans: [kept] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...kept,
    hosts: [host("10.0.0.5"), host("10.0.0.6", { status: "down", reason: "no-response" })] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();

  assert.equal(byId(r.root, "recon-host-counts").textContent, "1 up, 1 seem down (no response)");
  assert.equal(byId(r.root, "recon-show-down-field").shown, true);
});

test("the checkbox for hosts that are down comes back when a scan of another engine is opened", async () => {
  const sweep = { ...SWEEP, state: "done", targets: ["192.168.1.0/24"] };
  const kept = summary({ id: OLD, state: "done" });
  const r = rig({ boards: [BOARD], scans: [summary(sweep), kept] });
  const output = () => [200, { text: "", next: 0, done: true }];
  Object.assign(r.server.routes, {
    ["GET /api/recon/scans/" + ID]: () => [200, reply(sweep, [answered("192.168.1.7")])],
    ["GET /api/recon/scans/" + ID + "/output"]: output,
    ["GET /api/recon/scans/" + OLD]: () => [200, { scan: { ...kept, hosts: [host("10.0.0.5")] }, progress: null }],
    ["GET /api/recon/scans/" + OLD + "/output"]: output,
  });
  await r.open();

  listed(r)[0].click();
  await r.settle();
  assert.equal(byId(r.root, "recon-host-counts").textContent, "1 answered");
  assert.equal(byId(r.root, "recon-show-down-field").shown, false);

  listed(r)[1].click();
  await r.settle();
  assert.equal(byId(r.root, "recon-host-counts").textContent, "1 up, 0 seem down (no response)");
  assert.equal(byId(r.root, "recon-show-down-field").shown, true);

  listed(r)[0].click();
  await r.settle();
  assert.equal(byId(r.root, "recon-show-down-field").shown, false, "and goes again with the board's scan");
});

test("a board's scan that has no command yet names the board alone", async () => {
  const r = await started("ports", PORTS, [reply(PORTS, [])]);

  assert.ok(says(r, SCANNER));
  assert.equal(says(r, SCANNER + " · "), false, "a dot with nothing behind it");
});

test("a survey is told nothing about addresses and ports that did not answer", async () => {
  const survey = { engine: "radio", label: "Wi-Fi survey", command: "scanall", targets: [],
    scanner: SCANNER, state: "done" };
  const r = rig({ boards: [BOARD], scans: [summary(survey)] });
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, reply(survey, [])];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();

  assert.deepEqual(shownTabs(r), ["Sightings", "Output"], "it is shown as a survey");
  assert.equal(says(r, recon.BOARD_NOTE), false);
});

test("a scan of the built-in engine says nothing about what a board can say", async () => {
  const r = rig({ scans: [summary({ id: OLD, state: "done" })] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD, state: "done" }),
    hosts: [host("10.0.0.5")] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();
  assert.equal(says(r, recon.BOARD_NOTE), false);
  assert.ok(says(r, "builtin -p common 10.0.0.0/30"), "its head is its command, as before");
});
