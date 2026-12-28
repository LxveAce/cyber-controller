"""Scanner run reports in the signed-in shell with simulated boards."""

import json
import os
import subprocess
from contextlib import contextmanager

import pytest

from src.core.drive.store import SessionStore
from src.core.qmnode.run import ScannerRun
from tests.test_qm_run import Links, Ticket, real_registry
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_coverage import DESCRIBE, PAGE, desktop

COMMAND = "scanners.runStatus"
EAST, WEST = "aaaa00000001", "bbbb00000002"
DRIVE = "/work/capture/drive?run="
SURVEY = "/work/operate/survey"


@contextmanager
def running(tmp_path):
    with desktop() as desk:
        store = SessionStore(tmp_path)
        recording = store.create("live", "Offline sample")
        boards = real_registry(EAST, WEST)
        for key, name in ((EAST, "East"), (WEST, "West")):
            boards.save(key, name=name, ble=False, led=None)
        links = Links({(WEST, "PLAN"): Ticket("err", "country")})
        engine = ScannerRun(links, boards, None)
        desk.services.update(scanners=engine, node_registry=boards, drive_store=store)
        assert engine.start(recording.id, {"nodes": [EAST, WEST]})["ok"]
        sent = links.calls.copy()
        try:
            yield desk, recording.id
            assert links.calls == sent
        finally:
            engine.stop()


def change_report(desk):
    boards = desk.services["node_registry"]
    boards.save(EAST, name="North", ble=False, led=None)
    boards.set_plan_state(WEST, 1, "rejected:busy")


def test_read_without_opening_board_editor(tmp_path):
    with running(tmp_path) as (desk, owner):
        _, boot, _ = bootstrap(desk.client, PAGE)
        snapshot = desk.client.get(COMMANDS).json
        item, = (c for c in snapshot["commands"] if c["id"] == COMMAND)
        assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
        event = dict(id=COMMAND, registryRevision=snapshot["revision"], documentId=boot["documentId"],
                     revision=boot["revision"], request={})

        def post(**changes):
            return desk.client.post(INVOKE, headers=desk.headers, json=event | changes)

        state = desk.client.get("/api/scanners/state").json
        assert state["loaded"] and {n["id"] for n in state["nodes"]} == {EAST, WEST}
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert desk.client.post(INVOKE, json=event).status_code == 403
        assert post(revision=event["revision"] + 1).status_code == 409
        assert post(request={"action": "start"}).status_code == 409
        first = post().json["result"]
        assert first["run"] == desk.services["scanners"].status()
        assert first["run"]["session_id"] == owner
        assert first["run"]["nodes"][EAST]["plan_state"] == "accepted"
        assert first["run"]["nodes"][WEST]["plan_state"] == "rejected:country"
        change_report(desk)
        second = post().json["result"]
        assert second["run"]["nodes"][WEST]["plan_state"] == "rejected:busy"
        assert {"id": EAST, "name": "North"} in second["nodes"]
        desk.services["scanners"] = None
        assert post().status_code == 503
        assert desk.client.get(DRIVE + "missing").status_code == 404
        assert bootstrap(desk.client, DRIVE + owner)[1]["route"]["refs"]["run"] == owner
        bootstrap(desk.client, SURVEY)


@pytest.mark.skipif(not os.getenv("RUNS_HEADLESS"), reason="Requires Chrome and playwright-core")
def test_keyboard_in_scanner_shell(tmp_path):
    with subprocess.Popen(["node", "-e", BROWSER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as browser, running(tmp_path) as (desk, owner):
        posts = []
        for line in lines_of(browser):
            message = json.loads(line)
            if message == "change":
                change_report(desk)
                reply = {}
            else:
                path = message["path"]
                assert path in (PAGE, COMMANDS, DESCRIBE, INVOKE, DRIVE + owner, SURVEY) or path.startswith(
                    "/work/assets/")
                data = message["data"]
                command = json.loads(data)["id"] if path == INVOKE else None
                if command:
                    assert command in (COMMAND, "scanners.list", "scanners.hub")
                with desk.client.open(path, method=message["method"], headers=message["headers"],
                                      data=data) as response:
                    if command == COMMAND:
                        posts.append(response.status_code)
                    reply = dict(status=response.status_code, contentType=response.content_type,
                                 body=response.get_data(as_text=True))
            print(json.dumps(reply), file=browser.stdin, flush=True)
        assert browser.wait(timeout=20) == 0
        assert posts == [200, 200, 409]


BROWSER = r"""
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const input = require("node:readline").createInterface({input: process.stdin});
const lines = input[Symbol.asyncIterator]();
const origin = "https://workspace.invalid";
const path = "/work/devices/scanner-nodes";

// Windows pipe writes can block while Flask is sending a large asset back.
let queue = Promise.resolve();
function request(message) {
  queue = queue.then(async () => {
    process.stdout.write(JSON.stringify(message) + "\n");
    return JSON.parse((await lines.next()).value);
  });
  return queue;
}

async function check(browser) {
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  page.setDefaultTimeout(30000);
  const errors = [];
  const posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./tests/workspace/workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    assert.equal(url.origin, origin);
    const response = await request({path: url.pathname + url.search, method: req.method(),
                                    headers: req.headers(), data: req.postData()});
    if (req.method() === "POST") {
      if (["scanners.list", "scanners.hub"].includes(req.postDataJSON().id)) assert.equal(response.status, 200);
      else posts.push(response.status);
    }
    await route.fulfill(response);
  });
  await page.goto(origin + path);
  const runs = page.getByRole("tab", {name: "Runs", exact: true});
  const plan = page.getByRole("tab", {name: "Plan preview"});
  const report = page.getByRole("tabpanel", {name: "Runs"});
  const table = report.getByRole("table", {name: "Board responses"});
  const refresh = report.getByRole("button", {name: "Refresh status"});
  await runs.press("Home");
  assert.ok(await plan.evaluate(el => el.matches(":focus-visible")));
  const preview = page.getByRole("tabpanel", {name: "Plan preview"});
  assert.match(await preview.innerText(), /Nothing is sent/);
  assert.equal(await table.count(), 0);
  const edit = preview.getByRole("link", {name: "Edit in Survey"});
  assert.equal(await edit.getAttribute("href"), "/work/operate/survey");
  await plan.press("ArrowRight");
  assert.ok(await runs.evaluate(el => el.matches(":focus-visible")));
  assert.deepEqual(posts, []);
  await refresh.press("Enter");
  await table.getByText("Accepted", {exact: true}).waitFor();
  assert.match(await table.innerText(), /East[\s\S]+West[\s\S]+Rejected · country/);
  assert.match(await report.innerText(), /Running[\s\S]+active scan sends probe requests/);
  await runs.press("ArrowLeft");
  await plan.press("End");
  assert.deepEqual(posts, [200]);
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  const owner = report.getByRole("link", {name: /Open recording .* in Drive/});
  assert.ok(await owner.evaluate(el => el.matches(":focus-visible")));
  const href = await owner.getAttribute("href");
  assert.match(href, /^\/work\/capture\/drive\?run=[\w-]+$/);
  const proof = await page.screenshot();
  await request("change");
  await refresh.click();
  await table.getByText("North", {exact: true}).waitFor();
  assert.match(await table.innerText(), /Rejected · busy/);
  await page.setViewportSize({width: 480, height: 600});
  assert.ok(await report.evaluate(el => el.scrollWidth <= el.clientWidth));
  await page.setViewportSize({width: 1360, height: 900});
  await owner.press("Enter");
  await page.waitForURL(origin + href, {waitUntil: "commit"});
  await page.goBack();
  await runs.waitFor();
  assert.deepEqual(posts, [200, 200]);
  await runs.press("Home");
  await edit.press("Enter");
  await page.waitForURL(origin + "/work/operate/survey", {waitUntil: "commit"});
  await page.goBack();
  await runs.waitFor();
  await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
  });
  await refresh.click();
  await report.getByText(/Run status unavailable/).waitFor();
  assert.equal(await table.count(), 0);
  assert.equal(await owner.count(), 0);
  assert.deepEqual(posts, [200, 200, 409]);
  assert.deepEqual(errors, []);
  if (process.env.RUNS_PROOF) require("node:fs").writeFileSync(process.env.RUNS_PROOF, proof);
}

(async () => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  try { await check(browser); }
  finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  input.close();
  process.stdin.unref();
});
"""
