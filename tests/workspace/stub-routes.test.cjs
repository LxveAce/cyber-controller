"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {createRouter} = require("../../src/ui/web/workspace/kit/routes.js");
const manifest = require("../../src/ui/web/workspace/kit/routes.json");
const {workspace} = require("./served.cjs");

test("an explicit destination or unbuilt state takes precedence over the manifest fallback", () => {
  const router = createRouter(manifest, {
    available: ["graph"],
    legacyPages: {graph: "map", survey: null},
  });
  assert.equal(router.resolve("/work/analyze/graph").fallback, "/reform?workspace=legacy#map");
  assert.equal(router.resolve("/work/operate/survey").fallback, undefined);
});

test("every older view a page names resolves to an address that can be opened", () => {
  let checked = 0;
  for (const stage of manifest.stages) {
    for (const page of stage.pages) {
      if (page.legacy == null) continue;
      const router = createRouter(manifest, {legacyPages: {[page.slug]: page.legacy}});
      const {fallback} = router.resolve("/work/" + stage.id + "/" + page.slug);
      assert.equal(typeof fallback, "string", page.slug);
      assert.doesNotMatch(fallback, /[<>]/, page.slug);
      checked++;
    }
  }
  assert.ok(checked > 40);
});

test("workspace navigation replaces fixture-only pages", async t => {
  const page = await workspace(t, "shell");
  assert.ok(page);
  await page.route("**/reform?workspace=legacy", route => route.continue());
  const existing = "/reform?workspace=legacy";
  const views = [
    ["Graph", "analyze/graph", "hunt", "graph"],
    ["Survey", "operate/survey", "scanners", "plan"],
    ["Recovery", "analyze/recovery", "crack"],
    ["Targets", "scan/targets", "hunt"],
    ["Rules", "operate/rules", "device"],
  ];
  const unbuilt = [
    ["Missions", "operate/missions"],
  ];
  for (const [name, path, anchor, tab] of views) {
    await t.test(name + " opens the older view", async () => {
      await page.goto("/work/" + path);
      await page.waitForURL("**" + existing + "#" + anchor, {timeout: 15000});
      assert.equal(await page.locator(".navitem[data-view=" + anchor + "]").count(), 1);
      if (tab) assert.equal(await page.locator("#subtab-" + anchor + "-" + tab).count(), 1);
    });
  }
  await t.test("Macros keeps its workspace route while it owns Start Macro", async () => {
    await page.goto("/work/operate/macros");
    await page.locator("#navigation [aria-current=page]").waitFor({state: "attached"});
    assert.equal(new URL(page.url()).pathname, "/work/operate/macros");
  });
  for (const [name, path] of unbuilt) {
    await t.test(name + " shows only a title, notice and link", async () => {
      await page.goto("/work/" + path);
      const view = page.locator(".ws-page");
      await view.waitFor();
      assert.equal(await view.getByRole("heading", {name}).count(), 1);
      assert.equal(await view.locator("p").innerText(), "Not built in this version.");
      assert.equal(await view.getByRole("link", {name: "Open the existing pages"}).getAttribute("href"), existing);
      assert.equal(await view.locator("button, input, select, textarea, tr").count(), 0);
      assert.doesNotMatch(await view.innerText(), /Demo A|Sample clock|Clock comparison/);
    });
  }
  await t.test("the navigation links use the same destinations", async () => {
    await page.goto("/work/operate/calculator");
    const links = page.locator("#navigation a");
    for (const [name, , anchor] of views) {
      assert.equal(await links.filter({hasText: name}).getAttribute("href"), existing + "#" + anchor);
    }
    for (const [name, path] of unbuilt) {
      assert.equal(await links.filter({hasText: name}).getAttribute("href"), "/work/" + path);
    }
    assert.equal(await links.filter({hasText: "Macros"}).getAttribute("href"), "/work/operate/macros");
  });
});
