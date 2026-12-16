"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const kit = "../../src/ui/web/workspace/kit/";
const contract = require(kit + "query.json");
const schema = require(kit + contract.corpus);
const manifest = require(kit + "filter.json");
const routes = require(kit + "routes.json");
const {createFilter, complete} = require(kit + "filter.js");

function options(tableRef, fetch) {
    return {documentId: "sample", revision: 7, schema, tableRef, fetch, csrf: "fixture",
        expression: "", cursor: null, history: [], limit: 1, sort: [{field: "id", direction: "asc"}]};
}

function page(request, row, nextCursor = null) {
    return Response.json({revision: request.revision, valid: true, diagnostic: null,
        page: [schema.rows[row]], matched: nextCursor ? 2 : 1, total: 4, nextCursor});
}

test("filter uses the workspace lifecycle and the server's request shape", async () => {
    assert.equal(schema.fixture, "synthetic");
    assert.equal(manifest.slug, "filter");
    assert.equal(manifest.version, routes.version);
    assert.deepEqual(manifest.inputs, routes.signatures.filter.inputs);
    assert.deepEqual(manifest.events, routes.signatures.filter.events);
    const calls = [];
    function fetch(path, init) {
        const body = JSON.parse(init.body);
        calls.push({path, init, body});
        return page(body, body.cursor ? 1 : 0, body.cursor ? null : body.tableRef + "-next");
    }
    const a = createFilter({...options("first", fetch), expression: "exists(ok)"});
    const b = createFilter({...options("second", fetch), cursor: "saved"});
    await a.load();
    await b.load();
    await a.next();
    await a.next();
    await b.clear();
    await a.apply("ok == false");
    const {path, init, body} = calls[0];
    assert.equal(path, contract.path);
    assert.equal(init.method, contract.method);
    assert.equal(init.headers[contract.csrfHeader], "fixture");
    assert.deepEqual(Object.keys(body).sort(), Object.keys(contract.request).sort());
    assert.deepEqual(body.sort, [{field: "id", direction: "asc"}]);
    assert.deepEqual(calls.map(({body: b}) => [b.tableRef, b.cursor, b.expression]), [
        ["first", null, "exists(ok)"], ["second", "saved", ""],
        ["first", "first-next", "exists(ok)"], ["second", null, ""],
        ["first", null, "ok == false"]
    ]);
    assert.equal(b.state().result.nextCursor, "second-next");
    assert.equal(a.state().applied, "ok == false");
});

test("completion replaces the dotted name around the caret and leaves literals alone", () => {
    const text = "exists(ite.ms) and ok == true";
    const matches = complete(schema.fields, text, 10);
    assert.deepEqual(matches.map(item => item.value), ["item.ms"]);
    assert.deepEqual([matches[0].start, matches[0].end], [7, 13]);
    assert.deepEqual(complete(schema.fields, 'name == "ok', 11), []);
    assert.deepEqual(complete(schema.fields, "ok == false", 11), []);
    assert.equal(complete(schema.fields, "not it", 6)[0].value, "item.ms");
});

test("history, typed cell actions and restore share only accepted results", async () => {
    const events = [];
    const filter = createFilter({...options("first", (_, init) => {
        const body = JSON.parse(init.body);
        return body.expression.endsWith("?")
            ? Response.json({revision: body.revision, valid: false,
                diagnostic: {message: "Use true or false.", start: 6, end: 7}})
            : page(body, 0);
    }), emit: event => events.push(event), history: ["exists(name)"]});
    filter.filterByValue("name", 'a "quote"');
    filter.addToFilter("ok", false);
    assert.equal(filter.state().expression, '(name == "a \\"quote\\"") and ok == false');
    assert.throws(() => filter.filterByValue("ok", "false"), TypeError);
    assert.equal(events.length, 0);
    const good = await filter.apply("ok == false");
    await filter.apply("ok == false");
    const before = filter.state();
    const invalid = await filter.apply("ok == ?");
    assert.equal(invalid.status, "invalid");
    assert.equal(invalid.result, before.result);
    assert.equal(invalid.applied, good.expression);
    assert.deepEqual(invalid.history, ["ok == false", "exists(name)"]);
    assert.ok(Object.isFrozen(invalid.history));
    assert.equal(filter.restore().expression, good.expression);
    assert.equal(filter.state().diagnostic, null);
    await filter.clear();
    assert.equal(filter.state().applied, "");
    assert.deepEqual(filter.state().history, invalid.history);
    assert.deepEqual(events.map(e => e.type), ["apply", "apply", "apply", "restore", "clear"]);
    assert.ok(events.every(e => e.documentId === "sample" && e.revision === 7 && Object.isFrozen(e)));
});

test("new requests, edits, restore and teardown supersede pending replies", async () => {
    const pending = [];
    const filter = createFilter(options("sample", (_, init) => new Promise(resolve => {
        pending.push(row => resolve(page(JSON.parse(init.body), row)));
    })));
    const older = filter.apply("ok == false");
    assert.equal(filter.state().status, "pending");
    const newer = filter.apply("ok == true");
    pending[1](1);
    const accepted = await newer;
    pending[0](0);
    assert.equal(await older, null);
    assert.equal(filter.state(), accepted);
    const abandoned = filter.apply("exists(ok)");
    filter.edit("name");
    pending[2](0);
    assert.equal(await abandoned, null);
    assert.equal(filter.state().expression, "name");
    const canceled = filter.apply("ok == false");
    filter.restore();
    pending[3](0);
    assert.equal(await canceled, null);
    assert.equal(filter.state().result, accepted.result);
    assert.deepEqual(filter.state().history, ["ok == true"]);
    const final = filter.apply("");
    filter.destroy();
    pending[4](0);
    assert.equal(await final, null);
});

test("a stale revision or failed page retains rows while denial clears them", async () => {
    const replies = [page({revision: 1}, 0, "more"), page({revision: 1}, 1),
        new Response(null, {status: 409}), new Response(null, {status: 500}),
        new Response(null, {status: 403})];
    const filter = createFilter(options("sample", () => replies.shift()));
    const good = await filter.load();
    for (const status of ["stale", "stale", "failed"]) {
        const state = await filter.next();
        assert.equal(state.status, status);
        assert.equal(state.result, good.result);
    }
    const denied = await filter.next();
    assert.equal(denied.status, "denied");
    assert.equal(denied.result, null);
    assert.equal(denied.applied, null);
});

if (process.env.FILTER_HEADLESS || process.env.FILTER_PROOF) {
    test("offline keyboard, server diagnostics and overflow", exerciseFilter);
}

async function exerciseFilter(t) {
    const {chromium} = require("playwright-core");
    const {withOfflinePage, checkLayout} = require("./headless.cjs");
    const {execFileSync} = require("node:child_process");
    const {writeFileSync} = require("node:fs");
    const browser = await chromium.launch({channel: "chrome", headless: true,
        args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
    t.after(() => browser.close());
    const specimen = {
        html: '<!doctype html><body data-workspace><h1>Sample records · Synthetic data</h1>' +
            '<div id="filter"></div><table><thead><tr><th>Row</th><th>Duration (ms)</th>' +
            '<th>Ready</th><th>Name</th></tr></thead><tbody></tbody></table>' +
            '<input aria-label="Other editor"></body>',
        fixtures: {}, mount() {}
    };
    const proof = await withOfflinePage(browser, {viewport: {width: 980, height: 240},
        reducedMotion: "reduce"}, specimen, async page => {
        for (const file of ["tokens.css", "query.css", "filter.css"]) {
            await page.addStyleTag({path: require.resolve(kit + file)});
        }
        for (const file of ["routes.js", "query.js", "filter.js"]) {
            await page.addScriptTag({path: require.resolve(kit + file)});
        }
        await page.exposeFunction("postFixture", (path, init) => {
            assert.equal(path, contract.path);
            assert.equal(init.method, "POST");
            assert.equal(init.headers[contract.csrfHeader], "fixture");
            const output = execFileSync("py", ["-3.12", "-B", "-c", `
import json, sys
from flask import Flask
from src.ui.web.workspace.kit import query
data, body = json.load(sys.stdin)
assert data["fixture"] == "synthetic"
table = query.Table(data["schemaVersion"], 1, data["rowKey"], data["fields"], data["rows"])
app = Flask(__name__)
app.testing = True
query.register(app, requires_auth=lambda f: f, requires_csrf=lambda f: f,
               resolve_table={"sample": table, "second": table}.get)
response = app.test_client().post("/api/work/query", json=body)
assert response.status_code == 200
print(json.dumps(response.get_json()))
`], {input: JSON.stringify([schema, JSON.parse(init.body)]), encoding: "utf8", windowsHide: true});
            return JSON.parse(output);
        });
        await page.evaluate(async context => {
            window.changes = [];
            const root = document.getElementById("filter");
            window.widget = WorkspaceRoutes.mountComponent(CCFilter, root, {
                ...context,
                fetch: async (...args) => Response.json(await window.postFixture(...args)),
                emit(event) {
                    window.changes.push(event.type);
                    const table = document.querySelector("tbody");
                    table.replaceChildren();
                    for (const row of event.result?.page ?? []) {
                        const tr = table.insertRow();
                        for (const id of ["id", "item.ms", "ok", "name"]) {
                            tr.insertCell().textContent = row[id] ?? "Unknown";
                        }
                    }
                    window.received?.();
                }
            });
            await window.widget.ready;
        }, {...options("sample"), limit: 10, history: ["ok == false"]});

        const input = page.getByRole("combobox", {name: "Display filter"});
        const press = key => page.keyboard.press(key);
        async function submit() {
            await page.evaluate(() => {
                window.settled = new Promise(resolve => { window.received = resolve; });
            });
            await press("Enter");
            await page.evaluate(() => window.settled);
        }
        await press("/");
        assert.ok(await input.evaluate(el => el.matches(":focus-visible")));
        await page.keyboard.type("it");
        assert.equal(await page.getByRole("option").count(), 1);
        await press("ArrowDown");
        await press("Enter");
        assert.equal(await input.inputValue(), "item.ms");
        await press("Escape");
        assert.equal(await input.inputValue(), "");
        await press("Tab");
        assert.equal(await page.evaluate(() => document.activeElement.textContent), "Fields");
        await press("Enter");
        await press("ArrowDown");
        await press("Enter");
        assert.equal(await input.inputValue(), "item.ms");
        await page.keyboard.type(" >= 0ms");
        await submit();
        assert.equal(await page.locator("tbody tr").count(), 2);
        await press("Tab");
        await press("Tab");
        assert.equal(await page.evaluate(() => document.activeElement.textContent), "History");
        await press("Enter");
        await press("ArrowDown");
        await press("Enter");
        assert.equal(await input.inputValue(), "ok == false");
        assert.equal(await page.evaluate(() => window.changes.length), 3);
        await press("Escape");
        assert.equal(await input.inputValue(), "item.ms >= 0ms");
        await input.fill('name == "😀" and ok == maybe');
        await submit();
        assert.equal(await input.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), "maybe");
        assert.equal(await input.getAttribute("aria-invalid"), "true");
        assert.match(await page.getByRole("alert").textContent(), /Use true or false.*item.ms >= 0ms/);
        assert.equal(await page.locator("tbody tr").count(), 2);
        await checkLayout(page);
        const png = await page.screenshot();
        await page.setViewportSize({width: 360, height: 640});
        await page.evaluate(() => {
            document.body.dataset.theme = "light";
            document.body.dataset.density = "touch";
        });
        await checkLayout(page);
        await press("Escape");
        await press("Control+Space");
        assert.equal(await page.getByRole("option").count(), schema.fields.length);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await press("Escape");
        await page.getByRole("button", {name: "Clear"}).focus();
        await submit();
        assert.equal(await input.inputValue(), "");
        assert.equal(await page.locator("tbody tr").count(), 4);
        const other = page.getByLabel("Other editor");
        await other.focus();
        await press("/");
        assert.equal(await other.inputValue(), "/");
        await page.evaluate(async () => {
            const current = window.widget.state();
            await window.widget.update({...current, revision: 8, expression: "ok == true"});
            window.widget.update({...current, revision: 7});
        });
        assert.equal(await input.inputValue(), "ok == true");
        await page.evaluate(() => window.widget.update({documentId: "sample", revision: 9}));
        assert.equal(await input.inputValue(), "ok == true");
        await page.evaluate(() => window.widget.update({
            documentId: "sample", revision: 10, tableRef: "second"
        }));
        assert.equal(await input.inputValue(), "");
        assert.deepEqual(await page.evaluate(() => window.widget.state().history), []);
        assert.equal(await page.locator("tbody tr").count(), 4);
        await page.evaluate(() => window.widget.destroy());
        assert.equal(await input.count(), 0);
        return png;
    });
    if (process.env.FILTER_PROOF) writeFileSync(process.env.FILTER_PROOF, proof, {flag: "wx"});
}
