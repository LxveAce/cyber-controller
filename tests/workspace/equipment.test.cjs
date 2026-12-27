"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const root = "../../src/ui/web/workspace/";
const equipment = require(root + "pages/settings/equipment.js");
const manifest = require(root + "pages/settings/equipment.json");
const catalog = require(root + "kit/routes.json");
const routes = require(root + "kit/routes.js");

test("Equipment keeps its address without a second form or commands", () => {
  const address = "/work/settings/preferences?pane=equipment";
  assert.throws(() => routes.createRouter(catalog).resolve(address), routes.LocationError);
  const router = routes.createRouter(catalog, {
    authorize: (slug, refs) => slug === "preferences" && refs.pane === "equipment" &&
      Object.keys(refs).length === 1
  });
  const route = router.resolve(address);
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, manifest.slug);
  assert.deepEqual(manifest.commands, []);
  const view = equipment.mount();
  view.update({});
  view.destroy();
});
