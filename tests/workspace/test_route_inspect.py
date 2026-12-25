"""Exercise the registered local reader through Flask and the offline browser shell."""

import base64
import json
import os
import subprocess
from unittest.mock import patch

import pytest

from src.ui.web.offline_metadata_api import MAX_INSPECTION_BYTES
from tests.test_inspect_workspace import PCAP, PCAPNG, SIGMF
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/offline"
COMMAND = "offline.inspect"


@pytest.fixture
def workspace():
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)


def encode(data):
    return base64.b64encode(data).decode("ascii")


def event(client, data):
    _, boot, catalog = bootstrap(client, PAGE)
    page = next(module for module in catalog["modules"] if module["slug"] == "offline")
    assert "pages/analyze/offline/inspect.js" in page["extensions"]
    registry = client.get(COMMANDS).json
    command = next(item for item in registry["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and COMMAND not in registry["disabled"]
    return dict(id=COMMAND, registryRevision=registry["revision"], documentId=boot["documentId"],
                revision=boot["revision"], request=dict(selection=1, data=encode(data)))


def test_live_reader_returns_only_shared_fields(workspace):
    client, headers = workspace
    for data, expected in [(PCAP, "PCAP 2.4"), (PCAPNG, "PCAPNG 1.0"),
                           (SIGMF.ljust(MAX_INSPECTION_BYTES), "SigMF 1.2.6")]:
        body = event(client, data)
        with patch("subprocess.Popen", side_effect=AssertionError):
            reply = client.post(INVOKE, json=body, headers=headers)
        assert reply.status_code == 200 and reply.cache_control.no_store
        result = reply.json["result"]
        assert result["summary"]["Format"] == expected
        assert result["size"] == len(data) and result["selection"] == 1
        for value in ("private-sample", "invalid.example", "51.123", "123456789", encode(data)):
            assert value not in reply.get_data(as_text=True)


def test_access_and_document_checks_precede_parsing(workspace):
    client, headers = workspace
    body = event(client, SIGMF)
    with patch("src.ui.web.workspace.handlers.route_inspect.inspect_capture") as reader:
        assert client.application.test_client().post(INVOKE, json=body).status_code == 401
        assert client.post(INVOKE, json=body).status_code == 403
        stale = dict(body, revision=body["revision"] + 1)
        assert client.post(INVOKE, json=stale, headers=headers).status_code == 409
        for options in [dict(headers=headers | {"Forwarded": "for=192.0.2.1"}),
                        dict(headers=headers, environ_overrides={"REMOTE_ADDR": "192.0.2.1"})]:
            reply = client.post(INVOKE, json=body, **options)
            assert reply.status_code == 403 and "result" not in reply.json
            assert b"private-sample" not in reply.data
        for data in ["https://invalid.example/private-sample", "C:/private-sample", "",
                     encode(b"x" * (MAX_INSPECTION_BYTES + 1))]:
            body["request"]["data"] = data
            reply = client.post(INVOKE, json=body, headers=headers)
            assert reply.status_code == 400 and b"private-sample" not in reply.data
        reader.assert_not_called()


def test_invalid_content_has_a_reason_without_local_details(workspace):
    client, headers = workspace
    for data in [PCAP[:-1], PCAPNG[:-1], SIGMF[:-1], b"private-sample" * 5]:
        reply = client.post(INVOKE, json=event(client, data), headers=headers)
        result = reply.json["result"]
        assert set(result) == {"kind", "selection", "status", "message"}
        assert result["status"] in ("invalid", "unsupported") and result["message"]
        assert b"private-sample" not in reply.data


@pytest.mark.skipif(not os.getenv("INSPECT_PROOF"), reason="Set INSPECT_PROOF to a PNG path")
def test_keyboard_inspection_in_shell(workspace):
    client, _ = workspace
    samples = [encode(data) for data in (PCAP, PCAPNG, SIGMF, PCAP[:-1])]
    env = dict(os.environ, INSPECT_FILES=json.dumps(samples))
    with subprocess.Popen(["node", "-e", BROWSER], text=True, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as driver:
        for line in lines_of(driver):
            call = json.loads(line)
            path = call["path"]
            assert path in (PAGE, INVOKE, COMMANDS) or path.startswith("/work/assets/")
            if path == INVOKE:
                assert json.loads(call["data"])["id"] == COMMAND
                assert "private-name" not in call["data"]
            reply = client.open(**call)
            answer = dict(status=reply.status_code, contentType=reply.content_type, body=encode(reply.data))
            driver.stdin.write(json.dumps(answer) + "\n")
            driver.stdin.flush()
        assert driver.wait(timeout=10) == 0


BROWSER = r"""
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const samples = JSON.parse(process.env.INSPECT_FILES).map(data => Buffer.from(data, "base64"));
const input = require("node:readline").createInterface({input: process.stdin});
const waiting = [];
input.on("line", line => waiting.shift()(JSON.parse(line)));

async function exercise(page) {
  const replies = [], errors = [];
  let remote = false;
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin, pathname: path} = new URL(req.url());
    if (origin !== "http://localhost" || !(path.startsWith("/work/assets/") ||
        ["/work/analyze/offline", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      ["content-type", "x-csrf-token", "x-workspace-document"].includes(name)));
    if (remote) headers.forwarded = "for=192.0.2.1";
    const answer = await new Promise(resolve => {
      waiting.push(resolve);
      console.log(JSON.stringify({path, method: req.method(), data: req.postData(), headers}));
    });
    answer.body = Buffer.from(answer.body, "base64");
    if (path === "/api/work/invoke") replies.push({status: answer.status, body: answer.body.toString()});
    await route.fulfill(answer);
  });
  let selection;
  page.on("filechooser", picker => picker.setFiles(selection));
  await page.goto("http://localhost/work/analyze/offline");
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Capture inspection"})
  });
  const choose = panel.getByRole("button", {name: "Choose capture"});
  const inspect = panel.getByRole("button", {name: "Inspect capture"});
  const status = panel.getByRole("status");
  await status.filter({hasText: "Choose a capture to begin"}).waitFor();
  const privateValues = /private-name|private-sample|invalid\.example|51\.123|123456789/;

  async function check(index, extension, expected, code = 200) {
    const count = replies.length;
    const buffer = samples[index];
    selection = {name: "private-name." + extension, buffer, mimeType: "application/octet-stream"};
    await choose.press("Enter");
    await status.filter({hasText: "Ready to inspect"}).waitFor();
    assert.equal(await panel.locator("dd").count(), 0);
    await page.keyboard.press("Tab");
    assert.ok(await inspect.evaluate(button => document.activeElement === button));
    await page.keyboard.press("Enter");
    await status.filter({hasText: expected}).waitFor();
    assert.equal(replies.length, count + 1);
    const {body, status: http} = replies.at(-1);
    assert.equal(http, code);
    assert.doesNotMatch(body, privateValues);
    assert.ok(!body.includes(buffer.toString("base64")));
    assert.doesNotMatch(await page.locator("#document").textContent(), privateValues);
    const values = await panel.locator("dd").allTextContents();
    if (JSON.parse(body).result?.status === "summarized") {
      assert.ok(values.includes(buffer.length + " bytes"));
      assert.ok(values.includes(JSON.parse(body).result.summary.Format));
    } else assert.deepEqual(values, []);
    return values;
  }

  assert.ok((await check(0, "pcap", "Structure checked")).includes("PCAP 2.4"));
  assert.ok((await check(1, "pcapng", "Structure checked")).includes("PCAPNG 1.0"));
  await page.screenshot({path: process.env.INSPECT_PROOF});
  const meta = await check(2, "sigmf-meta", "Structure checked");
  assert.ok(meta.includes("48000") && meta.includes("ci16_le") && meta.includes("Unknown"));
  await check(3, "cap", "truncated");
  remote = true;
  await check(0, "pcap", "Inspection unavailable", 403);
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    await exercise(await browser.newPage({offline: true, serviceWorkers: "block",
      viewport: {width: 1360, height: 900}}));
  } finally {
    await browser.close();
  }
})().then(() => process.exit(0), error => {console.error(error); process.exit(1);});
"""
