"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a typed board message stays local until confirmed and survives an uncertain write", async t => {
  const {page, invokes, errors, tell} = await open(t, {
    path: "/work/operate/messages", server: "tests.workspace.test_meshradio", hasTouch: true
  });
  const panel = page.locator("section:has(> h2:text-is('Meshtastic board'))");
  const command = id => panel.locator('button[data-command="mesh.' + id + '"]');
  const dialog = page.locator("dialog[open]");
  const answer = label => dialog.getByRole("button", {name: label, exact: true}).tap();
  const shot = async name => {
    if (process.env.CC_MESH_PICTURES) await page.screenshot({path: process.env.CC_MESH_PICTURES + "/" + name + ".png"});
  };
  const draft = panel.locator("textarea");
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 850});
    await command("boards").press("Enter");
    await command("read").tap();
    assert.equal(await panel.locator('select[data-offer]').inputValue(), "");
    await panel.locator('select[data-offer]').selectOption({label: "!00000009"});
    await panel.locator('[data-field="channel"]').fill("2");
    const body = "Meet at the bridge\nCafé " + width;
    await draft.fill("é".repeat(117));
    assert.ok(await command("send").isDisabled());
    await draft.fill(body);
    await panel.getByText(Buffer.byteLength(body) + "/233 UTF-8 bytes").waitFor();
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((root, size) => root.dataset.textSize = size, size);
      await draft.evaluate(box => box.scrollIntoView({block: "center"}));
      await shot(width + "-" + size);
      assert.deepEqual(await page.locator("#document").evaluate(doc => {
        const edge = doc.getBoundingClientRect().left + doc.clientWidth + 1;
        return doc.scrollWidth <= doc.clientWidth + 1 ? [] :
          [...doc.querySelectorAll("*")].filter(el => el.getBoundingClientRect().right > edge)
            .map(el => [el.tagName, el.className, el.clientWidth]).slice(0, 8);
      }), []);
    }
    await page.locator("#workspace").evaluate(root => root.dataset.textSize = "normal");
    await command("send").tap();
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /USB-Mesh.*Hill.*!00000009/s);
    assert.equal(await dialog.locator("pre").nth(1).textContent(), body);
    assert.doesNotMatch(await dialog.innerText(), /\[withheld\]/);
    assert.ok(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
    await shot("review-" + width);
    await answer("Cancel");
    await page.locator("dialog:has(pre)").waitFor({state: "detached"});
    assert.deepEqual(await page.evaluate(text => [...document.querySelectorAll("body *")]
      .filter(node => !node.children.length && node.textContent.includes(text))
      .map(node => [node.tagName, node.className]), body), []);
    assert.equal(await draft.inputValue(), body);
    const before = (await tell("loss")).writes;
    await command("send").press("Enter");
    await answer("Confirm");
    await panel.locator('p[data-family="mesh.send"]').filter({hasText: /cannot tell whether/}).waitFor();
    assert.equal(await panel.getByText(/Write uncertain/).count(), 1);
    assert.equal(await panel.getByText("Done.", {exact: true}).count(), 0);
    assert.equal(await draft.inputValue(), body);
    await panel.getByText(/Meet at the bridge/).first().waitFor();
    await panel.locator('p[data-family="mesh.send"]').evaluate(line => line.scrollIntoView({block: "center"}));
    await shot("uncertain-" + width);
    assert.equal(await draft.inputValue(), body);
    await command("remove").evaluate(button => button.scrollIntoView({block: "center"}));
    await shot("inbox-" + width);
    await panel.locator(".ws-raw summary").tap();
    assert.ok(!(await panel.locator(".ws-raw pre").innerText()).includes("Meet at the bridge"));
    assert.ok(!(await page.locator("#work-raw").textContent()).includes("Meet at the bridge"));
    await panel.locator(".ws-raw summary").tap();
    assert.equal((await tell("ok")).writes, before + 1);
    assert.ok(!JSON.stringify(await page.evaluate(() => [location.href, history.state,
      localStorage, sessionStorage])).includes("Meet at the bridge"));
    await panel.getByRole("button", {name: "Open", exact: true}).tap();
    assert.equal(await panel.locator('[data-path="mesh.read.full"] output').textContent(), body);
    await command("clear").tap();
    await answer("Confirm");
    await panel.getByText(/Last clear/).waitFor();
    await command("clear").waitFor({state: "detached"});
    await panel.locator("select[data-offer]").selectOption({label: "Everyone on this channel"});
    await draft.fill("One short broadcast");
    await command("send").tap();
    await dialog.getByText(/Everyone on this channel/).waitFor();
    await answer("Confirm");
    await panel.getByText(/Written to the board/).waitFor();
    assert.equal(await draft.inputValue(), "");
    assert.equal((await tell("ok")).writes, before + 2);
    await command("remove").tap();
    await answer("Confirm");
    await command("remove").waitFor({state: "detached"});
  }
  assert.equal(invokes.filter(e => e.id === "mesh.send" && e.status === 200).length, 4);
  const beforeStop = (await tell("ok")).writes;
  await draft.fill("Do not send");
  await command("send").tap();
  const stop = page.waitForResponse(reply => reply.url().endsWith("/api/broadcast/intent"));
  await answer("STOP ALL");
  await dialog.waitFor({state: "hidden"});
  assert.equal((await tell("ok")).writes, beforeStop);
  assert.equal((await stop).status(), 409); // No eligible broadcast boards.
  await page.getByRole("link", {name: "Open Mesh", exact: true}).tap();
  await page.getByRole("link", {name: "Open Messages", exact: true}).tap();
  await command("boards").waitFor();
  assert.equal(await draft.inputValue(), "");
  assert.deepEqual(errors, []);
});
