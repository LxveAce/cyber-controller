import json
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, request

from src.ui.web.workspace.kit import registry

URL = "/api/work/commands"
ACCESS = registry.Access("operator", "browser", {"selected": True, "saved": True})


def command(**changes):
    return {
        "id": "file.share",
        "label": "Share report",
        "page": "sharing",
        "menuPath": ["File", "Share report"],
        "shortcut": "Ctrl+K",
        "dangerClass": ["SHARES"],
        "qualifiers": [],
        "prerequisites": [
            {"capability": "selected", "equals": True, "reason": "Select a report."},
            {"capability": "saved", "equals": True, "reason": "Save the report."},
        ],
        "roles": ["operator"],
        "hosts": ["browser", "webview"],
        "context": ["document"],
        "handler": "report.share",
        "requestSchema": {"report": "string", "count": "integer"},
        "confirmation": "required",
        "outputs": [{"type": "receipt", "redact": ["report"]}],
        **changes,
    }


def from_bundles(bundles):
    return registry.Registry(
        bundles,
        pages={"sharing", "help"},
        handlers={"report.share", "help.open"},
        roles={"operator", "viewer"},
        contexts={"document", "grid"},
        capabilities={"selected", "saved"},
    )


def build(*commands):
    return from_bundles([{"version": 1, "commands": [item]} for item in commands])


def test_registered_manifest():
    bundles = registry.load_manifests({"kit/registry.json"})
    view = from_bundles(bundles).snapshot(ACCESS)
    assert view["commands"] == bundles[0]["commands"]
    assert view["commands"][0]["dangerClass"] == ["READ"]
    assert registry.load_manifests(set()) == []
    with pytest.raises(ValueError):
        registry.load_manifests({"../registry.json"})


def test_manifest_cannot_replace_a_field_with_a_second_value(monkeypatch):
    def duplicate_field(path, encoding):
        assert path.name == "registry.json"
        return '{"dangerClass":["WRITES"],"dangerClass":["READ"]}'

    monkeypatch.setattr(Path, "read_text", duplicate_field)
    with pytest.raises(ValueError, match="duplicate manifest field"):
        registry.load_manifests({"kit/registry.json"})


@pytest.mark.parametrize("version", [True, 0, 3, "1", "2", 2.0])
def test_reject_unknown_bundle_versions(version):
    with pytest.raises(ValueError):
        from_bundles([{"version": version, "commands": [command()]}])


KINDS = json.loads((Path(__file__).parent / "kinds.json").read_text("utf-8"))


@pytest.mark.parametrize("row", KINDS["manifest"], ids=lambda row: row["kind"])
def test_a_kind_is_allowed_by_the_bundle_version_alone(row):
    item = command(requestSchema={"value": row["kind"]}, outputs=[])
    for version in (1, 2):
        if row[f"v{version}"]:
            assert from_bundles([{"version": version, "commands": [item]}])
        else:
            with pytest.raises(ValueError, match="requestSchema"):
                from_bundles([{"version": version, "commands": [item]}])


@pytest.mark.parametrize("row", KINDS["values"], ids=lambda row: f"{row['kind']}={row['value']}")
def test_a_value_is_judged_by_its_kind(row):
    assert registry.KINDS[row["kind"]](row["value"]) is row["accepts"]
    item = command(requestSchema={"value": row["kind"]}, prerequisites=[])
    book = from_bundles([{"version": 2, "commands": [item]}])
    event = {"id": item["id"], "registryRevision": book.snapshot(ACCESS)["revision"],
             "documentId": "draft", "revision": 3, "request": {"value": row["value"]}}
    current = dict(access=ACCESS, context="document", document_id="draft", revision=3)
    if row["accepts"]:
        assert book.resolve(event, **current) == item
    else:
        with pytest.raises(ValueError, match="request"):
            book.resolve(event, **current)


def test_the_snapshot_says_version_2_only_when_a_command_needs_it():
    plain = command(prerequisites=[])
    listed = command(id="file.list", menuPath=["File", "List"], shortcut=None, context=["grid"],
                     prerequisites=[], requestSchema={"rows": "list"})
    assert from_bundles([{"version": 2, "commands": [plain]}]).snapshot(ACCESS)["version"] == 1
    both = from_bundles([{"version": 1, "commands": [plain]},
                         {"version": 2, "commands": [listed]}])
    assert both.snapshot(ACCESS)["version"] == 2
    viewer = registry.Access("viewer", "browser", {})
    assert both.snapshot(viewer) == {**both.snapshot(viewer), "version": 1, "commands": []}


def test_stop_shortcut_cannot_be_claimed_by_a_focused_stop():
    stop = command(menuPath=["Run", "STOP ALL"], dangerClass=["STOP"], confirmation="none",
                   shortcut="Ctrl+Shift+F12", context=["global"], prerequisites=[])
    assert build(stop).snapshot(ACCESS)["commands"] == [stop]
    with pytest.raises(ValueError):
        build(stop | {"context": ["document"]})


def test_changed_classification_invalidates_old_event_and_preserves_qualifiers():
    item = command(dangerClass=["SHARES", "TX"], qualifiers=["lab-only", "illegal-tx"])
    book = build(item)
    event = {"id": item["id"], "registryRevision": build(command()).snapshot(ACCESS)["revision"],
             "documentId": "sample", "revision": 1, "request": {"report": "a", "count": 1}}
    current = dict(access=ACCESS, context="document", document_id="sample", revision=1)
    with pytest.raises(ValueError, match="stale registry"):
        book.resolve(event, **current)
    event["registryRevision"] = book.snapshot(ACCESS)["revision"]
    assert book.resolve(event, **current) == item


def test_route_authenticates_before_access_and_filters_every_request():
    app = Flask(__name__)
    current = []

    def require_auth(view):
        @wraps(view)
        def wrapped():
            if request.headers.get("X-Test") != "signed-in":
                return "", 401
            return view()

        return wrapped

    item = command()
    book = build(item)
    registry.register(app, requires_auth=require_auth, registry=book, access=lambda: current[0])
    item["dangerClass"].clear()
    client = app.test_client()
    assert client.get(URL).status_code == 401
    current.append(ACCESS)
    headers = {"X-Test": "signed-in"}
    response = client.get(URL, headers=headers)
    assert response.status_code == 200
    assert response.cache_control.no_store
    assert response.json["version"] == 1
    assert response.json["commands"] == [command()]
    assert client.post(URL, headers=headers).status_code == 405
    for role, host in [("viewer", "browser"), ("operator", "qtwebengine")]:
        current[0] = registry.Access(role, host, {})
        denied = client.get(URL + "?role=operator&host=browser", headers=headers)
        assert denied.json["commands"] == []
        assert "report" not in denied.text
        assert denied.json["revision"] != response.json["revision"]


@pytest.mark.parametrize("field", list(command()))
def test_every_field_required(field):
    item = command()
    del item[field]
    with pytest.raises(ValueError):
        build(item)


@pytest.mark.parametrize("changes", [
    {"dangerClass": []}, {"dangerClass": ["CUSTOM"]}, {"dangerClass": ["TX", "READ"]},
    {"dangerClass": ["STOP", "ADMIN"]}, {"dangerClass": ["TX", "TX"]},
    {"dangerClass": ["READ"], "confirmation": "none", "qualifiers": ["lab-only"]},
    {"qualifiers": ["unknown"]}, {"confirmation": "none"}, {"page": "unknown"},
    {"handler": "missing"}, {"hosts": ["desktop"]}, {"roles": []}, {"roles": ["other"]},
    {"context": ["other"]}, {"menuPath": ["More", "Share"]}, {"menuPath": ["File"]},
    {"shortcut": "Ctrl+Alt+Other"}, {"shortcut": "Ctrl+Shift+F12"},
    {"requestSchema": {"report": "any"}}, {"outputs": [{"type": "receipt"}]},
    {"script": "fallback"}, {"label": " "}, {"prerequisites": ["selected"]},
    {"prerequisites": [{"capability": "saved", "equals": 1, "reason": "Save."}]},
    {"prerequisites": [{"capability": "unknown", "equals": True, "reason": "Save."}]},
])
def test_reject_invalid_manifest(changes):
    with pytest.raises(ValueError):
        build(command(**changes))


def test_duplicate_across_extensions_and_context_ownership():
    second = command(id="other", menuPath=["File", "Other"], context=["grid"])
    for changes in ({"id": "file.share"}, {"menuPath": ["File", "share report"]},
                    {"context": ["document"]}, {"context": ["global"]}):
        with pytest.raises(ValueError):
            build(command(), second | changes)
    assert len(build(command(), second).snapshot(ACCESS)["commands"]) == 2
    assert build(command(), second).snapshot(ACCESS) == build(second, command()).snapshot(ACCESS)


def test_first_unmet_condition_and_snapshot_isolation():
    book = build(command())
    for caps, reason in [({}, "Select a report."), ({"selected": 1}, "Select a report."),
                         ({"selected": True}, "Save the report.")]:
        view = book.snapshot(registry.Access("operator", "browser", caps))
        assert view["disabled"] == {"file.share": reason}
    view["commands"][0]["dangerClass"].clear()
    assert book.snapshot(ACCESS)["commands"] == [command()]


def test_resolve_checks_current_access_revision_focus_and_typed_fields():
    book = build(command())
    event = {"id": "file.share", "registryRevision": book.snapshot(ACCESS)["revision"],
             "documentId": "draft", "revision": 3, "request": {"report": "sample", "count": 1}}

    def resolve(access=ACCESS, context="document", **changes):
        return book.resolve(event | changes, access=access, context=context,
                            document_id="draft", revision=3)

    assert resolve() == command()
    for access in (registry.Access("viewer", "browser", {}),
                   registry.Access("operator", "qtwebengine", {}),
                   registry.Access("operator", "browser", {})):
        with pytest.raises(ValueError, match="unavailable command"):
            resolve(access, registryRevision=book.snapshot(access)["revision"])
    for changes in [
        {"id": "unknown"}, {"revision": 2}, {"revision": 3.0}, {"documentId": "other"},
        {"registryRevision": "old"}, {"context": "grid"}, {"request": {}},
        {"request": {"report": "sample", "count": True}}, {"handler": "other"},
        {"request": {**event["request"], "extra": False}},
        {"access": registry.Access("operator", "browser", {})},
        {"access": registry.Access("viewer", "browser", {})},
        {"access": registry.Access("operator", "qtwebengine", {})},
    ]:
        with pytest.raises(ValueError):
            resolve(**changes)
