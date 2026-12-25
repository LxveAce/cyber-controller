from __future__ import annotations

from src.core.op_spec import op_command
from src.protocols import get_protocol


def _by_name(fw):
    return {c.name: c for c in get_protocol(fw).get_commands()}


def test_esp_at_wire_strings():
    b = _by_name("esp_at")
    assert op_command(b['AT+CWSAP="<ssid>","<pwd>",<chl>,<ecn>'], "evil pass123 6 3") == 'AT+CWSAP="evil","pass123",6,3'
    assert op_command(b['AT+BLENAME="<name>"'], "FakeTag") == 'AT+BLENAME="FakeTag"'
    assert op_command(b["AT+BLEADVPARAM=<int_min>,<int_max>,<adv_type>,<own_addr>,<chan_map>"],
                      "100 200 0 0 7") == "AT+BLEADVPARAM=100,200,0,0,7"


def test_offensive_verbs_emit_correct_wire_string():
    gb = _by_name("ghost_esp")
    assert op_command(gb["aerialspoof <id> <lat> <lon> <alt>"], "1 45.0 -70.0 100") == "aerialspoof 1 45.0 -70.0 100"
    assert op_command(gb["ir send <path> <button>"], "/ir/tv.ir POWER") == "ir send /ir/tv.ir POWER"
    assert op_command(gb["nfc emulate uid <uid>"], "04AABBCC") == "nfc emulate uid 04AABBCC"
    assert op_command(gb["attack -hsd"]) == "attack -hsd"
    fb = _by_name("flipper")
    assert op_command(fb["ir tx <protocol> <address> <command>"], "NEC 0x04 0x08") == "ir tx NEC 0x04 0x08"
    assert op_command(fb["rfid emulate <key_type> <key_data>"], "EM4100 1234567890") == "rfid emulate EM4100 1234567890"
    assert op_command(fb["subghz tx <key_hex> <freq_hz> <te_us> <repeat> <device>"],
                      "AABBCC 433920000 400 5 0") == "subghz tx AABBCC 433920000 400 5 0"
    mb = _by_name("marauder")
    assert op_command(mb["findmy -t <idx>"], "3") == "findmy -t 3"
    assert op_command(mb["attack -t funny"]) == "attack -t funny"  # no-arg → verbatim
