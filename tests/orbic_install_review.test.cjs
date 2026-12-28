// The older Orbic card shows the server's review, and sends the password only after a yes to it.
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");

const source = fs.readFileSync(
  path.join(__dirname, "../src/ui/web/static/views/device-orbic.js"), "utf8");
const PASSWORD = "not-a-real-one";

async function press(review, agree) {
  const els = {}, sent = [], asked = [], events = {};
  const document = {
    getElementById: id => els[id] ||= {
      style: {}, value: "", addEventListener: (name, fn) => { events[name] = fn; } }
  };
  document.getElementById("orbic-pw").value = PASSWORD;
  const button = document.getElementById("orbic-install");
  const window = { CSRF_TOKEN: "t", confirm: words => { asked.push(words); return agree; } };
  vm.runInNewContext(source, {
    window, document, console,
    fetch: async (url, options) => {
      sent.push([url, JSON.parse(options.body)]);
      return { json: async () => review };
    }
  });
  window.CCViews["device-orbic"]({
    esc: String, getJSON: async () => ({}),
    postJSON: async (url, body) => { sent.push([url, body]); return { ok: true, log: ["Rebooting"] }; }
  });
  events.click({ preventDefault() {}, target: {
    closest: name => name === "#orbic-install" ? button : null } });
  for (let turn = 0; turn < 20; turn++) await Promise.resolve();
  return { sent: JSON.parse(JSON.stringify(sent)), asked, button, log: els["orbic-log"].textContent };
}

const REVIEW = { error: "Review this install and confirm it.", review: "To 02:00:00:00:00:01", confirm: "abc" };
const URL = "/api/rayhunter/install";

test("a yes to the server's review sends the password with what was confirmed", async () => {
  const { sent, asked, log } = await press(REVIEW, true);
  assert.deepEqual(asked, [REVIEW.review]);
  assert.deepEqual(sent, [[URL, {}], [URL, { admin_password: PASSWORD, confirm: "abc" }]]);
  assert.match(log, /Install complete/);
});

test("a no, or a refusal, sends no password", async () => {
  const no = await press(REVIEW, false);
  assert.deepEqual(no.sent, [[URL, {}]]);
  assert.equal(no.button.disabled, false);
  const far = await press({ error: "not_here", message: "Only at this computer." }, true);
  assert.deepEqual([far.sent, far.asked], [[[URL, {}]], []]);
  assert.match(far.log, /Only at this computer/);
});
