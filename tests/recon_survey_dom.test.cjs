const test = require("node:test");
const assert = require("node:assert/strict");
const recon = require("../src/ui/web/static/recon_panel.js");
const { all, byId, tagged, button } = require("./fake_dom.cjs");
const { ID, OLD, summary, host, port, rig } = require("./recon_page_rig.cjs");

const THIRD = "20261112-120000-c0de";
const BOARD = { port: "COM7", version: "v1.20.0" };
const SURVEY = { engine: "radio", label: "Wi-Fi survey", command: "scanall", targets: [],
  scanner: "ESP32 Marauder v1.20.0 on COM7" };
const FIRST = "2026-11-12T14:00:01+00:00", LAST = "2026-11-12T14:00:05+00:00";
const HEARD = recon.localTime(LAST);
const BLUETOOTH_NOTE = "A Bluetooth scan on this firmware is an active one: the board sends scan " +
  "requests to the devices it hears.";

function seen(kind, over = {}) {
  return { kind, address: "02:00:00:aa:bb:01", name: "", channel: null, rssi: null, rssi_best: null,
    ap: "", rows: 1, first_seen: FIRST, last_seen: LAST, ...over };
}
function survey(sightings, over = {}, more = {}) {
  return { scan: { ...summary({ ...SURVEY, ...over }), hosts: [] }, progress: null, sightings,
    sightings_not_kept: 0, sightings_unreadable: false, ...more };
}
const AP = seen("ap", { name: "<img src=x onerror=alert(1)>", channel: 6, rssi: -48, rssi_best: -40, rows: 3 });
const STATION = seen("station", { address: "02:00:00:cc:dd:02", ap: "02:00:00:aa:bb:01", rows: 2 });
const PROBE = seen("probe", { address: "02:00:00:cc:dd:03", name: "HomeNet", channel: 1, rssi: -71, rssi_best: -71 });

const live = r => all(r.root, node => node.getAttribute("aria-live") === "polite")[0].textContent;
const shownTabs = r => all(r.root, node => node.getAttribute("role") === "tab" && node.shown);
const region = (r, label) => all(r.root, node => node.getAttribute("aria-label") === label && node.shown)[0];
const tables = r => all(byId(r.root, "recon-panel"), node => node.className === "recon-table-scroll")
  .map(node => node.getAttribute("aria-label"));
const headsOf = (r, label) => tagged(region(r, label), "th").map(head => head.textContent);
const rowsOf = (r, label) => tagged(region(r, label), "tr").slice(1)
  .map(row => row.children.map(cell => cell.textContent));
const says = (r, sentence) => all(r.root, node => node.textContent === sentence && node.shown).length > 0;
const listed = r => all(r.root, node => node.className.includes("recon-scan") && node.tagName === "BUTTON");
const shown = (r, ...ids) => ids.map(id => byId(r.root, id).shown);
const FORM = ["recon-targets", "recon-ports", "recon-radio-mode", "recon-radio-seconds"];

/* A rig with one board, already chosen as the engine. */
async function onBoard(options = {}) {
  const r = rig({ boards: [BOARD], ...options });
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  return r;
}

/* A rig with one kept survey, already selected. */
async function kept(reply, over = {}) {
  const r = rig({ scans: [summary({ id: OLD, state: "done", ...SURVEY, ...over })] });
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, reply];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();
  return r;
}

// ── the form ──────────────────────────────────────────────────────────────────

test("a connected board is an engine, and choosing it turns the form into one for listening", async () => {
  const r = rig({ boards: [BOARD, { port: "COM9", version: "" }, { port: "/dev/ttyUSB0", version: "" }] });
  await r.open();
  const engine = byId(r.root, "recon-engine");
  assert.deepEqual(engine.children.map(option => [option.value, option.textContent]), [
    ["builtin", "Built-in scanner"], ["radio:COM7", "Marauder board on COM7 (v1.20.0)"],
    ["radio:COM9", "Marauder board on COM9"], ["radio:/dev/ttyUSB0", "Marauder board on /dev/ttyUSB0"]]);
  assert.equal(engine.value, "builtin", "a board is never chosen for the user");
  assert.deepEqual(shown(r, ...FORM), [true, true, false, false]);
  assert.equal(byId(r.root, "recon-scan").textContent, "Scan");

  await r.choose("recon-engine", "radio:COM7");
  assert.deepEqual(shown(r, ...FORM), [false, false, true, true]);
  assert.equal(byId(r.root, "recon-scan").textContent, "Listen");
  assert.deepEqual(tagged(byId(r.root, "recon-radio-mode"), "option").map(option => option.value),
    ["wifi", "bluetooth", "ping", "arp", "service", "ports"]);
  assert.equal(byId(r.root, "recon-radio-mode").value, "wifi");

  await r.choose("recon-engine", "builtin");
  assert.deepEqual(shown(r, ...FORM), [true, true, false, false]);
  assert.equal(byId(r.root, "recon-scan").textContent, "Scan");
});

test("with Nmap installed a board is still only offered", async () => {
  const r = rig({ nmap: true, boards: [BOARD] });
  await r.open();
  assert.deepEqual(byId(r.root, "recon-engine").children.map(option => option.value),
    ["nmap", "builtin", "radio:COM7"]);
  assert.equal(byId(r.root, "recon-engine").value, "nmap");
});

test("listening starts with no targets, shows what is heard as text, and is stopped", async () => {
  const r = await onBoard();
  const replies = [survey([AP]), survey([PROBE, STATION, AP], { state: "done" })];
  const outputs = [{ text: "scanall\n", next: 8, done: false }, { text: "stopscan\n", next: 17, done: true }];
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary(SURVEY) }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, replies.shift()];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, outputs.shift()];
  r.server.routes["POST /api/recon/scans/" + ID + "/cancel"] = () => [200, { cancelled: true }];

  button(r.root, "Listen").click();
  await r.settle();

  assert.deepEqual(r.sent("POST", "/api/recon/scans")[0].body, { engine: "radio", board: "COM7", mode: "wifi" });
  assert.equal(live(r), "Listening started.");
  assert.deepEqual(shownTabs(r).map(tab => [tab.textContent, tab.getAttribute("aria-selected")]),
    [["Sightings", "true"], ["Output", "false"]], "what is heard is shown first");
  assert.ok(says(r, "Listening. 1 sighting so far."));
  assert.deepEqual(listed(r)[0].children.slice(1).map(part => part.textContent),
    ["ESP32 Marauder v1.20.0 on COM7", "Listening."], "the list names the board where a scan has targets");
  assert.deepEqual(tables(r), ["Access points"]);
  assert.ok(says(r, "1 access point"));
  assert.deepEqual(rowsOf(r, "Access points"), [["02:00:00:aa:bb:01", "<img src=x onerror=alert(1)>", "6",
    "-48 dBm (best -40)", HEARD]]);
  assert.deepEqual(tagged(r.root, "img"), [], "a network name never becomes an element");
  assert.equal(button(r.root, "Cancel scan"), undefined);

  button(r.root, "Stop listening").click();
  await r.settle();
  assert.equal(r.sent("POST", "/api/recon/scans/" + ID + "/cancel").length, 1);
  await r.runTimers();

  assert.equal(live(r), "Listening stopped: 3 sightings.");
  assert.ok(says(r, "Done. 3 sightings."));
  assert.deepEqual(tables(r), ["Access points", "Stations", "Probe requests"]);
  assert.ok(says(r, "1 access point") && says(r, "1 station") && says(r, "1 probe request"));
  assert.deepEqual(rowsOf(r, "Stations"), [["02:00:00:cc:dd:02", "02:00:00:aa:bb:01", HEARD]]);
  assert.deepEqual(rowsOf(r, "Probe requests"), [["02:00:00:cc:dd:03", "HomeNet", "1", "-71 dBm", HEARD]]);
  assert.equal(button(r.root, "Stop listening"), undefined);
  assert.deepEqual(r.pending, [], "nothing is polled once the survey and its output have ended");

  button(r.root, "Output").click();
  assert.equal(byId(r.root, "recon-panel").textContent, "scanall\nstopscan\n");
});

test("a length is sent as a number, and one that is no whole number is refused in the page", async () => {
  const r = await onBoard();
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary({ ...SURVEY,
    label: "Bluetooth survey", command: "sniffbt" }) }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, survey([])];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  const seconds = byId(r.root, "recon-radio-seconds");

  for (const wrong of ["ten", "1.5", "-5", "123456", "6e1"]) {
    await r.type("recon-radio-seconds", wrong);
    assert.deepEqual(r.pending, [], "nothing is asked about a length that cannot be sent");
    button(r.root, "Listen").click();
    await r.settle();
    assert.equal(byId(r.root, "recon-error").textContent,
      "Type a whole number of seconds. Leave it empty to go on until you stop it.");
    assert.equal(seconds.getAttribute("aria-invalid"), "true");
    assert.equal(r.doc.activeElement, seconds);
  }
  assert.equal(r.sent("POST", "/api/recon/scans").length, 0);

  await r.type("recon-radio-seconds", " 60 ");
  assert.equal(seconds.getAttribute("aria-invalid"), null, "typing clears the mark");
  await r.choose("recon-radio-mode", "bluetooth");
  button(r.root, "Listen").click();
  await r.settle();
  assert.deepEqual(r.sent("POST", "/api/recon/scans")[0].body,
    { engine: "radio", board: "COM7", mode: "bluetooth", seconds: 60 });
  assert.ok(says(r, "Nothing heard yet."));
});

test("the page asks what a survey would do, and a Bluetooth one says what the board sends", async () => {
  const r = rig({ boards: [BOARD] });
  r.server.routes["POST /api/recon/check"] = call => [200, { level: "routine", reasons: [],
    notes: call.body.mode === "bluetooth" ? [BLUETOOTH_NOTE] : [] }];
  await r.open();
  await r.choose("recon-engine", "radio:COM7");
  await r.runTimers();
  assert.deepEqual(r.sent("POST", "/api/recon/check").map(call => call.body),
    [{ engine: "radio", board: "COM7", mode: "wifi" }], "a board is checked without targets");
  assert.equal(byId(r.root, "recon-check").textContent, "");

  await r.choose("recon-radio-mode", "bluetooth");
  await r.runTimers();
  assert.deepEqual(r.sent("POST", "/api/recon/check")[1].body,
    { engine: "radio", board: "COM7", mode: "bluetooth" }, "choosing a mode asks again");
  assert.equal(byId(r.root, "recon-check").textContent, BLUETOOTH_NOTE);

  await r.type("recon-radio-seconds", "30");
  await r.runTimers();
  assert.deepEqual(r.sent("POST", "/api/recon/check")[2].body,
    { engine: "radio", board: "COM7", mode: "bluetooth", seconds: 30 }, "and so does typing a length");
  assert.equal(byId(r.root, "recon-check").textContent, BLUETOOTH_NOTE);
});

test("a refusal that names the length or the mode is tied to that field", async () => {
  const r = await onBoard();
  r.server.routes["POST /api/recon/scans"] = () => [400, { error: "invalid", field: "seconds",
    message: "The length must be from 5 seconds to a day, or left out to listen until it is stopped." }];
  await r.type("recon-radio-seconds", "3");
  button(r.root, "Listen").click();
  await r.settle();
  assert.match(byId(r.root, "recon-error").textContent, /^The length must be from 5 seconds to a day/);
  assert.equal(byId(r.root, "recon-radio-seconds").getAttribute("aria-invalid"), "true");

  r.server.routes["POST /api/recon/scans"] = () => [400, { error: "invalid", field: "mode",
    message: "The mode must be wifi or bluetooth." }];
  button(r.root, "Listen").click();
  await r.settle();
  assert.equal(byId(r.root, "recon-radio-mode").getAttribute("aria-invalid"), "true");
  assert.equal(byId(r.root, "recon-radio-seconds").getAttribute("aria-invalid"), null);
});

test("a board that is busy is said so at the engine and stays in the list", async () => {
  const r = await onBoard();
  r.server.routes["POST /api/recon/scans"] = () => [409, { error: "board",
    message: "The board on COM7 already has a Recon job. Wait for it or stop it." }];
  button(r.root, "Listen").click();
  await r.settle();
  const engine = byId(r.root, "recon-engine");
  assert.equal(byId(r.root, "recon-error").textContent,
    "The board on COM7 already has a Recon job. Wait for it or stop it.");
  assert.deepEqual([engine.value, engine.getAttribute("aria-invalid")], ["radio:COM7", "true"]);
  assert.equal(r.sent("GET", "/api/recon/engines").length, 2, "the boards are read again");
  assert.deepEqual(shown(r, ...FORM), [false, false, true, true]);
});

test("a board that has gone is said so, leaves the list, and the form goes back to a scan", async () => {
  const r = await onBoard();
  r.server.routes["POST /api/recon/scans"] = () => [409, { error: "board",
    message: "No board that runs Marauder is connected on COM7." }];
  r.server.boards = [];
  button(r.root, "Listen").click();
  await r.settle();
  const engine = byId(r.root, "recon-engine");
  assert.equal(byId(r.root, "recon-error").textContent, "No board that runs Marauder is connected on COM7.");
  assert.deepEqual(engine.children.map(option => option.value), ["builtin"]);
  assert.deepEqual([engine.value, engine.getAttribute("aria-invalid")], ["builtin", null]);
  assert.deepEqual(shown(r, ...FORM), [true, true, false, false]);
  assert.equal(byId(r.root, "recon-scan").textContent, "Scan");
});

test("the engines are asked each time the view is shown, and a choice that is still there is kept", async () => {
  const r = rig();
  await r.open();
  const values = () => byId(r.root, "recon-engine").children.map(option => option.value);
  assert.deepEqual(values(), ["builtin"]);

  r.server.visible = false;
  r.panel.syncVisibility();
  r.server.boards = [BOARD];                     // connected in another view
  r.server.visible = true;
  await r.open();
  assert.deepEqual(values(), ["builtin", "radio:COM7"]);
  assert.equal(byId(r.root, "recon-engine").value, "builtin");
  assert.equal(r.sent("GET", "/api/recon/engines").length, 2);
  assert.equal(r.sent("GET", "/api/recon/profiles").length, 1, "the profiles do not change");

  await r.choose("recon-engine", "radio:COM7");
  await r.choose("recon-radio-mode", "bluetooth");
  r.server.visible = false;
  r.panel.syncVisibility();
  r.server.visible = true;
  await r.open();
  assert.equal(byId(r.root, "recon-engine").value, "radio:COM7");
  assert.equal(byId(r.root, "recon-radio-mode").value, "bluetooth");
  assert.deepEqual(shown(r, ...FORM), [false, false, true, true]);

  r.server.routes["GET /api/recon/engines"] = () => [500, { error: "internal", message: "It broke." }];
  r.server.visible = false;
  r.panel.syncVisibility();
  r.server.visible = true;
  await r.open();
  assert.deepEqual(values(), ["builtin", "radio:COM7"], "an answer that failed changes nothing");
  assert.equal(byId(r.root, "recon-error").textContent, "");
});

// ── a kept survey ─────────────────────────────────────────────────────────────

test("a survey has two tabs, no Nmap XML to export, and is deleted as a survey", async () => {
  const r = await kept(survey([AP], { id: OLD, state: "done" }));
  r.server.routes["DELETE /api/recon/scans/" + OLD] = () => [204, null];

  const tabs = shownTabs(r);
  assert.deepEqual(tabs.map(tab => [tab.textContent, tab.getAttribute("aria-selected"), tab.getAttribute("tabindex")]),
    [["Sightings", "true", "0"], ["Output", "false", "-1"]]);
  assert.equal(byId(r.root, "recon-panel").getAttribute("aria-labelledby"), "recon-tab-sightings");
  assert.equal(byId(r.root, "recon-filter").shown, false, "the host filter belongs to hosts");
  tabs[0].fire("keydown", { key: "ArrowRight" });
  assert.equal(r.doc.activeElement, tabs[1]);
  tabs[1].fire("keydown", { key: "ArrowRight" });
  assert.equal(r.doc.activeElement, tabs[0], "the arrows go round the two tabs it has");
  tabs[0].fire("keydown", { key: "ArrowLeft" });
  assert.equal(r.doc.activeElement, tabs[1]);
  tabs[0].click();

  assert.ok(says(r, "ESP32 Marauder v1.20.0 on COM7 · scanall"));
  assert.deepEqual(tagged(r.root, "a").map(link => [link.textContent, link.href]), [
    ["JSON", "/api/recon/scans/" + OLD + "/export?format=json"],
    ["CSV", "/api/recon/scans/" + OLD + "/export?format=csv"]]);

  assert.equal(button(r.root, "Delete scan"), undefined);
  button(r.root, "Delete survey").click();
  const box = all(r.root, node => node.getAttribute("role") === "alertdialog")[0];
  assert.deepEqual(box.children.map(part => part.textContent).slice(0, 2), ["Delete this survey?",
    "Wi-Fi survey ESP32 Marauder v1.20.0 on COM7" +
    "Its sightings, output and files are removed from this computer."]);
  button(box, "Delete survey").click();
  await r.settle();
  assert.equal(r.sent("DELETE", "/api/recon/scans/" + OLD).length, 1);
  assert.equal(live(r), "Survey deleted.");
});

test("a scan of hosts keeps its Nmap XML only where Nmap wrote one", async () => {
  for (const [engine, kinds] of [["nmap", ["XML", "JSON", "CSV"]], ["import", ["XML", "JSON", "CSV"]],
    ["builtin", ["JSON", "CSV"]]]) {
    const r = rig({ scans: [summary({ id: OLD, state: "done", engine })] });
    r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD,
      state: "done", engine }), hosts: [host("10.0.0.5")] }, progress: null }];
    r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
    await r.open();
    listed(r)[0].click();
    await r.settle();
    assert.deepEqual(tagged(r.root, "a").map(link => link.textContent), kinds, engine);
    assert.ok(button(r.root, "Delete scan"), engine);
  }
});

test("a survey that heard nothing, was full, or cannot be read says so", async () => {
  let r = await kept(survey([], { id: OLD, state: "done" }));
  assert.equal(byId(r.root, "recon-panel").textContent, "This survey heard nothing.");
  assert.ok(says(r, "Done. 0 sightings."));

  const full = "The survey is full. It keeps 5,000 sightings, and 12 rows that would have been " +
    "new ones were not kept.";
  r = await kept(survey([AP], { id: OLD, state: "done",
    warnings: ["The board did not say that it stopped.", full] }, { sightings_not_kept: 12 }));
  assert.ok(says(r, "The board did not say that it stopped.") && says(r, full));
  assert.equal(says(r, recon.notKeptLine(12)), false, "an ended survey says it once, in its own warning");

  r = await kept(survey([AP], { id: OLD, state: "running" }, { sightings_not_kept: 12 }),
    { state: "running" });
  assert.ok(says(r, recon.notKeptLine(12)), "a survey that is full while it runs says so");

  r = await kept(survey([], { id: OLD, state: "done" }, { sightings_unreadable: true }));
  assert.ok(says(r, "This survey's saved sightings could not be read."));
  assert.equal(says(r, recon.notKeptLine(0)), false);
});

test("each kind of sighting has a table of its own, with the columns that kind has", async () => {
  const r = await kept(survey([
    seen("ble_report", { address: "", name: "Tracker", rssi: -60, rssi_best: -60 }),
    seen("ble_device", { address: "02:00:00:ee:ff:09", name: "Watch", rssi: -66, rssi_best: -61 }),
    PROBE, STATION, AP,
    seen("ap", { address: "02:00:00:aa:bb:09", name: "Louder", channel: 11, rssi: -30, rssi_best: -30 }),
  ], { id: OLD, state: "done" }));

  assert.deepEqual(tables(r), ["Access points", "Stations", "Probe requests", "Bluetooth devices",
    "Bluetooth reports"]);
  assert.deepEqual(["2 access points", "1 station", "1 probe request", "1 Bluetooth device",
    "1 Bluetooth report"].map(count => says(r, count)), [true, true, true, true, true]);
  assert.deepEqual(headsOf(r, "Access points"), ["Address", "Network name", "Channel", "Signal", "Heard"]);
  assert.deepEqual(headsOf(r, "Stations"), ["Address", "Seen with", "Heard"]);
  assert.deepEqual(headsOf(r, "Probe requests"), ["Address", "Asked for", "Channel", "Signal", "Heard"]);
  assert.deepEqual(headsOf(r, "Bluetooth devices"), ["Address", "Name", "Signal", "Heard"]);
  assert.deepEqual(headsOf(r, "Bluetooth reports"), ["Label", "Signal", "Heard"]);
  assert.deepEqual(tagged(region(r, "Access points"), "th").map(head => head.className),
    ["", "", "num", "num", ""], "a column of numbers has its heading on the same side");
  assert.deepEqual(rowsOf(r, "Access points").map(row => row[1]), ["Louder", "<img src=x onerror=alert(1)>"],
    "the strongest first");
  assert.deepEqual(rowsOf(r, "Bluetooth devices"), [["02:00:00:ee:ff:09", "Watch", "-66 dBm (best -61)", HEARD]]);
  assert.deepEqual(rowsOf(r, "Bluetooth reports"), [["Tracker", "-60 dBm", HEARD]]);
  assert.ok(says(r, recon.REPORT_NOTE), "what a report is, is said under its table");
  assert.equal(all(r.root, node => node.textContent === recon.REPORT_NOTE).length, 1);
});

test("a survey with no Bluetooth report says nothing about reports", async () => {
  const r = await kept(survey([AP], { id: OLD, state: "done" }));
  assert.equal(says(r, recon.REPORT_NOTE), false);
});

test("a sighting heard more than once shows its first and its last time", async () => {
  const later = "2026-11-12T14:20:00+00:00";
  const r = await kept(survey([{ ...AP, last_seen: later }], { id: OLD, state: "done" }));
  assert.equal(rowsOf(r, "Access points")[0][4], recon.localTime(FIRST) + " to " + recon.localTime(later));
});

test("a name that is not there is said in words, and a long one stays in a cell that wraps", async () => {
  const long = "n".repeat(256);
  const r = await kept(survey([seen("ap", { address: "02:00:00:00:00:01", rssi: -40, rssi_best: -40 }),
    seen("probe", { address: "02:00:00:00:00:02" }),
    seen("ble_device", { address: "02:00:00:00:00:03" }),
    seen("ble_report", { address: "", name: long, rssi: -70, rssi_best: -70 })], { id: OLD, state: "done" }));
  const nameCell = label => tagged(region(r, label), "tr")[1].children[label === "Bluetooth reports" ? 0 : 1];
  assert.deepEqual([nameCell("Access points").textContent, nameCell("Access points").className], ["(hidden)", "dim"]);
  assert.deepEqual([nameCell("Probe requests").textContent, nameCell("Probe requests").className],
    ["(any network)", "dim"]);
  assert.equal(nameCell("Bluetooth devices").textContent, "", "a device with no name is given none");
  assert.equal(nameCell("Bluetooth reports").textContent, long);
  assert.equal(nameCell("Bluetooth reports").children[0].className, "recon-air");
});

test("a table that is drawn again keeps its place", async () => {
  const r = await onBoard();
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary(SURVEY) }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, survey([AP, PROBE])];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  button(r.root, "Listen").click();
  await r.settle();

  const before = region(r, "Probe requests");
  before.scrollLeft = 240;
  before.scrollTop = 12;
  await r.runTimers();
  const after = region(r, "Probe requests");
  assert.notEqual(after, before, "the poll drew the table again");
  assert.deepEqual([after.scrollLeft, after.scrollTop], [240, 12]);
  assert.deepEqual([region(r, "Access points").scrollLeft, region(r, "Access points").scrollTop], [0, 0],
    "the table beside it is left where it was");

  button(r.root, "Output").click();
  button(r.root, "Sightings").click();
  assert.deepEqual([region(r, "Probe requests").scrollLeft, region(r, "Probe requests").scrollTop], [0, 0],
    "a table that was not on the page starts at its first column");
});

test("a survey is left out of the scans to compare with", async () => {
  const r = rig({ scans: [summary({ id: ID, state: "done" }),
    summary({ id: OLD, state: "done", ...SURVEY }), summary({ id: THIRD, state: "done" })] });
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, { scan: { ...summary({ state: "done" }),
    hosts: [host("10.0.0.5")] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  listed(r)[0].click();
  await r.settle();
  button(r.root, "Compare").click();
  assert.deepEqual(byId(r.root, "recon-compare-with").children.map(option => option.value), [THIRD]);
});

// ── the inventory ─────────────────────────────────────────────────────────────

const INVENTORY = {
  hosts: [
    { key: "10.0.0.5", host: host("10.0.0.5", { hostnames: [{ name: "nas.lan", type: "PTR" }],
      addresses: [{ addr: "10.0.0.5", type: "ipv4", vendor: "" },
        { addr: "AA:BB:CC:00:11:22", type: "mac", vendor: "Acme" }], ports: [port(22)] }),
    scans: [ID, OLD], first_seen: "2026-11-12T13:00:00+00:00", last_seen: "2026-11-12T14:00:00+00:00",
    macs: ["aa:bb:cc:00:11:22"] },
    { key: "10.0.0.9", host: host("10.0.0.9", { status: "down" }), scans: [OLD],
      first_seen: "2026-11-12T13:00:00+00:00", last_seen: "2026-11-12T13:00:00+00:00", macs: [] }],
  sightings: [
    { sighting: seen("ble_report", { address: "", name: "<b>Tracker</b>", rssi: -70, rssi_best: -70 }), scans: [THIRD] },
    { sighting: seen("station", { address: "aa:bb:cc:00:11:22", ap: "02:00:00:aa:bb:07" }), scans: [THIRD] },
    { sighting: seen("ap", { address: "02:00:00:aa:bb:07", name: "Other", channel: 1, rssi: -80, rssi_best: -80 }),
      scans: [THIRD] },
    { sighting: seen("ap", { address: "aa:bb:cc:00:11:22", name: "HomeNet", channel: 11, rssi: -52,
      rssi_best: -50, rows: 9 }), scans: [THIRD, OLD] }],
  links: [{ host: "10.0.0.5", kind: "ap", address: "aa:bb:cc:00:11:22", by: "mac" },
    { host: "10.0.0.5", kind: "station", address: "aa:bb:cc:00:11:22", by: "mac" }],
  unreadable: [],
};

function inventoryRig(answer, scans = [summary({ id: OLD, state: "done" })]) {
  const r = rig({ scans });
  r.server.routes["GET /api/recon/inventory"] = () => answer;
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD, state: "done" }),
    hosts: [host("10.0.0.5")] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  return r;
}

async function inventory(answer) {
  const r = inventoryRig([200, answer]);
  await r.open();
  byId(r.root, "recon-inventory").click();
  await r.settle();
  return r;
}

test("the inventory gathers every host and sighting, and marks each link as inferred", async () => {
  const r = inventoryRig([200, INVENTORY]);
  await r.open();
  const press = byId(r.root, "recon-inventory");
  assert.equal(press.getAttribute("aria-pressed"), "false");

  press.click();
  assert.equal(press.getAttribute("aria-pressed"), "true");
  assert.equal(byId(r.root, "recon-panel").textContent, "Loading…");
  await r.settle();

  assert.equal(r.sent("GET", "/api/recon/inventory").length, 1);
  assert.deepEqual(shownTabs(r), [], "the inventory is no scan and has no tabs");
  assert.equal(byId(r.root, "recon-filter").shown, false);
  assert.equal(byId(r.root, "recon-panel").getAttribute("aria-labelledby"), null);
  assert.ok(says(r, "Inventory"));
  assert.deepEqual(tables(r), ["Hosts in the inventory", "Access points in the inventory",
    "Stations in the inventory", "Bluetooth reports in the inventory"]);
  assert.deepEqual(["2 hosts", "2 access points", "1 station", "1 Bluetooth report"].map(count => says(r, count)),
    [true, true, true, true]);

  assert.deepEqual(headsOf(r, "Hosts in the inventory"),
    ["Address", "Name", "Hardware", "Open ports", "Scans", "Last scanned"]);
  assert.deepEqual(rowsOf(r, "Hosts in the inventory"), [
    ["10.0.0.5", "nas.lan", "AA:BB:CC:00:11:22 Acme", "1", "2", recon.localTime("2026-11-12T14:00:00+00:00")],
    ["Seen over the air (inferred): Access point aa:bb:cc:00:11:22 (HomeNet), Station aa:bb:cc:00:11:22"],
    ["10.0.0.9", "", "", "down", "1", recon.localTime("2026-11-12T13:00:00+00:00")]]);
  const under = tagged(region(r, "Hosts in the inventory"), "tr")[2].children[0];
  assert.equal(under.getAttribute("colspan"), "6", "what a host is linked to goes under its row");

  assert.deepEqual(headsOf(r, "Access points in the inventory"),
    ["Address", "Network name", "Channel", "Signal", "Surveys", "Last heard", "Host (inferred)"]);
  assert.deepEqual(rowsOf(r, "Access points in the inventory"), [
    ["aa:bb:cc:00:11:22", "HomeNet", "11", "-52 dBm (best -50)", "2", HEARD, "10.0.0.5"],
    ["02:00:00:aa:bb:07", "Other", "1", "-80 dBm", "1", HEARD, ""]]);
  assert.deepEqual(rowsOf(r, "Stations in the inventory"),
    [["aa:bb:cc:00:11:22", "02:00:00:aa:bb:07", "1", HEARD, "10.0.0.5"]]);
  assert.deepEqual(headsOf(r, "Bluetooth reports in the inventory"), ["Label", "Signal", "Surveys", "Last heard"],
    "a table with nothing linked has no column for a host");
  assert.deepEqual(rowsOf(r, "Bluetooth reports in the inventory"), [["<b>Tracker</b>", "-70 dBm", "1", HEARD]]);
  assert.deepEqual(tagged(r.root, "b"), [], "a name from the air never becomes an element");
  assert.ok(says(r, recon.LINK_NOTE));
  assert.match(recon.LINK_NOTE, /That is an inference/);
  assert.deepEqual(r.pending, [], "the inventory is read once and not polled");
});

test("choosing a scan leaves the inventory, and choosing the inventory leaves the scan", async () => {
  const r = inventoryRig([200, INVENTORY]);
  await r.open();
  const press = byId(r.root, "recon-inventory");
  press.click();
  await r.settle();

  listed(r)[0].click();
  await r.settle();
  assert.equal(press.getAttribute("aria-pressed"), "false");
  assert.equal(listed(r)[0].getAttribute("aria-pressed"), "true");
  assert.equal(region(r, "Hosts in the inventory"), undefined);
  assert.deepEqual(shownTabs(r).map(tab => tab.textContent), ["Hosts", "Services", "Host", "Output", "Compare"]);

  press.click();
  await r.settle();
  assert.equal(press.getAttribute("aria-pressed"), "true");
  assert.equal(listed(r)[0].getAttribute("aria-pressed"), "false");
  assert.equal(r.panel.state().selected, null);
  assert.ok(region(r, "Hosts in the inventory"));
  assert.deepEqual(shownTabs(r), [], "the tabs of the scan that was chosen are put away");
  assert.equal(byId(r.root, "recon-filter").shown, false);
  assert.equal(r.sent("GET", "/api/recon/inventory").length, 2, "it is read again each time it is opened");
});

test("an inventory with nothing in it, with scans it could not read, or with no links says so", async () => {
  let r = await inventory({ hosts: [], sightings: [], links: [], unreadable: [] });
  assert.equal(byId(r.root, "recon-panel").textContent,
    "Nothing is kept yet. Scans and surveys that have ended are gathered here.");

  r = await inventory({ hosts: [], sightings: [], links: [], unreadable: [THIRD] });
  assert.ok(says(r, "1 scan could not be read and is left out: " + THIRD));

  r = await inventory({ ...INVENTORY, hosts: [INVENTORY.hosts[1]], links: [], unreadable: [THIRD, OLD] });
  assert.ok(says(r, "2 scans could not be read and are left out: " + THIRD + ", " + OLD));
  assert.ok(says(r, "1 host") && says(r, "2 access points"));
  assert.equal(says(r, recon.LINK_NOTE), false, "nothing is said of links where there are none");
  assert.deepEqual(headsOf(r, "Access points in the inventory"),
    ["Address", "Network name", "Channel", "Signal", "Surveys", "Last heard"]);
  assert.deepEqual(rowsOf(r, "Hosts in the inventory").map(row => row.length), [6], "and no host has a row under it");

  r = await inventory({ ...INVENTORY, sightings: [INVENTORY.sightings[0]], links: [] });
  assert.deepEqual(tables(r), ["Hosts in the inventory", "Bluetooth reports in the inventory"]);
  assert.ok(says(r, "2 hosts") && says(r, "1 Bluetooth report") && says(r, recon.REPORT_NOTE));

  r = await inventory({ ...INVENTORY, hosts: [], links: [] });
  assert.deepEqual(tables(r), ["Access points in the inventory", "Stations in the inventory",
    "Bluetooth reports in the inventory"], "with no host there is no table of hosts");
});

test("an inventory that cannot be fetched or read becomes a sentence", async () => {
  for (const [answer, sentence] of [
    [[500, { error: "internal", message: "The inventory could not be built." }], "The inventory could not be built."],
    [[200, { hosts: "none" }], recon.UNREADABLE],
    ["offline", recon.NO_ANSWER],
  ]) {
    const r = inventoryRig(answer);
    if (answer === "offline") r.server.routes["GET /api/recon/inventory"] = "offline";
    await r.open();
    byId(r.root, "recon-inventory").click();
    await r.settle();
    assert.equal(byId(r.root, "recon-panel").textContent, sentence);
    assert.equal(byId(r.root, "recon-inventory").getAttribute("aria-pressed"), "true");
  }
});

test("the inventory is read again when the view comes back, and nothing is polled behind it", async () => {
  const r = inventoryRig([200, INVENTORY], [summary({ id: OLD, state: "running" })]);
  r.server.routes["GET /api/recon/scans/" + OLD] = () => [200, { scan: { ...summary({ id: OLD }),
    hosts: [] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + OLD + "/output"] = () => [200, { text: "", next: 0, done: false }];
  await r.open();
  listed(r)[0].click();
  await r.settle();
  assert.equal(r.pending.filter(timer => timer.ms >= 1000).length, 2, "the running scan is polled");

  byId(r.root, "recon-inventory").click();
  await r.settle();
  assert.deepEqual(r.pending, [], "opening the inventory stops the polling of the scan behind it");

  r.server.visible = false;
  r.panel.syncVisibility();
  r.server.visible = true;
  await r.open();
  assert.equal(r.sent("GET", "/api/recon/inventory").length, 2);
  assert.ok(region(r, "Hosts in the inventory"));
  assert.deepEqual(r.pending, []);
});

test("a scan that starts, or a file that is imported, takes the place of the inventory", async () => {
  const r = inventoryRig([200, INVENTORY]);
  r.server.routes["POST /api/recon/scans"] = () => [202, { scan: summary() }];
  r.server.routes["GET /api/recon/scans/" + ID] = () => [200, { scan: { ...summary(), hosts: [] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + ID + "/output"] = () => [200, { text: "", next: 0, done: false }];
  r.server.routes["POST /api/recon/import"] = () => [201, { scan: summary({ id: THIRD, engine: "import",
    state: "done", label: "lab.xml" }) }];
  r.server.routes["GET /api/recon/scans/" + THIRD] = () => [200, { scan: { ...summary({ id: THIRD,
    engine: "import", state: "done", label: "lab.xml" }), hosts: [host("10.0.0.7")] }, progress: null }];
  r.server.routes["GET /api/recon/scans/" + THIRD + "/output"] = () => [200, { text: "", next: 0, done: true }];
  await r.open();
  const press = byId(r.root, "recon-inventory");

  press.click();
  await r.settle();
  await r.type("recon-targets", "10.0.0.5");
  button(r.root, "Scan").click();
  await r.settle();
  assert.equal(press.getAttribute("aria-pressed"), "false");
  assert.equal(region(r, "Hosts in the inventory"), undefined);
  assert.ok(button(r.root, "Cancel scan"));

  press.click();
  await r.settle();
  const file = byId(r.root, "recon-import-file");
  file.files = [{ name: "lab.xml" }];
  file.fire("change");
  await r.settle();
  assert.equal(press.getAttribute("aria-pressed"), "false");
  assert.equal(r.panel.state().selected, THIRD);
  assert.deepEqual(rowsOf(r, "Hosts").map(row => row[0]), ["10.0.0.7"]);
});

test("an inventory answer that comes after a scan was chosen is dropped", async () => {
  const r = inventoryRig([200, INVENTORY]);
  await r.open();
  byId(r.root, "recon-inventory").click();           // asked, not yet answered
  listed(r)[0].click();
  await r.settle();
  assert.equal(byId(r.root, "recon-inventory").getAttribute("aria-pressed"), "false");
  assert.equal(region(r, "Hosts in the inventory"), undefined);
  assert.deepEqual(rowsOf(r, "Hosts").map(row => row[0]), ["10.0.0.5"]);
});
