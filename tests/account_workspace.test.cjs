const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");

const panel = fs.readFileSync(require.resolve("../src/ui/web/static/uploads_panel.js"), "utf8");
const filename = "survey.aircraft.json.gz";
const age = "Warning. The newest observation is over 3 days old. 0 current, 2 old, 1 undated. " +
  "Newest observation at 2026-01-01T00:00:00Z. It reaches 72 hours at 2026-01-04T00:00:00Z.";

function workspace({ services = {}, accept = false, failedPreview = false } = {}) {
  const document = fakeDocument();
  const root = document.createElement("div");
  root.getClientRects = () => [];
  document.getElementById = id => id === "uploads-root" ? root : null;
  const requests = [], prompts = [];
  const window = {
    document, CSRF_TOKEN: "test-csrf",
    CCFieldStatus: { uploads: { subscribe() {}, update: promise => promise } },
    confirm(message) {
      prompts.push({ message, visible: root.textContent });
      return accept;
    },
    async fetch(url, options) {
      requests.push({ url, options });
      const body = options.body && JSON.parse(options.body);
      if (url.startsWith("/api/uploads/preview?")) {
        if (failedPreview) throw new Error("Preview unavailable");
        return { ok: true, json: async () => ({ files: [
          { name: filename, kind: "aircraft_gz", services: { wardrift: { eligible: true, reason: age } } }
        ] }) };
      }
      if (url === "/api/uploads/queue" && !body.confirm) {
        return { ok: false, json: async () => ({
          error: "confirm_required", reasons: ["One file for Wardrift"], notes: ["Sharing is permanent."]
        }) };
      }
      return { ok: true, json: async () => url === "/api/uploads/stats" ? { services } : {} };
    }
  };
  vm.runInNewContext(panel, { window, document, URLSearchParams });
  async function queue() {
    tagged(root, "textarea")[0].value = filename;
    tagged(root, "input").filter(node => node.type === "checkbox")[2].checked = true;
    button(root, "Queue selected").click();
    await new Promise(resolve => setImmediate(resolve));
  }
  return { root, requests, prompts, queue, refresh: window.CCUploads.refresh };
}

test("Wardrift explains the selected file before consent and respects cancellation", async () => {
  const view = workspace();
  await view.queue();
  assert.deepEqual(view.requests.map(request => request.url), [
    "/api/uploads/queue", "/api/uploads/preview?file=" + filename + "&service=wardrift"
  ]);
  assert.equal(JSON.parse(view.requests[0].options.body).confirm, false);
  assert.equal(view.prompts.length, 1);
  const { message, visible } = view.prompts[0];
  for (const detail of [filename, age, "Sharing is permanent."]) {
    assert.ok(visible.includes(detail));
    assert.ok(message.includes(detail));
  }
  assert.ok(message.endsWith("Share these files with the selected services?"));
});

test("consent queues the previewed selection once with the CSRF header", async () => {
  const view = workspace({ accept: true });
  await view.queue();
  const posts = view.requests.filter(request => request.options.method === "POST");
  assert.equal(view.prompts.length, 1);
  assert.equal(posts.length, 2);
  for (const [index, { url, options }] of posts.entries()) {
    assert.equal(url, "/api/uploads/queue");
    assert.equal(options.headers["X-CSRF-Token"], "test-csrf");
    assert.deepEqual(JSON.parse(options.body), {
      files: [filename], services: ["wardrift"], confirm: index === 1
    });
  }
});

test("an unavailable preview leaves the selection unconfirmed", async () => {
  const view = workspace({ accept: true, failedPreview: true });
  await view.queue();
  assert.match(view.root.textContent, /Preview unavailable/);
  assert.equal(view.prompts.length, 0);
  assert.equal(view.requests.filter(request => request.options.method === "POST").length, 1);
});

test("offline history labels every service and dates each total without fetching logos", async () => {
  const sources = [["wigle", "WI", "WiGLE"], ["wdgwars", "WD", "WDG Wars"], ["wardrift", "WR", "Wardrift"]];
  const services = {};
  for (const [name, initials] of sources) {
    services[name] = {
      initials, state: "saved", age_seconds: 3600, account: "<visitor>",
      history: [{ time: 1800000000, age_seconds: 172800, total: 42 }]
    };
  }
  const view = workspace({ services });
  await view.refresh();
  assert.deepEqual(view.requests.map(request => request.url), [
    "/api/uploads/state", "/api/uploads/ledger", "/api/uploads/stats"
  ]);
  assert.equal(tagged(view.root, "img").length, 0);
  const cards = tagged(view.root, "section");
  for (const [, initials, label] of sources) {
    const card = cards.find(node => node.getAttribute("aria-label") === label + " statistics");
    assert.ok(card, label);
    const heading = tagged(card, "h4")[0];
    assert.equal(heading.textContent, initials + " " + label + " · <visitor>");
    assert.equal(heading.children[0].getAttribute("aria-hidden"), "true");
    assert.match(card.textContent, /Cached 1 hour ago/);
    assert.ok(card.textContent.includes(new Date(1800000000000).toLocaleString()));
    assert.match(card.textContent, /2 days ago · 42/);
  }
});
