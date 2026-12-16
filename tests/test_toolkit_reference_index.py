from dataclasses import replace
from datetime import date

import pytest

from src.core.toolkit.reference_index import ReferenceEntry, ReferenceIndex, ReferenceMatch


TODAY = date(2026, 5, 31)
BOARD = ReferenceEntry(
    kind="board",
    name="Juniper Mini",
    description="Measures light levels at a desk.",
    source_url="https://docs.example.org/mini#pinout",
    support="device",
    prerequisites=("USB-C cable",),
    revision="B1",
    revision_verified=True,
    evidence_date=date(2026, 5, 1),
    licence_url="https://rights.example.org/mini/LICENSE",
    licence_verified=True,
)
PLUS = replace(
    BOARD,
    name="Juniper Mini Plus",
    source_url="https://docs.example.org/plus",
    revision="B10",
    evidence_date=date(2026, 4, 30),
    licence_url="https://rights.example.org/plus/LICENSE",
    licence_verified=False,
)
STAND = ReferenceEntry(
    kind="accessory",
    name="Juniper Stand",
    description="Tilts the sensor toward the ceiling.",
    source_url="https://docs.example.org/stand",
)


def test_similar_names_preserve_provenance_and_report_independent_issues():
    index = ReferenceIndex([BOARD, PLUS, STAND])
    results = index.search(" MINI  juniper ", revision="b1", as_of=TODAY, max_age_days=30)
    assert results == (
        ReferenceMatch(BOARD, ()),
        ReferenceMatch(PLUS, ("wrong_revision", "stale_evidence", "unverified_licence")),
    )
    assert index.search("ceiling accessory", as_of=TODAY, max_age_days=30) == (
        ReferenceMatch(STAND, ("undated_evidence", "unverified_licence")),
    )
    assert STAND.support == "unknown"
    assert index.search("mini stand", as_of=TODAY, max_age_days=30) == ()


def test_same_name_records_and_unverified_revisions_are_never_merged():
    tentative = replace(BOARD, revision_verified=False)
    missing = replace(tentative, revision=None)
    newer = replace(BOARD, revision="C")
    index = ReferenceIndex([tentative, missing, newer])
    assert index.search("Mini", revision="B1", as_of=TODAY, max_age_days=30) == (
        ReferenceMatch(tentative, ("unverified_revision",)),
        ReferenceMatch(missing, ("unverified_revision",)),
        ReferenceMatch(newer, ("wrong_revision",)),
    )


@pytest.mark.parametrize("query", [
    "docs.example.org/mini#pinout", "rights.example.org/mini", "cable B1",
    "2026-05-01", "device light", "USB-C",
])
def test_metadata_is_searchable(query):
    index = ReferenceIndex([BOARD, STAND])
    assert index.search(query, as_of=TODAY, max_age_days=30) == (ReferenceMatch(BOARD, ()),)


def test_future_evidence_is_not_current():
    index = ReferenceIndex([BOARD])
    assert index.search("", as_of=date(2026, 4, 30), max_age_days=30) == (
        ReferenceMatch(BOARD, ("future_evidence",)),
    )


@pytest.mark.parametrize("support", ["native", "library", "external", "device", "unknown"])
def test_tool_support_is_supplied_without_discovery_or_execution(monkeypatch, support):
    def unexpected(*args, **kwargs):
        pytest.fail("A reference must never probe, open or run anything")

    monkeypatch.setattr("shutil.which", unexpected)
    monkeypatch.setattr("subprocess.Popen", unexpected)
    monkeypatch.setattr("webbrowser.open", unexpected)
    monkeypatch.setattr("socket.getaddrinfo", unexpected)
    tool = ReferenceEntry(
        kind="tool",
        name="Shade Reader",
        description="Plots brightness from a saved table.",
        prerequisites=("Python 3.12", "Table reader"),
        source_url="https://guide.example.org/shade",
        support=support,
    )
    index = ReferenceIndex([tool])
    (result,) = index.search("python brightness", as_of=TODAY, max_age_days=30)
    assert result.entry == tool
    assert result.entry.support == support
    assert result.issues == ("undated_evidence", "unverified_licence")


@pytest.mark.parametrize("field", ["source_url", "licence_url"])
@pytest.mark.parametrize("link", [
    "javascript:print(1)", "data:text/plain,hello", "file:///notes", "//docs.example.org",
    "https://@docs.example.org", "https:///missing", "https://docs.example.org/\nrun",
    "https://docs.example.org/%0a", "https://docs.example.org/;echo",
    "https://docs.example.org/setup.EXE#readme", "", False,
])
def test_only_passive_document_citations_are_accepted(field, link):
    with pytest.raises(ValueError, match="citation"):
        replace(BOARD, **{field: link})


@pytest.mark.parametrize("fields", [
    {"name": "<a href='link'>name</a>"},
    {"description": "See https://docs.example.org"},
    {"description": "[help](javascript:open())"},
    {"description": "python sample.py"},
    {"description": "/bin/sample"},
    {"description": "tool --install"},
    {"revision": "B1 && echo ready"},
    {"prerequisites": ("pip install reader",)},
    {"prerequisites": ("$(example)",)},
    {"prerequisites": ("reader.exe",)},
])
def test_commands_and_embedded_links_are_rejected(fields):
    with pytest.raises(ValueError, match="plain reference text"):
        replace(BOARD, **fields)


def test_entries_have_no_command_field():
    with pytest.raises(TypeError):
        replace(BOARD, command="reader")
    with pytest.raises(ValueError, match="reference entry"):
        ReferenceIndex([{"command": "reader"}])


@pytest.mark.parametrize("fields", [
    {"revision": None}, {"licence_url": None}, {"licence_verified": "false"},
    {"revision_verified": 1}, {"support": "installed"}, {"kind": "action"},
    {"prerequisites": ["cable"]}, {"evidence_date": "yesterday"},
])
def test_rejects_invalid_metadata(fields):
    with pytest.raises(ValueError):
        replace(BOARD, **fields)
