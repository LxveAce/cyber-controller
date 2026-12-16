"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { create, rawStream, MASK } = require("../../src/ui/web/workspace/kit/run-bar.js");
const contract = require("../../src/ui/web/workspace/kit/run-bar.json");

function fixture(risks = ["WRITES"], extra = {}) {
    const submitted = [], cancelled = [], events = [];
    const context = { objects: ["sample-1"], scope: "Local sample", device: "Simulator", access: "edit" };
    const descriptor = {
        id: "fixture", label: "Update sample", handler: "fixture.update",
        dangerClass: risks, qualifiers: ["lab-only"], consequence: "Replace the sample in memory.",
        fields: [{ id: "name", label: "Name", required: true },
            { id: "mode", label: "Mode", options: ["Short", "Full"] }]
    };
    const adapter = {
        validate: req => req.handler === descriptor.handler && req.context.access === "edit",
        submit: req => submitted.push(req),
        cancel: event => cancelled.push(event)
    };
    const bar = create({ documentId: "samples", revision: 4, descriptor, context, adapter,
        inputs: { name: "Example", mode: "Short" }, onEvent: event => events.push(event), ...extra });
    const reply = (state, data) => bar.update({ documentId: "samples", revision: 4, runId: "A", state, ...data });
    return { bar, context, descriptor, adapter, submitted, cancelled, events, reply };
}

test("the form and exact literal share a revision, including incomplete edits", () => {
    const { bar, events, submitted } = fixture(["READ"]);
    assert.equal(bar.start, bar.run);
    bar.edit("name", 'one "two"');
    assert.deepEqual(JSON.parse(bar.draft.literal), { name: 'one "two"', mode: "Short" });
    bar.editLiteral("{");
    assert.equal(bar.phase, "Custom");
    assert.equal(bar.start(), false);
    const line = '{ "mode": "Full", "name": "Two" }';
    bar.editLiteral(line);
    assert.equal(bar.draft.inputs.mode, "Full");
    assert.equal(bar.run(), true);
    assert.equal(bar.job.literal, line);
    assert.equal(submitted[0].literal, line);
    assert.equal(submitted[0].consent, null);
    assert.deepEqual(events.map(e => [e.type, e.documentId, e.revision]), [
        ["requestChanged", "samples", 5], ["requestChanged", "samples", 6],
        ["requestChanged", "samples", 7], ["submit", "samples", 7]
    ]);
    assert.ok(Object.isFrozen(submitted[0].inputs));
    assert.equal(bar.editLiteral("{}"), false);
    assert.equal(bar.start(), false);
    assert.equal(submitted.length, 1);
});

test("a paired codec owns the literal and unsupported syntax stays Custom", () => {
    const { adapter } = fixture();
    adapter.format = ({ name, mode }) => mode + "|" + name;
    adapter.parse = line => {
        const [mode, name] = line.split("|");
        return { mode, name };
    };
    const { bar } = fixture(["READ"], { adapter });
    assert.equal(bar.draft.literal, "Short|Example");
    bar.editLiteral("Other|test");
    assert.equal(bar.run(), false);
    bar.editLiteral("Full|Sample");
    assert.equal(bar.draft.inputs.name, "Sample");
    assert.equal(bar.run(), true);
});

test("review is bound to one request, context and access decision", () => {
    const { bar, context, submitted } = fixture();
    for (const mutate of [
        () => bar.edit("name", "Next"),
        () => bar.editLiteral(bar.draft.literal),
        () => bar.setContext({ ...context, device: "Other" }),
        () => bar.setContext({ ...context, scope: "Other" }),
        () => bar.setContext({ ...context, objects: ["other"] }),
        () => bar.setContext({ ...context, access: "view" })
    ]) {
        assert.ok(bar.start());
        const stale = bar.review;
        assert.ok(Object.isFrozen(stale.objects));
        mutate();
        assert.equal(bar.review, null);
        assert.equal(bar.confirm(stale), false);
    }
    assert.equal(bar.start(), false);
    assert.equal(submitted.length, 0);
    bar.setContext(context);
    bar.start();
    const first = bar.review;
    bar.dismiss();
    bar.start();
    assert.equal(bar.confirm(first), false);
    const pending = bar.review;
    assert.match(pending.badge, /WRITES · lab-only/);
    assert.ok(bar.confirm(pending));
    assert.equal(bar.confirm(pending), false);
    assert.equal(bar.job.consent.revision, pending.revision);
    assert.equal(submitted.length, 1);
});

test("unknown classes, missing handlers and revoked validation fail closed", () => {
    for (const risks of [[], ["OTHER"], ["READ", "WRITES"], ["STOP", "ADMIN"]]) {
        assert.equal(fixture(risks).bar.start(), false);
    }
    assert.equal(fixture(["READ"], { adapter: {} }).bar.start(), false);
    const { bar, adapter, submitted } = fixture(["ADMIN", "SHARES"]);
    bar.start();
    adapter.validate = () => false;
    assert.equal(bar.confirm(bar.review), false);
    assert.equal(submitted.length, 0);
});

test("private fields stay masked in history, copy text, events, review and output", () => {
    const { descriptor } = fixture();
    descriptor.fields.push({ id: "note", label: "Private note", private: true, required: true });
    const { bar, submitted, events, reply } = fixture(undefined, {
        descriptor, inputs: { name: "Sample", mode: "Short", note: "synthetic-private" }
    });
    bar.editLiteral('{"name":"New","mode":"Full","note":"untrusted-value"}');
    assert.equal(JSON.parse(bar.draft.literal).note, MASK);
    bar.start();
    const review = bar.review;
    bar.confirm(review);
    assert.equal(submitted[0].inputs.note, "untrusted-value");
    assert.ok(bar.append({ documentId: "samples", revision: 5, runId: "A",
        channel: "stdout", bytes: new TextEncoder().encode("synthetic-private") }));
    assert.equal(bar.stream.at(0).loss, "withheld");
    reply("completed", { revision: 5 });
    assert.doesNotMatch(JSON.stringify([bar.draft, review, bar.history, events]), /synthetic-private|untrusted-value/);
    assert.ok(bar.reload(0));
    assert.equal(bar.history[0].output.losses.withheld, 17);
    assert.equal(bar.review, null);
    assert.equal(bar.draft.revision, 6);
    assert.equal(bar.start(), false);
});

test("output keeps immutable frame bytes, split text and distinct losses", () => {
    const raw = rawStream();
    const bytes = new TextEncoder().encode("π");
    raw.append({ channel: "stdout", bytes: bytes.subarray(0, 1) });
    raw.append({ channel: "stderr", bytes: Uint8Array.of(65) });
    raw.append({ channel: "stdout", bytes: bytes.subarray(1) });
    bytes.fill(0);
    assert.equal(raw.at(2).text, "π");
    raw.append({ channel: "serial", loss: "gap", count: 3 });
    raw.append({ channel: "stderr", loss: "withheld", count: 2 });
    raw.append({ channel: "stdout", loss: "truncated", count: 1 });
    assert.equal(raw.append({ channel: "log", bytes }), false);
    assert.equal(raw.append({ channel: "serial", loss: "gap", count: -1 }), false);
    const saved = raw.export("sample");
    assert.equal(saved.runId, "sample");
    assert.deepEqual(saved.losses, { gap: 3, withheld: 2, truncated: 1 });
    assert.deepEqual(saved.frames.slice(0, 3).map(f => f.bytes), [[207], [65], [128]]);
    assert.ok(Object.isFrozen(saved.frames[0].bytes));
    assert.equal(saved.frames.length, 6);
});

test("abort waits for evidence and late events cannot change another job", () => {
    const { bar, cancelled, reply, events } = fixture(["READ"]);
    bar.start();
    assert.ok(reply("accepted"));
    assert.ok(reply("running", { sent: "partial" }));
    assert.equal(reply("accepted"), false);
    assert.equal(reply("completed", { runId: "B" }), false);
    const frame = { documentId: "samples", revision: 4, runId: "A", channel: "serial", bytes: Uint8Array.of(65) };
    assert.equal(bar.append({ ...frame, documentId: "elsewhere" }), false);
    assert.ok(bar.append(frame));
    bar.setContext({ access: "view" });
    assert.ok(bar.stop());
    assert.equal(bar.job.state, "stopping");
    assert.equal(bar.stop(), false);
    assert.equal(bar.reload(0), false);
    assert.equal(cancelled.length, 1);
    assert.equal(cancelled[0].revision, 4);
    assert.equal(events.at(-1).type, "cancel");
    assert.ok(bar.append(frame));
    assert.ok(reply("interrupted", { exit: 0, rows: ["sample"], files: ["fixture"] }));
    assert.equal(bar.job.sent, "partial");
    assert.equal(bar.job.confirmed, null);
    assert.equal(bar.append(frame), false);
    assert.equal(bar.stream.length, 2);
    assert.ok(bar.reload(0));
    assert.equal(reply("running"), false);
    assert.equal(bar.start(), false);
});

test("restart waits for a terminal event and asks for new consent", () => {
    const { bar, submitted, reply, cancelled } = fixture(["ERASES"]);
    bar.start();
    bar.confirm(bar.review);
    reply("running");
    assert.ok(bar.restart());
    assert.equal(cancelled.length, 1);
    assert.equal(bar.review, null);
    reply("interrupted");
    assert.equal(bar.review.revision, 5);
    assert.equal(submitted.length, 1);
    bar.confirm(bar.review);
    assert.equal(submitted.length, 2);
    assert.equal(reply("completed"), false);
    assert.equal(bar.job.state, "requested");
    assert.ok(contract.job.includes(bar.job.state));
});

test("dismissing pending actions cancels a queued restart", () => {
    const { bar, submitted, reply } = fixture(["READ"]);
    bar.start();
    reply("running");
    bar.restart();
    bar.dismiss();
    reply("interrupted");
    assert.equal(submitted.length, 1);
    assert.equal(bar.job.state, "interrupted");
});

test("a lost cancellation reply does not imply a stop or replay", async () => {
    const { bar, adapter, submitted, reply } = fixture(["READ"]);
    adapter.cancel = async () => { throw Error("No reply"); };
    bar.start();
    reply("running");
    bar.restart();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(bar.job.state, "state unknown");
    assert.equal(bar.active, true);
    assert.equal(bar.job.confirmed, null);
    assert.ok(reply("failed"));
    assert.equal(submitted.length, 1);
});

test("a late submission error cannot override running evidence or another revision", async () => {
    const { bar, adapter, reply } = fixture(["READ"]);
    let reject;
    adapter.submit = () => new Promise((resolve, fail) => { reject = fail; });
    bar.start();
    reply("running");
    reject(Error("Delayed error"));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(bar.job.state, "running");
    reply("completed", { exit: 0 });
    assert.equal(bar.job.confirmed, null);
    assert.ok(bar.reload(0));
    assert.equal(reply("failed"), false);
});

test("a repeated private key cannot smuggle a value into the serialized history", () => {
    const { descriptor } = fixture(["READ"]);
    descriptor.fields = [{ id: "note", label: "Private note", private: true }];
    const { bar } = fixture(["READ"], { descriptor });
    bar.editLiteral('{"note":"hidden","note":"' + MASK + '"}');
    assert.ok(bar.start());
    assert.doesNotMatch(JSON.stringify(bar.history), /hidden/);
});
