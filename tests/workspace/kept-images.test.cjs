"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const path = "/work/devices/os-images";
const server = "tests.workspace.test_kept_images";
const remove = "os-images.delete-kept";
const read = "os-images.kept";

test("review one kept image with warnings off, cancel and then delete it", async t => {
  const {page, invokes, errors, tell} = await open(t, {path, server});
  const panel = page.locator("section:has(> h2:text-is('Kept images'))");
  const grid = panel.getByRole("grid", {name: "Kept images"});
  const filter = panel.getByRole("searchbox", {name: /Filter Kept images/});
  const row = name => grid.locator("tbody tr").filter({has: page.getByText(name, {exact: true})});
  const act = name => row(name).getByRole("button", {name: /^Delete/});
  const dialog = page.locator("dialog[open]");
  const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
  const sent = () => invokes.filter(item => item.id === remove && item.decision);
  await grid.waitFor();
  assert.deepEqual(invokes.map(item => item.id), [read]);
  assert.match(await panel.innerText(), /0\.0 MB in 3 images\./);
  assert.match(await grid.innerText(), /Recorded SHA-256/);
  await filter.fill("disk");
  await act("disk.img").click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /Erase data[\s\S]*disk\.img[\s\S]*3 B[\s\S]*2026-04-05/);
  assert.match(await dialog.innerText(), /Permanently delete this kept image and its record\?/);
  assert.match(await dialog.innerText(), /Your local files, prepared copies and drives stay unchanged\./);
  await dialog.getByRole("button", {name: "Cancel", exact: true}).click();
  await dialog.waitFor({state: "hidden"});
  assert.equal(sent().length, 0);
  assert.equal(await act("disk.img").evaluate(node => node === document.activeElement), true);
  await act("disk.img").click();
  await confirm.click();
  await panel.getByText(/0\.0 MB in 2 images\./).waitFor();
  assert.equal(sent().length, 1);
  assert.deepEqual(Object.keys(sent()[0].request), ["ref"]);
  assert.match(sent()[0].request.ref, /^[a-f0-9]{64}$/);
  assert.equal(await filter.inputValue(), "disk");
  assert.equal(await row("disk.img").locator("button:enabled").count(), 0);
  assert.equal(await panel.evaluate(node => node.contains(document.activeElement)), true);
  await filter.focus();
  await page.mouse.move(0, 0);
  await row("disk.img").waitFor({state: "detached"});
  await filter.fill("");
  await tell("change");
  await act("other.img").click();
  await panel.getByText(/changed or is missing/).first().waitFor();
  assert.equal(await dialog.count(), 0);
  assert.equal(sent().length, 1);
  await act("old-disk.img").click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /Permanently delete this older file\? The app no longer uses it\./);
  await page.evaluate(() => {
    const send = window.fetch;
    window.fetch = async (...args) => {
      const reply = await send(...args);
      if (reply.url.endsWith("/api/work/invoke") && reply.status === 200) {
        window.fetch = send;
        throw new TypeError("Lost reply");
      }
      return reply;
    };
  });
  await confirm.click();
  await panel.getByText(/Deletion unconfirmed\. Refresh kept images to check\./).first().waitFor();
  await panel.getByRole("button", {name: "Refresh kept images", exact: true}).click();
  await panel.getByText(/0\.0 MB in 1 image\./).waitFor();
  assert.equal(sent().length, 2);
  assert.deepEqual(sent().map(item => item.status), [200, 200]);
  assert.deepEqual(errors, []);
});
