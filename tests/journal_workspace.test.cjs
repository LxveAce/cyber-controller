const test = require("node:test");
const assert = require("node:assert/strict");
const panel = require("../src/ui/web/static/ruview_panel.js");

async function showHistory(history) {
  const nodes = [];
  function createElement(tag) {
    const node = {
      tag, children: [], value: "", classList: { toggle() {} },
      appendChild(child) { this.children.push(child); return child; },
      setAttribute(key, value) { this[key] = value; },
      addEventListener(event, fn) { this[event] = fn; },
    };
    nodes.push(node);
    return node;
  }
  panel.mount({ createElement }, createElement("main"), {
    now: () => 0,
    fetch: async path => {
      assert.equal(path, "/api/ruview/recordings?local=1");
      return { json: async () => history };
    },
  });
  const button = label => nodes.find(node => node.tag === "button" && node.textContent === label);
  await button("Refresh local history").click();
  const region = nodes.find(node => node["aria-label"] === "Local Start requests");
  const body = region.children[0].children.find(node => node.tag === "tbody");
  return {
    rows: body.children.map(row => row.children.map(cell => cell.textContent)),
    capacity: nodes.find(node => node.id === "ruview-recording-capacity").textContent,
    blocked: button("Start").disabled,
  };
}

test("full history separates the local refusal from the server's replies", async () => {
  const result = await showHistory({
    requests: [
      { name: "older", requested_at: 1 },
      { name: "walk", requested_at: 2, outcome: "started" },
      { name: "run", requested_at: 3, outcome: "refused" },
      { name: "ride", requested_at: 4, outcome: "unanswered" },
    ],
    limit: 4, remaining: 0, last_refusal: { name: "hike", requested_at: 5 },
  });
  assert.equal(result.blocked, true);
  assert.match(result.capacity, /4 of 4/);
  assert.match(result.capacity, /hike/);
  assert.match(result.capacity, /not sent/i);
  assert.deepEqual(result.rows.map(([name, , outcome]) => [name, outcome]), [
    ["ride", "Unanswered"], ["run", "Server refused"], ["walk", "Server reported start"],
    ["older", "Outcome unknown"],
  ]);
});

test("an unanswered request uses one place and does not disable another start", async () => {
  const result = await showHistory({
    requests: [{ name: "walk", requested_at: 1, outcome: "unanswered" }],
    limit: 2, remaining: 1, last_refusal: null,
  });
  assert.equal(result.blocked, false);
  assert.match(result.capacity, /1 remaining/);
  assert.equal(result.rows[0][2], "Unanswered");
});
