const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const { fakeDocument, tagged } = require("./fake_dom.cjs");

const empty = { available: true, mode: "manual", waiting: 0, waiting_files: [] };
const queued = {
  available: true, mode: "auto", waiting: 2,
  waiting_files: [
    { name: "ready.csv", ready: true, services: { wigle: "pending" } },
    { name: "<missing>.csv", ready: false, services: { wigle: "pending", wardrift: "retry" } }
  ]
};

async function workspace() {
  const document = fakeDocument();
  const nodes = {};
  for (const id of ["field-status-root", "uploads-root", "railtab-drive", "subtab-drive-share", "subtab-drive-session"]) {
    nodes[id] = document.createElement(id.endsWith("root") ? "div" : "button");
  }
  document.getElementById = id => nodes[id];
  document.addEventListener = () => {};
  const header = nodes["field-status-root"], share = nodes["uploads-root"];
  share.getClientRects = () => [];
  const replies = {
    "/api/drive/state": { active: false },
    "/api/uploads/state": empty,
    "/api/uploads/ledger": { entries: [] },
    "/api/uploads/stats": {}
  };
  const window = {
    document, CCDrive: { statusText: () => "Drive idle" },
    addEventListener() {}, setTimeout() {}, clearTimeout() {},
    async fetch(url, options) {
      assert.ok(Object.hasOwn(replies, url), url);
      assert.equal(options.method || "GET", "GET");
      const data = await replies[url];
      return { ok: data !== null, json: async () => data || { error: "not_available" } };
    }
  };
  const context = vm.createContext({ window, document, AbortController });
  function load(name) {
    const file = require.resolve("../src/ui/web/static/" + name);
    vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  }
  load("field_status.js");
  await new Promise(resolve => setImmediate(resolve));
  load("uploads_panel.js");
  const [drive, queue] = tagged(header, "button");
  function agree(text) {
    assert.equal(queue.textContent, text);
    assert.ok(tagged(share, "p")[0].textContent.endsWith(text), share.textContent);
  }
  return { window, document, nodes, share, drive, queue, replies, agree };
}

test("header and Share follow the latest upload state, including zero and outages", async () => {
  const { window, replies, agree, share } = await workspace();
  agree("0 queued");
  replies["/api/uploads/state"] = queued;
  replies["/api/uploads/stats"] = null;
  await window.CCUploads.refresh();
  agree("2 waiting · 1 to requeue");
  assert.match(share.textContent, /Automatic uploads/);
  assert.match(share.textContent, /<missing>\.csv.*Other waiting files.*ready\.csv/s);
  replies["/api/uploads/state"] = null;
  await window.CCFieldStatus.refresh();
  agree("Queue unavailable");
  assert.doesNotMatch(share.textContent, /\.csv|2 waiting/);
  replies["/api/uploads/state"] = empty;
  await window.CCUploads.refresh();
  agree("0 queued");
  replies["/api/uploads/state"] = { ...empty, available: false };
  await window.CCUploads.refresh();
  agree("Queue unavailable");
});

test("a slow header read cannot replace a newer Share count", async () => {
  const { window, replies, agree } = await workspace();
  let finish;
  replies["/api/uploads/state"] = new Promise(resolve => { finish = resolve; });
  const late = window.CCFieldStatus.refresh();
  replies["/api/uploads/state"] = { available: true, queue: queued };
  await window.CCUploads.refresh();
  finish(empty);
  await late;
  agree("2 waiting · 1 to requeue");
});

test("keyboard activation opens Share at files to requeue and keeps Drive separate", async () => {
  const { window, document, nodes, share, drive, queue, replies } = await workspace();
  const opened = [];
  for (const id of ["railtab-drive", "subtab-drive-share", "subtab-drive-session"]) {
    nodes[id].addEventListener("click", () => opened.push(id));
  }
  replies["/api/uploads/state"] = queued;
  await window.CCFieldStatus.refresh();
  assert.equal(queue.type, "button");
  assert.match(queue.getAttribute("aria-label"), /Share.*1 to requeue/);
  queue.focus();
  const enter = queue.fire("keydown", { key: "Enter" });
  if (!enter.prevented) queue.fire("click", { detail: 0 });
  assert.deepEqual(opened, ["railtab-drive", "subtab-drive-share"]);
  const heading = document.activeElement;
  assert.equal(heading.textContent, "Files to requeue");
  assert.equal(heading.tabIndex, -1);
  const files = share.children[share.children.indexOf(heading) + 1];
  assert.deepEqual(JSON.parse(files.textContent), [queued.waiting_files[1]]);
  replies["/api/uploads/state"] = { ...queued, waiting: 1, waiting_files: [queued.waiting_files[0]] };
  await window.CCUploads.refresh();
  assert.equal(document.activeElement, heading);
  assert.equal(heading.textContent, "Waiting files");
  drive.click();
  assert.equal(document.activeElement, nodes["subtab-drive-session"]);
});
