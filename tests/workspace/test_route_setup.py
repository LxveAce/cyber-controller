"""Exercise the installed Protection extension with an offline host runtime."""

import hashlib
import json
import os
import subprocess
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from unittest.mock import patch

import pytest

from src.core import suicide_setup
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/protection"
COMMAND = "protection.prepareReview"
FORK = dict(chip="esp32", flash_size="4MB", variant="fork")
GUARDIAN = dict(chip="esp32s3", flash_size="8MB", variant="guardian")


@pytest.fixture
def desktop(tmp_path):
    layout = tmp_path / "layout.csv"
    layout.write_bytes(b"synthetic public layout")
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError) as port,
          patch("src.core.device_manager.DeviceManager.send_bytes") as write,
          patch("src.core.device_manager.DeviceManager.send_text") as send,
          patch.object(suicide_setup, "build", side_effect=AssertionError) as provision,
          patch.object(suicide_setup, "partitions_csv", return_value=layout),
          patch.object(suicide_setup, "dms_runtime_status", return_value=(True, "ready")),
          ExitStack() as stack):
        # Keep the isolated app's first-launch sign-in message out of test reports.
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        stack.enter_context(patch("src.core.install.config_dir", return_value=tmp_path))
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)
        for operation in (write, send, provision, port):
            operation.assert_not_called()


def event(client, target=FORK, page=PAGE):
    _, boot, catalog = bootstrap(client, page)
    panel = next(m for m in catalog["modules"] if m["slug"] == "protection")
    assert "pages/devices/protection/setup.js" in panel["extensions"]
    registry = client.get(COMMANDS).json
    item = next(c for c in registry["commands"] if c["id"] == COMMAND)
    assert item["dangerClass"] == ["ADMIN", "WRITES"]
    assert item["roles"] == ["operator"] and item["confirmation"] == "required"
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=registry["revision"], request=target)


def approval(client, headers, data):
    response = client.post(INVOKE, headers=headers, json=data)
    assert response.status_code == 428, response.json
    text = response.json["consequences"]
    assert "irreversible" in text and "compatible" in text and "No board" in text
    return headers | {"X-Workspace-Decision": response.json["decision"],
                      "X-Workspace-Confirm": "true"}


def test_review_cancel_changed_and_replayed_decisions(desktop, tmp_path):
    client, headers = desktop
    data = event(client)
    approval(client, headers, data)
    assert not (tmp_path / "protection").exists()
    approved = approval(client, headers, data)
    other = dict(data, request=GUARDIAN)
    assert client.post(INVOKE, headers=approved, json=other).status_code == 403
    assert client.post(INVOKE, headers=approved, json=data).status_code == 403
    approved = approval(client, headers, data)
    (tmp_path / "layout.csv").write_bytes(b"changed")
    assert client.post(INVOKE, headers=approved, json=data).status_code == 403
    assert not (tmp_path / "protection").exists()
    receipts = []
    for draft in (data, other):
        approved = approval(client, headers, draft)
        response = client.post(INVOKE, headers=approved, json=draft)
        assert response.status_code == 200 and response.cache_control.no_store
        receipt = response.json["result"]
        saved = tmp_path / "protection" / (receipt["bundleRef"] + ".json")
        assert receipt["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
        assert draft["request"].items() <= json.loads(saved.read_bytes()).items()
        assert client.post(INVOKE, headers=approved, json=draft).status_code == 403
        receipts.append(receipt)
    assert receipts[0]["sha256"] != receipts[1]["sha256"]
    assert len(list((tmp_path / "protection").iterdir())) == 2


def test_only_current_local_operator(desktop, tmp_path):
    client, headers = desktop
    wrong = event(client, page="/work/devices/firmware")
    assert client.post(INVOKE, headers=headers, json=wrong).status_code == 403
    data = event(client)
    steps = dict(data, id="protection.steps", request={})
    choices = client.post(INVOKE, headers=headers, json=steps).json["result"]
    assert "esp32s3" in choices["chips"] and "guardian" in choices["variants"]
    assert "8MB" in choices["sizes"]
    assert client.application.test_client().post(INVOKE, json=data).status_code == 401
    assert client.post(INVOKE, json=data).status_code == 403
    stale = dict(data, revision=data["revision"] + 1)
    assert client.post(INVOKE, headers=headers, json=stale).status_code == 409
    for extra in ({"Forwarded": "for=192.0.2.1"}, {"X-Forwarded-Host": "example.invalid"}):
        assert client.post(INVOKE, headers=headers | extra, json=data).status_code == 403
    remote = {"REMOTE_ADDR": "192.0.2.1"}
    for command in (steps, data):
        refused = client.post(INVOKE, headers=headers, json=command, environ_overrides=remote)
        assert refused.status_code == 403
    client.application.extensions["cc_field"].local_only = False
    assert client.post(INVOKE, headers=headers, json=data).status_code == 403
    suicide_setup.dms_runtime_status.assert_not_called()
    assert not (tmp_path / "protection").exists()


def test_runtime_refusal_and_untrusted_fields_stay_private(desktop, tmp_path, caplog):
    client, headers = desktop
    data = event(client)
    marker = "synthetic-private-value"
    field = client.application.extensions["cc_field"]
    audit = field.audit
    recorded = []

    def record(*args, **kwargs):
        recorded.append((args, kwargs))
        return audit(*args, **kwargs)

    field.audit = record
    approved = approval(client, headers, data)
    suicide_setup.dms_runtime_status.return_value = False, "runtime detail " + marker
    response = client.post(INVOKE, headers=approved, json=data)
    assert response.status_code == 503 and "runtime" in response.json["error"]
    assert marker not in response.text
    for key in ("chip", "password", "path", "bundleRef", "armed"):
        invalid = dict(data, request=FORK | {key: marker})
        refused = client.post(INVOKE, headers=headers, json=invalid)
        assert refused.status_code in (400, 409)
        assert marker not in refused.text
    assert recorded and marker not in str(recorded) and marker not in caplog.text
    assert not (tmp_path / "protection").exists()


@pytest.mark.skipif(not os.getenv("SETUP_PROOF"), reason="Set SETUP_PROOF for offline Chrome")
def test_keyboard_in_shell(desktop, tmp_path):
    client, _ = desktop
    statuses = []
    descriptions = []
    with subprocess.Popen(["node", "-e", BROWSER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as browser:
        for line in lines_of(browser):
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {
                PAGE, "/work/devices/firmware", COMMANDS, INVOKE, "/api/work/describe?page=firmware"}
            setup = path == INVOKE
            if setup:
                data = json.loads(message["data"])
                if data["id"] == "firmware.boardFit":
                    assert data["request"]["source"] == "catalogue"
                    setup = False
                elif data["id"] == "protection.steps":
                    assert data["request"] == {}
                    setup = False
                else:
                    assert data["id"] == COMMAND
            response = client.open(**message)
            if path == "/api/work/describe?page=firmware":
                descriptions.append(response.status_code)
            if setup:
                statuses.append(response.status_code)
                if len(statuses) <= 3:
                    assert not (tmp_path / "protection").exists()
                if response.status_code == 200:
                    result = response.json["result"]
                    saved = tmp_path / "protection" / (result["bundleRef"] + ".json")
                    assert result["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
            reply = dict(status=response.status_code, contentType=response.content_type,
                         body=response.get_data(as_text=True))
            browser.stdin.write(json.dumps(reply) + "\n")
            browser.stdin.flush()
        assert browser.wait(timeout=15) == 0
    assert statuses == [428, 400, 428, 200, 428, 200]
    assert descriptions == [200]


BROWSER = r"""
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const queue = [];
const saved = [];
const errors = [];
require("node:readline").createInterface({input: process.stdin}).on("line", line =>
  queue.shift()(JSON.parse(line)));

async function exercise(browser) {
  const page = await browser.newPage({offline: true, serviceWorkers: "block",
    viewport: {width: 1360, height: 860}});
  const origin = "http://localhost";
  page.setDefaultTimeout(10000);
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname + url.search;
    const describe = req.method() === "GET" && path === "/api/work/describe?page=firmware";
    if (url.origin !== origin || !(describe || path.startsWith("/work/assets/") ||
        ["/work/devices/firmware", "/work/devices/protection", "/api/work/commands",
         "/api/work/invoke"].includes(path))) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      name.startsWith("x-workspace-") || ["content-type", "x-csrf-token"].includes(name)));
    const response = await new Promise(resolve => {
      queue.push(resolve);
      console.log(JSON.stringify({method: req.method(), path, headers, data: req.postData()}));
    });
    if (path === "/api/work/invoke" && response.status === 200 &&
        JSON.parse(req.postData()).id === "protection.prepareReview")
      saved.push(JSON.parse(response.body).result);
    await route.fulfill(response);
  });
  await page.goto(origin + "/work/devices/firmware");
  await page.getByRole("link", {name: "Protection", exact: true}).press("Enter");
  const panel = page.getByRole("region", {name: "Local protection setup"});
  const field = name => panel.getByRole("combobox", {name});
  const prepare = panel.getByRole("button", {name: "Prepare review bundle · ADMIN + WRITES"});
  await field("Chip").getByRole("option", {name: "ESP32C3"}).waitFor({state: "attached"});
  assert.doesNotMatch(await page.locator("#document").innerText(), /Access denied/);
  const dialog = page.getByRole("dialog").filter({hasText: "Prepare review bundle"});
  const review = async () => {
    await prepare.press("Enter");
    const cancel = dialog.getByRole("button", {name: "Cancel"});
    await cancel.waitFor();
    assert.ok(await cancel.evaluate(el => el === document.activeElement));
    assert.match(await dialog.innerText(), /irreversible/);
  };
  await review();
  await page.keyboard.press("Escape");
  await panel.getByText(/No bundle created/).waitFor();
  await field("Layout").selectOption("guardian");
  await prepare.press("Space");
  await page.locator("#command-announcement").filter({hasText: /Guardian needs/}).waitFor();
  await field("Chip").selectOption("esp32s3");
  await field("Flash size").selectOption("8MB");
  for (const chip of ["ESP32S3", "ESP32C3"]) {
    await field("Chip").selectOption(chip.toLowerCase());
    await review();
    assert.ok((await dialog.innerText()).includes(chip));
    await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
    await panel.getByText(/Review saved locally/).waitFor();
    const text = await panel.innerText();
    assert.ok(text.includes(saved.at(-1).sha256) && text.includes(saved.at(-1).bundleRef));
  }
  assert.notEqual(saved[0].sha256, saved[1].sha256);
  assert.deepEqual(errors, []);
  await page.screenshot({path: process.env.SETUP_PROOF});
}

(async () => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try { await exercise(browser); }
  finally { await browser.close(); }
})().then(() => process.exit(0), error => {console.error(error); process.exit(1);});
"""
