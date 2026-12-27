"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

const read = file => readFileSync(join(__dirname, "../../src/ui/web/workspace", file), "utf8");

module.exports = async function open(t, slug, width, seed) {
  assert.ok(process.env.CC_ISO_HOME);
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.settings_repairs"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "exit");
  t.after(async () => { app.stdin.end(); assert.equal((await closed)[0], 0); });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function request(item) {
    app.stdin.write(JSON.stringify(item) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Settings client stopped");
    return JSON.parse(line.value);
  }
  await request({seed});
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const page = await browser.newPage({offline: true, serviceWorkers: "block",
    viewport: {width, height: width === 390 ? 844 : 920}, hasTouch: width === 390});
  page.setDefaultTimeout(5000);
  const errors = [], posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => { errors.push(route.request().url()); return route.abort(); });
  await page.exposeFunction("settingsRequest", body => {
    if (body) posts.push(body);
    return request({method: body ? "POST" : "GET", body});
  });
  if (slug === "legacy") {
    await page.setContent('<div id="rail-tabs"></div>' + await request({template: true}));
    await page.addScriptTag({content: read("../static/views/settings.js")});
    await page.evaluate(() => {
      window.CCUpdatesTransport = {create: () => ({})};
      window.CCUpdatesCard = {create: () => ({start() {}, suspend() {}, resume() {}})};
      CCViews.settings({remoteAccess: () => () => {}, setDepth() {},
        getJSON: async url => url === "/api/devices?ports=live" ? [] : (await settingsRequest()).body,
        postJSON: async (url, body) => (await settingsRequest(body)).body})();
    });
    await page.locator("#set-save:enabled").waitFor();
  } else {
    const name = "pages/settings/" + slug;
    const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
      .replace("{{ frame | tojson }}", read("kit/frame.json"))
      .replace(/{% if boot %}[^]*?(?=<script id="frame-config")/, "")
      .replace(/{% if not boot %}.*?{% endif %}/, "");
    await page.setContent(html);
    for (const part of ["kit/frame", "kit/tokens", name]) await page.addStyleTag({content: read(part + ".css")});
    for (const part of ["kit/routes", "kit/frame", "kit/registry", "kit/window", name]) {
      await page.addScriptTag({content: read(part + ".js")});
    }
    await page.evaluate(async ({slug, manifest, routes}) => {
      const title = slug === "access" ? "Access" : "Preferences";
      const initial = {documentId: "sample", revision: 1, page: title, breadcrumb: "Settings / " + title,
        session: "Sample session", connected: false};
      const frame = WorkspaceFrame.mount(document, {initial});
      document.querySelector(".stage").textContent = "Settings";
      const router = WorkspaceRoutes.createRouter(routes);
      const module = window["CC" + title];
      const view = await router.mountPage(slug, module, document.getElementById("document"), {
        ...initial, router, registry: module.createRegistry(manifest), csrf: "sample",
        host: "webview", role: "operator", capabilities: {madeHere: true, localOnly: true},
        storage: {getItem: () => null, setItem() {}}, stopAll: frame.requestStop,
        async fetch(url, init) {
          if (url === "/api/settings") {
            const {body, status} = await settingsRequest(init.body && JSON.parse(init.body));
            return Response.json(body, {status});
          }
          return Response.json({
            "/api/devices?ports=live": [], "/api/gate-status": {state: "unconfigured", vault: "absent"},
            "/api/gate/drives": {drives: []}, "/api/gate/duress": null,
            "/api/remote-access": {username: "sample", source: "saved", local_only: true}
          }[url]);
        }
      });
      await view.ready;
    }, {slug, manifest: JSON.parse(read(name + ".json")), routes: JSON.parse(read("kit/routes.json"))});
  }
  assert.deepEqual(errors, []);
  return {page, posts, errors, disk: () => request({disk: true}), read: async () => (await request({method: "GET"})).body};
};
