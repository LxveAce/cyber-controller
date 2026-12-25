"""Synthetic GPS records based on the published layouts and their readers.

Kismet PEN, field order, fixed-point bias and custom option/block layouts
https://www.kismetwireless.net/docs/dev/pcapng_gps/
The writer counts only field bytes in gps_len and splits microsecond ticks
https://github.com/kismetwireless/kismet/blob/master/log_tools/kismetdb_to_pcap.cc

CACE PPI header, alignment, field lengths and tag 30002
https://github.com/wireshark/wireshark/blob/master/epan/dissectors/packet-ppi.c
GPS v1/v2 header-inclusive length, flags and latitude before longitude
https://github.com/wireshark/wireshark/blob/master/epan/dissectors/packet-ppi-gps.c
"""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from struct import pack

import pytest

from src.core.geo.place_packet import capture_row, packet_rows, resolve_packet
from src.core.geo.place_record import Handling, Place, Position, Source
from src.core.toolkit.block_file import (
    BlockFile,
    BlockFileError,
    Interface,
    Option,
    Packet,
    Section,
    UnknownBlock,
)
from src.core.toolkit.capture_flow import block_frames, classic_frames
from src.core.toolkit.field_registry import FieldRegistry
from src.core.toolkit.packet_index import PacketIndex
from src.core.toolkit.survey_log import PacketLocator
from src.models.capture import CaptureRecord

KEY = b"local document"
LOCAL = Handling(scope="local")
LON = 3_031_234_567
LAT = 1_677_500_000
ALT = 1_799_995_000


def read(data, *, handling=LOCAL, key=KEY, **kwargs):
    return packet_rows(data, scope_key=key, capture="file1", handling=handling,
                       expected_digest=sha256(data).hexdigest(), **kwargs)


def classic(payload, link=192):
    header = pack(">IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, link)
    return header + pack(">IIII", 98, 500000, len(payload), len(payload)) + payload


def test_cut_classic_cannot_supply_a_complete_place_snapshot():
    data = classic(ppi(tag(0x06, LAT, LON)))
    assert len(read(data)) == 1
    with pytest.raises(ValueError, match=f"truncated record at offset {len(data)}"):
        read(data + b"x")


def ppi(fields, *, flags=0):
    return pack("<BBHI", 0, flags, 8 + len(fields), 105) + fields + b"payload"


def tag(mask, *values, version=2):
    size = 8 + 4 * len(values)
    return pack("<HHBBHI", 30002, size, version, 0, size, mask) + pack(
        f"<{len(values)}I", *values)


def kismet(order, mask, *values, pen=55922, version=1):
    return pack(order + "IBBHI", pen, 0x47, version, len(values) * 4, mask) + pack(
        f"{order}{len(values)}I", *values)


def enhanced(*options, interface=0, payload=b"abc"):
    return Packet(payload, len(payload), interface, 98_500_000, options)


def section(*blocks, order="<"):
    return BlockFile([Section(order, blocks=list(blocks))]).to_bytes()


@pytest.mark.parametrize("version", [1, 2])
def test_little_endian_ppi_in_big_endian_pcap(version):
    other = pack("<HH", 99, 1) + b"x\0\0\0"
    gps = tag(0xEF, 2, LAT, LON, ALT, 15, 250_000_000, 2_500_000, version=version)
    data = classic(ppi(other + gps, flags=1))
    row, = read(data)
    assert row.links.packet == PacketLocator.from_frame(
        "file1", next(classic_frames(BytesIO(data))))
    assert row.position.geometry.coordinates == (123.1234567, -12.25)
    assert row.position.altM == -0.5 and row.position.datum == "unknown"
    assert row.position.accuracyM == 2.5 and row.position.errorBasis == "reported"
    assert row.position.fixUtcMs == 15_250
    assert row.time.observedUtcMs == 98_500 and row.time.basis == "imported_utc"
    assert Place.from_json(row.to_json(), scope_key=KEY) == row
    assert row.id != read(data, key=b"another document")[0].id


def test_section_order_and_standalone_track_do_not_change_frame_numbers():
    ticks = 12_345_678_900
    track = kismet("<", 0xC06, LON, LAT, ticks >> 32, ticks & 0xFFFFFFFF)
    data = section(Interface(1), Interface(1),
                   enhanced(Option(2989, kismet("<", 14, LON, LAT, ALT))),
                   UnknownBlock(0xBAD, track + bytes(4)), enhanced(interface=1))
    data += section(Interface(1), enhanced(Option(2989, kismet(">", 6, LAT, 1_800_000_000))),
                    order=">")
    first, fix, second, third = read(data)
    frames = list(block_frames(BytesIO(data)))
    assert [r.links.packet for r in (first, second, third)] == [
        PacketLocator.from_frame("file1", frame) for frame in frames]
    assert len({r.id for r in (first, fix, second, third)}) == 4
    assert first.position.geometry.coordinates == (123.1234567, -12.25)
    assert first.position.altM == -0.5 and first.position.datum == "unknown"
    assert first.position.fixUtcMs is None
    assert fix.links.packet is None and fix.seen["kind"] == "track"
    assert fix.position.geometry == first.position.geometry
    assert fix.time.observedUtcMs == fix.position.fixUtcMs == ticks / 1000
    assert second.position.state == "no_position" and second.position.geometry is None
    assert third.position.geometry.coordinates == (-12.25, 0)
    assert third.time.segment != first.time.segment


def test_identical_ordinals_require_the_exact_interface_section_offset_and_revision():
    data = section(Interface(1), Interface(1), enhanced(Option(2989, kismet("<", 6, LON, LAT)),
                                                       interface=1))
    row, = read(data)
    frame, = block_frames(BytesIO(data))
    digest = sha256(data).hexdigest()
    other = sha256(data + b"x").hexdigest()

    def resolve(candidate, *, current=digest, capture="file1", key=KEY):
        return resolve_packet(row, candidate, capture=capture, digest=current, scope_key=key)

    assert resolve(frame) == PacketLocator("file1", 0, 1, 0, frame.source_offset)
    assert resolve(replace(frame, interface=0)) is None
    assert resolve(replace(frame, section=1)) is None
    assert resolve(replace(frame, source_offset=None)) is None
    assert resolve(replace(frame, ordinal=1)) is None
    assert resolve(frame, current=other) is None
    assert resolve(frame, capture="file2") is None
    assert resolve(frame, key=b"other") is None
    other_frame = replace(frame, interface=0)
    changed = row.to_json()
    changed["links"]["packet"]["interface"] = 0
    redirected = Place.from_json(changed, scope_key=KEY)
    assert resolve_packet(redirected, other_frame, scope_key=KEY,
                          capture="file1", digest=digest) is None
    with pytest.raises(ValueError, match="digest"):
        packet_rows(data, scope_key=KEY, capture="file1", handling=LOCAL, expected_digest=other)


def test_indexed_frames_at_the_same_ordinal_and_offset_keep_their_interface(tmp_path):
    rows = []
    candidates = []
    for interface in (0, 1):
        gps = Option(2989, kismet("<", 6, LON, LAT))
        data = section(Interface(1), Interface(1), enhanced(gps, interface=interface))
        source = tmp_path / f"capture{interface}.pcapng"
        source.write_bytes(data)
        frames = block_frames(BytesIO(data))
        with closing(PacketIndex.build(":memory:", source, frames, FieldRegistry())) as index:
            candidates.append(index.jump(1))
        row, = read(data)
        rows.append((row, sha256(data).hexdigest()))

    first, second = candidates
    assert first.ordinal == second.ordinal == 0
    assert first.source_offset == second.source_offset
    assert (first.interface, second.interface) == (0, 1)
    for interface, (row, digest) in enumerate(rows):
        current = candidates[interface]
        other = candidates[1 - interface]
        link = resolve_packet(row, current, capture="file1", digest=digest, scope_key=KEY)
        assert link == PacketLocator("file1", 0, interface, 0, current.source_offset)
        assert resolve_packet(row, other, capture="file1", digest=digest, scope_key=KEY) is None


@pytest.mark.parametrize("restriction", [
    {"handling": Handling(scope="restricted")},
    {"handling": Handling(scope="local", withheld=("links.packet",))},
    {"position": Position(role="receiver", state="withheld")},
])
def test_return_rechecks_restrictions_even_when_the_locator_is_unchanged(restriction):
    data = classic(ppi(tag(6, LAT, LON)))
    row, = read(data, handling=Handling(scope="shared"))
    frame, = classic_frames(BytesIO(data))
    digest = sha256(data).hexdigest()
    link = resolve_packet(row, frame, capture="file1", digest=digest, scope_key=KEY)
    assert link == PacketLocator.from_frame("file1", frame)
    restricted = replace(row, scope_key=KEY, **restriction)
    assert resolve_packet(restricted, frame, capture="file1", digest=digest, scope_key=KEY) is None


def test_plain_pcap_and_signal_only_never_place_or_scan_payload():
    fake = ppi(tag(6, LAT, LON))
    plain, = read(classic(fake, link=1))
    radio = pack("<HH", 2, 20) + bytes(18) + pack("bb", -45, -91)
    signal, = read(classic(ppi(radio) + fake))
    for row in plain, signal:
        assert row.position.state == "no_position"
        assert row.position.geometry is row.position.fixUtcMs is None
        assert row.links.packet == PacketLocator("file1", 0, 0, 0, 24)


@pytest.mark.parametrize("fields, state", [
    (tag(7, 1, LAT, LON), "no_fix"),
    (tag(6, LAT, LON, version=3), "unsupported"),
    (tag(0x80000006, LAT, LON, 0), "unsupported"),
    (tag(6, LON, LAT), "invalid"),
    (tag(6, LAT, LON)[:-1], "invalid"),
    (tag(6, LAT, LON) + b"x", "invalid"),
    (tag(6, LAT, LON) * 2, "invalid"),
    (tag(0x66, LAT, LON, 10, 1_000_000_000), "invalid"),
])
def test_bad_ppi_is_local_to_its_frame(fields, state):
    data = section(Interface(192), enhanced(payload=ppi(fields)),
                   enhanced(payload=ppi(tag(6, LAT, LON))))
    bad, good = read(data)
    assert bad.position.state == state and bad.position.geometry is None
    assert good.position.state == "placed"


def test_bad_option_lengths_unknown_extensions_and_wrong_enterprise():
    valid = kismet("<", 6, LON, LAT)
    options = [valid[:-1], valid + bytes(4), kismet("<", 6, LON),
               kismet("<", 6, LON, LAT, version=2), kismet("<", 6, LON, LAT, pen=1)]
    data = section(Interface(1), *(enhanced(Option(2989, value)) for value in options))
    rows = read(data)
    assert [r.position.state for r in rows] == [
        "invalid", "invalid", "invalid", "unsupported", "no_position"]
    assert all(r.position.geometry is None for r in rows)
    with pytest.raises(BlockFileError):
        read(data.replace(pack("<HH", 2989, len(valid)), pack("<HH", 2989, 65535), 1))


def test_conflicting_metadata_never_selects_a_winner():
    gps = Option(2989, kismet("<", 6, LON, LAT))
    empty = Option(2989, kismet("<", 0))
    data = section(Interface(192), enhanced(gps, payload=ppi(tag(6, LAT, LAT))),
                   enhanced(empty, gps, payload=ppi(b"")))
    for row in read(data):
        assert row.position.state == "invalid" and row.position.geometry is None


def test_unknown_blocks_stay_opaque_and_undated_track_stays_unlinked():
    data = section(UnknownBlock(0xBAD, kismet("<", 6, LON, LAT, pen=7)),
                   UnknownBlock(0xBAD, kismet("<", 6, LON, LAT)))
    track, = read(data)
    assert track.position.geometry.coordinates == (123.1234567, -12.25)
    assert track.time.observedUtcMs is track.position.fixUtcMs is track.links.packet is None


def test_capture_scope_uses_only_explicit_coordinates():
    source = Source(family="capture", revision="v1", ordinal=1, stream="library")
    record = CaptureRecord("private", rssi=-45, raw="untrusted", pcap_path="untrusted")

    def review():
        return capture_row(record, source=source, event="e1", scope_key=KEY, handling=LOCAL)

    assert review().position.state == "no_position"
    record.gps_lon = 10
    assert review().position.state == "invalid"
    record.gps_lat = 20
    row = review()
    assert row.position.geometry.coordinates == (10, 20)
    assert row.links.packet is row.time.observedUtcMs is row.position.fixUtcMs is None
    assert "private" not in str(row.to_json()) and "untrusted" not in str(row.to_json())


def test_unknown_horizontal_datum_and_withholding():
    data = classic(ppi(tag(6, LAT, LON)))
    unknown, = read(data, crs="unknown")
    assert unknown.position.state == "unsupported" and unknown.position.geometry is None
    hidden, = read(data, handling=Handling(scope="local", withheld=("geometry",)))
    assert hidden.position.state == "withheld"
    assert hidden.position.geometry is hidden.links.packet is None


def test_refuse_oversized_input_before_decoding():
    with pytest.raises(ValueError, match="size"):
        read(bytes(2 * 1024 * 1024 + 1))
