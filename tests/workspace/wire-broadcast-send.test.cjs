"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
global.WorkspaceRoutes = require("../../src/ui/web/workspace/kit/routes.js");
const send = require("../../src/ui/web/workspace/pages/operate/broadcast/wire-broadcast-send.js");
const manifest = require("../../src/ui/web/workspace/pages/operate/broadcast/wire-broadcast-send.json");

// Just enough of a document for the panel: elements, text, values, events and lookups.
function fakeDocument() {
  const doc = Object.assign(new EventTarget(), {
    createElement: tag => element(doc, tag),
    getElementById: id => find(doc.body, node => node.id === id),
  });
  doc.body = element(doc, "body");
  return doc;
}

function element(doc, tag) {
  const listeners = {};
  let text = "";
  let chosen = "";
  return {
    tag, ownerDocument: doc, children: [], attributes: {}, className: "", id: "", checked: false,
    type: "", disabled: false, title: "",
    get value() {
      if (tag !== "select") return chosen;
      const values = this.children.map(option => option.value);
      return values.includes(chosen) ? chosen : values[0] ?? "";
    },
    set value(next) { chosen = String(next); },
    get textContent() { return text + this.children.map(child => child.textContent).join(""); },
    set textContent(next) { this.children = []; text = String(next); },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { text = ""; this.children = [...nodes]; },
    setAttribute(name, next) { this.attributes[name] = String(next); },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter(f => f !== fn); },
    fire(type, fields = {}) {
      return Promise.all((listeners[type] || []).map(fn => fn({ type, ...fields })));
    },
  };
}

function find(node, test) {
  if (test(node)) return node;
  for (const child of node.children) {
    const found = find(child, test);
    if (found) return found;
  }
  return null;
}

function all(node, test, out = []) {
  if (test(node)) out.push(node);
  for (const child of node.children) all(child, test, out);
  return out;
}

const byLabel = (root, words) => find(root, node => node.tag === "label" &&
  node.textContent.startsWith(words)).children[0];
const button = (root, words) => find(root, node => node.tag === "button" &&
  node.textContent.startsWith(words));
const rows = table => table.children.slice(1).map(row => row.children.map(cell => cell.textContent));

const BOARDS = [{ port: "COM7", firmware: "marauder", connected: true },
  { port: "COM8", firmware: "flipper", connected: true }];

function intent(verb, id, qualifiers, ports, fields = {}) {
  return {
    verb, label: verb === "find_aps" ? "Find APs" : "Deauth All", signature: "sig-" + verb,
    ready: ports.length, held: 0, held_ports: [], skipped_boards: [],
    plan: { boards: ports.map(port => ({ port, firmware: "marauder", lines: ["scanall"] })),
      words: qualifiers.length ? "CONTROLLED-LAB-ONLY WARNING" : "" },
    send: { id, dangerClass: ["TX"], qualifiers }, ...fields,
  };
}

function plan(request) {
  const ports = request.ports ? JSON.parse(request.ports) : null;
  const named = ports || [];
  const line = request.command && ports ? { send: request.command.startsWith("attack")
    ? { id: "broadcast.lineLab", dangerClass: ["TX"], qualifiers: ["lab-only"] }
    : { id: "broadcast.line", dangerClass: ["TX"], qualifiers: [] } } : null;
  return { boards: BOARDS, ports, line, intents: [
    intent("find_aps", "broadcast.transmit", [], named),
    intent("deauth_all", "broadcast.transmitLab", ["lab-only"], named)] };
}

const SENT = { results: [{ port: "COM7", status: "sent", written: 1, of: 1, detail: "" }],
  skipped_boards: [] };
// The send went and no readable reply came back.
const LOST = Symbol("lost");

function rig(answers = {}, capabilities = {}) {
  const doc = fakeDocument();
  const page = doc.createElement("main");
  page.id = "document";
  const said = doc.createElement("p");
  said.id = "command-announcement";
  doc.body.append(page, said);
  const root = doc.createElement("div");
  page.append(root);
  const calls = [];
  const context = {
    requests: {}, capabilities,
    registry: { reason: () => "" },
    attempt: async (id, request) => {
      calls.push([id, request]);
      const table = { [send.PLAN]: plan, ...answers };
      const answer = id in table ? table[id] : SENT;
      const result = typeof answer === "function" ? answer(request) : answer;
      if (result === null) return { state: "refused" };
      return result === LOST ? { state: "unknown" } : { state: "done", result };
    },
  };
  const view = send.mount(root, context);
  return { doc, page, said, root, calls, context, view };
}

async function planned(root, ...ports) {
  await button(root, "Plan for checked boards").fire("click");
  for (const port of ports) {
    const box = byLabel(root, port);
    box.checked = true;
    await box.fire("change");
  }
  await button(root, "Plan for checked boards").fire("click");
}

test("the checked stop and the menu take the same boxes without a new plan", async () => {
  const { root, context, calls, view } = rig();
  const stop = button(root, "Stop checked devices · STOP");
  assert.ok(stop);
  assert.equal(stop.disabled, true);
  assert.equal(stop.title, "Check at least one board.");
  assert.equal("broadcast.stop" in context.requests, false);
  await button(root, "Plan for checked boards").fire("click");
  const box = byLabel(root, "COM8");
  box.checked = true;
  await box.fire("change");
  assert.equal(stop.disabled, false);
  const request = { ports: '["COM8"]' };
  assert.deepEqual(context.requests["broadcast.stop"], request);
  await stop.fire("click");
  assert.deepEqual(calls.slice(1), [["broadcast.stop", request]]);
  box.checked = false;
  await box.fire("change");
  assert.equal(stop.disabled, true);
  assert.equal("broadcast.stop" in context.requests, false);
  box.checked = true;
  await box.fire("change");
  view.unmount();
  assert.equal("broadcast.stop" in context.requests, false);
});

const STOP = "broadcast.stop";
const STOPPED = {
  checkedStop: true, verb: "stop_all", ports: ["COM8", "COM7"],
  results: [{ port: "COM7", status: "owed", written: 0, of: 1, detail: "Busy", owed_id: 42 }],
  skipped_boards: [{ port: "COM8", reason: "No longer in the list. Nothing was sent." }],
  owed_stops: [{ port: "COM7", state: "owed", owed_id: 42 }]
};

test("a stop takes the current boxes during a pending send and stays free", async () => {
  const { root, calls, context } = rig();
  await planned(root, "COM8");
  let finish;
  context.attempt = (id, data) => {
    calls.push([id, data]);
    if (id === STOP) return Promise.resolve({ state: "done", result: STOPPED });
    return new Promise(resolve => { finish = resolve; });
  };
  const pending = button(root, "Send intent").fire("click");
  const box = byLabel(root, "COM7");
  box.checked = true;
  await box.fire("change");
  const stop = button(root, "Stop checked devices");
  assert.equal(stop.disabled, false);
  const request = { ports: '["COM8","COM7"]' };
  assert.deepEqual(context.requests[STOP], request);
  const stopping = stop.fire("click");
  assert.deepEqual(calls.at(-1), [STOP, request]);
  assert.equal(stop.disabled, false);
  await stopping;
  assert.equal(button(root, "Plan for checked boards").disabled, true);
  const [, receiptTable] = all(root, node => node.tag === "table");
  assert.deepEqual(rows(receiptTable), [
    ["COM8", "skipped", "", "No longer in the list. Nothing was sent.", ""],
    ["COM7", "owed", "0 of 1", "Busy", "42"]]);
  assert.match(root.textContent, /A write does not confirm a stop\./);
  finish({ state: "done", result: SENT });
  await pending;
  assert.doesNotMatch(root.textContent, /A write does not confirm a stop\./);
});

test("menu stops keep their own order, skipped reason and outstanding stop IDs", async () => {
  const { root, page, calls } = rig();
  const [, receiptTable] = all(root, node => node.tag === "table");
  const error = "No connected board can do this. Nothing was sent.";
  await page.fire("result", { detail: { ...STOPPED, error, results: [], ports: ["COM8"],
    skipped_boards: [{ port: "COM8", reason: "not connected" }],
    owed_stops: [{ port: "COM8", state: "owed", owed_id: 17 }] } });
  assert.deepEqual(rows(receiptTable), [["COM8", "skipped", "", "not connected", "17"]]);
  assert.ok(root.textContent.includes(error));
  await page.fire("result", { detail: { ...SENT, verb: "stop_all" } });
  assert.deepEqual(rows(receiptTable), [["COM8", "skipped", "", "not connected", "17"]]);
  assert.deepEqual(calls, []);
});

test("the latest stop record decides which ID is still owed", () => {
  const receipt = state => send.receipts({ ...STOPPED,
    owed_stops: [{ port: "COM7", state, owed_id: state === "owed" ? 43 : 42 }] })[1];
  assert.equal(receipt("sent").owed, undefined);
  assert.equal(receipt("owed").owed, 43);
});

const STOP_A = { ...SENT, verb: "stop_all", checkedStop: true, ports: ["COM7"] };

test("a press clears the previous receipt before the new stop returns", async () => {
  const { root, context, page } = rig();
  await planned(root, "COM7");
  const stop = button(root, "Stop checked devices");
  const status = find(root, node => node.attributes.role === "status");
  const [, current] = all(root, node => node.tag === "table");
  await page.fire("result", { detail: STOP_A });
  assert.equal(rows(current).length, 1);
  let finish;
  context.attempt = () => new Promise(resolve => { finish = resolve; });
  const pending = stop.fire("click");
  assert.deepEqual(rows(current), []);
  assert.match(status.textContent, /Stop requested/);
  assert.doesNotMatch(root.textContent, /A write does not confirm a stop/);
  assert.equal(stop.disabled, false);
  finish({ state: "done", result: STOP_A });
  await pending;
  assert.equal(rows(current).length, 1);
});

for (const [state, message] of [
  ["refused", "Not stopped. Board unavailable."],
  ["unknown", "Stop unconfirmed. Check each board."]
]) {
  test("a late receipt stays separate from a newer " + state + " stop", async () => {
    const { root, context, page } = rig();
    await planned(root, "COM7");
    const stop = button(root, "Stop checked devices");
    const status = find(root, node => node.attributes.role === "status");
    const [, current] = all(root, node => node.tag === "table");
    const replies = [];
    context.attempt = () => new Promise(resolve => replies.push(resolve));
    const first = stop.fire("click");
    const second = stop.fire("click");
    replies[1]({ state, reason: "Board unavailable." });
    await second;
    assert.equal(status.textContent, message);
    await page.fire("result", { detail: STOP_A });
    assert.equal(status.textContent, message);
    replies[0]({ state: "done", result: STOP_A });
    await first;
    assert.equal(status.textContent, message);
    assert.deepEqual(rows(current), []);
    assert.match(root.textContent, /Earlier stop 1/);
    assert.equal(root.textContent.match(/1 of 1/g)?.length, 1);
    await page.fire("result", { detail: SENT });
    assert.equal(status.textContent, message);
    assert.equal(replies.length, 2);
  });
}

test("a late refusal cannot replace a newer success", async () => {
  const { root, context, page } = rig();
  await planned(root, "COM7");
  const stop = button(root, "Stop checked devices");
  const status = find(root, node => node.attributes.role === "status");
  const replies = [];
  context.attempt = () => new Promise(resolve => replies.push(resolve));
  const first = stop.fire("click");
  const second = stop.fire("click");
  await page.fire("result", { detail: STOP_A });
  replies[1]({ state: "done", result: STOP_A });
  await second;
  replies[0]({ state: "refused", reason: "Busy." });
  await first;
  assert.match(status.textContent, /1 board receipts/);
  assert.equal(root.textContent.match(/1 of 1/g)?.length, 1);
  assert.match(root.textContent, /Earlier stop 1.*Not stopped. Busy\./);
});

test("a refused or unanswered stop never repeats itself or borrows another reason", async () => {
  const { root, context, said, page } = rig();
  await planned(root, "COM7");
  const status = find(root, node => node.attributes.role === "status");
  const stop = button(root, "Stop checked devices");
  said.textContent = "Another command.";
  let attempts = 0;
  for (const [outcome, words] of [
    [{ state: "refused", reason: "Unavailable." }, "Not stopped. Unavailable."],
    [{ state: "unknown" }, "Stop unconfirmed. Check each board."]]) {
    await page.fire("result", { detail: STOP_A });
    assert.match(root.textContent, /1 of 1/);
    context.attempt = async () => { attempts++; return outcome; };
    await stop.fire("click");
    assert.equal(status.textContent, words);
    assert.doesNotMatch(root.textContent, /1 of 1|A write does not confirm a stop/);
    assert.equal(stop.disabled, false);
  }
  assert.equal(attempts, 2);
});

test("a checked board's row says what it would be sent or why not", () => {
  const item = intent("find_aps", "broadcast.transmit", [], ["COM7"], {
    skipped_boards: [{ port: "COM8", firmware: "flipper", reason: "unsupported by this firmware",
      kind: "unsupported" }] });
  assert.deepEqual(send.planRows(item, ["COM7", "COM8", "COM9"]), [
    { port: "COM7", firmware: "marauder", state: "Ready", detail: "scanall" },
    { port: "COM8", firmware: "flipper", state: "Skipped", detail: "unsupported by this firmware" },
    { port: "COM9", firmware: "", state: "Skipped", detail: "Not in the plan. Plan again." }]);
  const gated = { ...item, skipped_boards: [{ port: "COM7", kind: "at_gate" }] };
  assert.equal(send.blocked(gated, ["COM7"]),
    "A checked board is at its safety gate. The whole send is blocked.");
  assert.equal(send.blocked({ ...item, ready: 0 }, ["COM8"]),
    "No checked board is ready for this intent.");
  assert.equal(send.blocked(item, ["COM7"]), "");
});

test("every board the send named gets a receipt, a refused one with its reason", () => {
  assert.deepEqual(send.receipts({
    results: [{ port: "COM7", status: "sent", written: 2, of: 2, detail: "" },
      { port: "COM9", status: "skipped", kind: "changed_since_review",
        detail: "This board changed after the review. Nothing was sent to it." },
      { port: "COM5", error: "Port busy" }],
    skipped_boards: [{ port: "COM8", reason: "unsupported by this firmware" }] }), [
    { port: "COM7", status: "sent", count: "2 of 2", detail: "" },
    { port: "COM9", status: "skipped", count: "",
      detail: "This board changed after the review. Nothing was sent to it." },
    { port: "COM5", status: "failed", count: "", detail: "Port busy" },
    { port: "COM8", status: "skipped", count: "", detail: "unsupported by this firmware" }]);
});

test("the panel asks nothing on its own and sends only for the boards it planned", async () => {
  const { root, calls, context } = rig();
  assert.deepEqual(calls, []);
  const sendButton = button(root, "Send intent");
  await button(root, "Plan for checked boards").fire("click");
  assert.deepEqual(calls[0], [send.PLAN, { ports: "", command: "" }]);
  assert.equal(sendButton.title, "Check at least one board.");
  const box = byLabel(root, "COM7");
  box.checked = true;
  await box.fire("change");
  assert.equal(sendButton.title, "Plan again for the checked boards.");
  await button(root, "Plan for checked boards").fire("click");
  assert.deepEqual(calls[1], [send.PLAN, { ports: '["COM7"]', command: "" }]);
  assert.equal(sendButton.disabled, false);
  assert.equal(sendButton.textContent, "Send intent · TX");
  assert.deepEqual(context.requests["broadcast.transmit"], { verb: "find_aps",
    signature: "sig-find_aps", ports: '["COM7"]', consent: false });
  await sendButton.fire("click");
  assert.deepEqual(calls[2], ["broadcast.transmit", { verb: "find_aps",
    signature: "sig-find_aps", ports: '["COM7"]', consent: false }]);
  const [, receiptTable] = all(root, node => node.tag === "table");
  assert.deepEqual(rows(receiptTable), [["COM7", "sent", "1 of 1", ""]]);
});

test("a labelled intent waits for authorized use and goes to its own labelled command",
  async () => {
    const { root, calls } = rig();
    await planned(root, "COM7");
    const choice = byLabel(root, "Intent");
    choice.value = "deauth_all";
    await choice.fire("change");
    const sendButton = button(root, "Send intent");
    assert.equal(sendButton.textContent, "Send intent · TX · lab-only");
    assert.equal(sendButton.title, "Check authorized use to review TX.");
    const consent = byLabel(root, "Authorized use");
    consent.checked = true;
    await consent.fire("change");
    assert.equal(sendButton.disabled, false);
    await sendButton.fire("click");
    assert.deepEqual(calls.at(-1), ["broadcast.transmitLab", { verb: "deauth_all",
      signature: "sig-deauth_all", ports: '["COM7"]', consent: true }]);
    assert.match(byLabel(root, "Intent").textContent, /Deauth All · TX · lab-only/);
  });

test("with warnings off a labelled intent and a labelled line wait for no tick", async () => {
  const { root, calls } = rig({}, { asking: false });
  await planned(root, "COM7");
  const choice = byLabel(root, "Intent");
  choice.value = "deauth_all";
  await choice.fire("change");
  const sendButton = button(root, "Send intent");
  assert.equal(sendButton.title, "");
  assert.equal(sendButton.disabled, false);
  await sendButton.fire("click");
  assert.equal(calls.at(-1)[0], "broadcast.transmitLab");
  const line = byLabel(root, "Typed line");
  line.value = "attack -t deauth";
  await line.fire("input");
  await button(root, "Broadcast").fire("click");
  assert.deepEqual(calls.at(-1), ["broadcast.lineLab", { command: "attack -t deauth",
    ports: '["COM7"]', consent: false }]);
  assert.match(root.textContent, /Each send goes through the app's broadcast routes\. STOP ALL/);
});

test("a board at its gate blocks the whole send before it is asked", async () => {
  const gated = request => {
    const answer = plan(request);
    answer.intents[0].skipped_boards = [{ port: "COM7", kind: "at_gate", reason: "waiting" }];
    return answer;
  };
  const { root } = rig({ [send.PLAN]: gated });
  await planned(root, "COM7");
  assert.equal(button(root, "Send intent").title,
    "A checked board is at its safety gate. The whole send is blocked.");
});

test("a typed line is classed for the checked boards first, then sent as that class",
  async () => {
    const { root, calls } = rig();
    await planned(root, "COM7", "COM8");
    const line = byLabel(root, "Typed line");
    line.value = "attack -t deauth";
    await line.fire("input");
    const broadcast = button(root, "Broadcast");
    await broadcast.fire("click");
    assert.deepEqual(calls.at(-1), [send.PLAN, { ports: '["COM7","COM8"]',
      command: "attack -t deauth" }]);
    assert.match(find(root, node => node.attributes.role === "status").textContent,
      /TX · lab-only on a checked board\. Check authorized use/);
    const consent = byLabel(root, "Authorized use");
    consent.checked = true;
    await consent.fire("change");
    await broadcast.fire("click");
    assert.deepEqual(calls.at(-1), ["broadcast.lineLab", { command: "attack -t deauth",
      ports: '["COM7","COM8"]', consent: true }]);
    line.value = "scanall";
    await line.fire("input");
    await broadcast.fire("click");
    assert.equal(calls.at(-1)[0], "broadcast.line");
  });

test("a refused send says why, and a send from the menu shows its receipts", async () => {
  const { page, said, root } = rig({ "broadcast.transmit": null });
  await planned(root, "COM7");
  said.textContent = "This intent transmits. Confirm authorized use to send it.";
  await button(root, "Send intent").fire("click");
  const status = find(root, node => node.attributes.role === "status");
  assert.equal(status.textContent,
    "Not sent. This intent transmits. Confirm authorized use to send it.");
  await page.fire("result", { detail: SENT });
  const [, receiptTable] = all(root, node => node.tag === "table");
  assert.deepEqual(rows(receiptTable), [["COM7", "sent", "1 of 1", ""]]);
  await page.fire("result", { detail: { verb: "stop_all", results: [{ port: "COM8",
    status: "sent" }] } });
  assert.deepEqual(rows(receiptTable), [["COM7", "sent", "1 of 1", ""]]);
});

test("a send whose reply was lost is never reported as not sent", async () => {
  for (const id of ["broadcast.transmit", "broadcast.line"]) {
    const { said, root } = rig({ [id]: LOST });
    await planned(root, "COM7");
    said.textContent = "Interrupted. State unknown. Check the log before trying again.";
    if (id === "broadcast.line") {
      const line = byLabel(root, "Typed line");
      line.value = "scanall";
      await line.fire("input");
      await button(root, "Broadcast").fire("click");
    } else {
      await button(root, "Send intent").fire("click");
    }
    const status = find(root, node => node.attributes.role === "status");
    assert.equal(status.textContent,
      "Outcome unknown. It may have transmitted. Check the log before sending again.");
  }
});

test("unmount leaves nothing behind and stops listening to the page", async () => {
  const { page, root, view } = rig();
  view.unmount();
  assert.equal(root.children.length, 0);
  await page.fire("result", { detail: SENT });
  assert.equal(root.children.length, 0);
});

test("the manifest labels each send and keeps every send behind a review", () => {
  const byId = Object.fromEntries(manifest.commands.map(command => [command.id, command]));
  assert.deepEqual(byId[send.PLAN].dangerClass, ["READ"]);
  for (const [id, qualifiers] of [["broadcast.transmitLab", ["lab-only"]],
    ["broadcast.transmitIllegal", ["illegal-tx"]], ["broadcast.lineLab", ["lab-only"]],
    ["broadcast.lineIllegal", ["illegal-tx"]]]) {
    assert.deepEqual([byId[id].dangerClass, byId[id].qualifiers, byId[id].confirmation],
      [["TX"], qualifiers, "required"]);
    assert.ok(byId[id].menuPath.at(-1).endsWith("TX · " + qualifiers[0]));
  }
  assert.equal(byId["broadcast.transmit"], undefined);
  assert.equal(byId["broadcast.line"], undefined);
});
