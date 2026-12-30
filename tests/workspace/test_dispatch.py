import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from src.config import settings
from src.core import safety
from src.core.cross_comm import AutoRouter, EventBus
from src.core.device_manager import DeviceManager
from src.core.drive.store import SessionStore
from src.models.device import Device
from src.ui.web.app import create_app
from src.ui.web.field_wiring import FieldContext
from src.ui.web.workspace import handlers
from src.ui.web.workspace.kit import bindings, development, dispatch, routes
from src.ui.web.workspace.kit.decisions import Decisions
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_bindings import installed, pair  # noqa: F401

HOME = "/work/devices/inventory"
INVOKE = "/api/work/invoke"
COMMANDS = "/api/work/commands"


class OfflineField(FieldContext):
    """The app's context with no live service. Its profile has accepted the authorized use
    notice: test_first_use.py tests the notice itself."""

    def __init__(self, **context):
        super().__init__(**context)
        read = self.load_settings
        self.load_settings = lambda: {**read(), safety.KEY_DISCLAIMER_ACK: True}

    def service(self, name):
        return self._services.get(name)


@contextmanager
def factory(*, target_pool=None):
    devices = DeviceManager()
    devices._devices = {port: Device(port, firmware="demo", connected=port == "USB-A")
                        for port in ("USB-A", "USB-B")}
    devices.scan_ports = MagicMock(side_effect=AssertionError)
    with patch("src.security.win_acl._run_icacls", return_value=False):
        pool = target_pool if target_pool is not None else MagicMock()
        app, _ = create_app(devices, MagicMock(), MagicMock(), pool, desktop_token="one-use",
                            host_shell_loopback=True, field=OfflineField)
        try:
            yield app
        finally:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()
            devices.scan_ports.assert_not_called()


def sign_in(app):
    client = app.test_client()
    assert client.get("/desktop-auth?token=one-use").status_code == 302
    with client.session_transaction() as session:
        headers = {"X-CSRF-Token": session["csrf"]}
    return client, headers


def while_settings_are_held(send):
    """What *send* gives while another thread keeps the saved settings to itself, as a slow or
    refused write does. A test's own settings wait like the saved ones."""
    read = settings.load_settings

    def waits():
        with settings._WRITE_LOCK:
            return read()

    with (patch.object(settings, "load_settings", waits),
          ThreadPoolExecutor(max_workers=1) as pool, settings._WRITE_LOCK):
        return pool.submit(send).result(timeout=10)


@contextmanager
def no_settings_read_under_the_start_lock(field):
    """Some stops take the start lock, so a read that can wait must not happen under it. Gives the
    number of times the lock was taken."""
    held, taken, under = [], [], []
    starting, read = field.starting, settings.load_settings

    @contextmanager
    def watched():
        with starting() as ready:
            held.append(True)
            taken.append(True)
            try:
                yield ready
            finally:
                held.pop()

    def checked():
        under.extend(held)
        return read()

    with patch.object(field, "starting", watched), patch.object(settings, "load_settings", checked):
        yield taken
    assert not under, "The saved settings were read under the start lock."


def bootstrap(client, path=HOME, **kwargs):
    response = client.get(path, **kwargs)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    config = re.search(r'id="workspace-config"[^>]*>(.*?)</script>', html, re.S)[1]
    boot, modules = json.loads(config)
    return html, boot, modules


ASSETS = sorted({name for module in routes.discover()
                 for name in [module["script"], module["style"], *module["extensions"]] if name})
READS = (HOME, COMMANDS, "/api/work/routes", "/api/work/development",
         dispatch.persistence.CONTRACT["path"], *("/work/assets/" + name for name in ASSETS))


# An app that names no build is a release: the launcher names the build of the running app.
@pytest.mark.parametrize("build", [None, development.RELEASE])
def test_release_build_hides_commands_invoke_and_every_workspace_asset(build):
    with factory() as app:
        if build:
            app.config[development.BUILD] = build
        paths = {rule.rule for rule in app.url_map.iter_rules()}
        assert {COMMANDS, INVOKE, "/work/assets/<path:name>"} <= paths
        client, headers = sign_in(app)
        for visitor in (app.test_client(), client):
            missing = visitor.get("/work/missing/page")
            assert missing.status_code == 404
            for path in READS:
                assert visitor.get(path).status_code == missing.status_code, path
            for path in (INVOKE, "/api/work/query"):
                result = visitor.post(path, headers=headers, json={})
                assert result.status_code == missing.status_code


def test_development_build_serves_commands_invoke_and_every_workspace_asset():
    with factory() as app:
        app.config[development.BUILD] = development.DEVELOPMENT
        stranger = app.test_client()
        client, headers = sign_in(app)
        bootstrap(client)
        # A few refusals only: repeated failed sign-ins from one address are rate limited.
        for path in (HOME, "/api/work/development", "/work/assets/" + ASSETS[0]):
            assert stranger.get(path).status_code == 401, path
        assert stranger.post(INVOKE, json={}).status_code == 401
        for path in READS:
            assert client.get(path).status_code == 200, path
        assert client.post(INVOKE, headers=headers, json={}).status_code == 400


def test_real_session_display_and_access_changes():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        assert app.test_client().get(COMMANDS).status_code == 401
        client, headers = sign_in(app)
        html, boot, _ = bootstrap(client)
        scripts = re.findall(r'<script defer nonce="([^"]*)" src="([^"]*)"', html)
        assert len(set(path for _, path in scripts)) == len(scripts) > 6
        assert len(set(nonce for nonce, _ in scripts)) == 1
        assert boot["csrf"] == headers["X-CSRF-Token"]
        snapshot = client.get(COMMANDS).json
        item = next(c for c in snapshot["commands"] if c["id"] == "context.filter")
        event = dict(id=item["id"], registryRevision=snapshot["revision"],
                     documentId=boot["documentId"], revision=boot["revision"],
                     request={"expression": "connected == true"})

        def submit(**changes):
            return client.post(INVOKE, json=event | changes, headers=headers)

        assert client.post(INVOKE, json=event).status_code == 403
        result = submit().json["result"]
        assert [row["port"] for row in result["page"]] == ["USB-A"]
        other = submit(request={"expression": 'port == "USB-B"'})
        assert [row["port"] for row in other.json["result"]["page"]] == ["USB-B"]
        assert submit(id="help.support", request={}).json["error"] == "Open the command's page first."
        for changes in [dict(module="other"), dict(request={"path": "other"}),
                        dict(documentId="unknown"), dict(revision=True),
                        dict(registryRevision=None)]:
            assert submit(**changes).status_code == 409
        devices = app.extensions["cc_field"].device_manager
        devices.get_device("USB-A").connected = False
        assert submit(registryRevision="old").json["result"]["page"] == []
        devices.get_device("USB-A").connected = True
        devices._firmware_generation["USB-A"] = 2
        assert submit().status_code == 200
        with client.session_transaction() as session:
            session["user"] = "someone else"
        assert submit().status_code == 403


def test_opening_a_page_carries_the_saved_display(tmp_path):
    with patch.object(dispatch.persistence, "config_dir", return_value=tmp_path), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        assert bootstrap(client)[1]["display"] == {
            "theme": "dark", "density": "default", "layouts": {}}
        url = dispatch.persistence.CONTRACT["path"]
        saved = client.get(url).json
        layout = {"ratios": {"details": 0.4}, "dockHeight": 200}
        state = {**saved["state"], "theme": "light", "density": "touch",
                 "layouts": {"inventory": layout, "hosts": {"dockHeight": 90}}}
        assert client.put(url, headers=headers, json={
            "version": 1, "revision": saved["revision"], "state": state}).status_code == 200
        assert bootstrap(client)[1]["display"] == {
            "theme": "light", "density": "touch", "layouts": {"inventory": layout}}


def test_gate_read_failure_explains_the_refusal(caplog):
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        boot = bootstrap(client)[1]
        event = dict(id="inventory.connectPort", documentId=boot["documentId"],
                     revision=boot["revision"], registryRevision=client.get(COMMANDS).json["revision"],
                     request={"port": "USB-A"})
        with patch("src.ui.web.gate_api.state", side_effect=OSError("gate read failed")):
            reply = client.post(INVOKE, headers=headers, json=event)
            assert reply.status_code == 403 and reply.json["refused"]
            assert reply.json["error"] == "Access state could not be read."
            html, boot, _ = bootstrap(client)
            assert boot["role"] == "viewer" and 'id="stop-all"' in html
            assert client.get(COMMANDS).json["disabled"][event["id"]] == reply.json["error"]
        assert "gate read failed" in caplog.text and "Traceback" in caplog.text


def test_gate_read_failure_preserves_viewer_stops(tmp_path):
    stops = {
        "drive.halt": ("drive", {}),
        "drive.finish": ("drive", {"record": "example"}),
        "listen.halt": ("listen", {"runId": "example", "decoder": False}),
        "spectrum.halt": ("spectrum", {"job": "example"}),
        "inventory.driveStop": ("inventory", {"record": "example"}),
        "drive-report.cancelRead": ("drive-report", {"ticket": 1}),
    }
    bind = bindings.Catalogue.bind

    def observe(call):
        return [call.command["id"], call.access.role]

    observe.classify = lambda call: ({"STOP"}, set())

    def instrument(book, services):
        handlers = bind(book, services)
        assert stops.keys() <= handlers.keys()
        return {name: observe if name in stops else handler for name, handler in handlers.items()}

    with patch.object(bindings.Catalogue, "bind", instrument), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_field"]._services["drive_store"] = SessionStore(tmp_path)
        client, headers = sign_in(app)
        with patch("src.ui.web.gate_api.state", side_effect=OSError("gate read failed")):
            for name, (page, data) in stops.items():
                _, boot, _ = bootstrap(client, f"/work/{routes.PAGES[page][0]}/{page}")
                event = dict(id=name, documentId=boot["documentId"], revision=boot["revision"],
                             registryRevision=client.get(COMMANDS).json["revision"], request=data)
                reply = client.post(INVOKE, headers=headers, json=event)
                assert reply.status_code == 200, (name, reply.json)
                assert reply.json["result"] == [name, "viewer"]


def test_no_stop_waits_for_the_saved_settings(tmp_path):
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    stops = {item["id"]: item for item in
             book.registry.snapshot(Access("operator", "webview", {}))["commands"]
             if item["dangerClass"] == ["STOP"]}
    assert len(stops) > 20 and {item["confirmation"] for item in stops.values()} == {"none"}
    values = {"string": "example", "integer": 1, "boolean": False, "boolean?": False}
    # The way to every stop's handler, and each handler as far as its first refusal on idle
    # services, reads no settings.
    with (patch.object(OfflineField, "service", FieldContext.service), factory() as app,
          patch("subprocess.Popen", side_effect=OSError("No process in this test."))):
        app.config["WORKSPACE_ENABLED"] = True
        app.extensions["cc_workspace_host"] = "webview"
        field = app.extensions["cc_field"]
        field._services["drive_store"] = SessionStore(tmp_path)
        field._attempted.add("drive_store")
        app.extensions["cc_auto_router"] = AutoRouter(EventBus(), lambda port, command: None)
        client, headers = sign_in(app)
        for name, item in stops.items():
            page = item["page"]
            panes = routes.PAGES[page][1].get("panes", {})
            pane = next((pane for pane, scope in panes.items() if scope == book.owners[name]), None)
            _, boot, _ = bootstrap(client, f"/work/{routes.PAGES[page][0]}/{page}"
                                   + (f"?pane={pane}" if pane else ""))
            event = dict(id=name, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=client.get(COMMANDS).json["revision"],
                         request={key: values[kind] for key, kind in item["requestSchema"].items()})
            def stop():
                return client.post(INVOKE, headers=headers, json=event)

            # The first press may build the service, which reads its preferences once.
            first = stop()
            assert first.json.get("error") != "Open the command's page first.", name
            assert "reference" not in first.json, (name, first.json)
            assert field.service_error("drive") is None and "unavailable" not in str(
                first.json.get("error")), (name, first.json)
            reply = while_settings_are_held(stop)
            assert reply.status_code == first.status_code, (name, reply.json)


def test_damaged_layout_reports_the_read_failure(tmp_path, caplog):
    (tmp_path / "workspace.sqlite3").write_bytes(b"damaged database")
    with patch.object(dispatch.persistence, "config_dir", return_value=tmp_path), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        assert bootstrap(client)[1]["display"] is None
        assert "file is not a database" in caplog.text and "Traceback" in caplog.text


def test_calculator_is_answered_by_its_declared_server_command():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        boot = bootstrap(client, "/work/operate/calculator")[1]
        assert "calculator" not in boot["disconnected"]
        registry = client.get(COMMANDS).json
        name = "calculator.calculate"
        assert name not in registry["disabled"]
        event = dict(id=name, documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=registry["revision"], request=dict(freq=433, unit="mhz", vf=1))
        reply = client.post(INVOKE, headers=headers, json=event)
        assert reply.status_code == 200 and reply.json["result"]["freq_label"] == "433 MHz"
        assert reply.json["type"] == "antenna-lengths" and reply.json["requestId"]


def test_followers_and_calculator_open_in_the_workspace():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client)[1]
        assert "followers" not in boot["disconnected"]
        assert "followers" not in boot["legacyPages"]
        assert "calculator" not in boot["legacyPages"]


def test_gate_and_desktop_host_are_server_owned():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        headers = {"User-Agent": "QtWebEngine", "X-Workspace-Host": "webview"}
        assert bootstrap(client, headers=headers)[1]["host"] == "browser"
        for host in ("webview", "qtwebengine"):
            app.extensions["cc_workspace_host"] = host
            boot = bootstrap(client)[1]
            assert boot["host"] == host and boot["role"] == "operator"
        remote = bootstrap(client, headers={"X-Forwarded-For": "192.0.2.1"})[1]
        assert remote["role"] == "viewer" and remote["host"] == "browser"
        assert not remote["capabilities"]["madeHere"]
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert bootstrap(client)[1]["role"] == "viewer"


def test_drive_references_are_checked_against_current_storage(tmp_path):
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        store = SessionStore(tmp_path)
        app.extensions["cc_field"]._services["drive_store"] = store
        recording = store.create("live", "Example")
        client, headers = sign_in(app)
        for page in ("drive", "library"):
            path = f"/work/{routes.PAGES[page][0]}/{page}?run="
            assert client.get(path + "missing").status_code == 404
            boot = bootstrap(client, path + recording.id)[1]
            revision = client.get(COMMANDS).json["revision"]
            event = dict(id="context.filter", registryRevision=revision,
                         documentId=boot["documentId"], revision=boot["revision"],
                         request={"expression": 'name == "Example"'})
            result = client.post(INVOKE, json=event, headers=headers).json["result"]
            assert [row["id"] for row in result["page"]] == [recording.id]
            with patch.object(store, "_list", return_value=[]):
                assert client.post(INVOKE, json=event, headers=headers).status_code == 403


@pytest.mark.parametrize("available", [True, False])
def test_review_is_specific_and_consumed(installed, available):  # noqa: F811
    pair(installed, "review", classes=["WRITES", "SHARES"])
    path = installed / "pages/devices/inventory/wire-review.json"
    data = json.loads(path.read_text())
    data["commands"][0].update(context=["grid"], requestSchema={"value": "integer"})
    path.write_text(json.dumps(data))
    clock = [0]
    mount = routes.mount

    def temporary_package(app, *, services, **kwargs):
        review = Decisions(lambda: clock[0]) if available else None
        services = replace(services, required=(), decisions=review,
                           subjects=lambda call: call.document.objects)
        mount(app, root=installed, services=services, **kwargs)

    with patch.object(routes, "mount", temporary_package), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        _, boot, _ = bootstrap(client)
        event = dict(id="review", registryRevision=client.get(COMMANDS).json["revision"],
                     documentId=boot["documentId"], revision=boot["revision"])

        def submit(token=None, value=1, confirm="true"):
            extra = {"X-Workspace-Decision": token, "X-Workspace-Confirm": confirm} if token else {}
            body = dict(event, request={"value": value})
            return client.post(INVOKE, json=body, headers=headers | extra)

        if not available:
            assert submit().status_code == 403
            assert submit("invented").status_code == 403
            return
        challenge = submit()
        assert challenge.status_code == 428
        assert "Share" in challenge.json["consequences"]
        token = challenge.json["decision"]
        assert submit(token, 2).status_code == 403
        assert submit(token).status_code == 403
        assert submit(submit().json["decision"], confirm="false").status_code == 403
        expired = submit().json["decision"]
        clock[0] += 60
        assert submit(expired).status_code == 403
        decision = submit().json["decision"]
        assert submit(decision).json["result"] == {"value": "review"}
        assert submit(decision).status_code == 403
        other_session = submit().json["decision"]
        with client.session_transaction() as session:
            session["csrf"] = "replacement"
        headers["X-CSRF-Token"] = "replacement"
        assert submit(other_session).status_code == 403
        stale = submit().json["decision"]
        app.extensions["cc_field"].device_manager.get_device("USB-A").connected = False
        assert submit(stale).status_code == 409
        app.extensions["cc_field"].device_manager.get_device("USB-A").connected = True
        assert submit(stale).status_code == 403


@pytest.mark.parametrize(("path", "name", "expected"), [
    (HOME + "?pane=health", "health.refreshInventory", "ports"),
    (HOME + "?pane=health", "health.refresh", "ports"),
    ("/work/devices/nodes", "nodes.refresh", "unlocked"),
    ("/work/devices/lora", "lora.refresh", "available"),
])
def test_installed_extension_reports(path, name, expected):
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        _, boot, _ = bootstrap(client, path)
        snapshot = client.get(COMMANDS).json
        event = dict(id=name, registryRevision=snapshot["revision"], request={},
                     documentId=boot["documentId"], revision=boot["revision"])
        reply = client.post(INVOKE, json=event, headers=headers)
        assert reply.status_code == 200
        assert expected in reply.json["result"]
        other = "nodes.refresh" if name.startswith("health.") else "health.refresh"
        assert client.post(INVOKE, json=dict(event, id=other), headers=headers).status_code == 403


#: The classes and qualifiers of a reviewed command, whether its handler says it follows the
#: Safety switches, and whether it goes without a question while they are off.
FOLLOWS = {
    "labelled": (["TX"], ["lab-only"], False, True),
    "plain": (["TX"], [], False, True),
    "stored": (["TX", "WRITES"], [], False, True),
    "typed": (["WRITES"], [], True, True),
    "write": (["WRITES"], [], False, False),
    "erase": (["ERASES"], [], False, False),
    "share": (["SHARES"], [], False, False),
    "admin": (["ADMIN"], [], False, False),
    "forget": (["TX", "ERASES"], [], False, False),
}


@contextmanager
def switched(root):
    """An app holding one reviewed command for each row of FOLLOWS, and a stop, with the
    settings and the selected board a test can change."""
    for name, (classes, qualifiers, says, _) in FOLLOWS.items():
        path = pair(root, name, classes=classes)
        manifest = root / f"pages/devices/inventory/wire-{name}.json"
        data = json.loads(manifest.read_text())
        data["commands"][0]["qualifiers"] = qualifiers
        manifest.write_text(json.dumps(data))
        path.with_suffix(".py").write_text(
            "RAN = []\ndef bind(services):\n"
            f"    def run(call):\n        RAN.append({name!r})\n        return {{}}\n"
            "    run.subjects = lambda call: call.document.objects\n"
            f"    run.follows_safety = {says}\n    return {{{name!r}: run}}\n")
    halt = pair(root, "halt", classes=["STOP"])
    manifest = root / "pages/devices/inventory/wire-halt.json"
    data = json.loads(manifest.read_text())
    data["commands"][0]["confirmation"] = "none"
    manifest.write_text(json.dumps(data))
    assert halt.exists()
    state = {**settings.DEFAULTS, safety.KEY_DISCLAIMER_ACK: True}
    chosen, mount = ["board-1"], routes.mount

    def warn(on):
        state["safety"] = {**state["safety"], "suppress_all_warnings": not on}

    def temporary_package(app, *, services, **kwargs):
        services = replace(services, required=(), decisions=Decisions(lambda: 0),
                           document=lambda *_: dispatch.Document(objects=tuple(chosen)))
        mount(app, root=root, services=services, **kwargs)

    with (patch.object(settings, "load_settings", lambda: dict(state)),
          patch.object(routes, "mount", temporary_package), factory() as app):
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        records = []
        app.extensions["cc_field"].audit = lambda action, **facts: records.append(action)

        def ask(name):
            boot = bootstrap(client)[1]
            event = dict(id=name, registryRevision=client.get(COMMANDS).json["revision"],
                         documentId=boot["documentId"], revision=boot["revision"], request={})

            def post(token=None, confirm="true"):
                extra = {"X-Workspace-Decision": token,
                         "X-Workspace-Confirm": confirm} if token else {}
                return client.post(INVOKE, json=event, headers=headers | extra)
            return post
        ask.field = app.extensions["cc_field"]

        def ran():
            return [row for name in FOLLOWS for row in
                    getattr(sys.modules.get(f"{handlers.__name__}.wire_{name}"), "RAN", [])]
        yield ask, warn, chosen, records, ran


@pytest.mark.parametrize("asking", [True, False])
def test_only_a_send_or_a_typed_change_goes_without_a_question(installed, asking):  # noqa: F811
    with switched(installed) as (ask, warn, _, records, ran):
        warn(asking)
        for name, (*_, follows) in FOLLOWS.items():
            unasked = follows and not asking
            before = ran()
            records.clear()
            post = ask(name)
            challenge = post()
            assert challenge.status_code == 428, name
            assert challenge.json["decision"] and challenge.json["consequences"]
            assert challenge.json.get("unasked", False) is unasked, name
            assert post("invented").status_code == 403
            assert post(post().json["decision"], confirm="false").status_code == 403
            assert ran() == before, name
            records.clear()
            assert post(post().json["decision"]).status_code == 200, name
            assert len(ran()) == len(before) + 1
            assert records == (["workspace_unasked", "workspace_started"] if unasked else
                               ["workspace_review", "workspace_accepted", "workspace_started"])
        stopped = ask("halt")()
        assert stopped.status_code == 200, stopped.json


@pytest.mark.parametrize("asking", [True, False])
def test_a_confirmed_command_reads_no_settings_under_the_start_lock(installed, asking):  # noqa: F811
    with switched(installed) as (ask, warn, *_, ran):
        warn(asking)
        post = ask("labelled")
        token = post().json["decision"]
        with no_settings_read_under_the_start_lock(ask.field) as taken:
            assert post(token).status_code == 200
        assert taken and ran() == ["labelled"]


@pytest.mark.parametrize("name", ["labelled", "typed"])
@pytest.mark.parametrize("turned", ["board", "switch"])
def test_an_unasked_command_is_refused_once_what_it_was_read_by_changed(
        installed, name, turned):  # noqa: F811
    with switched(installed) as (ask, warn, chosen, records, ran):
        warn(False)
        post = ask(name)
        token = post().json["decision"]
        if turned == "board":
            chosen[:] = ["board-2"]
        else:
            warn(True)
        reply = post(token)
        assert reply.status_code == 409 and reply.json["stale"], reply.json
        assert ran() == [] and "workspace_started" not in records


#: Every bound command that goes without a question while the warnings are off.
UNASKED = {
    "ble.startSurvey", "broadcast.line", "broadcast.lineIllegal", "broadcast.lineLab",
    "broadcast.transmit", "broadcast.transmitIllegal", "broadcast.transmitLab",
    "console.sendChange", "console.sendIllegal", "console.sendLab", "drive.begin", "hosts.run",
    "inventory.driveStart", "library.resume", "macros.playChange", "macros.playIllegal",
    "macros.playLab", "mesh.send", "rules.add", "rules.enable", "rules.enableIllegal",
    "rules.enableLab", "scanners.check",
    "scanners.close-pairing", "scanners.identify", "scanners.pair", "survey.start", "surveySession.start",
    "terminal.lineChange", "terminal.lineIllegal", "terminal.lineLab",
}


def test_every_command_that_goes_unasked_is_named_here():
    book = bindings.catalogue(routes.ROOT, required={"context.filter"})
    live = {item["id"]: item for item in
            book.registry.snapshot(Access("operator", "browser", {}))["commands"]}
    bound = book.bind(None)
    assert {name for name, item in live.items() if name in bound
            and item["confirmation"] == "required"
            and dispatch.follows_safety(item, bound[name])} == UNASKED
    assert dispatch.ALWAYS_ASKS <= live.keys() & bound.keys()
    # The page words its buttons by the same list.
    script = (routes.ROOT / "kit/tickets.js").read_text("utf-8")
    listed = re.search(r"ALWAYS_ASKS = new Set\(\[(.*?)\]\)", script, re.S)[1]
    assert set(re.findall(r'"([^"]+)"', listed)) == dispatch.ALWAYS_ASKS
