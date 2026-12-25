"""Exercise the installed command and optionally drive Chrome through the same Flask client."""

import base64
import json
import os
import subprocess
from unittest.mock import patch

import pytest

from tests.test_remote_id_workspace import BASIC, PACK, REPORT
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/offline"
COMMAND = "offline.remoteId"


@pytest.fixture
def workspace():
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)


def event(client, sample, shared=False):
    _, boot, catalog = bootstrap(client, PAGE)
    owner = next(item for item in catalog["modules"] if item["slug"] == "offline")
    assert "pages/analyze/offline/remote-id.js" in owner["extensions"]
    snapshot = client.get(COMMANDS).json
    command = next(item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert command["dangerClass"] == ["READ"] and COMMAND not in snapshot["disabled"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=dict(sample=sample, shared=shared))


def test_raw_and_reported_fields_in_separate_replies(workspace):
    client, headers = workspace
    raw = event(client, PACK.hex())
    first = client.post(INVOKE, headers=headers, json=raw)
    assert first.status_code == 200 and first.cache_control.no_store
    fields = first.json["result"]["summary"]
    assert fields["Source"] == "Decoded from raw bytes"
    assert fields["Message type"] == "Basic ID, Location/Vector, System, Operator ID"
    assert fields["Basic ID"] == "DEMO-47" and fields["Operator ID"] == "PILOT-03"
    assert fields["Drone position"] == "1.25, -2.5" and fields["Operator position"] == "3.5, -4.75"
    assert fields["Horizontal speed (m/s)"] == 10.5
    second = client.post(INVOKE, headers=headers, json=event(client, REPORT))
    reported = second.json["result"]["summary"]
    assert reported["Source"] == "Reported by sensor" and reported["Basic ID"] == "SENSOR-91"
    assert reported["Operator ID"] == "OP-41" and reported["Operator position"] == "-8.25, 9.25"
    assert reported["Horizontal speed (m/s)"] == 0
    assert reported["Aircraft information"] == fields["Aircraft information"] == "Self-reported and unverified"
    assert b"DEMO-47" not in second.data


def test_missing_location_and_bad_fragments(workspace):
    client, headers = workspace
    single = client.post(INVOKE, headers=headers, json=event(client, BASIC.hex()))
    assert single.json["result"]["summary"]["Drone position"] == "Unknown"
    for fragment in (PACK.hex()[:-2], "1ff", "not hex"):
        response = client.post(INVOKE, headers=headers, json=event(client, fragment))
        result = response.json["result"]
        assert result["status"] == "invalid" and "summary" not in result


def test_shared_pack_never_reaches_the_shell_as_private_fields(workspace):
    client, headers = workspace
    response = client.post(INVOKE, headers=headers, json=event(client, PACK.hex(), shared=True))
    fields = response.json["result"]["summary"]
    for name in ("Basic ID", "Drone position", "Operator ID", "Operator position"):
        assert fields[name] == "Masked"
    assert fields["Horizontal speed (m/s)"] == 10.5
    assert all(value not in response.get_data(as_text=True) for value in (
        PACK.hex(), "DEMO-47", "PILOT-03", "1.25", "-2.5", "3.5", "-4.75"))


def test_only_current_local_authenticated_requests(workspace):
    client, headers = workspace
    raw = event(client, PACK.hex())
    assert client.application.test_client().post(INVOKE, json=raw).status_code == 401
    assert client.post(INVOKE, json=raw).status_code == 403
    forwarded = headers | {"Forwarded": "for=192.0.2.1"}
    assert client.post(INVOKE, json=raw, headers=forwarded).status_code == 403
    stale = dict(raw, revision=raw["revision"] + 1)
    assert client.post(INVOKE, json=stale, headers=headers).status_code == 409
    huge = dict(raw, request=dict(sample="0" * 4097, shared=True))
    assert client.post(INVOKE, json=huge, headers=headers).status_code == 400


@pytest.mark.skipif(not os.getenv("REMOTE_ID_PROOF"), reason="Set REMOTE_ID_PROOF to a PNG path")
def test_keyboard_files_masks_and_refusal_in_shell(workspace):
    client, _ = workspace
    samples = dict(pack=PACK.hex(), report=REPORT, basic=BASIC.hex())
    with subprocess.Popen(["node", "-e", BROWSER], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, env={**os.environ, "SAMPLES": json.dumps(samples)}) as driver:
        for line in lines_of(driver):
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
            if path == INVOKE:
                assert json.loads(message["data"])["id"] == COMMAND
            response = client.open(**message)
            reply = dict(status=response.status_code, contentType=response.content_type,
                         body=base64.b64encode(response.data).decode("ascii"))
            driver.stdin.write(json.dumps(reply) + "\n")
            driver.stdin.flush()
        assert driver.wait(timeout=10) == 0


BROWSER = r"""
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const lines = require("node:readline").createInterface({input: process.stdin});
const samples = JSON.parse(process.env.SAMPLES);
const origin = "http://localhost";
const pending = [];
lines.on("line", line => pending.shift()(JSON.parse(line)));

async function exercise(page) {
  const posts = [];
  const errors = [];
  let forwarded = false;
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname: path} = new URL(req.url());
    if (host !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/analyze/offline", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const data = req.postData();
    if (forwarded) headers.forwarded = "for=192.0.2.1";
    const reply = await new Promise(resolve => {
      pending.push(resolve);
      console.log(JSON.stringify({path, headers, method: req.method(), data}));
    });
    reply.body = Buffer.from(reply.body, "base64");
    if (path === "/api/work/invoke") {
      assert.doesNotMatch(data, /synthetic\./);
      posts.push({status: reply.status, result: JSON.parse(reply.body).result});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/analyze/offline");
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Remote ID", exact: true})
  });
  const file = panel.getByLabel("Remote ID file");
  const reveal = panel.getByRole("checkbox", {name: "Show private details"});
  const decode = panel.getByRole("button", {name: "Decode Remote ID"});
  const select = async (suffix, buffer) => {
    await file.setInputFiles({name: "synthetic." + suffix, mimeType: "application/octet-stream", buffer});
    await panel.getByText("Ready to decode.").waitFor();
    await file.focus();
    await page.keyboard.press("Tab");
    assert.ok(await reveal.evaluate(el => el === document.activeElement));
  };
  const run = async (toggle, heading) => {
    const before = posts.length;
    if (toggle) await page.keyboard.press("Space");
    await page.keyboard.press("Tab");
    assert.ok(await decode.evaluate(el => el === document.activeElement));
    await page.keyboard.press("Enter");
    await panel.getByRole("status").filter({hasText: heading}).waitFor();
    assert.equal(posts.length, before + 1);
    return panel.innerText();
  };
  await select("bin", Buffer.from(samples.pack, "hex"));
  const decoded = await run(true, "Private details");
  for (const value of ["Decoded from raw bytes", "Self-reported", "DEMO-47", "1.25, -2.5",
      "10.5", "PILOT-03", "3.5, -4.75", "Location/Vector"]) assert.ok(decoded.includes(value));
  await page.screenshot({path: process.env.REMOTE_ID_PROOF});
  await select("json", Buffer.from(samples.report));
  const reported = await run(false, "Private details");
  assert.match(reported, /Reported by sensor/);
  assert.match(reported, /SENSOR-91/);
  assert.doesNotMatch(reported, /DEMO-47/);
  await reveal.focus();
  assert.match(await run(true, "Shared preview"), /Masked/);
  const hidden = /OP-41|SENSOR-91|02:00:|6\.5|7\.25|8\.25|9\.25/;
  assert.doesNotMatch(JSON.stringify(posts.at(-1)), hidden);
  assert.doesNotMatch(await page.locator("#document").textContent(), hidden);
  await select("hex", Buffer.from(samples.basic));
  assert.match(await run(false, "Shared preview"), /Unknown/);
  await select("bin", Buffer.from(samples.pack.slice(0, -2), "hex"));
  assert.doesNotMatch(await run(true, "Invalid sample"), /DEMO-47|Masked/);
  assert.equal(posts.at(-1).result.status, "invalid");
  forwarded = true;
  await select("json", Buffer.from(samples.report));
  assert.doesNotMatch(await run(true, "Decode unavailable"), /SENSOR-91|Masked/);
  assert.equal(posts.at(-1).status, 403);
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
})().then(() => process.exit(0), error => { console.error(error); process.exit(1); });
"""
