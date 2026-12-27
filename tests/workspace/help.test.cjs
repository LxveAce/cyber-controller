"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const help = require("../../src/ui/web/workspace/pages/settings/help.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/help.json");
const shared = require("../../src/ui/web/workspace/kit/registry.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");

test("Help uses the Settings route, the shared guide and one command per action", () => {
  const settings = routes.stages.find(stage => stage.id === "settings");
  assert.equal(settings.pages.find(page => page.slug === manifest.slug).label, "Help");
  const registry = help.createRegistry(manifest, shared);
  assert.equal(registry.commands.filter(item => item.id === "help.guide").length, 1);
  const local = { context: "document", role: "operator", capabilities: { local: true } };
  for (const host of ["browser", "webview", "qtwebengine"]) {
    const state = { ...local, host };
    for (const item of registry.commands) {
      assert.equal(registry.reason(item.id, state), null);
      assert.ok(registry.reason(item.id, { ...state, role: "guest" }));
      assert.ok(registry.reason(item.id, { ...state, host: "unknown" }));
      assert.equal(registry.reason(item.id, { ...state, role: "viewer" }), null);
      assert.equal(registry.reason(item.id, { ...state, capabilities: {} }), null);
    }
  }
  assert.ok(!registry.commands.some(item => item.id === "help.report"));
});

test("The comparison needs a complete table in the right guide section", () => {
  const table = "| Topic | Status |\n| --- | --- |\n| Sample | <b>Local</b> |";
  const heading = "## Recon beside Nmap\n";
  assert.deepEqual(help.comparison(heading + table + "\n## Next\n" + table).rows,
    [["Topic", "Status"], ["Sample", "<b>Local</b>"]]);
  for (const malformed of [table, heading, heading + table + "\n| Short |", heading + "| One |"]) {
    assert.equal(help.comparison(malformed), null);
  }
});

function shell() {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "kit/contract", "pages/settings/help"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "kit/tokens", "kit/contract", "pages/settings/help"];
  const html = read("shell.html")
    .replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => styles.map(p => "<style>" + read(p + ".css") + "</style>").join("") +
      scripts.map(p => "<script>" + read(p + ".js") + "</script>").join("") +
      "<script>window.sample = " + JSON.stringify({ manifest, shared, routes }) + "</script></body>");
  return { html, fixtures: {}, async mount() {
    const initial = { documentId: "sample", revision: 1, page: "Help", breadcrumb: "Settings / Help",
      session: "Sample session", connected: false };
    window.stops = [];
    const frame = WorkspaceFrame.mount(document, { initial, async fetch(url) {
      stops.push(url);
      return Response.json({ error: "Offline sample" }, { status: 503 });
    } });
    document.querySelector(".stage").textContent = "Settings";
    window.calls = [];
    window.docs = {
      guide: "Sample workspace guide\n\nSelect a device in Inventory. Open Library to read a saved recording.",
      terms: "Sample terms <img src=x>",
      howto: "Sample how-to",
      recon: "Sample guide\n## Recon beside Nmap\nExamples\n| Topic | Status |\n| --- | --- |\n| A | Offline |\nEnd"
    };
    const options = {
      ...initial, registry: CCHelp.createRegistry(sample.manifest, sample.shared),
      role: "operator", host: "webview", capabilities: { local: true }, csrf: "sample",
      stopAll: frame.requestStop,
      async fetch(url, init) {
        calls.push([url, init.method, init.headers?.["X-CSRF-Token"], init.body]);
        if (init.redirect !== "error" || init.mode !== "same-origin") throw Error();
        if (url === "/api/version") return Response.json({ version: "1.2.3" });
        const text = docs[url.slice("/api/help/".length)];
        return typeof text === "string" ? new Response(text) : text;
      },
    };
    const router = WorkspaceRoutes.createRouter(sample.routes);
    window.view = await router.mountPage("help", CCHelp, document.getElementById("document"), options);
  } };
}

async function bounds(page) {
  const overflow = await page.evaluate(() => {
    const nodes = document.querySelectorAll("html, main, #document, .ws-help, .ws-help *");
    return [...nodes].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
      .map(el => el.className || el.tagName);
  });
  assert.deepEqual(overflow, []);
  const stop = page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all");
  assert.ok(await stop.evaluate(el => {
    const r = el.getBoundingClientRect();
    return r.width && r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight;
  }));
}

test("Offline shell, keyboard and responsive layout", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const png = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, shell(), async page => {
    const root = page.locator(".ws-help");
    const button = name => root.getByRole("button", { name, exact: true });
    const status = root.getByRole("status");
    const article = root.getByRole("article");
    const press = key => page.keyboard.press(key);
    const focus = item => item.evaluate(el => el === document.activeElement && el.matches(":focus-visible"));
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    const header = page.getByRole("banner");
    const toolbar = header.getByRole("toolbar", { name: "Document and devices" });
    await header.getByRole("button", { name: "Reconnect", exact: true }).focus();
    await press("Tab");
    assert.ok(await focus(header.getByRole("link", { name: "Existing pages", exact: true })));
    await press("Tab");
    assert.ok(await focus(toolbar.getByRole("button", { name: "STOP ALL", exact: true })));
    await button("Workspace guide").focus();
    await press("Enter");
    await article.getByText(/Sample workspace guide/).waitFor();
    await press("Escape");
    assert.ok(await focus(button("Workspace guide")));
    await press("Tab");
    await press("Space");
    await article.getByText("Sample how-to").waitFor();
    await button("Recon guide").click();
    await article.getByText(/Sample guide/).waitFor();
    await button("Recon parity table").click();
    await article.getByRole("cell", { name: "Offline" }).waitFor();
    await button("Terms of service and use").click();
    await article.getByText(/<img src=x>/).waitFor();
    assert.equal(await article.locator("img").count(), 0);
    await button("User Guide").click();
    const tabs = article.getByRole("tab");
    assert.equal(await tabs.count(), 9);
    await tabs.first().focus();
    await press("End");
    assert.ok(await focus(tabs.last()));
    await press("ArrowRight");
    assert.equal(await tabs.first().getAttribute("aria-selected"), "true");
    await button("Keyboard shortcuts").click();
    assert.match(await article.innerText(), /Ctrl\+Shift\+F12/);
    await bounds(page);
    const proof = await page.screenshot();
    await button("Offline credits").click();
    assert.match(await article.innerText(), /Pallets/);
    await button("About Cyber Controller").click();
    await article.getByText(/1\.2\.3/).waitFor();
    assert.match(await article.innerText(), /MIT License/);
    assert.deepEqual(await article.getByRole("link").allTextContents(), ["GitHub", "Releases", "Report a bug"]);
    await button("Launch mode").click();
    assert.match(await article.innerText(), /Desktop/);
    await article.getByRole("combobox").selectOption("server");
    assert.match(await article.innerText(), /--ui web --no-browser/);
    await article.getByRole("combobox").selectOption("terminal");
    assert.match(await article.innerText(), /--ui terminal/);
    await button("Workspace layout").click();
    await article.getByRole("table", { name: "Workspace regions" }).waitFor();
    assert.doesNotMatch(await article.innerText(), /Recording|Synthetic|Sample/);
    await bounds(page);

    await page.evaluate(() => view.update({ documentId: "sample", revision: 2, role: "viewer" }));
    await page.evaluate(() => {
      docs.terms = new Promise(resolve => { window.finish = resolve; });
      docs.howto = new Response("private", { status: 403 });
      docs.recon = new Response("bad type", { headers: { "Content-Type": "text/html" } });
    });
    await button("Terms of service and use").click();
    await status.filter({ hasText: /Loading/ }).waitFor();
    await button("How-to").click();
    await status.filter({ hasText: /denied/i }).waitFor();
    await page.evaluate(() => finish(new Response("stale text")));
    assert.doesNotMatch(await root.innerText(), /stale text|private/);
    await button("Recon guide").click();
    await status.filter({ hasText: /unavailable/ }).waitFor();
    await page.evaluate(() => {
      docs.recon = "x".repeat(500);
      view.update({ documentId: "sample", revision: 3, theme: "light", density: "touch" });
    });
    await page.setViewportSize({ width: 512, height: 400 });
    for (const topic of ["Recon guide", "Keyboard shortcuts", "User Guide", "Launch mode", "Workspace layout"]) {
      await button(topic).click();
      await bounds(page);
    }
    await page.evaluate(() => view.destroy());
    assert.equal(await root.count(), 0);
    return proof;
  });
  if (process.env.HELP_PROOF) fs.writeFileSync(process.env.HELP_PROOF, png, { flag: "wx" });
});
