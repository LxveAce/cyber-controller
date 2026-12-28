"""Offline Recon replay through the installed Evidence commands."""

import base64
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.alerts import evidence_log
from src.core.alerts.classify import Verdict
from src.core.alerts.drive_watch import DriveWatch
from src.core.alerts.recon import Plan, ReconMode
from tests.survey_rig import Context, Feed, considered
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/evidence"
NOW = 1_800_000_000


def replay(engine, first, end):
    survey = engine._survey
    with (patch.object(evidence_log.shutil, "disk_usage") as space,
          patch.object(evidence_log, "append_private_lines") as write):
        for number in range(first, end + 1):
            space.return_value.free = 0 if number == 10 else 100_000_000
            write.side_effect = OSError if number == 11 else None
            kind, grade = ("camera", "high") if number % 2 else ("tile", "medium")
            hit = Verdict(kind, "private-label", grade, "private-evidence", "private-vendor")
            engine._consider(survey, considered(number, [hit], NOW - 120 + number * 2,
                                                {"lat": 3.25, "lon": 4.125}, "private-name"))


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_ALERTS_DIR", str(tmp_path))
    with (patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError),
          patch("src.core.alerts.recon.time.time", lambda: NOW),
          patch("src.ui.web.workspace.handlers.route_history.time",
                SimpleNamespace(time=lambda: NOW)),
          factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        ctx = Context(monkeypatch)
        ctx.settings["alerts"].update(recon_categories=["camera", "tile"], recon_alert_min="medium")
        ctx.services["boards"] = Feed("private-board")
        engine = ReconMode(ctx)
        engine.start(Plan(boards=("private-board",)))
        engine._survey.lost = engine._survey.unread = 1
        for index in range(2944):
            engine._consider(engine._survey, considered(10_000 + index, heard_at=NOW - 600))
        replay(engine, 1, 57)
        drive = DriveWatch(ctx.hub, lambda: {}, tmp_path)
        drive._history.add(ctx.alerts[0])
        drive.dismiss(ctx.alerts[0].id)
        before = drive.feed()
        field = app.extensions["cc_field"]
        field._services.update(recon=engine, alert_watch=drive)
        client, headers = sign_in(app)
        yield client, headers, engine
        assert drive.feed() == before
        engine.close()
        ctx.close()


def command(client, name="refresh", **data):
    _, boot, catalog = bootstrap(client, PAGE)
    module = next(m for m in catalog["modules"] if m["slug"] == "evidence")
    assert "pages/analyze/evidence/history.js" in module["extensions"]
    assert {"dock", "evidence"} <= {m["slug"] for m in catalog["modules"]}
    snapshot = client.get(COMMANDS).json
    return dict(id="reconHistory." + name, request=data, documentId=boot["documentId"],
                revision=boot["revision"], registryRevision=snapshot["revision"])


def test_retirement_recording_and_paging(desktop):
    client, headers, engine = desktop
    event = command(client)

    def read(name, **data):
        response = client.post(INVOKE, headers=headers,
                               json=dict(event, id="reconHistory." + name, request=data))
        assert response.status_code == 200 and response.cache_control.no_store
        assert b"private-" not in response.data
        return response.json["result"]

    first = read("refresh")
    assert first["active"] == first["flagged_active"] == 28
    assert first["flagged"] == first["alerts"] == 57
    assert first["retained"] == 50 and first["history_dropped"] == 7
    assert first["dropped"] == first["log_errors"] == first["low_space"] == 1
    assert first["logged"] == 55 and len(first["errors"]) == 2
    assert first["rows"][0]["category"] == "Camera"
    page = first
    numbers = []
    while True:
        numbers.extend(row["number"] for row in page["rows"])
        if page["page"] == page["pages"]:
            break
        page = read("older", page=page["page"], record=first["revision"])
    assert numbers == list(range(57, 7, -1))
    back = read("newer", page=page["page"], record=first["revision"])
    assert back["rows"][-1]["number"] == 13
    replay(engine, 58, 59)
    latest = read("refresh")
    assert latest["history_dropped"] == 9 and latest["dropped"] == 3
    assert latest["revision"] != first["revision"]


def test_reviewed_export_only_the_retained_set(desktop):
    client, headers, engine = desktop
    event = command(client)
    view = client.post(INVOKE, headers=headers, json=event).json["result"]
    export = dict(event, id="reconHistory.export", request={"record": view["revision"]})

    def review():
        reply = client.post(INVOKE, headers=headers, json=export)
        assert reply.status_code == 428 and b"private-" not in reply.data
        assert "50" in reply.json["consequences"]
        return headers | {"X-Workspace-Decision": reply.json["decision"],
                          "X-Workspace-Confirm": "true"}

    approved = review()
    reply = client.post(INVOKE, headers=approved, json=export)
    assert reply.status_code == 200 and b"private-" not in reply.data
    result = reply.json["result"]["report"]
    assert result["history_dropped"] == 7
    assert [item["number"] for item in result["rows"]] == list(range(57, 7, -1))
    assert all(set(item) == {"number", "time_utc", "category", "confidence", "transport"}
               for item in result["rows"])
    assert client.post(INVOKE, headers=approved, json=export).status_code == 403
    expired = review()
    replay(engine, 58, 58)
    assert client.post(INVOKE, headers=expired, json=export).status_code == 409
    stale = dict(event, id="reconHistory.older", request={"page": 1, "record": view["revision"]})
    assert client.post(INVOKE, headers=headers, json=stale).status_code == 409


def test_access_bounds_empty_and_missing_source(desktop):
    client, headers, engine = desktop
    event = command(client)
    assert client.application.test_client().post(INVOKE, json=event).status_code == 401
    assert client.post(INVOKE, json=event).status_code == 403
    remote = headers | {"Forwarded": "for=192.0.2.1"}
    assert client.post(INVOKE, json=event, headers=remote).status_code == 403
    stale = dict(event, revision=event["revision"] + 1)
    assert client.post(INVOKE, json=stale, headers=headers).status_code == 409
    view = client.post(INVOKE, json=event, headers=headers).json["result"]
    for name, page in (("older", 10), ("newer", 1), ("older", 0)):
        bad = dict(event, id="reconHistory." + name,
                   request={"page": page, "record": view["revision"]})
        assert client.post(INVOKE, json=bad, headers=headers).status_code == 400
    field = client.application.extensions["cc_field"]
    field._services["recon"] = ReconMode(engine._ctx)
    empty = client.post(INVOKE, json=event, headers=headers).json["result"]
    assert empty["rows"] == [] and empty["retained"] == 0
    export = dict(event, id="reconHistory.export", request={"record": empty["revision"]})
    assert client.post(INVOKE, json=export, headers=headers).status_code == 409
    field._services["recon"] = None
    assert client.post(INVOKE, json=event, headers=headers).status_code == 503


@pytest.mark.skipif(not os.getenv("HISTORY_PROOF"), reason="Headless workspace proof is opt-in")
def test_keyboard_download_and_refusals_in_shell(desktop):
    client, _, engine = desktop
    with subprocess.Popen(["node", "-e", BROWSER], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True, encoding="utf-8") as driver:
        for line in lines_of(driver):
            event = json.loads(line)
            if event == {"replay": True}:
                replay(engine, 58, 59)
                reply = {"ready": True}
            else:
                path = event["path"]
                assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
                if path == INVOKE:
                    assert json.loads(event["data"])["id"].startswith("reconHistory.")
                response = client.open(**event)
                if path == INVOKE:
                    assert b"private-" not in response.data
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=base64.b64encode(response.data).decode("ascii"))
            driver.stdin.write(json.dumps(reply) + "\n")
            driver.stdin.flush()
        assert driver.wait(timeout=10) == 0


BROWSER = r"""
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const queue = [];
const origin = "http://localhost";
const path = "/work/analyze/evidence";
const invoke = "/api/work/invoke";
const lines = require("node:readline").createInterface({input: process.stdin});
lines.on("line", value => queue.shift()(JSON.parse(value)));
function flask(request) {
  return new Promise(resolve => {
    queue.push(resolve);
    console.log(JSON.stringify(request));
  });
}

async function exercise(page) {
  let forwarded = false;
  const posts = [], errors = [], downloads = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("download", download => downloads.push(download));
  page.setDefaultTimeout(10000);
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, "/api/work/commands", invoke].includes(url.pathname))) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["content-type", "x-csrf-token", "x-workspace-document", "x-workspace-confirm",
        "x-workspace-decision", "x-workspace-refresh"].includes(key)));
    if (forwarded) headers.forwarded = "for=192.0.2.1";
    const data = request.postData();
    const reply = await flask({path: url.pathname, headers, method: request.method(), data});
    reply.body = Buffer.from(reply.body, "base64");
    if (url.pathname === invoke) posts.push({...JSON.parse(data), status: reply.status});
    await route.fulfill(reply);
  });
  await page.goto(origin + path);
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Recon alert history", exact: true})
  });
  const status = panel.getByRole("status");
  const button = name => panel.getByRole("button", {name});
  const refresh = button("Refresh history");
  const newer = button("Newer alerts");
  const older = button("Older alerts");
  const save = button("Export redacted JSON");
  const visible = text => panel.getByText(text, {exact: false}).first().waitFor();
  async function check(id, code, text) {
    await status.filter({hasText: text}).waitFor();
    assert.equal(posts.at(-1).id, "reconHistory." + id);
    assert.equal(posts.at(-1).status, code);
  }
  async function read(total) {
    await check("refresh", 200, "Page 1 of 10");
    await visible("50 retained of " + total + " alerts");
    await visible("Alerts retired from history · " + (total - 50));
    await visible("#" + total + " · Camera");
    assert.ok(await newer.isDisabled());
    assert.equal(await page.locator("body").getAttribute("data-component"), "mounted");
    assert.ok(await page.locator("#dock").isVisible());
    assert.doesNotMatch(await panel.innerText(), /private-/);
  }
  async function review() {
    await save.press("Enter");
    const dialog = page.locator("dialog[open]").filter({hasText: "SHARES"});
    await dialog.waitFor();
    assert.equal(posts.at(-1).status, 428);
    assert.match(await dialog.innerText(), /all 50 retained/);
    assert.ok(await dialog.getByText("Cancel").evaluate(el => document.activeElement === el));
    return dialog.getByRole("button", {name: "Confirm", exact: true});
  }
  async function download(total) {
    const confirm = await review();
    const next = page.waitForEvent("download");
    await confirm.press("Enter");
    const file = await next;
    assert.equal(file.suggestedFilename(), "recon-history.json");
    const stream = await file.createReadStream();
    let text = "";
    for await (const chunk of stream) text += chunk;
    assert.doesNotMatch(text, /private-|receiver|address|evidence|sources/);
    const result = JSON.parse(text);
    assert.equal(result.history_dropped, total - 50);
    const expected = Array.from({length: 50}, (_, i) => total - i);
    assert.deepEqual(result.rows.map(row => row.number), expected);
    await check("export", 200, "download of 50 alerts");
  }

  await read(57);
  await visible("28 active in the last minute");
  for (const label of ["Device rows retired", "Write errors", "Skipped for low disk space"]) {
    const count = panel.locator("dl > div").filter({hasText: label}).locator("dd");
    assert.equal(await count.innerText(), "1");
  }
  await visible("dropped incoming observations");
  await refresh.focus();
  await page.keyboard.press("Tab");
  assert.ok(await older.evaluate(el => document.activeElement === el));
  await page.keyboard.press("Enter");
  await check("older", 200, "Page 2 of 10");
  await visible("#52 · Tile");
  await page.screenshot({path: process.env.HISTORY_PROOF});
  await page.keyboard.press("PageDown");
  await check("older", 200, "Page 3 of 10");
  await visible("#47 · Camera");
  await page.keyboard.press("PageUp");
  await check("newer", 200, "Page 2 of 10");
  await newer.press("Enter");
  await check("newer", 200, "Page 1 of 10");
  await review();
  await page.keyboard.press("Escape");
  await status.filter({hasText: "No download"}).waitFor();
  await download(57);
  const confirm = await review();
  await flask({replay: true});
  await confirm.press("Enter");
  await check("export", 409, "No download");
  await refresh.press("Enter");
  await read(59);
  await older.press("Enter");
  await check("older", 200, "Page 2 of 10");
  await visible("#54 · Tile");
  await download(59);
  assert.notEqual(posts.at(-1).request.record,
    posts.find(event => event.id === "reconHistory.export").request.record);
  forwarded = true;
  for (const [control, action] of [[newer, "newer"], [older, "older"], [save, "export"],
      [refresh, "refresh"]]) {
    await control.press("Enter");
    await check(action, 403, action === "export" ? "No download" : "History unavailable");
  }
  assert.equal(downloads.length, 2);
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
