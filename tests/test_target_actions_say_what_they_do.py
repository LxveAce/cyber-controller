"""Each action offered for a found target reaches that target, or its words say what it does
instead. What Marauder does with a line is read in its v1.20.0 source, esp32_marauder/
CommandLine.cpp, at the lines named."""
from __future__ import annotations

import types

from src.core import action_resolver, safety
from src.core.action_resolver import ActionResolver
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager, Origin
from src.models.action import ActionCategory, TargetAction
from src.models.device import Device
from src.models.target import Target, TargetType
from src.protocols import get_protocol, marauder

BSSID = "AA:BB:CC:DD:EE:01"


def _boards(*boards: tuple[str, str]) -> DeviceManager:
    """A device manager with these (port, firmware) boards connected, a Marauder on COM3 when
    none is named."""
    dm = DeviceManager(identify_on_connect=lambda: False)
    for port, firmware in boards or (("COM3", "marauder"),):
        dm.add_device(Device(port=port, firmware=firmware, connected=True))
    return dm


def _offered(target: Target, *boards: tuple[str, str]) -> dict[str, dict]:
    """Port -> action name -> what the board on that port offers for *target*."""
    return {offer.port: {action.name: action for action in offer.actions}
            for offer in ActionResolver(_boards(*boards)).offers(target)}


def _network(index: int | None = 2, ssid: str = "Lab", source: str = "COM3") -> Target:
    """An access point as the pool holds it after the board on *source* found it."""
    pool = TargetPool(EventBus())
    found = Target(mac=BSSID, target_type=TargetType.AP, ssid=ssid, channel=6,
                   device_source=source, extra={} if index is None else {"index": index})
    pool.add(found)
    return pool.get(found.key)


# ── Karma ─────────────────────────────────────────────────────────────

def test_karma_clone_is_not_offered_on_an_access_point():
    # CommandLine.cpp:900-914: `karma -p <n>` takes n as a place in probe_req_ssids, the names
    # heard in probe requests, not in the list of access points, and returns without a line when
    # n is past its end. An access point's number names some other probe, or nothing.
    actions = _offered(_network())["COM3"]

    assert "Karma Clone" not in actions
    assert not any(line.startswith("karma") for action in actions.values()
                   for line in action.lines)


def test_karma_stays_in_marauder_s_commands_with_its_danger():
    commands = {c.name: c for c in get_protocol("marauder").get_commands()}

    assert "karma -p <idx>" in commands
    assert safety.command_danger("karma -p 2", "marauder") == safety.LAB_ONLY


# ── Probe Flood ───────────────────────────────────────────────────────

def test_probe_flood_marks_the_network_before_it_floods():
    # CommandLine.cpp:1304-1309: `attack -t probe` floods the marked networks only, and with none
    # marked prints "You don't have any targets selected". `select -a <n>` marks by number
    # (:1860-1886).
    flood = _offered(_network(index=2))["COM3"]["Probe Flood"]

    assert flood.lines == ("select -a 2", "attack -t probe")
    assert flood.uses_index is True


def test_probe_flood_needs_the_number_the_board_that_found_the_network_gave_it():
    assert "Probe Flood" not in _offered(_network(index=None))["COM3"]
    elsewhere = _offered(_network(index=2), ("COM3", "marauder"), ("COM4", "marauder"))["COM4"]
    assert "Probe Flood" not in elsewhere


# ── Marks ─────────────────────────────────────────────────────────────

SWITCHES = ("Marauder's select switches this network's mark. If it was marked before, it is "
            "unmarked, and the attack goes to every network still marked.")
LEAVES_MARKED = "It leaves this network marked, so a later attack that uses the marks includes it."


def test_every_action_that_sends_select_says_that_it_switches_the_mark():
    # CommandLine.cpp:1860-1886: for each number given, a marked access point is unmarked and an
    # unmarked one is marked. `attack -t deauth` (:1191-1196) and `attack -t probe` (:1304-1309)
    # then go to every network that is marked.
    selecting = {action.name: action for actions in marauder.TARGET_ACTIONS.values()
                 for action in actions if "select -a {index}" in action.pre_commands}

    assert sorted(selecting) == ["Deauth AP", "Deauth Client's AP", "Probe Flood"]
    for action in selecting.values():
        assert action.description.endswith(". " + SWITCHES), action.name
        assert action.requires_selection is True, action.name


def test_what_a_board_offers_says_that_select_switches_the_mark():
    offered = _offered(_network())["COM3"]
    assert offered["Deauth AP"].description == "Disconnect all clients from this AP. " + SWITCHES
    assert offered["Probe Flood"].description == "Flood probe requests for this SSID. " + SWITCHES


def test_evil_portal_says_that_it_leaves_its_network_marked():
    # CommandLine.cpp:971-981: `evilportal -c setap <n>` names the portal after network n and
    # sets its mark, whatever it was, and nothing takes the mark off again.
    portal = _offered(_network())["COM3"]["Evil Portal"]

    assert portal.lines == ("evilportal -c setap 2", "evilportal -c start")
    assert portal.description == ("Spin up a captive-portal clone of this AP to harvest "
                                  "credentials. " + LEAVES_MARKED)


# ── A client ──────────────────────────────────────────────────────────

def test_deauth_of_a_client_says_that_it_deauths_the_client_s_whole_access_point():
    # The client is reached through its access point's number, and `attack -t deauth` with no
    # address (CommandLine.cpp:1176-1196) sends to broadcast from every marked access point.
    client = Target(mac="11:22:33:44:55:66", target_type=TargetType.CLIENT,
                    device_source="COM3", extra={"index": 0})

    actions = _offered(client)["COM3"]

    assert "Deauth Client" not in actions
    deauth = actions["Deauth Client's AP"]
    assert deauth.description == (
        "Disconnect every client of this client's access point. Marauder deauths by access "
        "point, not by client. " + SWITCHES)
    assert deauth.lines == ("select -a 0", "attack -t deauth")


# ── Beacon Clone ──────────────────────────────────────────────────────

def test_beacon_clone_adds_a_name_with_a_space_whole():
    # CommandLine.cpp:90-120: a line is split at spaces outside quotes, and `"` quotes.
    # `ssid -a -n` adds the one word after -n (:2194-2196).
    clone = _offered(_network(ssid="My Net"))["COM3"]["Beacon Clone"]

    assert clone.lines == ('ssid -a -n "My Net"', "attack -t beacon -l")


def test_beacon_clone_says_that_it_spams_the_whole_list():
    # CommandLine.cpp:1267-1278: `attack -t beacon -l` spams every name in the board's list.
    clone = _offered(_network())["COM3"]["Beacon Clone"]

    assert clone.description == (
        "Adds this network's name to the board's SSID list, then spams every name in that "
        "list, including ones added before.")


def test_a_name_with_an_apostrophe_in_it_still_gets_beacon_clone():
    # CommandLine.cpp:90-120: inside double quotes an apostrophe is a plain character.
    clone = _offered(_network(ssid="Bob's WiFi"))["COM3"]["Beacon Clone"]

    assert clone.lines == ("ssid -a -n \"Bob's WiFi\"", "attack -t beacon -l")


def test_a_name_with_a_quote_in_it_gets_no_beacon_clone():
    # CommandLine.cpp:96-102: a `"` inside the name would end the quotes there.
    said = _network(ssid='Say "hi"')

    assert "Beacon Clone" not in _offered(said)["COM3"]
    run = action_resolver.run_target_action(
        _boards(), said, "COM3", "Beacon Clone",
        lines=('ssid -a -n "Say "hi""', "attack -t beacon -l"), origin=Origin.PERSON,
        confirmed=True, settings=None, asked=action_resolver.AskedWords())
    assert (run.outcome, run.written) == ("missing", 0)


def test_a_long_name_is_cut_to_64_characters_inside_the_quotes():
    name = "".join(chr(ord("a") + i % 26) for i in range(70))

    clone = _offered(_network(ssid=name))["COM3"]["Beacon Clone"]

    assert clone.lines[0] == f'ssid -a -n "{name[:64]}"'


# ── What each action is, and how dangerous ────────────────────────────

def test_the_actions_that_send_into_the_air_are_attacks_and_lab_only():
    offered = _offered(_network())["COM3"]
    offered.update(_offered(Target(mac="11:22:33:44:55:66", target_type=TargetType.CLIENT,
                                   device_source="COM3", extra={"index": 0}))["COM3"])

    for name in ("Deauth AP", "Beacon Clone", "Probe Flood", "Evil Portal",
                 "Deauth Client's AP"):
        assert offered[name].category is ActionCategory.ATTACK, name
        assert offered[name].danger == safety.LAB_ONLY, name


def test_deauth_of_an_access_point_is_followed_for_the_deauths_it_causes():
    deauth = _offered(_network(index=3))["COM3"]["Deauth AP"]

    assert deauth.lines == ("select -a 3", "attack -t deauth")
    assert deauth.chain_events == ("deauth_detected",)


# ── A verb sent without what it needs ─────────────────────────────────

PRINTS_USAGE = ("As sent here the board only prints how to use it: it needs a saved signal or key "
                "that the app does not fill in.")


class _Port:
    """Stands in for a live serial connection and keeps what was written to it."""

    is_connected = True
    line_ending = "\n"

    def __init__(self) -> None:
        self.wire: list[str] = []

    def write(self, text: str) -> None:
        self.wire.append(text)


def _bare_verbs() -> list[tuple[str, Target, str, str]]:
    """(firmware, target, action, line) for each verb the app sends with nothing after it that
    the board needs."""
    return [
        # Flipper lfrfid_cli.c:135-138: no key type and data, and it prints its usage.
        ("flipper", Target(mac="H10301:1A2B3C", target_type=TargetType.RFID,
                           device_source="COM5"), "RFID Emulate", "rfid emulate"),
        # Bruce rf_commands.cpp:430-434: tx_from_file takes a file with no default.
        ("bruce", Target(mac="433920000", target_type=TargetType.SUBGHZ, device_source="COM5"),
         "SubGHz Replay", "subghz tx_from_file"),
    ]


def test_a_verb_sent_bare_says_that_the_board_only_prints_how_to_use_it():
    for firmware, target, name, line in _bare_verbs():
        action = _offered(target, ("COM5", firmware))["COM5"][name]
        assert action.lines == (line,), name
        assert action.needs_argument is True, name
        assert action.description.endswith(". " + PRINTS_USAGE), name
        assert action.category is ActionCategory.ATTACK, name
        assert action.danger == safety.LAB_ONLY, name


def test_a_verb_sent_bare_is_still_sent_when_confirmed():
    for firmware, target, name, line in _bare_verbs():
        dm = _boards(("COM5", firmware))
        port = dm._connections["COM5"] = _Port()
        # The person says yes to the words the app asked with.
        asked = action_resolver.AskedWords()
        offered = _offered(target, ("COM5", firmware))["COM5"][name]
        asked.ask((target.key, "COM5", name), action_resolver.ask_words(offered))

        run = action_resolver.run_target_action(
            dm, target, "COM5", name, lines=(line,), origin=Origin.PERSON, confirmed=True,
            settings=None, asked=asked)

        assert (run.outcome, run.written) == ("sent", 1), name
        assert port.wire == [line], name


def test_flipper_s_bare_subghz_tx_is_offered_as_the_test_signal_it_sends():
    # Flipper subghz_cli.c:171-193: with no arguments `subghz tx` keeps its defaults (key
    # 0x74BADE, 433.92 MHz, te 403, repeat 10) and transmits them; usage is printed only for
    # arguments that fail to parse. It replays nothing the app heard.
    signal = Target(mac="433920000", target_type=TargetType.SUBGHZ, device_source="COM5")

    offered = _offered(signal, ("COM5", "flipper"))["COM5"]

    assert list(offered) == ["SubGHz Test Signal"]
    test_signal = offered["SubGHz Test Signal"]
    assert test_signal.lines == ("subghz tx",)
    assert test_signal.description == (
        "Sends the Flipper's built-in test signal: a fixed Princeton key at 433.92 MHz, ten "
        "times. It is not a replay of a captured signal.")
    assert test_signal.category is ActionCategory.ATTACK
    assert test_signal.danger == "lab-only"
    assert test_signal.needs_argument is False


def test_flipper_s_list_of_commands_says_that_bare_subghz_tx_transmits_its_test_key():
    # Flipper subghz_cli.c:171-193: `uint32_t key = 0x0074BADE;` and `frequency = 433920000;`
    # are set before the arguments are read, and they are read only `if(furi_string_size(args))`.
    commands = {c.name: c for c in get_protocol("flipper").get_commands()}
    tx = commands["subghz tx <key_hex> <freq_hz> <te_us> <repeat> <device>"]

    assert tx.description == ("Transmit a SubGHz key (bare 'subghz tx' transmits the built-in "
                              "test key 0x0074BADE at 433.92 MHz, ten times)")
    assert tx.danger == safety.LAB_ONLY


# ── A value that cannot be sent ───────────────────────────────────────

QUOTED = TargetAction("Add Name", "ssid -l", "Add this network's name", ActionCategory.UTILITY,
                      pre_commands=['ssid -a -n "{ssid}"'], refuse_value='"')


def _with_table(monkeypatch, *actions: TargetAction) -> None:
    table = types.SimpleNamespace(TARGET_ACTIONS={TargetType.AP: list(actions)})
    monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)


def test_an_action_refuses_no_value_unless_it_says_so():
    assert TargetAction("Sniff PMKID", "sniffpmkid", "Capture PMKID").refuse_value == ""


def test_an_action_is_left_out_when_a_value_it_fills_in_carries_a_refused_character(
        monkeypatch):
    _with_table(monkeypatch, QUOTED)
    said = _network(ssid='Say "hi"')

    assert _offered(said) == {}
    assert ActionResolver(_boards()).resolve(said) == {}


def test_the_action_s_own_characters_are_no_reason_to_leave_it_out(monkeypatch):
    _with_table(monkeypatch, QUOTED)

    (added,) = _offered(_network(ssid="My Net"))["COM3"].values()

    assert added.lines == ('ssid -a -n "My Net"', "ssid -l")


def test_a_refused_character_in_the_command_itself_leaves_the_action_out(monkeypatch):
    _with_table(monkeypatch, TargetAction("Join", 'join "{ssid}"', "Join this network",
                                          ActionCategory.UTILITY, refuse_value="'\""))
    assert _offered(_network(ssid="Bob's")) == {}
    assert _offered(_network(ssid='Say "hi"')) == {}
    assert _offered(_network(ssid="Bobs"))["COM3"]["Join"].lines == ('join "Bobs"',)


def test_a_refused_character_in_a_value_the_action_does_not_fill_in_is_no_reason(monkeypatch):
    _with_table(monkeypatch, TargetAction("Track", "track {mac}", "Track this network",
                                          ActionCategory.MONITOR, refuse_value='"'))
    assert _offered(_network(ssid='Say "hi"'))["COM3"]["Track"].lines == (f"track {BSSID}",)


def test_a_refused_character_cut_off_with_the_end_of_a_long_value_is_no_reason(monkeypatch):
    _with_table(monkeypatch, QUOTED)
    name = "N" * 64 + '"'

    (added,) = _offered(_network(ssid=name))["COM3"].values()

    assert added.lines == (f'ssid -a -n "{"N" * 64}"', "ssid -l")


def test_a_value_that_cannot_be_sent_and_a_number_that_is_missing_each_leave_an_action_out(
        monkeypatch):
    # The refusal and the number are two reasons, and either one is enough.
    _with_table(monkeypatch, TargetAction(
        "Mark", "attack -t probe", "Mark and flood", ActionCategory.ATTACK,
        pre_commands=["select -a {index}", 'ssid -a -n "{ssid}"'], refuse_value='"'))

    assert _offered(_network(ssid='Say "hi"', index=2)) == {}
    assert _offered(_network(ssid="Lab", index=None)) == {}
    assert _offered(_network(ssid="Lab", index=2, source="COM3"), ("COM3", "marauder"),
                    ("COM4", "marauder"))["COM3"]["Mark"].lines == (
        "select -a 2", 'ssid -a -n "Lab"', "attack -t probe")
    elsewhere = _offered(_network(ssid="Lab", index=2), ("COM3", "marauder"),
                         ("COM4", "marauder"))
    assert "COM4" not in elsewhere


def test_a_refused_character_that_only_the_template_loses_is_no_reason(monkeypatch):
    # The template's own braces are what the substitution takes out; the line holds fewer of
    # them than the template, which is no value brought in.
    _with_table(monkeypatch, TargetAction("Track", "track {mac}", "Track this network",
                                          ActionCategory.MONITOR, refuse_value="{"))

    assert _offered(_network())["COM3"]["Track"].lines == (f"track {BSSID}",)


def test_the_filter_looks_at_the_lines_and_not_at_the_target_s_name(monkeypatch):
    _with_table(monkeypatch, TargetAction("Track", "track {mac}", "Track this network",
                                          ActionCategory.MONITOR, refuse_value='"'),
                QUOTED)
    said = _network(ssid='Say "hi"')

    assert list(_offered(said)["COM3"]) == ["Track"]
