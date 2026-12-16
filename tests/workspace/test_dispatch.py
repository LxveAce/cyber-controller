import json
import re
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from src.ui.web.app import create_app
from src.ui.web.field_wiring import FieldContext
from src.ui.web.workspace.kit import dispatch, query, routes
from tests.workspace.test_bindings import installed, pair  # noqa: F401

HOME = "/work/devices/inventory"
INVOKE = "/api/work/invoke"
COMMANDS = "/api/work/commands"
TABLE = query.Table(1, 7, "value", [
    dict(id="value", label="Value", type="number", unit=None, cardinality="one", nullable=False),
], [{"value": i, "private": "withhold"} for i in range(4)])


class OfflineField(FieldContext):
    def service(self, name):
        return None


@contextmanager
def factory():
    with patch("src.security.win_acl._run_icacls", return_value=False):
        app, _ = create_app(*(MagicMock() for _ in range(4)), desktop_token="one-use",
                            host_shell_loopback=True, field=OfflineField)
    try:
        yield app
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def sign_in(app):
    client = app.test_client()
    assert client.get("/desktop-auth?token=one-use").status_code == 302
    with client.session_transaction() as session:
        headers = {"X-CSRF-Token": session["csrf"]}
    return client, headers


def connect(app, tmp_path, *, root=routes.ROOT, enabled=True, decisions=None):
    field = app.extensions["cc_field"]
    state = [dispatch.Document(TABLE.revision, "grid", ("row-1",), TABLE)]
    services = dispatch.Services(field, role=lambda: "operator", storage=tmp_path,
                                 decisions=decisions,
                                 document=lambda *_: state[0])
    routes.mount(app, requires_auth=field.requires_auth, render=None, services=services,
                 enabled=lambda: enabled, authorize=lambda *_: True, resolve_port=None, root=root)
    return state


def bootstrap(client):
    response = client.get(HOME)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    config = re.search(r'id="workspace-config"[^>]*>(.*?)</script>', html, re.S)[1]
    boot, modules = json.loads(config)
    return html, boot, modules


def test_factory_default_exposes_nothing(tmp_path):
    for registered in [False, True]:
        with factory() as app:
            if registered:
                connect(app, tmp_path, enabled=False)
            client, headers = sign_in(app)
            for path in (HOME, COMMANDS, "/api/work/routes", "/work/assets/kit/routes.js",
                         dispatch.persistence.CONTRACT["path"]):
                assert client.get(path).status_code == 404
            for path in (INVOKE, "/api/work/query"):
                assert client.post(path, headers=headers, json={}).status_code == 404


def test_real_session_display_and_access_changes(tmp_path):
    with factory() as app:
        state = connect(app, tmp_path)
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
                     request={"expression": "value >= 2"})

        def submit(**changes):
            return client.post(INVOKE, json=event | changes, headers=headers)

        assert client.post(INVOKE, json=event).status_code == 403
        result = submit().json["result"]
        assert result["page"] == [{"value": 2}, {"value": 3}]
        smaller = submit(request={"expression": "value < 1"})
        assert smaller.json["result"]["page"] == [{"value": 0}]
        assert "Not available in this build" in submit(id="help.guide", request={}).json["error"]
        for changes in [dict(module="other"), dict(request={"path": "other"}),
                        dict(documentId="unknown"), dict(revision=True),
                        dict(registryRevision="old")]:
            assert submit(**changes).status_code == 409
        original = state[0]
        for change in (dict(revision=8), dict(objects=("row-2",)), dict(context="tree")):
            state[0] = replace(original, **change)
            assert submit().status_code == 409
        state[0] = original
        with client.session_transaction() as session:
            session["user"] = "someone else"
        assert submit().status_code == 403


class Decisions:
    def issue(self, key):
        self.key = key
        return "fresh"

    def consume(self, token, key):
        saved, self.key = self.key, None
        return token == "fresh" and saved == key


@pytest.mark.parametrize("available", [True, False])
def test_review_is_specific_and_consumed(installed, available):  # noqa: F811
    pair(installed, "review", classes=["WRITES", "SHARES"])
    path = installed / "pages/devices/inventory/wire-review.json"
    data = json.loads(path.read_text())
    data["commands"][0].update(context=["grid"], requestSchema={"value": "integer"})
    path.write_text(json.dumps(data))
    with factory() as app:
        connect(app, installed, root=installed, decisions=Decisions() if available else None)
        client, headers = sign_in(app)
        _, boot, _ = bootstrap(client)
        event = dict(id="review", registryRevision=client.get(COMMANDS).json["revision"],
                     documentId=boot["documentId"], revision=7, request={"value": 1})

        def submit(token=None, value=1):
            event["request"]["value"] = value
            extra = {"X-Workspace-Decision": token} if token else {}
            return client.post(INVOKE, json=event, headers=headers | extra)

        if not available:
            assert submit().status_code == 403
            assert submit("invented").status_code == 403
            return
        assert submit().status_code == 428
        assert submit("fresh", 2).status_code == 403
        decision = submit().json["decision"]
        assert submit(decision).json["result"] == {"value": "review"}
        assert submit(decision).status_code == 403
