"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

test("browse, search and read the installed copy of Help offline", {timeout: 120000}, async t => {
  const path = "/work/settings/help";
  const view = await open(t, {path, server: "tests.workspace.test_local_guide", hasTouch: true});
  const {page, origin, invokes} = view;
  const result = page.locator('[data-result="offlineGuide.read"]');
  const find = page.locator('[data-family="offlineGuide.read"] [data-field="find"]');
  const matches = result.locator('[data-path="offlineGuide.read.matches"]');
  const passage = result.locator('[data-path="offlineGuide.read.passage"] pre');
  const licence = result.locator('[data-path="offlineGuide.read.licence"] pre');
  const current = matches.locator('tr[aria-selected="true"]');
  const topics = page.getByRole("navigation", {name: "Help topics"});
  const launch = page.getByRole("region", {name: "Launch on this computer"});
  const browse = result.getByRole("button", {name: "Browse guides"});
  const ready = () => result.getByText(/passages in 5 documents\./).waitFor();
  const shows = text => passage.filter({hasText: text}).waitFor();

  await ready();
  await topics.getByRole("button", {name: "Launch mode", exact: true}).waitFor();
  await shows("# Workspace guide");
  const node = await passage.elementHandle();
  assert.equal(await licence.isVisible(), false);
  assert.equal(await page.locator('[data-field="section"]').count(), 0);
  assert.ok(await result.evaluate((el, other) =>
    !!(el.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING),
    await launch.elementHandle()));

  await find.fill("Bookmark");
  await shows("<img src=x>");
  assert.match(await passage.textContent(), /\[link\]\(https:\/\/example\.invalid\)/);
  assert.equal(await result.locator("img, a").count(), 0);
  assert.deepEqual(await passage.evaluate(el => {
    const style = getComputedStyle(el);
    return [style.whiteSpace, style.overflowWrap, style.userSelect];
  }), ["pre-wrap", "anywhere", "text"]);
  await current.press("ArrowDown");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await shows("Bookmark again");
  assert.equal(await find.inputValue(), "Bookmark");
  await find.fill("Bookmark again");
  await result.getByText("1 passage matches.").waitFor();
  await find.fill("Bookmark");
  await result.getByText("2 passages match.").waitFor();
  assert.match(await current.innerText(), /Second/);

  const held = view.hold(e => e.id === "offlineGuide.read" && e.request.find === "First");
  t.after(held.release);
  await find.fill("First");
  assert.equal((await held.arrived).status, 200);
  assert.equal(await result.getAttribute("data-stale"), "true");
  assert.match(await passage.textContent(), /Bookmark again/);
  await find.fill("Replacement text");
  await shows("Replacement text");
  const late = page.waitForResponse(r => r.url() === origin + "/api/work/invoke" &&
    r.request().postDataJSON().request.find === "First");
  held.release();
  await (await late).finished();
  assert.match(await passage.textContent(), /Replacement text/);
  assert.ok(await node.evaluate(el => el.isConnected));

  await page.context().setOffline(true);
  await find.fill("No-such-bookmark");
  await page.getByText(/Offline\. Command was not sent\./).first().waitFor();
  assert.equal(await result.getAttribute("data-stale"), "true");
  assert.match(await passage.textContent(), /Replacement text/);
  await page.context().setOffline(false);
  await page.getByRole("button", {name: "Read offline guide", exact: true}).tap();
  await result.getByText("No passage found. Clear the search to browse.").waitFor();
  assert.equal(await passage.isVisible(), false);
  await result.getByRole("button", {name: "About and licence"}).tap();
  await licence.filter({hasText: "MIT License"}).waitFor();
  assert.match(await passage.textContent(), /Cyber Controller .* by LxveAce/);
  const credits = result.locator('[data-path="offlineGuide.read.credits"]');
  await credits.getByRole("button", {name: "Component", exact: true}).tap();
  await credits.locator('th[aria-sort="ascending"]').waitFor();
  const names = await credits.locator("tbody tr[data-path] td:first-child").allTextContents();
  assert.equal(names.length, 4);
  assert.deepEqual(names, [...names].sort());
  await browse.tap();
  await licence.waitFor({state: "hidden"});
  assert.equal(await passage.isVisible(), false);
  await find.fill("");
  await ready();
  await shows("# Workspace guide");

  await launch.getByRole("radio", {name: "Server only"}).check();
  await launch.getByRole("button", {name: "Save launch mode · WRITES"}).press("Enter");
  const dialog = page.locator("body > dialog[open]");
  await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  await launch.getByText("Saved default · Server only.").waitFor();
  assert.deepEqual(invokes.filter(e => e.id === "launch.save").map(e => e.status), [428, 200]);
  await page.goto(origin + "/work/operate/calculator");
  await page.waitForFunction(() => !!window.workspace);
  await page.goto(origin + path);
  await ready();
  await shows("# Workspace guide");
  await launch.getByText("Saved default · Server only.").waitFor();
  assert.deepEqual(view.errors, []);
});
