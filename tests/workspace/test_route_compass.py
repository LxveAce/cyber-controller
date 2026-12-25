"""The Trails pane and browser both use the installed workspace dispatcher."""

import base64
import json
import os
import subprocess
from unittest.mock import patch

import pytest

from tests.test_compass_workspace import EAST, NORTH
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/map"
TRAILS = PAGE + "?pane=trails"
REVIEW = "trails.reviewBeacon"
RESET = "trails.resetBeacon"


@pytest.fixture
def workspace():
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        yield sign_in(app)


def event(client, action, recording, path=TRAILS):
    _, boot, catalog = bootstrap(client, path)
    pane = next(m for m in catalog["modules"] if m["slug"] == "trails")
    assert "pages/analyze/trails/compass.js" in pane["extensions"]
    commands = client.get(COMMANDS).json
    command = next(c for c in commands["commands"] if c["id"] == action)
    assert command["dangerClass"] == ["READ"]
    return dict(id=action, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=commands["revision"], request={"recording": recording})


@pytest.mark.parametrize(("text", "degrees", "count"), [(EAST, 90, 6), (NORTH, 0, 3)])
def test_review_and_return_to_recording(workspace, text, degrees, count):
    client, headers = workspace
    data = event(client, REVIEW, text)
    first = client.post(INVOKE, headers=headers, json=data)
    assert first.status_code == 200 and first.cache_control.no_store
    result = first.json["result"]
    assert result["peak"]["bearing_deg"] == pytest.approx(degrees)
    assert len(result["segments"][0]) == count
    back = client.post(INVOKE, headers=headers, json=dict(data, id=RESET))
    assert back.json["result"] == {"count": count, "duration_s": 34 if count == 6 else 15}
    assert text not in str(back.json)


@pytest.mark.parametrize("action", [REVIEW, RESET])
def test_only_current_local_trails_panel(workspace, action):
    client, headers = workspace
    other = event(client, action, EAST, PAGE)
    assert client.post(INVOKE, json=other, headers=headers).status_code == 403
    data = event(client, action, EAST)
    assert client.application.test_client().post(INVOKE, json=data).status_code == 401
    assert client.post(INVOKE, json=data).status_code == 403
    forwarded = headers | {"Forwarded": "for=192.0.2.1"}
    assert client.post(INVOKE, json=data, headers=forwarded).status_code == 403
    expired = dict(data, revision=data["revision"] + 1)
    assert client.post(INVOKE, json=expired, headers=headers).status_code == 409
    bad = dict(data, request={"recording": "not a recording"})
    rejected = client.post(INVOKE, json=bad, headers=headers)
    assert rejected.status_code == 400 and b"not a recording" not in rejected.data


def test_suppression_in_route(workspace):
    client, headers = workspace
    data = event(client, REVIEW, NORTH + "\n21,-40,0,0,15\n22,-42,,,")
    result = client.post(INVOKE, headers=headers, json=data).json["result"]
    assert result["peak"] is result["walked_m"] is None
    assert result["stale"] == result["unplaced"] == 1


@pytest.mark.skipif(not os.getenv("COMPASS_PROOF"), reason="Set COMPASS_PROOF for Chrome proof")
def test_keyboard_ownership_reset_and_estimates_in_shell(workspace):
    client, _ = workspace
    env = dict(os.environ, COURSES=json.dumps([EAST, NORTH]))
    with subprocess.Popen(["node", "-e", BROWSER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, env=env) as browser:
        for line in lines_of(browser):
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {TRAILS, INVOKE, COMMANDS}
            if path == INVOKE:
                assert json.loads(message["data"])["id"] in {REVIEW, RESET}
            response = client.open(**message)
            reply = dict(status=response.status_code, contentType=response.content_type,
                         body=base64.b64encode(response.data).decode("ascii"))
            browser.stdin.write(json.dumps(reply) + "\n")
            browser.stdin.flush()
        assert browser.wait(timeout=15) == 0


BROWSER = r"""
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const [east, north] = JSON.parse(process.env.COURSES);
const origin = "http://localhost";
const trail = "/work/analyze/map?pane=trails";
const replies = [];
const posts = [];
const errors = [];
let refuse = false;
require("node:readline").createInterface({input: process.stdin}).on("line", line => {
  replies.shift()(JSON.parse(line));
});

async function relay(route) {
  const request = route.request(), url = new URL(request.url());
  const path = url.pathname + (url.pathname === "/work/analyze/map" ? url.search : "");
  if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
      [trail, "/api/work/commands", "/api/work/invoke"].includes(path))) return route.abort();
  const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
    ["content-type", "x-workspace-document", "x-csrf-token"].includes(name)));
  const data = request.postData();
  if (refuse && path === "/api/work/invoke") headers.forwarded = "for=192.0.2.1";
  const response = await new Promise(resolve => {
    replies.push(resolve);
    console.log(JSON.stringify({path, headers, method: request.method(), data}));
  });
  response.body = Buffer.from(response.body, "base64");
  if (path === "/api/work/invoke") {
    posts.push({...JSON.parse(data), status: response.status, result: JSON.parse(response.body).result});
  }
  await route.fulfill(response);
}

async function open(context) {
  const page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(10000);
  await page.goto(origin + trail);
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Test beacon trail", exact: true})
  });
  const recording = panel.getByRole("textbox", {name: "Test beacon recording"});
  const summary = panel.getByRole("region", {name: "Trail summary"});
  const focus = locator => locator.evaluate(el => document.activeElement === el);
  const status = text => panel.getByRole("status").filter({hasText: text}).waitFor();
  await recording.waitFor();
  async function review(text, expected = "Offline review") {
    await recording.fill(text);
    await page.keyboard.press("Tab");
    assert.ok(await focus(panel.getByRole("button", {name: "Review trail"})));
    await page.keyboard.press("Enter");
    await status(expected);
    if (expected !== "Offline review") {
      assert.ok(await focus(recording));
      assert.equal(await recording.inputValue(), text);
      assert.equal(await panel.locator("svg").count(), 0);
      return;
    }
    assert.ok(await focus(summary));
    assert.equal(posts.at(-1).id, "trails.reviewBeacon");
    assert.equal(posts.at(-1).request.recording, text);
    return summary.innerText();
  }
  async function reset(text, message) {
    await page.keyboard.press("Shift+Tab");
    assert.ok(await focus(panel.getByRole("button", {name: "Reset trail"})));
    await page.keyboard.press("Space");
    await status(message);
    assert.equal(posts.at(-1).id, "trails.resetBeacon");
    assert.equal(posts.at(-1).request.recording, text);
    assert.ok(await focus(recording));
    assert.equal(await recording.inputValue(), text);
    assert.equal(await panel.locator("svg").count(), 0);
  }
  return {page, panel, summary, review, reset};
}

async function exercise(browser) {
  const context = await browser.newContext({offline: true, serviceWorkers: "block",
    viewport: {width: 1440, height: 900}, reducedMotion: "reduce"});
  await context.route("**/*", relay);
  const first = await open(context);
  const text = await first.review(east);
  for (const word of ["6 of 6", "57.6 m", "High confidence", "90° true", "22.2 m",
    "-38 dBm", "0.000200", "2.2 m"]) assert.ok(text.includes(word), text);
  assert.equal(await first.summary.locator("svg polyline").count(), 1);
  assert.equal(await first.summary.locator("svg circle").count(), 7);
  assert.match(await first.summary.getAttribute("aria-describedby"), /^beacon-trail-details$/);
  await first.page.screenshot({path: process.env.COMPASS_PROOF});
  const second = await open(context);
  const before = posts.length;
  await second.review(east, "Another view owns");
  assert.equal(posts.length, before);
  assert.equal(await first.summary.innerText(), text);
  await first.reset(east, "6 samples over 34 s");
  await second.review(east);
  refuse = true;
  await second.reset(east, "Recording summary unavailable");
  assert.equal(posts.at(-1).status, 403);
  await first.review(east, "Review unavailable");
  assert.equal(posts.at(-1).status, 403);
  refuse = false;
  await second.review(east);
  await second.page.close();

  await first.page.evaluate(() => {document.body.dataset.theme = "light";});
  await first.page.setViewportSize({width: 720, height: 450});
  const other = await first.review(north);
  assert.match(other, /Moderate confidence/);
  assert.match(other, /0° true · 33.4 m/);
  assert.ok(await first.panel.evaluate(el => el.scrollWidth <= el.clientWidth));
  await first.reset(north, "3 samples over 15 s");
  await first.page.emulateMedia({forcedColors: "active"});
  const partial = north + "\n21,-40,0,0,15\n22,-42,,,\n23,-51,0.0002,0,23";
  const missing = await first.review(partial);
  assert.match(missing, /1 stale · 1 unplaced/);
  assert.doesNotMatch(missing, /°|confidence|dBm/);
  assert.equal(await first.summary.locator("svg polyline").count(), 2);
  await first.reset(partial, "6 samples over 23 s");
  const absent = await first.review("0,-42,,,\n5,-40,,,");
  assert.match(absent, /No usable positions/);
  assert.equal(await first.summary.locator("svg").count(), 0);
  await first.reset("0,-42,,,\n5,-40,,,", "2 samples over 5 s");
  await first.review("1,-50,91,0,1", "Review unavailable");
  assert.equal(posts.at(-1).status, 400);
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try { await exercise(browser); }
  finally { await browser.close(); }
})().then(() => process.exit(0), error => {console.error(error); process.exit(1);});
"""
