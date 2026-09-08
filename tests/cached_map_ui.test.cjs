/*
 * Loading the page scripts in Node would require a document.
 * Extract the cached tile functions so they run without a browser.
 *
 * A miss means there is no tile. An error says nothing about
 * the cache, and neither does a request still in progress.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("fs"), path = require("path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "src", "ui", "web", "static", "reform.js"), "utf8");

// Brace matching assumes these functions have no unmatched braces in strings or comments.
function extract(name) {
  const at = SRC.indexOf("function " + name + "(");
  assert.ok(at >= 0, "found function " + name + " in reform.js");
  let i = SRC.indexOf("{", at), depth = 0, end = -1;
  for (; i < SRC.length; i++) {
    if (SRC[i] === "{") depth++;
    else if (SRC[i] === "}") { depth--; if (depth === 0) { end = i + 1; break; } }
  }
  assert.ok(end > at, "matched braces for " + name);
  // eslint-disable-next-line no-new-func
  return new Function("return (" + SRC.slice(at, end) + ")")();
}

const statusText = extract("statusText");
const parseSWNE = extract("parseSWNE");
const planError = extract("planError");

// A failed read cannot establish that the cache is empty.

test("statusText: an empty view has no tiles, an in-progress load shows progress not a false empty", () => {
  assert.equal(statusText({ cached: 0, miss: 0, error: 0, total: 0 }), "No tiles in this view.");
  assert.equal(statusText({ cached: 0, miss: 0, error: 0, total: 6 }), "Reading cache… 0/6 so far.");
  assert.equal(statusText({ cached: 2, miss: 0, error: 0, total: 6 }), "Reading cache… 2/6 so far.");
});

test("statusText: complete when every tile decoded", () => {
  assert.equal(statusText({ cached: 6, miss: 0, error: 0, total: 6 }), "Complete — all 6 tiles cached.");
});

test("statusText: partial reports genuine misses APART from errors", () => {
  assert.equal(statusText({ cached: 4, miss: 2, error: 0, total: 6 }), "Partial — 4 of 6 cached (2 not cached).");
  assert.equal(statusText({ cached: 4, miss: 0, error: 2, total: 6 }), "Partial — 4 of 6 cached (2 failed).");
  assert.equal(statusText({ cached: 3, miss: 2, error: 1, total: 6 }), "Partial — 3 of 6 cached (1 failed, 2 not cached).");
});

test("statusText: an all-error view says failed, NOT empty; a genuine miss-only view says empty", () => {
  assert.equal(statusText({ cached: 0, miss: 0, error: 6, total: 6 }),
    "Could not load tiles (6 failed) — press Show to retry.");
  assert.equal(statusText({ cached: 0, miss: 6, error: 0, total: 6 }), "No tiles cached for this area.");
});

// Validate coordinate tokens before numeric conversion.

test("parseSWNE accepts four numeric tokens (trimmed) and rejects everything else", () => {
  assert.deepEqual(parseSWNE("40.70,-74.02,40.75,-73.96"), [40.70, -74.02, 40.75, -73.96]);
  assert.deepEqual(parseSWNE(" 35 , -12 , 60 , 30 "), [35, -12, 60, 30]);
  assert.equal(parseSWNE("abc"), null);
  assert.equal(parseSWNE("1,2,3"), null, "wrong count");
  assert.equal(parseSWNE("1,,3,4"), null, "empty coordinate not read as 0");
  assert.equal(parseSWNE("1,2,3,x"), null, "non-numeric");
  assert.equal(parseSWNE(""), null);
});

// Reasons a view plan can fail

test("planError maps planView reasons to clear messages", () => {
  assert.match(planError("invalid-bbox"), /S,W,N,E/);
  assert.match(planError("too-many-tiles"), /too large/i);
  assert.equal(planError("unknown-provider"), "Unknown provider.");
  assert.match(planError("something-else"), /something-else/);
});

// Leaving cached mode and resizing the viewport
// A mode switch stops an active load. Late tiles must leave that status alone.
// A completed load keeps its result.
// Resize keeps the zoom level and fits the tiles to the new viewport.
// See cached_map_ui_dom.test.cjs for late completions and resize events.

const leaveStatus = extract("leaveStatus");
const refitGuard = extract("refitGuard");

test("leaveStatus: an in-progress run settles to 'Stopped.'; a settled run keeps its honest status", () => {
  assert.equal(leaveStatus({ cached: 0, miss: 0, error: 0, total: 2 }), "Stopped.", "nothing settled yet");
  assert.equal(leaveStatus({ cached: 1, miss: 0, error: 0, total: 2 }), "Stopped.", "partway through");
  assert.equal(leaveStatus({ cached: 2, miss: 0, error: 0, total: 2 }), null, "completed -> keep status");
  assert.equal(leaveStatus({ cached: 1, miss: 1, error: 0, total: 2 }), null, "settled partial -> keep status");
  assert.equal(leaveStatus({ cached: 0, miss: 0, error: 2, total: 2 }), null, "settled all-error -> keep status");
  assert.equal(leaveStatus(null), null, "no run -> nothing to settle");
});

test("refitGuard: refit only with a shown plan and a visible (non-zero) viewport", () => {
  assert.equal(refitGuard(null, 700, 400), false, "no shown plan yet");
  assert.equal(refitGuard({ bbox: [40, -74, 41, -73] }, 0, 400), false, "hidden pane (width 0)");
  assert.equal(refitGuard({ bbox: [40, -74, 41, -73] }, 700, 0), false, "collapsed (height 0)");
  assert.equal(refitGuard({ bbox: [40, -74, 41, -73] }, 442, 300), true, "shown + visible -> refit");
});
