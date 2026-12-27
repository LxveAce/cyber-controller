"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const web = path.resolve(__dirname, "../../src/ui/web/workspace");
const { arrangement, direction } = require(path.join(web, "kit/layouts.js"));

const state = {
  density: "touch", theme: "light",
  layouts: {
    inventory: {ratios: {details: 0.38}, dockHeight: 180},
    packets: {ratios: {fields: 0.55, details: 0.97}, dockHeight: 9999}
  }
};

test("page sizes stay separate and ignore malformed dimensions", () => {
  assert.deepEqual(arrangement(state, "inventory"), {details: 0.38, dockHeight: 180});
  assert.deepEqual(arrangement(state, "packets"), {fields: 0.55, details: 0.97, dockHeight: 9999});
  assert.deepEqual(arrangement(state, "hosts"), {});
  assert.deepEqual(arrangement({layouts: {hosts: {ratios: {
    details: "40%", fields: NaN}, dockHeight: Infinity}}}, "hosts"), {});
});

test("only a single standard directional press moves focus", () => {
  const pad = {mapping: "standard", buttons: Array.from({length: 16}, () => ({pressed: false}))};
  for (const [i, button] of pad.buttons.entries()) {
    button.pressed = true;
    assert.equal(direction(pad), ({12: -1, 13: 1, 14: -1, 15: 1})[i] ?? 0);
    button.pressed = false;
  }
  pad.buttons[12].pressed = pad.buttons[13].pressed = true;
  assert.equal(direction(pad), 0);
  pad.buttons[12].pressed = false;
  assert.equal(direction({...pad, mapping: ""}), 0);
  assert.equal(direction(null), 0);
});

function shell(slug, display) {
  const read = file => readFileSync(path.join(web, file), "utf8");
  const styles = ["tokens", "frame", "routes", "dock", "tree-split", "layouts"]
    .map(name => read("kit/" + name + ".css")).join("\n");
  const body = read("shell.html").split("<body")[1].split("</body>")[0].replace(/^[^>]*>/, "");
  return '<!doctype html><style>' + styles + '</style><body id="workspace">' +
    '<script type="application/json" id="workspace-config">' +
    JSON.stringify([{route: {slug}, hasTable: true, display}]) + '</script>' + body +
    '<script>' + read("kit/theme.js") + '</script><script>' + read("kit/tree-split.js") + '</script><script>' + read("kit/layouts.js") + '</script>';
}

test("saved splits, keyboard tabs, drawer, touch and opt-in gamepad at desktop and 200% zoom", async t => {
  assert.ok(process.env.CC_ISO_HOME, "Needs an isolated home");
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  for (const slug of ["inventory", "packets"]) {
    const page = await browser.newPage({offline: true, serviceWorkers: "block",
      viewport: {width: 1440, height: 900}, deviceScaleFactor: 2, hasTouch: true});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => { errors.push("network"); return route.abort(); });
    await page.evaluate(() => {
      window.calls = [];
      window.fetch = async url => {
        calls.push(url);
        throw Error("offline");
      };
      window.presses = 0;
      window.pad = {mapping: "standard", buttons: Array.from({length: 16}, () => ({pressed: false}))};
      navigator.getGamepads = () => { presses++; return [null, pad]; };
    });
    await page.setContent(shell(slug, state).replace(/\r/g, ""));
    await page.evaluate(() => {
      const get = id => document.getElementById(id);
      get("drawer").onclick = () => {
        get("drawer").setAttribute("aria-expanded", get("rail").classList.toggle("open"));
      };
      get("navigation").innerHTML = '<a href="#one">First</a><a href="#two">Second</a>';
      get("document").innerHTML = '<section class="work-results"><pre>Sample output</pre>' +
        '<div class="cc-grid"><table><tbody><tr><td>Sample</td></tr></tbody></table></div></section>' +
        '<section data-workspace><button id="nested">Sample control</button></section>';
      get("dock").innerHTML = '<section class="ws-dock"><div class="dock-split"></div></section>';
    });
    await page.evaluate(display => { CCTheme.create(document, display); }, state);
    await page.evaluate(({slug, display}) => CCLayouts.install(document, {route: {slug}, display,
      grid: document.querySelector(".work-results > .cc-grid"), signal: new AbortController().signal}),
    {slug, display: state});
    assert.equal(await page.locator("body").getAttribute("data-theme"), "light");
    assert.equal(await page.locator("body").getAttribute("data-density"), "touch");
    const split = page.locator(".layout-split");
    await split.waitFor();
    const dimensions = () => split.evaluate(box => ({
      width: box.clientWidth, details: box.querySelector("pre").offsetWidth,
      list: box.querySelector(".cc-grid").offsetWidth
    }));
    const wide = await dimensions();
    assert.equal(wide.details, slug === "inventory" ? Math.round((wide.width - 8) * 0.38) :
      wide.width - 8 - 360);
    const bar = page.getByRole("separator", {name: "Raw output width"});
    await bar.press("ArrowRight");
    assert.equal((await dimensions()).details, wide.details - 8);
    await bar.press("ArrowLeft");
    assert.deepEqual(await dimensions(), wide);
    assert.equal(await page.locator(".ws-dock").evaluate(node => node.offsetHeight),
      slug === "inventory" ? 180 : 660);
    assert.equal(await page.evaluate(() => presses), 0);
    assert.equal(await page.locator("#navigation a").first().evaluate(node => node.offsetHeight), 44);
    assert.equal(await page.locator("#nested").evaluate(node => node.offsetHeight), 44);
    if (slug === "packets") {
      const ratio = await page.evaluate(() => {
        const host = document.createElement("div");
        document.getElementById("document").append(host);
        CCTreeSplit.mount(host, {documentId: "sample", revision: 1, recordId: "row",
          paths: [], byteSpans: [], bytes: new Uint8Array()});
        const box = host.querySelector(".ws-split");
        return parseFloat(box.style.getPropertyValue("--fields-width")) / (box.clientWidth - 8);
      });
      assert.ok(Math.abs(ratio - 0.55) < 0.001);
    }
    await page.setViewportSize({width: 720, height: 450});
    const rows = page.getByRole("tab", {name: "Rows"});
    await rows.press("ArrowRight");
    assert.equal(await page.locator(".layout-split pre").isVisible(), true);
    assert.equal(await page.locator(".cc-grid").isVisible(), false);
    await rows.tap();
    assert.equal(await page.locator(".cc-grid").isVisible(), true);
    await page.locator("#drawer").press("Enter");
    const active = () => page.evaluate(() => document.activeElement.textContent);
    assert.equal(await active(), "First");
    await page.keyboard.press("Escape");
    assert.equal(await active(), "Navigation");
    const toggle = page.getByRole("button", {name: "Gamepad", exact: true});
    await toggle.press("Enter");
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => {
      pad.buttons[13].pressed = true;
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
    })));
    assert.equal(await active(), "Rows");
    await toggle.press("Enter");
    await page.setViewportSize({width: 360, height: 450});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);
    assert.ok(await page.locator("#stop-all").isVisible());
    await page.setViewportSize({width: 1440, height: 900});
    await bar.waitFor({state: "visible"});
    assert.deepEqual(await dimensions(), wide);
    assert.deepEqual(await page.evaluate(() => calls), []);
    assert.deepEqual(errors, []);
    await page.close();
  }
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  await page.route("**/*", route => route.abort());
  await page.setContent(shell("inventory", null).replace(/\r/g, ""));
  await page.evaluate(() => CCLayouts.install(document, {route: {slug: "inventory"}, display: null,
    signal: new AbortController().signal}));
  await page.getByText("Saved layout unavailable. Reopen to retry.").waitFor();
  assert.equal(await page.locator("body").getAttribute("data-theme"), null);
  await page.close();
});
