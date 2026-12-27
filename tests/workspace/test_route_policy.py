"""Exercise category policy through the authenticated workspace command route."""

import json
import os
from unittest.mock import patch

import pytest

from src.config import settings
from src.ui.web.workspace.kit.routes import discover
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/notifications"


@pytest.fixture
def desktop(tmp_path):
    with (patch.dict(os.environ, CC_DATA_DIR=str(tmp_path)),
          workspace(tmp_path) as (_, client, headers)):
        settings.patch_settings({"alerts": {"categories": ["flock"], "recon_categories": ["drone"],
                                            "recon_display_min": "low", "recon_alert_min": "high"}})
        yield client, headers


def command(client, name, data):
    _, boot, _ = bootstrap(client, PAGE)
    return dict(id=name, request=data, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=client.get(COMMANDS).json["revision"])


def confirm(client, headers, event, review):
    assert review.status_code == 428, review.json
    return client.post(INVOKE, json=event, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})


@pytest.mark.parametrize("key", ["sounds", "recon_categories"])
def test_review_cannot_replace_new_damage(desktop, key):
    client, headers = desktop
    settings.patch_settings({"alerts": {key: "before"}})
    if key == "sounds":
        loaded = client.post(INVOKE, headers=headers, json=command(client, "notifications.load", {}))
        data = dict(loaded.json["result"]["prefs"], categories='["axon"]', mute="[]", sounds="{}")
        event = command(client, "notifications.save", data)
    else:
        data = dict(drive='["axon"]', recon='["drone"]', display="low", notice="high")
        event = command(client, "policy.save", data)
    review = client.post(INVOKE, headers=headers, json=event)
    settings.patch_settings({"alerts": {key: "after"}})
    assert confirm(client, headers, event, review).status_code in (403, 409)
    assert "alerts." + key in settings.read_settings().rejected


def test_preferences_review_preserves_recon_selection(desktop):
    client, headers = desktop
    loaded = client.post(INVOKE, headers=headers, json=command(client, "notifications.load", {}))
    prefs = loaded.json["result"]["prefs"]
    assert prefs["categories"] == ["flock"] and prefs["sounds"] == "[withheld]"
    data = dict(prefs, categories='["axon"]', mute='["flock"]', sounds="{}",
                recon_display_min="medium", recon_alert_min="high")
    event = command(client, "notifications.save", data)
    assert client.post(INVOKE, json=event).status_code == 403
    assert client.post(INVOKE, headers=headers, json=dict(event, revision=-1)).status_code == 409
    for invalid in ({"categories": "[]"}, {"mute": "{"}, {"volume": "invalid"},
                    {"recon_alert_min": "none"}, {"sounds": "[]"}):
        bad = client.post(INVOKE, headers=headers, json=dict(event, request=data | invalid))
        assert bad.status_code == 400 and bad.json["refused"]
    review = client.post(INVOKE, json=event, headers=headers)
    assert settings.load_settings()["alerts"]["categories"] == ["flock"]
    assert confirm(client, headers, event, review).json["result"]["written"]
    assert confirm(client, headers, event, review).status_code == 403
    stored = settings.load_settings()["alerts"]
    assert stored["categories"] == ["axon"] and stored["recon_categories"] == ["drone"]
    assert stored["recon_display_min"] == "medium" and stored["recon_alert_min"] == "high"
    assert stored["mute"] == ["flock"]


def test_save_reopen_preview_and_refusals(desktop):
    client, headers = desktop
    module = next(item for item in discover() if item["slug"] == "notifications")
    assert any(path.endswith("/policy.js") for path in module["extensions"])
    assert client.get("/work/assets/pages/settings/notifications/policy.js").status_code == 200

    def send(name, request):
        event = command(client, "policy." + name, request)
        return client.post(INVOKE, json=event, headers=headers), event

    loaded, _ = send("load", {})
    assert loaded.status_code == 200
    assert loaded.json["result"]["settings"]["recon"] == ["drone"]
    options = {"drive": json.dumps(["flock", "adult"]),
               "recon": json.dumps(["axon", "drone"]),
               "display": "low", "notice": "high"}
    preview, _ = send("preview", options)
    assert preview.status_code == 200
    shown = preview.json["result"]["preview"]
    assert [row["category"] for row in shown["drive"]] == ["flock", "adult"]
    assert len(shown["recon_display"]) == 2 and len(shown["recon_notice"]) == 1
    review, event = send("save", options)
    confirmed = confirm(client, headers, event, review)
    assert confirmed.status_code == 200, confirmed.json
    reopened, _ = send("load", {})
    assert reopened.json["result"]["settings"] == {
        "drive": ["flock", "adult"], "recon": ["axon", "drone"],
        "display": "low", "notice": "high"}
    bad, _ = send("preview", options | {"recon": json.dumps(["unknown"])})
    assert bad.status_code == 400
    stale, stale_event = send("save", options | {"notice": "medium"})
    assert stale.status_code == 428
    settings.patch_settings({"alerts": {"recon_categories": ["flock"]}})
    refused = confirm(client, headers, stale_event, stale)
    assert refused.status_code in (403, 409)
    assert settings.load_settings()["alerts"]["recon_categories"] == ["flock"]


if __name__ == "__main__":
    # Run separately in a fresh isolated home with the browser dependency installed.
    import subprocess
    from pathlib import Path

    assert Path(os.environ["CC_ISO_HOME"]).resolve() == Path.home().resolve()
    subprocess.run(["node", "-"], check=True, text=True, encoding="utf-8", input=r"""
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

async function exercise() {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_appearance"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  try {
    const page = await browser.newPage({offline: true, serviceWorkers: "block",
      viewport: {width: 1440, height: 1100}});
    page.setDefaultTimeout(15000);
    const errors = [], calls = [];
    page.on("pageerror", e => errors.push(e.message));
    let queue = Promise.resolve();
    const path = "/work/settings/notifications";
    await page.route("**/*", route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== "http://localhost" || !(url.pathname === path ||
          url.pathname.startsWith("/work/assets/") || url.pathname.startsWith("/api/alerts/") ||
          ["/api/work/commands", "/api/work/invoke", "/api/work/boards"].includes(url.pathname))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
        key.startsWith("x-workspace-") || key === "x-csrf-token" || key === "content-type"));
      const item = {path: url.pathname, headers, data: request.postData(), method: request.method()};
      queue = queue.then(async () => {
        app.stdin.write(JSON.stringify(item) + "\n");
        const reply = JSON.parse((await replies.next()).value);
        if (item.method === "POST") {
          assert.equal(item.path, "/api/work/invoke");
          calls.push([JSON.parse(item.data).id, reply.status]);
        }
        await route.fulfill(reply);
      });
      return queue;
    });
    const parent = page.locator("section.notifications[aria-label=Notifications]");
    const policy = page.locator("section.notifications").filter({hasText: "Recon monitoring"});
    const drive = policy.getByRole("region", {name: "Drive notices"});
    const recon = policy.getByRole("region", {name: "Recon monitoring"});
    const preview = policy.getByRole("button", {name: "Preview sample"});
    const save = policy.getByRole("button", {name: /Save category policy/});
    const confirm = page.getByRole("button", {name: "Confirm", exact: true});
    async function loaded() {
      await parent.getByText("Preferences loaded.").waitFor();
      await policy.getByText("Saved selections loaded.").waitFor();
      assert.equal(await parent.locator("[data-command='notifications.save']").isEnabled(), true);
    }
    await page.goto("http://localhost" + path);
    await loaded();
    await recon.getByText("Select all").click();
    assert.equal(await recon.locator("input:checked").count(), 18);
    await recon.getByText("Select none").click();
    assert.equal(await recon.locator("input:checked").count(), 0);
    await recon.getByLabel("Drone").press("Space");
    await recon.getByLabel("Axon body camera").check();
    for (const input of await drive.locator("input").all()) {
      if (await input.isChecked()) await input.uncheck();
    }
    assert.equal(await preview.isDisabled(), true);
    assert.equal(await save.isDisabled(), true);
    await policy.getByText("Choose at least one Drive category.").waitFor();
    await drive.getByText("Select all").click();
    await drive.getByLabel("Axon body camera").uncheck();
    await drive.getByLabel("Drone").uncheck();
    await policy.getByLabel("display minimum").selectOption("medium");
    await policy.getByLabel("notice minimum").selectOption("high");
    await preview.press("Enter");
    await policy.getByText(/Recon notices · 1$/).waitFor();
    await policy.getByText(/Recon displayed · 2$/).waitFor();
    await policy.getByText(/Drive matches · 2$/).waitFor();
    await policy.getByLabel("notice minimum").selectOption("medium");
    assert.equal(await policy.getByText(/Recon notices · 1$/).count(), 0);
    await preview.click();
    await policy.getByText(/Recon notices · 2$/).waitFor();
    await policy.getByLabel("notice minimum").selectOption("high");
    await save.click();
    await page.getByRole("button", {name: "Cancel", exact: true}).click();
    await policy.getByText(/Save refused|Save cancelled/).waitFor();
    assert.deepEqual(calls.at(-1), ["policy.save", 428]);
    await save.press("Enter");
    await confirm.click();
    await policy.getByText("Selections saved for future sessions.").waitFor();
    assert.deepEqual(calls.slice(-2), [["policy.save", 428], ["policy.save", 200]]);
    await parent.getByText("Preferences loaded.").waitFor();
    assert.equal(await parent.getByLabel("Display", {exact: true}).inputValue(), "medium");
    await page.reload();
    await loaded();
    assert.equal(await parent.getByLabel("Display", {exact: true}).inputValue(), "medium");
    assert.equal(await parent.getByLabel("Alert", {exact: true}).inputValue(), "high");
    assert.equal(await drive.getByLabel("Drone").isChecked(), false);
    assert.equal(await recon.getByLabel("Drone").isChecked(), true);
    assert.equal(await recon.locator("input:checked").count(), 2);
    await policy.getByText(/Recon notices · 1$/).waitFor();
    await policy.getByText(/Recon displayed · 2$/).waitFor();
    if (process.env.POLICY_PROOF) {
      await save.focus();
      await policy.locator("h3").last().scrollIntoViewIfNeeded();
      await page.screenshot({path: process.env.POLICY_PROOF});
    }
    await parent.getByLabel("Display", {exact: true}).selectOption("low");
    await parent.getByLabel("Drone", {exact: true}).check();
    await parent.locator("[data-command='notifications.save']").click();
    await parent.locator("dialog[open] button").filter({hasText: "Save preferences"}).click();
    await page.locator("body > dialog[open]").getByText("WRITES", {exact: true}).waitFor();
    await confirm.click();
    await parent.getByText("Preferences saved.").waitFor();
    assert.deepEqual(calls.filter(([id]) => id === "notifications.save"),
      [["notifications.save", 428], ["notifications.save", 200]]);
    await policy.getByText(/Drive matches · 3$/).waitFor();
    await page.reload();
    await loaded();
    assert.equal(await drive.getByLabel("Drone").isChecked(), true);
    assert.equal(await recon.locator("input:checked").count(), 2);
    assert.equal(await policy.getByLabel("display minimum").inputValue(), "low");
    assert.equal(await policy.getByLabel("notice minimum").inputValue(), "high");
    assert.deepEqual(errors, []);
    console.log("Mounted notifications and policy: both saves, review refusal, keyboard replay and reopen passed");
  } finally {
    app.stdin.end();
    await browser.close();
    assert.equal((await exit)[0], 0);
  }
}
exercise().catch(error => { console.error(error.message); process.exitCode = 1; });
""")
