const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {test} = require("node:test");
const {runInNewContext} = require("node:vm");

const source = readFileSync(join(__dirname, "../src/ui/web/desktop_engine.py"), "utf8");
const script = source.match(/_SCRIPT = """([\s\S]*?)"""/)[1];

function evaluate(unsupported) {
    const document = {
        activeElement: null,
        querySelector: () => button,
        body: {matches: selector => {
            if (selector === unsupported) throw new SyntaxError("unsupported selector");
            return [":is(body)", ":where(body)"].includes(selector);
        }},
    };
    // Setting inert can leave an existing focus in place until the next event.
    const button = {
        focus() { if (!this.inert) document.activeElement = this; },
        blur() { document.activeElement = null; },
        hasAttribute(name) { return name === "inert" && this.inert; },
    };
    return runInNewContext(script, {
        document, navigator: {userAgent: "Chromium/120.0"}, CSS: {supports: () => true},
        matchMedia: () => ({matches: true}), structuredClone,
    });
}

test("the renderer releases focus before testing whether inert blocks a new focus", () => {
    const answer = evaluate();
    assert.equal(answer.inert, true);
    assert.equal(answer.focus, true);
});

test("the renderer distinguishes :where from :is", () => {
    const answer = evaluate(":where(body)");
    assert.equal(answer.is, true);
    assert.equal(answer.where, false);
    assert.equal(evaluate().where, true);
});
