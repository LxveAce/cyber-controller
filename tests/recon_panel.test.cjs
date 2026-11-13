const test = require("node:test");
const assert = require("node:assert/strict");
const recon = require("../src/ui/web/static/recon_panel.js");

const ID = "20261112-140000-a3f9";
const OTHER = "20261112-150000-0b1c";

function summary(over = {}) {
  return { id: ID, engine: "builtin", label: "Built-in scan", command: "builtin -p common 10.0.0.5",
    targets: ["10.0.0.5"], state: "running", started_at: "2026-11-12T14:00:00+00:00",
    finished_at: null, elapsed_s: null, scanner: "", message: "", hosts_up: null, hosts_down: null,
    hosts_total: null, warnings: [], pre_scripts: [], post_scripts: [], ...over };
}

function port(number, over = {}) {
  return { protocol: "tcp", port: number, state: "open", reason: "syn-ack", reason_ttl: null,
    service: null, scripts: [], ...over };
}

function service(name, product = "", version = "") {
  return { name, product, version, extrainfo: "", ostype: "", hostname: "", devicetype: "",
    tunnel: "", method: "probed", conf: 10, cpe: [] };
}

function host(addr, over = {}) {
  const type = addr.includes(":") ? "ipv6" : "ipv4";
  return { status: "up", reason: "syn-ack", addresses: addr ? [{ addr, type, vendor: "" }] : [],
    hostnames: [], ports: [], extraports: [], os_matches: [], os_fingerprint: "", uptime_s: null,
    last_boot: "", distance: null, trace: null, scripts: [], started_at: null, ended_at: null,
    ...over };
}

function scanReply(hosts, over = {}, progress = null) {
  return { scan: { ...summary(over), hosts }, progress };
}

const parsedHosts = (...raw) => recon.parseScan(scanReply(raw)).scan.hosts;

// ── replies ───────────────────────────────────────────────────────────────────

test("the shapes the server documents are accepted", () => {
  assert.deepEqual(recon.parseEngines({ nmap: { available: false, path: "", version: "" },
    builtin: { available: true } }),
  { nmap: { available: false, path: "", version: "" }, boards: [], services: [] });
  assert.equal(recon.parseProfiles({ profiles: [{ id: "quick", label: "Common ports", args: ["-F"],
    description: "d" }] })[0].label, "Common ports");
  const check = recon.parseCheck({ level: "intrusive", reasons: ["r"], notes: ["n"], argv: ["nmap"] });
  assert.deepEqual(check, { level: "intrusive", reasons: ["r"], notes: ["n"], argv: ["nmap"],
    estimate: null });
  assert.equal(recon.parseCheck({ level: "routine", reasons: [], notes: [], estimate: 10 }).estimate, 10);
  assert.equal(recon.parseList({ scans: [summary(), summary({ id: OTHER, state: "done" })] }).length, 2);
  assert.equal(recon.parseStarted({ scan: summary() }).id, ID);
  assert.deepEqual(recon.parseOutput({ text: "a\n", next: 2, done: false }),
    { text: "a\n", next: 2, done: false });
  const reply = recon.parseScan(scanReply([host("10.0.0.5", { ports: [port(22)] })], {},
    { task: "Connect", percent: 40, remaining_s: null }));
  assert.equal(reply.scan.hosts[0].key, "10.0.0.5");
  assert.deepEqual(reply.progress, { task: "Connect", percent: 40, remaining: null });
});

for (const [name, broken] of [
  ["a missing field", () => { const s = summary(); delete s.label; return { scan: s }; }],
  ["a wrong type", () => ({ scan: summary({ targets: "10.0.0.5" }) })],
  ["an unknown state", () => ({ scan: summary({ state: "paused" }) })],
  ["an unknown engine", () => ({ scan: summary({ engine: "zmap" }) })],
  ["an id that is not a scan id", () => ({ scan: summary({ id: "../../etc" }) })],
  ["no scan at all", () => ({})],
  ["something that is not an object", () => [1, 2]],
]) {
  test("a scan reply with " + name + " is refused", () => {
    assert.throws(() => recon.parseStarted(broken()), { message: recon.UNREADABLE });
  });
}

test("a scan whose hosts are malformed is refused as a whole", () => {
  assert.throws(() => recon.parseScan(scanReply([{ status: "up" }])));
  assert.throws(() => recon.parseScan(scanReply([host("10.0.0.5", { ports: [{ port: "22" }] })])));
  assert.throws(() => recon.parseScan(scanReply("none")));
  assert.throws(() => recon.parseScan({ scan: { ...summary(), hosts: [] }, progress: "half" }));
});

test("other malformed replies are refused", () => {
  assert.throws(() => recon.parseEngines({ nmap: { available: "yes", path: "", version: "" }, builtin: {} }));
  assert.throws(() => recon.parseProfiles({ profiles: [{ id: "quick" }] }));
  assert.throws(() => recon.parseCheck({ level: "fine", reasons: [], notes: [] }));
  assert.throws(() => recon.parseOutput({ text: "a", next: -1, done: false }));
  assert.throws(() => recon.parseOutput({ text: "a", next: 1.5, done: false }));
  assert.throws(() => recon.parseOutput({ text: "a", next: 1, done: "no" }));
  assert.throws(() => recon.parseList({ scans: [summary(), { id: ID }] }));
  assert.throws(() => recon.parseCompare({ hosts_added: [], hosts_removed: [] }));
});

test("a refusal is read for its sentence, and anything else is unreadable", () => {
  assert.deepEqual(recon.parseRefusal({ error: "invalid", field: "targets", message: "Enter the targets." }),
    { error: "invalid", field: "targets", message: "Enter the targets.", level: "", reasons: [], notes: [] });
  const ask = recon.parseRefusal({ error: "confirm_required", level: "disruptive", reasons: ["r", 5],
    notes: ["n"] });
  assert.deepEqual([ask.level, ask.reasons, ask.notes], ["disruptive", ["r"], ["n"]]);
  assert.equal(recon.parseRefusal("<html>").message, recon.UNREADABLE);
  assert.equal(recon.parseRefusal(null).error, "");
});

// ── sorting and filtering ─────────────────────────────────────────────────────

test("addresses sort as numbers, IPv4 before IPv6, and a host with no address last", () => {
  const hosts = parsedHosts(host("fe80::1"), host("10.0.0.10"), host("", { hostnames: [{ name: "x", type: "" }] }),
    host("10.0.0.9"), host("2001:db8::2"), host("192.168.1.1"), host("9.255.255.255"));
  assert.deepEqual(recon.sortHosts(hosts, "address", false).map(recon.address),
    ["9.255.255.255", "10.0.0.9", "10.0.0.10", "192.168.1.1", "2001:db8::2", "fe80::1", ""]);
  assert.deepEqual(recon.sortHosts(hosts, "address", true).map(recon.address).slice(0, 2), ["", "fe80::1"]);
});

test("other columns sort by their value with empty cells last, then by address", () => {
  const hosts = parsedHosts(
    host("10.0.0.3", { hostnames: [{ name: "nas.lan", type: "PTR" }], ports: [port(22), port(80)] }),
    host("10.0.0.2", { ports: [port(22), port(80), port(443)] }),
    host("10.0.0.1", { hostnames: [{ name: "Alpha.lan", type: "PTR" }], ports: [port(80, { state: "closed" })] }));
  assert.deepEqual(recon.sortHosts(hosts, "name", false).map(recon.address),
    ["10.0.0.1", "10.0.0.3", "10.0.0.2"]);
  assert.deepEqual(recon.sortHosts(hosts, "name", true).map(recon.address),
    ["10.0.0.3", "10.0.0.1", "10.0.0.2"]);
  assert.deepEqual(recon.sortHosts(hosts, "open", true).map(recon.openPorts), [3, 2, 0]);
});

test("the filter matches an address prefix, a name, a vendor, a service and a port", () => {
  const hosts = parsedHosts(
    host("192.168.1.20", { hostnames: [{ name: "nas.lan", type: "PTR" }],
      ports: [port(445, { service: service("microsoft-ds", "Samba smbd") })] }),
    host("192.168.1.1", { addresses: [{ addr: "192.168.1.1", type: "ipv4", vendor: "" },
      { addr: "AA:BB:CC:00:11:22", type: "mac", vendor: "Ubiquiti Networks" }], ports: [port(22), port(8443)] }),
    host("10.0.0.22", { ports: [port(80, { service: service("http", "nginx") })] }));
  const found = query => recon.filterHosts(hosts, query).map(recon.address);
  assert.deepEqual(found("192.168.1.2"), ["192.168.1.20"]);
  assert.deepEqual(found("NAS"), ["192.168.1.20"]);
  assert.deepEqual(found("ubiquiti"), ["192.168.1.1"]);
  assert.deepEqual(found("samba"), ["192.168.1.20"]);
  assert.deepEqual(found("http"), ["10.0.0.22"]);
  assert.deepEqual(found("22"), ["192.168.1.1"], "a number is a port, not a piece of an address");
  assert.deepEqual(found("   "), hosts.map(recon.address));
  assert.deepEqual(found("nothing-like-this"), []);
});

test("services are one row per port and service with the hosts that have it open", () => {
  const hosts = parsedHosts(
    host("10.0.0.1", { ports: [port(22, { service: service("ssh", "OpenSSH", "9.6") }), port(80, { state: "closed" })] }),
    host("10.0.0.2", { ports: [port(22, { service: service("ssh", "OpenSSH", "9.6") }), port(443)] }));
  assert.deepEqual(recon.services(hosts), [
    { protocol: "tcp", port: 22, name: "ssh", product: "OpenSSH", version: "9.6", hosts: ["10.0.0.1", "10.0.0.2"] },
    { protocol: "tcp", port: 443, name: "", product: "", version: "", hosts: ["10.0.0.2"] },
  ]);
});

test("a host is named by its address, else its hardware address, else its name", () => {
  const [a, b, c] = parsedHosts(host("10.0.0.5"),
    host("", { addresses: [{ addr: "AA:BB:CC:00:11:22", type: "mac", vendor: "Acme" }] }),
    host("", { hostnames: [{ name: "printer.lan", type: "PTR" }] }));
  assert.deepEqual([a.key, b.key, c.key], ["10.0.0.5", "AA:BB:CC:00:11:22", "printer.lan"]);
  assert.equal(recon.hardware(b), "AA:BB:CC:00:11:22 Acme");
  const guesses = parsedHosts(host("10.0.0.6", { os_matches: [{ name: "Linux 4.x", accuracy: 90, classes: [] },
    { name: "Linux 5.x", accuracy: 96, classes: [] }] }));
  assert.equal(recon.bestOs(guesses[0]), "Linux 5.x");
});

// ── wording ───────────────────────────────────────────────────────────────────

test("each state has its own plain sentence", () => {
  const say = over => recon.describeState(recon.parseSummary(summary(over)));
  assert.equal(say({ state: "running" }), "Running.");
  assert.equal(say({ state: "done", hosts_up: 12 }), "Done. 12 hosts up.");
  assert.equal(say({ state: "done", hosts_up: 1 }), "Done. 1 host up.");
  assert.equal(say({ state: "cancelled", hosts_up: 3 }), "Cancelled. What it found before that is kept: 3 hosts up.");
  assert.equal(say({ state: "failed", message: "Nmap exited with status 1." }), "Failed. Nmap exited with status 1.");
  assert.equal(say({ state: "failed" }), "Failed. The scanner gave no reason.");
  assert.equal(say({ state: "interrupted" }), "Interrupted. The app closed while this scan was running.");
});

test("progress, durations and the check are put in words", () => {
  assert.equal(recon.describeProgress({ task: "Service scan", percent: 37.4, remaining: 75 }),
    "37% · Service scan · about 1 min 15 s left");
  assert.equal(recon.describeProgress({ task: "", percent: 5, remaining: null }), "5%");
  assert.equal(recon.describeProgress(null), "");
  assert.deepEqual([recon.duration(0), recon.duration(59.4), recon.duration(3725)], ["0 s", "59 s", "1 h 2 min"]);
  assert.deepEqual(recon.describeCheck({ level: "disruptive", reasons: ["r"], notes: ["n"], estimate: null }),
    ["Disruptive: this scan can take a service down. It asks before it runs.", "r", "n"]);
  assert.deepEqual(recon.describeCheck({ level: "routine", reasons: [], notes: [], estimate: 1234567 }),
    ["Up to 1,234,567 port checks."]);
});

// ── the reducer ───────────────────────────────────────────────────────────────

function started() {
  return recon.reduce(recon.initial(), { type: "started", scan: recon.parseSummary(summary()) });
}
function poll(state, hosts, over = {}, progress = null) {
  const reply = recon.parseScan(scanReply(hosts, over, progress));
  return recon.reduce(state, { type: "scan", scan: reply.scan, progress: reply.progress });
}

test("a started scan is at the top of the list and selected", () => {
  const state = started();
  assert.equal(state.selected, ID);
  assert.deepEqual(state.scans.map(scan => scan.id), [ID]);
  assert.equal(state.scan, null);
});

test("hosts arrive over several polls without duplicates", () => {
  let state = poll(started(), [host("10.0.0.1")]);
  state = poll(state, [host("10.0.0.1"), host("10.0.0.2")], {}, { task: "", percent: 50, remaining_s: null });
  state = poll(state, [host("10.0.0.1"), host("10.0.0.2")]);
  assert.deepEqual(state.scan.hosts.map(h => h.key), ["10.0.0.1", "10.0.0.2"]);
  assert.equal(state.progress, null);
});

test("output is appended once per offset", () => {
  let state = started();
  const first = { type: "output", id: ID, offset: 0, text: "one\n", next: 4, done: false };
  state = recon.reduce(state, first);
  state = recon.reduce(state, first);                       // the same answer again
  state = recon.reduce(state, { type: "output", id: ID, offset: 9, text: "skipped", next: 16, done: false });
  state = recon.reduce(state, { type: "output", id: ID, offset: 4, text: "two\n", next: 8, done: true });
  assert.equal(state.output, "one\ntwo\n");
  assert.deepEqual([state.offset, state.outputDone], [8, true]);
  const other = recon.reduce(state, { type: "output", id: OTHER, offset: 8, text: "x", next: 9, done: true });
  assert.equal(other.output, "one\ntwo\n");
});

for (const [state, message] of [["done", ""], ["cancelled", ""], ["failed", "Nmap exited with status 1."]]) {
  test("a scan that ends as " + state + " updates its entry in the list", () => {
    const after = poll(started(), [host("10.0.0.1")], { state, message, hosts_up: 1 });
    assert.equal(after.scan.state, state);
    assert.equal(after.scans[0].state, state);
    assert.equal(after.scans[0].hosts, undefined, "the list entry carries no hosts");
    assert.equal(after.scan.message, message);
  });
}

test("an answer for a scan that is no longer selected changes nothing", () => {
  const state = recon.reduce(started(), { type: "select", id: OTHER });
  assert.equal(poll(state, [host("10.0.0.1")]), state);
});

test("the selection is kept when the list refreshes and cleared when its scan is gone", () => {
  let state = poll(started(), [host("10.0.0.1")]);
  state = recon.reduce(state, { type: "host", key: "10.0.0.1" });
  const both = [recon.parseSummary(summary({ id: OTHER })), recon.parseSummary(summary())];
  const refreshed = recon.reduce(state, { type: "list", scans: both });
  assert.deepEqual([refreshed.selected, refreshed.hostKey, refreshed.scan.hosts.length], [ID, "10.0.0.1", 1]);

  const gone = recon.reduce(refreshed, { type: "list", scans: [both[0]] });
  assert.deepEqual([gone.selected, gone.scan, gone.output, gone.hostKey], [null, null, "", null]);

  const deleted = recon.reduce(refreshed, { type: "deleted", id: ID });
  assert.deepEqual([deleted.selected, deleted.scans.map(s => s.id)], [null, [OTHER]]);
  const deletedOther = recon.reduce(refreshed, { type: "deleted", id: OTHER });
  assert.deepEqual([deletedOther.selected, deletedOther.scans.length], [ID, 1]);
});

test("selecting another scan drops what was shown for the first", () => {
  let state = poll(started(), [host("10.0.0.1")]);
  state = recon.reduce(state, { type: "output", id: ID, offset: 0, text: "one\n", next: 4, done: false });
  state = recon.reduce(state, { type: "select", id: OTHER });
  assert.deepEqual([state.selected, state.scan, state.output, state.offset], [OTHER, null, "", 0]);
  assert.equal(recon.reduce(state, { type: "select", id: OTHER }), state, "selecting it again keeps it");
});

test("a selected host that is no longer in the scan is deselected", () => {
  let state = poll(started(), [host("10.0.0.1"), host("10.0.0.2")]);
  state = recon.reduce(state, { type: "host", key: "10.0.0.2" });
  assert.equal(poll(state, [host("10.0.0.1"), host("10.0.0.2")]).hostKey, "10.0.0.2");
  assert.equal(poll(state, [host("10.0.0.1")]).hostKey, null);
});

test("a comparison is read into added, gone and changed hosts", () => {
  const diff = recon.parseCompare({
    hosts_added: [host("10.0.0.9")], hosts_removed: [], unchanged_hosts: 4,
    hosts_changed: [{ key: "10.0.0.5", old: host("10.0.0.5"), new: host("10.0.0.5"),
      status_changed: false, ports_added: [port(443)], ports_removed: [port(23)],
      ports_changed: [{ old: port(80), new: port(80, { service: service("http", "nginx") }) }],
      hostnames_changed: true, os_changed: false }],
  });
  assert.equal(diff.added[0].key, "10.0.0.9");
  assert.equal(diff.unchanged, 4);
  const changed = diff.changed[0];
  assert.deepEqual([changed.opened[0].port, changed.closed[0].port, changed.changed[0].now.service.product],
    [443, 23, "nginx"]);
  assert.deepEqual([changed.namesChanged, changed.osChanged, changed.statusChanged], [true, false, false]);
  const state = recon.reduce(started(), { type: "compare", id: OTHER, diff });
  assert.deepEqual([state.compareWith, state.diff.unchanged], [OTHER, 4]);
});

test("an empty host table says why", () => {
  const scan = over => recon.parseSummary(summary(over));
  assert.equal(recon.noHosts(scan({ state: "running" }), 0, false), "No hosts yet.");
  assert.equal(recon.noHosts(scan({ state: "done" }), 0, true), "No host matches the filter.");
  assert.equal(recon.noHosts(scan({ state: "done", command: "builtin -p common 127.0.0.1" }), 1, false),
    "No host answered the check for live hosts. 1 host did not answer: tick “Show hosts that are down” " +
    "to list it. A host behind a firewall, or this computer itself, may not answer that check. " +
    "Turn off “Find live hosts first” and scan again to try its ports anyway.");
  assert.equal(recon.noHosts(scan({ state: "done", command: "builtin -Pn -p 22 10.0.0.5" }), 0, false),
    "This scan found no host that is up.");
  assert.equal(recon.noHosts(scan({ state: "done", engine: "nmap", command: "nmap -sn 10.0.0.0/24" }), 254, false),
    "This scan found no host that is up. 254 hosts did not answer: tick “Show hosts that are down” to list them.");
});

test("a scan from another day shows its date", () => {
  const now = new Date(2026, 10, 12, 15, 0);
  const at = (...when) => recon.parseSummary(summary({ started_at: new Date(...when).toISOString() }));
  assert.equal(recon.startedTime(at(2026, 10, 12, 9, 5), now), "09:05");
  assert.equal(recon.startedTime(at(2023, 10, 14, 17, 13), now), "2023-11-14 17:13");
  assert.equal(recon.startedTime(recon.parseSummary(summary({ started_at: null })), now), "");
  assert.equal(recon.startedTime(recon.parseSummary(summary({ started_at: "not a time" })), now), "");
});
