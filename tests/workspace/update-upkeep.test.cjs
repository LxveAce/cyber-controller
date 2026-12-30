"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

async function pictures(page, panel) {
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((root, size) => root.dataset.textSize = size, size);
      await panel.locator("h2").scrollIntoViewIfNeeded();
      const overflow = await panel.evaluate(node => Array.from(node.querySelectorAll(".ws-fact"))
        .filter(row => row.scrollWidth > row.clientWidth ||
          (row.children.length > 1 && row.firstChild.getBoundingClientRect().right >
            row.lastChild.getBoundingClientRect().left + 1))
        .map(row => row.innerText));
      assert.deepEqual(overflow, []);
      if (process.env.UPKEEP_PICTURES) {
        const shot = name => page.screenshot({path: path.join(process.env.UPKEEP_PICTURES,
          width + "-" + size + "-" + name + ".png")});
        await panel.evaluate(node => node.scrollIntoView({block: "start"}));
        await shot("check");
        await panel.evaluate(node => node.scrollIntoView({block: "end"}));
        await shot("build");
      }
    }
  }
}

test("Check now in the Updates menu reviews and follows the release check", async t => {
  const {page, tell, invokes, errors} = await open(t, {
    path: "/work/settings/updates", server: "tests.workspace.test_update_upkeep"
  });
  const result = page.locator("[data-result='upkeep.read']");
  await result.getByText("v9.1.0", {exact: true}).first().waitFor();
  assert.equal(await page.getByRole("button", {name: /^Check now/}).count(), 0);
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Settings", "Updates"]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  const item = page.getByRole("menuitem", {name: /^Check now/});
  assert.ok(await item.isEnabled(), await item.getAttribute("aria-description"));
  assert.match(await item.innerText(), /SHARES/);
  await item.press("Enter");
  const dialog = page.getByRole("dialog");
  await dialog.getByText(/Ask GitHub for this app's public release list/).waitFor();
  assert.equal(await tell("count"), 1);
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  await result.getByText("Checking releases. You can keep working.", {exact: true}).waitFor();
  const started = invokes.find(event => event.id === "updates.check" && event.decision);
  const pair = started.reply.result.run.$run;
  assert.ok(invokes.some(event => event.id === "upkeep.read" && event.request.operation === pair));
  assert.equal(await tell("offline"), 2);
  await result.getByText("GitHub could not be reached.", {exact: true}).first().waitFor();
  assert.deepEqual(errors, []);
});

test("review a release check, retry, and notice an offline replacement", {timeout: 120000}, async t => {
  const updates = "/work/settings/updates";
  const view = await open(t, {path: updates, server: "tests.workspace.test_update_upkeep", hasTouch: true});
  const {page, origin, tell, invokes} = view;
  const panel = page.locator("section:has(> h2:text-is('Releases and local build'))");
  const result = panel.locator("[data-result='upkeep.read']");
  const refresh = panel.getByRole("button", {name: "Refresh local status", exact: true});
  const check = panel.getByRole("button", {name: /^Check releases/});
  const retry = panel.getByRole("button", {name: /^Retry check/});
  const dialog = page.locator("dialog[open]");
  const shown = text => result.getByText(text, {exact: true}).first().waitFor();
  const running = "Checking releases. You can keep working.";

  async function confirm(button) {
    await button.tap();
    await dialog.getByText(/Ask GitHub for this app's public release list/).waitFor();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await dialog.waitFor({state: "detached"});
  }

  await shown("v9.1.0");
  assert.equal(await tell("count"), 1);
  assert.equal(await panel.locator("input").count(), 0);
  await check.tap();
  await dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
  for (let i = 0; i < 10; i++) {
    const response = page.waitForResponse(reply => reply.url() === origin + "/api/work/invoke" &&
      reply.request().postDataJSON().id === "upkeep.read");
    await refresh.tap();
    assert.equal((await response).status(), 200);
  }
  assert.equal(await tell("count"), 1);
  await confirm(check);
  await shown(running);
  assert.equal(await tell("rate_limited"), 2);
  await shown("GitHub asks for a wait.");
  assert.ok(await retry.isDisabled());
  assert.match(await retry.getAttribute("title"), /Ask again in 60 seconds/);
  const started = invokes.find(event => event.id === "upkeep.check" && event.decision);
  const pair = started.reply.result.run.$run;
  assert.ok(invokes.some(event => event.id === "upkeep.read" && event.request.operation === pair));
  await shown("v9.1.0");
  await tell(59);
  await page.waitForFunction(() => document.querySelector("[data-offer='upkeep.read.check.retry']")
    ?.title.includes("Ask again in 1 second."));
  await tell(1);
  await tell("hold");
  await confirm(retry);
  await shown(running);
  await page.goto(origin + "/work/operate/calculator");
  await page.waitForFunction(() => !!window.workspace);
  await page.goto(origin + updates);
  await shown(running);
  assert.equal(await tell("offline"), 3);
  await shown("GitHub could not be reached.");
  assert.ok(await retry.isEnabled());

  const held = view.hold(event => event.id === "upkeep.check" && event.decision);
  t.after(() => held.release());
  await tell("timeout");
  await confirm(retry);
  const lost = await held.arrived;
  assert.equal(lost.status, 200);
  await page.reload();
  held.release();
  await page.locator(".unseen-line").filter({hasText: "Check releases"}).waitFor();
  await shown("GitHub did not answer in time.");
  const receipts = await page.evaluate(async () => (await (await fetch("/api/work/outcomes")).json()).unseen);
  assert.ok(receipts.some(row => row.requestId === lost.requestId && row.state === "done"));
  assert.equal(await tell("replace"), 4);
  await refresh.tap();
  await shown("The program file is changing.");
  await page.waitForTimeout(2100);
  await refresh.tap();
  await result.getByText(/was replaced or rewritten/).waitFor();
  assert.match(await result.innerText(), /Settings > Preferences, choose Review exit/);
  await pictures(page, panel);
  assert.equal(await tell("count"), 4);
  assert.deepEqual(view.errors, []);
});
