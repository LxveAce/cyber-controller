"""Read public chat through the installed workspace command and its real shell."""

import base64
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.test_chat_workspace import chat  # noqa: F401
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/operate/messages"
COMMAND = "messages.history"


@pytest.fixture
def desk(chat):  # noqa: F811
    with factory() as app, patch("src.core.lora.radios.open_radio", side_effect=AssertionError):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_workspace_host"] = "webview"
        field = app.extensions["cc_field"]
        field._services.update(lora=chat.listener, lora_sender=chat.sender)
        field.hub = chat.field.hub
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, chat=chat, field=field)


def command(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    read, = [row for row in snapshot["commands"] if row["id"] == COMMAND]
    assert read["dangerClass"] == ["READ"] and read["roles"] == ["operator"]
    assert COMMAND not in snapshot["disabled"] and not boot["capabilities"].get("fixture")
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request={})


def reader(desk):
    event = command(desk)

    def read():
        reply = desk.client.post(INVOKE, headers=desk.headers, json=event)
        assert reply.status_code == 200, reply.json
        return reply.json["result"]

    return read


def test_completion_clock_and_two_distinct_late_relays(desk):
    read = reader(desk)
    assert read()["outgoing"] == []
    sim = desk.chat
    sim.queue()
    sim.clock.now += 35

    def check(state, status, elapsed, count=0, late=0, duplicates=0):
        message, = read()["outgoing"]
        assert (message["state"], message["repeat_status"], message["elapsed_s"]) == (
            state, status, elapsed)
        assert (message["repeats"], message["late_repeats"], message["duplicates"]) == (
            count, late, duplicates)
        assert message["delivery"] == "unconfirmed"

    check("queued", "pending", 35)

    def finish(*args, **kwargs):
        sim.clock.now += 2
        check("sending", "pending", sim.clock.now - 100)
        return {"sent": True}

    sim.radio.transmit.side_effect = finish
    sim.complete()
    sim.clock.now += 29
    check("sent", "waiting", 29)
    sim.clock.now += 1
    check("sent", "no_repeat", 30)
    sim.clock.now += 6
    sim.receive(1)
    check("heard", "heard", 36, 1, 1)
    sim.receive(1)
    check("heard", "heard", 36, 1, 1, 1)
    sim.clock.now += 60
    sim.receive(2)
    check("heard", "heard", 96, 2, 2, 1)
    assert not read()["rows"]


def test_stop_and_restart_exclude_old_text_and_delayed_events(desk):
    read = reader(desk)
    sim = desk.chat
    first = read()["chat_session"]
    sim.receive()
    sim.receive()
    sim.queue()
    sim.complete()
    old = sim.receive(1)
    sim.clock.now += 31
    sim.receive(1)
    sim.receive(2)
    page = read()
    assert [row["text"] for row in page["rows"]] == ["Trail open"]
    assert page["outgoing"][0]["late_repeats"] == 1
    assert sim.listener.stop()["ok"]
    stopped = read()
    assert stopped["chat_session"] is None
    assert stopped["rows"] == stopped["outgoing"] == []
    sim.start()
    sim.field.hub.publish("mesh_packet", old)
    sim.receive(3)
    sim.receive()
    page = read()
    assert page["chat_session"] and page["chat_session"] != first
    assert page["rows"] == page["outgoing"] == []
    sim.receive(text="New trail")
    assert [row["text"] for row in read()["rows"]] == ["New trail"]
    sim.listener.stop()
    sim.start()
    assert read()["rows"] == read()["outgoing"] == []


def test_refused_reads_do_not_open_history(desk):
    event = command(desk)
    with patch.object(desk.chat.listener, "chat", side_effect=AssertionError) as lookup:
        assert desk.client.post(INVOKE, json=event).status_code == 403
        for change in (dict(revision=event["revision"] + 1), dict(registryRevision="old"),
                       dict(request={"text": "unexpected"}), dict(documentId="missing")):
            response = desk.client.post(INVOKE, headers=desk.headers, json=event | change)
            assert response.status_code == 409
        desk.field._services["lora"] = None
        assert desk.client.post(INVOKE, headers=desk.headers, json=event).status_code == 503
        lookup.assert_not_called()


@pytest.mark.skipif(not os.getenv("CHAT_PROOF"), reason="Set CHAT_PROOF to capture the shell")
def test_keyboard_chat_through_shell(desk):
    sim = desk.chat
    with subprocess.Popen(["node", "-e", BROWSER], text=True, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as driver:
        for line in lines_of(driver):
            message = json.loads(line)
            path = message["path"]
            assert path.startswith("/work/assets/") or path in {PAGE, COMMANDS, INVOKE}
            if path == INVOKE:
                assert json.loads(message["data"])["id"] == COMMAND
                match message.pop("step"):
                    case 1:
                        sim.receive(text="North trail is open")
                    case 2:
                        sim.queue("Meet at the lake")
                        sim.clock.now += 35
                    case 3:
                        sim.complete()
                    case 4:
                        sim.clock.now += 30
                    case 5:
                        sim.receive(1)
                        sim.receive(1)
                        sim.clock.now += 6
                        sim.receive(2)
                        sim.receive(text="At the footbridge")
                    case 6:
                        sim.queue("Check the bridge")
                        with patch.object(sim.field, "load_settings", return_value={}):
                            sim.complete()
                    case 7:
                        sim.listener.stop()
                    case 8:
                        sim.start()
                        sim.receive(3)
                        sim.receive(text="North trail is open")
                        sim.receive(text="South trail is open")
                    case 9:
                        desk.field._services["lora"] = None
            with desk.client.open(**message) as response:
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=base64.b64encode(response.data).decode("ascii"))
            driver.stdin.write(json.dumps(reply) + "\n")
            driver.stdin.flush()
        assert driver.wait(timeout=10) == 0


BROWSER = r"""
const {chromium} = require("playwright-core");
const assert = require("node:assert/strict");
const lines = require("node:readline").createInterface({input: process.stdin});
const pending = [];
lines.on("line", line => pending.shift()(JSON.parse(line)));

async function exercise(page) {
  const origin = "http://localhost";
  const posts = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname: path} = new URL(req.url());
    if (host !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/operate/messages", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const message = {path, headers, method: req.method(), data: req.postData()};
    if (path === "/api/work/invoke") message.step = posts.length + 1;
    const reply = await new Promise(resolve => {
      pending.push(resolve);
      console.log(JSON.stringify(message));
    });
    reply.body = Buffer.from(reply.body, "base64");
    if (message.step) posts.push({status: reply.status, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/operate/messages");
  const panel = page.locator("#document .chat-history");
  const button = panel.getByRole("button", {name: "Read public chat"});
  await button.waitFor();
  assert.equal(await panel.getByRole("button").count(), 1);
  assert.equal(await panel.locator("textarea,input").count(), 0);
  assert.equal(posts.length, 0);
  async function read(match, key = "Enter") {
    const before = posts.length;
    await button.press(key);
    await panel.getByText(match).first().waitFor();
    assert.equal(posts.length, before + 1);
    return panel.innerText();
  }
  await page.keyboard.press("F10");
  for (const name of ["View", "Operate", "Messages", "Read public chat"]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  await panel.getByText("North trail is open").waitFor();
  assert.equal(posts.length, 1);
  await read("Pending", "Space");
  await read("Sent locally");
  await read("No repeat after 30 s");
  const heard = await read("2 distinct relays");
  assert.match(heard, /2 late/);
  assert.match(heard, /1 duplicate/);
  assert.match(heard, /Delivery unconfirmed/);
  assert.match(heard, /At the footbridge/);
  assert.equal(posts.at(-1).result.outgoing[0].elapsed_s, 36);
  assert.ok(await panel.evaluate(node => {
    const frame = node.closest("#document").getBoundingClientRect();
    const view = node.getBoundingClientRect();
    return view.top >= frame.top && view.bottom <= frame.bottom;
  }));
  const proof = await page.screenshot();
  await read("Rejected locally");
  assert.equal(posts.at(-1).result.outgoing[0].detail, "permission");
  await read("Listening stopped");
  const old = /North trail|Meet at the lake|footbridge|Check the bridge/;
  assert.doesNotMatch(await page.locator("#document").textContent(), old);
  assert.doesNotMatch(await read("South trail is open"), old);
  await read("Chat unavailable");
  assert.equal(posts.at(-1).status, 503);
  assert.doesNotMatch(await page.locator("#document").textContent(), /South trail/);
  assert.deepEqual(errors, []);
  require("node:fs").writeFileSync(process.env.CHAT_PROOF, proof);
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
