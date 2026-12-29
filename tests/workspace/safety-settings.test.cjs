"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const path = "/work/settings/preferences";
const server = "tests.workspace.test_safety_settings";
const section = page => page.locator("section:has(> h2:text-is('Safety'))");
const button = (page, name) => section(page).getByRole("button", {name: new RegExp("^" + name)});
const dialog = page => page.locator("dialog[open]");
const choose = (page, name) => dialog(page).getByRole("button", {name, exact: true}).tap();

function clean(text, control) {
  assert.ok(text.includes(control), "missing control " + control);
  for (const marker of ["Q71x", "V92p", "S42r", "Y45w", "M08z"]) {
    assert.ok(!text.includes(marker), "private text escaped");
  }
}

test("Escape and STOP ALL cancel the keyboard review before a board setting changes", async t => {
  const {page, invokes, errors} = await open(t, {path, server});
  const arrival = button(page, "Connect on arrival");
  await page.setViewportSize({width: 512, height: 384});
  for (const key of ["Escape", "Control+Shift+F12"]) {
    await arrival.press("Enter");
    await dialog(page).waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    assert.match(await dialog(page).innerText(), /Connect on arrival\?/);
    assert.match(await dialog(page).innerText(), /WRITES/);
    await page.keyboard.press(key);
    await dialog(page).waitFor({state: "hidden"});
    if (key === "Escape") assert.ok(await arrival.evaluate(node => node === document.activeElement));
  }
  assert.deepEqual(invokes.filter(row => row.id === "safety.set").map(row => row.status), [428, 428]);
  assert.deepEqual(errors, []);
});

test("operators review one choice and see changes from this and other pages", async t => {
  const {page, tell, invokes, errors} = await open(t, {path, server, hasTouch: true});
  const panel = section(page);
  const stop = button(page, "Stop asking");
  await stop.waitFor();
  await panel.getByText("In order.", {exact: true}).waitFor();
  assert.equal(await panel.locator("h3").count(), 5);
  await tell("no gate");
  const encrypt = button(page, "Encrypt new macros");
  await panel.locator("button[title^='Set up the access gate first, in Settings, Access.']").waitFor();
  assert.ok(await encrypt.isDisabled());
  assert.match(await encrypt.getAttribute("title"), /Without it nothing can be encrypted/);
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    await panel.evaluate(node => node.scrollIntoView({block: "start"}));
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
    if (process.env.SAFETY_PROOF) {
      await page.screenshot({path: process.env.SAFETY_PROOF + "/" + width + ".png"});
      await encrypt.evaluate(node => node.scrollIntoView({block: "end"}));
      await page.screenshot({path: process.env.SAFETY_PROOF + "/" + width + "-macros.png"});
    }
  }

  await page.setViewportSize({width: 390, height: 844});
  await stop.tap();
  await dialog(page).getByText(/These no longer ask/).waitFor();
  assert.doesNotMatch(await dialog(page).innerText(), /own risk|lab you control/i);
  await choose(page, "Cancel");
  await dialog(page).waitFor({state: "hidden"});
  await button(page, "Suppress warnings").tap();
  await dialog(page).getByText(
    /Use at your own risk\. Once the first-use notice is accepted: These no longer ask/).waitFor();
  assert.doesNotMatch(await dialog(page).innerText(), /lab you control|lab-only|remain responsible/i);
  await choose(page, "Cancel");
  await dialog(page).waitFor({state: "hidden"});
  assert.deepEqual(invokes.filter(r => r.id === "safety.set").map(r => r.status), [428, 428]);
  await stop.tap();
  await choose(page, "Confirm");
  await button(page, "Ask before dangerous commands").waitFor();
  await panel.getByText("Do not ask.", {exact: true}).waitFor();
  const writes = invokes.filter(r => r.id === "safety.set");
  assert.deepEqual(writes.map(r => r.status), [428, 428, 428, 200]);
  assert.deepEqual(writes.at(-1).request, {choice: "confirm:off"});
  await tell("elsewhere");
  await button(page, "Stop connecting on arrival").waitFor();
  await tell("damage");
  await button(page, "Stop asking").waitFor();
  await button(page, "Ask before dangerous commands").waitFor();
  await button(page, "Save new macros as plain files").waitFor();
  assert.ok(await encrypt.isDisabled());
  assert.equal(await panel.getByText("Unknown. Treated as on until you choose.", {exact: true}).count(), 2);
  await tell("viewer");
  await page.reload();
  const result = panel.locator("[data-result='safety.read']");
  await result.getByText("Ask first.", {exact: true}).waitFor();
  assert.equal(await result.locator("button").count(), 0);
  assert.equal(await panel.locator("h3").count(), 5);
  assert.deepEqual(errors, []);
});

test("the Safety panel, review, Raw and failed changes contain no private data", async t => {
  const {page, tell, invokes, errors} = await open(t, {path, server, hasTouch: true});
  const panel = section(page);
  await button(page, "Stop asking").waitFor();
  await tell("macro");
  await panel.getByText(/1 encrypted macro is stored here/).waitFor();
  const encrypt = "Encrypt new macros", plain = "Save new macros as plain files";
  for (const [label, ending] of [
    [encrypt, "stale"], [encrypt, "fail"], [encrypt, "save"],
    [plain, "stale"], [plain, "fail"], [plain, "save"]
  ]) {
    await tell(ending === "fail" ? "fail" : "save");
    await button(page, label).tap();
    await dialog(page).waitFor();
    clean(await dialog(page).innerText(), label + "?");
    if (ending === "stale") await tell("elsewhere");
    const result = page.waitForResponse(response =>
      response.url().endsWith("/api/work/invoke") &&
      response.request().postDataJSON().id === "safety.set");
    await choose(page, "Confirm");
    const reply = await (await result).json();
    await dialog(page).waitFor({state: "hidden"});
    if (ending === "save") {
      assert.equal(reply.result, "Saved.");
      await button(page, label === plain ? encrypt : plain).waitFor();
    } else {
      assert.equal(reply.refused, true);
      clean(reply.error, ending === "fail" ? "earlier choice holds" : "Decision expired or changed");
      await button(page, label).waitFor();
    }
    await panel.locator(".ws-raw summary").click();
    const raw = panel.locator(".ws-raw pre");
    await raw.filter({hasText: "safety.read"}).waitFor();
    clean(await raw.innerText(), "safety.read");
    clean(await panel.innerHTML(), "Encrypt saved macros");
    await panel.locator(".ws-raw summary").click();
  }
  clean(JSON.stringify(invokes), "safety.set");
  assert.throws(() => clean("control Q71x", "control"), /private text escaped/);
  assert.deepEqual(errors, []);
});
