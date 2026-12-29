"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {laneOf, asks, createReads, createGate} = require("../../src/ui/web/workspace/kit/tickets.js");

function command(id, classes, extra = {}) {
  const standalone = classes.length === 1 && ["READ", "STOP"].includes(classes[0]);
  return {id, label: id + " label", dangerClass: classes,
    confirmation: standalone ? "none" : "required", outputs: [], ...extra};
}
const read = command("sample.read", ["READ"]);
const write = command("sample.write", ["WRITES"]);
const other = command("sample.other", ["TX"]);
const line = command("console.line", ["READ"], {outputs: [{type: "serial-line", redact: []}]});
const stop = command("sample.stop", ["STOP"]);

test("one function decides the lane, and keeps today's rule for reads that reach a board", () => {
  assert.equal(laneOf(read), "read");
  assert.equal(laneOf(stop), "stop");
  assert.equal(laneOf({...read, id: "stop-all"}), "stop");
  assert.equal(laneOf(write), "act");
  assert.equal(laneOf(command("sample.both", ["WRITES", "ERASES"])), "act");
  assert.equal(laneOf(line), "act");
});

test("a command that only sends asks unless the app says warnings are off", () => {
  const send = command("sample.send", ["TX"], {qualifiers: ["lab-only"]});
  const stored = command("sample.stored", ["TX", "WRITES"]);
  for (const capabilities of [undefined, {}, {asking: true}]) {
    for (const item of [send, stored, write]) assert.equal(asks(item, capabilities), true);
    for (const item of [read, stop]) assert.equal(asks(item, capabilities), false);
  }
  const off = {asking: false};
  for (const item of [send, stored, read, stop]) assert.equal(asks(item, off), false);
  for (const classes of [["WRITES"], ["ERASES"], ["SHARES"], ["ADMIN"], ["TX", "ERASES"]]) {
    assert.equal(asks(command("sample.kept", classes), off), true, classes.join());
  }
  for (const id of ["scanners.admit", "scanners.light", "scanners.make"]) {
    assert.equal(asks(command(id, ["TX", "WRITES"]), off), true, id);
  }
});

test("rule 1: a read never touches the gate and is dropped only by its own replacements", () => {
  const reads = createReads();
  const gate = createGate();
  const act = gate.begin(write, "a");
  const first = reads.take("a", "sample.read");
  const sibling = reads.take("b", "sample.read");
  const another = reads.take("a", "sample.count");
  assert.equal(act.current(), true);
  assert.equal(gate.open(), act);
  const newer = reads.take("a", "sample.read");
  assert.deepEqual([first, sibling, another, newer].map(reads.current), [false, true, true, true]);
  reads.retire("b");
  assert.deepEqual([sibling, another, newer].map(reads.current), [false, true, true]);
  gate.advance("stop");
  assert.deepEqual([another, newer].map(reads.current), [true, true]);
  reads.retireAll();
  assert.deepEqual([another, newer].map(reads.current), [false, false]);
  assert.throws(() => reads.take("", "sample.read"), TypeError);
  assert.throws(() => reads.take("a"), TypeError);
});

test("rule 2: advance ends the act that is asking or reviewing, and nothing committed", () => {
  const ended = [];
  const gate = createGate({ended: (act, why) => ended.push([act.label, why])});
  const asking = gate.begin(write, "a");
  gate.advance("edit");
  assert.equal(asking.current(), false);
  assert.equal(asking.ended, "edit");
  assert.throws(() => asking.reviewing(), /ended/);
  asking.settle({state: "refused"});

  const reviewing = gate.begin(write, "a");
  reviewing.reviewing();
  gate.advance("document");
  assert.equal(reviewing.current(), false);
  assert.throws(() => reviewing.commit(), /ended/);
  reviewing.settle({state: "refused"});

  const committed = gate.begin(write, "a");
  committed.reviewing();
  committed.commit();
  gate.advance("stop");
  assert.equal(committed.ended, null);
  assert.equal(committed.phase, "committed");
  assert.deepEqual(ended, [["sample.write label", "edit"], ["sample.write label", "document"]]);
  assert.throws(() => gate.advance("pressed"), TypeError);
});

test("rule 3: an act with no review is committed when sent, and its start ends an open review", () => {
  const gate = createGate();
  const reviewed = gate.begin(write, "a");
  reviewed.reviewing();
  const quick = gate.begin(line, "b");
  assert.equal(reviewed.ended, "act");
  assert.equal(quick.phase, "asking");
  assert.throws(() => quick.reviewing(), /no review/);
  quick.commit();
  assert.equal(gate.open(), null);
  gate.advance("edit");
  assert.equal(quick.ended, null);
});

const waiting = {refused: "Still waiting for sample.write label. Reload the page if no result comes."};

test("rule 4: one reviewed act at a time from begin to settle, refused at once and never queued", () => {
  const gate = createGate();
  const first = gate.begin(write, "a");
  assert.deepEqual(gate.begin(other, "b"), waiting);
  first.reviewing();
  assert.throws(() => first.reviewing(), /reviewing to reviewing/);
  first.commit();
  assert.deepEqual(gate.begin(write, "b"), waiting);
  const quick = gate.begin(line, "b");
  assert.equal(quick.current(), true);
  first.settle({state: "done"});
  const next = gate.begin(other, "b");
  assert.equal(next.current(), true);
  gate.advance("edit");
  // An ended review no longer holds the page.
  assert.equal(gate.begin(write, "a").current(), true);
  assert.throws(() => gate.begin(read, "a"), TypeError);
  assert.throws(() => gate.begin(stop, "a"), TypeError);
});

test("rule 5: nothing in the gate refuses or holds a stop", () => {
  const gate = createGate();
  const committed = gate.begin(write, "a");
  committed.reviewing();
  committed.commit();
  const sent = gate.begin(line, "b");
  sent.commit();
  assert.equal(laneOf(stop), "stop");
  gate.advance("stop");
  assert.deepEqual([committed.ended, sent.ended], [null, null]);
  const reviewing = createGate();
  const act = reviewing.begin(write, "a");
  reviewing.advance("stop");
  assert.equal(act.ended, "stop");
});

test("rule 6: from committed on, the outcome is kept whatever advanced", () => {
  const gate = createGate();
  const act = gate.begin(write, "a");
  act.reviewing();
  act.commit();
  for (const why of ["edit", "stop", "document", "act", "closed"]) gate.advance(why);
  const unknown = {state: "unknown"};
  act.settle(unknown);
  assert.equal(act.phase, "settled");
  assert.equal(act.outcome, unknown);
  assert.equal(act.ended, null);
  assert.throws(() => act.settle(unknown), /settled to settled/);
});

test("every phase transition, legal and illegal", () => {
  const phases = ["asking", "reviewing", "committed", "settled"];
  const legal = {
    reviewed: {asking: ["reviewing", "settled"], reviewing: ["committed", "settled"],
      committed: ["settled"], settled: []},
    unreviewed: {asking: ["committed", "settled"], reviewing: [], committed: ["settled"], settled: []}
  };
  const steps = {reviewing: act => act.reviewing(), committed: act => act.commit(),
    settled: act => act.settle({state: "done"})};
  const paths = {asking: [], reviewing: ["reviewing"], committed: ["reviewing", "committed"],
    settled: ["settled"]};
  for (const [kind, table] of Object.entries(legal)) {
    const subject = kind === "reviewed" ? write : line;
    for (const from of phases) {
      const path = kind === "unreviewed" && from === "committed" ? ["committed"] : paths[from];
      if (kind === "unreviewed" && from === "reviewing") continue;
      for (const to of phases.slice(1)) {
        const act = createGate().begin(subject, "a");
        for (const step of path) steps[step](act);
        assert.equal(act.phase, from);
        if (table[from].includes(to)) {
          steps[to](act);
          assert.equal(act.phase, to, kind + " " + from + " -> " + to);
        } else {
          assert.throws(() => steps[to](act), Error, kind + " " + from + " -> " + to);
          assert.equal(act.phase, from);
        }
      }
    }
  }
});
