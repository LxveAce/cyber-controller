"""Save exactly the report shown, with its size and SHA-256. The log, home directory and user
are test data.
"""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from datetime import datetime, timedelta, timezone

import pytest

from src.core import diagnostics
from src.core.diagnostics import Report, build_report
from src.core.redaction import Known

NOW = datetime(2026, 11, 23, 14, 5, 9, tzinfo=timezone.utc)
HOST = Known(user_names=("robin",), computer_names=("deskbox",), homes=("C:\\Users\\robin",))


@pytest.fixture
def ring(monkeypatch):
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", None)
    return handler


def said(ring, message, level=logging.INFO):
    record = logging.LogRecord("cc.test", level, __file__, 1, message, None, None)
    record.created, record.msecs = NOW.timestamp(), 0
    ring.emit(record)


def report(note="it broke", *, facts=None, logs="this_run", known=HOST, now=NOW) -> Report:
    return build_report(note, facts=facts or {}, logs=logs, known=known, now=now)


def test_the_same_inputs_give_the_same_text_and_a_later_record_is_not_in_it(ring):
    said(ring, "flash started on the board")
    first = report()
    said(ring, "a record logged after the report was made")

    assert "flash started on the board" in first.text
    assert "a record logged after" not in first.text
    ring.clear()
    said(ring, "flash started on the board")
    again = report()
    assert (again.text, again.sha256) == (first.text, first.sha256)


def test_the_hash_and_the_size_are_of_the_text_as_utf8(ring):
    said(ring, "Grüße from the board")
    made = report("é" * 10)
    data = made.text.encode("utf-8")
    assert made.sha256 == hashlib.sha256(data).hexdigest()
    assert made.size == len(data) > len(made.text)


def test_a_character_utf8_cannot_hold_is_replaced_and_the_hash_and_size_agree(ring):
    said(ring, "a path read as bytes: /media/robin/caf\udce9")
    made = report("it broke \ud800 here")
    data = made.text.encode("utf-8")
    assert "\nit broke ? here\n" in made.text
    assert "caf?" in made.text
    assert made.sha256 == hashlib.sha256(data).hexdigest()
    assert made.size == len(data)
    assert "it broke ? here" in diagnostics.collect_report("it broke \ud800 here")


def test_a_record_utf8_cannot_hold_is_measured_when_the_report_is_cut(ring, monkeypatch):
    for number in range(3):
        said(ring, f"record {number} \udce9")
    monkeypatch.setattr(diagnostics, "REPORT_MOST", 1024)
    made = report("x" * 1500)
    assert made.text.endswith("## Log of this run\nThe oldest 3 records were left out to keep the "
                              "report under 1 KiB.\n")


def test_a_note_over_four_thousand_characters_is_refused(ring):
    assert "x" * 4000 in report("x" * 4000).text
    with pytest.raises(ValueError, match="^too_long$"):
        report("x" * 4001)


def test_a_note_at_the_limit_is_kept_whole_where_its_marks_make_it_longer(ring):
    assert "\n" + "x" * 3995 + " <port-1>\n" in report("x" * 3995 + " COM3").text


def test_a_note_is_kept_as_typed_and_taken_through_the_redactor(ring):
    note = "  Flashing failed.\n\n  Mail robin@example.org, log in C:\\Users\\robin\\cc.log  "
    text = report(note).text
    assert "  Flashing failed.\n\n  Mail <email>, log in ~\\cc.log  \n" in text
    assert "robin" not in text


@pytest.mark.parametrize("note", ["", " \n\t "])
def test_an_empty_note_says_none_was_given(ring, note):
    assert "## What happened\n(no description given)\n" in report(note).text


def facts_of(text: str) -> list[str]:
    section = text.split("## This computer and this app\n", 1)[1]
    return section.split("\n\n", 1)[0].splitlines()


def test_the_facts_on_the_list_are_written_one_a_line_and_the_others_only_named(ring):
    lines = facts_of(report(facts={"ui": "web", "devices": 2, "wifi_password": "hunter2xyz",
                                   "connected": {"COM3": "marauder"}, "renderer": None}).text)
    assert lines == [
        "app: Cyber Controller",
        "devices: 2",
        "frozen: false",
        f"platform: {diagnostics.platform.platform()}",
        f"python: {diagnostics.platform.python_version()}",
        "renderer: null",
        "ui: web",
        f"version: {diagnostics.__version__}",
        "Not included: connected, wifi_password",
    ]


def test_every_fact_of_the_list_is_written_and_no_other(ring):
    given = {name: f"v-{name}" for name in diagnostics.REPORT_FACTS}
    assert sorted(facts_of(report(facts=given).text)) == sorted(
        f"{name}: v-{name}" for name in diagnostics.REPORT_FACTS)
    assert diagnostics.REPORT_FACTS == ("app", "version", "platform", "python", "frozen", "ui",
                                        "renderer", "devices", "connected", "ports")


def test_a_fact_the_caller_gives_stands_over_the_one_the_report_adds(ring):
    lines = facts_of(report(facts={"version": "9.9", "frozen": True}).text)
    assert "version: 9.9" in lines and "frozen: true" in lines
    assert f"version: {diagnostics.__version__}" not in lines


def test_a_fact_left_out_keeps_its_value_out_of_the_whole_report(ring):
    text = report(facts={"connected": {"COM3": "marauder"}, "target": "Home Net 5G"}).text
    assert "Not included: connected, target" in text
    assert "marauder" not in text and "Home Net 5G" not in text


def test_the_names_of_the_facts_left_out_go_through_the_redactor(ring):
    text = report(facts={"HomeNet": 1, "COM3": "x"},
                  known=dataclasses.replace(HOST, network_names=("HomeNet",))).text
    assert "Not included: <port-1>, <network-name>" in text
    assert "HomeNet" not in text and "COM3" not in text


def test_with_no_fact_left_out_no_line_names_any(ring):
    assert "Not included" not in report(facts={"ui": "web"}).text


def test_a_fact_of_the_report_stands_as_written_and_any_other_goes_through_the_redactor(
        ring, here):
    lines = facts_of(report(facts={"ui": "web"},
                            known=dataclasses.replace(HOST, network_names=("web",))).text)
    assert "ui: web" in lines
    lines = facts_of(diagnostics.collect_report(
        "x", extra={"port_in_use": "COM3, /dev/ttyUSB0", "who": "robin"}))
    assert "port_in_use: <port-1>, <port-2>" in lines and "who: <user>" in lines


def test_the_log_of_this_run_is_the_newest_three_hundred_records_of_the_ring(ring):
    for number in range(400):
        said(ring, f"record {number:03d} of the run")
    text = report(logs="this_run").text
    log = text.split("## Log of this run\n", 1)[1]
    assert [line.endswith(f"record {n:03d} of the run")
            for n, line in zip(range(100, 400), log.splitlines())] == [True] * 300
    assert len(log.splitlines()) == 300
    assert "record 099" not in text


@pytest.mark.parametrize("installed", [True, False])
def test_a_run_that_logged_nothing_says_so(ring, monkeypatch, installed):
    if not installed:
        monkeypatch.setattr(diagnostics, "_RING", None)
    assert report(logs="this_run").text.endswith("## Log of this run\nNothing was logged.\n")


def test_no_log_asked_for_gives_no_log_section(ring):
    said(ring, "flash started on the board")
    text = report(logs="none").text
    assert "## Log" not in text and "## End of the log file" not in text
    assert "flash started" not in text
    assert text.endswith(f"version: {diagnostics.__version__}\n")


def test_a_port_is_the_same_mark_in_every_section(ring):
    said(ring, "opened /dev/cu.usbserial-A50285BI at 115200")
    said(ring, "opened COM7 at 115200")
    text = report("It stopped on /dev/cu.usbserial-A50285BI, then COM7.").text
    assert "It stopped on <port-1>, then <port-2>." in text
    assert "opened <port-1> at 115200" in text and "opened <port-2> at 115200" in text
    assert "A50285BI" not in text


#: Words and values of the report's own: the two top headings, the facts it writes of itself,
#: the heading of either log, and the sentences of the log sections.
OWN_WORDS = ["What", "happened", "This", "computer", "app", "Cyber", "Controller", "version",
             diagnostics.__version__, "platform", diagnostics.platform.platform(), "python",
             diagnostics.platform.python_version(), "frozen", "false", "End", "file", "Log", "run",
             "Nothing", "logged", "oldest", "Left", "line", "below", "description", "included"]


@pytest.mark.parametrize("name", OWN_WORDS)
def test_a_known_name_is_marked_in_what_was_handed_in_and_never_in_the_report_s_own_words(
        ring, monkeypatch, tmp_path, name):
    known = dataclasses.replace(HOST, network_names=(name,))
    path = tmp_path / "cc.log"
    path.write_text("2026-11-23 10:00:00,000  DEBUG     cc  probing\n"
                    f"2026-11-23 10:00:01,000  INFO      cc  joined {name} on COM3\n", "utf-8")
    diagnostics.note_log_file(path, logging.Handler())

    made = build_report(f"It broke on COM3 near {name}.", facts={"ui": "web", "board": "x"},
                        logs="log_file", known=known, now=NOW)

    assert made.text.split("\n\n", 1)[1] == "\n".join([
        "## What happened",
        "It broke on <port-1> near <network-name>.",
        "",
        "## This computer and this app",
        "app: Cyber Controller",
        "frozen: false",
        f"platform: {diagnostics.platform.platform()}",
        f"python: {diagnostics.platform.python_version()}",
        "ui: web",
        f"version: {diagnostics.__version__}",
        "Not included: board",
        "",
        "## End of the log file",
        "Left out: 1 line below INFO.",
        "2026-11-23 10:00:01,000  INFO      cc  joined <network-name> on <port-1>",
        ""])
    assert made.removed == {"network-name": 2, "port": 2}
    assert made.text.splitlines()[3] == (
        "Taken out before you saw it: 2 network names, 2 port names.")

    for number in range(3):
        said(ring, f"record {number} of {name}")
    monkeypatch.setattr(diagnostics, "REPORT_MOST", 1024)
    cut = report("x" * 1500, known=known)
    assert cut.text.endswith("## Log of this run\nThe oldest 3 records were left out to keep the "
                             "report under 1 KiB.\n")
    assert "<network-name>" not in cut.text and "Nothing private" in cut.text
    ring.clear()
    assert report("", known=known).text.endswith(
        "## What happened\n(no description given)\n\n## This computer and this app\n"
        f"app: Cyber Controller\nfrozen: false\nplatform: {diagnostics.platform.platform()}\n"
        f"python: {diagnostics.platform.python_version()}\nversion: {diagnostics.__version__}\n"
        "\n## Log of this run\nNothing was logged.\n")


def test_a_port_in_a_fact_is_the_mark_it_has_in_the_note_and_in_a_record(ring, here):
    said(ring, "COM7 again")
    text = diagnostics.collect_report("COM7 failed", extra={"where": "COM3 and COM7"})
    assert "## What happened\n<port-1> failed\n" in text
    assert "where: <port-2> and <port-1>" in facts_of(text)
    assert text.endswith(" INFO cc.test: <port-1> again\n")
    assert text.splitlines()[3] == "Taken out before you saw it: 4 port names."


def test_colour_codes_are_taken_out_before_anything_else(ring):
    text = report("pasted: \x1b[33mCOM9\x1b[0m busy, \x1b[1;31mpassword=hunter2\x1b[0m").text
    assert "pasted: <port-1> busy, password=<secret>\n" in text
    assert "\x1b" not in text and "hunter2" not in text


SENT = "The app has not sent this report anywhere. It leaves this computer only if you send it."
CANNOT = ("The app cannot take out a name or a secret it was never told, written in a form it "
          "does not know. Read the report before you send it.")


def test_with_nothing_taken_out_the_head_says_nothing_private_was_found(ring):
    lines = report("it broke", known=Known()).text.splitlines()
    assert lines[:7] == [
        "Cyber Controller diagnostics report",
        f"Made 2026-11-23 14:05:09 UTC by Cyber Controller {diagnostics.__version__}.",
        SENT,
        "Nothing private that the app knows of was found.",
        CANNOT,
        "",
        "## What happened",
    ]


def test_the_head_says_what_was_taken_out_by_kind_in_words(ring):
    said(ring, "joined HomeNet from 192.168.1.23, then HomeNet again")
    note = "Logs in C:\\Users\\robin\\a, C:\\Users\\robin\\b and C:\\Users\\robin\\c on COM3"
    known = dataclasses.replace(HOST, network_names=("HomeNet",))
    lines = report(note, known=known).text.splitlines()
    assert lines[3] == ("Taken out before you saw it: 2 network names, 1 address, "
                        "3 paths in your home folder, 1 port name.")
    assert lines[4] == CANNOT


def test_the_head_says_how_many_values_were_not_looked_for(ring):
    known = Known(secrets=("abc", "hunter2"), network_names=("ab", "x", "Home"),
                  device_names=("M5",))
    lines = report("hunter2 on Home", known=known).text.splitlines()
    assert lines[3:6] == [
        "Taken out before you saw it: 1 secret, 1 network name.",
        "Not looked for, as shorter than three letters (four for a secret), not text, "
        "past the first 5,000 values, "
        "or a part of an address that is looked for only whole: 1 secret, 2 network names, "
        "1 device name or serial number.",
        CANNOT,
    ]


def test_the_head_names_each_kind_the_app_could_not_list_once_in_the_order_of_its_words(ring):
    known = Known(secrets=("abc",))
    made = build_report("it broke", facts={}, logs="none", known=known, now=NOW,
                        not_listed=("port", "network-name", "port", "secret"))
    assert made.text.splitlines()[3:9] == [
        "Nothing that the app looked for was found.",
        "Not looked for, as shorter than three letters (four for a secret), not text, "
        "past the first 5,000 values, "
        "or a part of an address that is looked for only whole: 1 secret.",
        "The app could not list all of its secrets, so some may not have been looked for.",
        "The app could not list all of its network names, so some may not have been looked "
        "for.",
        "The app could not list all of its port names, so some may not have been looked for.",
        CANNOT,
    ]


#: A private key written whole, of 28 lines: its BEGIN line, 26 lines of data made of fixed
#: letters in the shape of a key's, and its END line.
KEY_OF_28_LINES = "\n".join([
    "-----BEGIN PRIVATE KEY-----",
    *(f"MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC{number:02d}" for number in range(26)),
    "-----END PRIVATE KEY-----"])
#: A private key on one line, as a JSON log line writes it.
KEY_ON_ONE_LINE = ('{"log": "-----BEGIN PRIVATE KEY-----\\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\\n'
                   '-----END PRIVATE KEY-----\\n"}')


def test_the_head_says_how_many_lines_a_private_key_took_with_it(ring):
    made = report(f"pasted the key:\n{KEY_OF_28_LINES}\nand the flash stopped", known=Known(),
                  logs="none")
    assert made.text.splitlines()[3:6] == [
        "Taken out before you saw it: 1 private key.",
        "After a private key begins, whole lines are withheld through the end of their source "
        "or until 32 lines in a row cannot be key data.",
        "Possible private-key data was withheld from 29 lines in your description.",
    ]
    assert "and the flash stopped" not in made.text


def test_the_lines_the_private_keys_took_are_counted_over_the_note_and_the_log(ring):
    said(ring, KEY_ON_ONE_LINE)
    made = report(f"pasted the key:\n{KEY_OF_28_LINES}", known=Known())
    assert made.text.splitlines()[3:6] == [
        "Taken out before you saw it: 2 private keys.",
        "After a private key begins, whole lines are withheld through the end of their source "
        "or until 32 lines in a row cannot be key data.",
        "Possible private-key data was withheld from 28 lines in your description.",
    ]
    assert "Possible private-key data was withheld from 1 line in the log of this run." in made.text


def test_a_private_key_on_one_line_took_no_more_lines_than_itself_and_the_head_says_nothing_of_it(
        ring):
    made = report(KEY_ON_ONE_LINE, known=Known(), logs="none")
    assert made.text.splitlines()[3:6] == [
        "Taken out before you saw it: 1 private key.",
        "After a private key begins, whole lines are withheld through the end of their source "
        "or until 32 lines in a row cannot be key data.",
        "Possible private-key data was withheld from 1 line in your description."]


KEY_START = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"


@pytest.mark.parametrize("text, lines", [
    # Cut off: the key goes by its letters, and a line after it with none stays.
    (KEY_START + "wrote 4 regions",
     "Possible private-key data was withheld from 3 lines in your description."),
    # Cut off, with the lines of another task between those of the key.
    (KEY_START + "flash failed\nI (100) app: BKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\n"
     "I (101) app: AoIBAQC7VJTUt9Us8cKjMIIEvQIB",
     "Possible private-key data was withheld from 5 lines in your description."),
    # An END line a name wrote, with more of the key after it: the key went on by its letters.
    (KEY_START + "-----END PRIVATE KEY-----\nBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj\n"
     "-----END PRIVATE KEY-----",
     "Possible private-key data was withheld from 5 lines in your description."),
], ids=["cut off", "other lines between", "an END a name wrote"])
def test_the_head_says_how_many_pieces_after_a_key_that_did_not_end_were_taken_out(
        ring, text, lines):
    made = report(text, known=Known(), logs="none")
    assert made.text.splitlines()[3:7] == [
        "Taken out before you saw it: 1 private key.",
        "After a private key begins, whole lines are withheld through the end of their source "
        "or until 32 lines in a row cannot be key data.", lines, CANNOT]


def test_a_private_key_that_ended_as_a_key_ends_says_nothing_of_pieces_after_it(ring):
    made = report(KEY_START + "-----END PRIVATE KEY-----\nwrote 4 regions", known=Known(),
                  logs="none")
    assert made.text.splitlines()[3:6] == [
        "Taken out before you saw it: 1 private key.",
        "After a private key begins, whole lines are withheld through the end of their source "
        "or until 32 lines in a row cannot be key data.",
        "Possible private-key data was withheld from 4 lines in your description.",
    ]


EACH_KIND = "\n".join([
    "password=hunter2",
    "ghp_" + "A" * 30,
    "dana@example.org",
    "robin", "deskbox", "HomeNet", "MarauderV6",
    "192.168.1.23", "aa:bb:cc:dd:ee:ff", "37.77490,-122.41940",
    "C:\\Users\\robin\\x", "D:\\fw\\a.bin",
    "WPA*02*abc*def",
    "COM3",
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----",
])
EACH_KNOWN = dataclasses.replace(HOST, network_names=("HomeNet",), device_names=("MarauderV6",))


def test_every_kind_the_redactor_takes_out_has_its_words(ring):
    made = report(EACH_KIND, known=EACH_KNOWN, logs="none")
    assert made.removed == dict.fromkeys(diagnostics.KIND_WORDS, 1)
    assert made.text.splitlines()[3] == (
        "Taken out before you saw it: 1 secret, 1 private key, 1 GitHub token, 1 email address, "
        "1 user name, 1 computer name, 1 network name, 1 device name or serial number, "
        "1 address, 1 MAC address, 1 place, 1 path in your home folder, "
        "1 path outside your home folder, 1 Wi-Fi password hash, 1 port name.")


def test_more_than_one_of_every_kind_has_its_words(ring):
    quiet = "\n".join(["flash finished at channel 6"] * 33)
    made = report(f"{EACH_KIND}\n{quiet}\n{EACH_KIND}", known=EACH_KNOWN, logs="none")
    assert made.text.splitlines()[3] == (
        "Taken out before you saw it: 2 secrets, 2 private keys, 2 GitHub tokens, "
        "2 email addresses, 2 user names, 2 computer names, 2 network names, "
        "2 device names or serial numbers, 2 addresses, 2 MAC addresses, 2 places, "
        "2 paths in your home folder, 2 paths outside your home folder, "
        "2 Wi-Fi password hashes, 2 port names.")


LIMIT = 512 * 1024


def test_a_report_over_half_a_mebibyte_loses_its_oldest_records_and_says_how_many(ring):
    for number in range(300):
        said(ring, f"record {number:03d} " + "x" * 2000)
    made = report()
    log = made.text.split("## Log of this run\n", 1)[1].splitlines()
    cut = int(log[0].split()[2])
    assert log[0] == f"The oldest {cut} records were left out to keep the report under 512 KiB."
    assert [line.split(" INFO cc.test: ")[1][:10] for line in log[1:]] == [
        f"record {n:03d}" for n in range(cut, 300)]
    assert made.size <= LIMIT < made.size + len(log[1]) + 1
    assert made.size == len(made.text.encode("utf-8"))


def test_a_report_under_the_limit_keeps_every_record(ring):
    for number in range(250):
        said(ring, f"record {number:03d} " + "x" * 2000)
    made = report()
    assert "were left out" not in made.text
    assert f"record 000 {'x' * 2000}\n" in made.text and made.size <= LIMIT


def test_one_record_over_the_limit_goes_and_the_report_says_so(ring):
    said(ring, "record one " + "x" * LIMIT)
    made = report()
    assert made.text.endswith("## Log of this run\n"
                              "The oldest record was left out to keep the report under 512 KiB.\n")
    assert made.size <= LIMIT


def test_the_records_are_cut_as_the_redactor_leaves_them(ring):
    # Each record grows near fourfold when its names are marked: cut by its size as written,
    # too few would go.
    for number in range(300):
        said(ring, f"record {number:03d} " + "abc " * 500)
    made = report(known=Known(network_names=("abc",)))
    log = made.text.split("## Log of this run\n", 1)[1].splitlines()
    assert made.size <= LIMIT < made.size + len(log[1]) + 1


def fill(ring, last: str) -> None:
    ring.clear()
    for number in range(249):
        said(ring, f"record {number:03d} " + "x" * 2000)
    said(ring, last)


def test_a_report_of_exactly_the_limit_is_kept_whole_and_one_byte_more_is_cut(ring):
    fill(ring, "last ")
    short = report().size
    fill(ring, "last " + "y" * (LIMIT - short))
    whole = report()
    assert whole.size == LIMIT and "left out" not in whole.text

    fill(ring, "last " + "y" * (LIMIT - short + 1))
    cut = report()
    assert "\nThe oldest record was left out to keep the report under 512 KiB.\n" in cut.text
    assert cut.size <= LIMIT and "record 000" not in cut.text and "record 001" in cut.text


def test_the_oldest_records_that_make_up_the_overshoot_are_cut_and_no_more():
    oldest_to_cut = diagnostics._oldest_to_cut
    assert oldest_to_cut([10, 10, 10], 1) == 1
    assert oldest_to_cut([10, 10, 10], 20) == 2
    assert oldest_to_cut([10, 10, 10], 21) == 3
    assert oldest_to_cut([10, 10], 50) == 2


def test_a_limit_the_head_alone_is_over_ends_in_one_pass_more_with_every_record_out(
        ring, monkeypatch):
    for number in range(3):
        said(ring, f"record {number}")
    passes = []
    written = diagnostics._written

    def counted(*args):
        passes.append(args[3])
        if len(passes) > 5:
            raise AssertionError(f"the report was written again and again, cut {passes}")
        return written(*args)

    monkeypatch.setattr(diagnostics, "_written", counted)
    monkeypatch.setattr(diagnostics, "REPORT_MOST", 1024)
    made = report("x" * 1500)
    assert passes == [0, 3]
    assert made.text.endswith(
        "## Log of this run\nThe oldest 3 records were left out to keep the report under 1 KiB.\n")


def test_a_cut_measures_each_record_in_bytes_as_written_and_goes_on_from_the_last_cut(
        ring, monkeypatch):
    # Ten short records, then long ones of two-byte letters. The report is set to be over by
    # exactly the ten and two long ones, so the first pass cuts twelve. The sentence that says
    # so puts it over again, and the next long record goes: thirteen in all, in three passes.
    def fill_with(last: str) -> list[int]:
        ring.clear()
        for number in range(10):
            said(ring, f"t{number:02d}")
        for number in range(255):
            said(ring, f"b{number:03d} " + "é" * 1000)
        said(ring, last)
        return [len(line.encode("utf-8")) + 1 for line in ring.records()]

    sizes = fill_with("")
    monkeypatch.setattr(diagnostics, "REPORT_MOST", 10**9)
    whole = report().size
    monkeypatch.setattr(diagnostics, "REPORT_MOST", LIMIT)
    fill_with("y" * (LIMIT + sum(sizes[:12]) - whole))

    passes = []
    written = diagnostics._written

    def counted(*args):
        passes.append(args[3])
        if len(passes) > 5:
            raise AssertionError(f"the report was written again and again, cut {passes}")
        return written(*args)

    monkeypatch.setattr(diagnostics, "_written", counted)
    made = report()
    assert passes == [0, 12, 13]
    assert "\nThe oldest 13 records were left out to keep the report under 512 KiB.\n" in made.text
    assert made.size <= LIMIT


def test_two_records_cut_are_said_as_two(ring):
    for number in range(3):
        said(ring, f"record {number} " + "x" * (LIMIT // 2))
    made = report()
    assert "\nThe oldest 2 records were left out to keep the report under 512 KiB.\n" in made.text
    assert "record 2 " in made.text and "record 1 " not in made.text


@pytest.fixture
def here(monkeypatch):
    monkeypatch.setattr(diagnostics.redaction.Known, "here", lambda: HOST)


def test_redact_takes_out_what_a_report_takes_out(here):
    assert diagnostics.redact('{"password": "x1"} C:\\Users\\robin\\cc.log robin on COM3') == (
        '{"password": "<secret>"} ~\\cc.log <user> on <port-1>')


def test_collect_report_is_the_text_of_a_report_with_its_extra_written(ring, here):
    said(ring, "opened COM3")
    text = diagnostics.collect_report("robin: it broke on COM3",
                                      extra={"connected_devices": 2, "boards": {"COM3": "x"}})
    assert text.startswith("Cyber Controller diagnostics report\n")
    assert "## What happened\n<user>: it broke on <port-1>\n" in text
    lines = facts_of(text)
    assert "connected_devices: 2" in lines and "Not included: boards" in lines
    assert "\n## Log of this run\n" in text and text.endswith(" INFO cc.test: opened <port-1>\n")


def test_collect_report_says_of_nothing_that_it_could_not_be_listed(ring, here):
    assert "could not list" not in diagnostics.collect_report("it broke")


def test_collect_report_passed_over_nothing_and_says_nothing_private_was_found(ring, here):
    head = diagnostics.collect_report("it broke", include_logs=False).split("\n\n", 1)[0]
    assert head.splitlines()[3] == "Nothing private that the app knows of was found."
    assert "Not looked for" not in head


def test_collect_report_without_logs_has_no_log_section(ring, here):
    said(ring, "opened COM3")
    assert "## Log" not in diagnostics.collect_report("it broke", include_logs=False)


def test_collect_report_cuts_a_long_note_where_a_report_would_refuse_it(ring, here):
    text = diagnostics.collect_report("x" * 4000 + "QZQ")
    assert "\n" + "x" * 4000 + "\n" in text and "QZQ" not in text


def test_collect_report_cuts_a_long_note_after_the_redactor_and_not_before(ring, here):
    # The whole note goes through the one pass: COM3, in the part that is cut, keeps the first
    # mark, and the head counts it.
    said(ring, "opened COM7")
    text = diagnostics.collect_report("x" * 3990 + " robin@example.com on COM3 and more")
    assert "## What happened\n" + "x" * 3990 + " <email> o\n\n## This computer" in text
    assert "@exa" not in text and "robin" not in text
    assert text.endswith(" INFO cc.test: opened <port-2>\n")
    assert text.splitlines()[3] == (
        "Taken out before you saw it: 1 email address, 2 port names.")


def test_collect_report_writes_a_name_that_is_not_text_by_its_text(ring, here):
    lines = facts_of(diagnostics.collect_report("x", extra={1: "a", ("b", 2): 3, "c": 4}))
    assert "1: a" in lines and "('b', 2): 3" in lines and "c: 4" in lines


@pytest.mark.parametrize("given, said", [
    (246, None),
    (247, "Left out: 1 more fact, past the first 246."),
    (300, "Left out: 54 more facts, past the first 246."),
])
def test_collect_report_leaves_out_the_facts_past_what_a_report_takes_and_says_how_many(
        ring, here, given, said):
    lines = facts_of(diagnostics.collect_report(
        "x", extra={f"k{number:03d}": number for number in range(given)}))
    assert [line for line in lines if line.startswith("k")] == [
        f"k{number:03d}: {number}" for number in range(246 if said else given)]
    assert lines[-1] == said if said else lines[-1].startswith("version: ")


def test_collect_report_s_line_of_the_facts_past_the_first_stands_as_written(ring, monkeypatch):
    monkeypatch.setattr(diagnostics.redaction.Known, "here",
                        lambda: dataclasses.replace(HOST, network_names=("first",)))
    lines = facts_of(diagnostics.collect_report(
        "x", extra={f"k{number:03d}": number for number in range(247)}))
    assert lines[-1] == "Left out: 1 more fact, past the first 246."


def test_collect_report_keeps_a_long_note_whole_that_the_redactor_makes_short(ring, here):
    text = diagnostics.collect_report("password=" + "y" * 5000, include_logs=False)
    assert text.endswith("## What happened\npassword=<secret>\n\n## This computer and this app\n"
                         f"app: Cyber Controller\nfrozen: false\nplatform: "
                         f"{diagnostics.platform.platform()}\npython: "
                         f"{diagnostics.platform.python_version()}\nversion: "
                         f"{diagnostics.__version__}\n")


def test_the_report_keeps_what_was_asked_and_when_and_is_not_changed_after(ring):
    made = report(logs="this_run")
    assert (made.logs, made.made_at) == ("this_run", NOW)
    assert report(logs="none").logs == "none" and report(logs="log_file").logs == "log_file"
    with pytest.raises(dataclasses.FrozenInstanceError):
        made.text = "something else"  # type: ignore[misc]


@pytest.mark.parametrize("logs", ["logfile", "THIS_RUN", "", "None"])
def test_a_log_that_is_not_one_of_the_three_is_refused(ring, logs):
    with pytest.raises(ValueError, match="^logs$"):
        report(logs=logs)


def test_what_was_taken_out_and_not_looked_for_is_of_the_text_that_was_kept(ring):
    for number in range(300):
        said(ring, f"record {number:03d} " + "x" * 2000 + " password=hunter2")
    made = report(known=Known(network_names=("ab",)))
    kept = made.text.split("## Log of this run\n", 1)[1].splitlines()[1:]
    assert 0 < len(kept) < 300
    assert made.removed == {"secret": len(kept)}
    assert made.not_looked_for == {"network-name": 1}
    assert made.text.splitlines()[3:5] == [
        f"Taken out before you saw it: {len(kept)} secrets.",
        "Not looked for, as shorter than three letters (four for a secret), not text, "
        "past the first 5,000 values, "
        "or a part of an address that is looked for only whole: 1 network name."]


class Clock(datetime):
    """A clock that reads NOW, and five hours later where it is asked for local time."""

    @classmethod
    def now(cls, tz=None):
        if tz is not None:
            return NOW.astimezone(tz)
        return NOW.astimezone(timezone(timedelta(hours=5))).replace(tzinfo=None)


def test_with_no_time_handed_in_a_report_is_made_at_the_time_in_utc(ring, here, monkeypatch):
    monkeypatch.setattr(diagnostics, "datetime", Clock)
    made = build_report("it broke", facts={}, logs="none", known=HOST)
    assert made.made_at == NOW and made.made_at.utcoffset() == timedelta(0)
    made_line = f"Made 2026-11-23 14:05:09 UTC by Cyber Controller {diagnostics.__version__}."
    assert made.text.splitlines()[1] == made_line
    assert diagnostics.collect_report("it broke").splitlines()[1] == made_line
