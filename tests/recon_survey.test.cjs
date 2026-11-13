const test = require("node:test");
const assert = require("node:assert/strict");
const recon = require("../src/ui/web/static/recon_panel.js");
const { ID, OLD, summary, host, port } = require("./recon_page_rig.cjs");

const SURVEY = { engine: "radio", label: "Wi-Fi survey", command: "scanall", targets: [],
  scanner: "ESP32 Marauder v1.20.0 on COM7" };
const NMAP = { nmap: { available: false, path: "", version: "" }, builtin: { available: true } };

function seen(kind, over = {}) {
  return { kind, address: "02:00:00:aa:bb:01", name: "", channel: null, rssi: null, rssi_best: null,
    ap: "", rows: 1, first_seen: "2026-11-12T14:00:01+00:00", last_seen: "2026-11-12T14:00:05+00:00",
    ...over };
}
function survey(sightings, over = {}, more = {}) {
  return { scan: { ...summary({ ...SURVEY, ...over }), hosts: [] }, progress: null, sightings,
    sightings_not_kept: 0, sightings_unreadable: false, ...more };
}
const parsed = (...raw) => raw.map(recon.parseSighting);

// ── replies ───────────────────────────────────────────────────────────────────

test("the boards that can listen are read with the engines", () => {
  const boards = [{ port: "COM7", version: "v1.20.0" }, { port: "/dev/ttyUSB0", version: "" }];
  assert.deepEqual(recon.parseEngines({ ...NMAP, radio: { available: true, boards } }).boards, boards);
  assert.deepEqual(recon.parseEngines({ ...NMAP, radio: { available: false, boards: [] } }).boards, []);
  assert.deepEqual(recon.parseEngines(NMAP).boards, [], "an answer that names no boards has none");
  assert.deepEqual(recon.parseEngines({ ...NMAP, radio: { boards: [{ port: "COM7", version: "",
    chip: "ESP32-S3" }] } }).boards, [{ port: "COM7", version: "" }], "what the page does not use is left out");
});

for (const [name, radio] of [
  ["that is no object", "COM7"],
  ["with no list of boards", { available: true }],
  ["whose board is a bare name", { boards: ["COM7"] }],
  ["whose board has no port", { boards: [{ version: "" }] }],
  ["whose board has an empty port", { boards: [{ port: "", version: "" }] }],
  ["whose board has a port that is no text", { boards: [{ port: 7, version: "" }] }],
  ["whose board has a version that is no text", { boards: [{ port: "COM7", version: 1.2 }] }],
  ["whose board has no version field", { boards: [{ port: "COM7" }] }],
]) {
  test("a radio engine " + name + " is refused", () => {
    assert.throws(() => recon.parseEngines({ ...NMAP, radio }), { message: recon.UNREADABLE });
  });
}

test("a sighting is read field by field", () => {
  assert.deepEqual(recon.parseSighting(seen("ap", { name: "HomeNet", channel: 6, rssi: -48,
    rssi_best: -40, rows: 3 })), {
    kind: "ap", address: "02:00:00:aa:bb:01", name: "HomeNet", channel: 6, rssi: -48, best: -40,
    ap: "", rows: 3, firstSeen: "2026-11-12T14:00:01+00:00", lastSeen: "2026-11-12T14:00:05+00:00" });
  const station = recon.parseSighting(seen("station", { address: "02:00:00:cc:dd:02",
    ap: "02:00:00:aa:bb:01" }));
  assert.deepEqual([station.kind, station.ap, station.channel, station.rssi, station.best],
    ["station", "02:00:00:aa:bb:01", null, null, null]);
});

for (const [name, broken] of [
  ["of an unknown kind", seen("drone")],
  ["with no kind", (() => { const s = seen("ap"); delete s.kind; return s; })()],
  ["with an address that is no text", seen("ap", { address: 5 })],
  ["with a name that is no text", seen("ap", { name: ["a"] })],
  ["with a channel that is no number", seen("ap", { channel: "6" })],
  ["with a signal that is no number", seen("ap", { rssi: "-48" })],
  ["with a best signal that is no number", seen("ap", { rssi_best: {} })],
  ["with no count of rows", seen("ap", { rows: null })],
  ["with no time", (() => { const s = seen("ap"); delete s.last_seen; return s; })()],
  ["that is a bare text", "02:00:00:aa:bb:01"],
]) {
  test("a sighting " + name + " is refused", () => {
    assert.throws(() => recon.parseSighting(broken), { message: recon.UNREADABLE });
    assert.throws(() => recon.parseScan(survey([broken])), { message: recon.UNREADABLE });
  });
}

test("a survey's answer carries its sightings, and a scan's answer needs none", () => {
  const got = recon.parseScan(survey([seen("ap"), seen("probe", { name: "HomeNet" })], {},
    { sightings_not_kept: 4 })).scan;
  assert.deepEqual(got.sightings.map(s => s.kind), ["ap", "probe"]);
  assert.deepEqual([got.notKept, got.sightingsUnreadable, got.scanner],
    [4, false, "ESP32 Marauder v1.20.0 on COM7"]);
  assert.equal(recon.parseScan(survey([], {}, { sightings_unreadable: true })).scan.sightingsUnreadable, true);

  const plain = recon.parseScan({ scan: { ...summary(), hosts: [host("10.0.0.5")] }, progress: null }).scan;
  assert.deepEqual([plain.sightings, plain.notKept, plain.sightingsUnreadable], [[], 0, false]);
  assert.throws(() => recon.parseScan(survey("none")), { message: recon.UNREADABLE });
  assert.throws(() => recon.parseScan(survey([], {}, { sightings_not_kept: "4" })), { message: recon.UNREADABLE });
});

const INVENTORY = {
  hosts: [{ key: "10.0.0.5", host: host("10.0.0.5", { ports: [port(22)] }), scans: [ID, OLD],
    first_seen: "2026-11-12T13:00:00+00:00", last_seen: "2026-11-12T14:00:00+00:00",
    macs: ["aa:bb:cc:00:11:22"] },
  { key: "printer.lan", host: host("10.0.0.9"), scans: [OLD], first_seen: null, last_seen: null, macs: [] }],
  sightings: [{ sighting: seen("ap", { address: "aa:bb:cc:00:11:22", name: "HomeNet" }), scans: [ID] }],
  links: [{ host: "10.0.0.5", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" }],
  unreadable: ["20261112-120000-dead"],
};

test("an inventory is read with its hosts, its sightings and its links", () => {
  const got = recon.parseInventory(INVENTORY);
  assert.deepEqual(got.hosts.map(known => [known.key, known.host.key, known.scans, known.firstSeen,
    known.lastSeen, known.macs]), [
    ["10.0.0.5", "10.0.0.5", [ID, OLD], "2026-11-12T13:00:00+00:00", "2026-11-12T14:00:00+00:00",
      ["aa:bb:cc:00:11:22"]],
    ["printer.lan", "10.0.0.9", [OLD], null, null, []]]);
  assert.deepEqual(got.sightings.map(s => [s.kind, s.address, s.name, s.scans]),
    [["ap", "aa:bb:cc:00:11:22", "HomeNet", [ID]]]);
  assert.deepEqual(got.links, [{ host: "10.0.0.5", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" }]);
  assert.deepEqual(got.unreadable, ["20261112-120000-dead"]);
  assert.deepEqual(recon.parseInventory({ hosts: [], sightings: [], links: [], unreadable: [] }),
    { hosts: [], sightings: [], links: [], unreadable: [] });
});

for (const [name, over] of [
  ["with no hosts", { hosts: undefined }],
  ["whose host is malformed", { hosts: [{ ...INVENTORY.hosts[0], host: { status: "up" } }] }],
  ["whose host has no key", { hosts: [{ ...INVENTORY.hosts[0], key: null }] }],
  ["whose host names scans that are no text", { hosts: [{ ...INVENTORY.hosts[0], scans: [1] }] }],
  ["whose sighting is malformed", { sightings: [{ sighting: seen("drone"), scans: [ID] }] }],
  ["whose sighting names no surveys", { sightings: [{ sighting: seen("ap") }] }],
  ["whose link is of an unknown kind", { links: [{ ...INVENTORY.links[0], kind: "drone" }] }],
  ["whose link names no host", { links: [{ kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" }] }],
  ["whose link is a bare text", { links: ["10.0.0.5"] }],
  ["with no list of unreadable scans", { unreadable: undefined }],
]) {
  test("an inventory " + name + " is refused", () => {
    assert.throws(() => recon.parseInventory({ ...INVENTORY, ...over }), { message: recon.UNREADABLE });
  });
}

test("an inventory that is no object is refused", () => {
  assert.throws(() => recon.parseInventory([INVENTORY]), { message: recon.UNREADABLE });
  assert.throws(() => recon.parseInventory(null), { message: recon.UNREADABLE });
});

// ── a survey and a scan ───────────────────────────────────────────────────────

test("a survey is a scan of the radio engine that listens", () => {
  const is = over => recon.isSurvey(recon.parseSummary(summary(over)));
  assert.equal(is(SURVEY), true);
  assert.equal(is({ ...SURVEY, label: "Bluetooth survey", command: "sniffbt" }), true);
  assert.equal(is({ ...SURVEY, command: "pingscan" }), false, "a board that scans hosts is no survey");
  assert.equal(is({ command: "scanall" }), false, "the built-in engine never listens");
  assert.equal(is({}), false);
});

test("a survey has its own tabs, and a scan of hosts gets a Sightings tab only when it has some", () => {
  const scan = recon.parseScan({ scan: { ...summary(), hosts: [] }, progress: null }).scan;
  assert.deepEqual(recon.tabsFor(recon.parseScan(survey([])).scan), ["sightings", "output"]);
  assert.deepEqual(recon.tabsFor(recon.parseSummary(summary(SURVEY))), ["sightings", "output"]);
  assert.deepEqual(recon.tabsFor(scan), ["hosts", "services", "host", "output", "compare"]);
  assert.deepEqual(recon.tabsFor(recon.parseSummary(summary())),
    ["hosts", "services", "host", "output", "compare"], "a list entry has no sightings to count");
  assert.deepEqual(recon.tabsFor({ ...scan, sightings: parsed(seen("ap")) }),
    ["hosts", "services", "host", "sightings", "output", "compare"]);
});

test("a survey is named by its board and a scan by its targets", () => {
  assert.equal(recon.subject(recon.parseSummary(summary(SURVEY))), "ESP32 Marauder v1.20.0 on COM7");
  assert.equal(recon.subject(recon.parseSummary(summary({ targets: ["10.0.0.5", "10.0.0.6"],
    scanner: "Nmap 7.95" }))), "10.0.0.5 10.0.0.6");
});

test("only a scan that Nmap wrote can be saved as Nmap XML", () => {
  const kinds = over => recon.exportsOf(recon.parseSummary(summary(over)));
  assert.deepEqual(kinds({ engine: "nmap" }), ["xml", "json", "csv"]);
  assert.deepEqual(kinds({ engine: "import" }), ["xml", "json", "csv"]);
  assert.deepEqual(kinds({ engine: "builtin" }), ["json", "csv"]);
  assert.deepEqual(kinds(SURVEY), ["json", "csv"]);
});

// ── wording ───────────────────────────────────────────────────────────────────

test("a survey's state is said in its own words", () => {
  const say = (sightings, over) => recon.describeState(recon.parseScan(survey(sightings, over)).scan);
  assert.equal(say([], {}), "Listening. 0 sightings so far.");
  assert.equal(say([seen("ap")], {}), "Listening. 1 sighting so far.");
  assert.equal(say([seen("ap"), seen("probe")], { state: "done" }), "Done. 2 sightings.");
  assert.equal(say([seen("ap")], { state: "done", message: "The board stopped the scan itself." }),
    "Done. 1 sighting. The board stopped the scan itself.");
  assert.equal(say([seen("ap")], { state: "cancelled" }),
    "Cancelled. What it found before that is kept: 1 sighting.");
  assert.equal(say([], { state: "failed", message: "The board on COM7 took no command." }),
    "Failed. The board on COM7 took no command.");
  assert.equal(say([], { state: "interrupted", message: "The board on COM7 was disconnected." }),
    "Interrupted. The board on COM7 was disconnected.");
  assert.equal(say([], { state: "interrupted" }), "Interrupted. The app closed while this scan was running.");
});

test("a survey in the list, which carries no sightings, gives no count", () => {
  const say = over => recon.describeState(recon.parseSummary(summary({ ...SURVEY, ...over })));
  assert.equal(say({}), "Listening.");
  assert.equal(say({ state: "done" }), "Done.");
  assert.equal(recon.sightingCount(recon.parseSummary(summary(SURVEY))), "");
});

test("a scan of hosts that ended with something to say says it", () => {
  const say = over => recon.describeState(recon.parseSummary(summary(over)));
  assert.equal(say({ state: "done", hosts_up: 2, message: "Two targets were skipped." }),
    "Done. 2 hosts up. Two targets were skipped.");
  assert.equal(say({ state: "done", message: "Nothing was scanned." }), "Done. Nothing was scanned.");
  assert.equal(say({ state: "interrupted", message: "The computer went to sleep." }),
    "Interrupted. The computer went to sleep.");
});

test("a signal is given with the best one only where the two differ", () => {
  const [none, one, same, better] = parsed(seen("ap"), seen("ap", { rssi: -60 }),
    seen("ap", { rssi: -60, rssi_best: -60 }), seen("ap", { rssi: -60, rssi_best: -48 }));
  assert.deepEqual([none, one, same, better].map(recon.signal),
    ["", "-60 dBm", "-60 dBm", "-60 dBm (best -48)"]);
  assert.equal(recon.signal(recon.parseSighting(seen("ap", { rssi: 0, rssi_best: 0 }))), "0 dBm",
    "a signal of zero is a signal");
});

test("a full survey says how many rows it could not keep", () => {
  assert.equal(recon.notKeptLine(1),
    "This survey is full. 1 row of something it had not heard before was not kept.");
  assert.equal(recon.notKeptLine(12),
    "This survey is full. 12 rows of things it had not heard before were not kept.");
});

test("each kind of sighting is counted in its own words", () => {
  const kinds = ["ap", "station", "probe", "ble_device", "ble_report"];
  assert.deepEqual(kinds.map(kind => recon.countOf(1, kind)), ["1 access point", "1 station",
    "1 probe request", "1 Bluetooth device", "1 Bluetooth report"]);
  assert.deepEqual(kinds.map(kind => recon.countOf(2, kind)), ["2 access points", "2 stations",
    "2 probe requests", "2 Bluetooth devices", "2 Bluetooth reports"]);
  assert.equal(recon.countOf(0, "ap"), "0 access points");
});

test("a sighting heard once has one time, and one heard again has its first and its last", () => {
  const now = new Date(2026, 10, 12, 15, 0);
  const at = (...when) => new Date(2026, 10, ...when).toISOString();
  const heard = (first, last) => recon.heard(recon.parseSighting(seen("ap", { first_seen: first,
    last_seen: last })), now);
  assert.equal(heard(at(12, 9, 5), at(12, 9, 5)), "09:05");
  assert.equal(heard(at(12, 9, 5, 1), at(12, 9, 5, 40)), "09:05", "within one minute is one time");
  assert.equal(heard(at(12, 9, 5), at(12, 9, 20)), "09:05 to 09:20");
  assert.equal(heard(at(11, 23, 59), at(12, 0, 10)), "2026-11-11 23:59 to 00:10");
  assert.equal(heard("no time", at(12, 9, 20)), "09:20");
  assert.equal(heard(at(12, 9, 5), "no time"), "09:05");
  assert.equal(heard("", ""), "");
});

test("a time is the local hour and minute today and carries its date on any other day", () => {
  const now = new Date(2026, 10, 12, 15, 0);
  assert.equal(recon.localTime(new Date(2026, 10, 12, 9, 5).toISOString(), now), "09:05");
  assert.equal(recon.localTime(new Date(2026, 10, 11, 23, 59).toISOString(), now), "2026-11-11 23:59");
  assert.deepEqual([recon.localTime(null, now), recon.localTime("", now), recon.localTime("soon", now)],
    ["", "", ""]);
});

// ── order and links ───────────────────────────────────────────────────────────

test("sightings are ordered by kind, then the strongest first, then by address", () => {
  const all = parsed(
    seen("ble_report", { address: "", name: "Tracker", rssi: -50, rssi_best: -50 }),
    seen("probe", { address: "02:00:00:00:00:09", name: "HomeNet", rssi: -70, rssi_best: -70 }),
    seen("station", { address: "02:00:00:00:00:08", ap: "02:00:00:00:00:01" }),
    seen("station", { address: "02:00:00:00:00:07", ap: "02:00:00:00:00:02" }),
    seen("station", { address: "02:00:00:00:00:07", ap: "02:00:00:00:00:01" }),
    seen("ap", { address: "02:00:00:00:00:03", name: "weak", rssi: -60, rssi_best: -78 }),
    seen("ap", { address: "02:00:00:00:00:02", name: "unheard" }),
    seen("ap", { address: "02:00:00:00:00:01", name: "strong", rssi: -90, rssi_best: -40 }),
    seen("ap", { address: "02:00:00:00:00:05", name: "twin b", rssi: -75, rssi_best: -75 }),
    seen("ap", { address: "02:00:00:00:00:04", name: "twin a", rssi: -75, rssi_best: -75 }),
    seen("ble_device", { address: "02:00:00:00:00:0a", name: "Watch", rssi: -60, rssi_best: -60 }));
  const before = all.map(s => s.name);
  assert.deepEqual(recon.sortSightings(all).map(s => [s.kind, s.address, s.ap || s.name]), [
    ["ap", "02:00:00:00:00:01", "strong"],          // by its best signal, not its last
    ["ap", "02:00:00:00:00:04", "twin a"],          // equal signals: by address
    ["ap", "02:00:00:00:00:05", "twin b"],
    ["ap", "02:00:00:00:00:03", "weak"],            // its best is weaker, whatever its last was
    ["ap", "02:00:00:00:00:02", "unheard"],         // no signal: after those with one
    ["station", "02:00:00:00:00:07", "02:00:00:00:00:01"],
    ["station", "02:00:00:00:00:07", "02:00:00:00:00:02"],
    ["station", "02:00:00:00:00:08", "02:00:00:00:00:01"],
    ["probe", "02:00:00:00:00:09", "HomeNet"],
    ["ble_device", "02:00:00:00:00:0a", "Watch"],
    ["ble_report", "", "Tracker"]]);
  assert.deepEqual(all.map(s => s.name), before, "the list it was given is left as it was");
});

test("sightings are grouped by kind, in the order of the kinds, and a kind with none is left out", () => {
  const groups = recon.groupSightings(parsed(
    seen("ble_report", { address: "", name: "Tracker" }),
    seen("ap", { address: "02:00:00:00:00:02", rssi: -70, rssi_best: -70 }),
    seen("probe", { address: "02:00:00:00:00:09", name: "HomeNet" }),
    seen("ap", { address: "02:00:00:00:00:01", rssi: -40, rssi_best: -40 })));
  assert.deepEqual(groups.map(group => [group.kind, group.sightings.map(s => s.address)]), [
    ["ap", ["02:00:00:00:00:01", "02:00:00:00:00:02"]], ["probe", ["02:00:00:00:00:09"]],
    ["ble_report", [""]]]);
  assert.deepEqual(recon.groupSightings([]), []);
});

test("the links of an inventory are found from a host and from a sighting", () => {
  const links = recon.linksOf(recon.parseInventory({ ...INVENTORY, links: [
    { host: "10.0.0.5", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" },
    { host: "10.0.0.5", kind: "station", address: "aa:bb:cc:00:11:22", by: "mac" },
    { host: "10.0.0.9", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" }] }));
  assert.deepEqual(links.byHost.get("10.0.0.5"),
    ["Access point aa:bb:cc:00:11:22 (HomeNet)", "Station aa:bb:cc:00:11:22"],
    "a sighting is named where the inventory has its name");
  assert.deepEqual(links.byHost.get("10.0.0.9"), ["Access point aa:bb:cc:00:11:22 (HomeNet)"]);
  assert.deepEqual(links.bySighting.get("ap aa:bb:cc:00:11:22"), ["10.0.0.5", "10.0.0.9"]);
  assert.deepEqual(links.bySighting.get("station aa:bb:cc:00:11:22"), ["10.0.0.5"]);
  assert.equal(links.byHost.get("192.168.1.1"), undefined);
  const none = recon.linksOf(recon.parseInventory({ hosts: [], sightings: [], links: [], unreadable: [] }));
  assert.deepEqual([none.byHost.size, none.bySighting.size], [0, 0]);
});

test("a host whose key is a word every object knows is linked like any other", () => {
  const links = recon.linksOf(recon.parseInventory({ ...INVENTORY, links: [
    { host: "constructor", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" },
    { host: "__proto__", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" }] }));
  assert.deepEqual(links.byHost.get("constructor"), ["Access point aa:bb:cc:00:11:22 (HomeNet)"]);
  assert.deepEqual(links.byHost.get("__proto__"), ["Access point aa:bb:cc:00:11:22 (HomeNet)"]);
  assert.equal(links.byHost.get("toString"), undefined);
  assert.deepEqual(links.bySighting.get("ap aa:bb:cc:00:11:22"), ["constructor", "__proto__"]);
});

// ── the reducer ───────────────────────────────────────────────────────────────

test("a survey's entry in the list carries no sightings, and the selected survey does", () => {
  let state = recon.reduce(recon.initial(), { type: "started", scan: recon.parseSummary(summary(SURVEY)) });
  const reply = recon.parseScan(survey([seen("ap"), seen("probe", { name: "HomeNet" })]));
  state = recon.reduce(state, { type: "scan", scan: reply.scan, progress: reply.progress });
  assert.equal(state.scan.sightings.length, 2);
  assert.equal(state.scans[0].sightings, undefined);
  assert.equal(state.scans[0].hosts, undefined);
  assert.equal(recon.describeState(state.scans[0]), "Listening.");
});
