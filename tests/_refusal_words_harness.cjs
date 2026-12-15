/* The Settings, gate and activity log cards run on a fake page.
 * Settings uses the /api/remote-access handler from reform.js.
 *
 * settings_remote_access.test.cjs imports the helpers directly.
 * test_made_at_this_computer_is_asked_of_the_request.py calls this
 * script with a view name, status and JSON body from the route.
 * It reads the displayed text as JSON.
 */
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const { fakeDocument, all, button } = require("./fake_dom.cjs");

const STATIC = path.join(__dirname, "..", "src", "ui", "web", "static");
// A Windows checkout has CRLF line ends; the markers below are written with LF.
const reform = fs.readFileSync(path.join(STATIC, "reform.js"), "utf8").replace(/\r\n/g, "\n");

function cut(startText, endText) {
  const start = reform.indexOf(startText);
  const end = reform.indexOf(endText, start);
  if (start < 0 || end < 0) throw new Error("reform.js marker not found: " + startText);
  return reform.slice(start, end + endText.length);
}
const REMOTE = cut("  function esc(s) {", "\n  }\n") +
  cut('    var remote = document.getElementById("set-remote");', "\n    }\n");

async function settle() { for (let n = 0; n < 30; n++) await Promise.resolve(); }

const reply = (status, body) => ({ status, json: async () => body });
const shownTexts = root => all(root, node => node.shown && node.own).map(node => node.own);

/* Keep both the markup and the text a person reads
 * after /api/remote-access replies. */
async function settingsRemote(body) {
  const els = {};
  const document = { getElementById(id) {
    return els[id] || (els[id] = { id, textContent: "", innerHTML: "", className: "", value: "" });
  } };
  const context = vm.createContext({ document, location: { origin: "http://127.0.0.1:5000", protocol: "http:" },
    getJSON: () => Promise.resolve(body) });
  vm.runInContext(REMOTE + "\nloadRemote();", context);
  await settle();
  const html = els["set-remote"].innerHTML;
  const read = html.split("<br>").map(line => line.replace(/<[^>]*>/g, "").replace(/&nbsp;/g, " ")
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&"));
  return { html, read };
}

/* Only the reply to the drive list request varies. */
async function gateCard(status, body) {
  const doc = fakeDocument(), root = doc.createElement("div");
  const state = { state: "configured", policy: "both", has_password: true, has_key: false, key_id: null,
    vault: "ok", vault_factors: ["password"], locked: false, remaining_secs: 0, duress_threshold: 0 };
  const answers = { "/api/gate-status": reply(200, state), "/api/gate/drives": reply(status, body),
    "/api/gate/duress": reply(500, null) };
  require(path.join(STATIC, "gate_card.js")).mount(doc, root, { fetch: async url => answers[url], csrf: "tok" });
  await settle();
  return shownTexts(root);
}

/* The supplied reply is for clearing the log. */
async function activityLog(status, body) {
  const doc = fakeDocument(), root = doc.createElement("div");
  const answers = { "/api/activity-log": reply(200, { kept: true, records: [] }),
    "/api/activity-log/clear": reply(status, body) };
  require(path.join(STATIC, "activity_log.js")).mount(doc, root, { fetch: async url => answers[url], csrf: "tok" });
  await settle();
  for (const label of ["Clear the log…", "Clear the log"]) {
    button(root, label).click();
    await settle();
  }
  return shownTexts(root);
}

module.exports = { settingsRemote, gateCard, activityLog };

if (require.main === module) {
  const [view, status, body] = process.argv.slice(2);
  const views = { settings: () => settingsRemote(JSON.parse(body)),
    gate: () => gateCard(Number(status), JSON.parse(body)),
    activity: () => activityLog(Number(status), JSON.parse(body)) };
  views[view]().then(shown => process.stdout.write(JSON.stringify(shown)));
}
