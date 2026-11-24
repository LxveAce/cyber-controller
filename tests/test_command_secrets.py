"""A command goes into the activity log as typed, without its password. The cases are the
firmware command tables themselves: every entry with a password in it, and every entry without."""
from __future__ import annotations

import re

import pytest

from src.core import command_secrets
from src.core.command_secrets import (
    ALSO,
    REMOVED,
    SECRET_NAMES,
    lines_without_secrets,
    rule_for,
    without_secrets,
)
from src.protocols import get_protocol, list_protocols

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
}


def entries() -> list[tuple[str, str]]:
    """Every command of every firmware table, as ``(firmware, entry)``."""
    return sorted({(name, info.name) for name in list_protocols()
                   for info in get_protocol(name).get_commands()})


def has_password(entry: str) -> bool:
    return any(name.lower() in SECRET_NAMES for name in PLACEHOLDER.findall(entry))


def typed(entry: str) -> str:
    """The entry as a user would type it: a value for each placeholder."""
    return PLACEHOLDER.sub(
        lambda found: PASSWORD if found.group(1).lower() in SECRET_NAMES else "NET7", entry)


def before_the_password(command: str) -> str:
    """*command* up to the field its password is in: the last space before it, or for an AT
    command the last comma or the equals sign."""
    before = command[:command.index(PASSWORD)]
    separators = "=," if command.upper().startswith("AT+") else " "
    return before[:max(before.rfind(separator) for separator in separators) + 1]


WITH_A_PASSWORD = [(firmware, entry) for firmware, entry in entries() if has_password(entry)]
WITH_A_PASSWORD += [("no table", entry) for entry in ALSO]
WITHOUT = [(firmware, entry) for firmware, entry in entries() if not has_password(entry)]


def test_the_tables_name_these_commands_as_carrying_a_password_and_no_others():
    # A new entry with a password in it shows up here. Look at what is recorded for it.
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


# -- the lines of a run -------------------------------------------------------------------------

@pytest.mark.parametrize("firmware, entry", WITH_A_PASSWORD,
                         ids=[f"{f}: {e}" for f, e in WITH_A_PASSWORD])
def test_a_password_that_begins_the_next_line_is_taken_out_with_that_line(firmware, entry):
    # Read as one text, the two lines would be cut where the password begins. Each line is a
    # command of its own, so the line that holds it goes whole, as the rest of a line does
    # after a password within one.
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
