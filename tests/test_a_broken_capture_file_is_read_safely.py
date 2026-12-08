"""Damaged or truncated captures may yield only complete handshakes. Nearby devices control
the frames. Each seed corrupts a file built by tests/capture_vectors.py, with expected
results derived independently from the file layout.
"""
from __future__ import annotations

import tracemalloc

import pytest

from src.core import crack_pipeline, wpa_capture
from tests import capture_vectors as vectors

SEEDS = range(400)
#: The seeds whose file also goes through the native engine, besides every .hc22000.
CRACKED_SEEDS = range(40)
#: No 802.11 frame is shorter than its 24 bytes of header.
SHORTEST_FRAME = 24


def found(handshakes) -> set:
    return {(h.kind, h.ap_mac, h.sta_mac, h.pmkid if h.kind == "pmkid" else h.mic)
            for h in handshakes}


def assert_whole(handshake) -> None:
    assert len(handshake.ap_mac) == 6 and len(handshake.sta_mac) == 6
    assert handshake.essid_bytes
    if handshake.kind == "pmkid":
        assert len(handshake.pmkid) == 16 and handshake.pmkid != bytes(16)
        return
    assert handshake.kind == "eapol"
    assert len(handshake.anonce) == 32 and len(handshake.snonce) == 32
    assert handshake.snonce != bytes(32)
    assert len(handshake.mic) == 16
    assert len(handshake.eapol) >= 99
    assert handshake.eapol[vectors.MIC_AT:vectors.MIC_AT + 16] == bytes(16)


def wordlist(tmp_path):
    path = tmp_path / "words.txt"
    path.write_bytes(b"not the passphrase\n" + vectors.PASSPHRASE + b"\n")
    return str(path)


def cracked_through_the_route_s_engine(path, tmp_path):
    lines = []
    result = crack_pipeline.crack_file(str(path), wordlist(tmp_path), "native", lines.append)
    assert isinstance(result, crack_pipeline.CrackResult)
    assert all(isinstance(line, str) for line in lines)
    if result.cracked:
        assert result.password == vectors.PASSPHRASE.decode()
    return result


@pytest.mark.parametrize("seed", SEEDS)
def test_a_broken_capture_raises_nothing_and_gives_only_what_it_holds(seed, tmp_path):
    ending, built, rng = vectors.built_for(seed)
    if ending == ".hc22000":
        _way, text = vectors.broken_lines(built, rng)
        path = tmp_path / f"v{seed}.hc22000"
        path.write_text(text, encoding="utf-8", newline="")
        cracked_through_the_route_s_engine(path, tmp_path)
        return

    way, data, kept = vectors.broken(built, rng)
    path = tmp_path / f"v{seed}{ending}"
    path.write_bytes(data)

    tracemalloc.start()
    try:
        handshakes = wpa_capture.parse_capture(str(path))
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert isinstance(handshakes, list), way
    for handshake in handshakes:
        assert_whole(handshake)
    assert len(handshakes) <= len(data) // SHORTEST_FRAME, way
    assert peak <= 4 * len(data) + 256 * 1024, f"{way}: {peak} bytes for a file of {len(data)}"
    if kept is not None:
        assert found(handshakes) == vectors.planted(kept), way

    if seed in CRACKED_SEEDS:
        result = cracked_through_the_route_s_engine(path, tmp_path)
        if kept is not None:
            assert result.cracked is bool(vectors.planted(kept)), way
        if not handshakes:
            assert "no PMKID or handshake" in result.detail, way
            assert "exhausted" not in result.detail and "not in wordlist" not in result.detail


def test_each_way_of_breaking_is_drawn():
    ways = set()
    for seed in SEEDS:
        ending, built, rng = vectors.built_for(seed)
        if ending == ".hc22000":
            ways.add(vectors.broken_lines(built, rng)[0])
        else:
            ways.add(vectors.broken(built, rng)[0].split(":")[0])
    assert ways == {"cut", "cut at a record", "flip", "length", "repeat", "insert", "mark",
                    "cut a line", "drop a star", "not hex", "long line", "line ends"}


@pytest.mark.parametrize("shape", ["pcap", "pcapng"])
@pytest.mark.parametrize("order", ["<", ">"])
@pytest.mark.parametrize("linktype", [105, 127])
def test_a_whole_file_gives_every_handshake_it_was_built_with(tmp_path, shape, order, linktype):
    import random

    rng = random.Random(f"{shape}{order}{linktype}")
    nets = [vectors.Network(ap=b"\x02" + rng.randbytes(5), sta=b"\x02" + rng.randbytes(5),
                            name=b"Lab net", passphrase=vectors.PASSPHRASE, pmkid=True,
                            eapol=True, anonce=rng.randbytes(32), snonce=rng.randbytes(32))]
    built = getattr(vectors, shape)(nets, order=order, linktype=linktype, rng=rng)
    path = tmp_path / f"whole.{shape}"
    path.write_bytes(built.data)

    assert found(wpa_capture.parse_capture(str(path))) == vectors.planted(built.records)
    assert {kind for kind, *_ in vectors.planted(built.records)} == {"pmkid", "eapol"}
    assert cracked_through_the_route_s_engine(path, tmp_path).cracked


def test_a_pmkid_of_zeros_and_a_message_4_give_no_handshake(tmp_path):
    import random
    import struct

    rng = random.Random("zeros and message 4")
    net = vectors.Network(ap=b"\x02" + rng.randbytes(5), sta=b"\x02" + rng.randbytes(5),
                          name=b"Lab net", passphrase=vectors.PASSPHRASE, pmkid=True,
                          eapol=True, anonce=rng.randbytes(32), snonce=rng.randbytes(32))
    first = bytearray(vectors.message_1(net)[0])
    first[-16:] = bytes(16)  # the PMKID element closes message 1
    fourth = bytearray(vectors.message_2(net)[0])
    nonce_at = 24 + len(vectors.LLC_EAPOL) + 4 + 13
    fourth[nonce_at:nonce_at + 32] = bytes(32)  # message 4 carries no nonce
    frames = [vectors.beacon(net.ap, net.name)[0], bytes(first), bytes(fourth)]
    data = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 105)
    for frame in frames:
        data += struct.pack("<IIII", 1, 0, len(frame), len(frame)) + frame
    path = tmp_path / "zeros.pcap"
    path.write_bytes(data)

    assert wpa_capture.parse_capture(str(path)) == []
