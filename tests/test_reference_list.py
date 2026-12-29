import json
from datetime import date, timedelta

import pytest

from src.core.toolkit import reference_list
from src.core.toolkit.reference_index import ReferenceEntry
from src.core.toolkit.reference_list import BadList, parse

READ_ON = date(2026, 12, 28)
NOT_READ = {"flipperzero_protobuf_py", "Flipper protobuf definitions", "Flipper Lab"}


@pytest.fixture(scope="module")
def shipped():
    return reference_list.load()


def two_tools():
    first = {
        "name": "Heron Reader",
        "does": "Reads saved tables.",
        "area": "tables",
        "url": "https://example.org/heron",
        "licence": "MIT",
        "licence_from": "LICENSE",
        "licence_url": "https://example.org/heron/LICENSE",
        "licence_read": True,
        "use": ["run", "match", "code"],
        "bundled": True,
        "priority": 1,
        "note": "A second reader for tests.",
        "limit": None,
    }
    second = first | {
        "name": "Plover Radio",
        "does": "Listens to one channel.",
        "area": "radio",
        "url": "https://example.org/plover",
        "licence": "GPL-2.0+",
        "licence_url": None,
        "use": ["run"],
        "bundled": False,
        "priority": 3,
        "note": None,
        "limit": "Only run it.",
    }
    return {
        "version": 1,
        "read_on": "2026-12-28",
        "areas": [{"id": "tables", "title": "Tables"}, {"id": "radio", "title": "Radio"}],
        "tools": [first, second],
    }


def as_bytes(data):
    return json.dumps(data).encode()


def refused(data, *words):
    with pytest.raises(BadList) as caught:
        parse(data if isinstance(data, bytes) else as_bytes(data))
    for word in words:
        assert word in str(caught.value)


def test_the_shipped_list_loads_whole(shipped):
    assert shipped.read_on == READ_ON
    assert [area for area, _title in shipped.areas] == [
        "packets", "wireless", "sdr", "lora", "devices", "flipper", "survey"]
    assert len(shipped.tools) == 92
    assert len({tool.entry.source_url for tool in shipped.tools}) == 92
    for tool in shipped.tools:
        assert type(tool.entry) is ReferenceEntry
        assert tool.entry.kind == "tool"
        assert tool.entry.evidence_date == READ_ON
        assert tool.entry.revision is None and tool.entry.prerequisites == ()


def test_it_is_read_once(shipped):
    assert reference_list.load() is shipped


def test_only_four_tools_are_shipped_with_the_app(shipped):
    assert {tool.entry.name for tool in shipped.tools if tool.bundled} == {
        "aircrack-ng suite", "esptool", "MapLibre GL JS", "PMTiles"}


def test_no_sentence_carries_a_marking_of_the_working_notes(shipped):
    for tool in shipped.tools:
        # The licence is left out: "CC BY-SA" is a licence's own name.
        words = " ".join((tool.entry.name, tool.entry.description, tool.licence_from,
                          tool.note or "", tool.limit or "")).split()
        assert not {"RUN", "MATCH", "CODE", "P1", "P2", "P3", "CC"} & {
            word.strip(".,()") for word in words}, tool.entry.name


def test_loading_and_searching_never_probe_open_or_run_anything(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The list must never probe, open or run anything")

    for target in ("shutil.which", "subprocess.Popen", "webbrowser.open", "socket.getaddrinfo"):
        monkeypatch.setattr(target, unexpected)
    reference_list.load.cache_clear()
    found = reference_list.load().index().search("tshark", as_of=READ_ON, max_age_days=365)
    assert "Wireshark, TShark and dumpcap" in [match.entry.name for match in found]


def test_a_search_marks_unread_licences_and_old_readings(shipped):
    index = shipped.index()
    today = index.search("", as_of=READ_ON, max_age_days=365)
    assert len(today) == 92
    assert {m.entry.name for m in today if "unverified_licence" in m.issues} == NOT_READ
    assert not any("stale_evidence" in match.issues for match in today)
    later = index.search("", as_of=READ_ON + timedelta(days=366), max_age_days=365)
    assert len(later) == 92
    assert all("stale_evidence" in match.issues for match in later)


def test_an_entry_is_derived_from_the_file():
    listed = parse(as_bytes(two_tools()))
    heron, plover = listed.tools
    assert listed.areas == (("tables", "Tables"), ("radio", "Radio"))
    assert heron.entry == ReferenceEntry(
        kind="tool", name="Heron Reader", description="Reads saved tables.",
        source_url="https://example.org/heron", support="external", evidence_date=READ_ON,
        licence_url="https://example.org/heron/LICENSE", licence_verified=True)
    assert (heron.area, heron.licence, heron.licence_from, heron.use, heron.bundled,
            heron.priority, heron.note, heron.limit) == (
        "tables", "MIT", "LICENSE", ("run", "match", "code"), True, 1,
        "A second reader for tests.", None)
    assert plover.entry.licence_url == "https://example.org/plover"


@pytest.mark.parametrize("use, support", [
    (["run"], "external"), (["run", "code"], "external"), (["code"], "library"),
    (["match", "code"], "library"), (["match"], "unknown"), ([], "unknown"),
])
def test_support_follows_use_and_never_claims_a_comparison(use, support):
    data = two_tools()
    data["tools"][1] |= {"use": use, "licence": "BSD-3"}
    assert parse(as_bytes(data)).tools[1].entry.support == support


def test_an_unread_licence_gets_no_link_of_its_own():
    data = two_tools()
    data["tools"][1]["licence_read"] = False
    entry = parse(as_bytes(data)).tools[1].entry
    assert entry.licence_url is None and entry.licence_verified is False


@pytest.mark.parametrize("key", sorted(two_tools()["tools"][0]))
def test_every_key_of_a_tool_is_required(key):
    data = two_tools()
    del data["tools"][1][key]
    refused(data, "tool 2" if key == "name" else "Plover Radio", key)


@pytest.mark.parametrize("fields, field", [
    ({"install": "x"}, "install"),
    ({"name": "Heron Reader"}, "name"),
    ({"url": "https://example.org/heron"}, "url"),
    ({"url": "http://example.org/plover"}, "url"),
    ({"url": "https://example.org/setup.exe"}, "url"),
    ({"licence_url": "https://example.org/a?b"}, "licence_url"),
    ({"area": "kites"}, "area"),
    ({"area": "tables"}, "radio"),
    ({"use": ["match", "run"]}, "use"),
    ({"use": ["run", "run"]}, "use"),
    ({"use": ["install"]}, "use"),
    ({"use": "run"}, "use"),
    ({"use": [["run"]]}, "use"),
    ({"use": [], "limit": None}, "limit"),
    ({"use": ["run", "code"]}, "code"),
    ({"bundled": True}, "licence_url"),
    ({"bundled": True, "licence_url": "https://example.org/l", "licence_read": False},
     "licence_read"),
    ({"bundled": 1}, "bundled"),
    ({"licence_read": "yes"}, "licence_read"),
    ({"priority": 4}, "priority"),
    ({"priority": True}, "priority"),
    ({"does": "See https://example.org"}, "does"),
    ({"licence": "GPL-2.0; MIT"}, "licence"),
    ({"licence_from": ""}, "licence_from"),
    ({"note": "pip install plover"}, "note"),
    ({"limit": "plover --install"}, "limit"),
    ({"name": "plover.exe"}, "name"),
    ({"does": None}, "does"),
])
def test_a_wrong_field_is_refused_by_name(fields, field):
    data = two_tools()
    data["tools"][1] |= fields
    name = "radio" if fields == {"area": "tables"} else fields.get("name", "Plover Radio")
    refused(data, name, field)


@pytest.mark.parametrize("licence, admitted", [
    ("MIT", True), ("BSD-2", True), ("BSD-3", True), ("Apache-2.0", True), ("Boost 1.0", True),
    ("GPL-3.0", False), ("LGPL-3.0", False), ("CC BY-SA 4.0", False), ("declares MIT", False),
])
def test_code_is_taken_only_under_a_licence_that_fits(licence, admitted):
    data = two_tools()
    data["tools"][1] |= {"use": ["code"], "licence": licence}
    if admitted:
        assert parse(as_bytes(data)).tools[1].use == ("code",)
    else:
        refused(data, "Plover Radio", "use", "code")


def test_a_doubled_key_is_refused():
    text = as_bytes(two_tools())
    refused(text.replace(b'"priority": 3', b'"priority": 3, "priority": 2'),
            "Plover Radio", "priority")
    refused(text.replace(b'"version": 1', b'"version": 1, "version": 1'), "version")


@pytest.mark.parametrize("change, word", [
    ({"version": 2}, "version"),
    ({"version": True}, "version"),
    ({"read_on": "28 December 2026"}, "read_on"),
    ({"read_on": "20261228"}, "read_on"),
    ({"extra": 1}, "extra"),
    ({"areas": []}, "area"),
    ({"areas": [{"id": "tables", "title": "Tables"}] * 2 + [{"id": "radio", "title": "Radio"}]},
     "tables"),
    ({"areas": [{"id": "tables"}, {"id": "radio", "title": "Radio"}]}, "title"),
    ({"areas": {}}, "areas"),
    ({"tools": {}}, "tools"),
    ({"tools": ["Heron Reader"]}, "tool 1"),
])
def test_a_wrong_list_is_refused(change, word):
    refused(two_tools() | change, word)


@pytest.mark.parametrize("data", [
    b"", b"\xff\xfe", b"[]", b"null", b"{", pytest.param(b"[" * 200_000, id="nested"),
])
def test_what_is_not_a_list_is_refused(data):
    refused(data)


def test_a_file_over_the_size_limit_is_refused():
    text = as_bytes(two_tools())
    assert parse(text.ljust(256 * 1024)).tools
    refused(text.ljust(256 * 1024 + 1), "256 KiB")


def test_more_than_400_tools_are_refused():
    data = two_tools()
    more = [data["tools"][1] | {"name": f"Plover {n}", "url": f"https://example.org/p{n}"}
            for n in range(399)]
    data["tools"][1:] = more
    assert len(parse(as_bytes(data)).tools) == 400
    data["tools"].append(more[0] | {"name": "Plover Last", "url": "https://example.org/last"})
    refused(data, "400")
