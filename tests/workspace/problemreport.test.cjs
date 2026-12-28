"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const path = "/work/settings/help";
const server = "tests.workspace.test_problemreport";
const note = "The counter froze after five minutes.";
const issue = "https://github.com/LxveAce/cyber-controller/issues/new";

function init() {
  window.writes = [];
  window.results = [];
  document.addEventListener("result", event => results.push(event.detail), true);
  const save = Storage.prototype.setItem;
  Storage.prototype.setItem = function(key, value) {
    writes.push([key, value]);
    return save.call(this, key, value);
  };
  Object.defineProperty(navigator, "clipboard", {value: {
    async writeText(value) {
      if (window.blocked) throw Error("denied");
      window.copied = value;
    }
  }});
}

function watchPrivacy(page) {
  const urls = [], logged = [];
  page.on("request", request => urls.push(decodeURIComponent(request.url())));
  page.on("console", message => logged.push(message.text()));
  return async value => {
    const saved = await page.evaluate(() =>
      JSON.stringify([writes, localStorage, sessionStorage, location.href, history.state]));
    for (const source of [saved, ...urls, ...logged]) {
      assert.ok(!source.includes(value) && !source.includes("Cyber Controller diagnostics report"));
    }
  };
}

async function checkDownload(page, panel, body) {
  const download = page.waitForEvent("download", {timeout: 10000});
  await panel.getByRole("button", {name: "Save to computer"}).tap();
  const file = await download;
  assert.equal(file.suggestedFilename(), "cyber-controller-bugreport.txt");
  const chunks = [];
  for await (const chunk of await file.createReadStream()) chunks.push(chunk);
  assert.deepEqual(Buffer.concat(chunks), Buffer.from(body));
}

test("only verified report bytes can be copied or downloaded in the originating document", async t => {
  const {page, invokes, errors, requests, tab} = await open(t, {path, server, hasTouch: true, init});
  const checkPrivacy = watchPrivacy(page);
  const panel = page.locator("section:has(> h2:text-is('Report a Bug'))");
  const action = id => panel.locator('button[data-command="' + id + '"]');
  const press = name => page.locator("dialog[open]").getByRole("button", {name, exact: true}).tap();
  const input = panel.locator('[data-field="note"]');
  const report = panel.getByRole("region", {name: "Full diagnostics report"});
  const checked = panel.getByRole("checkbox", {name: /reviewed/});
  await input.waitFor();
  assert.equal(await input.evaluate(el => el.spellcheck), false);
  assert.equal(await input.getAttribute("autocomplete"), "off");
  assert.ok(await page.locator(".ws-help").isVisible());
  assert.ok(await panel.locator('input[value="none"]').isChecked());
  assert.match(await panel.innerText(), /names, addresses, keys and positions/);
  await input.fill(note);
  await action("help.report").tap();
  await report.waitFor();
  const body = await report.textContent();
  assert.ok(body.includes(note));
  assert.equal(body, invokes.find(row => row.id === "help.report").reply.result.preview.body);
  assert.ok(await action("help.save").isDisabled());
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((root, size) => root.dataset.textSize = size, size);
      await panel.evaluate(node => node.scrollIntoView({block: "start"}));
      if (process.env.REPORT_PROOF) {
        await page.screenshot({path: process.env.REPORT_PROOF + "/" + width + "-" + size + ".png"});
      }
      assert.ok(await action("help.report").evaluate(button => {
        const rect = button.getBoundingClientRect();
        const doc = document.getElementById("document");
        return rect.bottom <= doc.getBoundingClientRect().bottom && doc.scrollWidth <= doc.clientWidth + 1;
      }), width + " " + size);
    }
  }
  await checked.tap();
  const copy = panel.getByRole("button", {name: "Copy report", exact: true});
  await action("help.copy").tap();
  await copy.tap();
  assert.equal(await page.evaluate(() => copied), body);
  await page.evaluate(() => { window.blocked = true; });
  await action("help.copy").tap();
  await copy.tap();
  await panel.getByText(/Clipboard unavailable/).waitFor();
  await action("help.save").tap();
  await press("Cancel");
  const save = panel.getByRole("button", {name: "Save to computer"});
  assert.equal(await save.count(), 0);
  await action("help.save").tap();
  await press("Confirm");
  await checkDownload(page, panel, body);
  await action("help.issue").tap();
  await press("Confirm");
  const link = panel.getByRole("link", {name: issue});
  await link.waitFor();
  assert.equal(await link.getAttribute("href"), issue);
  assert.equal(await link.getAttribute("rel"), "noopener noreferrer");
  assert.equal(page.context().pages().length, 1);
  const visits = [];
  await page.context().route("https://github.com/**", route => {
    const request = route.request();
    visits.push([request.url(), request.method(), request.headers().referer, request.postData()]);
    return route.fulfill({status: 200, contentType: "text/plain", body: "Blank form"});
  });
  const opened = page.context().waitForEvent("page");
  await link.tap();
  const blank = await opened;
  await blank.waitForLoadState();
  assert.equal(await blank.evaluate(() => opener), null);
  assert.deepEqual(visits, [[issue, "GET", undefined, null]]);
  await checkPrivacy(note);
  assert.ok(!requests.some(url => url.includes("diagnostics") || url.includes(note)));
  assert.ok(!await page.evaluate(() => results.some(result => result?.preview?.body)));
  const other = await tab(path);
  assert.ok(!(await other.content()).includes(note));
  assert.equal(await other.locator('[data-field="note"]').inputValue(), "");
  await input.fill("updated");
  assert.equal(await link.count(), 0);
  assert.ok(!await report.isVisible());
  assert.deepEqual(errors, []);
});

test("Detach moves Help with its description and supports preview, copy and save", async t => {
  const {page, errors, invokes} = await open(t, {path, server, hasTouch: true, init});
  const checkMain = watchPrivacy(page);
  const input = page.locator('[data-field="note"]');
  await input.fill(note);
  await page.locator('button[data-command="help.report"]').tap();
  await page.getByRole("region", {name: "Full diagnostics report"}).waitFor();
  const detach = page.getByRole("button", {name: "Detach", exact: true});
  assert.ok(await detach.isEnabled());
  const [child] = await Promise.all([page.waitForEvent("popup", {timeout: 10000}), detach.tap()]);
  child.on("pageerror", error => errors.push(error.message));
  await child.evaluate(init);
  const checkChild = watchPrivacy(child);
  const panel = child.locator("section:has(> h2:text-is('Report a Bug'))");
  const action = id => panel.locator('button[data-command="' + id + '"]');
  const report = panel.getByRole("region", {name: "Full diagnostics report"});
  assert.equal(await input.count(), 0);
  assert.equal(await panel.locator('[data-field="note"]').inputValue(), note);
  await panel.locator('input[value="this_run"]').tap();
  assert.ok(!await report.isVisible());
  await action("help.report").tap();
  await report.waitFor();
  const body = await report.textContent();
  assert.ok(body.includes(note) && body.includes("Nothing was logged."));
  assert.equal(body, invokes.filter(row => row.id === "help.report").at(-1).reply.result.preview.body);
  await panel.getByRole("checkbox", {name: /reviewed/}).tap();
  await action("help.copy").tap();
  await panel.getByRole("button", {name: "Copy report", exact: true}).tap();
  assert.equal(await child.evaluate(() => window.copied), body);
  assert.equal(await page.evaluate(() => window.copied), undefined);
  await action("help.save").tap();
  await page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).tap();
  await checkDownload(child, panel, body);
  await checkMain(note);
  await checkChild(note);
  await page.locator(".ws-detach-home").getByRole("button", {name: "Re-dock"}).tap();
  assert.equal(await input.inputValue(), note);
  assert.deepEqual(errors, []);
});

test("edits discard late previews, damaged replies cannot deliver and STOP cancels a save", async t => {
  const {page, hold, invokes, errors} = await open(t, {path, server, hasTouch: true, init});
  const checkPrivacy = watchPrivacy(page);
  const action = id => page.locator('button[data-command="' + id + '"]');
  const input = page.locator('[data-field="note"]');
  const report = page.getByRole("region", {name: "Full diagnostics report"});
  const dialog = page.locator("dialog[open]");
  await input.waitFor();
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async (...args) => {
      const response = await original(...args);
      if (!window.damage || !response.url.endsWith("/api/work/invoke") || response.status !== 200) return response;
      const data = await response.clone().json();
      if (data.id === "help.report") data.result.preview.sha256 = "0".repeat(64);
      else if (data.id === "help.save") data.result.ready.size++;
      else if (data.id === "help.issue") data.result.ready.url += "?prefill=x";
      else return response;
      return Response.json(data);
    };
  });
  await page.locator("#menus").getByRole("menuitem", {name: "Help", exact: true}).click();
  await page.getByRole("menu").getByText("Reference", {exact: true}).click();
  await page.getByRole("menu").getByRole("menuitem", {name: /^Report a Bug/}).click();
  await page.waitForFunction(() => document.activeElement.dataset.field === "note");
  await input.fill(note);
  const late = hold(entry => entry.id === "help.report");
  await action("help.report").press("Enter");
  await late.arrived;
  const revised = "The display stopped changing after lunch.";
  await input.fill(revised);
  const received = page.waitForResponse("**/api/work/invoke");
  late.release();
  await (await received).finished();
  await page.evaluate(() => { window.damage = true; });
  await action("help.report").press("Enter");
  await page.getByText("Could not verify the report. Try again.", {exact: true}).first().waitFor();
  assert.ok(!await report.isVisible());
  await page.evaluate(() => { window.damage = false; });
  await page.locator("body").press("Control+K");
  const palette = page.getByRole("combobox", {name: "Find a page or command"});
  await palette.fill("Preview report");
  await palette.press("Enter");
  await report.waitFor();
  assert.ok((await report.textContent()).includes(revised));
  assert.equal(JSON.parse(await page.locator("#work-raw").textContent()).preview.body, await report.textContent());
  await checkPrivacy(revised);
  const checked = page.getByRole("checkbox", {name: /reviewed/});
  await checked.press("Space");
  const next = hold(entry => entry.id === "help.report");
  await page.locator("#menus").getByRole("menuitem", {name: "Help", exact: true}).click();
  await page.getByRole("menu").getByText("Support", {exact: true}).click();
  await page.getByRole("menu").getByRole("menuitem", {name: /^Preview report/}).click();
  await next.arrived;
  try {
    assert.ok(await checked.isChecked());
    assert.ok((await report.textContent()).includes(revised));
  } finally {
    next.release();
  }
  await page.waitForFunction(() => !document.querySelector(".ws-view input[type=checkbox]")?.checked);
  await report.waitFor();
  await checked.press("Space");
  await action("help.save").tap();
  await dialog.locator(".emergency").tap();
  await dialog.waitFor({state: "hidden"});
  assert.ok(!invokes.some(entry => entry.id === "help.save" && entry.decision));
  await page.evaluate(() => { window.damage = true; });
  for (const [id, message] of [["help.save", "The report changed. Preview it again."],
                              ["help.issue", "Could not verify the issue address."]]) {
    await action(id).tap();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await page.getByText(message, {exact: true}).first().waitFor();
    assert.equal(await page.locator(".report-delivery > *").count(), 0);
  }
  await checkPrivacy(revised);
  assert.deepEqual(errors, []);
});

test("a document revision retires the report without losing the draft", async t => {
  const {page, errors} = await open(t, {path, server});
  const input = page.locator('[data-field="note"]');
  await input.fill(note);
  await page.locator('button[data-command="help.report"]').click();
  const preview = page.getByRole("region", {name: "Full diagnostics report"});
  await preview.waitFor();
  assert.ok(await page.evaluate(() => {
    const [boot] = JSON.parse(document.querySelector("#workspace-config").textContent);
    return workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
  }));
  assert.ok(!await preview.isVisible());
  assert.equal(await input.inputValue(), note);
  assert.deepEqual(errors, []);
});

test("the offline dock link still focuses history after reload", async t => {
  const {page, invokes, errors} = await open(t, {path, server});
  await page.context().setOffline(true);
  await page.getByRole("tab", {name: "Terminal", exact: true}).click();
  await page.getByRole("link", {name: /Exclude earlier serial lines/}).click();
  const field = page.locator('input[value="all_ports"]');
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await page.waitForFunction(() => document.activeElement.value === "all_ports");
    assert.ok(!await page.evaluate(() => navigator.onLine));
    assert.ok(!await field.isChecked());
  }
  assert.ok(!invokes.some(entry => entry.id === "terminal.exclude"));
  assert.deepEqual(errors, []);
});

test("the history link focuses exclusion and leaves the decision to the operator", async t => {
  const {page, invokes, errors} = await open(t, {path: path + "#report-history", server, hasTouch: true});
  await page.setViewportSize({width: 390, height: 840});
  await page.waitForFunction(() => document.activeElement.value === "all_ports");
  assert.equal(new URL(page.url()).pathname, path);
  assert.ok(!invokes.some(entry => entry.id === "terminal.exclude"));
  await page.locator('input[value="all_ports"]').tap();
  await page.locator('button[data-command="terminal.exclude"]').tap();
  const dialog = page.locator("dialog[open]");
  assert.match(await dialog.innerText(), /every port/);
  await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  await page.getByText(/Future reports will use only new serial lines/).first().waitFor();
  assert.equal(invokes.filter(entry => entry.id === "terminal.exclude" && entry.decision).length, 1);
  assert.deepEqual(errors, []);
});
