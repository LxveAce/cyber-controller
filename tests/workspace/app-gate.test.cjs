"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const kit = "../../src/ui/web/workspace/kit/";
const routes = require(kit + "routes.js");
const catalog = require(kit + "routes.json");
const persistence = require(kit + "persistence.js");
const tokens = require(kit + "tokens.json");
const {fakeDocument} = require("../fake_dom.cjs");

const access = "/work/settings/access";
const marker = "marker-of-24-characters-";
const button = (scope, name) => scope.getByRole("button", {name: new RegExp("^" + name + "(?: ·|$)")});
const region = (page, id) => page.locator(`[data-result="${id}"]`);
const section = (page, id) => page.locator(`section:has([data-result="${id}"])`);
// The row of the change that is taken away comes after the row of the password.
const field = (page, id, name) => id === "gate.key" ? section(page, "gate.drives").locator(`[data-field="${name}"]`)
  : section(page, "gate.read").locator(`[data-field="${name}"]`).nth(id === "gate.remove" ? 1 : 0);

// Keeps the slots the menus and the palette send from, which no element shows.
function keepRequests() {
  let menus;
  Object.defineProperty(window, "CCMenus", {configurable: true, get: () => menus, set(real) {
    menus = Object.freeze({...real, mount(root, snapshot, ...rest) {
      window.keptRequests = snapshot.requests;
      return real.mount(root, snapshot, ...rest);
    }});
  }});
}

// What each page logged, and each review it drew with the slots as they were then.
const logged = new WeakMap(), reviews = new WeakMap(), slots = new WeakMap();

async function gate(t, path = access) {
  const view = await open(t, {path, server: "tests.workspace.app_gate_shell", hasTouch: true, init: keepRequests});
  for (const kept of [logged, reviews, slots]) kept.set(view.page, []);
  view.page.on("console", message => logged.get(view.page).push(message.text()));
  await region(view.page, "gate.read").getByText(/^O(ff|n)\. /).waitFor();
  await region(view.page, "gate.drives").getByText("stick", {exact: true}).waitFor();
  return view;
}

async function review(page, answer = "Confirm") {
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor();
  const text = await dialog.innerText();
  reviews.get(page).push(await dialog.evaluate(el => el.outerHTML));
  slots.get(page).push(await page.evaluate(() => JSON.stringify(window.keptRequests)));
  await button(dialog, answer).tap();
  await dialog.waitFor({state: "hidden"});
  return text;
}

async function setPassword(page, value, {current, name = "Set a password", answer} = {}) {
  await field(page, "gate.password", "new").fill(value);
  await field(page, "gate.password", "again").fill(value);
  if (current !== undefined) await field(page, "gate.password", "current").fill(current);
  await button(section(page, "gate.read"), name).tap();
  return review(page, answer);
}

async function picture(page, name) {
  for (const width of process.env.APP_GATE_PROOF ? [1280, 390] : []) {
    await page.setViewportSize({width, height: 900});
    await page.waitForTimeout(200);
    await page.screenshot({path: `${process.env.APP_GATE_PROOF}/${name}-${width}.png`, fullPage: true});
  }
  await page.setViewportSize({width: 1280, height: 900});
}

// Everything a page keeps or shows, by the place it is in. A planted word is put into each place
// itself, never into what was read from it, to show that the search reads that place.
async function surfaces(view, planted = "") {
  const {page} = view;
  if (planted) {
    // The app sends the word in a review, and the slots hold it while that review is open.
    await view.tell({review: planted});
    await page.evaluate(word => { window.keptRequests.planted = {current: word}; }, planted);
    await setPassword(page, "not sent", {current: "not sent", name: "Change the password", answer: "Cancel"});
    await page.evaluate(() => { delete window.keptRequests.planted; });
  }
  const html = (locator, word = planted) => locator.evaluate((el, word) => {
    const extra = document.createTextNode(word);
    el.append(extra);
    const text = el.outerHTML;
    extra.remove();
    return text;
  }, word);
  const kept = {};
  const raws = page.locator("details.ws-raw");
  for (let i = 0; i < await raws.count(); i++) await raws.nth(i).evaluate(el => { el.open = true; });
  await page.waitForFunction(() => [...document.querySelectorAll("details.ws-raw pre")].every(el => el.textContent));
  kept.raw = (await Promise.all((await page.locator("details.ws-raw pre, #work-raw").all()).map(el => html(el)))).join("\n");
  for (let i = 0; i < await raws.count(); i++) await raws.nth(i).evaluate(el => { el.open = false; });
  kept.drawn = await html(page.locator("body"));

  const filter = page.getByLabel("Filter Drives", {exact: true});
  await filter.fill(planted || "stick");
  kept.fields = await page.evaluate(() =>
    [...document.querySelectorAll("input, textarea, select")].map(el => el.value).join("\n"));
  await filter.fill("");

  await page.evaluate(word => localStorage.setItem("made-up", word), planted || "a harmless word");
  kept.storage = await page.evaluate(() => JSON.stringify([{...localStorage}, {...sessionStorage}]));
  await page.evaluate(() => localStorage.removeItem("made-up"));
  kept.address = await page.evaluate(word => {
    const {href} = location, {state} = history;
    if (word) history.replaceState({...state, word}, "", href + "#" + word);
    const text = location.href + JSON.stringify(history.state);
    history.replaceState(state, "", href);
    return text;
  }, planted);

  await page.getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const name of ["Settings", "Access", "Access gate"]) {
    await page.getByRole("menuitem", {name, exact: true}).last().click();
  }
  await page.getByRole("menuitem", {name: /^Remove the gate/}).waitFor();
  kept.menu = (await Promise.all((await page.locator('[role="menu"]:visible').all()).map(el => html(el)))).join("\n");
  await page.keyboard.press("Escape");
  await page.locator(".palette-trigger").click();
  await page.locator(".ws-palette input").fill("password");
  kept.palette = await html(page.locator(".ws-palette"));
  await page.keyboard.press("Escape");

  await page.evaluate(word => console.info(word), planted || "a harmless word");
  kept.console = logged.get(page).concat(view.consoled, view.errors).join("\n");
  kept.replies = JSON.stringify(view.invokes.map(entry => entry.reply));
  kept.reviews = reviews.get(page).join("\n");
  kept.requestsInReview = slots.get(page).join("\n");
  kept.requests = await page.evaluate(word => {
    if (word) window.keptRequests.planted = {current: word};
    const text = JSON.stringify(window.keptRequests);
    delete window.keptRequests.planted;
    return text;
  }, planted);
  return kept;
}
const controls = {raw: /\[\d+ characters\]/, drawn: /That did not pass the gate/, fields: /stick/,
  storage: /a harmless word/, address: /settings\/access/, menu: /Remove the gate/, palette: /password/i,
  console: /a harmless word/, replies: /After this: A start asks/, reviews: /After this: A start asks/,
  requestsInReview: /"gate\.read"/, requests: /"gate\.read"/};
const holding = (kept, word) => Object.keys(kept).filter(name => kept[name].includes(word));

test("A password is set, changed and removed, and no page surface keeps it", {timeout: 180000}, async t => {
  const view = await gate(t);
  const {page} = view;
  const panel = section(page, "gate.read");
  assert.match(await panel.innerText(), /Off\. The app starts without asking\./);
  assert.equal(await field(page, "gate.password", "current").isVisible(), false);
  assert.equal(await button(panel, "Remove the gate").count(), 0);
  await picture(page, "off");

  const said = await setPassword(page, marker + "first");
  assert.match(said, /After this: A start asks for the password\./);
  assert.match(said, /It makes the vault\. Lose the password without a recovery code or a key/);
  await panel.getByText("The password is set.", {exact: false}).first().waitFor();
  await panel.getByText("On. A start asks for the password.", {exact: true}).waitFor();
  assert.equal(await field(page, "gate.password", "current").isVisible(), true);
  await picture(page, "password");

  await setPassword(page, marker + "next", {current: marker + "wrong", name: "Change the password"});
  await page.getByText("That did not pass the gate. Nothing was changed.", {exact: false}).first().waitFor();
  await picture(page, "refused");
  const kept = await surfaces(view);
  assert.deepEqual(holding(kept, marker), []);
  assert.deepEqual(Object.keys(kept).sort(), Object.keys(controls).sort());
  for (const [place, control] of Object.entries(controls)) assert.match(kept[place], control, place);
  assert.deepEqual(holding(await surfaces(view, "planted-word"), "planted-word").sort(), Object.keys(kept).sort());

  await field(page, "gate.remove", "current").fill(marker + "first");
  await button(panel, "Remove the gate").tap();
  assert.match(await review(page), /whoever can read this account's files can read what it holds/);
  await panel.getByText("Off. The app starts without asking.", {exact: true}).waitFor();
  assert.match(await panel.innerText(), /Kept, and the app opens it by itself/);
  assert.equal((await view.tell({})).state, "unconfigured");
  assert.deepEqual(holding(await surfaces(view), marker), []);
  assert.deepEqual(view.errors, []);
});

test("A change whose answer is lost is not called a failure", {timeout: 120000}, async t => {
  const view = await gate(t);
  const {page} = view;
  // The app takes the change, and the page never hears of it.
  const held = view.hold(entry => entry.id === "gate.password" && entry.decision);
  await setPassword(page, marker + "lost");
  await held.arrived;
  await page.evaluate(() => { window.stop(); });
  const panel = section(page, "gate.read");
  await panel.getByText(/State unknown/).first().waitFor();
  assert.doesNotMatch(await panel.innerText(), /Nothing was changed/);
  held.release();
  assert.equal((await view.tell({})).has_password, true);
  await button(panel, "Reload").tap();
  await panel.getByText("On. A start asks for the password.", {exact: true}).waitFor();
  assert.deepEqual(view.errors, []);
});

test("Two passwords that differ are said at the field and nothing is sent", {timeout: 120000}, async t => {
  const view = await gate(t);
  const {page} = view;
  await field(page, "gate.password", "new").fill("one of them");
  await field(page, "gate.password", "again").fill("another one");
  await button(section(page, "gate.read"), "Set a password").tap();
  await page.getByText("The two passwords are not the same.", {exact: false}).first().waitFor();
  assert.equal(await page.locator("dialog[open]").count(), 0);
  assert.equal((await view.tell({})).state, "unconfigured");
  assert.deepEqual(view.errors, []);
});

test("A key made beside a password leaves either one enough, and the drives follow the stick", {timeout: 180000}, async t => {
  const view = await gate(t);
  const {page} = view;
  await setPassword(page, "first password");
  const drives = section(page, "gate.drives");
  await section(page, "gate.read").getByText("On. A start asks for the password.", {exact: true}).waitFor();
  // The field comes by itself once the other panel has set a password.
  await field(page, "gate.key", "current").waitFor({timeout: 25000});
  await picture(page, "drives");
  await field(page, "gate.key", "current").fill("first password");
  await button(region(page, "gate.drives"), "Make a key").tap();
  const said = await review(page);
  assert.match(said, /After this: A start asks for the password or the new key\./);
  assert.match(said, /Writes a key file to stick\./);
  const held = await view.tell({});
  assert.deepEqual([held.policy, held.has_password, held.has_key], ["either", true, true]);
  await drives.getByText(`The key ${held.key_id} is in stick.`, {exact: true}).waitFor();
  await drives.getByText("Holds this gate's key", {exact: true}).waitFor();
  await section(page, "gate.read").getByText(
    `On. A start asks for the password or the key ${held.key_id}.`, {exact: true}).waitFor();
  await picture(page, "either");
  await view.tell({stick: false});
  await button(drives, "Look again").tap();
  await drives.getByText(`The key ${held.key_id} is not in.`, {exact: true}).waitFor();
  await drives.getByText("No drive that can hold a key is in.", {exact: false}).waitFor();
  assert.deepEqual(view.errors, []);
});

test("A change in the older page during the review changes nothing here", {timeout: 120000}, async t => {
  const view = await gate(t);
  const {page} = view;
  await field(page, "gate.password", "new").fill("from this page");
  await field(page, "gate.password", "again").fill("from this page");
  await button(section(page, "gate.read"), "Set a password").tap();
  await page.locator("dialog[open]").waitFor();
  await view.tell({password: "from the older page"});
  await review(page);
  await page.getByText(/The selection changed|Decision expired or changed/).first().waitFor();
  await setPassword(page, "after all", {current: "from the older page", name: "Change the password"});
  await page.getByText("The password is set.", {exact: false}).first().waitFor();
  assert.deepEqual(view.errors, []);
});

test("A cooldown says when it ends, STOP ALL stays, and both panels come back", {timeout: 180000}, async t => {
  const view = await gate(t);
  const {page} = view;
  await setPassword(page, "the right one");
  await section(page, "gate.read").getByText("On. A start asks for the password.", {exact: true}).waitFor();
  await view.tell({attempts: 1});
  await field(page, "gate.remove", "current").fill("a wrong one");
  await button(section(page, "gate.read"), "Remove the gate").tap();
  await review(page);
  await page.getByText(/No answer is taken for \d+ more seconds\. Nothing was changed\./).first().waitFor();
  const note = /No answer is taken for \d+ more seconds\. Until then the workspace only shows/;
  for (const id of ["gate.read", "gate.drives"]) await section(page, id).getByText(note).first().waitFor({timeout: 25000});
  await picture(page, "cooldown");
  assert.equal(await button(section(page, "gate.read"), "Change the password").count(), 0);
  assert.equal(await page.getByRole("button", {name: /STOP ALL/}).first().isEnabled(), true);
  await view.tell({attempts: 5});
  await button(section(page, "gate.read"), "Change the password").waitFor({timeout: 30000});
  await button(region(page, "gate.drives"), "Make a key").waitFor({timeout: 30000});
  assert.equal(await page.getByText(note).count(), 0);
  assert.deepEqual(view.errors, []);
});

test("Access keeps its label, its setup pane needs leave, and a saved layout that names it opens", async () => {
  const page = catalog.stages.find(stage => stage.id === "settings").pages.find(item => item.slug === "access");
  assert.equal(page.label, "Access");
  assert.equal(page.panes.setup, "access-setup");
  const setup = access + "?pane=setup";
  assert.throws(() => routes.createRouter(catalog).resolve(setup), routes.LocationError);
  const router = routes.createRouter(catalog, {authorize: (slug, refs) => slug === "access" && refs.pane === "setup"});
  assert.equal(router.resolve(setup).slug, "access");

  const state = {sessionRef: "S", page: "access", selection: {pane: "setup"}, theme: "light", density: "touch",
    layouts: {access: {columns: [{id: "drive", width: 144, hidden: false, pinned: true}]}}, filterRefs: [], history: []};
  const view = routes.mountComponent(persistence, fakeDocument().createElement("div"), {
    documentId: "workspace", revision: 0, tokens, catalog, csrf: "made up", width: 900, height: 600, router,
    fetch: async () => Response.json({version: 1, revision: 3, state, outdated: false, tasks: []})});
  const saved = await view.load();
  assert.equal(saved.route.href, setup);
  assert.deepEqual(saved.state, state);
  view.destroy();
});

test("The setup address opens the same two panels, with no switch and no Save button", {timeout: 120000}, async t => {
  const view = await gate(t, access + "?pane=setup");
  const {page} = view;
  assert.equal(new URL(page.url()).search, "?pane=setup");
  await button(section(page, "gate.read"), "Set a password").waitFor();
  await button(region(page, "gate.drives"), "Make a key").waitFor();
  const root = page.locator("#document");
  assert.equal(await root.getByRole("switch").count(), 0);
  assert.equal(await root.getByRole("button", {name: /Save as shown|Save Settings/}).count(), 0);
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `wide at ${width}`);
  }
  assert.deepEqual(view.errors, []);
});
