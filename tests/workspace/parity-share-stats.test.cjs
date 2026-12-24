"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const sharing = "/work/reports/sharing";
const commands = "/api/work/commands";
const invoke = "/api/work/invoke";

async function shell(t) {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_share_stats"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [], calls = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  async function flask(message) {
    app.stdin.write(JSON.stringify(message) + "\n");
    const line = await replies.next();
    assert.equal(line.done, false);
    return JSON.parse(line.value);
  }
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1440, height: 960}});
  page.setDefaultTimeout(6000);
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || url.search ||
        !(path.startsWith("/work/assets/") || [sharing, commands, invoke].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type", "x-workspace-decision",
        "x-workspace-confirm", "x-workspace-refresh"].includes(key)));
    const data = request.postData();
    const response = await flask({path, method: request.method(), data, headers});
    if (path === invoke) {
      const event = JSON.parse(data);
      if (/sample-|private-/.test(response.body)) errors.push("private value returned");
      calls.push({id: event.id, service: event.request.service, status: response.status,
        confirmed: headers["x-workspace-confirm"], result: JSON.parse(response.body).result});
    }
    return route.fulfill(response);
  });
  await page.goto(origin + sharing);
  const panel = page.locator("#document .account-statistics");
  const button = name => panel.getByRole("button", {name});
  const show = button("Show saved statistics");
  const fetch = button("Refresh statistics");
  const service = panel.getByLabel("Statistics service");
  const status = panel.getByRole("status");
  const raw = page.locator("#work-raw");
  const card = name => panel.getByRole("article", {name});
  const input = inputs => flask({inputs});
  await show.waitFor();
  assert.equal(await panel.count(), 1);
  assert.equal(calls.length, 0);
  const [boot] = JSON.parse(await page.locator("#workspace-config").textContent());
  assert.ok(!boot.capabilities.fixture);

  async function review(control, pattern) {
    await control.press("Enter");
    const dialog = page.locator("dialog[open]").filter({hasText: pattern});
    await dialog.waitFor();
    assert.equal(await dialog.getByRole("button", {name: "Cancel"}).evaluate(
      node => node === document.activeElement), true);
    assert.equal(calls.at(-1).status, 428);
    assert.match(await dialog.innerText(), /Upload access stays unchanged/);
    assert.doesNotMatch(await dialog.innerText(), /sample-|first|second/);
    assert.match(await status.innerText(), /…/);
    return dialog.getByRole("button", {name: "Confirm", exact: true});
  }

  async function finish(confirm, pattern, statusCode = 200) {
    await confirm.press("Enter");
    await status.filter({hasText: pattern}).waitFor();
    assert.equal(calls.at(-1).status, statusCode);
    assert.equal(calls.at(-1).confirmed, "true");
    if (statusCode === 200) assert.deepEqual(JSON.parse(await raw.textContent()), calls.at(-1).result);
  }

  async function cached(name) {
    await service.selectOption(name);
    await show.press("Enter");
    await status.filter({hasText: "No service contacted"}).waitFor();
    assert.equal(calls.at(-1).service, name);
    assert.equal(calls.at(-1).id, "sharing.cached");
    assert.deepEqual(JSON.parse(await raw.textContent()), calls.at(-1).result);
  }

  return {page, panel, card, button, show, fetch, service, status, raw, input, calls, review, finish, cached};
}

test("Individual and combined refresh preserve dated growth, local initials and discovery ranks offline", async t => {
  const {page, panel, card, show, fetch, service, status, raw, input, calls, review, finish, cached} = await shell(t);
  await cached("all");
  for (const [name, initials] of [["WiGLE", "WI"], ["WDG Wars", "WD"], ["Wardrift", "WR"]]) {
    assert.match(await card(name).innerText(), new RegExp(initials + " · " + name));
  }
  assert.equal(await panel.locator("img").count(), 0);
  assert.match(await card("Wardrift").innerText(), /Signed out/);
  await cached("wigle");
  assert.equal(await panel.getByRole("article").count(), 1);
  assert.match(await card("WiGLE").innerText(), /No data yet/);
  await review(fetch, /Request statistics.*WiGLE/);
  await page.keyboard.press("Escape");
  await status.filter({hasText: "Cancelled"}).waitFor();
  assert.deepEqual(await input({}), []);
  assert.equal(await fetch.evaluate(node => node === document.activeElement), true);
  await finish(await review(fetch, /Request statistics.*WiGLE/), /Refresh finished/);
  assert.deepEqual(await input({}), ["wigle"]);
  const wifi = await card("WiGLE").innerText();
  for (const value of ["Owner Aster", "Wi-Fi discoveries 0", "Current rank 7", "Previous rank 14",
    "Monthly rank 0", "Previous monthly rank Unavailable", "Cell towers Unavailable"]) {
    assert.ok(wifi.includes(value), wifi);
  }
  await input({advance: 172800, wifi: 19});
  await service.selectOption("all");
  assert.equal(await raw.textContent(), "");
  await finish(await review(fetch, /WiGLE, WDG Wars, Wardrift/), /Refresh finished/);
  assert.match(await card("WiGLE").innerText(), /Change \+19 over 2 days.*→ 0.*→ 19/s);
  assert.match(await card("WDG Wars").innerText(), /Discoveries 9.*Current rank 0.*Level 5.*Badges 2/s);
  assert.match(await card("WDG Wars").innerText(), /Group · #[a-f0-9]{12}/);
  assert.match(await card("WiGLE").innerText(), /Group · not reported.*Individual achievements · not reported/s);
  assert.match(await card("Wardrift").innerText(), /Skipped this refresh/);
  assert.deepEqual(await input({advance: 90, offline: true}), ["wigle", "wigle", "wdgwars"]);
  await service.selectOption("wigle");
  await finish(await review(fetch, /Request statistics/), /Refresh finished/);
  await cached("wigle");
  const row = calls.at(-1).result.services.wigle;
  assert.equal(row.lastAttempt - row.lastSuccess, 90);
  const timing = await card("WiGLE").innerText();
  assert.match(timing, /Saved reading.*Last success.*Age at check 90 s.*Last attempt.*No readable response/s);
  assert.match(timing, /Wi-Fi discoveries 19/);
  await page.setViewportSize({width: 640, height: 720});
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  const confirm = await review(fetch, /Request statistics/);
  await input({owner: "second"});
  await finish(confirm, /refused/, 403);
  assert.equal(await raw.textContent(), "");
  await cached("wigle");
  assert.doesNotMatch(await panel.innerText(), /Aster|discoveries 19|Saved totals/);
  await input({advance: 120, wifi: 12, offline: false});
  await finish(await review(fetch, /Request statistics/), /Refresh finished/);
  assert.match(await card("WiGLE").innerText(), /Owner Birch.*discoveries 12/s);
  assert.doesNotMatch(await card("WiGLE").innerText(), /Change \+/);
  await input({expire: true});
  await show.press("Enter");
  await status.filter({hasText: "refused"}).waitFor();
  assert.equal(calls.at(-1).status, 409);
  assert.equal(await raw.textContent(), "");
  assert.equal(await panel.getByRole("article").count(), 0);
});

test("Group and individual achievements follow the saved WDG Wars account and provider fields", async t => {
  const {card, fetch, service, input, calls, raw, review, finish, cached} = await shell(t);
  const wars = card("WDG Wars");
  const items = wars.getByRole("list", {name: "Individual achievements"}).getByRole("listitem");
  await service.selectOption("wdgwars");
  await finish(await review(fetch, /Request statistics.*WDG Wars/), /Refresh finished/);
  const initial = calls.at(-1).result.services.wdgwars;
  const references = initial.achievements.map(item => item.reference);
  assert.equal(new Set(references).size, 2);
  assert.deepEqual(await items.allTextContents(), references.map(ref => "Badge · #" + ref));
  assert.ok((await wars.innerText()).includes("Group · #" + initial.group.reference));
  await input({advance: 90, offline: true});
  await cached("wdgwars");
  assert.deepEqual(await items.allTextContents(), references.map(ref => "Badge · #" + ref));
  assert.deepEqual(await input({offline: false, standings: {
    group: {name: "private-group", members: 12, rank: 0, location: "private-location"},
    badges: [{name: "private-other", level: 3, points: 25, earned: true, account: "sample-wars"},
      {name: "private-badge", earned: false, progress: 0, target: 4, address: "private-address"}]
  }}), ["wdgwars"]);
  await finish(await review(fetch, /Request statistics.*WDG Wars/), /Refresh finished/);
  assert.ok((await wars.innerText()).includes("Group · #" + initial.group.reference + " · Rank 0 · Members 12"));
  assert.deepEqual(await items.allTextContents(), [
    "Badge · #" + references[1] + " · Earned · Level 3 · Points 25",
    "Badge · #" + references[0] + " · Not earned · Progress 0 · Target 4"
  ]);
  await input({advance: 90, standings: {badges: 2}});
  await finish(await review(fetch, /Request statistics/), /Refresh finished/);
  assert.match(await wars.innerText(), /Badges 2.*Group · not reported.*Individual achievements · not reported/s);
  assert.equal(await items.count(), 0);
  await input({advance: 90, standings: {badges: []}});
  await finish(await review(fetch, /Request statistics/), /Refresh finished/);
  assert.match(await wars.innerText(), /Badges 0.*Individual achievements · None/s);
  const confirm = await review(fetch, /Request statistics/);
  await input({warsOwner: "replacement"});
  await finish(confirm, /refused/, 403);
  assert.equal(await raw.textContent(), "");
  await cached("wdgwars");
  assert.match(await wars.innerText(), /No saved data/);
  assert.doesNotMatch(await wars.innerText(), /#|Owner Aster/);
});

test("Dashboard review, refusal, expiry and two owners stay separate from file submission", async t => {
  const {page, panel, card, button, fetch, status, input, calls, review, finish, cached} = await shell(t);
  const login = button("Sign in to Wardrift");
  const logout = button("Sign out of Wardrift");
  const user = panel.getByLabel("Wardrift name");
  const password = panel.getByLabel("Dashboard password");
  async function signIn(owner, pass, outcome) {
    await user.fill(owner);
    await password.fill(pass);
    const confirm = await review(login, /Send the entered name/);
    assert.equal(await password.inputValue(), "");
    await finish(confirm, outcome);
    assert.equal(calls.at(-1).id, "sharing.dashboardIn");
  }
  await signIn("first", "sample-wrong", /refused sign-in/);
  await signIn("first", "sample-pass", /Signed in to/);
  await cached("wardrift");
  assert.match(await card("Wardrift").innerText(), /No data yet/);
  await finish(await review(fetch, /Request statistics.*Wardrift/), /Refresh finished/);
  assert.match(await card("Wardrift").innerText(), /Owner Aster.*Networks 321.*Routes 0/s);
  assert.match(await card("Wardrift").innerText(), /Group · not reported.*Individual achievements · not reported/s);
  await input({advance: 3600});
  await cached("wardrift");
  assert.match(await card("Wardrift").innerText(), /session expired.*Age at check 3600 s.*Networks 321/s);
  await signIn("second", "sample-pass", /Signed in to/);
  assert.doesNotMatch(await panel.innerText(), /Owner Aster|321/);
  await finish(await review(fetch, /Request statistics.*Wardrift/), /Refresh finished/);
  assert.match(await card("Wardrift").innerText(), /Owner Birch.*Networks 0/s);
  await review(logout, /End the local Wardrift/);
  await page.keyboard.press("Escape");
  await status.filter({hasText: /Cancelled/}).waitFor();
  await cached("wardrift");
  assert.match(await card("Wardrift").innerText(), /Owner Birch/);
  await finish(await review(logout, /End the local Wardrift/), /Signed out of/);
  assert.doesNotMatch(await panel.innerText(), /Owner Birch|Saved totals/);
  await finish(await review(logout, /End the local Wardrift/), /refused/, 409);
  await signIn("first", "sample-pass", /Signed in to/);
  await finish(await review(logout, /End the local Wardrift/), /Signed out of/);
  assert.deepEqual(await input({}), ["sign-in", "sign-in", "wardrift", "sign-in", "wardrift", "sign-in"]);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});
