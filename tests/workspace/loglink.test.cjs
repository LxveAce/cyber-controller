"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a handheld link lasts for this Library document only", {timeout: 100000}, async t => {
  const {page, invokes, errors, tell, hold} = await open(t, {path: "/work/capture/library",
    server: "tests.workspace.test_loglink", hasTouch: true});
  const panel = page.locator("section:has(> h2:text-is('Import logs'))");
  const address = panel.getByLabel("IPv4 address");
  const port = panel.getByLabel("HTTP port", {exact: true});
  const pin = panel.getByLabel("Six-digit PIN");
  const button = id => panel.locator('button[data-command="library.' + id + '"]:visible');
  const dialog = page.locator("dialog[open]");
  const link = () => tell("link");
  try {
    await address.waitFor();
    const number = String((await link()).port);
    async function prepare() {
      await address.fill("127.0.0.1");
      await port.fill(number);
      await button("connect").press("Enter");
      await pin.waitFor();
      assert.ok(await address.isDisabled() && await port.isDisabled());
      assert.equal(await pin.getAttribute("type"), "password");
      assert.equal(await pin.getAttribute("autocomplete"), "off");
    }
    await page.waitForLoadState("networkidle");
    await address.fill("127.0.0.1");
    await port.fill(number);
    await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
    for (const text of ["Capture", "Library"]) {
      await page.getByRole("menu").getByText(text, {exact: true}).click();
    }
    await page.getByRole("menu").getByRole("menuitem", {name: /^Connect/}).click();
    await pin.waitFor();
    await page.keyboard.press("Control+K");
    const palette = page.getByRole("combobox", {name: "Find a page or command"});
    await palette.fill("library.disconnect");
    await palette.press("Enter");
    await panel.getByText(/Disconnected here/).waitFor();
    assert.equal(await address.inputValue(), "");
    await prepare();
    await pin.fill("0000000");
    await button("unlock").tap();
    assert.equal(await pin.inputValue(), "");
    await pin.fill("000001");
    await button("unlock").tap();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await panel.getByText(/PIN not accepted/).waitFor();
    assert.equal(await pin.inputValue(), "");
    await pin.fill("123456");
    await button("unlock").tap();
    await dialog.waitFor();
    assert.ok((await dialog.innerText()).includes("127.0.0.1:" + number));
    assert.equal(await pin.inputValue(), "");
    await dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
    assert.equal(await pin.inputValue(), "");
    await pin.fill("123456");
    await button("unlock").tap();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    await button("refresh").waitFor();
    assert.equal(invokes.filter(event => event.id === "library.unlock" && event.status === 200).length, 2);
    await button("refresh").tap();
    await panel.getByText(/123456.wigle.csv/).first().waitFor();
    await panel.locator("summary:text-is('Raw')").click();
    const raw = await panel.locator(".ws-raw pre").innerText();
    const storage = await page.evaluate(() => JSON.stringify([sessionStorage, localStorage, location.href]));
    for (const hidden of ["127.0.0.1", "123456", "wigle.csv", invokes.at(-1).request.generation]) {
      assert.ok(!raw.includes(hidden) && !storage.includes(hidden));
    }
    await panel.locator("summary:text-is('Raw')").click();
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const size of ["normal", "largest"]) {
        await page.locator("#workspace").evaluate((node, size) => node.dataset.textSize = size, size);
        await address.evaluate(input => input.scrollIntoView({block: "center"}));
        await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
        const box = await panel.boundingBox();
        assert.ok(box.x >= -1 && box.x + box.width <= width + 1, JSON.stringify(box));
        assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
        if (process.env.LINK_PROOF)
          await page.screenshot({path: process.env.LINK_PROOF + "/" + width + "-" + size + ".png"});
      }
    }
    const late = hold(event => event.id === "library.refresh");
    await button("refresh").tap();
    await late.arrived;
    await button("disconnect").tap();
    await panel.getByText(/Disconnected here/).waitFor();
    late.release();
    assert.equal((await link()).running, false);
    assert.equal(await address.inputValue(), "");
    assert.equal(await port.inputValue(), "");
    assert.ok(await button("refresh").isHidden());
    await prepare();
    await pin.fill("000001");
    await page.locator("#stop-all").tap();
    await page.waitForFunction(() => !document.querySelector('input[type=password]'));
    assert.equal(await address.inputValue(), "");
    await prepare();
    const leaving = hold(event => event.id === "library.disconnect");
    await page.reload();
    await leaving.arrived;
    leaving.release();
    await address.waitFor();
    assert.equal((await link()).running, false);
    assert.equal(await address.inputValue(), "");
    assert.deepEqual(errors, []);
  } catch (error) {
    console.log(errors, invokes.map(event => [event.id, event.status]));
    throw error;
  }
});
