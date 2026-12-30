const assert = require("node:assert/strict");
const test = require("node:test");
const firmwareEnd = require("../src/ui/web/static/firmware_end.js");

const writes = ["flash", "restore", "flash-file", "erase"];
const kinds = [...writes, "backup", "cyd-detect", "sd-image", "os-image"];
const audiences = ["page", "monitor"];
const unknown = "Board state unknown. Check the board before retrying.";

test("a claim that nothing started or changed needs evidence", () => {
  for (const kind of kinds) for (const audience of audiences) {
    for (const value of [true, false, null, undefined, "false"]) {
      for (const busy of [true, false]) for (const success of [true, false]) {
        const event = { done: true, busy, success };
        if (value !== undefined) event[kind === "erase" ? "started" : "wrote"] = value;
        const { text, facts, good } = firmwareEnd(kind, event, audience);
        if (!(busy && kind === "backup") && !(writes.includes(kind) && value === false)) {
          assert.doesNotMatch([text, ...facts].join(" "), /did not start|nothing was written|nothing was erased/i,
            JSON.stringify({ kind, event, audience, text, facts }));
        }
        if (writes.includes(kind)) {
          assert.equal(good, success && !busy && value === true);
          if (typeof value !== "boolean" || (success && !value)) assert.equal(text, unknown);
        }
        if (audience === "monitor") assert.deepEqual(facts, []);
      }
    }
    if (kind === "flash") {
      assert.equal(firmwareEnd(kind, { busy: true }, audience).text, "Busy. This job did not start.");
    }
  }
});
const endings = [
  "The tool was stopped. No write was observed; whether the board changed is not known.",
  "The tool was stopped. Whether the board changed is not known.",
  "The tool ended without a result. No write was observed; whether the board changed is not known.",
  "The tool ended without a result. Whether the board changed is not known.",
  "The app stopped a program the tool started. Whether the board changed is not known.",
  "The app could not see the tool end, and it may still hold the port. No write was observed so far; whether the board changed is not known.",
  "The app could not see the tool end, and it may still hold the port. Whether the board changed is not known.",
];

test("uncertainty wins over a stop, busy port, apparent success or verification", () => {
  for (const kind of writes) for (const audience of audiences) {
    const key = kind === "erase" ? "started" : "wrote";
    for (const message of endings) {
      for (const fields of [{}, { [key]: false, verified: true, success: true },
        { [key]: true, observed: "nothing_told", success: true, busy: true }]) {
        assert.deepEqual(firmwareEnd(kind, { message, stopped: "cancelled", ...fields }, audience),
          { text: message, facts: [], good: false });
      }
    }
    for (const event of [{ [key]: true, success: false, verified: true }, { [key]: false, success: true },
      { [key]: false, verified: true }]) {
      const message = "  <em>Flashed and verified</em> ";
      assert.deepEqual(firmwareEnd(kind, { ...event, message }, audience),
        { text: unknown, facts: audience === "page" ? [message] : [], good: false });
    }
    for (const message of ["Erase DID NOT start here.", "Nothing was written.", "Nothing written.", "Nothing was erased."]) {
      for (const value of [null, undefined, "false", true]) {
        assert.deepEqual(firmwareEnd(kind, { [key]: value, message }, audience),
          { text: unknown, facts: [], good: false });
      }
    }
  }
});

test("messages are literal and never evidence of success", () => {
  const message = "  <em>Flashed and verified</em> ";
  for (const kind of kinds) {
    const event = { message, success: "true", wrote: true, started: true, verified: "true" };
    const result = firmwareEnd(kind, event);
    assert.equal(result.text, message);
    assert.equal(result.good, false);
    assert.deepEqual(firmwareEnd(kind, event, "monitor"), firmwareEnd(kind, { ...event, message: "" }, "monitor"));
  }
  for (const original of ["Flash failed", message]) {
    assert.deepEqual(firmwareEnd("flash", { message: original, wrote: null }),
      { text: unknown, facts: [original], good: false });
    for (const kind of writes) {
      assert.equal(firmwareEnd(kind, { message: original, observed: "nothing_told" }).text, original);
    }
  }
  for (const verified of [true, false, "false", null]) {
    const result = firmwareEnd("flash", { message: "Flash complete", success: true, wrote: true, verified });
    assert.deepEqual(result, { text: "Flash complete", facts: [
      verified === true ? "Verified." : "Contents unverified."], good: true });
  }
  assert.deepEqual(firmwareEnd("flash", { success: false, wrote: true, message: "Flash failed" }).facts,
    ["The board may have changed. Check it before retrying."]);
  assert.deepEqual(firmwareEnd("sd-image", { message: "Writing 99%" }).facts,
    ["Readback unconfirmed. Check the drive before use."]);
  assert.deepEqual(firmwareEnd("os-image", { message: "[withheld]", reason: "  Public  ", phase: "success" }),
    { text: "  Public  ", facts: ["Boot remains untested."], good: false });
});

test("a failure before any write keeps its words and says that nothing changed", () => {
  for (const kind of writes) {
    const [field, nothing] = kind === "erase" ? ["started", "Nothing was erased."] : ["wrote", "Nothing was written."];
    for (const message of ["Flash failed", "Restore failed."]) {
      const event = { done: true, success: false, [field]: false, message };
      assert.deepEqual(firmwareEnd(kind, event), { text: message, facts: [nothing], good: false });
      assert.deepEqual(firmwareEnd(kind, event, "monitor"),
        { text: message.replace(/\.$/, "") + ". " + nothing, facts: [], good: false });
      assert.deepEqual(firmwareEnd(kind, { ...event, busy: true }), { text: message, facts: [], good: false });
      assert.doesNotMatch(JSON.stringify(firmwareEnd(kind, { ...event, [field]: true })), /Nothing was/);
    }
    const said = { [field]: false, message: "Cancelled. " + nothing };
    assert.deepEqual(firmwareEnd(kind, said), { text: said.message, facts: [], good: false });
    assert.deepEqual(firmwareEnd(kind, said, "monitor"), { text: said.message, facts: [], good: false });
  }
});

test("absent or private text uses the final evidence alone", () => {
  const drive = "Drive state unknown. Check the drive before use.";
  const unverified = "Write reported. Contents unverified.";
  const busy = "Busy. This job did not start.";
  const cases = [
    ["backup", { success: true }, "Backup saved.", true],
    ["backup", { success: false }, "Backup failed. Refresh the list before retrying."],
    ["backup", {}, "Backup outcome unknown. Refresh the list before retrying."],
    ["backup", { busy: true }, busy],
    ["cyd-detect", { busy: true }, "Panel unknown. Choose manually."],
    ["os-image", { phase: "success", reason: "[withheld]" }, unverified],
    ["erase", { started: false }, "Nothing was erased."],
    ["erase", { started: true, success: true }, "Erase tool finished. Board contents unverified.", true],
    ["erase", { started: true, success: false }, unknown],
    ["erase", { started: false, busy: true }, busy],
  ];
  for (const kind of ["sd-image", "os-image"]) {
    cases.push([kind, { verified: true }, "Readback verified. Boot remains untested.", true],
      [kind, { verified: true, phase: "failed" }, drive],
      [kind, { verified: true, phase: "success", may_be_incomplete: true }, drive],
      [kind, {}, drive]);
  }
  for (const kind of writes.filter(kind => kind !== "erase")) {
    cases.push([kind, { wrote: true, success: true }, unverified, true],
      [kind, { wrote: true, success: true, verified: true }, "Written and verified.", true],
      [kind, { wrote: false }, "Nothing was written."], [kind, { busy: true, wrote: false }, busy],
      [kind, { wrote: true, verified: true }, unknown],
      [kind, { wrote: true, success: false }, unknown],
      [kind, { wrote: false, observed: "nothing_told" }, unknown],
      [kind, { wrote: true, success: true, stopped: "not gone" }, unknown]);
  }
  for (const [kind, event, text, good = false] of cases) for (const audience of audiences) {
    for (const message of ["", " \n ", "[withheld]", null, {}, 1, undefined]) {
      assert.deepEqual(firmwareEnd(kind, { ...event, message }, audience), { text, facts: [], good });
    }
  }
});

test("a flash is written in the mode asked for, else the profile's own, else one nobody can name", () => {
  const { flashMode, modeWords } = globalThis.CCFirmwareDisplay;
  assert.deepEqual(Object.keys(modeWords), ["", "app", "full"]);
  const names = { app: "App only", full: "Full" };
  for (const asked of ["", "app", "full", undefined, "dio"]) for (const own of ["", "app", "full", undefined, "dio"]) {
    const expected = names[asked] ? { mode: asked, words: modeWords[asked] } :
      names[own] ? { mode: own, words: "The profile chooses " + names[own] + ". " + modeWords[own] } :
        { mode: "", words: modeWords[""] };
    assert.deepEqual(flashMode(asked, own), expected, JSON.stringify([asked, own]));
  }
});

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const read = file => fs.readFileSync(path.join(__dirname, "../src/ui/web", file), "utf8");
const settle = () => new Promise(resolve => setImmediate(resolve));
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });

function page(fetch) {
  const listeners = {}, nodes = {}, posts = [];
  function element() {
    return {
      textContent: "", value: "", style: {}, dataset: {}, children: [], selectedOptions: [],
      classList: { toggle() {} }, content: { cloneNode: element },
      addEventListener(name, fn) { this[name] = fn; },
      replaceChildren(...children) { this.children = children; },
      appendChild(child) { this.children.push(child); },
      add(child) { this.appendChild(child); },
      after(next) { this.nextElementSibling = next; },
      focus() { this.focused = true; }
    };
  }
  const get = id => nodes[id] ||= element();
  const io = () => ({ connected: true, on(name, fn) { listeners[name] = fn; } });
  const context = vm.createContext({
    document: { getElementById: get, createElement: element },
    io, window: { confirm: () => true, CCViews: {}, io, addEventListener() {} }, Option: function () {},
    setTimeout() {}, clearTimeout() {},
    fetch: async (url, init) => {
      if (init?.method === "POST") posts.push(url);
      return fetch(url);
    }
  });
  const run = code => vm.runInContext(code, context);
  run(read("static/firmware_end.js"));
  return { get, run, context, listeners, posts };
}

function checkEnd(node, text) {
  assert.equal(node.textContent, text);
  assert.equal(node.dataset.end, "");
  assert.equal(node.nextElementSibling.dataset.endFacts, "");
  return node.nextElementSibling.children.map(child => child.textContent);
}

function flashPage(fetch) {
  const p = page(fetch);
  for (const file of ["base", "flash"]) {
    const html = read("templates/" + file + ".html");
    const open = '<script nonce="{{ csp_nonce }}">';
    const from = html.lastIndexOf(open) + open.length;
    p.run(html.slice(from, html.indexOf("</script>", from)));
  }
  p.get("port-select").value = "USB";
  p.get("profile-select").value = "board";
  return p;
}

const job = { port: "USB", profile: "board", flash: "aaaabbbb" };
const begun = "The tool had begun to write and was not seen to finish. The board may hold part of the new firmware.";
test("Flash shows a matching end intact, even before the receipt", async () => {
  for (const message of [...endings, begun, " <b>Done</b> "]) {
    const { get, listeners } = flashPage(() => reply(job));
    const start = get("btn-flash").click();
    const event = { ...job, done: true, stopped: "output held", message, wrote: endings.includes(message) ? null : true };
    for (const key of Object.keys(job)) listeners.flash_progress({ ...event, [key]: "wrong", message: "Other" });
    listeners.flash_progress({ ...job, percent: 100, message: "Finishing" });
    listeners.flash_progress(event);
    await start;
    listeners.flash_progress({ ...event, message: "Late" });
    const facts = checkEnd(get("flash-status"), message);
    assert.ok(!facts.some(line => /Stopped|Retry/.test(line)));
    assert.equal(get("flash-log").children.at(-1).textContent, message);
  }
});

test("Flash keeps an unseen end distinct from a confirmed stop", async () => {
  const { get, listeners } = flashPage(() => reply(job));
  await get("btn-flash").click();
  const message = "esptool printed nothing for 5 minutes, so the app asked it to end. The app could not see the tool end, and it may still hold the port. Whether anything was written is not known. Press the board's reset button before you use it again.";
  listeners.flash_progress({ ...job, done: true, success: false, wrote: null, stopped: "silent",
    not_read: "ended", message });
  assert.doesNotMatch(checkEnd(get("flash-status"), message).join(" "), /ended|retry/i);
});

test("Flash preserves portless copy uncertainty, busy identity and missing receipts", async () => {
  const uf2 = { ...job, port: "" };
  const { get, listeners } = flashPage(() => reply(uf2));
  await get("btn-flash").click();
  listeners.flash_busy({ ...uf2, flash: "other" });
  listeners.flash_progress({ ...uf2, done: true, wrote: true, success: true, backend: "uf2",
    verified: false, message: "Copied to <card>." });
  assert.match(checkEnd(get("flash-status"), "Copied to <card>.").join(" "), /acceptance unknown/i);
  await get("btn-flash").click();
  assert.equal(get("flash-status").nextElementSibling.children.length, 0);
  listeners.flash_busy({ ...uf2, message: "Occupied." });
  checkEnd(get("flash-status"), "Occupied.");
  const missing = flashPage(() => reply({ ...job, flash: "" }));
  await missing.get("btn-flash").click();
  assert.equal(missing.get("flash-status").textContent, unknown);
});

async function sdPage(start, socket = true) {
  const p = page(url => {
    if (url.includes("images?")) return reply({ images: [{ name: "card" }] });
    if (url.endsWith("drives")) return reply({ drives: [{ device: "disk", size: 1e9 }] });
    if (url.endsWith("cancel")) return reply({ message: "Stop requested" });
    return start();
  });
  if (!socket) delete p.context.window.io;
  p.run(read("static/sd.js"));
  p.get("sd-profile").value = "sample";
  await p.get("sd-find-images").click();
  await p.get("sd-find-drives").click();
  p.get("sd-image").value = "card";
  p.get("sd-drive").value = "disk";
  p.get("sd-drive").change();
  assert.match(p.get("sd-review").textContent, /All data/);
  return p;
}

const driveUnknown = "Drive state unknown. Check the drive before use.";
test("SD disconnect, late cancellation and unrelated frames cannot decide readback", async () => {
  const id = { work: "abc", device: "disk" };
  const { get, listeners, posts } = await sdPage(() => reply(id));
  const status = get("sd-status");
  await get("sd-write").click();
  listeners.disconnect();
  assert.equal(status.textContent, driveUnknown);
  const stop = get("sd-cancel").click();
  const end = { ...id, done: true, verified: false, message: "Writing 100%" };
  for (const key of Object.keys(id)) listeners.sd_progress({ ...end, [key]: "other", message: "Other" });
  listeners.sd_progress(end);
  await stop;
  listeners.sd_progress({ ...id, message: "Late" });
  assert.deepEqual(checkEnd(status, end.message), ["Readback unconfirmed. Check the drive before use."]);
  assert.deepEqual(posts, ["/api/sd/write", "/api/cancel"]);
  const pending = get("sd-write").click();
  listeners.sd_progress({ ...id, work: "abc", done: true, verified: true, message: "Read back." });
  await pending;
  assert.deepEqual(checkEnd(status, "Read back."), ["Boot remains untested."]);
});

test("SD distinguishes an unavailable socket from a lost start", async () => {
  for (const start of [() => reply({}), () => reply({}, 503), () => { throw Error("offline"); }]) {
    const { get } = await sdPage(start);
    await get("sd-write").click();
    assert.equal(get("sd-status").textContent, driveUnknown);
  }
  const { get, posts } = await sdPage(null, false);
  await get("sd-write").click();
  assert.equal(get("sd-status").textContent, "Live job status is unavailable.");
  assert.deepEqual(posts, []);
});

test("OS rechecks the same work after a lost poll and separates incomplete warnings", async () => {
  const { get, run, context } = page();
  run(read("static/os_images.js"));
  const disk = { selection: "chosen", labels: [] };
  const posts = [], id = { work_id: "one" };
  const statuses = [
    { ...id, phase: "ready", preview: { disk, verification: "unverified" } },
    null, { work_id: "another", terminal: true, message: "Other" },
    { ...id, terminal: true, message: " <failed> ", may_be_incomplete: true }
  ];
  context.window.CCViews["device-sw"]({
    revealNativeControls() {}, whenFirstShown(node, fn) { fn(); },
    async postJSON(url) { posts.push(url); return id; },
    async getJSON(url) {
      if (url.endsWith("images")) return [{ id: "local" }];
      if (url.includes("choices")) return { images: [], drives: [disk] };
      assert.match(url, /work_id=one$/);
      return statuses.shift() || Promise.reject(404);
    }
  });
  await settle();
  get("os-select").value = get("os-target").value = "0";
  get("os-target").change();
  await get("os-prepare").click();
  await settle();
  for (const key of ["os-ack-target", "os-ack-unverified"]) {
    assert.equal(get("os-write").disabled, true);
    get(key).checked = true;
    get(key).change();
  }
  await get("os-write").click();
  for (let i = 0; i < 2; i++) {
    await settle();
    assert.equal(get("os-status").textContent, driveUnknown);
    assert.equal(get("os-retry").hidden, false);
    get("os-retry").click();
  }
  await settle();
  assert.deepEqual(checkEnd(get("os-status"), " <failed> "), [
    "The drive may be incomplete and must be written again.", "Rescan before another write."]);
  assert.equal(get("os-ack-target").checked, false);
  assert.deepEqual(posts, ["/api/os/work", "/api/os/work/confirm"]);
});

test("Flash never calls a lost POST a refusal", async () => {
  for (const [start, refusal] of [
    [() => reply({ error: "closed" }, 503), "closed"],
    [() => reply({}, 409), "The flash request was refused. Check the selected port and build."],
    [() => reply({}, 408)], [() => reply({}, 503)],
    [() => ({ ok: false, status: 409, json: async () => { throw SyntaxError("HTML"); } })],
    [() => { throw Error("offline"); }]
  ]) {
    const { get, posts } = flashPage(start);
    await get("btn-flash").click();
    assert.equal(get("flash-status").textContent, refusal || unknown);
    assert.deepEqual(posts, ["/api/flash"]);
  }
});
