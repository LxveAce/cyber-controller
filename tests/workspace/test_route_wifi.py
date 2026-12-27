"""Exercise Preferences through the signed-in workspace, with only desktop I/O replaced."""

import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.uploads import connectivity as net
from src.ui.web.workspace.kit import bindings, routes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/preferences"
STATUS = "preferences.wifiStatus"
SETUP = "preferences.wifiSetup"
CHECK = "preferences.wifiCheck"


class Desktop:
    networks = ("Library", "Guest room", "")
    index = 0

    def capture(self, argv, *, whole):
        assert whole == 5 and argv[:3] == ["netsh", "wlan", "show"]
        name = self.networks[self.index]
        if not name:
            return SimpleNamespace(code=1, stdout="")
        if argv[3:] == ["profiles"]:
            text = "All User Profile : Library\nAll User Profile : Workshop\n"
        else:
            assert argv[3:] == ["interfaces"]
            text = f"Name : Wireless\nState : connected\nSSID : {name}\n"
        return SimpleNamespace(code=0, stdout=text)

    def addresses(self):
        entry = SimpleNamespace(family=socket.AF_INET, address=f"192.0.2.{10 + self.index}")
        return {"Wireless": [entry]} if self.index < 2 else {}

    def open(self, uri):
        assert uri == "ms-settings:network-wifi"
        if self.index == 2:
            raise OSError
        self.index += 1


@contextmanager
def desktop(root):
    os_stub = Desktop()
    with (workspace(root) as (app, client, headers),
          patch.object(net, "sys", SimpleNamespace(platform="win32")),
          patch.object(net, "os", SimpleNamespace(startfile=os_stub.open)),
          patch.object(net, "shutil", SimpleNamespace(which=lambda name: name)),
          patch.object(net.tool_process, "capture", os_stub.capture),
          patch.object(net, "psutil", SimpleNamespace(
              net_if_addrs=os_stub.addresses,
              net_if_stats=lambda: {"Wireless": SimpleNamespace(isup=True)})),
          patch.object(net.wardrive_upload, "https_request") as send):
        app.extensions["cc_workspace_host"] = "webview"
        send.side_effect = lambda method, url, headers, body, timeout: (
            403 if url == net.DESTINATIONS["wdgwars"][1] else 204, "private response")
        yield client, headers, os_stub, send


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as (client, headers, os_stub, send):
        _, boot, _ = bootstrap(client, PAGE)
        assert boot["host"] == "webview" and "fixture" not in boot["capabilities"]
        doc = dict(documentId=boot["documentId"], revision=boot["revision"],
                   registryRevision=client.get(COMMANDS).json["revision"])

        def invoke(name, request=None, *, token=None, forwarded=False, csrf=True, **changes):
            extra = headers.copy() if csrf else {}
            if forwarded:
                extra["X-Forwarded-For"] = "192.0.2.99"
            if token:
                extra.update({"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"})
            event = dict(doc, id=name, request=request or {}) | changes
            return client.post(INVOKE, json=event, headers=extra)

        yield invoke, os_stub, send


def test_discovery_and_lazy_bind():
    catalog = bindings.catalogue(routes.ROOT)
    assert {STATUS, SETUP, CHECK} <= catalog.bind(None).keys()
    page = next(item for item in routes.discover() if item["slug"] == "preferences")
    assert any(path.endswith("/preferences/wifi.js") for path in page["extensions"])


def test_saved_new_and_unavailable_on_return(desk):
    invoke, _, send = desk
    first = invoke(STATUS).json["result"]["local"]
    assert first["network"] in first["saved"] and first["address"] == "192.0.2.10"
    assert invoke(SETUP).json["result"]["requested"]
    changed = invoke(STATUS).json["result"]["local"]
    assert changed["network"] == "Guest room" and changed["network"] not in changed["saved"]
    assert changed["address"] == "192.0.2.11"
    assert invoke(SETUP).json["result"]["requested"]
    offline = invoke(STATUS).json["result"]["local"]
    assert offline["host"] == "offline" and not offline["network"] and offline["saved"] is None
    assert not invoke(SETUP).json["result"]["requested"]
    send.assert_not_called()


@pytest.mark.parametrize("name", [STATUS, SETUP, CHECK])
def test_only_local_desktop_with_csrf_and_no_secret_fields(desk, name):
    invoke, os_stub, send = desk
    data = {"service": "wigle"} if name == CHECK else {}
    assert invoke(name, data, csrf=False).status_code == 403
    assert invoke(name, data, forwarded=True).status_code == 403
    refused = invoke(name, dict(data, password="ignored"))
    assert refused.status_code == 409 and "ignored" not in refused.get_data(as_text=True)
    assert os_stub.index == 0
    send.assert_not_called()


def test_destination_requires_fresh_review_bound_to_provider(desk):
    invoke, _, send = desk
    first, second = {"service": "wigle"}, {"service": "wdgwars"}
    assert invoke(CHECK, first, revision=-1).status_code == 409
    assert invoke(CHECK, {"service": "https://other.invalid"}).status_code == 400
    review = invoke(CHECK, first)
    assert review.status_code == 428 and "WiGLE" in review.json["consequences"]
    token = review.json["decision"]
    assert invoke(CHECK, second, token=token).status_code == 403
    assert invoke(CHECK, first, token=token).status_code == 403
    send.assert_not_called()


@pytest.mark.parametrize("index,service,state", [
    (0, "wigle", "reachable"), (1, "wdgwars", "rejected"), (2, "wardrift", "offline"),
])
def test_reviewed_service_outcomes(desk, index, service, state):
    invoke, os_stub, send = desk
    os_stub.index = index
    data = {"service": service}
    review = invoke(CHECK, data)
    send.assert_not_called()
    result = invoke(CHECK, data, token=review.json["decision"]).json["result"]
    assert result["state"] == state and result["service"] == service
    assert "private response" not in str(result)
    if index == 2:
        send.assert_not_called()
    else:
        send.assert_called_once_with("HEAD", net.DESTINATIONS[service][1], {}, None, 5)


def serve(root):
    with desktop(root) as (client, _, _, _):
        for line in sys.stdin:
            with client.open(**json.loads(line)) as response:
                print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                      body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    if sys.argv[1] == "serve":
        serve(root)
    else:
        subprocess.run(["node", "-", sys.argv[1]], check=True, text=True, encoding="utf-8", input=r"""
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

async function exercise() {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_route_wifi", "serve"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  try {
    const page = await browser.newPage({offline: true, serviceWorkers: "block",
      viewport: {width: 1440, height: 960}});
    page.setDefaultTimeout(10000);
    const errors = [], calls = [];
    page.on("pageerror", error => errors.push(error.message));
    let queue = Promise.resolve(), deny = false;
    // A socket long poll would hold the single Flask client while Wi-Fi waits for its reply.
    await require("./tests/workspace/workspace-route.cjs")(page, "http://localhost", route => {
      const request = route.request(), url = new URL(request.url());
      if (url.origin !== "http://localhost") {
        errors.push(url.origin);
        return route.abort();
      }
      const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
        key.startsWith("x-workspace-") || ["x-csrf-token", "content-type"].includes(key)));
      const item = {path: url.pathname + url.search, method: request.method(), data: request.postData(), headers};
      queue = queue.then(async () => {
        const event = item.path === "/api/work/invoke" && request.postDataJSON();
        if (deny && event && event.id.startsWith("preferences.wifi")) {
          headers["x-forwarded-for"] = "192.0.2.23";
          deny = false;
        }
        app.stdin.write(JSON.stringify(item) + "\n");
        const reply = JSON.parse((await replies.next()).value);
        if (event && event.id.startsWith("preferences.wifi")) {
          calls.push([event.id, reply.status]);
          assert.deepEqual(Object.keys(event.request), event.id.endsWith("Check") ? ["service"] : []);
        }
        await route.fulfill(reply);
      });
      return queue;
    });
    await page.goto("http://localhost/work/settings/preferences");
    const panel = page.getByRole("region", {name: "Home Wi-Fi", exact: true});
    const button = name => panel.getByRole("button", {name});
    const read = button("Refresh Wi-Fi"), open = button("Open Wi-Fi settings");
    const probe = button("Check destination"), choice = panel.getByLabel("Destination");
    const dialog = page.locator("dialog[open]");
    const seen = text => panel.getByText(text).waitFor();
    await panel.waitFor();
    assert.equal(await panel.locator("input,textarea").count(), 0);
    assert.deepEqual(calls, []);
    for (const control of [read, open, probe]) {
      deny = true;
      await control.press("Enter");
      await seen(/Cancelled or refused/);
      assert.equal(calls.at(-1)[1], 403);
    }
    await read.press("Enter");
    await seen("Wi-Fi address · 192.0.2.10");
    await seen("Saved networks · Library, Workshop");
    await seen("Wi-Fi · Library");

    async function handoff() {
      await open.press("Space");
      await seen(/Settings requested/);
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    }
    async function check(service, outcome) {
      await choice.selectOption(service);
      await probe.press("Enter");
      await dialog.getByText("SHARES", {exact: true}).waitFor();
      assert.equal(await dialog.getByRole("button", {name: "Cancel"}).evaluate(
        node => node === document.activeElement), true);
      await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
      await seen(outcome);
      assert.deepEqual(calls.slice(-2), [["preferences.wifiCheck", 428], ["preferences.wifiCheck", 200]]);
    }
    await check("wdgwars", /rejected.*HTTP 403/);
    await handoff();
    await seen("Wi-Fi · Guest room");
    await seen("Wi-Fi address · 192.0.2.11");
    await seen("Destination not checked.");
    await check("wigle", /WiGLE · Reachable.*204/);
    await probe.focus();
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path: process.argv[2]});
    await page.setViewportSize({width: 640, height: 800});
    await handoff();
    await seen("Local connection · Offline");
    await check("wardrift", /Offline.*skipped/);
    await open.press("Enter");
    await seen(/Could not open Wi-Fi settings/);
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
    assert.deepEqual(errors, []);
    console.log("Preferences shell passed: keyboard, refusals, setup returns, saved and new networks,",
      "reachable, rejected, offline and unavailable. Commands:", calls.length);
  } finally {
    app.stdin.end();
    await browser.close();
    assert.equal((await exit)[0], 0);
  }
}

exercise().catch(error => { console.error(error.message); process.exitCode = 1; });
""")
