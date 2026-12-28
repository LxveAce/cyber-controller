"""Partner identity and mixed receiver reports through the signed-in workspace."""

import json
import os
import subprocess
from contextlib import contextmanager

import pytest

from src.ui.web.workspace.handlers.route_partners import bind
from tests.test_partners_workspace import CHILD, SECOND, WIFI, SimulatedHub
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_coverage import DESCRIBE, PAGE, desktop


@contextmanager
def session():
    with desktop() as desk:
        rig = SimulatedHub()
        desk.services.update(qm_hub=rig.hub, node_registry=rig.nodes)
        try:
            yield desk, rig
        finally:
            rig.close()


def test_signed_in_session_review_and_foreign_reports():
    assert set(bind(None)) == {"partners.start", "partners.stop", "partners.status"}
    with session() as (desk, rig):
        _, boot, _ = bootstrap(desk.client, PAGE)
        snapshot = desk.client.get(COMMANDS).json
        assert not boot["capabilities"].get("fixture")
        assert {row["id"]: row["dangerClass"] for row in snapshot["commands"]
                if row["id"].startswith("partners.")} == {
                    "partners.start": ["WRITES"], "partners.stop": ["STOP"], "partners.status": ["READ"]}

        def event(action, **data):
            return dict(id="partners." + action, registryRevision=snapshot["revision"],
                        documentId=boot["documentId"], revision=boot["revision"], request=data)

        def post(body, review=None):
            headers = desk.headers.copy()
            if review is not None:
                assert review.status_code == 428, review.json
                headers.update({"X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
            return desk.client.post(INVOKE, json=body, headers=headers)

        read, stop = event("status"), event("stop")
        east = event("start", mode="Biscuit", label="East")
        west = event("start", mode="JCMK", label="West")
        for body in (read, east, stop):
            assert desk.app.test_client().post(INVOKE, json=body).status_code == 401
            assert desk.client.post(INVOKE, json=body).status_code == 403
        for body in (read, east):
            assert post(dict(body, revision=boot["revision"] + 1)).status_code == 409
        for mode, label in (("Other", "Desk"), ("JCMK", "Bad/name"), ("Biscuit", " ")):
            assert post(event("start", mode=mode, label=label)).status_code == 400
        review = post(east)
        assert not post(read).json["result"]["active"]
        assert post(west, review).status_code == 403
        review = post(east)
        rig.hub.cancel_all()
        assert post(east, review).status_code == 403
        first = post(east, post(east)).json["result"]
        assert first["active"] and first["label"] == "East" and not first["receivers"]
        assert post(west, post(west)).status_code == 409
        rig.introduce(CHILD, "biscuit")
        rig.relay(CHILD, "W,1," + WIFI)
        assert post(read).json["result"]["receivers"][0]["source"] == "Biscuit"
        rig.say(f"N,{CHILD},lost,,,1,0")
        assert not post(stop).json["result"]["active"]
        second = post(west, post(west)).json["result"]
        assert second["mode"] == "JCMK" and second["label"] == "West"
        rig.mixed()
        rig.say(f"N,{SECOND},lost,,,2,0")
        a, b = post(read).json["result"]["receivers"]
        assert a["source"] == "Dual Band Wardriver" and a["accepted"] == 2
        assert b["source"] == "Piglet" and b["quarantined"] == 1 and b["state"] == "Contact lost"
        assert not post(stop).json["result"]["active"]
        desk.services["qm_hub"] = None
        assert post(read).status_code == post(stop).status_code == 503


@pytest.mark.skipif(not os.getenv("PARTNERS_PROOF"), reason="Requires headless Chrome and playwright-core")
def test_mounted_partner_controls_and_reports():
    with subprocess.Popen(["node", "-e", BROWSER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as browser, session() as (desk, rig):
        for line in lines_of(browser):
            message = json.loads(line)
            if message == "biscuit":
                rig.introduce(CHILD, "biscuit")
                rig.relay(CHILD, "W,1," + WIFI)
                rig.say(f"N,{CHILD},lost,,,1,0")
                reply = {}
            elif message == "mixed":
                rig.mixed()
                rig.say(f"N,{SECOND},lost,,,2,0")
                reply = {}
            elif message == "unavailable":
                desk.services["qm_hub"] = None
                reply = {}
            elif message == "restore":
                desk.services["qm_hub"] = rig.hub
                reply = {}
            else:
                path = message["path"]
                assert path in (PAGE, COMMANDS, DESCRIBE, INVOKE) or path.startswith("/work/assets/")
                if path == INVOKE:
                    command = json.loads(message["data"])["id"]
                    assert command in ("scanners.list", "scanners.hub") or command.startswith("partners.")
                with desk.client.open(path, method=message["method"], headers=message["headers"],
                                      data=message["data"]) as response:
                    reply = dict(status=response.status_code, contentType=response.content_type,
                                 body=response.get_data(as_text=True))
            print(json.dumps(reply), file=browser.stdin, flush=True)
        assert browser.wait(timeout=20) == 0


BROWSER = r"""
const assert = require('node:assert/strict');
const {chromium} = require('playwright-core');
const input = require('node:readline').createInterface({input: process.stdin});
const lines = input[Symbol.asyncIterator]();
const origin = 'https://workspace.invalid';
let queue = Promise.resolve();
function request(data) {
  queue = queue.then(async () => {
    process.stdout.write(JSON.stringify(data) + '\n');
    return JSON.parse((await lines.next()).value);
  });
  return queue;
}

async function exercise(browser) {
  const page = await browser.newPage({serviceWorkers: 'block', viewport: {width: 1360, height: 900}});
  const errors = [], posts = [];
  page.on('pageerror', error => errors.push(error.message));
  await require("./tests/workspace/workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    assert.equal(url.origin, origin);
    const reply = await request({path: url.pathname + url.search, method: req.method(),
                                 headers: req.headers(), data: req.postData()});
    if (req.method() === 'POST') posts.push([req.postDataJSON().id, reply.status]);
    await route.fulfill(reply);
  });
  await page.goto(origin + '/work/devices/scanner-nodes');
  page.setDefaultTimeout(8000);
  const view = page.locator('#document .partner-sessions');
  const refresh = view.getByRole('button', {name: 'Refresh partners'});
  const mode = view.getByRole('combobox');
  const label = view.getByRole('textbox');
  const start = view.getByRole('button', {name: /Start partner session/});
  const stop = view.getByRole('button', {name: 'Stop partner session'});
  const confirm = page.getByRole('dialog').getByRole('button', {name: 'Confirm', exact: true});
  async function begin(name, partner) {
    await mode.selectOption(partner);
    await label.fill(name);
    assert.ok((await view.innerText()).includes('Identity preview · ' + partner + ' / ' + name));
    await start.press('Enter');
    await confirm.press('Enter');
    await view.getByText('Active · ' + partner + ' / ' + name).waitFor();
    assert.ok(await label.isDisabled() && await mode.isDisabled());
  }
  await refresh.press('Enter');
  await view.getByText('Stopped', {exact: true}).waitFor();
  assert.match(await view.innerText(), /Remembered labels only.*Piglet/);
  await label.fill('East');
  await start.press('Enter');
  await page.getByRole('dialog').getByRole('button', {name: 'Cancel'}).press('Enter');
  await view.getByText(/Request refused/).waitFor();
  await begin('East', 'Biscuit');
  await request('biscuit');
  await refresh.press('Space');
  await view.getByText('1 accepted').waitFor();
  await stop.press('Enter');
  await view.getByText('Stopped', {exact: true}).first().waitFor();
  await begin('West', 'JCMK');
  await request('mixed');
  await refresh.press('Enter');
  await view.getByText('Contact lost').waitFor();
  assert.equal(await view.getByText('2 accepted').count(), 2);
  assert.equal(await view.getByText('1 quarantined').count(), 2);
  assert.match(await view.innerText(), /Dual Band Wardriver.*JCMK[\s\S]+Piglet.*JCMK/);
  await view.evaluate(el => el.scrollIntoView({block: 'center'}));
  const proof = await page.screenshot();
  await request('unavailable');
  await stop.press('Enter');
  await view.getByText(/Request refused/).waitFor();
  await refresh.press('Enter');
  await view.getByText(/Request refused/).waitFor();
  await request('restore');
  await stop.press('Enter');
  await view.getByText('Stopped', {exact: true}).first().waitFor();
  assert.equal(posts.filter(([id, code]) => id === 'partners.start' && code === 200).length, 2);
  assert.equal(posts.filter(([id, code]) => id === 'partners.stop' && code === 200).length, 2);
  assert.ok(posts.some(([id, code]) => id === 'partners.status' && code === 503));
  assert.ok(posts.some(([id, code]) => id === 'partners.stop' && code === 503));
  assert.deepEqual(errors, []);
  require('node:fs').writeFileSync(process.env.PARTNERS_PROOF, proof);
}

(async () => {
  const browser = await chromium.launch({channel: 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND']});
  try { await exercise(browser); } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => {
  input.close();
  process.stdin.unref();
});
"""
