"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");

const origin = "https://workspace.invalid";
const path = "/work/settings/appearance";

function offlineClient(t) {
  // Send intercepted requests over pipes to one signed-in Flask test client.
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_appearance"], {
    stdio: ["pipe", "pipe", "inherit"], windowsHide: true
  });
  const ended = once(python, "exit");
  t.after(async () => {
    python.stdin.end();
    assert.equal((await ended)[0], 0);
  });
  const lines = createInterface({input: python.stdout})[Symbol.asyncIterator]();
  let previous = Promise.resolve();
  return item => {
    previous = previous.then(async () => {
      python.stdin.write(JSON.stringify(item) + "\n");
      const line = await lines.next();
      assert.ok(!line.done, "The Flask test client closed early");
      return JSON.parse(line.value);
    });
    return previous;
  };
}

test("keyboard review persists each change once and restores the signed-in workspace", async t => {
  assert.ok(process.env.CC_ISO_HOME, "Needs an isolated home");
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = offlineClient(t);
  const context = await browser.newContext({viewport: {width: 1280, height: 960}, hasTouch: true, serviceWorkers: "block"});
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  let reverse = false;
  let loseReply = false;
  await page.addInitScript(() => {
    new MutationObserver((changes, observer) => {
      if (!document.querySelector("#navigation a")) return;
      window.firstTheme = document.body.dataset.theme;
      observer.disconnect();
    }).observe(document, {childList: true, subtree: true});
  });
  const errors = [];
  const posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin || !(url.pathname === path || url.pathname === "/work/devices/inventory" ||
        url.pathname.startsWith("/work/assets/") || url.pathname === "/api/work/commands" ||
        url.pathname === "/api/work/invoke")) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      name === "content-type" || name === "x-csrf-token" || name.startsWith("x-workspace-")));
    const item = {path: url.pathname, method: req.method(), headers, data: req.postData()};
    const answer = await client(item);
    if (url.pathname === path && reverse) {
      answer.body = answer.body.replace(/(<script id="workspace-config"[^>]*>)(.*?)(<\/script>)/s,
        (_, head, json, tail) => {
          const config = JSON.parse(json);
          config[1].modules.find(m => m.slug === "appearance").panels.reverse();
          return head + JSON.stringify(config) + tail;
        });
    }
    if (item.method === "POST") {
      posts.push({event: JSON.parse(item.data), status: answer.status, reply: JSON.parse(answer.body)});
    }
    if (loseReply && headers["x-workspace-confirm"]) {
      loseReply = false;
      return route.abort();
    }
    await route.fulfill(answer);
  });
  const theme = page.getByLabel("Theme", {exact: true});
  const density = page.getByLabel("Density", {exact: true});
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const confirm = page.getByRole("button", {name: "Confirm", exact: true});
  const revision = async n => {
    await page.getByText("Workspace revision " + n + ".", {exact: false}).waitFor();
    assert.equal(posts.at(-1).status, 200);
    const actual = posts.at(-1).reply.result;
    assert.deepEqual(JSON.parse(await raw.textContent()), actual);
    const state = JSON.parse((await client({path: "/api/work/state"})).body);
    assert.deepEqual(actual, {revision: state.revision, theme: state.state.theme,
      density: state.state.density, layouts: state.state.layouts});
    assert.equal(await page.locator("body").getAttribute("data-theme"), actual.theme);
    return actual;
  };
  async function choose(id) {
    await page.locator("main").focus();
    await page.keyboard.press("Control+k");
    const palette = page.getByRole("combobox", {name: "Find a page or command"});
    await palette.fill(id);
    await palette.press("Enter");
    await confirm.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    assert.equal(posts.at(-1).status, 428);
    assert.equal(posts.at(-1).event.id, id);
  }

  await page.goto(origin + path);
  try {
    assert.equal((await revision(0)).theme, "dark");
  } catch (error) {
    t.diagnostic(JSON.stringify({errors, body: (await page.locator("body").innerText()).slice(-1200)}));
    throw error;
  }
  assert.equal(posts.length, 1);
  assert.equal(posts[0].event.id, "appearance.reload");
  assert.equal(await theme.count(), 1);
  assert.ok(await raw.evaluate(node => node.closest("#document > .work-results")));
  await theme.selectOption("light");
  await density.selectOption("compact");
  await choose("appearance.save");
  await page.keyboard.press("Enter");
  await confirm.waitFor({state: "detached"});
  assert.equal(posts.length, 2);
  await choose("appearance.save");
  await density.selectOption("touch", {force: true});
  await confirm.waitFor({state: "detached"});
  assert.equal(posts.length, 3);
  await choose("appearance.save");
  await confirm.click();
  assert.equal((await revision(1)).density, "touch");
  assert.equal(await theme.inputValue(), "light");
  assert.deepEqual(posts.slice(-2).map(p => p.status), [428, 200]);
  assert.deepEqual(posts.at(-1).event, posts.at(-2).event);

  await page.getByLabel("Page", {exact: true}).selectOption("inventory");
  await page.getByLabel("Setting", {exact: true}).selectOption("details");
  await page.getByLabel("Size", {exact: true}).fill("38");
  await choose("appearance.layout");
  assert.deepEqual(posts.at(-1).event.request,
    {page: "inventory", setting: "details", value: 0.38, revision: 1});
  await confirm.click();
  assert.deepEqual((await revision(2)).layouts, {inventory: {ratios: {details: 0.38}}});
  assert.equal(posts.length, 7);
  const stale = await page.evaluate(async event => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    const response = await fetch("/api/work/invoke", {method: "POST",
      headers: {"Content-Type": "application/json", "X-CSRF-Token": boot.csrf},
      body: JSON.stringify({...event, revision: event.revision + 1})});
    return response.status;
  }, posts.at(-1).event);
  assert.equal(stale, 409);

  await page.reload();
  await revision(2);
  assert.equal(await theme.inputValue(), "light");
  const picker = page.locator("#browser-theme");
  await picker.selectOption("dark");
  assert.equal(await page.locator("body").getAttribute("data-theme"), "dark");
  await picker.press("Escape");
  assert.equal(await page.locator("body").getAttribute("data-theme"), "light");
  assert.match(await page.locator("#browser-theme").evaluate(node => node.closest("section").innerText),
    /Using Light/);
  await page.getByLabel("Setting", {exact: true}).selectOption("details");
  assert.equal(await page.getByLabel("Size", {exact: true}).inputValue(), "38");
  assert.doesNotMatch(await page.locator("#document").innerText(), /\b(Simple|Pro|depth)\b/);
  await theme.selectOption("dark");
  await density.selectOption("default");
  await page.getByRole("button", {name: /Save appearance/}).click();
  await confirm.click();
  assert.equal((await revision(3)).theme, "dark");
  assert.equal(posts.filter(p => p.event.id === "appearance.save" && p.status === 200).length, 2);
  if (process.env.WIRE_APPEARANCE_PROOF) {
    await page.screenshot({path: process.env.WIRE_APPEARANCE_PROOF});
  }
  await theme.selectOption("light");
  await choose("appearance.save");
  const csrf = await page.evaluate(() => JSON.parse(document.getElementById("workspace-config").textContent)[0].csrf);
  const current = JSON.parse((await client({path: "/api/work/state"})).body);
  current.state.density = "compact";
  const competing = await client({path: "/api/work/state", method: "PUT",
    headers: {"X-CSRF-Token": csrf}, json: {version: current.version, revision: 3, state: current.state}});
  assert.equal(competing.status, 200);
  const beforeConflict = posts.length;
  await confirm.click();
  await page.locator("#command-announcement").filter({hasText: "Reload appearance"}).waitFor();
  assert.equal(posts.length, beforeConflict + 1);
  assert.equal(await theme.inputValue(), "light");
  await page.getByRole("button", {name: "Reload appearance", exact: true}).click();
  assert.equal((await revision(4)).theme, "dark");
  assert.deepEqual(posts.slice(beforeConflict).map(p => [p.event.id, p.status]),
    [["appearance.save", 409], ["appearance.reload", 200]]);
  assert.equal(await density.inputValue(), "compact");
  await picker.selectOption("light");
  await page.getByRole("button", {name: "Save in this browser"}).click();
  const inventory = origin + "/work/devices/inventory";
  await page.locator('button[aria-controls="stage-devices"]').click();
  await page.locator('#stage-devices a[href="/work/devices/inventory"]').click();
  await page.waitForURL(inventory);
  await page.locator(".ws-dock").waitFor({state: "attached"});
  assert.equal(await page.evaluate(() => window.firstTheme), "light");
  await page.goto(inventory);
  await page.waitForSelector("#navigation a");
  for (const reopen of [false, true]) {
    if (reopen) await page.reload();
    await page.locator(".ws-dock").waitFor({state: "attached"});
    assert.equal(await page.evaluate(() => window.firstTheme), "light");
    assert.equal(await page.locator(".ws-dock").evaluate(el => getComputedStyle(el).backgroundColor),
      "rgb(255, 255, 255)");
  }
  reverse = true;
  await page.goto(origin + path);
  await page.getByText("Workspace revision 4.", {exact: false}).waitFor();
  assert.equal(await picker.inputValue(), "light");
  assert.equal(await theme.inputValue(), "dark");
  const localSave = page.getByRole("button", {name: "Save in this browser"});
  let beforeBrowser = posts.length;
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 960});
    for (const size of ["normal", "largest"]) {
      await page.evaluate(size => localStorage.setItem("cc.display", JSON.stringify({size})), size);
      await page.reload();
      await page.getByText("Workspace revision 4.", {exact: false}).waitFor();
      assert.equal(await page.locator("body").getAttribute("data-text-size") || "normal", size);
      assert.deepEqual(posts.slice(beforeBrowser).map(p => p.event.id), ["appearance.reload"]);
      beforeBrowser = posts.length;
      for (const colour of ["dark", "light"]) {
        await picker.selectOption(colour);
        if (colour === "light") await localSave.tap();
        else await localSave.press("Enter");
        assert.equal(await page.evaluate(() => localStorage.getItem("cc.appearance.theme")), colour);
        assert.equal(await page.locator("body").getAttribute("data-theme"), colour);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        if (process.env.THEME_PICTURES) {
          await picker.evaluate(el => el.closest("section").scrollIntoView({block: "center"}));
          await page.screenshot({path: process.env.THEME_PICTURES + "/" + [width, size, colour].join("-") + ".png"});
        }
      }
    }
  }
  assert.equal(posts.length, beforeBrowser);
  await page.setViewportSize({width: 1280, height: 960});
  await picker.selectOption("workspace");
  await localSave.click();
  await theme.selectOption("light");
  loseReply = true;
  await choose("appearance.save");
  await confirm.click();
  await page.getByText("Save could not be confirmed. Reload appearance to check.").waitFor();
  assert.deepEqual(posts.slice(beforeBrowser).map(item => item.status), [428, 200]);
  await page.getByRole("button", {name: "Reload appearance", exact: true}).click();
  assert.equal((await revision(5)).theme, "light");
  const neighbour = await page.context().newPage();
  await neighbour.route("**/*", route => route.fulfill({contentType: "text/html", body: "<title>Second tab</title>"}));
  await neighbour.goto(origin + "/second");
  await picker.selectOption("dark");
  await neighbour.evaluate(() => localStorage.setItem("cc.appearance.theme", "light"));
  await theme.selectOption("dark");
  await page.getByRole("button", {name: /Save appearance/}).click();
  await confirm.click();
  await page.getByText("Workspace revision 6.", {exact: false}).waitFor();
  assert.equal(await picker.inputValue(), "dark");
  await picker.press("Escape");
  assert.equal(await picker.inputValue(), "light");
  assert.equal(await page.locator("body").getAttribute("data-theme"), "light");
  await neighbour.evaluate(() => localStorage.clear());
  await page.waitForFunction(() => document.body.dataset.theme === "dark");
  assert.equal(await picker.inputValue(), "workspace");
  await neighbour.close();
  const count = posts.length;
  await page.evaluate(() => {
    const button = document.querySelector("#appearance-theme").closest("section").querySelector("button");
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await theme.count(), 0);
  assert.equal(posts.length, count);
  assert.deepEqual(errors, []);
});
