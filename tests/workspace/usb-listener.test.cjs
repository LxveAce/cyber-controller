"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a USB listener starts only on confirmation and stops with touch or keys", async t => {
  const {page, invokes, errors, tell, hold} = await open(t, {
    path: "/work/operate/messages", server: "tests.workspace.test_usb_listener", hasTouch: true
  });
  const panel = page.locator("section:has(> h2:text-is('USB listener'))");
  const press = id => panel.locator('button[data-command="lora.' + id + '"]');
  const dialog = page.locator("dialog[open]");
  const answer = label => dialog.getByRole("button", {name: label, exact: true}).tap();
  const shot = async name => {
    if (process.env.CC_MESH_PICTURES) await page.screenshot({path: process.env.CC_MESH_PICTURES + "/usb-" + name + ".png"});
  };
  const link = name => page.getByRole("link", {name, exact: true}).tap();
  await link("Open LoRa");
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 850});
    await panel.getByText(/Choose a radio and listening plan/).waitFor();
    await panel.locator("select[data-offer]").selectOption({label: "Stick (lora:1-4)"});
    await panel.locator('[data-field="country"]').fill("US");
    await panel.locator('[data-field="plan"]').selectOption("longfast");
    await panel.locator('[data-field="lorawan"]').check();
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((root, size) => root.dataset.textSize = size, size);
      await panel.evaluate(box => box.scrollIntoView({block: "start"}));
      await shot(width + "-" + size);
      assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    }
    await page.locator("#workspace").evaluate(root => root.dataset.textSize = "normal");
    await press("listen").tap();
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /Stick.*LongFast.*MHz.*LoRaWAN.*save/s);
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await shot("review-" + width);
    await answer("Cancel");
    assert.ok(!(await tell("state")).running);
    if (width === 1280) await page.locator("body").press("F5");
    else await press("listen").press("Enter");
    await answer("Confirm");
    await panel.getByText(/Listening on lora:1-4/).waitFor();
    assert.ok((await tell("state")).running);
    await shot("running-" + width);
    assert.ok(await press("listen").isDisabled());
    assert.ok(await panel.locator("select[data-offer]").isHidden());
    if (width === 390) {
      const receipt = hold(e => e.id === "lora.stop");
      await press("stop").tap();
      await receipt.arrived;
      assert.equal(await press("stop").getAttribute("aria-busy"), "true");
      receipt.release();
    } else await page.locator("body").press("Shift+F5");
    await panel.getByText(/Listener stopped/).waitFor();
    assert.equal(await panel.getByText("Done.", {exact: true}).count(), 0);
    assert.ok(!(await tell("state")).running);
    await panel.getByText(/Choose a radio and listening plan/).waitFor();
  }
  assert.equal((await tell("absent")).opens, 2);
  await press("radios").tap();
  await panel.getByText(/USB LoRa discovery requires Linux|No USB LoRa radio found/).waitFor();
  await shot("absent");
  assert.equal(invokes.filter(e => e.id === "lora.stop" && e.status === 200).length, 2);
  await link("Open LoRa packets");
  await link("Open LoRa");
  await link("Open Messages");
  await page.getByRole("link", {name: "Open Mesh", exact: true}).waitFor();
  assert.deepEqual(errors, []);
});
