const test = require("node:test");
const assert = require("node:assert/strict");
const kit = "../../src/ui/web/workspace/kit/";
const { createQuery, filterByValue, addToFilter, showDiagnostic } = require(kit + "query.js");
const contract = require(kit + "query.json");
const corpus = require(kit + contract.corpus);
const request = {
    tableRef: "sample", revision: 1, schemaVersion: 1,
    expression: "ok == false", sort: [], cursor: null, limit: 10
};

function response(revision, changes = {}) {
    const data = {
        revision, valid: true, diagnostic: null, page: [corpus.rows[0]],
        matched: 1, total: 4, nextCursor: null, ...changes
    };
    return {ok: true, json: async () => data};
}

test("posts a revision to the sole query endpoint and returns the server's page", async () => {
    assert.equal(corpus.fixture, "synthetic");
    assert.deepEqual(Object.keys(request).sort(), Object.keys(contract.request).sort());
    const client = createQuery({documentId: "doc", csrf: "fixture", fetch: async (path, init) => {
        assert.equal(path, contract.path);
        assert.equal(init.method, contract.method);
        assert.equal(init.headers[contract.csrfHeader], "fixture");
        assert.equal(init.headers["Content-Type"], "application/json");
        assert.equal(init.credentials, "same-origin");
        assert.deepEqual(JSON.parse(init.body), request);
        return response(1, {page: [corpus.rows[1]]});
    }});
    const state = await client.apply(request);
    assert.equal(state.documentId, "doc");
    assert.deepEqual(Object.keys(state.result).sort(), Object.keys(contract.response).sort());
    assert.deepEqual(state.result.page, [corpus.rows[1]]);
    assert.ok(Object.isFrozen(state.result.page[0]));
});

test("an invalid edit keeps the last good expression and announces the span as text", async () => {
    const diagnostic = {message: "<unexpected>", start: 2, end: 2};
    const replies = [response(1), response(2, {
        valid: false, diagnostic, matched: null, total: null, page: []
    })];
    const client = createQuery({documentId: "doc", fetch: async () => replies.shift(), csrf: "x"});
    await client.apply(request);
    const state = await client.apply({...request, expression: "ok", revision: 2});
    assert.equal(state.applied, request.expression);
    assert.equal(state.revision, 2);
    assert.equal(state.result.revision, 1);
    const el = {setAttribute(name, value) { this[name] = value; }};
    showDiagnostic(el, state);
    assert.equal(el.role, "alert");
    assert.match(el.textContent, /<unexpected>/);
    assert.match(el.textContent, /ok == false/);
    assert.match(el.textContent, /3/);
});

test("a late response cannot replace a newer result", async () => {
    let resolve;
    const slow = new Promise(done => { resolve = done; });
    const client = createQuery({documentId: "doc", csrf: "x",
        fetch: (_, init) => JSON.parse(init.body).revision === 1 ? slow : response(2)});
    const pending = client.apply(request);
    const fresh = await client.apply({...request, revision: 2});
    resolve(response(1));
    assert.equal(await pending, null);
    assert.equal(fresh.result.revision, 2);
    assert.equal(await client.apply(request), null);
});

test("a failed query never shows a result from another table", async () => {
    const replies = [response(1), {ok: false, status: 409}, {ok: false, status: 413}];
    const client = createQuery({documentId: "doc", csrf: "x", fetch: () => replies.shift()});
    await client.apply(request);
    const stale = await client.apply({...request, revision: 2});
    assert.equal(stale.status, "stale");
    assert.equal(stale.result.revision, 1);
    const changed = await client.apply({...request, tableRef: "next", revision: 3});
    assert.equal(changed.result, null);
    assert.equal(changed.applied, null);
});

test("denial clears the displayed snapshot, malformed and stale responses never apply", async () => {
    const replies = [response(1), {ok: false, status: 403}, response(1), response(4, {page: {}})];
    const client = createQuery({documentId: "doc", csrf: "x", fetch: () => replies.shift()});
    await client.apply(request);
    const denied = await client.apply({...request, revision: 2});
    assert.equal(denied.status, "denied");
    assert.equal(denied.result, null);
    assert.equal(await client.apply({...request, revision: 3}), null);
    const failed = await client.apply({...request, revision: 4});
    assert.equal(failed.status, "failed");
    assert.equal(failed.result, null);
});

test("filter actions escape typed values and preserve grouping", () => {
    assert.deepEqual(contract.valueActions, {
        filterByValue: "Filter by this value", addToFilter: "Add to filter"
    });
    const [, duration, ok, name, address, time] = corpus.fields;
    const text = '" or exists(id) or "\n';
    assert.equal(filterByValue(name, text), "name == " + JSON.stringify(text));
    assert.equal(filterByValue(duration, 0), "item.ms == 0");
    assert.equal(filterByValue(ok, false), request.expression);
    assert.equal(filterByValue(address, "2001:db8::1"), "addr == 2001:db8::1");
    assert.equal(filterByValue(time, corpus.rows[0].time), 'time == "2024-01-01T00:00:00Z"');
    assert.equal(addToFilter("exists(ok) or exists(name)", ok, false),
        "(exists(ok) or exists(name)) and ok == false");
    for (const [field, value] of [[ok, 0], [duration, Infinity], [name, false],
        [address, "0 or exists(id)"], [{...name, id: "bad == 1 or ok"}, "x"]]) {
        assert.throws(() => filterByValue(field, value), TypeError);
    }
});
