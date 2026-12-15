"""Wi-Fi capture files built from nothing, each with the plan of what it holds, and a breaker.

Nothing here comes from ``src``: the files are written from the formats (classic pcap, pcapng,
radiotap, 802.11, EAPOL-Key, the hashcat 22000 line), so that a test can hold the app's parser
against a reading of its own. A planted PMKID and a planted MIC are computed here, from the
passphrase, with the formulas of IEEE 802.11i.

A built file keeps its plan: every record it wrote, where it begins and ends, the length fields
inside it, and which planted handshake each record carries. :func:`planted` says, from the
records that stay, which handshakes a reader must find.
"""
from __future__ import annotations

import hashlib
import hmac
import random
import struct
from dataclasses import dataclass, field

BROADCAST = b"\xff" * 6
LLC_EAPOL = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"
#: Key information of message 1 (Key Ack, pairwise, version 2) and message 2 (Key MIC,
#: pairwise, version 2).
MESSAGE_1 = 0x008A
MESSAGE_2 = 0x010A
#: Where the MIC lies in an EAPOL frame: four bytes of 802.1X header, then 77 of the key.
MIC_AT = 81


def pmk(passphrase: bytes, name: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", passphrase, name, 4096, 32)


def pmkid(the_pmk: bytes, ap: bytes, sta: bytes) -> bytes:
    return hmac.new(the_pmk, b"PMK Name" + ap + sta, hashlib.sha1).digest()[:16]


def _prf512(key: bytes, label: bytes, data: bytes) -> bytes:
    out = b""
    for i in range(4):
        out += hmac.new(key, label + b"\x00" + data + bytes([i]), hashlib.sha1).digest()
    return out[:64]


def eapol_mic(the_pmk: bytes, ap: bytes, sta: bytes, anonce: bytes, snonce: bytes,
              frame: bytes) -> bytes:
    """The MIC of *frame*, an EAPOL frame whose MIC field is zero, for WPA2 (HMAC-SHA1)."""
    ptk = _prf512(the_pmk, b"Pairwise key expansion",
                  min(ap, sta) + max(ap, sta) + min(anonce, snonce) + max(anonce, snonce))
    return hmac.new(ptk[:16], frame, hashlib.sha1).digest()[:16]


@dataclass
class Network:
    ap: bytes
    sta: bytes
    name: bytes
    passphrase: bytes
    pmkid: bool = True
    eapol: bool = False
    anonce: bytes = b"\x11" * 32
    snonce: bytes = b"\x22" * 32


@dataclass
class Field:
    """A length field of a record: where it is in the file, its size and its byte order."""
    name: str
    at: int
    size: int
    order: str


@dataclass
class Record:
    """One record of a file: a header block, a beacon, message 1, message 2, or a frame that
    carries nothing. ``carries`` is what it gives the plan."""
    kind: str
    start: int
    end: int
    carries: tuple = ()
    fields: list = field(default_factory=list)


@dataclass
class Built:
    data: bytes
    records: list
    networks: list
    order: str


def beacon(ap: bytes, name: bytes):
    head = b"\x80\x00\x00\x00" + BROADCAST + ap + ap + b"\x00\x00"
    fixed = b"\x00" * 8 + b"\x64\x00" + b"\x31\x04"
    element = bytes([0, len(name)]) + name
    rates = b"\x01\x04\x82\x84\x8b\x96"
    frame = head + fixed + element + rates
    length = Field("element length", len(head) + len(fixed) + 1, 1, ">")
    return frame, [length], ("beacon", ap, name)


def _key_frame(dot11: bytes, info: int, nonce: bytes, mic: bytes, key_data: bytes) -> bytes:
    key = (b"\x02" + struct.pack(">HH", info, 16) + b"\x00" * 7 + b"\x01" + nonce
           + b"\x00" * 16 + b"\x00" * 8 + b"\x00" * 8 + mic
           + struct.pack(">H", len(key_data)) + key_data)
    return dot11 + LLC_EAPOL + b"\x02\x03" + struct.pack(">H", len(key)) + key


_KEY_DATA_LENGTH_AT = 24 + len(LLC_EAPOL) + 4 + 93


def message_1(net: Network):
    dot11 = b"\x08\x02\x00\x00" + net.sta + net.ap + net.ap + b"\x00\x00"
    planted = b""
    key_data = b""
    if net.pmkid:
        planted = pmkid(pmk(net.passphrase, net.name), net.ap, net.sta)
        key_data = b"\xdd\x14\x00\x0f\xac\x04" + planted
    frame = _key_frame(dot11, MESSAGE_1, net.anonce, b"\x00" * 16, key_data)
    return (frame, [Field("key data length", _KEY_DATA_LENGTH_AT, 2, ">")],
            ("m1", net.ap, net.sta, net.anonce, planted))


def message_2(net: Network):
    dot11 = b"\x08\x01\x00\x00" + net.ap + net.sta + net.ap + b"\x00\x00"
    rsn = (b"\x30\x14\x01\x00\x00\x0f\xac\x04\x01\x00\x00\x0f\xac\x04\x01\x00"
           b"\x00\x0f\xac\x02\x00\x00")
    zeroed = _key_frame(dot11, MESSAGE_2, net.snonce, b"\x00" * 16, rsn)
    eapol = zeroed[24 + len(LLC_EAPOL):]
    mic = eapol_mic(pmk(net.passphrase, net.name), net.ap, net.sta, net.anonce, net.snonce, eapol)
    frame = _key_frame(dot11, MESSAGE_2, net.snonce, mic, rsn)
    return (frame, [Field("key data length", _KEY_DATA_LENGTH_AT, 2, ">")],
            ("m2", net.ap, net.sta, net.anonce, mic))


def nothing(rng: random.Random):
    """A data frame with no body (a null frame): a record that carries nothing."""
    return (b"\x48\x01\x00\x00" + rng.randbytes(18) + b"\x00\x00", [], ("nothing",))


def frames_of(networks, rng: random.Random):
    frames = []
    for net in networks:
        frames.append(beacon(net.ap, net.name))
        frames.append(message_1(net))
        if net.eapol:
            frames.append(message_2(net))
    for _ in range(rng.randrange(3)):
        frames.append(nothing(rng))
    rng.shuffle(frames)
    # A beacon may come anywhere, and message 2 answers message 1, so it comes after it.
    for net in networks:
        at = {frame[2][0]: i for i, frame in enumerate(frames)
              if frame[2][0] in ("m1", "m2") and frame[2][1] == net.ap}
        if at.get("m2", len(frames)) < at["m1"]:
            frames[at["m1"]], frames[at["m2"]] = frames[at["m2"]], frames[at["m1"]]
    return frames


def _radiotap(rng: random.Random):
    """A radiotap header of 8 bytes, or 16 with its timestamp field."""
    if rng.random() < 0.5:
        return b"\x00\x00" + struct.pack("<HI", 8, 0)
    return b"\x00\x00" + struct.pack("<HI", 16, 1) + rng.randbytes(8)


def _framed(frame, fields, linktype, rng, at):
    """The bytes of one packet and its fields moved to *at*, behind a radiotap header for 127."""
    head = _radiotap(rng) if linktype == 127 else b""
    moved = [Field(f.name, at + len(head) + f.at, f.size, f.order) for f in fields]
    if head:
        moved.append(Field("radiotap length", at + 2, 2, "<"))
    return head + frame, moved


def pcap(networks, *, order: str = "<", linktype: int = 105,
         rng: random.Random | None = None) -> Built:
    rng = rng or random.Random(0)
    data = struct.pack(order + "IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)
    records = [Record("header", 0, len(data))]
    for frame, fields, carries in frames_of(networks, rng):
        start = len(data)
        packet, moved = _framed(frame, fields, linktype, rng, start + 16)
        data += struct.pack(order + "IIII", 1, 0, len(packet), len(packet)) + packet
        records.append(Record(carries[0], start, len(data), carries,
                              [Field("pcap incl_len", start + 8, 4, order), *moved]))
    return Built(data, records, list(networks), order)


def _block(order: str, kind: int, body: bytes) -> bytes:
    body += b"\x00" * (-len(body) % 4)
    length = 12 + len(body)
    return struct.pack(order + "II", kind, length) + body + struct.pack(order + "I", length)


def pcapng(networks, *, order: str = "<", linktype: int = 127,
           rng: random.Random | None = None) -> Built:
    rng = rng or random.Random(0)
    shb = _block(order, 0x0A0D0D0A, struct.pack(order + "IHHq", 0x1A2B3C4D, 1, 0, -1))
    idb = _block(order, 1, struct.pack(order + "HHI", linktype, 0, 65535))
    data = shb + idb
    records = [Record("header", 0, len(shb), (), [Field("block length", 4, 4, order)]),
               Record("header", len(shb), len(data), (),
                      [Field("block length", len(shb) + 4, 4, order)])]
    for frame, fields, carries in frames_of(networks, rng):
        start = len(data)
        if rng.random() < 0.75:
            packet, moved = _framed(frame, fields, linktype, rng, start + 28)
            block = _block(order, 6, struct.pack(order + "IIIII", 0, 0, 1, len(packet),
                                                 len(packet)) + packet)
            moved.append(Field("EPB caplen", start + 20, 4, order))
        else:
            packet, moved = _framed(frame, fields, linktype, rng, start + 12)
            block = _block(order, 3, struct.pack(order + "I", len(packet)) + packet)
        data += block
        records.append(Record(carries[0], start, len(data), carries,
                              [Field("block length", start + 4, 4, order), *moved]))
    return Built(data, records, list(networks), order)


def hc22000_lines(networks) -> list[str]:
    """The 22000 lines of *networks*: a PMKID line and, for a handshake, an EAPOL line."""
    lines = []
    for net in networks:
        name = net.name.hex()
        if net.pmkid:
            found = pmkid(pmk(net.passphrase, net.name), net.ap, net.sta)
            lines.append(f"WPA*01*{found.hex()}*{net.ap.hex()}*{net.sta.hex()}*{name}***01")
        if net.eapol:
            frame, _fields, carries = message_2(net)
            eapol = bytearray(frame[24 + len(LLC_EAPOL):])
            eapol[MIC_AT:MIC_AT + 16] = b"\x00" * 16
            lines.append(f"WPA*02*{carries[4].hex()}*{net.ap.hex()}*{net.sta.hex()}*{name}*"
                         f"{net.anonce.hex()}*{bytes(eapol).hex()}*00")
    return lines


def planted(records) -> set:
    """The handshakes the *records* carry, in their order: a PMKID of message 1, and a MIC of
    message 2 after a message 1 of the same pair, each only when a beacon names its network.
    Each is (kind, AP, station, PMKID or MIC)."""
    names, anonces, pmkids, mics = {}, {}, [], []
    for record in records:
        kind, *what = record.carries or ("",)
        if kind == "beacon":
            names[what[0]] = what[1]
        elif kind == "m1":
            ap, sta, anonce, found = what
            anonces[(ap, sta)] = anonce
            if found:
                pmkids.append(("pmkid", ap, sta, found))
        elif kind == "m2":
            ap, sta, anonce, mic = what
            if anonces.get((ap, sta)) == anonce:
                mics.append(("eapol", ap, sta, mic))
    return {item for item in pmkids + mics if item[1] in names}


PASSPHRASE = b"correct horse 42"


def networks_for(rng: random.Random) -> list:
    nets = []
    for _ in range(rng.choice((1, 1, 2))):
        kinds = rng.choice(((True, False), (False, True), (True, True)))
        nets.append(Network(ap=b"\x02" + rng.randbytes(5), sta=b"\x02" + rng.randbytes(5),
                            name=rng.randbytes(rng.randint(1, 32)), passphrase=PASSPHRASE,
                            pmkid=kinds[0], eapol=kinds[1],
                            anonce=rng.randbytes(32), snonce=b"\x01" + rng.randbytes(31)))
    return nets


def built_for(seed: int):
    """(the file's ending, the file as built) for *seed*. One file in six is a .hc22000."""
    rng = random.Random(seed)
    nets = networks_for(rng)
    shape = rng.choice(("pcap", "pcap", "pcapng", "pcapng", "pcapng", "hc22000"))
    order = rng.choice("<>")
    linktype = rng.choice((105, 127))
    if shape == "pcap":
        return ".pcap", pcap(nets, order=order, linktype=linktype, rng=rng), rng
    if shape == "pcapng":
        return ".pcapng", pcapng(nets, order=order, linktype=linktype, rng=rng), rng
    return ".hc22000", nets, rng


def _set(data: bytearray, place: Field, value: int) -> None:
    data[place.at:place.at + place.size] = (value % (1 << (8 * place.size))).to_bytes(
        place.size, "little" if place.order == "<" else "big")


def broken(built: Built, rng: random.Random):
    """(the way, the broken bytes, the records that stay whole in their order, or None when the
    way leaves no record whole that a reader can be held to)."""
    data = bytearray(built.data)
    records = built.records
    way = rng.choice(("cut", "cut at a record", "flip", "length", "repeat", "insert", "mark"))
    if way == "cut":
        return way, bytes(data[:rng.randrange(len(data) + 1)]), None
    if way == "cut at a record":
        kept = rng.randrange(len(records))
        return way, bytes(data[:records[kept].end]), records[:kept + 1]
    if way == "flip":
        for _ in range(rng.randint(1, 4)):
            data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        return way, bytes(data), None
    if way == "length":
        places = [place for record in records for place in record.fields]
        place = rng.choice(places)
        current = int.from_bytes(data[place.at:place.at + place.size],
                                 "little" if place.order == "<" else "big")
        _set(data, place, rng.choice((0, 1, current + 1, current - 1, 0xFFFFFFFF)))
        return f"length: {place.name}", bytes(data), None
    if way == "repeat":
        at = rng.choice([i for i, record in enumerate(records) if record.kind != "header"])
        to = rng.randrange(at, len(records))
        piece = bytes(data[records[at].start:records[at].end])
        cut = records[to].end
        return (way, bytes(data[:cut]) + piece + bytes(data[cut:]),
                records[:to + 1] + [records[at]] + records[to + 1:])
    if way == "insert":
        cut = rng.choice(records).end
        return way, bytes(data[:cut]) + rng.randbytes(rng.randint(1, 64)) + bytes(data[cut:]), None
    if built.data[:4] == b"\x0a\x0d\x0d\x0a":  # pcapng: the byte-order magic of its header
        data[8:12] = data[8:12][::-1]
    else:
        data[0:4] = data[0:4][::-1]
    return way, bytes(data), None


def broken_lines(nets, rng: random.Random):
    """(the way, the text) of the 22000 lines of *nets*, broken in one way."""
    lines = hc22000_lines(nets)
    way = rng.choice(("cut a line", "drop a star", "not hex", "long line", "line ends"))
    at = rng.randrange(len(lines))
    line = lines[at]
    if way == "cut a line":
        lines[at] = line[:rng.randrange(len(line))]
    elif way == "drop a star":
        stars = [i for i, sign in enumerate(line) if sign == "*"]
        drop = rng.choice(stars)
        lines[at] = line[:drop] + line[drop + 1:]
    elif way == "not hex":
        fields = line.split("*")
        which = rng.randrange(2, 6)
        if fields[which]:
            spot = rng.randrange(len(fields[which]))
            fields[which] = fields[which][:spot] + rng.choice("gz-: ") + fields[which][spot + 1:]
        lines[at] = "*".join(fields)
    elif way == "long line":
        lines.insert(at, "WPA*01*" + "a" * rng.randint(10_000, 200_000))
    else:
        return way, "".join(text + rng.choice(("\n", "\r\n", "\r")) for text in lines)
    return way, "\n".join(lines) + "\n"
