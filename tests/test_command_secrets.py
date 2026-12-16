"""A command goes into the activity log as typed, without its password. The cases are the
firmware command tables themselves: every entry with a password in it, and every entry without."""
from __future__ import annotations

import logging
import re

import pytest

from src.core import command_secrets, diagnostics, redaction
from src.core.command_secrets import (
    ALSO,
    REMOVED,
    SECRET_NAMES,
    lines_without_secrets,
    password_start,
    rule_for,
    without_secrets,
)
from src.protocols import get_protocol, list_protocols
from src.security.audit_trail import AuditTrail

PASSWORD = "hunter2 with spaces"
PLACEHOLDER = re.compile(r"[<\[]([^<>\[\]]*)[>\]]")
CARRY_A_PASSWORD = {
    "marauder": {"join -a <idx> -p <pwd>"},
    "ghost-esp": {"connect <ssid> [pass]", "attack -s <password>", "attack -g <ssid> <password>",
                  "saeflood <password>", "apcred <ssid> <pwd>", "wigle API <name>:<token>"},
    "bruce": {"wifi add <ssid> <pwd>", "decrypt <path> <pwd>", "encrypt <path> <pwd>",
              "crypto decrypt_from_file <path> <pwd>", "crypto encrypt_to_file <path> <pwd>",
              "crypto type_from_file <path> <pwd>"},
    "esp_at": {'AT+CWSAP="<ssid>","<pwd>",<chl>,<ecn>'},
    "quartermaster-node": {"#HUB,<channel>,<psk>"},
}


def entries() -> list[tuple[str, str]]:
    """Every command of every firmware table, as ``(firmware, entry)``."""
    return sorted({(name, info.name) for name in list_protocols()
                   for info in get_protocol(name).get_commands()})


def has_password(entry: str) -> bool:
    return any(name.lower() in SECRET_NAMES for name in PLACEHOLDER.findall(entry))


def typed(entry: str) -> str:
    """The entry as a user would type it: a value for each placeholder, a number for a channel."""
    def value(found: re.Match[str]) -> str:
        name = found.group(1).lower()
        return PASSWORD if name in SECRET_NAMES else "6" if name == "channel" else "NET7"
    return PLACEHOLDER.sub(value, entry)


def before_the_password(command: str) -> str:
    """*command* up to the field its password is in: the last space before it, for an AT
    command the last comma or the equals sign, for a node command the last comma."""
    before = command[:command.index(PASSWORD)]
    separators = ("=," if command.upper().startswith("AT+")
                  else "," if command.startswith("#") else " ")
    return before[:max(before.rfind(separator) for separator in separators) + 1]


WITH_A_PASSWORD = [(firmware, entry) for firmware, entry in entries() if has_password(entry)]
WITH_A_PASSWORD += [("no table", entry) for entry in ALSO]
WITHOUT = [(firmware, entry) for firmware, entry in entries() if not has_password(entry)]


def test_the_tables_name_these_commands_as_carrying_a_password_and_no_others():
    found: dict[str, set[str]] = {}
    for firmware, entry in entries():
        if has_password(entry):
            found.setdefault(firmware, set()).add(entry)

    assert found == CARRY_A_PASSWORD
    assert len(WITHOUT) > 200, "the tables were not read"


@pytest.mark.parametrize("firmware, entry", WITH_A_PASSWORD,
                         ids=[f"{f}: {e}" for f, e in WITH_A_PASSWORD])
def test_the_password_of_every_such_command_is_taken_out(firmware, entry):
    command = typed(entry)

    recorded, removed = without_secrets(command)

    assert removed is True
    assert "hunter2" not in recorded and "spaces" not in recorded
    assert recorded == before_the_password(command) + REMOVED, "more was taken, or less"


@pytest.mark.parametrize("firmware, entry", WITHOUT, ids=[f"{f}: {e}" for f, e in WITHOUT])
def test_a_command_with_no_password_is_recorded_as_typed(firmware, entry):
    command = typed(entry)

    assert without_secrets(command) == (command, False)


@pytest.mark.parametrize("command, recorded", [
    ("join -p hunter2 -a 3", "join -p [removed]"),
    ("JOIN -A 3 -P hunter2", "JOIN -A 3 -P [removed]"),
    ("join   -a 3   -p   hunter2", "join   -a 3   -p   [removed]"),
    ("  join -a 3 -p hunter2", "  join -a 3 -p [removed]"),
    ("unlock hunter2", "unlock [removed]"),
    ("UNLOCK  hunter2 and more", "UNLOCK  [removed]"),
    ("connect NET7 hunter2", "connect NET7 [removed]"),
    ("wigle API me:hunter2", "wigle API [removed]"),
    ("crypto encrypt_to_file /a.txt hunter2", "crypto encrypt_to_file /a.txt [removed]"),
    ("apcred NET7 hunter2 token another-secret", "apcred NET7 [removed]"),
    ('AT+CWJAP="NET7","hunter2"', 'AT+CWJAP="NET7",[removed]'),
    ('at+cwsap="NET7","hunter2",5,3', 'at+cwsap="NET7",[removed]'),
    (' AT+CWSAP = "NET7", "hunter2"', ' AT+CWSAP = "NET7",[removed]'),
], ids=lambda value: value if "[removed]" not in value else "")
def test_a_password_is_taken_out_however_the_command_is_typed(command, recorded):
    assert without_secrets(command) == (recorded, True)


@pytest.mark.parametrize("command, recorded", [
    ("link --password hunter2 --retry 3", "link --password [removed]"),
    ("link -psk hunter2", "link -psk [removed]"),
    ("link --key hunter2", "link --key [removed]"),
    ("settings set ap_password hunter2", "settings set ap_password [removed]"),
    ("settings wifi-pass hunter2", "settings wifi-pass [removed]"),
    ("wifi set psk=hunter2 channel=6", "wifi set psk=[removed]"),
    ("ap PASSWORD=hunter2", "ap PASSWORD=[removed]"),
    ("ap api_secret=hunter2", "ap api_secret=[removed]"),
    ("ap password= hunter2", "ap password= [removed]"),
    ("token hunter2", "token [removed]"),
    ("link --auth hunter2", "link --auth [removed]"),
    ("link --cookie hunter2", "link --cookie [removed]"),
    ("link --sid hunter2", "link --sid [removed]"),
    ("link --apikey hunter2", "link --apikey [removed]"),
    ("link authorization=hunter2", "link authorization=[removed]"),
], ids=lambda value: value if "[removed]" not in value else "")
def test_what_follows_a_word_that_names_a_secret_is_taken_out_on_any_firmware(command, recorded):
    assert without_secrets(command) == (recorded, True)


@pytest.mark.parametrize("command, recorded", [
    # A firmware that reads quotes takes "my net" for one word. The cut is then early, not late.
    ('connect "my net" hunter2', 'connect "my [removed]'),
    ('AT+CWSAP="my,net","hunter2",5,3', 'AT+CWSAP="my,[removed]'),
    ('AT+CWSAP="NET7,"hunter2",5,3', 'AT+CWSAP="NET7,[removed]'),
    ("apcred my net hunter2", "apcred my [removed]"),
])
def test_a_name_with_a_space_or_a_comma_in_it_costs_part_of_the_name_and_no_password(
        command, recorded):
    assert without_secrets(command) == (recorded, True)


@pytest.mark.parametrize("command", [
    "scanap", "join -a 3", "join", "led -p rainbow", "attack -t deauth", "unlock", "", "   ",
    "sniffpmkid -c 6 -d", "settings -s ForcePMKID enable", "passive=1", "wifi add", "apcred NET7",
    "stopscan --passive", "ssid -a -n password", "info password", "connect NET7", "wigle API",
    "AT+CWJAP?", "AT+CWJAP", 'AT+CWSAP="NET7"', "AT+CWLAP", 'AT+PING="password","x"',
    "storage copy /pass.txt /b.txt", "evilportal -c sethtml pass.html x", "password=",
    "storage copy /sd/wifi_pass /b.txt", "ls /sd/my-key now",
    "badusb keysend ctrl a", "settings get ap_password", "nfc hardnested known 0 A FFFFFFFFFFFF",
    "bypass 3", "keyboard on", "tokens 5", "ssid -a -n unlock now",
])
def test_nothing_is_taken_from_a_command_that_only_looks_a_little_like_one(command):
    assert without_secrets(command) == (command, False)


def test_a_table_entry_is_read_for_where_its_password_is():
    assert rule_for("scanap") is None
    assert rule_for("settings -s <key> enable") is None
    assert rule_for("join -a <idx> -p <pwd>") == (("join",), "-p", 1)
    assert rule_for("attack -g <ssid> <password>") == (("attack",), "-g", 2)
    assert rule_for("wifi add <ssid> <pwd>") == (("wifi", "add"), None, 3)
    assert rule_for("connect <ssid> [pass]") == (("connect",), None, 2)
    assert rule_for("wigle API <name>:<token>") == (("wigle", "api"), None, 2)
    assert rule_for('AT+CWSAP="<ssid>","<pwd>",<chl>,<ecn>') == (("at+cwsap",), None, 2)


@pytest.mark.parametrize("entry", ["<password>", "-p <pwd>", "<ssid> <pwd>"])
def test_an_entry_that_starts_with_no_word_of_its_own_is_refused(entry):
    # Its rule would fit every command and take the end off each.
    with pytest.raises(ValueError, match="no word of its own"):
        rule_for(entry)


def test_the_rules_are_read_from_the_tables_once():
    command_secrets._rules.cache_clear()

    first = command_secrets._rules()

    assert first is command_secrets._rules()
    assert {(("join",), "-p", 1), (("unlock",), None, 1), (("at+cwjap",), None, 2)} <= first


@pytest.mark.parametrize("firmware, entry", WITH_A_PASSWORD,
                         ids=[f"{f}: {e}" for f, e in WITH_A_PASSWORD])
def test_a_password_that_begins_the_next_line_is_taken_out_with_that_line(firmware, entry):
    # Lines are separate commands. Drop the whole line containing the password so a fragment
    # cannot survive across the line break.
    command = typed(entry)
    before = before_the_password(command).rstrip(" ")

    recorded, removed = lines_without_secrets([before, command[len(before):].lstrip(" "), "x"])

    assert (recorded, removed) == ([without_secrets(before)[0], REMOVED, "x"], True)


@pytest.mark.parametrize("lines, recorded", [
    (["join -a 3 -p hunter2", "channel -s 6"], ["join -a 3 -p [removed]", "channel -s 6"]),
    (["select -a 3", "join -a 3 -p hunter2"], ["select -a 3", "join -a 3 -p [removed]"]),
    (["join -a 3 -p", "  hunter2  two"], ["join -a 3 -p", REMOVED]),
    (["settings set ap_password", "hunter2"], ["settings set ap_password", REMOVED]),
    (["ap password=", "hunter2"], ["ap password=", REMOVED]),
    (['AT+CWJAP="NET7",', '"hunter2",x'], ['AT+CWJAP="NET7",[removed]', REMOVED]),
    (["select -a 3", "token=hunter2 x"], ["select -a 3", "token=[removed]"]),
], ids=["in the first line", "in the last line", "after a flag", "after a name",
        "after a name and an equals sign", "after the comma of an AT command",
        "in its own line after one with none"])
def test_each_line_of_a_run_loses_its_password(lines, recorded):
    assert lines_without_secrets(lines) == (recorded, True)


@pytest.mark.parametrize("lines", [
    ["select -a 3", "join -a 3 -p"], ["join -a 3 -p", ""], ["join -a 3", "-p hunter2"],
    ['AT+CWJAP="NET7"', "hunter2"], [],
], ids=["a last line that ends in a flag", "an empty line after a flag",
        "a flag that begins the next line", "an AT command whose password is not due",
        "no line"])
def test_lines_whose_password_is_not_due_are_recorded_as_they_are(lines):
    assert lines_without_secrets(lines) == (lines, False)


#: Thirty-two hex digits that stand nowhere else.
KEY = "5f3a9c1e7b2d4f608a1c3e5d7f9b0a2c"
#: A hub command where its key can be placed, and what is kept of the line: all before the key.
#: ``{key}`` is the key and ``{sum}`` what follows it, a checksum or none.
PLACED = [
    ("#HUB,6,{key}{sum}", "#HUB,6,"),
    ("#HUB,,{key}{sum}", "#HUB,,"),
    ("#hub,11,{key}{sum}", "#hub,11,"),
    ("#HUB,6 {key}{sum}", "#HUB,6 "),
    ("#HUB,6,,{key}{sum}", "#HUB,6,"),
    ("#HUB,,,{key}{sum}", "#HUB,,"),
    ("sent:#HUB,6,{key}{sum}", "sent:#HUB,6,"),
    ('line="#HUB,6,{key}{sum}"', 'line="#HUB,6,'),
    ("port=COM7 cmd=#HUB,6,{key}{sum}", "port=COM7 cmd=#HUB,6,"),
    ("'#HUB,,{key}{sum}'", "'#HUB,,"),
    ("#TO,a1b2c3d4e5f6,HUB,6,{key}{sum}", "#TO,a1b2c3d4e5f6,HUB,6,"),
    ("#TO,a1b2c3d4e5f6,hub,,{key}{sum}", "#TO,a1b2c3d4e5f6,hub,,"),
    ("#to,a1b2c3d4e5f6,#Hub,6,{key}{sum}", "#to,a1b2c3d4e5f6,#Hub,6,"),
    ("sent:#TO,a1b2c3d4e5f6,HUB,6,{key}{sum}", "sent:#TO,a1b2c3d4e5f6,HUB,6,"),
    ("#TO,HUB,6,{key}{sum}", "#TO,HUB,6,"),
    ("#TO,a1b2c3d4e5f6 HUB,6,{key}{sum}", "#TO,a1b2c3d4e5f6 HUB,6,"),
    ("#TO,a1b2c3d4e5f6HUB,6,{key}{sum}", "#TO,a1b2c3d4e5f6HUB,6,"),
    ("#TO,aa:bb:cc:dd:ee:ff,HUB,,{key}{sum}", "#TO,aa:bb:cc:dd:ee:ff,HUB,,"),
]
#: A hub command where it cannot: what follows its name is not a comma, a channel and a key.
#: Nothing after the name is kept.
NOT_PLACED = [
    ("#HUB,{key}{sum}", "#HUB"),
    ("#HUB,{key},6{sum}", "#HUB"),
    ("#HUB,165,{key}{sum}", "#HUB"),
    ("#HUB;6;{key}{sum}", "#HUB"),
    ("#HUB 6,{key}{sum}", "#HUB"),
    ("#HUB 6 {key}{sum}", "#HUB"),
    ("#HUB*69,6,{key}{sum}", "#HUB"),
    ('"#HUB","6","{key}{sum}"', '"#HUB'),
    ("cmd=#HUB:6:{key}{sum}", "cmd=#HUB"),
    ("#HUB6,{key}{sum}", "#HUB"),
    ("#HUB_6_{key}{sum}", "#HUB"),
    ("#TO,a1b2c3d4e5f6,HUB,{key}{sum}", "#TO,a1b2c3d4e5f6,HUB"),
    ("#TO;a1b2c3d4e5f6;HUB;6;{key}{sum}", "#TO;a1b2c3d4e5f6;HUB"),
    ("#TO a1b2c3d4e5f6 HUB 6 {key}{sum}", "#TO a1b2c3d4e5f6 HUB"),
    ('"#TO","a1b2c3d4e5f6","HUB","6","{key}{sum}"', '"#TO","a1b2c3d4e5f6","HUB'),
    ("#TO,a1b2c3d4e5f6,HUB6,{key}{sum}", "#TO,a1b2c3d4e5f6,HUB"),
]
#: No checksum, a whole one, and three broken ones.
SUMS = ["", "*69", "*6", "*ZZ", "**69"]
HUB_LINES = list(dict.fromkeys(
    (case(form.format(key=KEY, sum=ending)), case(kept))
    for form, kept in PLACED + NOT_PLACED for ending in SUMS
    for case in (str, str.upper, str.lower)))
HUB_IDS = [re.sub(KEY, "<key>", line, flags=re.IGNORECASE) for line, _kept in HUB_LINES]


@pytest.mark.parametrize("line, kept", HUB_LINES, ids=HUB_IDS)
def test_the_key_of_a_hub_command_is_in_no_recorded_command(line, kept):
    recorded, removed = without_secrets(line)

    assert KEY not in recorded.lower()
    assert (recorded, removed) == (kept + REMOVED, True)


@pytest.mark.parametrize("line, kept", HUB_LINES, ids=HUB_IDS)
def test_the_key_of_a_hub_command_is_found_in_a_line_of_other_words(line, kept):
    assert password_start(line) == len(kept)
    assert password_start(f"12:01:07 wrote {line}") == len("12:01:07 wrote " + kept)
    assert KEY not in line[:password_start(line)].lower()


def test_the_key_of_a_hub_command_is_in_no_report(monkeypatch):
    lines = [line for line, _kept in HUB_LINES]
    # A report holds the newest lines of the log only, so it is made of a hundred at a time.
    for first in range(0, len(lines), 100):
        ring = diagnostics.RingLogHandler()
        monkeypatch.setattr(diagnostics, "_RING", ring)
        for line in lines[first:first + 100]:
            ring.emit(logging.LogRecord("cc.board", logging.DEBUG, __file__, 1, "wrote %s",
                                        (line,), None))

        report = diagnostics.build_report("", facts={}, logs="this_run",
                                          known=redaction.Known())

        assert report.text.count("wrote ") == len(lines[first:first + 100]), "lines not read"
        assert [line for line in report.text.splitlines() if KEY in line.lower()] == []


@pytest.mark.parametrize("command", [
    "#TO,a1b2c3d4e5f6,PLAN,4,US,07fe,0001,30,80,110,1",
    "#TO,a1b2c3d4e5f6,LED,rgb,8,1",
    "#TO,a1b2c3d4e5f6,IDENT,10",
    "#TO,a1b2c3d4e5f6,HELLO",
    "#TO,a1b2c3d4e5f6,REBOOT",
], ids=["PLAN", "LED", "IDENT", "HELLO", "REBOOT"])
def test_a_command_passed_on_to_another_board_keeps_its_arguments(command):
    for line in (command, command + "*5A", command.lower()):
        assert without_secrets(line) == (line, False)
        assert password_start(f"wrote {line} to COM7") is None


@pytest.mark.parametrize("command", [
    "#HUB", "#HUB,", "#HUB,6", "#TO,a1b2c3d4e5f6,HUB", "#TO,a1b2c3d4e5f6,HUB,6",
    'ssid -a -n "#Hub"', 'ssid -a -n "#Hubble 5G"', "#HUBS,6,7", "#PAIR,60",
    "#ADMIT,a1b2c3d4e5f6", 'ssid -a -n "#Tools at github.com 2"',
])
def test_a_hub_command_with_no_key_after_it_is_recorded_as_typed(command):
    assert without_secrets(command) == (command, False)
    assert password_start(command) is None


@pytest.mark.parametrize("lines", [
    ["#HUB,6,", KEY], ["#HUB,6", KEY], ["#HUB,", f"6,{KEY}"], ["#HUB", f"6,{KEY}"],
    ["#HUB", f",6,{KEY}"], ["#TO,a1b2c3d4e5f6,HUB", f"6,{KEY}"],
], ids=["after the channel's comma", "after the channel", "after the name's comma",
        "after the name", "before the name's comma", "after a name passed on"])
def test_a_key_that_begins_the_next_line_of_a_run_goes_with_that_line(lines):
    recorded, removed = lines_without_secrets(lines)

    assert removed is True
    assert recorded[1] == REMOVED and KEY not in "".join(recorded)


def test_a_hub_key_is_held_against_the_other_lines_of_its_run_without_its_checksum():
    lines = [f"sent:#HUB,6,{KEY}*69", f"#TO,a1b2c3d4e5f6,IDENT,{KEY.upper()}", "#PAIR,69"]

    assert lines_without_secrets(lines) == (
        ["sent:#HUB,6,[removed]", "#TO,a1b2c3d4e5f6,IDENT,[removed]", "#PAIR,69"], True)


@pytest.mark.parametrize("form, kept", NOT_PLACED, ids=[form for form, _kept in NOT_PLACED])
def test_a_key_that_could_not_be_placed_is_held_against_the_other_lines_of_its_run(form, kept):
    for ending in SUMS:
        for case in (str, str.upper, str.lower):
            lines = [KEY, case(form.format(key=KEY, sum=ending)), KEY.upper(),
                     f'note "{KEY}" kept', "#STOP"]

            recorded, removed = lines_without_secrets(lines)

            assert KEY not in "".join(recorded).lower()
            assert (recorded, removed) == ([REMOVED, case(kept) + REMOVED, REMOVED,
                                            f"note {REMOVED} kept", "#STOP"], True)


def test_a_key_that_could_not_be_placed_goes_from_each_later_line_as_it_is_met():
    run = command_secrets.Run()

    assert [run.without_secrets(line) for line in (KEY, f"#HUB;6;{KEY}*69", KEY, "#PAIR,69")] == [
        (KEY, False), ("#HUB[removed]", True), (REMOVED, True), ("#PAIR,69", False)]


def test_a_key_in_a_line_that_went_whole_is_held_against_the_lines_after_it():
    lines = ["#HUB", f"6;{KEY}*69", f"#TO,a1b2c3d4e5f6,IDENT,{KEY}"]

    assert lines_without_secrets(lines) == (
        ["#HUB", REMOVED, "#TO,a1b2c3d4e5f6,IDENT,[removed]"], True)


def test_what_stands_before_a_key_that_could_not_be_placed_is_held_with_it():
    # No piece is too short to hold: the channel goes from the other lines of the run too.
    assert lines_without_secrets([f"#HUB;6;{KEY}", "channel -s 6", "channel -s 11"]) == (
        ["#HUB[removed]", "channel -s [removed]", "channel -s 11"], True)


@pytest.mark.parametrize("lines, markers", [
    (["join -p=Amber951 -p=Cedar763", "echo (amber951) tag=Cedar763"],
     ["Amber951", "Cedar763"]),
    (["token=", "", "Birch573", "echo [Birch573]"], ["Birch573"]),
    (["#TO,board,", f"HUB,6,{KEY}*69", f"echo prefix{KEY.upper()}suffix"], [KEY]),
    (["#HUB,6,", KEY + "*69", f"echo prefix{KEY}suffix"], [KEY]),
    ([f"#HUBS,6,{KEY}*69", f"echo ({KEY})"], [KEY]),
    (["wifi add Guest Pine804", "echo <pine804>"], ["Pine804"]),
])
def test_run_masks_echoes_before_each_audit_append(tmp_path, lines, markers):
    trail = AuditTrail(tmp_path / "activity.jsonl")
    run = command_secrets.Run()
    for line in [*lines, "status ready"]:
        shown, _ = run.without_secrets(line)
        trail.record("serial_command", {"command": shown})
        trail.flush()
        disk = trail.path.read_text("utf-8")
        assert all(marker.lower() not in disk.lower() for marker in markers)
    assert "status ready" in disk
    assert trail.verify_integrity() == (True, -1)
    label = f"label={markers[0]}"
    assert command_secrets.Run().without_secrets(label) == (label, False)
    batch, removed = lines_without_secrets([label, *lines])
    assert removed and all(marker.lower() not in str(batch).lower() for marker in markers)
