from src.core.field.source import SourceRef
from src.core.hostradio.frame_rules import FrameRules, flock_tier, ie_fingerprint, maker_for_client


SOURCE = SourceRef("deepscan", "adapter", via="", hops=None, air=False)
FLOCK = "82:6B:F2:11:22:33"


def frame(**changes):
    return {
        "subtype": 0x40, "addr1": "FF:FF:FF:FF:FF:FF", "addr2": FLOCK,
        "addr3": "FF:FF:FF:FF:FF:FF", "rssi": -50, "channel": 1,
        "freq_mhz": 2412, "ssid": "", "ies": b"\x00\x00", "raw_hex": "00" * 30,
        "source": SOURCE,
    } | changes


def test_flock_fingerprint_and_bad_trailing_element():
    ies = bytes.fromhex(
        "000002000c007f00dd07506f9a160301032d00bf00"
        "dd070050f208000000ff05"
    )
    assert ie_fingerprint(ies) == (
        "2,12,127,221:506f9a16030103,45,191,221:0050f208000000"
    )
    assert flock_tier(frame(ies=ies)) == "medium"


def test_flock_probe_and_per_address_cooldown():
    rules = FrameRules(set())
    first = rules.feed(frame(), 100.0)
    assert any(event.rule == "probe" and event.address == FLOCK for event in first)
    assert not any(event.rule == "probe" for event in rules.feed(frame(), 100.5))
    assert any(event.rule == "probe" for event in rules.feed(frame(), 101.1))


def test_disconnect_flood_and_cooldown():
    rules = FrameRules(set())
    burst = frame(subtype=0xC0, addr1="00:11:22:33:44:55", addr2="00:AA:BB:CC:DD:EE")
    events = []
    for index in range(12):
        events.extend(rules.feed(burst, 100 + index * 0.1))
    assert sum(event.rule == "deauth" for event in events) == 1
    assert not any(event.rule == "deauth" for event in rules.feed(burst, 103))


def test_clash_is_evidence_and_client_is_rate_limited():
    rules = FrameRules({"apple"})
    beacon = frame(subtype=0x80, addr2="00:11:22:33:44:55", addr3="00:11:22:33:44:55", ssid="net")
    assert not any(event.rule == "clash" for event in rules.feed(beacon, 100))
    assert any(event.rule == "clash" for event in rules.feed(frame(**(beacon | {"channel": 6, "freq_mhz": 2437})), 101))
    client = frame(addr2="F0:EE:7A:AA:BB:CC")
    matched = next(event for event in rules.feed(client, 102) if event.rule == "client")
    assert matched.detail["maker"] == "Apple, Inc."
    assert "IEEE registration" in matched.detail["reason"]
    assert not any(event.rule == "client" for event in rules.feed(client, 103))


def test_client_maker_comes_from_ieee_and_random_addresses_have_no_maker():
    assert maker_for_client("F0:EE:7A:AA:BB:CC")[0] == "Apple, Inc."
    assert maker_for_client("02:EE:7A:AA:BB:CC") == (
        "", "Locally administered or randomized address has no registered maker"
    )
    rules = FrameRules({"Apple"})
    assert not any(event.rule == "client" for event in rules.feed(
        frame(addr2="02:EE:7A:AA:BB:CC"), 100
    ))
    assert not any(event.rule == "client" for event in rules.feed(
        frame(addr2="D4:8A:FC:00:11:22"), 101
    ))


def test_frame_evidence_uses_the_rule_limit():
    raw = "ab" * 1100
    rules = FrameRules(set())
    probe = next(event for event in rules.feed(frame(raw_hex=raw), 100) if event.rule == "probe")
    assert probe.frame_hex == "ab" * 512
    drone = next(event for event in rules.feed(
        frame(subtype=0xD0, raw_hex="0409506f9a13" + raw), 101
    ) if event.rule == "drone")
    assert drone.frame_hex == ("0409506f9a13" + raw)[:2048]
    assert drone.to_json()["frame_hex"] == drone.frame_hex


def test_malformed_evidence_does_not_hide_a_detection():
    events = FrameRules(set()).feed(frame(raw_hex="not hex"), 100)
    probe = next(event for event in events if event.rule == "probe")
    assert probe.frame_hex is None
