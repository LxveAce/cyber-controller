"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

for (const beside of [true, false]) test("page beside panel: " + beside, async t => {
  const {page, errors} = await open(t, {init: `(${function(beside) {
    Object.defineProperty(window, "CCBroadcast", {
      set() {},
      get() {
        return {version: 1, mount(root) {
          const article = document.createElement("article");
          article.id = "reference";
          root.append(article);
          return {beside, update() {}, destroy() { article.remove(); }};
        }};
      }
    });
  }})(${beside})`});
  const panel = page.getByRole("heading", {name: "Specimen", exact: true});
  await panel.waitFor();
  assert.equal(await page.locator("#reference").count(), Number(beside));
  assert.deepEqual(errors, []);
});
