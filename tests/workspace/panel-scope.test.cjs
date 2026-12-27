"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("a pane shows its own panel and the page panel", async t => {
  const path = "/work/devices/firmware";
  const view = await open(t, {server: "tests.workspace.test_panel_scope", path});
  for (const pane of ["", "jobs", "files"]) {
    const page = pane ? await view.tab(path + "?pane=" + pane) : view.page;
    const title = name => page.getByRole("heading", {name, exact: true});
    await title("Page contents").waitFor();
    assert.equal(await title("Pane contents").count(), Number(pane === "files"));
  }
  assert.deepEqual(view.errors, []);
});
