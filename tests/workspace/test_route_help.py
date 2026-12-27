"""Read installed Help topics through the signed-in workspace."""

from pathlib import Path

import pytest

from src.core import legal
from src.ui.web import help_api
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

PAGE = "/work/settings/help"
DOCS = Path(__file__).resolve().parents[2] / "docs"
DOCUMENTS = {
    "help.guide": "WORKSPACE_GUIDE.md",
    "help.howto": "HOWTO.md",
    "help.recon": "RECON.md",
    "help.user": "USER_GUIDE.md",
    "help.terms": None,
}
LOCAL = {"help.parity", "help.shortcuts", "help.layout", "help.credits", "help.about"}
REPORTS = {"help.support", "help.report", "help.save", "help.copy", "help.issue"}


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_help_catalogue(tmp_path, role):
    with workspace(tmp_path) as (_, client, headers):
        if role == "viewer":
            headers["X-Forwarded-For"] = "192.0.2.1"
        _, boot, _ = bootstrap(client, PAGE, headers=headers)
        assert boot["role"] == role
        book = client.get(COMMANDS, headers=headers).json
        available = {item["id"] for item in book["commands"]}
        disabled = book["disabled"]
        hidden = {"help.save", "help.issue"} if role == "viewer" else set()
        assert REPORTS - available == hidden
        assert "help.support" not in disabled
        for name in REPORTS - hidden - {"help.support"}:
            assert disabled.get(name) == ("Use local-only mode on this computer." if role == "viewer" else None)
        assert not (DOCUMENTS.keys() | LOCAL) - (available - disabled.keys())


@pytest.fixture
def desk(tmp_path):
    with workspace(tmp_path) as (_, client, headers):
        _, boot, _ = bootstrap(client, PAGE)
        book = client.get(COMMANDS).json

        def read(name):
            event = dict(id=name, request={}, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=book["revision"])
            return client.post(INVOKE, json=event, headers=headers)

        yield client, read, {item["id"]: item["label"] for item in book["commands"]}


def test_each_command_returns_its_own_topic(desk):
    client, read, labels = desk
    for name in DOCUMENTS.keys() | LOCAL:
        if name == "help.terms":
            expected = legal.terms_markdown()
        elif name in DOCUMENTS:
            expected = (DOCS / DOCUMENTS[name]).read_text(encoding="utf-8")
        else:
            expected = "Settings > Help shows this topic."
        response = read(name)
        assert response.status_code == 200, (name, response.json)
        assert response.json["result"] == {"kind": "helpText", "title": labels[name], "text": expected}
        if name in DOCUMENTS and name != "help.user":
            assert client.get("/api/help/" + name.split(".")[1]).get_data(as_text=True) == expected
    assert client.get("/api/help/user").status_code == 404
    with pytest.raises(KeyError):
        help_api.read_bundled("about")


@pytest.mark.parametrize("damaged", [False, True])
def test_one_unavailable_document_leaves_the_rest_readable(desk, tmp_path, monkeypatch, damaged):
    client, read, _ = desk
    bad = tmp_path / "HOWTO.md"
    if damaged:
        bad.write_bytes(b"\xff")
    original = help_api.resource_path
    monkeypatch.setattr(help_api, "resource_path", lambda folder, file:
                        bad if file == bad.name else original(folder, file))
    with pytest.raises(UnicodeDecodeError if damaged else FileNotFoundError):
        help_api.read_bundled("howto")
    response = read("help.howto")
    assert response.status_code == 503
    assert response.json["error"] == "This document is not in this copy of the app."
    assert client.get("/api/help/howto").status_code == 503
    for name in DOCUMENTS.keys() - {"help.howto"}:
        assert read(name).status_code == 200, name
