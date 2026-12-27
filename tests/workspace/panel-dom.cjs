"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright-core");

async function fixture(t, setup) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking"]});
  t.after(() => browser.close());
  const kit = file => path.resolve(__dirname, "../../src/ui/web/workspace/kit", file);
  return (name, run, {mobile = false, fitted = false, width = 360, height = 800, realClock = false} = {}) => t.test(name, async t => {
    const page = await browser.newPage({hasTouch: true, isMobile: mobile, viewport: {width, height}});
    t.after(() => page.close());
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(4000);
    await page.route("https://fixture.invalid/", route => route.fulfill({contentType: "text/html", body: ""}));
    await page.goto("https://fixture.invalid/");
    const meta = fitted ? '<meta name="viewport" content="width=device-width,initial-scale=1">' : "";
    await page.setContent(meta + '<main id="workspace" style="display:block;margin:4px;--ws-row-height:var(--row);--ws-font-data:Consolas,monospace"></main>');
    for (const file of ["table.css", "frame.css"]) await page.addStyleTag({path: kit(file)});
    for (const file of ["tickets.js", "panel.js", "table.js", "routes.js"]) await page.addScriptTag({path: kit(file)});
    if (!realClock) {
      await page.clock.install({time: 100000});
      await page.clock.pauseAt(101000);
    }
    await page.evaluate(() => {
      window.host = document.querySelector("main");
      window.sent = [];
      window.field = (name, type, shown = {}) => ({name, of: {type, shown}});
      window.record = (...fields) => ({type: "record", fields});
      window.offer = (id, fixed = {}, label = id) => ({$offer: id, label, fixed, grade: ""});
      window.command = (id, request = [], result = {type: "string"}, load = "press") =>
        ({id, family: id, load, request, result});
      window.mount = (commands, parts, absent = []) => {
        const desc = {name: "sample", title: "Sample", commands, absent};
        const items = commands.map(({id}) => ({id, label: id, confirmation: id.startsWith("act") ? "required" : "none",
          dangerClass: id.startsWith("act") ? ["WRITES", "ERASES"] : id === "stop" ? ["STOP"] : ["READ"]}));
        window.description = {registryRevision: 1, panels: [desc]};
        window.context = {revision: 1, registry: {commands: items}, requests: {},
          send(id, request) {
            sent.push({id, request});
            return window.respond?.(id, request) || {state: "done", result: "Saved"};
          },
          onOutcome(take, stamp) {
            window.stamp = stamp;
            window.answer = (id, outcome, request = {}) => take({command: id, outcome, stamp: stamp(id, request)});
            window.show = (result, extra = {}) => answer("read", {state: "done", result, ...extra});
            return () => {};
          }
        };
        if (parts) CCPanel.arrange("sample", "sample", {parts});
        window.panel = CCPanel.mounter(description, "sample", "sample")(host, context);
      };
    });
    await page.evaluate(setup);
    await run(page);
    assert.deepEqual(errors, []);
  });
}

module.exports = fixture;
