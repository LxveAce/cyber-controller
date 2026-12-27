"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");

const removed = new Set(`
terminal.send window.send window.setup window.backup
host.pick host.pickFolder host.pickSave host.show
health.files health.drive health.decoders health.spectrum
health.receiver health.updates health.os health.hardware
health.home health.dismiss health.recovery inventory.board
startup.accept appearance.preferences equipment.touch drive-inputs.drive
drive-inputs.map mesh.manage notifications.focus notifications.preview
notifications.upload notifications.removeSound broadcast.intent receivers.samples
receivers.check receivers.measure receivers.stop firmware-files.external
firmware-jobs.flash firmware-jobs.copy firmware-jobs.history firmware-jobs.browse
remote.open remote.devices remote.terminal remote.read
remote.stop remote.write remote.erase remote.transmit
remote.lab remote.illegal access.remote library.logs
library.trails library.imports library.files library.previous
library.next updates.suppress updates.quiet context.add
context.copy context.bytes protection.ordinary protection.setup
`.trim().split(/\s+/));

const pages = [
  "devices/inventory", "devices/inventory?pane=health", "devices/inventory?pane=terminal",
  "devices/firmware?pane=jobs", "devices/firmware?pane=files", "devices/mesh",
  "devices/protection", "devices/receivers", "devices/remote", "capture/drive?pane=inputs",
  "capture/library", "operate/broadcast", "operate/console", "settings/access",
  "settings/appearance", "settings/notifications", "settings/preferences",
  "settings/preferences?pane=equipment", "settings/updates"
];

async function openWorkspace(t, host, role) {
  assert.ok(process.env.CC_ISO_HOME, "Requires an isolated home");
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-c", `
import json, sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch
from src.core.alerts.drive_watch import DriveWatch
from tests.workspace.test_wire_drive_live import opened

with opened(Path.home() / "recordings") as (client, _, field, ingestor):
    field._services["alert_watch"] = DriveWatch(field.hub, field.load_settings, Path.home() / "alerts")
    client.application.extensions["cc_workspace_host"] = sys.argv[1]
    locked = patch("src.ui.web.gate_api.state", return_value={"locked": True})
    with locked if sys.argv[2] == "viewer" else nullcontext():
        for line in sys.stdin:
            with client.open(**json.loads(line)) as reply:
                print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                      body=reply.get_data(as_text=True))))
`, host, role], {windowsHide: true, stdio: ["pipe", "pipe", "inherit"],
    env: {...process.env, CC_WEB_USER: "admin", CC_WEB_PASS: "offline-test-only"}});
  const done = once(app, "close");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.deepEqual(await done, [0, null]);
  });
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({baseURL: origin, serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") errors.push([message.location().url, message.text()]);
  });
  const assets = new Map();
  let commands;
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === "/api/work/status") return route.fulfill({json: require("./workspace-route.cjs").status()});
    if (url.pathname === "/static/vendor/socket.io.min.js") {
      return route.fulfill({contentType: "application/javascript", body: ""});
    }
    if (assets.has(req.url())) return route.fulfill(assets.get(req.url()));
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      key === "content-type" || key === "x-csrf-token" || key.startsWith("x-workspace-")));
    app.stdin.write(JSON.stringify({path: url.pathname + url.search, method: req.method(),
      headers, data: req.postData()}) + "\n");
    const reply = JSON.parse((await replies.next()).value);
    if (reply.status >= 400 && url.pathname === "/api/work/invoke") {
      errors.push([req.postDataJSON().id, reply.status, JSON.parse(reply.body).reason]);
    }
    if (url.pathname === "/api/work/commands") commands = JSON.parse(reply.body);
    if (url.pathname.startsWith("/work/assets/")) assets.set(req.url(), reply);
    return route.fulfill(reply);
  });
  return {page, errors, snapshot: () => commands};
}

module.exports = {openWorkspace};

if (require.main === module) {
  test("retired commands have no script references or descriptors", () => {
    const root = path.resolve(__dirname, "../../src/ui/web/workspace");
    assert.equal(removed.size, 64);
    const found = [];
    for (const file of fs.readdirSync(root, {recursive: true})) {
      if (!/\.(?:js|json|py)$/.test(file)) continue;
      const source = fs.readFileSync(path.join(root, file), "utf8");
      // Several live commands share the old broadcast handler name.
      const text = file.endsWith(".json") ? JSON.stringify(JSON.parse(source),
        (key, value) => key === "handler" && value === "broadcast.intent" ? undefined : value) : source;
      for (const [, id] of text.matchAll(/["'`]([\w.-]+)["'`]/g)) {
        if (removed.has(id)) found.push([file, id]);
      }
    }
    assert.deepEqual(found, []);
    const items = require("./declared_items.json").commands;
    assert.equal(items.length, 456);
    assert.deepEqual(items.filter(item => removed.has(item.id)), []);
  });

  for (const host of ["browser", "webview", "qtwebengine"]) for (const role of ["operator", "viewer"]) {
    if (host === "qtwebengine" && role === "viewer") continue;
    test(`workspace pages open for ${role} in ${host}`, async t => {
      const {page, errors, snapshot} = await openWorkspace(t, host, role);
      const failures = [];
      let grey;
      for (const name of host === "qtwebengine" ? pages.slice(0, 1) : pages) {
        const response = await page.goto("/work/" + name);
        if (response.status() !== 200 || !await page.locator("#workspace-config").count()) {
          failures.push([name, response.status(), page.url(), errors.splice(0)]);
          continue;
        }
        await page.waitForFunction(() => typeof window.workspace?.invoke === "function" || !document.querySelector("#workspace-config") ||
          document.querySelector("#command-announcement")?.textContent.includes("Workspace unavailable."));
        if (!await page.evaluate(() => typeof window.workspace?.invoke === "function")) {
          failures.push([name, page.url(), errors.splice(0)]);
          continue;
        }
        const boot = await page.locator("#workspace-config").evaluate(node => JSON.parse(node.textContent)[0]);
        await page.waitForLoadState("networkidle");
        assert.deepEqual([boot.host, boot.role], [host, role]);
        assert.equal(boot.route.slug, name.split("/")[1].split("?")[0]);
        if (name === "settings/preferences?pane=equipment") {
          assert.equal(await page.getByRole("link", {name: "Open display preferences"}).count(), 1);
        }
        if (role === "operator" && name === "devices/inventory") {
          grey = Object.values(snapshot().disabled).filter(reason => reason.includes("No installed handler")).length;
          t.diagnostic(`${host} has ${grey} unbound entries`);
        }
        if (name === "capture/drive?pane=inputs") {
          // The shell may replace the sources view with live panels after mounting it.
          const message = await page.evaluate(({boot, snapshot}) => {
            const root = document.createElement("div");
            snapshot.commands = snapshot.commands.filter(item => item.id !== "drive-inputs.drive");
            const view = CCDriveInputs.mount(root, {...boot, registry: snapshot});
            const message = root.textContent;
            view.destroy();
            return message;
          }, {boot, snapshot: snapshot()});
          assert.match(message, /Open Drive to check recording sources/);
          assert.doesNotMatch(message, /access denied|synthetic fixture/i);
        }
        const text = await page.locator("#document > :not(.work-results)").allInnerTexts();
        const content = text.join(" ").trim();
        if (errors.length || !content || /Access denied|could not open its view|extension failed|synthetic fixture/i.test(content)) {
          failures.push([name, errors.splice(0), content.slice(0, 200)]);
        }
      }
      assert.deepEqual(failures, []);
      if (role === "operator") assert.equal(grey, host === "browser" ? 164 : 174);
    });
  }
}
