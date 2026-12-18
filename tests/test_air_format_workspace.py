"""Offline comparisons for scanner data and receipts."""

from dataclasses import replace

import pytest

from src.core.qmnode import air_records as air
from src.core.qmnode import wire


SENDER = bytes.fromhex("020000000001")
OTHER = bytes.fromhex("020000000002")
WIFI = b"@W,7,40,02:00:00:00:00:01,-68,11,2462,3,4,5,102,412cff"
BLE = b"@B,8,95,02:00:00:00:00:02,1,-55,6,,4265"
DATA = (bytes.fromhex("51 01 04 78563412 04030201 e8030000 07 05 02")
        + bytes.fromhex("36 c0030000") + WIFI
        + bytes.fromhex("27 89030000") + BLE)
ANSWER = bytes.fromhex("51 01 05 78563412 04030201 01 00")
EXTENDED = (bytes.fromhex("51 01 05 78563412 04030201 11 01 09 06") + b"#HELLO"
            + bytes.fromhex("2c01 02 020000000001 00 01 0a 06") + b"#HELLO"
            + bytes.fromhex("020000000002 01 00"))


class ReferencePeer:
    """Independent v1 peer for batches and simple receipts, using byte offsets."""

    def __init__(self, session, seq):
        self.session = session
        self.seq = seq

    def batch(self, observations):
        header = (b"Q\x01\x04" + self.session.to_bytes(4, "little")
                  + self.seq.to_bytes(4, "little") + (1000).to_bytes(4, "little")
                  + bytes([7, 5, len(observations)]))
        return header + b"".join(bytes([len(line)]) + time.to_bytes(4, "little") + line
                                 for time, line in observations)

    def accepts(self, reply):
        return (len(reply) == 13 and reply[:3] == b"Q\x01\x05"
                and int.from_bytes(reply[3:7], "little") == self.session
                and int.from_bytes(reply[7:11], "little") == self.seq
                and reply[11:] == b"\x01\x00")

    def receive(self, payload):
        assert payload[:3] == b"Q\x01\x04"
        assert int.from_bytes(payload[11:15], "little") == 1000
        assert payload[15:17] == b"\x07\x05"
        pos = 18
        rows = []
        for _ in range(payload[17]):
            length = payload[pos]
            created = int.from_bytes(payload[pos + 1:pos + 5], "little")
            pos += 5
            fields = payload[pos:pos + length].decode("ascii").split(",")
            signal = fields[4] if fields[0] == "@W" else fields[5]
            rows.append((created, fields[0], int(fields[1]), fields[3], int(signal)))
            pos += length
        assert pos == len(payload)
        return rows, b"Q\x01\x05" + payload[3:11] + b"\x01\x00"


def test_v1_peers_exchange_two_observations_and_one_receipt():
    peer = ReferencePeer(0x12345678, 0x01020304)
    hub = air.Receiver()
    incoming = peer.batch([(960, WIFI), (905, BLE)])
    assert incoming == DATA
    data = hub.receive(SENDER, incoming)
    assert data.version == 1
    assert (data.session, data.seq, data.clock_ms, data.last_command, data.flags) == (
        0x12345678, 0x01020304, 1000, 7, 5)
    first, second = data.reports
    assert first.record == wire.WifiSeen(7, 40, "02:00:00:00:00:01", -68, 11, 2462,
                                         3, 4, 5, 0x102, "A,\ufffd")
    assert second.record == wire.BleSeen(8, 95, "02:00:00:00:00:02", 1, -55, 6, None, "Be")
    reply = air.encode(air.Answer(data.session, data.seq, flags=1))
    assert reply == ANSWER and peer.accepts(reply)
    assert hub.receive(SENDER, incoming) is None
    assert (hub.delivered, hub.duplicates) == (1, 1)

    outgoing = air.encode(data)
    assert outgoing == DATA
    rows, receipt = peer.receive(outgoing)
    assert rows == [(first.created_ms, "@W", first.record.seq, first.record.bssid, first.record.rssi),
                    (second.created_ms, "@B", second.record.seq, second.record.address, second.record.rssi)]
    assert receipt == ANSWER
    answer = air.decode(receipt)
    assert answer.version == 1 and answer.acknowledges(data)
    assert air.encode(answer) == ANSWER
    assert not answer.acknowledges(replace(data, session=1))
    assert not answer.acknowledges(replace(data, seq=2))
    assert not answer.acknowledges(replace(data, flags=2))
    for flags in (2, 4, 8, 12):
        assert not replace(answer, flags=flags).acknowledges(data)


def test_second_exchange_uses_changed_observation_and_receipt_identity():
    peer = ReferencePeer(9, 0)
    changed = BLE.replace(b"-55", b"-72")
    data = air.Data(9, 0, 1000, 7, 5, (air.Report(947, changed.decode()),))
    payload = air.encode(data)
    assert payload == peer.batch([(947, changed)])
    rows, receipt = peer.receive(payload)
    assert rows == [(947, "@B", 8, "02:00:00:00:00:02", -72)]
    assert receipt == bytes.fromhex("51 01 05 09000000 00000000 01 00")
    assert air.decode(receipt).acknowledges(data)
    assert not peer.accepts(ANSWER)
    assert not air.decode(ANSWER).acknowledges(data)


def test_direct_commands_precede_optional_relay_section():
    answer = air.decode(EXTENDED)
    assert answer == air.Answer(0x12345678, 0x01020304, 17, (air.Command(9, "#HELLO"),), 300, (
        air.Relay(SENDER, 0, (air.Command(10, "#HELLO"),)),
        air.Relay(OTHER, 1, ()),
    ))
    assert air.encode(answer) == EXTENDED
    assert air.decode(EXTENDED[:21]) == replace(answer, delay_ms=None, relays=())
    assert air.encode(air.decode(ANSWER + bytes(3))) == ANSWER + bytes(3)


def test_relay_preserves_origin_and_serial_checksum_is_still_required():
    body = b"@R,020000000003,@L,9,ready"
    payload = ReferencePeer(1, 0).batch([(30, body)])
    report, = air.decode(payload).reports
    assert report.record == wire.Relayed("020000000003", wire.Note(9, "ready"))
    assert air.encode(air.decode(payload)) == payload
    with pytest.raises(ValueError):
        wire.decode(wire.parse(body.decode()))
    assert wire.decode(wire.parse("@R,001122334455,@A,6,PLAN,err,version*69")) == (
        wire.Relayed("001122334455", wire.Ack(6, "PLAN", "err", "version")))


def test_delivery_is_per_sender_and_session_with_unsigned_wrap():
    hub = air.Receiver()
    latest = ReferencePeer(7, 0xFFFFFFFF).batch([(905, BLE)])
    wrapped = ReferencePeer(7, 0).batch([(905, BLE)])
    assert hub.receive(SENDER, latest)
    assert hub.receive(SENDER, wrapped)
    assert hub.receive(SENDER, latest) is None
    assert hub.receive(OTHER, wrapped)
    assert hub.receive(SENDER, ReferencePeer(8, 0).batch([(905, BLE)]))
    assert hub.receive(SENDER, wrapped) is None
    assert (hub.delivered, hub.duplicates) == (4, 2)
    assert air.Receiver().receive(SENDER, wrapped)


@pytest.mark.parametrize("payload", [DATA, ANSWER, EXTENDED])
def test_reject_unsupported_versions_truncation_and_trailing_bytes(payload):
    for version in (0, 2, 255):
        with pytest.raises(ValueError, match="version"):
            air.decode(payload[:1] + bytes([version]) + payload[2:])
    for end in range(len(payload)):
        if payload == EXTENDED and end == 21:
            continue  # The extension can be absent.
        with pytest.raises(ValueError):
            air.decode(payload[:end])
    with pytest.raises(ValueError):
        air.decode(payload + b"\x00")


@pytest.mark.parametrize("payload", [
    b"X" + DATA[1:], b"Q\x01\x03" + DATA[3:], DATA[:16] + b"\x10" + DATA[17:],
    DATA[:17] + b"\x01" + DATA[18:], DATA[:18] + b"\x00" + DATA[19:],
    DATA.replace(b"-55", b"999"), DATA.replace(b"4265", b"42XX"),
    DATA.replace(b"@B", b"\xffB"), DATA.replace(b"@B", b"#B"),
    ANSWER[:11] + b"\x20\x00", ANSWER[:12] + b"\x05" + b"\x01\x02#A" * 5,
    EXTENDED[:14] + b"\x00" + EXTENDED[15:], EXTENDED.replace(b"#HELLO", b"@HELLO"),
    EXTENDED[:23] + b"\x12" + EXTENDED[24:], EXTENDED[:30] + b"\x02" + EXTENDED[31:],
    EXTENDED[:31] + b"\x05" + EXTENDED[32:],
])
def test_reject_damaged_fields(payload):
    with pytest.raises(ValueError):
        air.decode(payload)


def test_invalid_batch_never_consumes_a_sequence_or_partially_delivers():
    hub = air.Receiver()
    for bad in (DATA[:-1], DATA.replace(b"4265", b"4*65"), ANSWER):
        with pytest.raises(ValueError):
            hub.receive(SENDER, bad)
    assert (hub.delivered, hub.duplicates) == (0, 0)
    assert len(hub.receive(SENDER, DATA).reports) == 2
    assert (hub.delivered, hub.duplicates) == (1, 0)


def test_size_limits_apply_to_reading_and_writing():
    peer = ReferencePeer(0, 0)
    poll = air.Data(0, 0, 0, 0, 2, ())
    assert air.decode(air.encode(poll)) == poll
    full = peer.batch([(905, BLE)] * 31 + [(999, b"@L,1,12345678")])
    assert len(full) == 1400
    assert air.encode(air.decode(full)) == full
    long_batch = peer.batch([(905, BLE)] * 31 + [(999, b"@L,1,123456789")])
    with pytest.raises(ValueError):
        air.decode(long_batch)
    with pytest.raises(ValueError):
        air.encode(replace(poll, reports=(air.Report(905, BLE.decode()),) * 32))
    with pytest.raises(ValueError):
        air.encode(replace(poll, seq=1 << 32))
    for body in (b"@L,1,hi*00", b"@L,1,hi\n", b"@L,1,\x00", b"@L,1," + b"a" * 202):
        with pytest.raises(ValueError):
            air.decode(peer.batch([(1, body)]))
    with pytest.raises(ValueError):
        air.Command(0, "#" + "A" * 95)
    with pytest.raises(ValueError):
        air.Relay(b"abc", 0, ())
