"use strict";

// The specimen panel is drawn from its description on the real Broadcast page and sends
// through the app's own invoke route. Every assertion reads the page or what reached the app.
const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");
const {open} = require("./panel-page.cjs");

const PANEL = "section:has(> h2:text-is('Specimen'))";

test("alternative panel reads retire each other and their descendants", async t => {
  const check = await fixture(t, () => {
    CCPanel.arrange("sample", "sample", {parts: [], steps: ["root", ["first", "second"], "next"]});
    window.respond = id => id === "first"
      ? new Promise(resolve => window.finish = resolve)
      : {state: "done", result: id + " response"};
    mount(["root", "first", "second", "next"].map(id => command(id)));
  });
  await check("only the current choice remains after a delayed reply", async page => {
    const tap = id => page.locator("button[data-command=" + id + "]").tap();
    const result = id => page.locator("[data-result=" + id + "]").textContent();
    await tap("second");
    await tap("next");
    assert.equal(await result("next"), "next response");
    await tap("first");
    await page.waitForFunction(() => typeof window.finish === "function");
    assert.equal(await result("second"), "");
    assert.equal(await result("next"), "");
    await tap("second");
    await page.evaluate(() => finish({state: "done", result: "late"}));
    assert.equal(await result("first"), "");
    assert.equal(await result("second"), "second response");
  }, {realClock: true});
});

test("dependent panel reads", async t => {
  const check = await fixture(t, () => {
    CCPanel.arrange("sample", "sample", {parts: [], steps: ["select", "detail"]});
    window.respond = id => id === "detail"
      ? new Promise(resolve => window.finish = resolve)
      : {state: "done", result: "New selection"};
    mount([command("select"), command("detail")]);
  });
  await check("a late reply from a retired step draws nothing", async page => {
    await page.locator("button[data-command=detail]").tap();
    await page.waitForFunction(() => typeof window.finish === "function");
    await page.locator("button[data-command=select]").tap();
    await page.getByText("New selection", {exact: true}).waitFor();
    await page.evaluate(() => finish({state: "done", result: "Previous detail"}));
    assert.equal(await page.locator("[data-result=detail]").textContent(), "");
    assert.equal(await page.locator("p[data-family=detail]").textContent(), "");
  }, {realClock: true});
});

test("a refreshed list keeps a valid choice and skips the empty prompt", async t => {
  const check = await fixture(t, () => {
    mount([command("read", [], {type: "list", of: record(field("id", "string"), field("pick", "offer"))}),
      command("act", [{name: "key", type: "key", missing: "Choose."}])],
      [{row: [{choose: "read", by: "pick"}, {press: "act"}]}]);
    window.fill = (...ids) => show(ids.map(id => ({id, pick: {...offer("act", {key: id}, id), select: true}})));
    fill("one", "two");
  });
  await check("a removed choice returns to the prompt", async page => {
    const list = page.locator("select[data-offer]");
    assert.equal(await list.inputValue(), "");
    assert.ok(await list.evaluate(node => node.options[0].disabled));
    await list.selectOption("two");
    await list.blur();
    await page.evaluate(() => fill("three", "two"));
    assert.equal(await list.inputValue(), "two");
    assert.ok(await page.locator("button[data-command=act]:not([data-offer])").isEnabled());
    await page.evaluate(() => fill("three"));
    assert.ok(await page.locator("button[data-command=act]:not([data-offer])").isDisabled());
    assert.equal(await list.inputValue(), "");
  }, {realClock: true});
});

test("a panel can say what happened instead of Done", async t => {
  const check = await fixture(t, () => {
    CCPanel.arrange("sample", "sample", {parts: [],
      says: {act: result => result.words, read: () => ""}});
    mount([command("act", [], record(field("words", "string"))), command("read"), command("other")]);
  });
  await check("only completed outcomes use the arrangement", async page => {
    const line = id => page.locator("p[data-family=" + id + "]");
    await page.evaluate(() => {
      answer("act", {state: "done", result: {words: "Write uncertain."}});
      show("Found");
      answer("other", {state: "done", result: "Saved"});
    });
    assert.equal(await line("act").textContent(), "Write uncertain.");
    assert.equal(await line("read").textContent(), "");
    assert.equal(await line("other").textContent(), "Done.");
    await page.evaluate(() => answer("act", {state: "refused", reason: "Busy."}));
    assert.equal(await line("act").textContent(), "Refused. Busy.");
    await page.evaluate(() => answer("act", {state: "unknown"}));
    assert.match(await line("act").textContent(), /State unknown/);
  }, {realClock: true});
});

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
  const file = field("specimen.file", "file");
  assert.equal(await file.getAttribute("type"), "file");
  assert.ok(await press("specimen.file").isDisabled());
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
  const text = echoed.locator("[data-path='specimen.echo.text']");
  assert.equal(await text.innerText(), "Text loud 3");
  assert.ok(await text.evaluate(node => {
    const label = node.firstElementChild, value = node.querySelector("output");
    return getComputedStyle(label).color !== getComputedStyle(value).color &&
      label.getBoundingClientRect().right <= value.getBoundingClientRect().left;
  }));
  assert.equal(await text.evaluate(node => {
    const selection = getSelection();
    selection.selectAllChildren(node);
    const copied = selection.toString();
    selection.removeAllRanges();
    return copied;
  }), "Text loud 3");
  assert.equal(await echoed.locator("[data-path='specimen.echo.flag'] output").textContent(), "Yes");
  assert.deepEqual(await echoed.locator("ul[data-path='specimen.echo.words'] li").allTextContents(),
    ["red", "blue"]);
  const rows = echoed.locator("[data-path='specimen.echo.rows'] table");
  assert.deepEqual(await rows.locator("th").allTextContents(), ["Name", "Size"]);
  assert.deepEqual(await rows.locator("tbody tr").first().locator("td").allTextContents(), ["row 1", "10 B"]);
  assert.equal(await echoed.locator("section[data-path='specimen.echo.shape'] h3").textContent(), "Shape");
  const fetch = echoed.locator("button[data-offer='specimen.echo.fetch']");
  assert.equal(await fetch.textContent(), "Open run");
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
  const port = result("specimen.boards").locator("[data-path='specimen.boards.port']");
  await page.setViewportSize({width: 390, height: 800});
  for (const size of ["normal", "largest"]) {
    await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
    const lines = await port.evaluate(node => {
      const range = document.createRange();
      range.selectNodeContents(node.querySelector("output"));
      const left = node.getBoundingClientRect().left;
      return Array.from(range.getClientRects(), rect => rect.left - left);
    });
    assert.ok(lines.length > 1 && lines.every(x => x > 0 && x === lines[0]), JSON.stringify(lines));
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  }
  await page.locator("#workspace").evaluate(node => delete node.dataset.textSize);
  await page.setViewportSize({width: 1280, height: 900});

  // A refusal is shown beside its control and marks the field it names.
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
  // The review shows the line the person is confirming.
  assert.match(await page.locator("dialog[open]").textContent(), /"command": "help"/);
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
  const reviewed = await page.locator("dialog[open]").textContent();
  assert.doesNotMatch(reviewed, /longpassword/);
  assert.match(reviewed, /"password": "\[withheld\]"/);
  await confirm(page);
  assert.deepEqual((await arrived(view, "specimen.secret", from, true)).request, {password: "longpassword"});
  assert.equal(await field("specimen.secret", "password").inputValue(), "");
  await panel.locator("details.ws-raw summary").click();
  await panel.locator("details.ws-raw pre:not(:empty)").waitFor();
  const raw = await panel.locator("details.ws-raw pre").textContent();
  assert.match(raw, /\[12 characters\]/);
  assert.doesNotMatch(raw, /longpassword/);

  // Paged rows mount the table, with the next page as an offer.
  from = view.invokes.length;
  await field("specimen.page", "start").fill("0");
  await press("specimen.page").click();
  assert.deepEqual((await arrived(view, "specimen.page", from)).request, {start: 0});
  await result("specimen.page").locator("[role=grid]").waitFor();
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

// The page has no view file for "gauge", so the test registers one as a page's view would.
function barsView() {
  let held;
  Object.defineProperty(window, "CCPanel", {configurable: true, get: () => held, set(value) {
    held = value;
    value.view("gauge", (host, api) => {
      const node = api.el("p", {className: "specimen-bars"});
      host.append(node);
      return {update(next) { node.textContent = "bars " + next; }, destroy() { node.remove(); }};
    });
  }});
}

test("tones, meters, grids, hidden values, views, blocked offers and socket runs come from the app", async t => {
  const view = await open(t, {init: barsView});
  const {page} = view;
  const panel = page.locator(PANEL);
  const shows = panel.locator("[data-result='specimen.shows']");
  await panel.locator("button[data-command='specimen.shows']:not([data-offer])").click();
  const reply = await arrived(view, "specimen.shows");
  assert.equal(reply.status, 200);
  await shows.locator("[data-path='specimen.shows.many'] [role=grid]").waitFor();

  assert.equal(await shows.locator("ul[data-path='specimen.shows.alerts']").getAttribute("class"), "ws-warning");
  const meter = shows.locator("[data-path='specimen.shows.level'] meter");
  assert.deepEqual(await meter.evaluate(node => [node.max, node.value]), [10, 4]);
  const picks = shows.locator("[data-path='specimen.shows.picks'] table");
  assert.deepEqual(await picks.locator("th").allTextContents(), ["Name", "Pick"]);
  assert.ok(await picks.locator("th").last().evaluate(th => th.scrollWidth <= th.clientWidth));
  const current = picks.locator("tr[data-current]");
  assert.equal(await current.getAttribute("data-path"), "specimen.shows.picks.r-0002");
  assert.equal(await shows.locator("[data-path='specimen.shows.inner']").count(), 0);
  await panel.locator("details.ws-raw summary").click();
  await panel.locator("details.ws-raw pre:not(:empty)").waitFor();
  assert.match(await panel.locator("details.ws-raw pre").textContent(), /inner words/);
  assert.match(await shows.locator("[data-path='specimen.shows.none']").textContent(), /Nothing yet\./);
  assert.equal(await shows.locator(".specimen-bars").textContent(), "bars 7");
  const held = shows.locator("button[data-offer='specimen.shows.held']");
  assert.deepEqual([await held.isDisabled(), await held.textContent(), await held.getAttribute("title")],
    [true, "Act · TX · lab only", "Stop the run first."]);
  assert.equal(await held.getAttribute("data-command"), "specimen.toneLab");

  // A run followed by a socket is not asked for; a select offer is carried and asked.
  await new Promise(resolve => setTimeout(resolve, 300));
  const from = view.invokes.length;
  assert.deepEqual(view.invokes.filter(entry => entry.id === "specimen.key"), []);
  await current.locator("button").click();
  assert.deepEqual((await arrived(view, "specimen.key", from)).request, {runId: "r-0002"});
  assert.equal(await panel.locator("[data-family='specimen.key'] [data-field=runId]").getAttribute("data-from"),
    "carried");
  assert.deepEqual(view.errors, []);
});

test("a page that draws its own command keeps its form", {timeout: 120000}, async t => {
  const view = await open(t, {path: "/work/operate/calculator"});
  const {page} = view;
  const own = page.locator(".op-calculator");
  await own.waitFor({timeout: 60000});
  await page.waitForFunction(() => !!window.workspace);
  assert.equal(await own.getByLabel("Velocity factor").inputValue(), "1.0");
  assert.equal(await page.locator("button[data-command='calculator.calculate']").count(), 1);
  assert.equal(await page.locator("[data-field]").count(), 0);
  await own.getByLabel("Frequency", {exact: true}).fill("2.4 GHz");
  await own.getByRole("button", {name: "Calculate", exact: true}).click();
  await own.getByText("quarter", {exact: false}).first().waitFor();
  assert.deepEqual(view.errors, []);
});
