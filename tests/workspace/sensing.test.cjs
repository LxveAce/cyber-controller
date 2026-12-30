"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const sensing = require("../../src/ui/web/workspace/pages/scan/sensing.js");
const manifest = require("../../src/ui/web/workspace/pages/scan/sensing.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const router = require("../../src/ui/web/workspace/kit/routes.js").createRouter(routes);

function sample() {
    const checked_at = 1700000000;
    const list = { recordings: [{ id: "trial", frames: 0, size_bytes: 120, modified_epoch: checked_at }] };
    const nodes = ["East", "West", "North", "South"].map((node_id, i) => ({
        node_id, presence: i === 3, fresh: i !== 3, occupied: false, motion: [0, 0.24, null, 0.8][i],
        confidence: [0.99, 0.78, 0, 0.92][i], tier: "CSI"
    }));
    return { sensing: { supported: true, nodes,
        summary: { total: 4, fresh: 3, occupied: 0, any_occupied: false },
        not_taken: [{ port: "Replay A", words: "Node link unverified", said_at: checked_at }]
    }, list, history: { remaining: 2 } };
}

test("legacy navigation and the Scan page share one registered destination", () => {
    assert.equal(router.resolve("/work/scan/sensing").slug, manifest.slug);
    assert.equal(router.resolve("/reform#ruview").slug, manifest.slug);
});

test("a rejected sample never becomes evidence for an empty room", () => {
    const { sensing: data } = sample();
    const noRows = sensing.room({ ...data, nodes: [] });
    assert.equal(noRows.result, "Unknown");
    assert.match(noRows.message, /rejected/);
    assert.equal(sensing.room({ ...data, supported: false }).accepted.length, 0);
    assert.equal(sensing.room(null).result, "Unknown");
    assert.equal(sensing.room({ ...data, nodes: [data.nodes[3]] }).result, "Unknown");
    assert.equal(sensing.room({ ...data, nodes: [null] }).accepted.length, 0);
});

test("zero, missing, stale, conflicting and current evidence stay distinct", () => {
    const { sensing: data } = sample();
    const report = sensing.room(data);
    assert.equal(report.result, "Unknown");
    assert.equal(report.accepted[0].motion, 0);
    assert.equal(report.accepted[2].motion, null);
    assert.equal(report.accepted[2].confidence, 0);
    assert.equal(report.accepted[3].age, "Stale");
    data.nodes.pop();
    assert.equal(sensing.room(data).result, "Unknown");
    data.summary.total = 3;
    assert.equal(sensing.room(data).result, "Clear");
    data.nodes[0].presence = true;
    assert.equal(sensing.room(data).accepted.length, 0);
    data.nodes[0].occupied = true;
    data.summary.occupied = 1;
    data.summary.any_occupied = true;
    assert.equal(sensing.room(data).result, "Occupied");
});

test("recording previews refuse reserved, oversized, duplicate and uncheckable names", () => {
    const { list, history } = sample();
    const preview = (name, exact = false) => sensing.proposal(name, exact, "abcd12", list, history);
    for (const name of ["a".repeat(58), "List", "stop", "START", ".abc", "a b"]) assert.ok(preview(name).reason);
    assert.equal(preview("a".repeat(57)).name.length, 64);
    assert.equal(preview("a".repeat(64), true).name.length, 64);
    assert.match(preview("trial", true).reason, /in use/);
    assert.equal(preview(" trial ").name, "trial_abcd12");
    assert.match(sensing.proposal("a", true, "", null, history).reason, /complete/);
    assert.match(sensing.proposal("a", true, "", list, null).reason, /history/);
    assert.match(sensing.proposal("a", true, "", list, { remaining: 0 }).reason, /full/);
});

test("the value filter pages and sorts the same snapshot without changing the verdict", () => {
    const data = sample().sensing;
    const { accepted } = sensing.room(data);
    const request = { expression: '(age == "Fresh") and confidence == 0', cursor: 0, limit: 128, sort: [] };
    const first = sensing.nodePage(accepted, request);
    assert.equal(first.page[0].node_id, "North");
    assert.equal(first.total, 4);
    assert.equal(sensing.nodePage(accepted, { ...request, expression: "bad" }).valid, false);
    const large = Array.from({ length: 256 }, (_, motion) => ({ motion }));
    const last = sensing.nodePage(large, { ...request, expression: "", cursor: 128,
        sort: [{ id: "motion", direction: "desc" }] });
    assert.equal(last.page.length, 128);
    assert.equal(last.page.at(-1).motion, 0);
    assert.equal(sensing.room(data).result, "Unknown");
});

test("only a fresh verified reading is live and it expires even without a reply", () => {
    const server = { configured: true, reachable: true, latest: { state: "fresh", age_ms: 1 },
        status: { source_state: "live_verified" } };
    assert.equal(sensing.sourceLabel(server, 0), "Live");
    assert.equal(sensing.sourceLabel(server, 9999), "Stale");
    server.latest.age_ms = null;
    assert.notEqual(sensing.sourceLabel(server, 0), "Live");
    server.status.source_state = "live_unverified";
    assert.match(sensing.sourceLabel(server, 0), /Unverified/);
    server.status.waiting_for_frames = true;
    assert.match(sensing.sourceLabel(server, 0), /Waiting/);
    assert.equal(sensing.proposal("a", false, null, null, { remaining: 2 }).name,
        "a + automatic ending");
    assert.match(sensing.proposal("a", false, "abc123", { recordings: [], left_out: 1 },
        { remaining: 2 }).reason, /complete/);
});
