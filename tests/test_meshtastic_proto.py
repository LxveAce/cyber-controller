"""Tests for the dependency-free Meshtastic protobuf codec (src/protocols/meshtastic_proto.py).

No real-radio node data is committed here (no-PII): decode tests build their frames from the codec's own
documented field encoders (round-trip = internal consistency), and the one hardware-proven vector is the
``want_config`` frame a real Heltec V3 accepted + answered (the id 0x12345678 is arbitrary, not device data).
The wire-compatibility proof against a live node is recorded in the Wave-8 build log, with real hardware as the
arbiter.
"""

from __future__ import annotations

import struct

import pytest

from src.protocols import meshtastic_proto as mp
from src.protocols.stream_framer import StreamFramer

# ── varint ────────────────────────────────────────────────────────────────────



def _float_field(number, value):
    """Official protobuf float: fixed32 wire tag followed by four IEEE bytes."""
    return bytes([(number << 3) | 5]) + struct.pack("<f", value)

def _decode_single_varint(data: bytes) -> int:
    r = mp._Reader(data)
    return r.read_varint()


def test_varint_roundtrip():
    for n in (0, 1, 127, 128, 300, 16384, 0x12345678, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
        enc = mp.encode_varint(n)
        assert _decode_single_varint(enc) == n, f"varint {n:#x} failed"


def test_varint_negative_twos_complement():
    # protobuf encodes a negative int as its 64-bit two's-complement.
    enc = mp.encode_varint(-1)
    assert _decode_single_varint(enc) == 0xFFFFFFFFFFFFFFFF


# ── want_config (hardware-proven wire vector) ─────────────────────────────────


def test_encode_want_config_wire_vector():
    # A real Heltec V3 accepted this exact frame and streamed its full config back (Wave-8 HIL capture).
    payload = mp.encode_want_config(0x12345678)
    assert payload == bytes.fromhex("18f8acd19101")
    framed = StreamFramer.frame(payload)
    assert framed == bytes.fromhex("94c3000618f8acd19101")


@pytest.mark.parametrize("special", [69420, 69421])
def test_encode_want_config_refuses_the_two_special_nonces(special):
    # The node reads 69420 as "config only" and 69421 as "nodes only". Either one asks for less
    # than the whole config, and neither is turned into the other.
    with pytest.raises(ValueError):
        mp.encode_want_config(special)


def test_encode_want_config_takes_the_nonces_around_the_special_ones():
    for nonce in (69419, 69422):
        assert mp.parse(mp.encode_want_config(nonce))[3][0] == nonce


def test_encode_disconnect_and_heartbeat():
    assert mp.parse(mp.encode_disconnect())[4][0] == 1  # disconnect=true (field 4)
    assert mp.parse(mp.encode_heartbeat())[7][0] == b""  # heartbeat={} (field 7, empty sub-message)


# ── text message encode (send path) ──────────────────────────────────────────


def test_encode_text_message_structure():
    to_radio = mp.encode_text_message("hello mesh", channel=2)
    top = mp.parse(to_radio)
    assert set(top) == {1}  # ToRadio.packet only
    packet = mp.parse(top[1][0])
    assert mp.as_u32(packet[2][0]) == mp.BROADCAST_NUM  # to = broadcast (fixed32)
    assert packet[3][0] == 2  # channel index (varint)
    data = mp.parse(packet[4][0])  # decoded Data
    assert data[1][0] == mp.TEXT_MESSAGE_APP  # portnum
    assert data[2][0] == b"hello mesh"  # payload


def test_encode_text_message_explicit_dest():
    to_radio = mp.encode_text_message("dm", channel=0, dest=0x1BA746AC)
    packet = mp.parse(mp.parse(to_radio)[1][0])
    assert mp.as_u32(packet[2][0]) == 0x1BA746AC


# ── FromRadio decode (build fake frames, no real node data) ───────────────────


def _fake_user(node_id: str, long_name: str, short_name: str, hw_model: int) -> bytes:
    return (
        mp.field_bytes(1, node_id.encode())
        + mp.field_bytes(2, long_name.encode())
        + mp.field_bytes(3, short_name.encode())
        + mp.field_varint(5, hw_model)
    )


def _fake_nodeinfo(num: int, user: bytes, snr: float, battery: int) -> bytes:
    return (
        mp.field_varint(1, num)
        + mp.field_bytes(2, user)
        + _float_field(4, snr)  # snr = float (I32 wire)
        + mp.field_bytes(6, mp.field_varint(1, battery))  # DeviceMetrics{battery_level=1}
    )


def test_decode_node_info():
    user = _fake_user("!deadbeef", "Test Node", "TN", 43)
    node_info = _fake_nodeinfo(0xDEADBEEF, user, 6.75, 88)
    frame = mp.field_bytes(4, node_info)  # FromRadio.node_info = field 4
    res = mp.decode_fromradio(frame)
    assert res.kind == "node_info"
    n = res.node
    assert n.num == 0xDEADBEEF
    assert n.node_id == "!deadbeef"
    assert n.long_name == "Test Node"
    assert n.short_name == "TN"
    assert n.hw_model == 43
    assert n.hw_model_name == "HELTEC_V3"
    assert abs(n.snr - 6.75) < 1e-6
    assert n.battery == 88


def test_decode_node_info_v4_hw_model():
    user = _fake_user("!1ba746ac", "V4 node", "46ac", 110)
    frame = mp.field_bytes(4, _fake_nodeinfo(0x1BA746AC, user, 5.0, 0))
    res = mp.decode_fromradio(frame)
    assert res.node.hw_model == 110
    assert res.node.hw_model_name == "HELTEC_V4"


def _fake_user_role(node_id: str, long_name: str, short_name: str,
                    hw_model: int, role: int) -> bytes:
    return _fake_user(node_id, long_name, short_name, hw_model) + mp.field_varint(7, role)


def _fake_position(lat_i: int, lon_i: int, altitude: int) -> bytes:
    # Position: latitude_i=1(sfixed32), longitude_i=2(sfixed32), altitude=3(int32 varint).
    return (
        mp.field_fixed32(1, lat_i)  # field_fixed32 masks to 32 bits; a negative deg passes fine
        + mp.field_fixed32(2, lon_i)
        + mp.field_varint(3, altitude)  # encode_varint two's-complements a negative altitude
    )


def _fake_nodeinfo_pos(num: int, user: bytes, position: "bytes | None") -> bytes:
    out = mp.field_varint(1, num) + mp.field_bytes(2, user)
    if position is not None:
        out += mp.field_bytes(3, position)  # NodeInfo.position = field 3
    out += _float_field(4, 6.75) + mp.field_bytes(6, mp.field_varint(1, 88))
    return out


def test_decode_node_info_role_and_position():
    # NodeInfo now recovers the node's role (User.role) + GPS position (Position lat/lon/alt) — both
    # were dropped before. A southern/eastern coord proves the sfixed32 lat/lon decodes SIGNED.
    user = _fake_user_role("!deadbeef", "Router One", "R1", 43, 2)   # role 2 = ROUTER
    pos = _fake_position(-338568000, 1512153000, 25)                 # -33.8568, 151.2153, 25 m
    n = mp.decode_fromradio(mp.field_bytes(4, _fake_nodeinfo_pos(0xDEADBEEF, user, pos))).node
    assert n.role == 2 and n.role_label == "ROUTER"
    assert n.has_position is True
    assert abs(n.latitude - (-33.8568)) < 1e-6
    assert abs(n.longitude - 151.2153) < 1e-6
    assert n.altitude == 25
    assert n.long_name == "Router One" and n.battery == 88   # prior fields still decode


def test_decode_node_info_no_position_is_honest_none():
    # A node with no GPS fix omits Position — decode leaves lat/lon None (never a fake 0,0), reports
    # has_position False, and an unreported role labels as "" (not a wrong guess).
    user = _fake_user("!1ba746ac", "No GPS", "NG", 110)   # no role, no position
    n = mp.decode_fromradio(mp.field_bytes(4, _fake_nodeinfo_pos(0x1BA746AC, user, None))).node
    assert n.latitude is None and n.longitude is None and n.altitude is None
    assert n.has_position is False
    assert n.role is None and n.role_label == ""


def test_decode_node_info_negative_altitude():
    # Below-sea-level altitude (int32 varint) round-trips signed (e.g. a Dead-Sea node ~ -240 m).
    user = _fake_user_role("!cafe", "Deep", "DP", 43, 5)   # role 5 = TRACKER
    pos = _fake_position(313000000, 353000000, -240)
    n = mp.decode_fromradio(mp.field_bytes(4, _fake_nodeinfo_pos(0xCAFE, user, pos))).node
    assert n.altitude == -240 and n.role_label == "TRACKER"


def test_decode_node_info_hops_away_and_via_mqtt():
    # NodeInfo also carries topology/provenance: hops_away=9 (0 direct, N relayed) + via_mqtt=8 (heard
    # over the internet, not RF). Both were previously dropped.
    user = _fake_user("!abcd1234", "Relayed", "RLY", 43)
    ni = (mp.field_varint(1, 0xABCD1234) + mp.field_bytes(2, user)
          + mp.field_varint(8, 1) + mp.field_varint(9, 3))
    n = mp.decode_fromradio(mp.field_bytes(4, ni)).node
    assert n.hops_away == 3 and n.via_mqtt is True
    assert n.long_name == "Relayed"   # existing fields still decode alongside


def test_decode_node_info_hops_and_mqtt_are_honest_defaults_when_absent():
    # A node heard directly over RF omits both: via_mqtt defaults False (proto3), hops_away stays None
    # (optional, absent) — never a fabricated 0.
    user = _fake_user("!11223344", "Direct", "DIR", 43)
    ni = mp.field_varint(1, 0x11223344) + mp.field_bytes(2, user)
    n = mp.decode_fromradio(mp.field_bytes(4, ni)).node
    assert n.via_mqtt is False and n.hops_away is None


def test_decode_node_info_device_metrics_full():
    # DeviceMetrics carries more than battery: voltage/channel_utilization/air_util_tx (floats) +
    # uptime_seconds (uint32) — all were dropped before.
    dm = (mp.field_varint(1, 85) + _float_field(2, 4.1)
          + _float_field(3, 12.5) + _float_field(4, 3.2)
          + mp.field_varint(5, 86400))
    n = mp.decode_fromradio(mp.field_bytes(4, mp.field_varint(1, 0xAAAA) + mp.field_bytes(6, dm))).node
    assert n.battery == 85
    assert abs(n.voltage - 4.1) < 1e-5
    assert abs(n.channel_util - 12.5) < 1e-4
    assert abs(n.air_util_tx - 3.2) < 1e-5
    assert n.uptime == 86400


def test_decode_node_info_device_metrics_absent_are_none():
    n = mp.decode_fromradio(mp.field_bytes(4, mp.field_varint(1, 0xBBBB))).node
    assert n.voltage is None and n.channel_util is None and n.air_util_tx is None and n.uptime is None


def test_decode_channel():
    settings = mp.field_bytes(3, b"LongFast")  # ChannelSettings.name = field 3
    channel = mp.field_varint(1, 0) + mp.field_bytes(2, settings) + mp.field_varint(3, 1)  # role PRIMARY
    frame = mp.field_bytes(10, channel)  # FromRadio.channel = field 10
    res = mp.decode_fromradio(frame)
    assert res.kind == "channel"
    assert res.channel.index == 0
    assert res.channel.name == "LongFast"
    assert res.channel.role == 1
    assert res.channel.role_name == "PRIMARY"


def test_decode_my_info():
    my = mp.field_varint(1, 0x043AE298)  # MyNodeInfo.my_node_num = field 1
    frame = mp.field_bytes(3, my)  # FromRadio.my_info = field 3
    res = mp.decode_fromradio(frame)
    assert res.kind == "my_info"
    assert res.my_node_num == 0x043AE298


def test_decode_config_complete():
    frame = mp.field_varint(7, 0x12345678)  # FromRadio.config_complete_id = field 7 (varint)
    res = mp.decode_fromradio(frame)
    assert res.kind == "config_complete"
    assert res.config_complete_id == 0x12345678


def test_decode_text_packet():
    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, b"hi there")
    packet = (
        mp.field_fixed32(1, 0x1BA746AC)  # from
        + mp.field_fixed32(2, mp.BROADCAST_NUM)  # to
        + mp.field_varint(3, 0)  # channel
        + mp.field_bytes(4, data)  # decoded
        + _float_field(8, 6.75)  # rx_snr (float)
        + mp.field_varint(12, (-42) & 0xFFFFFFFF)  # rx_rssi int32 as raw varint
    )
    frame = mp.field_bytes(2, packet)  # FromRadio.packet = field 2
    res = mp.decode_fromradio(frame)
    assert res.kind == "text"
    t = res.text
    assert t.text == "hi there"
    assert t.from_num == 0x1BA746AC
    assert t.to_num == mp.BROADCAST_NUM
    assert t.channel == 0
    assert abs(t.rx_snr - 6.75) < 1e-6


def test_decode_text_packet_negative_rssi():
    # A real RSSI is negative dBm; on the wire an int32 -95 is a 64-bit sign-extended varint. It must
    # decode as -95, not the huge unsigned magnitude.
    data = mp.field_varint(1, mp.TEXT_MESSAGE_APP) + mp.field_bytes(2, b"x")
    packet = mp.field_fixed32(1, 0x1) + mp.field_bytes(4, data) + mp.field_varint(12, -95)
    res = mp.decode_fromradio(mp.field_bytes(2, packet))
    assert res.kind == "text"
    assert res.text.rx_rssi == -95


def test_as_i32():
    assert mp.as_i32(0xFFFFFFFFFFFFFFA1) == -95  # 64-bit sign-extended form
    assert mp.as_i32(0xFFFFFFA1) == -95          # already-32-bit form
    assert mp.as_i32(5) == 5
    assert mp.as_i32(0x7FFFFFFF) == 0x7FFFFFFF   # max positive int32
    assert mp.as_i32(None) is None


def test_decode_non_text_packet_is_not_text():
    # A POSITION_APP (portnum 3) packet must NOT be surfaced as text.
    data = mp.field_varint(1, 3) + mp.field_bytes(2, b"\x08\x01")
    packet = mp.field_fixed32(1, 0x1) + mp.field_bytes(4, data)
    res = mp.decode_fromradio(mp.field_bytes(2, packet))
    assert res.kind == "packet"
    assert res.portnum == 3
    assert res.text is None


# ── robustness ────────────────────────────────────────────────────────────────


def test_decode_truncated_frame_is_graceful():
    # A complete serial frame with an incomplete nested protobuf is malformed. It must not raise or
    # promote a valid prefix into a partial identity snapshot. The diagnostic parse helper stays tolerant.
    good = mp.field_varint(1, 0xABCD)
    truncated = mp.field_bytes(2, b"") [:-1] + bytes([0x7F])  # claims 127 bytes, has none
    frame = mp.field_bytes(4, good + truncated)
    res = mp.decode_fromradio(frame)  # must not raise
    assert res.kind == "other"
    assert res.node is None


def test_a_float_sent_length_delimited_makes_the_frame_malformed():
    # A float is a fixed 32 bits on the wire. The same four bytes sent length-delimited are not
    # the field the node sends, and the whole row is refused rather than read half.
    float_bytes = struct.pack("<f", 6.75)
    as_sent = mp.field_varint(1, 0xDEADBEEF) + _float_field(4, 6.75)
    as_bytes = mp.field_varint(1, 0xDEADBEEF) + mp.field_bytes(4, float_bytes)
    assert mp.decode_fromradio(mp.field_bytes(4, as_sent)).kind == "node_info"
    wrong = mp.decode_fromradio(mp.field_bytes(4, as_bytes))
    assert wrong.kind == "other" and wrong.malformed is True and wrong.node is None
    metrics = mp.field_bytes(6, mp.field_bytes(2, float_bytes))
    wrong = mp.decode_fromradio(mp.field_bytes(4, mp.field_varint(1, 0xDEADBEEF) + metrics))
    assert wrong.malformed is True and wrong.node is None


def test_unknown_fields_are_skipped():
    # A NodeInfo with extra unknown fields of every wire type still decodes its known fields.
    extra = (
        mp.field_varint(99, 123)  # unknown varint
        + mp.field_bytes(98, b"junk")  # unknown length-delim
        + mp.field_fixed32(97, 5)  # unknown i32
        + mp._tag(96, mp.WT_I64) + b"\x00" * 8  # unknown i64
    )
    node_info = mp.field_varint(1, 0x1234) + extra + mp.field_bytes(2, _fake_user("!x", "L", "S", 43))
    res = mp.decode_fromradio(mp.field_bytes(4, node_info))
    assert res.node.num == 0x1234
    assert res.node.long_name == "L"


def test_empty_payload_is_other():
    assert mp.decode_fromradio(b"").kind == "other"


def test_node_id_str():
    assert mp.node_id_str(0x043AE298) == "!043ae298"
    assert mp.node_id_str(0x00000001) == "!00000001"


def test_as_float_and_as_u32():
    assert abs(mp.as_float(struct.pack("<f", 3.5)) - 3.5) < 1e-6
    assert mp.as_u32(struct.pack("<I", 0xCAFEBABE)) == 0xCAFEBABE
    assert mp.as_u32(42) == 42
    assert mp.as_float(None) is None


def test_decode_config_lora_region_and_preset():
    # FromRadio.config(5) -> Config.lora(6) -> LoRaConfig{use_preset=1, modem_preset=0, region=1 US}
    # Field numbers are from config.proto (retrieved 2026-07-24), not memory.
    lora = mp.field_varint(1, 1) + mp.field_varint(2, 0) + mp.field_varint(7, 1)
    payload = mp.field_bytes(5, mp.field_bytes(6, lora))
    res = mp.decode_fromradio(payload)
    assert res.kind == "config"
    assert res.config is not None
    assert res.config.region == 1 and res.config.region_label == "US"
    assert res.config.modem_preset == 0 and res.config.modem_preset_label == "LONG_FAST"
    assert res.config.use_preset is True


def test_decode_config_reads_a_lora_field_not_sent_as_its_default():
    # config.proto is proto3: use_preset = 1 (bool), modem_preset = 2 (LONG_FAST = 0),
    # region = 7 (UNSET = 0), none of them optional. A field at its default is not sent.
    on_long_fast = mp.field_varint(1, 1) + mp.field_varint(7, 3)
    res = mp.decode_fromradio(mp.field_bytes(5, mp.field_bytes(6, on_long_fast)))
    assert (res.config.region_label, res.config.modem_preset, res.config.modem_preset_label,
            res.config.use_preset) == ("EU_868", 0, "LONG_FAST", True)
    nothing_set = mp.decode_fromradio(mp.field_bytes(5, mp.field_bytes(6, b"")))
    assert (nothing_set.config.region, nothing_set.config.region_label,
            nothing_set.config.modem_preset, nothing_set.config.use_preset) == (0, "UNSET", 0, False)


def test_decode_config_non_lora_variant_falls_through():
    # a Config carrying only device(1), not lora(6) -> 'other', never a mislabeled/empty config result
    payload = mp.field_bytes(5, mp.field_bytes(1, mp.field_varint(1, 1)))
    res = mp.decode_fromradio(payload)
    assert res.kind == "other"
    assert res.config is None
