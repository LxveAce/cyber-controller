import hashlib
import json
import logging
import re
import sys
import tomllib
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import pytest
from flask import request
from flask.globals import request_ctx

import build
from src.models.device import Device
from src.ui.web import activity_words
from src.ui.web.workspace.kit import bindings, dispatch, failure_text, routes
from src.ui.web.workspace.kit.decisions import Decisions
from tests.workspace.test_bindings import installed, pair  # noqa: F401
from tests.workspace.test_dispatch import COMMANDS, HOME, INVOKE, bootstrap, factory, sign_in


@pytest.fixture
def live():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        yield client, headers, app.extensions["cc_field"]


def event(client, page, command_id, **data):
    boot = bootstrap(client, page)[1]
    return dict(id=command_id, request=data, revision=boot["revision"],
                documentId=boot["documentId"],
                registryRevision=client.get(COMMANDS).json["revision"])


def test_stop_ignores_stale_or_missing_document(live):
    client, headers, field = live
    body = event(client, HOME, "stop-all")
    field.device_manager.get_device("USB-A").connected = False
    field.limited = Mock(return_value=True)
    calls = []

    def stop():
        calls.append((request.path, request.json))
        return {"results": []}

    with patch.dict(client.application.view_functions, api_broadcast_intent=stop):
        assert client.post(INVOKE, json=body).status_code == 403
        for key in (body["documentId"], "gone"):
            reply = client.post(INVOKE, headers=headers, json=dict(body, documentId=key))
            assert reply.status_code == 200
        assert calls == [("/api/broadcast/intent", {"verb": "stop_all"})] * 2
        field.limited.assert_not_called()


def test_failure_log_holds_no_name_made_at_run_time():
    here = sys.modules[__name__]
    apart = {}
    exec(compile("def job():\n    raise ValueError('heard')\n",
                 str(Path.home() / "job.py"), "exec"), apart)
    exec(compile("def heard_inside():\n    raise ValueError('heard')\n", "heard.py", "exec"),
         vars(here))
    made = type("HomeWiFi5G", (RuntimeError,), {})
    here.HomeWiFi5G = made

    def chain(depth, job):
        try:
            chain(depth - 1, job) if depth else job()
        except Exception as error:
            raise made("heard") from error

    def where(depth, job):
        try:
            chain(depth, job)
        except Exception as error:
            return failure_text.where(error)

    try:
        name = re.escape(__name__)
        outer = rf"RuntimeError\n  {name}:\d+\n  {name}:\d+\nraised while handling\nValueError\n"
        assert re.fullmatch(outer + rf"  {name}:\d+\n  other code\n", where(0, apart["job"]))
        inside = where(0, here.heard_inside)
        assert re.fullmatch(outer + rf"  {name}:\d+\n  {name}:2\n", inside)
        deep = where(9, apart["job"])
        assert deep.count("raised while handling") == 7 and deep.endswith("more omitted\n")
        for held in ("heard", "HomeWiFi", "job", "chain", "where", str(Path.home())):
            assert held not in where(0, apart["job"]) + inside + deep
    finally:
        del here.HomeWiFi5G, here.heard_inside


def test_same_installed_file_under_alias():
    original = bindings.find_spec

    def alias(name):
        spec = original(name)
        return Mock(origin=str(Path(spec.origin).parent) + "/./" + Path(spec.origin).name)

    with patch.object(bindings, "find_spec", alias):
        bindings.catalogue(routes.ROOT)
    with patch.object(bindings, "find_spec", return_value=Mock(origin=__file__)):
        with pytest.raises(ValueError, match="missing installed module"):
            bindings.catalogue(routes.ROOT)


@contextmanager
def temporary(root, *, name="review", classes=("WRITES",), schema=None, text=None):
    pair(root, "review", slug="firmware", page="firmware", classes=list(classes))
    path = root / "pages/devices/firmware/wire-review.json"
    descriptor = json.loads(path.read_text())
    review = "none" if classes in (("READ",), ("STOP",)) else "required"
    descriptor["commands"][0].update(id=name, context=["document"],
                                     requestSchema={"port": "string"} if schema is None else schema,
                                     confirmation=review)
    path.write_text(json.dumps(descriptor))
    declaration = root / "handlers/wire_review.json"
    data = json.loads(declaration.read_text())
    data["bindings"][0]["id"] = name
    if text is not None:
        data["bindings"][0]["freeText"] = text
    declaration.write_text(json.dumps(data))
    declaration.with_suffix(".py").write_text(
        f'def bind(services):\n    return {{"{name}": services.field.example}}\n'
    )
    handler = Mock(spec=[], return_value={"done": True})
    mount = routes.mount

    def mount_package(app, *, services, **kwargs):
        services.field.example = handler
        mount(app, root=root, services=replace(services, required=()), **kwargs)

    with patch.object(routes, "mount", mount_package), factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        field = app.extensions["cc_field"]
        field.audit = Mock()

        def send(**inputs):
            body = event(client, "/work/devices/firmware", name, **inputs)

            def post(decision=None):
                extra = {"X-Workspace-Decision": decision,
                         "X-Workspace-Confirm": "true"} if decision else {}
                return client.post(INVOKE, json=body, headers=headers | extra)
            return post

        yield send, field, handler


def test_board_replaced_on_firmware_page(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        post = send(port="USB-A")
        token = post().json["decision"]
        field.device_manager._firmware_generation["USB-A"] = 9
        assert post(token).status_code == 409
        handler.assert_not_called()


def test_binding_subject_is_rechecked_and_passed_to_handler(installed):  # noqa: F811
    with temporary(installed, schema={"name": "string"}) as (send, _, handler):
        post = send(name="example")
        assert post().status_code == 403
        revision = ["first"]
        handler.subjects = lambda call: tuple(revision)
        old = post().json["decision"]
        revision[0] = "second"
        assert post(old).status_code == 403
        handler.assert_not_called()
        assert post(post().json["decision"]).status_code == 200
        assert handler.call_args.args[0].subjects == ("second",)


def test_unknown_subject_is_refused(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        reply = send(port="absent")()
        assert reply.status_code == 403
        assert "object" in reply.json["error"]
        handler.assert_not_called()


@pytest.mark.parametrize("field", ["command", "literal", "op", "other"])
def test_text_needs_server_classification(installed, field):  # noqa: F811
    schema = {"port": "string", field: "string"}
    with temporary(installed, classes=("READ",),
                   text=[field], schema=schema) as (send, _, handler):
        post = send(port="USB-A", **{field: "example"})
        assert post().status_code == 403
        handler.classify = lambda call: ({"WRITES"}, set())
        assert post().status_code == 403
        handler.classify = lambda call: ({"READ"}, {"lab-only"})
        assert post().status_code == 403
        handler.assert_not_called()
        handler.classify = lambda call: ({"READ"}, set())
        assert post().status_code == 200


def test_wrapped_report_isolated_and_redacted(live):
    client, headers, _ = live
    body = event(client, HOME + "?pane=health", "health.refreshInventory")
    seen = []

    from src.ui.web.workspace.handlers import wire_reports

    fixed = wire_reports.fixed_view

    def check_lease(*args, **kwargs):
        lease = request_ctx._cc_runtime_lease
        result = fixed(*args, **kwargs)
        assert request_ctx._cc_runtime_lease is lease
        return result

    def view():
        seen.append((request.path, request.method, request.query_string, request.data))
        return {"ports": [{"serial_number": "private"}]}

    with patch.dict(client.application.view_functions, inventory_health=view), patch.object(
        wire_reports, "fixed_view", check_lease
    ):
        response = client.post(INVOKE, json=body, headers=headers)
        assert seen == [("/api/health/inventory", "GET", b"", b"")]
        assert response.status_code == 200 and b"private" not in response.data
        assert client.post(INVOKE + "?extra=1", json=body, headers=headers).status_code == 400


def test_release_hides_wrong_methods():
    with factory() as app:
        for client in (app.test_client(), sign_in(app)[0]):
            for path, method in ((COMMANDS, "POST"), (INVOKE, "GET"), (HOME, "POST"),
                                 ("/work/assets/kit/frame.js", "POST"),
                                 ("/api/work/query", "GET"), ("/api/work/state", "DELETE"),
                                 ("/api/work/development", "POST")):
                reply = client.open(path, method=method)
                assert reply.status_code == 404 and "Allow" not in reply.headers


def test_oldest_document_is_evicted_first(live):
    client, _, _ = live
    keys = iter("zyxwv")
    with patch("src.ui.web.workspace.kit.dispatch.secrets", token_urlsafe=lambda n: next(keys)):
        docs = [bootstrap(client)[1]["documentId"] for _ in range(5)]
    for key in docs[1:]:
        assert client.get(COMMANDS, headers={"X-Workspace-Document": key}).status_code == 200
    closed = client.get(COMMANDS, headers={"X-Workspace-Document": docs[0]})
    assert closed.status_code == 409 and closed.json["reopen"] is True


@pytest.mark.parametrize("kind", ["STOP", "READ"])
def test_a_page_closed_by_newer_pages_keeps_only_its_stops(installed, kind):  # noqa: F811
    with temporary(installed, classes=(kind,)) as (send, _, handler):
        oldest = send(port="USB-A")
        for _ in range(4):
            send(port="USB-A")
        reply = oldest()
        if kind == "STOP":
            assert reply.status_code == 200, reply.json
            handler.assert_called_once()
        else:
            assert reply.status_code == 409
            assert reply.json == {"error": "This page was closed because newer pages were "
                                  "opened. Reopen it to continue.", "refused": True,
                                  "reopen": True, "code": "closed", "requestId": ANY}
            handler.assert_not_called()
        # Only the pages closed most recently are kept for their stops.
        for _ in range(4):
            send(port="USB-A")
        forgotten = oldest()
        assert forgotten.status_code == 409 and forgotten.json["reopen"] is True
        assert handler.call_count == (kind == "STOP")


def test_activity_and_start_guards(installed, caplog):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        post = send(port="USB-A")
        field.limited = lambda: True
        assert post().status_code == 429
        field.limited = lambda: False
        assert post("unknown").status_code == 403
        field.starting = lambda: nullcontext(False)
        assert post(post().json["decision"]).status_code == 503
        handler.assert_not_called()
        field.starting = lambda: nullcontext(True)
        def fail(_call):
            try:
                int("Home WiFi 5G")
            except ValueError as error:
                raise RuntimeError("read failed for USB-A password=private") from error

        handler.side_effect = fail
        with caplog.at_level(logging.ERROR):
            failed = post(post().json["decision"])
        assert failed.status_code == 503
        assert failed.json["error"].startswith("Command failed.")
        assert failed.json["reference"] in failed.json["error"]
        assert not failed.json.get("interrupted") and b"read failed" not in failed.data
        logged = "".join(record.getMessage() for record in caplog.records
                         if record.name == dispatch.__name__)
        assert failed.json["reference"] in logged
        assert logged.index("RuntimeError") < logged.index("ValueError")
        assert logged.count(f"  {__name__}:") == 2 and "fail\n" not in logged
        assert str(Path.home()) not in logged and Path(__file__).name not in logged
        for held in ("read failed", "USB-A", "private", "Home WiFi", "invalid literal"):
            assert held not in logged
        actions = {entry.args[0] for entry in field.audit.call_args_list}
        assert {"workspace_review", "workspace_accepted", "workspace_refused",
                "workspace_started", "workspace_failed"} <= actions
        assert actions <= activity_words.load(routes.ROOT.parent / "static/activity_words").keys()


@pytest.mark.parametrize("path", ["/device/USB-A", "/terminal/USB-A",
                                  "/terminal/USB-A?workspace=legacy"])
def test_unwired_alias_keeps_original_view(live, path):
    client, _, _ = live
    assert client.get(path).status_code == 200


def test_only_latest_challenge_is_live():
    decisions = Decisions()
    old = decisions.issue("same")
    new = decisions.issue("same")
    assert decisions.take(old) is None
    assert decisions.accepts(decisions.take(new), "same")


def test_wheel_matches_frozen_assets():
    root = routes.ROOT.parents[2]
    config = tomllib.loads((root.parent / "pyproject.toml").read_text())
    patterns = config["tool"]["setuptools"]["package-data"]["src"]
    files = {path for pattern in patterns for path in root.glob(pattern) if path.is_file()}
    for pattern in config["tool"]["setuptools"]["exclude-package-data"]["src"]:
        files.difference_update(root.glob(pattern))
    frozen, _ = build._workspace_files()
    assert {path for path in files if routes.ROOT in path.parents} == set(frozen)
    assert set((routes.ROOT.parent / "static/activity_words").glob("*.json")) <= files


def test_launcher_explicit_host_and_restricted_fallback():
    from src.ui.web.app import create_desktop_server
    with factory() as app, patch("src.ui.web.app._build_web_runtime",
                                 return_value=(app, None, None)), patch(
        "src.ui.web.server_lifecycle.OwnedWebServer", side_effect=lambda build, *, port: build(port)
    ):
        for host in ("qtwebengine", "webview"):
            create_desktop_server(None, None, None, None, workspace_host=host)
            assert app.extensions["cc_workspace_host"] == host
        create_desktop_server(None, None, None, None)
        assert app.extensions["cc_workspace_host"] == "browser"


@pytest.mark.parametrize("kind", ["READ", "STOP"])
def test_unreviewed_command_uses_current_access(installed, kind):  # noqa: F811
    with temporary(installed, classes=(kind,)) as (send, field, handler):
        post = send(port="USB-A")
        field.device_manager.get_device("USB-B").connected = True
        assert post().status_code == 200
        handler.assert_called_once()
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert post().status_code == 403


@pytest.mark.parametrize("target", ["name", "file", "path", "record"])
def test_port_and_file_require_both_identities(installed, target):  # noqa: F811
    schema = {"port": "string", target: "string"}
    with temporary(installed, schema=schema) as (send, field, handler):
        post = send(port="USB-A", **{target: "record"})
        assert post().status_code == 403
        handler.subjects = lambda call: call.document.objects[:1]
        assert post().status_code == 403
        artifact = installed / "example"
        artifact.write_bytes(b"one")
        handler.subjects = lambda call: (hashlib.sha256(artifact.read_bytes()).hexdigest(),)
        token = post().json["decision"]
        artifact.write_bytes(b"two")
        assert post(token).status_code in (403, 409)
        handler.assert_not_called()
        assert post(post().json["decision"]).status_code == 200
        assert len(handler.call_args.args[0].subjects) == 2


@pytest.mark.parametrize("field", ["op", "literal", "other"])
def test_undeclared_read_text_fails_discovery(installed, field):  # noqa: F811
    with pytest.raises(ValueError, match="freeText"), temporary(
        installed, classes=("READ",), schema={field: "string"}
    ):
        pytest.fail("unclassified input admitted")


def test_handler_releases_start_guard(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        held = []

        @contextmanager
        def starting():
            held.append(True)
            try:
                yield True
            finally:
                held.pop()

        field.starting = starting
        handler.side_effect = lambda call: {"held": bool(held)}
        post = send(port="USB-A")
        assert post(post().json["decision"]).json["result"] == {"held": False}


def test_stale_marker_and_snapshot_refresh(live, installed):  # noqa: F811
    client, headers, field = live
    body = event(client, HOME, "context.filter", expression="connected == true")
    field.device_manager.get_device("USB-B").connected = True
    fresh = client.get(COMMANDS, headers={"X-Workspace-Refresh": "1"}).json
    assert fresh["document"]["revision"] != body["revision"]
    assert fresh["registry"]["revision"] != body["registryRevision"]
    with temporary(installed) as (send, field, _):
        post = send(port="USB-A")
        # Firmware work does not count the app's connection; a board that arrives is a change.
        field.device_manager.get_device("USB-B").connected = True
        assert post().status_code == 428
        field.device_manager.add_device(Device("USB-C", firmware="demo"))
        assert post().json["stale"] is True


def test_conflict_keeps_service_reason_and_strips_headers(live):
    client, headers, _ = live
    body = event(client, HOME + "?pane=health", "health.refresh")
    seen = []

    def view():
        seen.append(request.headers.get("X-Override"))
        return {"error": "Resource is busy."}, 409

    with patch.dict(client.application.view_functions, inventory_health=view):
        reply = client.post(INVOKE, json=body, headers=headers | {"X-Override": "outside"})
        assert seen == [None]
        assert reply.status_code == 409 and reply.json["error"] == "Resource is busy."
        assert not reply.json.get("stale")


def test_a_confirmed_command_turned_away_by_the_door_says_refused(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        post = send(port="USB-A")
        decision = post().json["decision"]
        field.limited = lambda: True
        limited = post(decision)
        assert (limited.status_code, limited.json["refused"]) == (429, True)
        handler.assert_not_called()


def test_refusal_logging_obeys_limit(live):
    client, headers, field = live
    body = event(client, HOME, "context.filter", expression="connected == true")
    field.audit = Mock()
    field.limited = lambda: True
    client.post(INVOKE, json=dict(body, extra=True),
                headers=headers | {"X-Workspace-Decision": "unknown"})
    field.audit.assert_not_called()


def test_preflight_errors_are_refusals(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        handler.subjects = Mock(side_effect=ValueError("sensitive"))
        reply = send(port="USB-A")()
        assert reply.status_code == 403 and reply.json["refused"]
        assert "unknown" not in reply.json["error"].lower()
        handler.assert_not_called()


def test_confirmed_event_identifies_board(installed):  # noqa: F811
    with temporary(installed) as (send, field, handler):
        post = send(port="USB-A")
        post(post().json["decision"])
        receipt = next(c for c in field.audit.call_args_list if c.args[0] == "workspace_accepted")
        assert receipt.kwargs["subjects"] == handler.call_args.args[0].subjects
        assert receipt.kwargs["subjects"]


def test_no_target_is_needed_for_empty_input(installed):  # noqa: F811
    with temporary(installed, schema={}) as (send, _, handler):
        post = send()
        assert post(post().json["decision"]).status_code == 200
        assert handler.call_args.args[0].subjects == ()


def test_revoked_document_returns_json_before_dispatch(live):
    client, headers, _ = live
    body = event(client, HOME, "context.filter", expression="connected == true")
    with client.session_transaction() as session:
        session["user"] = "different user"
    reply = client.post(INVOKE, json=body, headers=headers)
    assert reply.status_code == 403 and reply.json["refused"]
    assert reply.json["error"] and not reply.json.get("interrupted")


def test_existing_stop_view_receives_required_csrf_only(live):
    client, headers, field = live
    field.limited = Mock(return_value=True)
    reply = client.post(INVOKE, json={"id": "stop-all"},
                        headers=headers | {"X-Override": "ignored"})
    assert reply.status_code == 503 and "device layer" in reply.json["error"]
    field.limited.assert_not_called()
