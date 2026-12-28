"use strict";

const {test} = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

const origin = "http://localhost";
const path = "/work/settings/notifications";

async function open(t, {refuse, damaged = false} = {}) {
  assert.ok(process.env.CC_ISO_HOME);
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_notifications"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"],
      env: {...process.env, TEST_DAMAGED_NOTICES: damaged ? "1" : ""}});
  const ended = once(app, "exit");
  t.after(async () => {
    app.stdin.end();
    assert.equal((await ended)[0], 0);
  });
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  let queue = Promise.resolve();
  function send(item) {
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(item) + "\n");
      const response = await replies.next();
      assert.ok(!response.done, "The isolated client stopped");
      return JSON.parse(response.value);
    });
    return queue;
  }

  const page = await browser.newPage({offline: true, serviceWorkers: "block",
    viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const errors = [], posts = [];
  await page.addInitScript(() => {
    document.addEventListener("result", event => {
      if (event.detail?.kind === "quietHours") {
        window.hoursRaw = document.getElementById("work-raw").textContent;
      }
    }, true);
  });
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const allowed = [path, "/api/work/commands", "/api/work/boards", "/api/work/describe", "/api/work/invoke",
      "/api/alerts/prefs", "/api/alerts/lists", "/api/alerts/state", "/api/alerts/sounds"];
    if (url.origin !== origin || !(allowed.includes(url.pathname) ||
        url.pathname.startsWith("/work/assets/")) ||
        (req.method() !== "GET" && url.pathname !== "/api/work/invoke")) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      name === "content-type" || name === "x-csrf-token" || name.startsWith("x-workspace-")));
    const item = {path: url.pathname + url.search, headers, method: req.method(), data: req.postData()};
    if (refuse && item.method === "POST" && JSON.parse(item.data).id === refuse) {
      return route.fulfill({status: 403, json: {refused: true}});
    }
    const {writes, ...response} = await send(item);
    if (item.method === "POST") {
      const event = JSON.parse(item.data);
      assert.ok(headers["x-csrf-token"] && event.registryRevision && event.documentId);
      if (event.id !== "notices.read") posts.push({event, status: response.status, writes, result: JSON.parse(response.body).result});
    }
    await route.fulfill(response);
  });
  await page.goto(origin + path);
  const panel = page.locator('section.notifications[aria-label="Notifications"]');
  await panel.getByText("Preferences loaded.").waitFor();
  if (refuse !== "policy.load") {
    await page.getByText("Saved selections loaded.").waitFor();
    await page.getByText("Drive preferences loaded.", {exact: true}).waitFor();
  }
  if (!damaged && refuse !== "notifications.hours") await panel.getByText("Quiet hours loaded.").waitFor();
  assert.equal(await panel.count(), 1);
  const review = page.locator("body > dialog[open]");
  async function accept(id, risk) {
    await review.getByText(risk, {exact: true}).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    const before = posts.at(-1);
    assert.equal(before.event.id, id);
    assert.equal(before.status, 428);
    await review.getByText("Confirm", {exact: true}).press("Enter");
  }
  const read = async name => JSON.parse((await send({path: "/api/alerts/" + name})).body);
  return {page, panel, accept, read, posts, errors, review, send};
}

test("Quiet hours load even when the policy read is refused", async t => {
  const {panel, errors} = await open(t, {refuse: "policy.load"});
  assert.ok(await panel.getByLabel("Use quiet hours").isEnabled());
  assert.deepEqual(errors, []);
});

test("Policy and Drive preferences load when the hours read is refused", async t => {
  const {panel, errors} = await open(t, {refuse: "notifications.hours"});
  await panel.getByText("Quiet hours unavailable. Reload to check.").waitFor();
  assert.deepEqual(errors, []);
});

test("Unreadable settings show a warning and can be replaced", async t => {
  const {panel, accept, errors} = await open(t, {damaged: true});
  await panel.getByText(/Saved quiet hours could not be read/).waitFor();
  await panel.getByText(/My alerts could not be read/).waitFor();
  await panel.getByLabel("Use quiet hours").check();
  await panel.getByRole("button", {name: /Save quiet hours/}).click();
  await accept("notifications.saveHours", "WRITES");
  await panel.getByText("Quiet hours saved.").waitFor();
  assert.deepEqual(errors, []);
});

test("Lost confirmations leave the save outcome unknown", async t => {
  const {page, panel, accept, errors} = await open(t);
  await page.route("**/api/work/invoke", route => route.request().headers()["x-workspace-confirm"] ?
    route.abort() : route.fallback());
  await panel.getByLabel("Use quiet hours").check();
  await panel.getByRole("button", {name: /Save quiet hours/}).click();
  await accept("notifications.saveHours", "WRITES");
  await panel.getByText(/Quiet hours save status unknown/).waitFor();
  await panel.getByLabel("Name, pattern or address", {exact: true}).fill("Desk");
  await panel.getByLabel("Name, pattern or address", {exact: true}).press("Enter");
  await panel.locator("dialog[open]").getByRole("button", {name: /^Add/}).click();
  await accept("notifications.add", "WRITES");
  await panel.getByText(/Save status unknown\. Reload preferences/).waitFor();
  assert.deepEqual(errors, []);
});

test("Local quiet hours show the next change and reject a stale review", async t => {
  const {page, panel, accept, posts, errors, review, send} = await open(t);
  const hours = panel.getByRole("region", {name: "Quiet hours"});
  const use = hours.getByLabel("Use quiet hours");
  const start = hours.getByLabel("Start", {exact: true});
  const end = hours.getByLabel("End", {exact: true});
  const save = hours.getByRole("button", {name: /Save quiet hours/});
  const read = hours.getByRole("button", {name: "Reload quiet hours"});
  async function check(active, next, days) {
    const result = posts.findLast(post => post.result?.kind === "quietHours").result;
    await page.waitForFunction(() => window.hoursRaw);
    assert.deepEqual(JSON.parse(await page.evaluate(() => window.hoursRaw)), result);
    assert.equal(result.active, active);
    assert.equal(result.nextChange, next);
    assert.deepEqual(result.hours.days, days);
    assert.equal(await start.inputValue(), result.hours.start);
    assert.equal(await end.inputValue(), result.hours.end);
    assert.equal(await use.isChecked(), result.hours.enabled);
    if (next) {
      const text = await hours.textContent();
      assert.ok(text.includes(next.slice(0, 16).replace("T", " ")));
      assert.doesNotMatch(text, /[+-]\d\d:\d\d/);
      assert.ok(text.includes((active ? "Active" : "Inactive") + " at 22:30"));
    }
  }
  await check(false, null, [0, 1, 2, 3, 4, 5, 6]);
  await hours.getByText(/next time that device is heard/).waitFor();
  await hours.getByText(/survey tones.*Recon/i).waitFor();
  await use.check();
  for (const day of ["Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]) {
    await hours.getByLabel(day, {exact: true}).uncheck();
  }
  await end.fill("22:00");
  assert.ok(await save.isDisabled());
  await end.fill("06:00");
  await hours.getByLabel("Mon").uncheck();
  assert.ok(await save.isDisabled());
  await hours.getByLabel("Mon").check();
  await save.click();
  await review.getByText(/the next day/).waitFor();
  await review.getByText(/next time that device is heard/).waitFor();
  await review.getByText("Cancel", {exact: true}).click();
  await hours.getByText(/Save refused or cancelled/).waitFor();
  assert.equal(posts.at(-1).status, 428);
  await page.locator("main").focus();
  await page.keyboard.press("Control+k");
  const box = page.getByRole("combobox", {name: "Find a page or command"});
  await box.fill("notifications.saveHours");
  await box.press("Enter");
  await accept("notifications.saveHours", "WRITES");
  await hours.getByText("Quiet hours saved.").waitFor();
  await check(true, "2026-01-06T06:00+00:00", [0]);
  await page.reload();
  await hours.getByText("Quiet hours loaded.").waitFor();
  await page.getByText("Drive preferences loaded.", {exact: true}).waitFor();
  await check(true, "2026-01-06T06:00+00:00", [0]);
  await start.fill("09:00");
  await end.fill("12:00");
  await hours.getByLabel("Mon").uncheck();
  await hours.getByLabel("Tue").check();
  await hours.getByLabel("Thu").check();
  await save.press("Enter");
  await accept("notifications.saveHours", "WRITES");
  await hours.getByText("Quiet hours saved.").waitFor();
  await check(false, "2026-01-06T09:00+00:00", [1, 3]);
  await read.click();
  await hours.getByText("Quiet hours loaded.").waitFor();
  await check(false, "2026-01-06T09:00+00:00", [1, 3]);
  await use.uncheck();
  await save.click();
  await review.getByText("Confirm", {exact: true}).waitFor();
  const event = posts.at(-1).event;
  const csrf = await page.evaluate(() =>
    JSON.parse(document.querySelector("#workspace-config").textContent)[0].csrf);
  const update = {method: "POST", path: "/api/work/invoke", headers: {"X-CSRF-Token": csrf},
    json: {...event, request: {...event.request, enabled: true, start: "08:00"}}};
  const challenge = await send(update);
  assert.equal(challenge.status, 428);
  const other = await send({...update, headers: {...update.headers,
    "X-Workspace-Decision": JSON.parse(challenge.body).decision, "X-Workspace-Confirm": "true"}});
  assert.equal(other.status, 200);
  await accept("notifications.saveHours", "WRITES");
  await hours.getByText(/Save refused or cancelled/).waitFor();
  assert.equal(posts.at(-1).status, 409);
  assert.equal(await use.isChecked(), false);
  await read.click();
  await hours.getByText("Quiet hours loaded.").waitFor();
  assert.equal(await start.inputValue(), "08:00");
  assert.equal(await use.isChecked(), true);
  assert.deepEqual(posts.filter(p => p.event.id === "notifications.saveHours").map(p => p.status),
    [428, 428, 200, 428, 200, 428, 409]);
  assert.deepEqual(errors, []);
});

test("Drive choices and banner preview match both saved configurations", async t => {
  const {page, panel, accept, read, posts, errors} = await open(t);
  const active = panel.getByLabel("Drive alerts", {exact: true});
  const placement = panel.getByLabel("Placement", {exact: true});
  const rows = panel.locator(".notice-category:not(.notice-labels)");
  const save = panel.locator('[data-command="notifications.save"]');
  const dialog = panel.locator("dialog[open]");
  const choices = rows.locator("label:first-child input");
  assert.equal(await rows.count(), 22);
  assert.equal(await rows.locator("label:first-child input:checked").count(), 5);
  for (const [enabled, position, label, key] of [
    [false, "top", "Tile", "tile"], [true, "bottom", "Drone", "drone"]
  ]) {
    await active.setChecked(enabled);
    await placement.selectOption(position);
    await panel.getByLabel(label, {exact: true}).check();
    await page.getByText(new RegExp("Banner " + position + ".*Add " + label)).waitFor();
    await save.press("Enter");
    await dialog.getByText(/Drive alerts/).waitFor();
    assert.match(await dialog.locator("p").textContent(), new RegExp(position, "i"));
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    await page.keyboard.press("Escape");
    assert.equal((await read("prefs")).prefs.categories.includes(key), false);
    await save.press("Enter");
    await dialog.getByRole("button", {name: /Save preferences/}).click();
    await accept("notifications.save", "WRITES");
    await panel.getByText("Preferences saved.", {exact: true}).waitFor();
    const {prefs} = await read("prefs");
    assert.equal(prefs.enabled, enabled);
    assert.equal(prefs.placement, position);
    assert.ok(prefs.categories.includes(key));
    await page.reload();
    await panel.getByText("Preferences loaded.").waitFor();
    assert.equal(await active.isChecked(), enabled);
    assert.equal(await placement.inputValue(), position);
    assert.ok(await panel.getByLabel(label, {exact: true}).isChecked());
  }
  for (const input of await choices.all()) {
    if (await input.isChecked()) await input.uncheck();
  }
  await save.click();
  await panel.getByText(/Choose a category/).waitFor();
  assert.deepEqual(posts.filter(p => p.event.id === "notifications.save").map(p => p.status),
    [428, 200, 428, 200]);
  assert.deepEqual(errors, []);
});

test("Personal and silence lists use one reviewed edit and keep private values out of raw output",
  async t => {
    const {page, panel, accept, read, posts, errors, review, send} = await open(t);
    const watch = panel.getByLabel("Name, pattern or address", {exact: true});
    const skip = panel.getByLabel("Name or address", {exact: true});
    const dialog = panel.locator("dialog[open]");
    const raw = page.locator("#work-raw");
    let writes = 0;
    async function saved(list, count, kind, replacement) {
      const title = list === "watch" ? "My alerts" : "Silenced";
      if (replacement) await panel.getByText(replacement, {exact: true}).waitFor();
      await panel.getByRole("heading", {name: new RegExp(title + " .*" + count + "/")}).waitFor();
      const reply = posts.at(-1);
      assert.equal(reply.status, 200);
      assert.equal(reply.writes, ++writes);
      assert.deepEqual(JSON.parse(await raw.textContent()), reply.result);
      assert.equal(reply.result[list], "[withheld]");
      assert.equal(reply.result.count, count);
      assert.equal(reply.result.type, kind);
      assert.equal((await read("lists"))[list].length, count);
    }
    async function propose(input, entry, verb = "Add") {
      await input.fill(entry);
      await input.press("Enter");
      await dialog.waitFor();
      assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
      assert.ok((await dialog.locator("p").textContent()).includes(entry));
      await dialog.getByRole("button", {name: new RegExp("^" + verb)}).press("Enter");
    }
    async function palette(id) {
      await page.locator("main").focus();
      await page.keyboard.press("Control+k");
      const box = page.getByRole("combobox", {name: "Find a page or command"});
      await box.fill(id);
      await box.press("Enter");
      await review.getByText("Confirm", {exact: true}).waitFor();
    }

    await watch.fill("Lab");
    await palette("notifications.add");
    await review.getByText("Cancel", {exact: true}).click();
    assert.equal(await watch.inputValue(), "Lab");
    assert.equal(posts.at(-1).writes, 0);
    await palette("notifications.add");
    await accept("notifications.add", "WRITES");
    await saved("watch", 6, "Name");
    await propose(watch, "Room-?");
    await accept("notifications.add", "WRITES");
    await saved("watch", 7, "Pattern");
    await propose(watch, "02:00:00:00:00:01");
    await accept("notifications.add", "WRITES");
    await saved("watch", 8, "Address");
    await panel.getByLabel("Placement", {exact: true}).selectOption("top");
    await panel.getByLabel("Ring camera", {exact: true}).check();
    if (process.env.WIRE_NOTIFICATIONS_PROOF) {
      await panel.evaluate(el => el.previousElementSibling.scrollIntoView());
      await page.screenshot({path: process.env.WIRE_NOTIFICATIONS_PROOF});
    }
    await page.reload();
    await panel.getByText("Preferences loaded.").waitFor();
    await panel.getByText("Room-?", {exact: true}).waitFor();
    await watch.fill("Extra");
    await watch.press("Enter");
    await panel.getByText(/holds eight/).waitFor();
    assert.equal((await read("lists")).watch.length, 8);

    await propose(skip, "Booth");
    await accept("notifications.add", "WRITES");
    await saved("skip", 31, "Name");
    await propose(skip, "Lobby");
    await accept("notifications.add", "WRITES");
    await saved("skip", 32, "Name", "Lobby");
    await skip.fill("Atrium");
    await skip.press("Enter");
    await dialog.getByText(/Replace the oldest silenced entry/).waitFor();
    assert.match(await dialog.locator("p").textContent(), /Silent 29/);
    await page.keyboard.press("Escape");
    assert.equal((await read("lists")).skip.at(-1), "Silent 29");
    await propose(skip, "Atrium", "Replace oldest");
    await review.getByText(/oldest silenced/).waitFor();
    await accept("notifications.replace", "ERASES");
    await saved("skip", 32, "Name", "Atrium");
    assert.equal((await read("lists")).skip.at(-1), "Silent 28");
    await propose(skip, "Lobby west", "Replace oldest");
    await accept("notifications.replace", "ERASES");
    await saved("skip", 32, "Name", "Lobby west");
    for (const [entry, list, count, kind] of [
      ["Lobby west", "skip", 31, "Name"], ["Room-?", "watch", 7, "Pattern"]
    ]) {
      await panel.getByRole("button", {name: "Remove " + entry + " from"}).press("Enter");
      await dialog.getByRole("button", {name: /^Remove/}).click();
      await accept("notifications.remove", "ERASES");
      await saved(list, count, kind);
      assert.ok(!(await read("lists"))[list].includes(entry));
    }
    await panel.getByRole("button", {name: "Remove Lab from"}).press("Enter");
    await dialog.getByRole("button", {name: "Cancel"}).click();
    assert.ok((await read("lists")).watch.includes("Lab"));
    await propose(watch, "Waiting");
    await review.getByText("Confirm", {exact: true}).waitFor();
    const latest = posts.at(-1).event;
    await watch.evaluate(input => {
      input.value = "Changed";
      input.dispatchEvent(new Event("input", {bubbles: true}));
    });
    await review.waitFor({state: "hidden"});
    assert.equal(await watch.inputValue(), "Changed");
    const csrf = await page.evaluate(() => JSON.parse(document.querySelector("#workspace-config").textContent)[0].csrf);
    const stale = await send({method: "POST", path: "/api/work/invoke", headers: {"X-CSRF-Token": csrf},
      json: {...latest, revision: -1}});
    assert.equal(stale.status, 409);
    assert.equal(stale.writes, writes);
    assert.equal(posts.filter(p => p.event.id === "notifications.add" && p.status === 200).length, 5);
    await propose(watch, "Still here");
    await review.getByText("Confirm", {exact: true}).waitFor();
    const competing = {method: "POST", path: "/api/work/invoke",
      json: {...latest, request: {list: "skip", entry: "Another edit"}},
      headers: {"X-CSRF-Token": csrf}};
    const challenge = await send(competing);
    assert.equal(challenge.status, 428);
    const other = await send({...competing, headers: {...competing.headers,
      "X-Workspace-Decision": JSON.parse(challenge.body).decision, "X-Workspace-Confirm": "true"}});
    assert.equal(other.status, 200);
    await accept("notifications.add", "WRITES");
    await panel.getByText(/Save refused or cancelled/).waitFor();
    assert.equal(posts.at(-1).status, 403);
    assert.equal(posts.at(-1).writes, other.writes);
    assert.equal(await watch.inputValue(), "Still here");
    assert.ok(!(await read("lists")).watch.includes("Still here"));
    await panel.getByRole("button", {name: "Reload preferences"}).click();
    await panel.getByText("Another edit", {exact: true}).waitFor();
    assert.equal(await watch.inputValue(), "Still here");
    const before = posts.length;
    await page.evaluate(() => {
      const button = document.querySelector('[data-command="notifications.add"]');
      window.workspace.destroy();
      button.click();
    });
    assert.equal(await panel.count(), 0);
    assert.equal(posts.length, before);
    assert.deepEqual(errors, []);
  });
