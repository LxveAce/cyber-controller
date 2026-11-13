"""The Recon guide repeats lists, numbers and words that live in the code. When one of them
changes and the guide does not, a test here fails and names it.

These tests read files of the repository and call functions that only work things out. Nothing
is scanned and nothing is sent.
"""
from __future__ import annotations

import inspect
import re
import string
from pathlib import Path

import pytest

from src.core import install
from src.core.recon import builtin_scan, nmap_command, radio_model, radio_net, service, targets
from src.core.recon.nmap_command import NmapCommandError, classify, parse_command
from src.ui.web import recon_api

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "RECON.md").read_text(encoding="utf-8")
PAGE = (ROOT / "src" / "ui" / "web" / "static" / "recon_panel.js").read_text(encoding="utf-8")
WORKSPACE = (ROOT / "src" / "ui" / "web" / "templates" / "reform.html").read_text(encoding="utf-8")


def _level(line: str) -> int:
    return len(line) - len(line.lstrip("#")) if line.startswith("#") else 0


def section(title: str) -> str:
    """The guide under the heading *title*, as far as the next heading of its level or above."""
    lines = GUIDE.splitlines()
    start = next(at for at, line in enumerate(lines)
                 if _level(line) and line.lstrip("#").strip() == title)
    end = next((at for at in range(start + 1, len(lines))
                if 0 < _level(lines[at]) <= _level(lines[start])), len(lines))
    return "\n".join(lines[start + 1:end])


def tables(text: str) -> list[list[list[str]]]:
    """Every table in *text*: its rows below the heading row, each a list of cells."""
    found, block = [], []
    for line in [*text.splitlines(), ""]:
        if line.startswith("|"):
            block.append([cell.strip() for cell in line.strip().strip("|").split("|")])
        elif block:
            found.append(block[2:])
            block = []
    return found


def bullet(lead: str) -> str:
    """The bullet of the guide that begins with the words *lead*, bold or not, on one line."""
    start = next(at for at in (GUIDE.find(f"- **{lead}**"), GUIDE.find(f"- {lead}")) if at >= 0)
    rest = GUIDE[start + 2:]
    end = re.search(r"\n(?:- |\n)", rest)
    return " ".join(rest[:end.start() if end else len(rest)].split())


def named(text: str) -> list[str]:
    """What *text* has between backticks, in order."""
    return re.findall(r"`([^`]+)`", text)


# -- Nmap ------------------------------------------------------------------------------------------

def test_the_profiles_are_the_ones_the_page_offers_with_their_options():
    listed = [(label, options.replace("`", ""))
              for label, options, _what in tables(section("Scanning with Nmap"))[0]]

    assert listed == [(profile.label, " ".join(profile.args)) for profile in nmap_command.PROFILES]


def test_what_the_guide_says_is_added_to_a_command_is_what_is_added():
    said = bullet("What is added")
    assert "`-oX`" in said and "`--stats-every 2s`" in said

    argv = nmap_command.build_argv(parse_command("-sn"), "nmap", "scan.xml")
    own = nmap_command.build_argv(parse_command("-sn --stats-every 10s"), "nmap", "scan.xml")

    assert argv == ["nmap", "-oX", "scan.xml", "--stats-every", "2s", "-sn"]
    assert own == ["nmap", "-oX", "scan.xml", "-sn", "--stats-every", "10s"]


@pytest.mark.parametrize("command", ["-oX out.xml", "-oA out", "--resume scan.gnmap"])
def test_the_options_the_guide_says_are_refused_are_refused(command):
    assert f"`{command.split()[0]}`" in bullet("What is refused")
    with pytest.raises(NmapCommandError):
        parse_command(command)


def test_nothing_else_is_said_to_be_refused():
    assert sorted(named(bullet("What is refused"))) == ["--resume", "-oA", "-oX"]


def _asks(label: str) -> list[list[str]]:
    """The categories, the name parts and the options the guide gives for *label*."""
    row = next(row for row in tables(section("Scans that ask first"))[0] if row[0] == label)
    return [named(cell) for cell in row[1:]]


def test_the_script_categories_that_ask_first_are_the_ones_the_code_labels():
    intrusive, _parts, _options = _asks("Intrusive")
    disruptive, _parts, _options = _asks("Disruptive")

    assert set(intrusive) == nmap_command._INTRUSIVE_CATEGORIES
    assert [classify(("--script", category)).level for category in intrusive] == (
        ["intrusive"] * len(intrusive))
    assert disruptive == ["dos"] and classify(("--script", "dos")).level == "disruptive"


def test_the_parts_of_a_script_s_name_that_ask_first_are_the_ones_the_code_labels():
    _categories, intrusive, _options = _asks("Intrusive")
    _categories, disruptive, _options = _asks("Disruptive")

    assert set(intrusive) == nmap_command._INTRUSIVE_NAME_PARTS
    assert set(disruptive) == nmap_command._DISRUPTIVE_NAME_PARTS
    for part in intrusive:
        assert classify(("--script", f"http-{part}-thing")).level == "intrusive", part
    for part in disruptive:
        assert classify(("--script", f"http-{part}-thing")).level == "disruptive", part


def test_the_two_examples_of_a_script_s_name_are_labelled_as_the_guide_says():
    said = section("Scans that ask first")
    assert "`http-vuln-cve2017-5638` is intrusive and `http-title` is not" in said

    assert classify(("--script", "http-vuln-cve2017-5638")).level == "intrusive"
    assert classify(("--script", "http-title")).level == "routine"
    assert classify(("--script", "./mine.nse")).level == "intrusive", "a script file"


def test_the_options_that_ask_first_are_the_ones_the_code_labels():
    _categories, _parts, options = _asks("Intrusive")

    for option in options:
        assert classify((option, "x")).level == "intrusive", option
    assert nmap_command._INTRUSIVE_OPTIONS <= set(options), "a long option the guide leaves out"
    # Every one-letter option, so that one the code labels cannot be missing from the guide.
    labelled = {f"-{letter}" for letter in string.ascii_letters
                if classify((f"-{letter}", "x")).level != "routine"}
    assert labelled == {option for option in options if len(option) == 2}
    assert _asks("Disruptive")[2] == [], "no option is disruptive by itself"


def test_the_two_notes_come_without_a_label():
    external = classify(("--script", "external"))
    public = classify(("-sn",), public_targets=True)

    assert external.level == public.level == "routine"
    assert any("third-party" in note for note in external.notes)
    assert any("public internet" in note for note in public.notes)
    assert "`external`" in section("Scans that ask first")


# -- the built-in scanner --------------------------------------------------------------------------

def test_the_ports_of_the_check_for_live_hosts_are_the_scanner_s():
    said = bullet("Find live hosts first").split(".")[0]

    in_order = [int(number) for number in re.findall(r"\d+", said)]
    assert in_order == list(builtin_scan.DISCOVERY_PORTS)
    assert sorted(int(number) for number in re.findall(
        r"\d+", bullet("A built-in scan finds no host you know is there."))) == sorted(
            builtin_scan.DISCOVERY_PORTS)


def test_the_three_ways_to_name_ports_are_the_ones_the_scanner_reads():
    said = bullet("Ports")
    count = int(re.search(r"a list of (\d+) common ports", said).group(1))

    assert named(said) == ["common", "22,80,8000-8100", "-"]
    assert count == len(builtin_scan.COMMON_PORTS)
    assert builtin_scan.parse_ports("common") == builtin_scan.COMMON_PORTS
    assert len(builtin_scan.parse_ports("22,80,8000-8100")) == 103
    assert "all 65,535" in said and len(builtin_scan.parse_ports("-")) == 65535


def test_the_targets_the_guide_shows_are_targets_and_the_largest_ipv6_block_is_as_it_says():
    said = bullet("Targets")

    for example in named(said):
        assert targets.parse_targets(example).count > 0, example
    assert "a /112 at the largest" in said
    assert targets.parse_targets("2001:db8::/112").count == 65536
    with pytest.raises(targets.TargetError):
        targets.parse_targets("2001:db8::/111")


# -- a board ---------------------------------------------------------------------------------------

def test_the_services_a_board_sweeps_for_are_the_firmware_s_in_the_order_of_their_ports():
    by_port = sorted(radio_net.SERVICES, key=radio_net.SERVICES.get)

    assert named(bullet("One service on every address")) == by_port


def test_a_survey_s_length_and_its_limit_of_sightings_are_the_app_s():
    said = bullet("A survey runs until you press")
    least, most = recon_api._SURVEY_SECONDS

    assert f"from {least} seconds to a day" in said and most == 24 * 60 * 60
    assert f"{radio_model.MAX_SIGHTINGS:,} sightings" in said


def test_the_messages_the_guide_quotes_are_the_ones_a_board_s_scan_gives():
    first = radio_net.NOT_JOINED.split(". ")[0] + "."
    listed = radio_net.NOT_LISTED.format(address="192.168.1.20").split(". ")[0] + "."

    assert f'"{first}"' in GUIDE
    assert f'"{listed}"' in GUIDE


def test_the_number_of_ports_of_one_address_is_the_scan_s():
    assert f"all {radio_net._PORTS:,} TCP ports" in bullet("Every port of one address")


# -- results ---------------------------------------------------------------------------------------

def test_scans_are_kept_where_the_guide_says(monkeypatch):
    monkeypatch.delenv("CC_RECON_DIR", raising=False)

    assert install.recon_dir().parts[-2:] == (".cyber-controller", "recon")
    assert "`.cyber-controller/recon`" in section("Results")


def test_as_many_scans_run_at_a_time_as_the_guide_says():
    most = inspect.signature(service.ReconService.__init__).parameters["max_running"].default

    assert most == 2 and "Two scans can run at a time." in section("Results")
    assert f'"{most} scans are already running."' in section("When something does not work")


def test_a_scan_ends_in_the_states_the_guide_names():
    said = re.search(r"A scan ends as (.*?)\. An interrupted", " ".join(section("Results").split()))

    assert [word.lower() for word in re.findall(r"\*\*(\w+)\*\*", said.group(1))] == list(
        service._ENDED)


def test_an_imported_file_can_be_as_large_as_the_guide_says():
    assert recon_api.IMPORT_MAX_BYTES == 64 * 1024 * 1024
    assert "up to 64 MiB" in bullet("Import Nmap XML")


@pytest.mark.parametrize("words", [
    "Find live hosts first", "Identify services", "Show hosts that are down", "Stop listening",
    "Stop sweep", "Import Nmap XML", "Inventory", "Nmap is installed but was not found", "Check",
    "Hosts", "Services", "Host", "Output", "Compare", "Sightings",
])
def test_what_the_guide_calls_a_control_is_what_the_page_calls_it(words):
    assert words in GUIDE, "the guide no longer names it"
    assert f'"{words}"' in PAGE or f'"{words}…"' in PAGE, "the page has another name for it"


@pytest.mark.parametrize("words", ["Built-in scanner", "Scan the network the board has joined",
                                   "Ping sweep", "ARP sweep", "One service on every address",
                                   "Every port of one address"])
def test_what_the_guide_calls_an_engine_or_a_job_is_what_the_page_offers(words):
    assert words in GUIDE, "the guide no longer names it"
    assert f'"{words}"' in PAGE, "the page has another name for it"


@pytest.mark.parametrize("view, control", [("Device", "Identify"), ("Operate", "Console")])
def test_the_guide_sends_the_reader_to_views_the_workspace_has(view, control):
    assert f"the {view} view" in GUIDE and control in GUIDE
    assert f">{view}<" in WORKSPACE and f">{control}<" in WORKSPACE


# -- the table against Nmap ------------------------------------------------------------------------

def test_the_table_has_a_cell_for_each_engine_in_every_row_and_none_is_empty():
    rows = tables(section("Recon beside Nmap"))[0]

    assert len(rows) >= 15
    assert all(len(row) == 4 and all(row) for row in rows), [row for row in rows if not all(row)]


def test_no_cell_says_the_built_in_scanner_or_a_board_does_what_they_do_not():
    rows = {row[0]: row for row in tables(section("Recon beside Nmap"))[0]}

    for only_nmap in ("SYN and other raw TCP scans", "UDP scan", "OS detection", "Scripts",
                      "Traceroute", "Spoofing and evasion options"):
        assert rows[only_nmap][2] == "No" and rows[only_nmap][3] == "No", only_nmap
    assert rows["Wi-Fi and Bluetooth surveys"][1:] == ["No", "No", "Yes"]
    assert rows["Port states"][3].startswith("Open only")


# -- links -----------------------------------------------------------------------------------------

def test_every_link_of_the_guide_to_a_file_or_a_heading_leads_somewhere():
    slugs = {re.sub(r"[^a-z0-9 -]", "", line.lstrip("#").strip().lower()).replace(" ", "-")
             for line in GUIDE.splitlines() if _level(line)}
    for target in re.findall(r"\]\(([^)]+)\)", GUIDE):
        if target.startswith("https://"):
            continue
        if target.startswith("#"):
            assert target[1:] in slugs, target
        else:
            assert (ROOT / "docs" / target).is_file(), target


def test_the_how_to_and_the_readme_point_to_the_guide():
    assert "docs/RECON.md" in (ROOT / "docs" / "HOWTO.md").read_text(encoding="utf-8")
    assert "(docs/RECON.md)" in (ROOT / "README.md").read_text(encoding="utf-8")
