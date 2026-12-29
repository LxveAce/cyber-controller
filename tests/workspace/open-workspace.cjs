"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

async function openWorkspace(t, host, role, {previews = false, touch = false} = {}) {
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
from src.ui.web import gate_api
from src.ui.web.workspace.kit.frame import render_shell
from tests.workspace.test_wire_drive_live import opened

def preview(*, boot, **options):
    # Measure the workspace preview where the app would redirect to the old interface.
    slug = boot["route"]["slug"]
    if boot["legacyPages"].get(slug):
        boot = {**boot, "legacyPages": {k: v for k, v in boot["legacyPages"].items() if k != slug}}
    return render_shell(boot=boot, **options)

# On Windows platform.node() can start a subprocess, which the offline fixture forbids.
with patch("platform.node", return_value="offline"), opened(Path.home() / "recordings") as (client, _, field, ingestor):
    field._services["alert_watch"] = DriveWatch(field.hub, field.load_settings, Path.home() / "alerts")
    if sys.argv[1] == "fallback":
        from src.ui.web.server_lifecycle import FallbackClose
        client.application.extensions["cc_fallback_close"] = FallbackClose()
    else:
        client.application.extensions["cc_workspace_host"] = sys.argv[1]
    locked = patch("src.ui.web.gate_api.state", return_value={**gate_api.state(), "locked": True})
    render = patch("src.ui.web.workspace.kit.frame.render_shell", preview)
    with (locked if sys.argv[2] == "viewer" else nullcontext(),
          render if sys.argv[3] == "true" else nullcontext()):
        for line in sys.stdin:
            options = json.loads(line)
            classic = options["path"].startswith("/reform")
            with (patch.object(field.device_manager, "scan_ports", return_value=[]) if classic else nullcontext(),
                  patch("src.core.safety.needs_first_run_disclaimer", return_value=False) if classic else nullcontext(),
                  client.open(**options) as reply):
                print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                      body=reply.get_data(as_text=True))))
`, host, role, String(previews)], {windowsHide: true, stdio: ["pipe", "pipe", "inherit"],
    env: {...process.env, CC_WEB_USER: "admin", CC_WEB_PASS: "offline-test-only"}});
  const done = once(app, "close");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.deepEqual(await done, [0, null]);
  });
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({baseURL: origin, serviceWorkers: "block", hasTouch: touch});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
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
