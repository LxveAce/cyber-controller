"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {openWorkspace} = require("./open-workspace.cjs");
const {stages} = require("../../src/ui/web/workspace/kit/routes.json");

const paths = stages.flatMap(stage => stage.pages.flatMap(({slug, panes}) => {
  const path = stage.id + "/" + slug;
  return [path, ...Object.keys(panes || {}).map(pane => path + "?pane=" + pane)];
}));

function measure() {
  const stop = document.getElementById("stop-all");
  const panel = document.getElementById("document");
  function hit(node, x, y) {
    const r = node.getBoundingClientRect();
    return node.contains(document.elementFromPoint(r.x + r.width * x, r.y + r.height * y));
  }
  function inSight() {
    const r = stop.getBoundingClientRect();
    return r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight && r.right <= innerWidth &&
      hit(stop, 0.5, 0.5);
  }
  function reachable(node) {
    for (const align of ["center", "start", "end", "nearest"]) {
      node.scrollIntoView({block: align, inline: align, behavior: "instant"});
      if ([0.5, 0.15, 0.85].some(x => [0.5, 0.15, 0.85].some(y => hit(node, x, y)))) return true;
    }
    return false;
  }
  const controls = document.querySelectorAll(
    "button, input, select, textarea, a[href], summary, [role=button], [contenteditable=true]");
  const missed = [];
  let visible = inSight();
  let checked = 0;
  for (const node of controls) {
    if (!node.getClientRects().length || node.matches(":disabled") || node.closest("[inert]")) continue;
    checked++;
    if (!reachable(node)) {
      missed.push(node.id || node.getAttribute("aria-label") || node.labels?.[0]?.innerText ||
        node.innerText || node.tagName);
    }
    visible &&= inSight();
  }
  // scrollIntoView can move even an overflow:hidden parent, unlike a wheel or touch gesture.
  for (const region of document.querySelectorAll("main, #announcements, #document, #dock")) {
    const scrollable = ["auto", "scroll"].includes(getComputedStyle(region).overflowY);
    if (!scrollable && region.scrollHeight > region.clientHeight) {
      missed.push((region.id || region.tagName) + " scroll");
    }
  }
  return {height: panel.clientHeight, row: stop.offsetHeight, visible, missed, checked,
    size: document.body.dataset.textSize || "normal"};
}

test("a failed read leaves a scrollable row and reachable controls on every page", async t => {
  const {page, errors} = await openWorkspace(t, "webview", "operator", {previews: true});
  page.setDefaultTimeout(30000);
  const fail = route => route.fulfill({status: 503, json: {refused: true}});
  await page.route("**/api/work/invoke", fail);
  // Pages without an automatic command still read the status feed on entry.
  let automatic;
  await page.route("**/api/work/status", route => automatic ? route.fallback() : fail(route));
  const failures = [];
  let total = 0;
  for (const size of ["normal", "large", "largest"]) {
    if (size !== "normal") await page.evaluate(size => localStorage.setItem("cc.display", JSON.stringify({size})), size);
    for (const path of paths) {
      automatic = path === "devices/inventory" || path === "devices/inventory?pane=health";
      await page.setViewportSize({width: 512, height: 384});
      const failed = page.waitForResponse(r => r.status() === 503 && /\/api\/work\/(invoke|status)$/.test(r.url()));
      const reply = await page.goto("/work/" + path);
      assert.equal(reply.status(), 200, path);
      await failed;
      await page.waitForFunction(() => typeof window.workspace?.invoke === "function");
      const windows = [[512, 384], [720, 480], [1440, 900]];
      if (automatic) {
        await page.locator("#command-announcement").filter({hasText: "Refused."}).waitFor();
        assert.ok(await page.locator("#announcements").isVisible());
        if (size === "largest") windows.push([512, 384, true]);
      }
      for (const [width, height, longNotice] of windows) {
        await page.setViewportSize({width, height});
        if (longNotice) {
          await page.locator("#command-announcement").evaluate(node => { node.textContent = node.textContent.repeat(30); });
        }
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const view = await page.evaluate(measure);
        total += view.checked;
        if (view.size !== size || view.height < view.row || !view.visible || view.missed.length) {
          failures.push({path, expectedSize: size, width, longNotice, ...view});
        }
      }
    }
  }
  t.diagnostic(paths.length + " pages and panes, " + total + " control checks");
  assert.deepEqual(errors.filter(error => !(Array.isArray(error) && /\/api\/work\/(invoke|status)$/.test(error[0]) &&
    error[1].includes("503"))), []);
  assert.deepEqual(failures, []);
});
