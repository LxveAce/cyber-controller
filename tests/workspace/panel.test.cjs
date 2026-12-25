"use strict";

// The specimen panel is drawn from its description on the real Broadcast page and sends
// through the app's own invoke route. Every assertion reads the page or what reached the app.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const PANEL = "section:has(> h2:text-is('Specimen'))";

async function confirm(page) {
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  await dialog.waitFor({state: "detached"});
}

async function arrived(view, id, from = 0, decided = undefined) {
  await view.page.waitForFunction(() => true);
  for (let tries = 0; tries < 200; tries++) {
    const found = view.invokes.slice(from).find(entry => entry.id === id &&
      (decided === undefined || !!entry.decision === decided));
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(id + " did not arrive");
}

test("the specimen panel draws every kind of field and value from its description", async t => {
  const view = await open(t);
  if (!view) return;
  const {page} = view;
  const panel = page.locator(PANEL);
  const family = id => panel.locator(`[data-family="${id}"]`);
  const field = (id, name) => family(id).locator(`[data-field="${name}"]`);
  const press = id => panel.locator(`button[data-command="${id}"]:not([data-offer])`);
  const result = id => panel.locator(`[data-result="${id}"]`);

  await press("specimen.echo").waitFor();
  for (const id of ["specimen.echo", "specimen.page", "specimen.boards", "specimen.file", "specimen.key",
    "specimen.note", "specimen.line", "specimen.lineLab", "specimen.lineIllegal", "specimen.secret",
    "specimen.stop", "specimen.refuse", "specimen.unsure"]) {
    assert.equal(await press(id).count(), 1, id);
  }
  // The grade of a graded command is in words on its button.
  assert.match(await press("specimen.lineLab").textContent(), /lab only/);

  // Fields, by type.
  assert.equal(await field("specimen.echo", "flag").getAttribute("type"), "checkbox");
  assert.deepEqual(await field("specimen.echo", "count").evaluate(node => [node.type, node.min, node.max]),
    ["number", "0", "10"]);
  assert.equal(await field("specimen.echo", "mode").locator("input[type=radio]").count(), 2);
  assert.equal(await field("specimen.refuse", "code").evaluate(node => node.tagName), "SELECT");
  assert.equal(await field("specimen.echo", "tags").locator("input[type=checkbox]").count(), 3);
  assert.equal(await field("specimen.echo", "shape").evaluate(node => node.tagName), "FIELDSET");
  assert.equal(await field("specimen.boards", "port").locator("option[value=COM7]").count(), 1);
  assert.equal(await field("specimen.boards", "ports").locator("input[value=COM7]").count(), 1);
  assert.equal(await field("specimen.file", "file").getAttribute("data-control"), "file");
  assert.equal(await field("specimen.key", "runId").textContent(), "missing");
  assert.equal(await press("specimen.key").getAttribute("data-open"), "runId");
  assert.ok(await press("specimen.key").isDisabled());
  assert.equal(await field("specimen.note", "note").getAttribute("type"), "text");
  assert.equal(await field("specimen.line", "command").getAttribute("type"), "text");
  assert.equal(await field("specimen.line", "consent").getAttribute("type"), "checkbox");
  assert.equal(await field("specimen.secret", "password").getAttribute("type"), "password");
  assert.equal(await field("specimen.echo", "count").getAttribute("data-from"), "open");
  assert.equal(await field("specimen.echo", "spare").getAttribute("data-from"), "default");

  // A read: booleans, numbers, a choice, a nullable field, a checklist and a record.
  let from = view.invokes.length;
  await field("specimen.echo", "flag").check();
  await field("specimen.echo", "count").fill("3");
  await field("specimen.echo", "level").fill("0.5");
  await field("specimen.echo", "mode").getByLabel("Loud").check();
  await field("specimen.echo", "tags").getByLabel("Red").check();
  await field("specimen.echo", "tags").getByLabel("Blue").check();
  await field("specimen.echo", "shape.width").fill("2");
  await field("specimen.echo", "shape.tall").check();
  assert.equal(await field("specimen.echo", "count").getAttribute("data-from"), "edit");
  await press("specimen.echo").click();
  const echo = await arrived(view, "specimen.echo", from);
  assert.deepEqual(echo.request, {flag: true, count: 3, level: 0.5, mode: "loud", spare: null,
    tags: ["red", "blue"], shape: {width: 2, tall: true}});
  assert.equal(echo.reply.requestId, echo.requestId);

  // Values, by type.
  const echoed = result("specimen.echo");
  await echoed.locator("[data-path='specimen.echo.text']").getByText("loud 3").waitFor();
  assert.equal(await echoed.locator("[data-path='specimen.echo.flag'] output").textContent(), "Yes");
  assert.deepEqual(await echoed.locator("ul[data-path='specimen.echo.words'] li").allTextContents(),
    ["red", "blue"]);
  const rows = echoed.locator("[data-path='specimen.echo.rows'] table");
  assert.deepEqual(await rows.locator("th").allTextContents(), ["Name", "Size"]);
  assert.deepEqual(await rows.locator("tbody tr").first().locator("td").allTextContents(), ["row 1", "10 B"]);
  assert.equal(await echoed.locator("section[data-path='specimen.echo.shape'] h3").textContent(), "Shape");
  const fetch = echoed.locator("button[data-offer='specimen.echo.fetch']");
  assert.equal(await fetch.textContent(), "Open run · plain");
  assert.equal(await echoed.locator("button[data-offer='specimen.echo.choose']").getAttribute("aria-pressed"), "true");
  await echoed.locator("[data-path='specimen.echo.run']").getByText("Run: running").waitFor();
  assert.equal(await echoed.locator("button[data-offer='specimen.echo.run.stop']").getAttribute("data-command"),
    "specimen.stop");
  assert.match(await echoed.locator("[data-path='specimen.echo.level']").textContent(), /No view named gauge/);

  // The run's follow is carried to the key query, which is asked once with it.
  const followed = await arrived(view, "specimen.key", from);
  assert.deepEqual(followed.request, {runId: "r-0001"});
  await result("specimen.key").locator("[data-path='specimen.key.state'] output").getByText("running").waitFor();
  assert.equal(await field("specimen.key", "runId").textContent(), "r-0001");
  assert.equal(await field("specimen.key", "runId").getAttribute("data-from"), "carried");

  // An offer is a press with its fields fixed.
  from = view.invokes.length;
  await fetch.click();
  assert.deepEqual((await arrived(view, "specimen.key", from)).request, {runId: "r-0001"});

  // Boards: the document's boards as a select and as a checklist.
  from = view.invokes.length;
  await field("specimen.boards", "ports").getByLabel("COM7").check();
  await press("specimen.boards").click();
  const boards = await arrived(view, "specimen.boards", from);
  assert.deepEqual(boards.request, {port: "COM7", ports: ["COM7"]});
  await result("specimen.boards").locator("[data-path='specimen.boards.port'] output")
    .getByText(boards.reply.result.port, {exact: true}).waitFor();

  // A refusal is shown beside its control and marks the field it names.
  from = view.invokes.length;
  await field("specimen.file", "file").fill("f-1");
  await press("specimen.file").click();
  assert.deepEqual((await arrived(view, "specimen.file", from)).request, {file: "f-1"});
  await panel.locator("p[data-family='specimen.file']").getByText(/^Refused\./).waitFor();
  assert.equal(await field("specimen.file", "file").getAttribute("aria-invalid"), "true");

  from = view.invokes.length;
  await field("specimen.refuse", "code").selectOption("stale");
  await press("specimen.refuse").click();
  assert.deepEqual((await arrived(view, "specimen.refuse", from)).request, {code: "stale"});
  await panel.locator("p[data-family='specimen.refuse']").getByText("Refused. Refused as stale.").waitFor();
  assert.equal(await field("specimen.refuse", "code").getAttribute("aria-invalid"), "true");
  assert.ok(await field("specimen.refuse", "code").evaluate(node => node === document.activeElement));

  // Text, reviewed.
  from = view.invokes.length;
  await field("specimen.note", "note").fill("hello");
  await press("specimen.note").click();
  await confirm(page);
  assert.deepEqual((await arrived(view, "specimen.note", from, true)).request, {note: "hello"});
  await result("specimen.note").locator("[data-path='specimen.note.count']").waitFor();

  // A line, a board and consent. Consent is unticked after the send.
  from = view.invokes.length;
  await field("specimen.line", "command").fill("help");
  await field("specimen.line", "consent").check();
  await press("specimen.line").click();
  await confirm(page);
  assert.deepEqual((await arrived(view, "specimen.line", from, true)).request,
    {command: "help", port: "COM7", consent: true});
  // The lines are withheld by the declaration, so only that they exist is drawn.
  await result("specimen.line").locator("[data-path='specimen.line.written'] output").getByText("0").waitFor();
  assert.equal(await field("specimen.line", "consent").isChecked(), false);

  // A choice of four or fewer is radios.
  from = view.invokes.length;
  await field("specimen.tone", "level").fill("1");
  await field("specimen.tone", "band").getByLabel("plain").check();
  await press("specimen.tone").click();
  await confirm(page);
  assert.deepEqual((await arrived(view, "specimen.tone", from, true)).request, {level: 1, band: ""});

  // A secret is emptied after the send, and Raw shows only its length.
  from = view.invokes.length;
  await field("specimen.secret", "password").fill("longpassword");
  await press("specimen.secret").click();
  await confirm(page);
  assert.deepEqual((await arrived(view, "specimen.secret", from, true)).request, {password: "longpassword"});
  assert.equal(await field("specimen.secret", "password").inputValue(), "");
  const raw = await panel.locator("details.ws-raw pre").textContent();
  assert.match(raw, /\[12 characters\]/);
  assert.doesNotMatch(raw, /longpassword/);

  // Paged rows mount the kit grid, with the next page as an offer.
  from = view.invokes.length;
  await field("specimen.page", "start").fill("0");
  await press("specimen.page").click();
  assert.deepEqual((await arrived(view, "specimen.page", from)).request, {start: 0});
  await result("specimen.page").locator(".cc-grid").waitFor();
  assert.equal(await result("specimen.page").locator("button[data-offer='specimen.page.next']").count(), 1);

  // An empty list says so.
  from = view.invokes.length;
  await field("specimen.echo", "tags").getByLabel("Red").uncheck();
  await field("specimen.echo", "tags").getByLabel("Blue").uncheck();
  await press("specimen.echo").click();
  assert.deepEqual((await arrived(view, "specimen.echo", from)).request.tags, []);
  await echoed.locator("[data-path='specimen.echo.words']").getByText("None.").waitFor();

  const table = await page.evaluate(() => CCPanel.explain("broadcast", "specimen"));
  assert.ok(table.some(row => row.control === "specimen.note" && row.field === "note" && row.from === "edit"));
  assert.ok(table.some(row => row.offer === "specimen.echo.fetch"));
  assert.ok(table.some(row => row.control === "specimen.secret" && row.from === "open"));
  assert.deepEqual(view.errors, []);
});

test("values the specimen does not return are drawn by the same rules", async t => {
  const view = await open(t);
  if (!view) return;
  const {page} = view;
  const drawn = await page.evaluate(async () => {
    const text = {type: "string", shown: {label: "Name"}};
    const offer = {type: "offer", shown: {label: "Pick"}};
    const row = {type: "record", name: "Row", shown: {label: "Row"}, fields: [
      {name: "id", of: {type: "string", shown: {label: "Id"}}},
      {name: "name", of: text},
      {name: "pick", of: offer}]};
    const result = {type: "record", name: "Shown", shown: {label: "Shown"}, fields: [
      {name: "alerts", of: {type: "list", of: text, shown: {label: "Alerts", tone: "warning"}}},
      {name: "level", of: {type: "number", shown: {label: "Level", low: 0, high: 10}}},
      {name: "rows", of: {type: "list", of: row, shown: {label: "Rows"}}},
      {name: "many", of: {type: "list", of: row, shown: {label: "Many"}}},
      {name: "secret", of: {type: "string", shown: {label: "Inner", hidden: true}}},
      {name: "none", of: {type: "list", of: text, shown: {label: "None", empty: "Nothing yet."}}},
      {name: "bars", of: {type: "integer", shown: {label: "Bars", view: "synthetic-bars"}}},
      {name: "held", of: offer},
      {name: "run", of: {type: "run", shown: {label: "Run"}}}]};
    const pick = (id, current) => ({$offer: "synthetic.choose", label: id, fixed: {key: id},
      blocked: "", grade: "", select: true, current});
    const value = {alerts: ["Check the antenna."], level: 4, secret: "inner words",
      rows: [{id: "a", name: "Alpha", pick: pick("a", false)}, {id: "b", name: "Beta", pick: pick("b", true)}],
      many: Array.from({length: 60}, (_, index) => ({id: "r" + index, name: "Row " + index, pick: null})),
      none: [], bars: 7,
      held: {$offer: "synthetic.act", label: "Act", fixed: {}, blocked: "Stop the run first.",
        grade: "lab-only", select: false, current: false},
      run: {$run: "r1", state: "running", stop: null, how: "socket",
        follow: {$offer: "synthetic.choose", label: null, fixed: {key: "r1"}, blocked: "",
          grade: "", select: false, current: false}}};
    const item = (id, classes) => ({id, label: id, dangerClass: classes, qualifiers: [],
      confirmation: classes[0] === "READ" ? "none" : "required", outputs: [{type: "sample", redact: []}]});
    const description = {version: 1, page: "broadcast", registryRevision: "x", panels: [{
      name: "synthetic", title: "Synthetic", note: "", dock: "main", views: [], commands: [
        {id: "synthetic.show", family: "synthetic.show", kind: "query", load: "press", request: [], result},
        {id: "synthetic.choose", family: "synthetic.choose", kind: "query", load: "press",
          request: [{name: "key", label: "Key", type: "key", nullable: false, missing: "Pick one."}],
          result: {type: "record", name: "Empty", fields: [], shown: {label: "Empty"}}},
        {id: "synthetic.act", family: "synthetic.act", kind: "action", load: "press", request: [],
          result: {type: "record", name: "Empty", fields: [], shown: {label: "Empty"}}}]}]};
    CCPanel.view("synthetic-bars", (host, api) => {
      const node = api.el("p", {className: "synthetic-bars"});
      host.append(node);
      return {update(next) { node.textContent = "bars " + next; }, destroy() { node.remove(); }};
    });
    const sent = [];
    const context = {revision: 1, documentId: "doc", requests: {},
      registry: {commands: [item("synthetic.show", ["READ"]), item("synthetic.choose", ["READ"]),
        item("synthetic.act", ["WRITES"])], reason: () => ""},
      send: async (id, request) => {
        sent.push({id, request});
        return id === "synthetic.show" ? {state: "done", requestId: "r", result: value}
          : {state: "done", requestId: "r", result: {}};
      },
      edited() {}, onOutcome: () => () => {}};
    const host = document.createElement("div");
    host.id = "synthetic";
    document.body.append(host);
    window.syntheticPanel = CCPanel.mounter(description, "broadcast", "synthetic")(host, context);
    host.querySelector("button[data-command='synthetic.show']").click();
    await new Promise(resolve => setTimeout(resolve, 200));
    const region = host.querySelector("[data-result='synthetic.show']");
    const cells = [...region.querySelectorAll("[data-path='synthetic.show.rows'] th")].map(node => node.textContent);
    const current = region.querySelector("[data-path='synthetic.show.rows'] tr[data-current]");
    const held = region.querySelector("button[data-offer='synthetic.show.held']");
    const before = sent.length;
    region.querySelector("[data-path='synthetic.show.rows'] tr[data-current] button").click();
    await new Promise(resolve => setTimeout(resolve, 100));
    return {
      tone: region.querySelector("ul[data-path='synthetic.show.alerts']").className,
      meter: [region.querySelector("[data-path='synthetic.show.level'] meter")?.max,
        region.querySelector("[data-path='synthetic.show.level'] meter")?.value],
      cells,
      current: current?.dataset.path,
      grid: !!region.querySelector("[data-path='synthetic.show.many'] .cc-grid"),
      hidden: !!region.querySelector("[data-path='synthetic.show.secret']"),
      raw: host.querySelector("details.ws-raw pre").textContent.includes("inner words"),
      empty: region.querySelector("[data-path='synthetic.show.none']").textContent,
      bars: region.querySelector(".synthetic-bars")?.textContent,
      held: [held.disabled, held.textContent, held.title],
      socket: sent.slice(0, before).map(entry => entry.id),
      chose: sent.slice(before),
      carried: host.querySelector("[data-family='synthetic.choose'] [data-field=key]").dataset.from
    };
  });
  assert.equal(drawn.tone, "ws-warning");
  assert.deepEqual(drawn.meter, [10, 4]);
  assert.deepEqual(drawn.cells, ["Name", "Pick"]);
  assert.equal(drawn.current, "synthetic.show.rows.b");
  assert.equal(drawn.grid, true);
  assert.equal(drawn.hidden, false);
  assert.equal(drawn.raw, true);
  assert.match(drawn.empty, /Nothing yet\./);
  assert.equal(drawn.bars, "bars 7");
  assert.deepEqual(drawn.held, [true, "Act · lab only", "Stop the run first."]);
  // A run followed by a socket is carried and never asked for.
  assert.deepEqual(drawn.socket, ["synthetic.show"]);
  // A select offer is carried and its read is asked with it.
  assert.deepEqual(drawn.chose, [{id: "synthetic.choose", request: {key: "b"}}]);
  assert.equal(drawn.carried, "carried");
  assert.deepEqual(view.errors, []);
});
