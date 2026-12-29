import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from src.core import resources
from src.ui.web.workspace.handlers import local_guide as guide
from src.ui.web.workspace.kit import commands
from src.version import __version__
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_appearance import workspace

ROOT = Path(__file__).resolve().parents[2]
TITLES = ["Workspace guide", "How-to", "User Guide", "Recon guide", "Terms of service and use"]


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_browse_installed_documents(tmp_path, role):
    with workspace(tmp_path) as (_, client, headers):
        if role == "viewer":
            headers["X-Forwarded-For"] = "192.0.2.1"
        _, boot, _ = bootstrap(client, "/work/settings/help", headers=headers)
        assert boot["role"] == role
        book = client.get(COMMANDS, headers=headers).json
        assert "offlineGuide.read" in {item["id"] for item in book["commands"]}
        event = dict(id="offlineGuide.read", request={"find": None, "section": None},
                     documentId=boot["documentId"], revision=boot["revision"],
                     registryRevision=book["revision"])
        response = client.post(INVOKE, json=event, headers=headers)
        assert response.status_code == 200, response.json
        result = response.json["result"]
        rows = result["matches"]
        assert result["build"] == __version__
        assert list(dict.fromkeys(row["document"] for row in rows)) == TITLES
        assert len(rows) == len({row["id"] for row in rows}) < 400
        assert all(guide.SECTION_ID.fullmatch(row["id"]) for row in rows)
        assert result["status"] == f"{len(rows)} passages in 5 documents."
        assert rows[0]["id"] == "guide.0"
        assert result["title"] == rows[0]["heading"] == "Workspace guide"
        assert result["passage"].startswith("# Workspace guide")
        assert result["credits"] == [] and result["licence"] == ""


def reading(find=None, section=None):
    request = commands.parse(guide.read, {"find": find, "section": section}, None)
    return guide.read.fn(None, request)


def test_headings_preserve_every_line_and_ignore_fenced_examples():
    preface = "Preface\r\n# Repeated\r\n### Smaller\r\n"
    examples = "  ````python\n## Example\n```\n## Still fenced\n````\n~~~\n# Also fenced\n~~~~\n"
    second = "## Repeated ##\nlast line"
    assert guide.sections("howto", preface + examples + second) == [
        guide.Section("howto.0", "Repeated", preface + examples),
        guide.Section("howto.1", "Repeated", second),
    ]
    assert guide.sections("user", "No heading") == [
        guide.Section("user.0", "User Guide", "No heading")]


@pytest.fixture
def documents(monkeypatch):
    texts = {
        "guide": ("# Opening\nHillside\n## Opening\n"
                  + "ß" * 200 + "Straße [x].*? hillside " + "z" * 200 + "\n"),
        "howto": "Hillside too\n",
        "user": "  \nFirst line\nLast line",
        "recon": "Another page",
        "terms": "# Conditions\nBody",
    }
    monkeypatch.setattr(guide, "read_bundled", texts.__getitem__)
    return texts


def test_browse_skips_only_the_section_heading(documents):
    documents["guide"] = "# Opening\n\nFirst line\n## Second\n### Detail\n## Last\n"
    result = reading()
    assert [row.excerpt for row in result.matches[:3]] == ["First line", "### Detail", ""]
    assert result.passage == "# Opening\n\nFirst line\n"
    assert reading("opening").matches[0].excerpt == "# Opening"


def test_literal_search_and_selection(documents):
    for query, hit in (("  STRASSE  ", "Straße"), ("[x].*?", "[x].*?")):
        row, = reading(query).matches
        assert row.id == "guide.1"
        assert hit in row.excerpt and len(row.excerpt) <= 140
    assert [r.id for r in reading("opening").matches] == ["guide.0", "guide.1"]
    assert reading("   ").matches[3].excerpt == "First line"
    found = reading("HiLlSiDe", "guide.1")
    assert found.status == "3 passages match."
    assert [r.id for r in found.matches] == ["guide.0", "guide.1", "howto.0"]
    assert [r.open.current for r in found.matches] == [False, True, False]
    assert "Straße" in found.passage
    assert found.matches[1].open == guide.read.select(section="guide.1", current=True, label="Read")
    assert reading("too", "guide.1").passage == documents["howto"]
    assert reading("hillside", "user.99").matches[0].open.current
    assert found.browse == guide.read.select(section=None, label="Browse guides")
    assert reading(**found.browse.fixed).matches[0].open.current
    none = reading("absent-word", "guide.1")
    assert none.title == none.passage == ""
    assert none.matches == []
    assert none.status == "No passage found. Clear the search to browse."


def test_excerpt_keeps_the_first_hit_and_its_full_folded_length(documents):
    documents["guide"] = "Preface hit\n# First hit\n" + "x" * 30 + "s" * 140 + "z" * 20
    assert reading("hit").matches[0].excerpt == "Preface hit"
    assert reading("ß" * 70).matches[0].excerpt == "s" * 140


@pytest.mark.parametrize("section", ["workspace.0", "guide.100", "guide/1", "about.0"])
def test_only_local_section_keys_are_accepted(section):
    with pytest.raises(commands.Refused):
        reading(section=section)


def test_search_length():
    reading("a" * 100)
    for text in ("", "a" * 101):
        with pytest.raises(commands.Refused):
            reading(text)


@pytest.mark.parametrize("kind,title", zip(("guide", "howto", "user", "recon", "terms"), TITLES))
@pytest.mark.parametrize("fault", [FileNotFoundError, PermissionError, b"\xff", b"", b"  \n"])
def test_one_unavailable_document_leaves_the_others_readable(monkeypatch, kind, title, fault):
    original = guide.read_bundled

    def read(name):
        if name != kind:
            return original(name)
        if isinstance(fault, bytes):
            return fault.decode("utf-8")
        raise fault

    monkeypatch.setattr(guide, "read_bundled", read)
    result = reading(section=f"{kind}.0")
    assert f"The {title} is not in this copy of the app." in result.status
    assert "in 4 documents." in result.status
    assert {row.document for row in result.matches} == set(TITLES) - {title}
    assert result.matches[0].open.current


def test_about_lists_the_workspace_credits_and_installed_notice(documents):
    result = reading("absent-word", "about")
    assert result.title == "About Cyber Controller"
    assert "Cyber Controller" in result.passage and __version__ in result.passage
    assert ("Workspace parts only. Firmware, tools and libraries keep their own licences. "
            "Their authors do not endorse Cyber Controller.") in result.passage
    assert result.about == guide.read.select(section="about", current=True,
                                             label="About and licence")
    assert result.licence == (ROOT / "LICENSE").read_text(encoding="utf-8")
    app, flask, server, client = result.credits
    credits = (ROOT / "CREDITS.md").read_text(encoding="utf-8").splitlines()
    assert any(app.author in line and app.component in line for line in credits)
    assert app.author in result.passage and result.licence.startswith(app.licence + " License")
    for row in (flask, server):
        assert any(line.startswith(f"| {row.component} | {row.author} |") and
                   line.endswith(f"| {row.licence} |") for line in credits)
    assert client.component == "Bundled Socket.IO client"
    assert any(client.author in line and f"{client.licence}-licensed browser client" in line
               for line in credits)
    assert len({row.use for row in result.credits if row.use}) == 4
    for query in ("Pallets", "Miguel Grinberg", "INFRINGEMENT", "SOFTWARE."):
        hit = reading(query)
        assert hit.matches[-1].id == "about"
        assert query.casefold() in hit.matches[-1].excerpt.casefold()
        assert hit.licence == result.licence
    documents["user"] = "Pallets"
    assert [row.id for row in reading("pallets").matches] == ["user.0", "about"]


def test_only_the_notice_of_this_copy_is_shown(tmp_path, monkeypatch, documents):
    frozen = tmp_path / "frozen"
    share = tmp_path / "target/share/cyber-controller"
    frozen.mkdir()
    share.mkdir(parents=True)
    copyright_line = "Copyright (c) 2026 LxveAce\n"
    for folder in (frozen, share):
        (folder / "LICENSE").write_text(copyright_line + folder.name, encoding="utf-8")
    with monkeypatch.context() as bundle:
        bundle.setattr(sys, "_MEIPASS", str(frozen), raising=False)
        bundle.setattr(sys, "frozen", True, raising=False)
        assert reading(section="about").licence == copyright_line + "frozen"
    target = tmp_path / "target"
    monkeypatch.setattr(resources, "_base_dir", lambda: target)
    assert reading(section="about").licence == copyright_line + "cyber-controller"
    (target / "LICENSE").write_text("Copyright (c) Example\nThanks to LxveAce", encoding="utf-8")
    for folder in (target, tmp_path / "absent"):
        monkeypatch.setattr(resources, "_base_dir", lambda: folder)
        result = reading(section="about")
        assert result.licence == "" and len(result.credits) == 4
        assert "The full licence is not in this copy of the app." in result.status
        assert not reading("Thanks to LxveAce").matches


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    root = Path(os.environ["CC_ISO_HOME"])
    assert root.resolve() == Path.home().resolve()
    sample = ("# First\nBookmark <img src=x> [link](https://example.invalid)\n"
              "## Second\nBookmark again\n## Last\nReplacement text\n")
    original = guide.read_bundled

    def bundled(kind):
        return sample if kind == "user" else original(kind)

    with workspace(root) as (app, client, _), patch.object(guide, "read_bundled", bundled):
        app.extensions["cc_field"].device_manager._devices.clear()
        for line in sys.stdin:
            print(json.dumps(respond(client, json.loads(line))), flush=True)
