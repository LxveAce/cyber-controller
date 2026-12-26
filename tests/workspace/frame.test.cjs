"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { lamp, safetyLines, current, receipt, stopLog } =
  require("../../src/ui/web/workspace/kit/frame.js");

const clear = { armed: false, sure: true };
const reply = (status, body) => ({ status, json: async () => body });
const devices = [{ port: "demo-a" }, { port: "demo-b" }];
const owed = { port: "demo-a", owed_id: 7, state: "owed", firmware: "demo" };

test("only running work and connections lost while running or armed reach the safety line", () => {
  const running = {port: "demo", what: ["one", "two"]};
  const lost = {why: "ended_running", words: "Lost while running."};
  const armed = {why: "ended_armed", words: "Lost while armed."};
  const missing = {why: "not_read", words: "No reading."};
  const words = "demo · No stop observed for one, two";
  for (const [state, expected] of [
    [null, []], [clear, []], [{armed_rules: ["rule"], not_known: [missing]}, []],
    [{not_known: [armed]}, [armed.words]],
    [{still_running: [running, running], not_known: [missing, lost, armed]},
      [words, words, lost.words, armed.words]],
  ]) {
    assert.deepEqual(safetyLines(state), expected);
    for (const reason of expected) assert.ok(lamp(state).reasons.includes(reason));
  }
  assert.deepEqual(lamp({not_known: [missing, lost]}),
    {label: "NOT SURE", reasons: [missing.words, lost.words]});
});

test("SAFE needs a certain negative reading without contradictory evidence", () => {
  for (const source of [null, {}, { armed: false }, { sure: true, armed: 0 },
    { armed: true, sure: false }, { ...clear, not_known: [{ words: "Lost link" }] },
    { ...clear, still_running: "invalid" }]) {
    assert.equal(lamp(source).label, "NOT SURE");
  }
  assert.equal(lamp(clear).label, "SAFE");
  for (const evidence of [{ armed_rules: ["example"] },
    { armed_boards: [{ port: "demo", state: "armed" }] },
    { still_running: [{ port: "demo", what: ["job"] }] }]) {
    assert.equal(lamp({ ...clear, ...evidence }).label, "ARMED");
  }
  assert.equal(lamp(null, true).label, "ARMED");
  assert.equal(lamp({ armed_boards: [{ state: "waiting" }] }).label, "NOT SURE");
});

test("the feed rejects missing, future and expired evidence", () => {
  const reading = {value: clear, at: 10, good_for: 30};
  assert.equal(lamp(current(reading, 39999)).label, "SAFE");
  for (const time of [9999, 40000]) assert.equal(lamp(current(reading, time)).label, "NOT SURE");
  assert.equal(current(null, 10000), null);
});

test("receipts preserve the server plan, skips, warnings and partial writes", () => {
  const results = [
    { status: "sent", said: "Stopped", firmware_unproven: true, firmware_chosen: true },
    { status: "failed", written: 1, of: 3 },
    { status: "failed", kind: "busy" },
    { status: "failed", kind: "not_connected" },
    { status: "failed" }, { status: "held" }, { status: "already_stopping" },
    { status: "owed" }, { status: "unknown", written: 1 }, { status: "future" },
    { status: "skipped", detail: "Board went away" },
  ].map((r, i) => ({ ...r, port: "board-" + i }));
  const skipped_boards = [{ port: "other", kind: "unsupported", reason: "No stop line" }];
  const { rows } = receipt(200, { results, skipped_boards }, devices);
  assert.deepEqual(rows.map(r => r.outcome), ["Sent", "Partly written", "Busy", "Broken link",
    "Failed", "Held", "Already sending", "Owed", "Unknown", "Unknown", "Skipped", "Skipped"]);
  assert.match(rows[1].details, /1 of 3/);
  assert.match(rows[0].details, /unverified/i);
  assert.match(rows[0].details, /chosen/i);
  assert.match(rows.at(-1).details, /No stop line/);
  assert.ok(rows.every(r => !r.confirmed));
  assert.equal(receipt(409, { skipped: skipped_boards }).rows[0].outcome, "Skipped");
});

test("broken transport and unreadable answers leave every original board unknown", async () => {
  for (const fetch of [() => { throw Error("offline"); }, () => reply(500, {}),
    () => reply(200, null), () => reply(200, { results: [null] })]) {
    const log = stopLog({ fetch, csrf: () => "fixture" });
    await log.press(devices);
    assert.deepEqual(log.presses[0].rows.map(r => [r.port, r.outcome]),
      [["demo-a", "Unknown"], ["demo-b", "Unknown"]]);
    assert.match(log.presses[0].note, /unknown/i);
  }
  assert.match(receipt(403, {}).note, /refused/i);
});

test("STOP ALL says which network scans it asked to stop, boards or none", () => {
  const results = [{ port: "x", status: "sent" }];
  assert.equal(receipt(200, { results, scans_stopped: ["a", "b"] }).scans,
    "2 network scans asked to stop.");
  assert.equal(receipt(503, { error: "No device layer.", scans_stopped: ["a"] }).scans,
    "1 network scan asked to stop.");
  assert.match(receipt(409, { skipped: [], scans_stopped: null }).scans, /not known/);
  assert.equal(receipt(200, { results }).scans, undefined);
});

test("STOP ALL says what else in the app it asked to stop, boards or none", () => {
  const results = [{ port: "x", status: "sent" }];
  const labels = {macro: "the macro being played", drive: "the Drive session",
    listen: "Listen", lora: "LoRa listening"};
  assert.equal(receipt(200, { results, field_stopped: ["drive"], macro_stopped: true }, [], labels).work,
    "Also asked to stop in the app: the macro being played and the Drive session.");
  assert.equal(receipt(503, { error: "No device layer.", field_stopped: ["listen", "lora"] }, [], labels).work,
    "Also asked to stop in the app: Listen and LoRa listening.");
  assert.equal(receipt(409, { skipped: [], field_stopped: null }).work,
    "Not known whether the app's field work was asked to stop.");
  assert.equal(receipt(200, { results }).work, undefined);
});

test("only explicit confirmation counts, never a reply string or a skip", () => {
  const results = [
    { port: "x", status: "sent", said: "Stopped", stop_confirmed: "true" },
    { port: "y", status: "skipped", stop_confirmed: true },
    { port: "z", status: "sent", stop_confirmed: true },
  ];
  assert.deepEqual(receipt(200, { results }).rows.map(row => row.confirmed), [false, false, true]);
});

test("refusal codes survive a non-JSON body and a failed withdrawal stays uncertain", async () => {
  const log = stopLog({ fetch: () => ({ status: 403, json: async () => { throw Error(); } }) });
  await log.press(devices);
  assert.match(log.presses[0].note, /refused/);
  log.updateOwed([owed]);
  await log.withdraw(owed);
  assert.match(log.withdrawal, /unknown/);
  assert.equal(log.latest.get(owed.port).state, "owed");
});

test("presses go straight to STOP ALL and late replies stay with their own press", async () => {
  const requests = [];
  const log = stopLog({
    csrf: () => "fixture",
    fetch: (path, init) => new Promise(resolve => requests.push({ path, init, resolve })),
  });
  assert.equal(requests.length, 0);
  const first = log.press(devices);
  const second = log.press(devices);
  assert.equal(requests.length, 2);
  for (const { path, init } of requests) {
    assert.equal(path, "/api/broadcast/intent");
    assert.equal(init.method, "POST");
    assert.equal(init.credentials, "same-origin");
    assert.equal(init.headers["X-CSRF-Token"], "fixture");
    assert.deepEqual(JSON.parse(init.body), { verb: "stop_all" });
  }
  assert.equal(log.presses[1].rows[0].outcome, "Sending");
  requests[1].resolve(reply(200, { results: [{ port: "demo-a", status: "already_stopping" }] }));
  await second;
  requests[0].resolve(reply(200, { results: [{ port: "demo-a", status: "sent" }] }));
  await first;
  assert.deepEqual(log.presses.map(p => p.rows[0].outcome), ["Already sending", "Sent"]);
});

test("withdrawal is separate, bound to the owed ID and never optimistic", async () => {
  const calls = [];
  let finish;
  const log = stopLog({ csrf: () => "fixture", fetch(path, init) {
    calls.push([path, JSON.parse(init.body)]);
    if (calls.length === 1) return reply(200, {
      results: [{ ...owed, status: "owed" }], owed_stops: [owed],
    });
    return new Promise(resolve => { finish = resolve; });
  } });
  await log.press(devices);
  const pending = log.withdraw(owed);
  await log.withdraw(owed);
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1], ["/api/broadcast/owed/withdraw", { port: "demo-a", owed_id: 7 }]);
  assert.equal(log.presses[0].rows[0].outcome, "Owed");
  assert.equal(log.pending.size, 1);
  finish(reply(200, { stop: { ...owed, state: "withdrawn" } }));
  await pending;
  log.updateOwed([owed]);
  assert.equal(log.presses[0].rows[0].outcome, "Withdrawn");
  assert.equal(log.pending.size, 0);
});

test("older receipts cannot withdraw a newer stop or reverse a terminal outcome", async () => {
  const log = stopLog({ fetch: () => reply(200, {
    results: [{ ...owed, status: "owed" }], owed_stops: [owed],
  }) });
  await log.press(devices);
  log.updateOwed([{ ...owed, owed_id: 8 }]);
  log.updateOwed([{ ...owed, state: "sending" }, owed]);
  assert.equal(log.presses[0].rows[0].outcome, "Sending");
  log.updateOwed([{ ...owed, state: "not_sent", written: 1, of: 2 }]);
  assert.equal(log.presses[0].rows[0].outcome, "Partly written");
  assert.equal(log.latest.get(owed.port).owed_id, 8);
});

test("a withdrawal race shows what the server observed", async () => {
  const log = stopLog({ fetch: () => reply(409, {
    error: "No longer waiting", owed_stops: [{ ...owed, state: "sending" }],
  }) });
  log.updateOwed([owed]);
  await log.withdraw(owed);
  assert.equal(log.latest.get(owed.port).state, "sending");
  assert.match(log.withdrawal, /No longer waiting/);
});

test("a local adapter can return a decoded receipt immediately", async () => {
  const log = stopLog({ fetch: () => ({
    status: 200, json: () => ({ results: [{ ...owed, status: "owed" }], owed_stops: [owed] }),
  }) });
  await log.press(devices);
  assert.equal(log.presses[0].rows[0].outcome, "Owed");
  assert.equal(log.latest.get(owed.port).owed_id, 7);
});
