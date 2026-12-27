"""Local launch preferences through the signed-in workspace dispatcher."""

from unittest.mock import Mock

import pytest

from src import app
from src.config import settings
from src.ui.web.workspace.kit import bindings, routes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/help"


@pytest.fixture
def desk(tmp_path, monkeypatch, data_root):
    monkeypatch.setattr(app, "has_display", lambda: True)
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_desktop_engine_available", lambda: True)
    monkeypatch.setattr(app, "_interactive_console", lambda: False)
    monkeypatch.setattr(app, "_bootstrap", Mock(side_effect=AssertionError))
    with workspace(tmp_path) as (_, client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        doc = dict(documentId=boot["documentId"], revision=boot["revision"],
                   registryRevision=client.get(COMMANDS).json["revision"])

        def send(mode=None, previous="ask", review=None, extra=None, **changes):
            command = dict(doc, id="launch.check", request={})
            if mode is not None:
                command.update(id="launch.save", request=dict(mode=mode, previous=previous))
            auth = dict(headers)
            if review:
                auth.update({"X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
            return client.post(INVOKE, json=command | changes, headers=auth | (extra or {}))

        yield send
        app._bootstrap.assert_not_called()


def test_launch_is_discovered_and_binds_without_an_app():
    book = bindings.catalogue(routes.ROOT)
    assert {"launch.check", "launch.save"} <= book.bind(None).keys()
    help_page = next(page for page in routes.discover() if page["slug"] == "help")
    assert "pages/settings/help/launch.js" in help_page["extensions"]


def test_review_changes_only_the_startup_choice_and_reopens(desk):
    settings.patch_settings({"interface": {"theme": "light"}})
    assert desk().json["result"]["mode"] == "ask"
    previous = "ask"
    for mode in ("desktop", "web", "server", "ask"):
        review = desk(mode, previous)
        assert review.status_code == 428, review.json
        assert app.LAUNCH_MODES[mode] in review.json["consequences"]
        assert app.saved_launch(settings.load_settings()) == previous
        saved = desk(mode, previous, review)
        assert saved.json["result"] == {"kind": "launchSaved", "mode": mode, "written": True}
        assert desk().json["result"]["mode"] == mode
        assert settings.load_settings()["interface"]["theme"] == "light"
        previous = mode


def test_local_only_csrf_and_review_checks(desk):
    guide = desk(id="help.launch", extra={"X-Forwarded-For": "192.0.2.1"})
    assert set(guide.json["result"]) == {"kind", "text"}
    assert "Terminal dock" in guide.json["result"]["text"]
    assert desk("web", extra={"X-CSRF-Token": ""}).status_code == 403
    for mode in (None, "web"):
        assert desk(mode, extra={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
    assert desk("web", revision=-1).status_code == 409
    assert desk("desktop --port 1").status_code == 400
    review = desk("desktop")
    assert desk("web", review=review).status_code == 403
    assert desk("desktop", review=review).status_code == 403
    assert desk().json["result"]["mode"] == "ask"
    review = desk("web")
    settings.patch_settings({"interface": {"launch": "desktop"}})
    assert desk("web", review=review).status_code == 409
    assert desk().json["result"]["mode"] == "desktop"


def test_prerequisites_are_checked_at_review_and_commit(desk, monkeypatch):
    assert "interactive console" in desk().json["result"]["limits"]["terminal"]
    assert desk("terminal").status_code == 400
    review = desk("desktop")
    monkeypatch.setattr(app, "_desktop_engine_available", lambda: False)
    assert desk("desktop", review=review).status_code == 400
    monkeypatch.setattr(app, "_interactive_console", lambda: True)
    assert desk("terminal").status_code == 428
    monkeypatch.setattr(app.sys, "frozen", True, raising=False)
    for mode in ("server", "terminal"):
        response = desk(mode)
        assert response.status_code == 400 and "windowed package" in response.json["error"]
    assert desk().json["result"]["mode"] == "ask"


if __name__ == "__main__":
    import os
    import subprocess
    import sys
    from pathlib import Path

    assert Path(os.environ["CC_ISO_HOME"]).resolve() == Path.home().resolve()
    subprocess.run(["node", "-", *sys.argv[1:]], check=True, text=True, encoding="utf-8", input=r"""
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {once} = require("node:events");

async function exercise() {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_appearance"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const ended = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  try {
    const page = await browser.newPage({offline: true, serviceWorkers: "block",
      viewport: {width: 1366, height: 512}});
    const errors = [], calls = [];
    page.setDefaultTimeout(8000);
    page.on("pageerror", error => errors.push(error.message));
    const path = "/work/settings/help";
    let queue = Promise.resolve();
    let forwarded = false;
    await require("./tests/workspace/workspace-route.cjs")(page, "http://localhost", route => {
      const request = route.request();
      const url = new URL(request.url());
      const describe = request.method() === "GET" && url.pathname + url.search === "/api/work/describe?page=help";
      if (url.origin !== "http://localhost" || !(describe || url.pathname.startsWith("/work/assets/") ||
          [path, "/api/work/commands", "/api/work/invoke", "/api/work/boards", "/api/help/guide"].includes(url.pathname))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
        key.startsWith("x-workspace-") || key === "x-csrf-token" || key === "content-type"));
      const event = request.method() === "POST" ? request.postDataJSON() : null;
      if (forwarded && event) headers["X-Forwarded-For"] = "192.0.2.1";
      const data = {method: request.method(), path: url.pathname + url.search, headers, data: request.postData()};
      queue = queue.then(async () => {
        app.stdin.write(JSON.stringify(data) + "\n");
        const reply = JSON.parse((await replies.next()).value);
        if (describe) assert.equal(reply.status, 200);
        if (event) calls.push([event.id, event.request.mode, reply.status]);
        await route.fulfill(reply);
      });
      return queue;
    });
    const panel = page.getByRole("region", {name: "Launch on this computer"});
    const radio = name => panel.getByRole("radio", {name, exact: true});
    const save = panel.getByRole("button", {name: "Save launch mode · WRITES"});
    const check = panel.getByRole("button", {name: "Check launch modes"});
    const dialog = page.locator("body > dialog[open]");
    const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
    const focused = item => item.evaluate(el => el === document.activeElement);
    const saved = name => panel.getByText("Saved default · " + name + ".", {exact: true}).waitFor();
    await page.goto("http://localhost" + path);
    await page.getByText(/^Nothing is sent\. The app removes/).waitFor();
    await saved("Ask each time");
    const topics = page.getByRole("navigation", {name: "Help topics"});
    await topics.getByRole("button", {name: "Launch mode", exact: true}).click();
    const preview = page.getByRole("article", {name: "Launch mode"});
    await preview.getByRole("combobox", {name: "Preview a launch mode"}).selectOption("server");
    await preview.getByText(/--ui web --no-browser/).waitFor();
    await preview.getByRole("combobox", {name: "Preview a launch mode"}).selectOption("terminal");
    await preview.getByText(/standalone serial console/).waitFor();
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    assert.ok(await radio("Serial console").isDisabled());
    await radio("Ask each time").press("ArrowDown");
    assert.ok(await radio("Desktop").isChecked());
    await save.press("Enter");
    const cancel = dialog.getByRole("button", {name: "Cancel"});
    await cancel.waitFor();
    assert.ok(await focused(cancel));
    await cancel.press("Escape");
    await panel.getByText(/Save cancelled or refused/).waitFor();
    await check.press("Enter");
    await saved("Ask each time");
    assert.ok(await radio("Ask each time").isChecked());
    assert.deepEqual(calls.slice(-2), [["launch.save", "desktop", 428], ["launch.check", undefined, 200]]);
    for (const [name, mode] of [["Server only", "server"], ["Desktop", "desktop"]]) {
      await radio(name).check();
      await save.press("Enter");
      await confirm.press("Enter");
      await saved(name);
      assert.deepEqual(calls.slice(-2), [["launch.save", mode, 428], ["launch.save", mode, 200]]);
    }
    await page.reload();
    await saved("Desktop");
    assert.ok(await radio("Desktop").isChecked());
    await check.focus();
    if (process.argv[2]) await page.screenshot({path: process.argv[2]});
    await page.setViewportSize({width: 512, height: 600});
    assert.ok(await panel.evaluate(el => el.scrollWidth <= el.clientWidth));
    await radio("Browser").check();
    forwarded = true;
    await save.press("Enter");
    await panel.getByText(/Save cancelled or refused/).waitFor();
    assert.deepEqual(calls.at(-1), ["launch.save", "web", 403]);
    forwarded = false;
    await check.click();
    await saved("Desktop");
    assert.deepEqual(errors, []);
    console.log("Offline Help: keyboard, cancel, two saved modes, reload, narrow layout and local refusal passed.");
  } finally {
    app.stdin.end();
    await browser.close();
    assert.equal((await ended)[0], 0);
  }
}
exercise().catch(error => { console.error(error.stack); process.exitCode = 1; });
""")
