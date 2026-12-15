import pytest

from src.core.field.files import LineBuffer
from src.core.qmnode import wire


def test_split_ack_preserves_empty_detail():
    lines = LineBuffer(4096)
    assert lines.feed(b"boot\n@A,11,HEL") == ["boot"]
    assert wire.parse("boot") is None
    assert wire.parse("@Z,9*4F") is None
    (line,) = lines.feed(b"LO,ok,*07\r\n")
    frame = wire.parse(line)
    assert frame == wire.Frame("A", ("11", "HELLO", "ok", ""), True, None, 11)
    assert wire.decode(frame) == wire.Ack(11, "HELLO", "ok", "")


def test_damaged_and_unsupported_records():
    for line, sum_ok in (
        ("@A,11,HELLO,ok,*06", False),
        ("@A,12,HELLO,ok,,extra*52", True),
        ("@H,2,001122334455,1.0,1.0,8,0,c5,wifi24,US,0,idle*2D", True),
        ("@B,8,95,02:00:00:00:00:02,1,-55,6,,fG42*41", True),
        ("@R,001122334455,@R,001122334455,@L,18,ready*2E", True),
    ):
        frame = wire.parse(line)
        assert frame.sum_ok is sum_ok
        with pytest.raises(ValueError):
            wire.decode(frame)


def test_relay_keeps_the_child_sequence_and_result():
    frame = wire.parse("@R,001122334455,@A,6,PLAN,err,version*69")
    assert frame.origin == "001122334455"
    assert frame.seq is None
    assert wire.decode(frame) == wire.Relayed(frame.origin, wire.Ack(6, "PLAN", "err", "version"))


def test_node_and_hub_reports():
    hello = wire.decode(wire.parse("@H,1,001122334455,1.0,1.0,8,0,c5,wifi24+ble,US,0,idle*6E"))
    assert hello.capabilities == ("wifi24", "ble")
    status = wire.decode(wire.parse("@S,13,1000,2,234,8,7,3,4,12345,run*07"))
    assert status == wire.Status(13, 1000, 2, 234, 8, 7, 3, 4, 12345, "run")
    assert wire.decode(wire.parse("@C,14,6,8,1,run,45,2*0F")).relayed == 45
    new = wire.decode(wire.parse("@N,15,001122334455,new,,,0,0*1A"))
    assert new.heard_ms is new.rssi is new.hops is None
    up = wire.decode(wire.parse("@N,16,001122334455,up,10,-70,2,1,aabbccddeeff,2*7A"))
    assert (up.via, up.hops, up.rssi) == ("aabbccddeeff", 2, -70)
    assert wire.decode(wire.parse("@J,17,001122334455,-40,1.3.1,c5*2C")).board == "c5"
    assert wire.decode(wire.parse("@L,18,ready*2E")) == wire.Note(18, "ready")


def test_observations_keep_radio_values_and_decode_names():
    wifi = wire.decode(wire.parse("@W,7,40,02:00:00:00:00:01,-68,11,2462,3,4,5,102,412cff*05"))
    assert isinstance(wifi, wire.WifiSeen)
    assert (wifi.age_ms, wifi.rssi, wifi.channel, wifi.mhz) == (40, -68, 11, 2462)
    assert (wifi.auth, wifi.pairwise, wifi.group, wifi.flags) == (3, 4, 5, 0x102)
    assert wifi.ssid == "A,\ufffd" and wifi.wps and not wifi.hidden

    ble = wire.decode(wire.parse("@B,8,95,02:00:00:00:00:02,1,-55,6,,ff42*60"))
    assert isinstance(ble, wire.BleSeen)
    assert (ble.address, ble.address_type, ble.flags) == ("02:00:00:00:00:02", 1, 6)
    assert ble.manufacturer is None and ble.name == "\ufffdB"


def test_command_is_one_checksummed_line():
    assert wire.encode("TO", "001122334455", "HELLO") == "#TO,001122334455,HELLO*59\n"
    for arg in ("a,b", "a*00", "a\n#HELLO", "a\r#HELLO", "x" * 240):
        with pytest.raises(ValueError):
            wire.encode("TO", arg)


def test_sequence_wrap_and_restart():
    assert wire.seq_gap(0, 0) == (0, False)
    assert wire.seq_gap(0xFFFFFFFF, 1) == (2, False)
    assert wire.seq_gap(9, 8) == (0, True)
    assert wire.seq_gap(0, 0x80000000) == (0, True)
