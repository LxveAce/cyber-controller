import pytest

from src.core.aircraft import avr, modes
from src.core.field.geo import Fix


IDENTITY = "8D4840D6202CC371C32CE0576098"
EVEN = "8D40621D58C382D690C8AC2863A7"
ODD = "8D40621D58C386435CC412692AD6"


def test_avr_capture_preserves_ticks_and_checks_ascii_framing():
    assert avr.parse(f"*{IDENTITY.lower()};extra".encode()) == (0, IDENTITY)
    line = avr.format(0x12AB, IDENTITY.lower())
    assert line == f"@0000000012AB{IDENTITY};\n"
    assert avr.parse(line) == (0x12AB, IDENTITY)
    for bad in ("*1234;", "*１２34567890abcd;", f"*{IDENTITY}", f"@123{IDENTITY};"):
        assert avr.parse(bad) is None
    with pytest.raises(ValueError):
        avr.format(0, "invalid")


def test_identity_parity_and_control_field():
    msg = modes.decode(IDENTITY, 1)
    assert (msg.icao, msg.flight, msg.category) == ("4840D6", "KLM1023", "A0")
    assert modes.decode("904840D6202CC371C32CE02A6C6D", 1).flight == msg.flight
    assert modes.decode("914840D6202CC371C32CE0721D15", 1) is None
    assert modes.decode("8D4840D6202CC371C32CE0576099", 1) is None
    assert modes.decode(IDENTITY[:14], 1) is None


def test_ground_vector_and_magnetic_heading_have_different_sources():
    ground = modes.decode("8D485020994409940838175B284F", 1)
    assert (ground.gs, ground.track, ground.geom_rate, ground.geom_delta) == (159.2, 182.9, -832, 550)
    air = modes.decode("8DA05F219B06B6AF189400CBC33F", 1)
    assert (air.mag_heading, air.tas, air.baro_rate, air.track) == (244.0, 375, -2304, None)


def test_replies_need_a_known_address_and_corroboration():
    history = modes.ReplyHistory()
    altitude = "20001010281E51"
    squawk = "28000808182474"
    assert not history.admit(modes.decode(altitude, 0))
    for frame in (IDENTITY, altitude, squawk):
        assert history.admit(modes.decode(frame, 1))
    assert history.reports(1) == []
    assert history.admit(modes.decode("5D4840D6F8740F", 2))
    row, = history.reports(2)
    assert "alt_baro" not in row and "squawk" not in row
    for frame in (altitude, squawk):
        assert history.admit(modes.decode(frame, 3))
    row, = history.reports(4)
    assert (row["hex"], row["messages"], row["seen"]) == ("4840d6", 6, 1)
    assert (row["alt_baro"], row["squawk"]) == (24600, "1200")
    assert history.reports(64) == []
    assert not history.admit(modes.decode(squawk, 304))


def test_live_contact_survives_pressure_and_status_sets_squawk_immediately(monkeypatch):
    monkeypatch.setattr(modes, "_MAX_TRACKS", 1)
    history = modes.ReplyHistory()
    history.admit(modes.decode(IDENTITY, 1))
    status = modes.decode("8D4840D6E12808000000003492B6", 2)
    assert status.emergency == 1
    assert history.admit(status)
    assert history.reports(2)[0]["squawk"] == "1200"
    assert not history.admit(modes.decode(EVEN, 302))
    assert history.admit(modes.decode(EVEN, 303))
    assert history.reports(303) == []


def test_position_needs_a_pair_then_agreement_and_expires_independently():
    history = modes.ReplyHistory()
    for frame in (ODD, EVEN):
        history.admit(modes.decode(frame, 1))
    assert "lat" not in history.reports(1)[0]
    history.admit(modes.decode(EVEN, 12))
    row, = history.reports(13)
    assert (row["lat"], row["lon"], row["alt_baro"], row["seen_pos"]) == (52.257202, 3.919373, 38000, 1)
    history.admit(modes.decode("5D40621D4F94D0", 73))
    assert "lat" not in history.reports(73)[0]


def test_receiver_only_checks_range_and_cannot_seed_local_decoding():
    far = Fix(1, 40, 3, None, None, None, None, None, "2d", None, "manual", True)
    resolver = modes.CprResolver()

    def position(frame, t, fix=None):
        return resolver.resolve("40621D", modes.decode(frame, t), fix)

    assert position(EVEN, 1, far) is None
    assert position(ODD, 12) is None
    assert position(EVEN, 13) is None
    assert position(ODD, 14) == pytest.approx((52.265780, 3.938913), abs=1e-6)
    assert position(EVEN, 15, far) is None
    assert position(EVEN, 26) is None


def test_input_counts_candidates_before_parity_and_limits_complete_lines(monkeypatch):
    monkeypatch.setattr(modes, "monotonic", lambda: 20)
    decoder = modes.Decoder()
    line = f"*{IDENTITY};\n".encode()
    assert decoder.feed(line[:9], 1) == []
    assert decoder.feed(line[9:] + b"*8D4840D6202CC371C32CE0576099;\n", 1) == [
        IDENTITY, "8D4840D6202CC371C32CE0576099",
    ]
    decoder.feed(line * 1999, 1)
    assert (decoder.frames, decoder.accepted, decoder.dropped) == (2000, 1999, 1)
    assert decoder.reports(1)[0]["messages"] == 1999
    monkeypatch.setattr(modes, "monotonic", lambda: 21)
    monkeypatch.setattr(modes, "read", lambda fd, size: line)
    monkeypatch.setattr(modes, "time", lambda: 2)
    received = []
    assert decoder.read_batch(0, None, lambda now, frames: received.append((now, frames)))
    assert received == [(2, [IDENTITY])]
